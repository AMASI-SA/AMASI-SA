"""Synthetic read-only WhatsApp sender->Mezan customer orders, no network/PII."""
import hashlib
import hmac
import json
import unittest
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.order_engine.whatsapp_sender_orders_route import (
    make_whatsapp_sender_orders_router, derive_sender_proof,
    MongoSenderOrderNumbers, VERSION, MAX_CANDIDATES,
)
from backend.order_engine.whatsapp_stage_service_auth import SENDER_ORDERS_PATH

NOW=1800000000
KEY=b"S"*32
KID="synthetic-key"
NONCE="abcdefghijklmnopqrstuvwx"
PHONE="966550000001"
ORDER="301153281"


def payload(*,phone=PHONE,conversation=10,message=20,issued=NOW-1):
    return {
        "proof_version":VERSION, "account_id":1,"inbox_id":2,
        "conversation_id":conversation,"message_id":message,
        "attested_at":issued,"sender_mobile":phone,
        "buyer_proof":derive_sender_proof(
            KEY,mobile=phone,account_id=1,inbox_id=2,
            conversation_id=conversation,message_id=message,
            attested_at=issued,
        ),
    }


def encode(body):
    return json.dumps(body,separators=(",",":"),sort_keys=True).encode()


def headers(raw,*,nonce=NONCE,signing_key=KEY,path=SENDER_ORDERS_PATH):
    material="\n".join((
        "POST",path,str(NOW),nonce,KID,hashlib.sha256(raw).hexdigest()
    )).encode()
    return {
        "x-amasi-timestamp":str(NOW),"x-amasi-nonce":nonce,
        "x-amasi-key-id":KID,
        "x-amasi-signature":hmac.new(
            signing_key,material,hashlib.sha256
        ).hexdigest(),
        "content-type":"application/json",
    }


def dto(n,phone="0550000001",state="قيد التنفيذ",created_ts=NOW-1000):
    return SimpleNamespace(
        order_number=n,customer=SimpleNamespace(mobile=phone),
        created_at=datetime.fromtimestamp(created_ts,timezone.utc),
        status_native=state,
        engine_updated_at=datetime.fromtimestamp(NOW-50,timezone.utc),
    )


def setup(refs=None, rate=None, fresh=None, live_reader=None):
    calls=[]
    nonce_keys=set()
    async def numbers(*,user_id,normalized_mobile):
        calls.append((user_id,normalized_mobile))
        return [ORDER] if refs is None else refs
    def claim(n,ttl):
        if n in nonce_keys:return False
        nonce_keys.add(n)
        return True
    async def source_freshness(obj):
        return True if fresh is None else fresh
    app=FastAPI()
    app.include_router(make_whatsapp_sender_orders_router(
        repository=object(),fixed_owner_id="synthetic-owner",
        active_keys={KID:KEY},claim_nonce=claim,
        sender_order_numbers=numbers,source_freshness=source_freshness,
        rate_limit=rate or (lambda _:True),
        now_fn=lambda:NOW, live_stage_reader=live_reader,
    ),prefix="/api")
    return TestClient(app),calls


class SignedSenderOrdersTests(unittest.TestCase):
    def test_single_verified_order_no_customer_details(self):
        client,calls=setup()
        raw=encode(payload())
        with patch("backend.order_engine.whatsapp_sender_orders_route.get_order",
                   new=AsyncMock(return_value=dto(ORDER))) as get:
            resp=client.post(SENDER_ORDERS_PATH,content=raw,headers=headers(raw))
            self.assertEqual(resp.status_code,200)
            self.assertEqual(resp.json(),{
                "schema":"amasi_verified_sender_orders_v1",
                "orders":[{
                    "order_number":ORDER,"stage":"preparing",
                    "stage_description_ar":"الطلب قيد التجهيز.",
                    "eta_verified":False,"order_changes_allowed":False,
                }],
                "more_orders":False,
            })
            self.assertEqual(calls,[("synthetic-owner",PHONE)])
            self.assertEqual(get.await_args.kwargs["user_id"],"synthetic-owner")
            self.assertNotIn("mobile",resp.text)
            self.assertNotIn("phone",resp.text)
            self.assertNotIn("address",resp.text)
        # Same nonce cannot search a second time.
        self.assertEqual(client.post(
            SENDER_ORDERS_PATH,content=raw,headers=headers(raw)
        ).status_code,401)

    def test_stale_source_live_reader_preserves_sender_binding(self):
        live = AsyncMock(return_value={"stage": "preparing",
                                      "stage_description_ar": "الطلب قيد التجهيز."})
        client, _ = setup(fresh=False, live_reader=live)
        order = dto(ORDER)
        raw = encode(payload())
        with patch("backend.order_engine.whatsapp_sender_orders_route.get_order",
                   new=AsyncMock(return_value=order)):
            result = client.post(SENDER_ORDERS_PATH, content=raw, headers=headers(raw))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["orders"][0]["order_number"], ORDER)
        live.assert_awaited_once_with(order, order_number=ORDER, verified_sender=PHONE)
        live.reset_mock()
        client, _ = setup(fresh=False, live_reader=live)
        with patch("backend.order_engine.whatsapp_sender_orders_route.get_order",
                   new=AsyncMock(return_value=dto(ORDER, phone="0550000002"))):
            result = client.post(SENDER_ORDERS_PATH, content=raw, headers=headers(raw))
        self.assertEqual(result.status_code, 404)
        live.assert_not_awaited()

    def test_no_orders_and_multiple_orders_are_bounded(self):
        client,calls=setup(refs=[])
        raw=encode(payload())
        self.assertEqual(client.post(SENDER_ORDERS_PATH,content=raw,
                          headers=headers(raw)).json(),
                         {"schema":"amasi_verified_sender_orders_v1",
                          "orders":[],"more_orders":False})
        refs=["301153281","301153282","301153283","301153284"]
        client,_=setup(refs=refs)
        async def get(*_,**kw):
            return dto(kw["order_number"])
        with patch("backend.order_engine.whatsapp_sender_orders_route.get_order",
                   new=get):
            response=client.post(SENDER_ORDERS_PATH,content=raw,
                                 headers=headers(raw))
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(response.json()["orders"]),3)
        self.assertTrue(response.json()["more_orders"])

    def test_other_buyers_and_stale_order_are_indistinguishably_denied(self):
        raw=encode(payload())
        for fresh,phone in ((True,"0550000002"),(False,"0550000001")):
            with self.subTest(fresh=fresh,phone=phone):
                client,_=setup(fresh=fresh)
                with patch(
                    "backend.order_engine.whatsapp_sender_orders_route.get_order",
                    new=AsyncMock(return_value=dto(ORDER,phone=phone)),
                ):
                    response=client.post(
                        SENDER_ORDERS_PATH,content=raw,headers=headers(raw)
                    )
                self.assertEqual(response.status_code,404)
                self.assertEqual(response.json()["detail"],"verification_required")

    def test_old_order_is_not_auto_revealed_by_sender_lookup(self):
        raw=encode(payload())
        client,_=setup()
        with patch(
            "backend.order_engine.whatsapp_sender_orders_route.get_order",
            new=AsyncMock(return_value=dto(
                ORDER,created_ts=NOW-17*86400)),
        ):
            response=client.post(SENDER_ORDERS_PATH,content=raw,
                                 headers=headers(raw))
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{
            "schema":"amasi_verified_sender_orders_v1",
            "orders":[],"more_orders":False,
        })

    def test_recent_order_can_be_returned_even_with_old_candidate(self):
        old="301153281"
        recent="301153282"
        raw=encode(payload())
        client,_=setup(refs=[old,recent])
        async def read(*_,**kw):
            return dto(kw["order_number"],created_ts=(
                NOW-17*86400 if kw["order_number"]==old else NOW-1000))
        with patch("backend.order_engine.whatsapp_sender_orders_route.get_order",
                   new=read):
            response=client.post(SENDER_ORDERS_PATH,content=raw,
                                 headers=headers(raw))
        self.assertEqual(response.status_code,200)
        self.assertEqual([x["order_number"] for x in response.json()["orders"]],
                         [recent])
        self.assertFalse(response.json()["more_orders"])

    def test_recent_window_checks_exact_age_and_rejects_future_orders(self):
        raw=encode(payload())
        for age,included in ((15*86400-1,True),(15*86400,True),
                             (15*86400+1,False),(-1,False)):
            with self.subTest(age_seconds=age):
                client,_=setup()
                with patch(
                    "backend.order_engine.whatsapp_sender_orders_route.get_order",
                    new=AsyncMock(return_value=dto(ORDER,created_ts=NOW-age)),
                ):
                    response=client.post(SENDER_ORDERS_PATH,content=raw,
                                         headers=headers(raw))
                self.assertEqual(response.status_code,200)
                self.assertEqual(len(response.json()["orders"]),int(included))

    def test_forged_sender_number_cannot_modify_signed_proof(self):
        body=payload()
        body["sender_mobile"]="966550000002"
        raw=encode(body)
        client,calls=setup()
        res=client.post(SENDER_ORDERS_PATH,content=raw,headers=headers(raw))
        self.assertEqual(res.status_code,404)
        self.assertEqual(calls,[])
        self.assertNotIn(PHONE,res.text)

    def test_expired_future_or_foreign_scope_denied(self):
        for edit in ({"attested_at":NOW-61},{"attested_at":NOW+1},
                     {"account_id":2},{"inbox_id":3},
                     {"conversation_id":11},{"message_id":21},
                     {"buyer_proof":"0"*64},{"customer_name":"private"}):
            with self.subTest(edit=edit):
                client,calls=setup()
                body=payload()
                body.update(edit)
                raw=encode(body)
                self.assertEqual(client.post(
                    SENDER_ORDERS_PATH,content=raw,headers=headers(raw)
                ).status_code,404)
                self.assertEqual(calls,[])

    def test_service_signature_and_replay_rejected_before_lookup(self):
        raw=encode(payload())
        for kwargs in ({"signing_key":b"Z"*32},
                       {"path":"/api/internal/whatsapp/order-stage/read"}):
            client,calls=setup()
            self.assertEqual(client.post(
                SENDER_ORDERS_PATH,content=raw,headers=headers(raw,**kwargs)
            ).status_code,401)
            self.assertEqual(calls,[])

    def test_service_and_sender_rate_limiter_fail_closed(self):
        bad=[]
        def rate(bucket):
            bad.append(bucket)
            return not bucket.startswith("sender:")
        client,calls=setup(rate=rate)
        raw=encode(payload())
        self.assertEqual(client.post(
            SENDER_ORDERS_PATH,content=raw,headers=headers(raw)
        ).status_code,429)
        self.assertEqual(calls,[])
        self.assertEqual(len(bad),2)
        self.assertTrue(all(len(b)<=64 for b in bad))
        self.assertNotIn(PHONE,":".join(bad))

    def test_missing_sender_index_result_fails_closed(self):
        for rows in ([None], [ORDER,ORDER], ["other"], [ORDER]*5):
            with self.subTest(rows=rows):
                client,_=setup(refs=rows)
                raw=encode(payload())
                self.assertEqual(client.post(
                    SENDER_ORDERS_PATH,content=raw,headers=headers(raw)
                ).status_code,404)

    def test_invalid_configuration_fails_without_route(self):
        with self.assertRaises(ValueError):
            make_whatsapp_sender_orders_router(
                repository=object(),fixed_owner_id="",
                active_keys={KID:KEY},claim_nonce=lambda *a:True,
                sender_order_numbers=lambda **kw:[],
                source_freshness=lambda _:True,
            )


class FakeCursor:
    def __init__(self,rows):self.rows=rows;self.sorted=None;self.limited=None
    def sort(self,sort):self.sorted=sort;return self
    def limit(self,num):self.limited=num;return self
    def max_time_ms(self,ms):self.max_duration_ms=ms;return self
    def __aiter__(self):
        async def iterator():
            for row in self.rows[:self.limited]:yield row
        return iterator()


class FakeCollection:
    def __init__(self,rows):self.rows=rows;self.query=None;self.projection=None
    def find(self,query,projection):
        self.query=query;self.projection=projection
        self.cursor=FakeCursor(self.rows)
        return self.cursor


class BoundedSenderLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_mobile_owner_and_hard_candidate_limit(self):
        collection=FakeCollection([
            {"order_number":"301153281"},{"order_number":"301153282"},
            {"order_number":"301153283"},{"order_number":"301153284"},
            {"order_number":"301153285"},
        ])
        results=await MongoSenderOrderNumbers(
            collection,now_fn=lambda:NOW
        )(user_id="synthetic-owner",normalized_mobile=PHONE)
        self.assertEqual(results,[
            "301153281","301153282","301153283","301153284",
        ])
        self.assertIn("customer_mobile",str(collection.query))
        self.assertNotIn("email",str(collection.query))
        today=datetime.fromtimestamp(NOW,ZoneInfo("Asia/Riyadh")).date()
        self.assertEqual(set(collection.query), {"$or"})
        self.assertEqual(len(collection.query["$or"]), 3)
        for branch in collection.query["$or"]:
            self.assertEqual(branch["user_id"],"synthetic-owner")
            self.assertEqual(branch["raw_by_source.salla_direct"], {"$exists":True})
            self.assertEqual(branch["order_date"],{
                "$gte":(today-timedelta(days=15)).isoformat(),
                "$lt":(today+timedelta(days=1)).isoformat(),
            })
        self.assertEqual(collection.projection,{"_id":0,"order_number":1})
        self.assertEqual(collection.cursor.limited,MAX_CANDIDATES)
        self.assertEqual(collection.cursor.max_duration_ms,1500)

    async def test_automatic_search_does_not_include_older_orders(self):
        """Only the 15-day window is in Mongo query; known IDs use other route."""
        today=datetime.fromtimestamp(NOW,ZoneInfo("Asia/Riyadh")).date()
        boundary=(today-timedelta(days=15)).isoformat()
        older=(today-timedelta(days=16)).isoformat()
        class DateAwareCollection(FakeCollection):
            def find(self,query,projection):
                self.query=query
                self.projection=projection
                low=query["$or"][0]["order_date"]["$gte"]
                high=query["$or"][0]["order_date"]["$lt"]
                rows=[{"order_number":row["order_number"]}
                      for row in self.rows
                      if low<=row["order_date"]<high]
                self.cursor=FakeCursor(rows)
                return self.cursor
        rows=[
            {"order_number":"301153281","order_date":older},
            {"order_number":"301153282","order_date":boundary},
            {"order_number":"301153283","order_date":today.isoformat()},
        ]
        db=DateAwareCollection(rows)
        result=await MongoSenderOrderNumbers(
            db,now_fn=lambda:NOW
        )(user_id="synthetic-owner",normalized_mobile=PHONE)
        self.assertEqual(result,["301153282","301153283"])
        for branch in db.query["$or"]:
            self.assertEqual(branch["order_date"]["$gte"],boundary)
            self.assertEqual(branch["order_date"]["$lt"],
                             (today+timedelta(days=1)).isoformat())

    async def test_invalid_clock_never_scans_orders(self):
        db=FakeCollection([])
        with self.assertRaises(ValueError):
            await MongoSenderOrderNumbers(db,now_fn=lambda:None)(
                user_id="synthetic-owner",normalized_mobile=PHONE)
        self.assertIsNone(db.query)

    async def test_phone_and_candidate_validation(self):
        for phone in ("wrong","0550000001","",None):
            collection=FakeCollection([])
            with self.subTest(phone=phone),self.assertRaises(ValueError):
                await MongoSenderOrderNumbers(collection)(
                    user_id="synthetic-owner",normalized_mobile=phone)
        collection=FakeCollection([{"order_number":"bad"}])
        with self.assertRaises(ValueError):
            await MongoSenderOrderNumbers(collection)(
                user_id="synthetic-owner",normalized_mobile=PHONE)


class SenderLookupMountFlagTests(unittest.TestCase):
    def test_new_sender_lookup_is_default_off(self):
        import os
        from unittest.mock import patch
        from backend.order_engine.whatsapp_stage_mount import mount_if_enabled
        flags={
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED":"0",
            "AMASI_WHATSAPP_SENDER_ORDERS_ENABLED":"0",
        }
        with patch.dict(os.environ,flags,clear=False):
            self.assertFalse(mount_if_enabled(object(),object()))

    def test_sender_lookup_cannot_mount_without_attested_stage_mode(self):
        import os
        from unittest.mock import patch
        from backend.order_engine.whatsapp_stage_mount import mount_if_enabled
        flags={
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED":"0",
            "AMASI_WHATSAPP_SENDER_ORDERS_ENABLED":"1",
        }
        with patch.dict(os.environ,flags,clear=False):
            with self.assertRaisesRegex(
                RuntimeError,"sender_orders_requires_attested_stage"
            ):
                mount_if_enabled(object(),object())


if __name__=="__main__":
    unittest.main()
