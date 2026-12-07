"""Real local Mongo acceptance of derived cache update/read semantics.

No production connection: the fixture URI is exactly loopback and the database
is unique per test. Source records are synthetic, no provider or order writes.
"""
import asyncio
import os
import unittest
from datetime import timedelta
from uuid import uuid4

if __package__:
    from .test_whatsapp_product_commercial_cache import NOW, inputs
    from .test_whatsapp_product_commercial_dashboard import saved
    from .test_whatsapp_product_commercial_inventory import meta, evidence, alias
    from .whatsapp_product_commercial_cache import (
        COLLECTION, _owner_key, _closed_day, publish_completed_facts, read_product_advisory,
    )
    from .whatsapp_product_dashboard_projection import JOBS, publish_saved_product_card
    from .whatsapp_product_inventory_projection import publish_completed_stock
else:
    from test_whatsapp_product_commercial_cache import NOW, inputs
    from test_whatsapp_product_commercial_dashboard import saved
    from test_whatsapp_product_commercial_inventory import meta, evidence, alias
    from whatsapp_product_commercial_cache import (
        COLLECTION, _owner_key, _closed_day, publish_completed_facts, read_product_advisory,
    )
    from whatsapp_product_dashboard_projection import JOBS, publish_saved_product_card
    from whatsapp_product_inventory_projection import publish_completed_stock

URI = os.environ.get("WA_PRODUCT_TEST_MONGO_URI")


@unittest.skipUnless(URI, "disposable Mongo fixture not configured")
class RealMongoCacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if URI != "mongodb://127.0.0.1:27017":
            raise AssertionError("only disposable loopback Mongo permitted")
        from pymongo import AsyncMongoClient
        self.client = AsyncMongoClient(URI, serverSelectionTimeoutMS=3000)
        self.db = self.client["wa_product_fixture_" + uuid4().hex]
        self.collection = self.db[COLLECTION]
        await self.client.admin.command("ping")

    async def asyncTearDown(self):
        if hasattr(self, "db"):
            await self.client.drop_database(self.db.name)
        if hasattr(self, "client"):
            await self.client.close()

    async def advice(self, owner="fixture-owner", now=NOW, ids=None):
        return await read_product_advisory(self.collection, owner_id=owner,
                                           product_ids=ids or ["123"], now=now)

    async def test_atomic_history_and_native_dashboard_numeric_key_projection(self):
        card = saved()
        await self.db[JOBS].insert_one(card)
        args = inputs()
        self.assertEqual(await publish_saved_product_card(
            self.db, owner="fixture-owner", key=card["_id"], generation=card["generation"], now=NOW),
            "published_or_unchanged")
        first = (await self.advice())["products"][0]
        self.assertEqual(first["reported_30d_margin_before_other_costs"], "positive")
        self.assertEqual(first["recent_sales_rate"], "unknown")
        # Atomic replacement preserves dashboard observation and rejects older history.
        await publish_completed_facts(self.collection, **args)
        merged = (await self.advice())["products"][0]
        self.assertEqual(merged["recent_sales_rate"], "higher_recent_rate")
        self.assertEqual(merged["reported_30d_margin_before_other_costs"], "positive")
        old = dict(args, history_as_of=NOW-timedelta(seconds=10))
        await publish_completed_facts(self.collection, **old)
        raw = await self.collection.find_one({"_id":_owner_key("fixture-owner",_closed_day(NOW))})
        self.assertEqual(raw["history_as_of"], NOW.replace(tzinfo=None))
        self.assertEqual(await self.advice(owner="another-owner"), {"status":"unavailable","products":[]})
        self.assertEqual(await self.advice(ids=["999"]), {"status":"unavailable","products":[]})

    async def test_concurrent_history_and_dashboard_writes_preserve_both(self):
        card = saved()
        await self.db[JOBS].insert_one(card)
        await asyncio.gather(
            publish_completed_facts(self.collection, **inputs()),
            publish_saved_product_card(self.db,owner="fixture-owner",key=card["_id"],
                                       generation=card["generation"],now=NOW))
        rows = (await self.advice())["products"]
        self.assertEqual(rows[0]["recent_sales_rate"],"higher_recent_rate")
        self.assertEqual(rows[0]["reported_30d_margin_before_other_costs"],"positive")

    async def test_inventory_generation_fence_and_independent_expiry(self):
        card = saved()
        await self.db[JOBS].insert_one(card)
        await publish_saved_product_card(self.db,owner="fixture-owner",key=card["_id"],
                                         generation=card["generation"],now=NOW)
        self.assertEqual(await publish_completed_stock(self.db,owner="fixture-owner",meta=meta(),
                           pages=[[evidence()]],alias=alias,now=NOW),"updated")
        self.assertEqual((await self.advice())["products"][0]["physical_stock_signal"],"observed_positive")
        self.assertEqual((await self.advice(now=NOW+timedelta(minutes=11)))["products"][0]["physical_stock_signal"],"unknown")
        # A replacement card generation cannot reuse stock bound to its predecessor.
        card["generation"]="c"*32
        card["generated_at"]=NOW+timedelta(minutes=1)
        await self.db[JOBS].replace_one({"_id":card["_id"]},card)
        await publish_saved_product_card(self.db,owner="fixture-owner",key=card["_id"],
                                         generation=card["generation"],now=NOW+timedelta(minutes=1))
        self.assertEqual((await self.advice(now=NOW+timedelta(minutes=1)))["products"][0]["physical_stock_signal"],"unknown")

    async def test_payment_observation_unique_binding_and_fixed_retention(self):
        if __package__:
            from .whatsapp_payment_observation_journal import install_observation_indexes, save_observation
            from .test_whatsapp_product_commercial_payment_journal import observation, result
        else:
            from whatsapp_payment_observation_journal import install_observation_indexes, save_observation
            from test_whatsapp_product_commercial_payment_journal import observation, result
        c=self.db["wa_assisted_payment_observations_v1"]
        await install_observation_indexes(c)
        # Use current fixture time for TTL, not the historical commercial test clock.
        from datetime import datetime, timezone
        start=datetime.now(timezone.utc)
        first=observation(observed_at=start,result=result(payment_state="pending"))
        self.assertEqual(await save_observation(c,first),"recorded")
        second=observation(observed_at=start+timedelta(seconds=2))
        self.assertEqual(await save_observation(c,second),"recorded")
        await save_observation(c,first)
        await save_observation(c,observation(observed_at=start+timedelta(seconds=3),intent_id="other-intent"))
        await save_observation(c,observation(observed_at=start+timedelta(seconds=3),
                                            result=result(salla_order_id=999)))
        self.assertEqual(await c.count_documents({}),1)
        saved=await c.find_one({"_id":first["_id"]})
        self.assertEqual(saved["payment_observation"],"paid")
        self.assertEqual(saved["expires_at"],(start+timedelta(days=90)).replace(
                         tzinfo=None,microsecond=(start.microsecond//1000)*1000))
        self.assertFalse(saved["retained_outcome_verified"])

    async def test_native_catalog_stock_survives_history_and_clears_with_new_empty_scope(self):
        if __package__:
            from .whatsapp_product_inventory_projection import publish_native_catalog_stock
        else:
            from whatsapp_product_inventory_projection import publish_native_catalog_stock
        result=await publish_native_catalog_stock(self.db,owner="fixture-owner",identities={"123":"m1"},
            meta=meta(),pages=[[evidence()]],alias=alias,now=NOW)
        self.assertEqual(result,"published_or_unchanged")
        first=(await self.advice())["products"][0]
        self.assertEqual(first["sales_history_basis"],"native_inventory_only_not_sales")
        await publish_completed_facts(self.collection,**inputs())
        merged=(await self.advice())["products"][0]
        self.assertEqual(merged["physical_stock_basis"],"native_catalog_inventory_observation_not_saleability")
        self.assertEqual(merged["recent_sales_rate"],"higher_recent_rate")
        newer=NOW+timedelta(minutes=1)
        md=meta(observed_at=newer.isoformat(),generation="c"*32)
        await publish_native_catalog_stock(self.db,owner="fixture-owner",identities={},
                    meta=md,pages=[[evidence()]],alias=alias,now=newer)
        raw=await self.collection.find_one({"_id":_owner_key("fixture-owner",_closed_day(NOW))})
        self.assertEqual(raw["catalog_stock"]["products"],{})

    async def test_payment_observation_report_owner_scope_real_index(self):
        if __package__:
            from .whatsapp_payment_observation_journal import install_observation_indexes, save_observation, COLLECTION
            from .whatsapp_payment_observation_report import install_report_index, read_observation_report
            from .test_whatsapp_product_commercial_payment_journal import observation, result, SECRET
        else:
            from whatsapp_payment_observation_journal import install_observation_indexes, save_observation, COLLECTION
            from whatsapp_payment_observation_report import install_report_index, read_observation_report
            from test_whatsapp_product_commercial_payment_journal import observation, result, SECRET
        from datetime import datetime, timezone
        current=datetime.now(timezone.utc)
        c=self.db[COLLECTION]
        await install_observation_indexes(c)
        await install_report_index(c)
        first=current-timedelta(hours=1)
        for data in (observation(observed_at=first),
                     observation(observed_at=first,intent_id="other",result=result(salla_order_id=999,payment_state="partial")),
                     observation(observed_at=first,owner="another-owner")):
            self.assertEqual(await save_observation(c,data),"recorded")
        report=await read_observation_report(self.db,secret=SECRET,owner="fixture-owner",days=7,now=current)
        self.assertEqual(report["observed_created_orders"],2)
        self.assertEqual(report["payment_states"],{"paid":1,"partial":1,"pending":0})
        self.assertIsNone(report["conversion_percent"])
        other=await read_observation_report(self.db,secret=SECRET,owner="another-owner",days=7,now=current)
        self.assertEqual(other["observed_created_orders"],1)

    async def test_native_payment_refresh_keeps_binding_and_expiry(self):
        if __package__:
            from .whatsapp_payment_observation_journal import install_observation_indexes, save_observation, COLLECTION
            from .whatsapp_payment_observation_refresh import refresh_existing_observation
            from .test_whatsapp_product_commercial_payment_journal import observation, result, SECRET
        else:
            from whatsapp_payment_observation_journal import install_observation_indexes, save_observation, COLLECTION
            from whatsapp_payment_observation_refresh import refresh_existing_observation
            from test_whatsapp_product_commercial_payment_journal import observation, result, SECRET
        from datetime import datetime,timezone
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        start=datetime.now(timezone.utc).replace(microsecond=0)
        c=self.db[COLLECTION]
        await install_observation_indexes(c)
        first=observation(observed_at=start,result=result(payment_state="pending"))
        self.assertEqual(await save_observation(c,first),"recorded")
        env={"AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED":"1",
             "AMASI_WHATSAPP_OUTCOME_OWNER_ID":"fixture-owner",
             "AMASI_WHATSAPP_OUTCOME_KEY_HEX":SECRET.hex()}
        loader=AsyncMock(return_value=SimpleNamespace(order_id="123",order_number="456"))
        args=dict(item={"user_id":"fixture-owner","order_number":"456","event":{
                  "event":"order.payment.updated","data":{"id":123,"reference_id":456}}},
                  load_order=loader,environ=env,now=start+timedelta(seconds=2),
                  payment_evidence=lambda _:{"payment_state":"paid","payment_state_verified":True})
        self.assertEqual(await refresh_existing_observation(self.db,**args),"updated")
        self.assertEqual(await refresh_existing_observation(self.db,**dict(args,now=start)),"unchanged")
        row=await c.find_one({"_id":first["_id"]})
        self.assertEqual(row["payment_observation"],"paid")
        self.assertEqual(row["opportunity_ref"],first["opportunity_ref"])
        self.assertEqual(row["expires_at"],(start+timedelta(days=90)).replace(tzinfo=None))
        self.assertFalse(row["retained_outcome_verified"])
        self.assertEqual(await c.count_documents({}),1)
