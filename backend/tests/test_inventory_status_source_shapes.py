"""Source status variants retain pending-review intent through real MongoDB."""
from copy import deepcopy
import os
import unittest

from fulfillment_v2_routes import (
    _consume_order_inventory_reservations,
    persist_component_source_snapshot,
)
from inventory_order_intake import run_once
from inventory_order_reconciliation import intake_status, owns_order_inventory
from order_engine.repository import MongoOrderRepository
from order_engine.service import get_order
from salla_integration.sync import _salla_order_to_doc


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires disposable replica set")
class InventoryStatusSourceShapes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        await InventoryIntakePipeline.asyncSetUp(self)

    async def asyncTearDown(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        await InventoryIntakePipeline.asyncTearDown(self)

    def payload(self, **values):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        return InventoryIntakePipeline.payload(self, **values)

    async def balance(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        return await InventoryIntakePipeline.balance(self)

    async def source(self, raw):
        # Use the actual normalized producer, including its empty root status
        # for a top-level status_slug. The DTO is then read through Mongo's
        # repository, whose current_status may differ from raw.status.slug.
        document = _salla_order_to_doc(deepcopy(raw))
        number = document["order_number"]

        async def persist(scoped):
            result = await scoped.unified_orders.update_one(
                {"user_id": "owner", "order_number": number},
                {"$set": {**deepcopy(document), "user_id": "owner",
                          "raw_by_source.salla_direct": deepcopy(raw)}}, upsert=True,
            )
            return {"created": bool(result.upserted_id)}

        return await persist_component_source_snapshot(
            self.db, user_id="owner", order_number=number, payload=raw,
            persist=persist, allow_inventory_intake=True, allow_delivery_observation=False,
        )

    async def canonical(self, number="order"):
        return await get_order(MongoOrderRepository(self.db), user_id="owner", order_number=number)

    def review_payload(self, shape, **values):
        raw = self.payload(**values)
        if shape == "top_level":
            raw.pop("status")
            raw["status_slug"] = "under_review"
        else:
            raw["status"] = {"slug": "custom_review_parent", "name": "بانتظار المراجعة"}
        return raw

    async def assert_hold(self, quantity, revision):
        self.assertEqual(await self.balance(), (100, quantity, 100 - quantity))
        holds = await self.db.mezan_inventory_reservations_v2.find({"status": "active"}).to_list(10)
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0]["source_revision"], revision)
        self.assertEqual(holds[0]["reserved_quantity"], quantity)
        self.assertEqual(holds[0].get("issued_quantity", 0), 0)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["inventory_order_intake"]["pending_review_entry"]["source_revision"], 1)
        self.assertEqual(await self.db.warehouse_location_events.count_documents({"event_type": "inventory_issue"}), 0)
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)

    async def test_top_level_review_slug_enrolls_and_reserves_from_actual_producer(self):
        await self.source(self.review_payload("top_level"))
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["order_status"], "")
        self.assertEqual(source["order_status_slug"], "")
        self.assertEqual(intake_status(await self.canonical()), "pending_review")
        self.assertEqual(source["inventory_order_intake"]["source_revision"], 1)
        result = await run_once(self.db, limit=1)
        self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 1, 0))
        await self.assert_hold(2, 1)

    async def test_custom_slug_with_explicit_review_native_label_enrolls(self):
        await self.source(self.review_payload("custom"))
        order = await self.canonical()
        self.assertEqual(order.status, "custom_review_parent")
        self.assertEqual(order.status_native, "بانتظار المراجعة")
        self.assertEqual(intake_status(order), "pending_review")
        self.assertEqual(await owns_order_inventory(self.db, user_id="owner", order_number="order"), True)
        result = await run_once(self.db, limit=1)
        self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 1, 0))
        await self.assert_hold(2, 1)

    async def test_known_nonreview_parents_reject_misleading_review_label(self):
        for index, status in enumerate(("pending_payment", "processing")):
            with self.subTest(status=status):
                number = "not-review-" + str(index)
                raw = self.payload(number=number, payment_method="bank_transfer")
                raw["status"] = {"slug": status, "name": "بانتظار المراجعة"}
                await self.source(raw)
                source = await self.db.unified_orders.find_one({"order_number": number})
                self.assertEqual(source["order_status"], "بانتظار المراجعة")
                self.assertEqual(source["order_status_slug"], status)
                self.assertEqual(intake_status(await self.canonical(number)), "outside_intake")
                self.assertNotIn("inventory_order_intake", source)
                self.assertFalse(await owns_order_inventory(self.db, user_id="owner", order_number=number))
                self.assertEqual((await run_once(self.db, limit=1))["claimed"], 0)
        self.assertEqual(await self.balance(), (100, 0, 100))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({}), 0)
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)

    async def assert_coalesced_current_quantity(self, shape):
        await self.source(self.review_payload(shape, quantity=2))
        self.stamp = "2027-01-01T02:00:00+00:00"
        latest = self.payload(quantity=5, status="processing")
        await self.source(latest)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["raw_by_source"]["salla_direct"], latest)
        self.assertEqual(source["inventory_order_intake"]["source_revision"], 2)
        self.assertEqual(intake_status(await self.canonical()), "outside_intake")
        result = await run_once(self.db, limit=1)
        self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 1, 0))
        await self.assert_hold(5, 2)
        self.assertEqual((await run_once(self.db, limit=1))["claimed"], 0)

    async def test_top_level_review_then_processing_reserves_current_quantity(self):
        await self.assert_coalesced_current_quantity("top_level")

    async def test_custom_review_then_processing_reserves_current_quantity(self):
        await self.assert_coalesced_current_quantity("custom")

    async def test_custom_review_does_not_adopt_order_before_creation_cutoff(self):
        self.created = "2026-12-30T23:59:59+00:00"
        await self.source(self.review_payload("custom"))
        self.assertEqual(intake_status(await self.canonical()), "pending_review")
        self.assertFalse(await owns_order_inventory(self.db, user_id="owner", order_number="order"))
        result = await run_once(self.db, limit=1)
        self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 0, 1))
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["inventory_order_intake"]["last_error_code"], "inventory_historical_order_requires_review")
        self.assertEqual(await self.balance(), (100, 0, 100))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({}), 0)

    async def test_pre_cutoff_pending_job_preserves_legacy_hold_and_handoff_once(self):
        self.created = "2026-12-30T23:59:59+00:00"
        raw = self.review_payload("top_level", quantity=2)
        await self.source(raw)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["order_date"], "2026-12-30")
        self.assertEqual(source["raw_by_source"]["salla_direct"]["date"], self.created)
        self.assertEqual(source["inventory_order_intake"]["state"], "pending")
        self.assertFalse(await owns_order_inventory(self.db, user_id="owner", order_number="order"))
        await self.db.mezan_inventory_reservations_v2.insert_one({
            "id": "legacy-hold", "user_id": "owner", "order_number": "order",
            "line_key": "legacy-line", "status": "active", "quantity": 2,
            "product_id": "1001", "mezan_product_id": "local-product",
            "allocations": [{"inventory_row_key": "receipt:lot", "location_id": "bin",
                "warehouse_id": "warehouse", "receipt_id": "lot", "item_index": 0, "quantity": 2}],
        })
        before = await self.db.mezan_inventory_reservations_v2.find_one({"id": "legacy-hold"})
        self.assertEqual(await self.balance(), (100, 2, 98))

        result = await run_once(self.db, limit=1)
        self.assertEqual((result["claimed"], result["done"], result["retry"]), (1, 0, 1))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.find_one({"id": "legacy-hold"}), before)
        self.assertEqual(await self.balance(), (100, 2, 98))
        self.assertEqual(await self.db.mezan_fulfillment_decisions_v2.count_documents({}), 0)
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({"lifecycle_version": 1}), 0)
        self.assertEqual(await self.db.warehouse_location_events.count_documents({}), 0)
        self.assertFalse(await owns_order_inventory(self.db, user_id="owner", order_number="order"))

        self.assertEqual(await _consume_order_inventory_reservations(
            self.db, user_id="owner", order_numbers=["order"],
            actor_id="carrier", batch_id="legacy-handoff"), 1)
        self.assertEqual(await self.balance(), (98, 0, 98))
        consumed = await self.db.mezan_inventory_reservations_v2.find_one({"id": "legacy-hold"})
        self.assertEqual(consumed["status"], "consumed")
        self.assertEqual(consumed["consumed_batch_id"], "legacy-handoff")
        self.assertEqual(consumed["allocations"], before["allocations"])
        self.assertNotIn("lifecycle_version", consumed)
        self.assertEqual(await _consume_order_inventory_reservations(
            self.db, user_id="owner", order_numbers=["order"],
            actor_id="carrier", batch_id="legacy-handoff"), 0)
        self.assertEqual(await self.balance(), (98, 0, 98))
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.find_one({"id": "legacy-hold"}), consumed)
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)
