"""Pending-review eligibility survives source coalescing, using real MongoDB."""
import asyncio
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from fulfillment_v2_routes import (
    _persist_order_inventory_reservations,
    build_order_fulfillment_decision,
)
from inventory_order_intake import run_once
from inventory_order_reconciliation import reconcile_order_inventory
from order_engine.repository import MongoOrderRepository
from order_engine.service import get_order


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires disposable replica set")
class InventoryPendingReviewTransition(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        await InventoryIntakePipeline.asyncSetUp(self)

    async def asyncTearDown(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        await InventoryIntakePipeline.asyncTearDown(self)

    def payload(self, **values):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        return InventoryIntakePipeline.payload(self, **values)

    async def source(self, raw):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        return await InventoryIntakePipeline.source(self, raw)

    async def balance(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        return await InventoryIntakePipeline.balance(self)

    async def order(self):
        return await get_order(MongoOrderRepository(self.db), user_id="owner", order_number="order")

    async def assert_current_hold(self, quantity, revision):
        self.assertEqual(await self.balance(), (100, quantity, 100 - quantity))
        holds = await self.db.mezan_inventory_reservations_v2.find({"status": "active"}).to_list(10)
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0]["source_revision"], revision)
        self.assertEqual(holds[0]["reserved_quantity"], quantity)
        self.assertEqual(holds[0].get("issued_quantity", 0), 0)
        decision = await self.db.mezan_fulfillment_decisions_v2.find_one({"order_number": "order"})
        self.assertEqual(decision["inventory_source_fence"]["source_revision"], revision)
        self.assertEqual(await self.db.warehouse_location_events.count_documents({"event_type": "inventory_issue"}), 0)
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)

    async def test_processing_before_first_worker_reserves_and_keeps_shipping_blocker(self):
        await self.source(self.payload(status="pending_review"))
        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(status="processing"))

        result = await run_once(self.db, limit=1)
        self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 1, 0))
        await self.assert_current_hold(2, 2)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["inventory_order_intake"]["pending_review_entry"]["source_revision"], 1)
        decision = await build_order_fulfillment_decision(self.db, user_id="owner", order=await self.order())
        self.assertFalse(decision["ready_to_ship"])
        self.assertIn("shipping_address_incomplete", decision["blockers"])
        self.assertNotIn("inventory_commitment_incomplete", decision["blockers"])
        self.assertEqual(await self.balance(), (100, 2, 98))

    async def test_coalesced_processing_quantity_edit_uses_current_quantity(self):
        await self.source(self.payload(quantity=2))
        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(quantity=5, status="processing"))

        result = await run_once(self.db, limit=1)
        self.assertEqual(result["retry"], 0)
        await self.assert_current_hold(5, 2)

    async def test_unknown_unpaid_and_abandoned_initial_orders_do_not_enroll(self):
        for index, status in enumerate(("unknown_provider_state", "pending_payment", "abandoned")):
            with self.subTest(status=status):
                number = "ineligible-" + str(index)
                await self.source(self.payload(number=number, status=status, payment_method="bank_transfer"))
                source = await self.db.unified_orders.find_one({"order_number": number})
                self.assertNotIn("inventory_order_intake", source)

        self.assertEqual((await run_once(self.db))["claimed"], 0)
        self.assertEqual(await self.balance(), (100, 0, 100))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({}), 0)
        self.assertEqual(await self.db.mezan_fulfillment_decisions_v2.count_documents({}), 0)

    async def test_pending_payment_slug_wins_over_pending_review_display_name(self):
        raw = self.payload(status="pending_payment", payment_method="bank_transfer")
        raw["status"]["name"] = "under_review"
        await self.source(raw)

        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertNotIn("inventory_order_intake", source)
        self.assertEqual((await run_once(self.db))["claimed"], 0)
        self.assertEqual(await self.balance(), (100, 0, 100))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({}), 0)

    async def test_cancellation_superseding_before_first_worker_leaves_no_hold_or_issue(self):
        await self.source(self.payload())
        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(status="canceled"))

        result = await run_once(self.db, limit=1)
        self.assertEqual(result["retry"], 0)
        self.assertEqual(await self.balance(), (100, 0, 100))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({"status": "active"}), 0)
        self.assertEqual(await self.db.warehouse_location_events.count_documents({"event_type": "inventory_issue"}), 0)
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["inventory_order_intake"]["state"], "retired")
        self.assertNotIn("first_reserved_at", source["inventory_order_intake"])

    async def test_processing_after_initial_hold_retains_current_revision_hold(self):
        await self.source(self.payload())
        self.assertEqual((await run_once(self.db, limit=1))["retry"], 0)
        await self.assert_current_hold(2, 1)

        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(status="processing"))
        self.assertEqual((await run_once(self.db, limit=1))["retry"], 0)
        await self.assert_current_hold(2, 2)

    async def test_future_pending_entry_cannot_authorize_first_hold_or_fulfillment(self):
        await self.source(self.payload())
        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(status="processing"))
        await self.db.unified_orders.update_one({"order_number": "order"}, {"$set": {
            "inventory_order_intake.pending_review_entry.source_revision": 3}})

        result = await reconcile_order_inventory(self.db, user_id="owner", order_number="order", source_revision=2)
        self.assertEqual(result["status"], "outside_intake")
        self.assertEqual(await self.balance(), (100, 0, 100))
        decision = await build_order_fulfillment_decision(self.db, user_id="owner", order=await self.order())
        self.assertFalse(decision["ready_to_ship"])
        self.assertIn("inventory_commitment_incomplete", decision["blockers"])
        with self.assertRaises(HTTPException) as raised:
            await _persist_order_inventory_reservations(self.db, user_id="owner", order_number="order", lines=[])
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(raised.exception.detail["code"], "inventory_commitment_incomplete")
        self.assertEqual(await self.balance(), (100, 0, 100))

    async def test_paused_source_advancement_preserves_entry_for_resume(self):
        await self.source(self.payload())
        self.stamp = "2027-01-01T02:00:00+00:00"
        with patch.dict(os.environ, {"MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "false"}):
            await self.source(self.payload(quantity=5, status="processing"))
            result = await run_once(self.db)
            self.assertTrue(result["disabled"])
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(await self.balance(), (100, 0, 100))
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["inventory_order_intake"]["source_revision"], 2)
        self.assertEqual(source["inventory_order_intake"]["pending_review_entry"]["source_revision"], 1)
        self.assertEqual((await run_once(self.db, limit=1))["retry"], 0)
        await self.assert_current_hold(5, 2)

    async def test_older_pending_receipt_wakes_latest_processing_without_resetting_claim(self):
        self.stamp = "2027-01-01T02:00:00+00:00"
        latest = self.payload(quantity=5, status="processing")
        await self.source(latest)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertNotIn("inventory_order_intake", source)
        self.stamp = "2027-01-01T01:00:00+00:00"
        earlier = self.payload(quantity=2, status="pending_review")
        await self.source(earlier)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["raw_by_source"]["salla_direct"], latest)
        self.assertEqual(source["g47_salla_snapshot"]["revision"], 1)
        self.assertEqual(source["inventory_order_intake"]["source_revision"], 1)

        claimed, proceed = asyncio.Event(), asyncio.Event()

        async def held_processor(db, **values):
            claimed.set()
            await proceed.wait()
            return await reconcile_order_inventory(db, **values)

        worker = asyncio.create_task(run_once(self.db, limit=1, processor=held_processor))
        try:
            await asyncio.wait_for(claimed.wait(), 5)
            before = await self.db.unified_orders.find_one({"order_number": "order"})
            self.assertEqual(before["inventory_order_intake"]["state"], "processing")
            await self.source(earlier)
            replayed = await self.db.unified_orders.find_one({"order_number": "order"})
            self.assertEqual(replayed["inventory_order_intake"], before["inventory_order_intake"])
            self.assertEqual(replayed["raw_by_source"]["salla_direct"], latest)
        finally:
            proceed.set()
            result = await asyncio.wait_for(worker, 10)
        self.assertEqual((result["done"], result["retry"], result["claim_lost"]), (1, 0, 0))
        await self.assert_current_hold(5, 1)

        completed = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertIn("first_reservation_latency_ms", completed["inventory_order_intake"])
        await self.source(earlier)
        replayed = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(replayed["inventory_order_intake"], completed["inventory_order_intake"])
        self.assertEqual(replayed["g47_salla_snapshot"], completed["g47_salla_snapshot"])
        self.assertEqual((await run_once(self.db, limit=1))["claimed"], 0)
        await self.assert_current_hold(5, 1)

    async def test_verified_earlier_pending_entry_keeps_payment_and_abandoned_commitments(self):
        for index, status in enumerate(("pending_payment", "abandoned")):
            with self.subTest(status=status):
                number = "continuing-" + str(index)
                self.stamp = "2027-01-01T02:00:00+00:00"
                latest = self.payload(number=number, quantity=3, status=status, payment_method="bank_transfer")
                await self.source(latest)
                source = await self.db.unified_orders.find_one({"order_number": number})
                self.assertNotIn("inventory_order_intake", source)

                self.stamp = "2027-01-01T01:00:00+00:00"
                await self.source(self.payload(number=number, quantity=1, status="pending_review"))
                result = await run_once(self.db, limit=1)
                self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 1, 0))
                hold = await self.db.mezan_inventory_reservations_v2.find_one({
                    "order_number": number, "status": "active"})
                self.assertEqual(hold["reserved_quantity"], 3)
                self.assertEqual(hold["source_revision"], 1)
                source = await self.db.unified_orders.find_one({"order_number": number})
                self.assertEqual(source["raw_by_source"]["salla_direct"], latest)
                reserved = 3 * (index + 1)
                self.assertEqual(await self.balance(), (100, reserved, 100 - reserved))

                order = await get_order(MongoOrderRepository(self.db), user_id="owner", order_number=number)
                decision = await build_order_fulfillment_decision(self.db, user_id="owner", order=order)
                self.assertFalse(decision["ready_to_ship"])
                self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)
                self.assertEqual(await self.db.warehouse_location_events.count_documents({"event_type": "inventory_issue"}), 0)
