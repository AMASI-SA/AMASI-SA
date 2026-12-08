import hashlib
import hmac
import json
import unittest
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from salla_order_creation.manual_staff_link import (
    verify_receipt,verified_manual_order_link,save_verified_link,ref,STAFF_INDEX,TTL_INDEX,
)
from salla_order_creation.manual_confirmation import MANUAL_INBOX,MANUAL_CHANNEL,_proof_key
from salla_order_creation.service import intent_storage_id

NOW=datetime(2026,12,8,15,tzinfo=timezone.utc)
STAMP=int(NOW.timestamp())
SECRET=b"z"*32
OWNER="fixture-owner"
INTENT="manual-"+"a"*32

def receipt(**changes):
    out={"schema":"amasi_manual_staff_link_v1","owner_ref":ref(SECRET,OWNER,"owner",OWNER),
         "intent_ref":ref(SECRET,OWNER,"intent",INTENT),"staff_ref":"b"*64,
         "observed_at":STAMP-60,"retention_until":STAMP-60+90*86400,
         "issued_at":STAMP,"expires_at":STAMP+300}
    out.update(changes)
    raw=json.dumps(out,ensure_ascii=True,sort_keys=True,separators=(",",":")).encode("ascii")
    return dict(out,signature=hmac.new(SECRET,raw,hashlib.sha256).hexdigest())

def intent(**changes):
    return dict({"_id":intent_storage_id(OWNER,INTENT),"user_id":OWNER,"actor_id":OWNER,
        "intent_id":INTENT,"inbox_id":MANUAL_INBOX,"conversation_id":INTENT,
        "confirmation_channel":MANUAL_CHANNEL,"state":"created",
        "manual_approval_ref":"manual."+_proof_key(OWNER,INTENT),
        "created_at":NOW-timedelta(seconds=30),"salla_order_id":123,"reference_id":456},**changes)

class ManualStaffLinkTests(unittest.IsolatedAsyncioTestCase):
    def test_receipt_exact_owner_intent_expiry_and_signature(self):
        r=receipt()
        self.assertTrue(verify_receipt(r,owner=OWNER,intent_id=INTENT,secret=SECRET,now=NOW))
        for bad in (dict(r,signature="a"*64),receipt(expires_at=STAMP),
                    receipt(retention_until=STAMP+90*86400),receipt(issued_at=STAMP+11),
                    receipt(intent_ref="a"*64)):
            self.assertFalse(verify_receipt(bad,owner=OWNER,intent_id=INTENT,secret=SECRET,now=NOW))
        self.assertFalse(verify_receipt(r,owner="other",intent_id=INTENT,secret=SECRET,now=NOW))

    async def run_link(self, *, row=None, order=None, auth=None, proof=None):
        self.collection=Obj(find_one=AsyncMock(return_value=intent() if row is None else row))
        self.load=AsyncMock(return_value=order or Obj(order_id="123",order_number="456"))
        self.auth=auth or AsyncMock(return_value=True)
        return await verified_manual_order_link({"salla_ai_order_intents":self.collection},
            owner=OWNER,intent_id=INTENT,receipt=proof or receipt(),secret=SECRET,
            now=NOW,authorize=self.auth,load_order=self.load)

    async def test_verified_link_does_not_imply_payment_or_profit(self):
        out=await self.run_link()
        self.assertEqual(out["status"],"verified_explicit_link")
        self.assertEqual(out["payment_observation"],"unknown")
        self.assertIsNone(out["conversion_percent"])
        self.assertFalse(out["retained_outcome_verified"])
        self.assertFalse(out["contribution_verified"])
        self.assertNotIn(INTENT,str(out))
        self.assertNotIn(OWNER,str(out))
        self.assertEqual(self.collection.find_one.await_count,1)
        self.load.assert_awaited_once_with(OWNER,"456")
        self.assertEqual(self.auth.await_count,2)

    async def test_wrong_scope_uncreated_or_old_intent_never_loads_order(self):
        for row in (intent(user_id="other"),intent(state="unknown"),intent(manual_approval_ref="bad"),
                    intent(created_at=NOW-timedelta(minutes=2)),intent(reference_id=None)):
            self.assertEqual((await self.run_link(row=row))["status"],"unavailable")
            self.load.assert_not_awaited()

    async def test_auth_denial_and_canonical_identity_mismatch(self):
        self.assertEqual((await self.run_link(auth=AsyncMock(return_value=False)))["status"],"unavailable")
        self.collection.find_one.assert_not_awaited()
        self.assertEqual((await self.run_link(order=Obj(order_id="124",order_number="456")))["status"],"unavailable")
        self.assertEqual((await self.run_link(auth=AsyncMock(side_effect=[True,False])))["status"],"unavailable")

    async def test_storage_requires_indexes_and_never_overwrites(self):
        out=await self.run_link()
        c=Obj(index_information=AsyncMock(return_value={}),insert_one=AsyncMock())
        self.assertEqual(await save_verified_link(c,out,now=NOW),"unavailable")
        c.insert_one.assert_not_awaited()
        c.index_information.return_value={STAFF_INDEX:{"key":[("staff_ref",1)],"unique":True},
            TTL_INDEX:{"key":[("expires_at",1)],"expireAfterSeconds":0}}
        self.assertEqual(await save_verified_link(c,out,now=NOW),"recorded")
        c.insert_one.assert_awaited_once()
        c.insert_one.side_effect=RuntimeError("duplicate fixture")
        self.assertEqual(await save_verified_link(c,out,now=NOW),"unavailable")
        self.assertEqual(c.insert_one.await_count,2)
