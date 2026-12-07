import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
if __package__:
    from .whatsapp_payment_observation_refresh import refresh_existing_observation, COLLECTION
    from .whatsapp_sales_outcome_evidence import _ref
else:
    from whatsapp_payment_observation_refresh import refresh_existing_observation, COLLECTION
    from whatsapp_sales_outcome_evidence import _ref

NOW=datetime(2026,12,8,1,tzinfo=timezone.utc)
SECRET=b"x"*32
OWNER="fixture-owner"
ENV={"AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED":"1",
     "AMASI_WHATSAPP_OUTCOME_OWNER_ID":OWNER,"AMASI_WHATSAPP_OUTCOME_KEY_HEX":SECRET.hex()}

def item(**changes):
    return dict({"user_id":OWNER,"order_number":"456","event":{
        "event":"order.payment.updated","data":{"id":123,"reference_id":456}}},**changes)

def fixture():
    ref=_ref(SECRET,OWNER,"order","123")
    row={"_id":ref,"owner_ref":_ref(SECRET,OWNER,"owner",OWNER),
         "schema":"wa_assisted_payment_observation_v1","opportunity_ref":"a"*64,
         "retained_outcome_verified":False,"contribution_verified":False}
    c=SimpleNamespace(find_one=AsyncMock(return_value=row),
                      update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
    loader=AsyncMock(return_value=SimpleNamespace(order_id="123",order_number="456"))
    args=dict(item=item(),now=NOW,load_order=loader,environ=ENV,
              payment_evidence=lambda _:{"payment_state":"paid","payment_state_verified":True})
    return {COLLECTION:c},args,c,loader

class RefreshObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_known_binding_refreshes_only_derived_existing_row(self):
        db,args,c,loader=fixture()
        self.assertEqual(await refresh_existing_observation(db,**args),"updated")
        loader.assert_awaited_once_with(OWNER,"456")
        c.find_one.assert_awaited_once()
        query,update=c.update_one.await_args.args
        self.assertEqual(query["_id"],_ref(SECRET,OWNER,"order","123"))
        self.assertEqual(query["observed_at"],{"$lt":NOW})
        self.assertEqual(update,{"$set":{"payment_observation":"paid","observed_at":NOW}})
        self.assertFalse(c.update_one.await_args.kwargs["upsert"])

    async def test_disabled_wrong_owner_or_nonpayment_has_no_io(self):
        db,args,c,loader=fixture()
        for change in ({"environ":{}},{"item":item(user_id="other")},
                       {"item":item(event={"event":"order.updated","data":{"id":123,"reference_id":456}})}):
            self.assertEqual(await refresh_existing_observation(db,**dict(args,**change)),"skipped")
        c.find_one.assert_not_awaited()
        loader.assert_not_awaited()

    async def test_unmatched_order_never_loads_canonical_order(self):
        db,args,c,loader=fixture()
        c.find_one.return_value=None
        self.assertEqual(await refresh_existing_observation(db,**args),"unavailable")
        loader.assert_not_awaited()
        c.update_one.assert_not_awaited()

    async def test_wrong_identity_unverified_and_failure_never_write(self):
        db,args,c,loader=fixture()
        loader.return_value=SimpleNamespace(order_id="999",order_number="456")
        self.assertEqual(await refresh_existing_observation(db,**args),"unavailable")
        loader.return_value=SimpleNamespace(order_id="123",order_number="456")
        args["payment_evidence"]=lambda _:{"payment_state":"paid","payment_state_verified":False}
        self.assertEqual(await refresh_existing_observation(db,**args),"unavailable")
        loader.side_effect=RuntimeError("synthetic")
        self.assertEqual(await refresh_existing_observation(db,**args),"unavailable")
        c.update_one.assert_not_awaited()

    async def test_lost_timestamp_fence_does_not_insert_or_retry(self):
        db,args,c,loader=fixture()
        c.update_one.return_value=SimpleNamespace(matched_count=0)
        self.assertEqual(await refresh_existing_observation(db,**args),"unchanged")
        c.update_one.assert_awaited_once()
