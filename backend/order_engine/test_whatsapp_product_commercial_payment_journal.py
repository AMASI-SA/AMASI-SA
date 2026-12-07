import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

if __package__:
    from .whatsapp_payment_observation_journal import (
        COLLECTION, TTL_INDEX, OPPORTUNITY_INDEX, build_observation,
        save_observation, capture_verified_checkout, install_observation_indexes,
    )
else:
    from whatsapp_payment_observation_journal import (
        COLLECTION, TTL_INDEX, OPPORTUNITY_INDEX, build_observation,
        save_observation, capture_verified_checkout, install_observation_indexes,
    )

NOW=datetime(2026,12,7,19,tzinfo=timezone.utc)
SECRET=b"x"*32

def result(**changes):
    return dict({"salla_order_id":123,"reference_id":456,"payment_state":"paid",
                 "payment_state_verified":True,"checkout_url":"synthetic-private-url"},**changes)

def observation(**changes):
    args=dict(secret=SECRET,owner="fixture-owner",intent_id="fixture-intent",
              result=result(),observed_at=NOW)
    args.update(changes)
    return build_observation(**args)

def indexes():
    return {TTL_INDEX:{"key":[("expires_at",1)],"expireAfterSeconds":0},
            OPPORTUNITY_INDEX:{"key":[("opportunity_ref",1)],"unique":True}}

def collection():
    return SimpleNamespace(index_information=AsyncMock(return_value=indexes()),
                           create_index=AsyncMock(),update_one=AsyncMock())

class PaymentObservationJournalTests(unittest.IsolatedAsyncioTestCase):
    def test_payment_observation_is_not_sale_or_profit(self):
        row=observation()
        self.assertEqual(row["payment_observation"],"paid")
        self.assertFalse(row["retained_outcome_verified"])
        self.assertFalse(row["contribution_verified"])
        self.assertNotIn("fixture-intent",str(row))
        self.assertNotIn("synthetic-private-url",str(row))
        self.assertNotIn("reference_id",row)
        self.assertNotEqual(row["_id"],observation(owner="other")["_id"])
        self.assertEqual(row,observation())

    def test_no_unverified_or_manual_guess(self):
        for changes in ({"payment_state_verified":False},{"payment_state":"unknown"},
                        {"reference_id":None},{"salla_order_id":True}):
            self.assertIsNone(observation(result=result(**changes)))

    async def test_indexes_required_and_fixed_expiry(self):
        c=collection()
        c.index_information.return_value={}
        self.assertEqual(await save_observation(c,observation()),"unavailable")
        c.update_one.assert_not_awaited()
        c.index_information.return_value=indexes()
        self.assertEqual(await save_observation(c,observation()),"recorded")
        query,update=c.update_one.await_args.args
        self.assertEqual(query["_id"],observation()["_id"])
        self.assertEqual(query["opportunity_ref"],observation()["opportunity_ref"])
        self.assertEqual(query["$or"][0]["observed_at"]["$lt"],NOW)
        self.assertEqual(update["$setOnInsert"]["expires_at"],NOW+timedelta(days=90))
        self.assertNotIn("expires_at",update["$set"])
        c.create_index.assert_not_awaited()

    async def test_migration_separate(self):
        c=collection()
        await install_observation_indexes(c)
        self.assertEqual(c.create_index.await_count,2)
        c.update_one.assert_not_awaited()

    async def test_default_off_cross_owner_and_secret_reuse(self):
        c=collection()
        env={"AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED":"1",
             "AMASI_WHATSAPP_OUTCOME_OWNER_ID":"fixture-owner",
             "AMASI_WHATSAPP_OUTCOME_KEY_HEX":SECRET.hex()}
        kwargs=dict(owner="fixture-owner",intent_id="fixture-intent",result=result(),
                    observed_at=NOW,checkout_secret=b"y"*32)
        db={COLLECTION:c}
        self.assertEqual(await capture_verified_checkout(db,environ={},**kwargs),"skipped")
        self.assertEqual(await capture_verified_checkout(db,environ=env,**dict(kwargs,owner="other")),"skipped")
        self.assertEqual(await capture_verified_checkout(db,environ=env,**dict(kwargs,checkout_secret=SECRET)),"unavailable")
        c.update_one.assert_not_awaited()
        self.assertEqual(await capture_verified_checkout(db,environ=env,**kwargs),"recorded")
        c.update_one.assert_awaited_once()

    async def test_no_retry_on_storage_failure(self):
        c=collection()
        c.update_one.side_effect=RuntimeError("synthetic")
        self.assertEqual(await save_observation(c,observation()),"unavailable")
        c.update_one.assert_awaited_once()
