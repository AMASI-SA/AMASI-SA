"""Canonical source -> durable worker -> native holds -> carrier issue, real Mongo."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

from motor.motor_asyncio import AsyncIOMotorClient

from fulfillment_v2_routes import persist_component_source_snapshot, _consume_order_inventory_reservations
from inventory_order_intake import run_once, enqueue_snapshot
from inventory_order_reconciliation import reconcile_order_inventory
from inventory_reservation_lifecycle import consume_inventory_reservations
from product_inventory_rules import build_inventory_configuration_key


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires disposable replica set")
class InventoryIntakePipeline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = os.environ["MZ2_TEST_MONGO_URI"]
        self.assertIn(urlsplit(uri).hostname, {"127.0.0.1", "localhost", "::1"})
        self.mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        self.db = self.mongo["inventory_pipeline_2703_" + uuid4().hex]
        self.assertTrue((await self.db.command("hello")).get("setName"))
        self.flags = patch.dict(os.environ, {"MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "true"})
        self.flags.start()
        self.addCleanup(self.flags.stop)
        await self.db.mz2_atomic_owners.insert_one({"_id": "owner", "revision": 0,
            "writes_paused": True, "physical_inventory_writes_paused": False, "inventory_control_revision": 1})
        await self.db.settings.insert_one({"user_id": "owner", "g47_inventory": {
            "component_lifecycle_starts_at": "2026-01-01T00:00:00+00:00",
            "pending_review_reservations_starts_at": "2026-12-31T00:00:00+00:00"}})
        await self.db.users.insert_one({"id": "owner", "role": "owner", "is_active": True})
        await self.db.mezan_products_v2.insert_one({"id": "local-product", "user_id": "owner",
            "mezan_product_id": "local-product", "salla_product_id": "1001", "sku": "SKU-1",
            "name": "Synthetic stocked product", "details_loaded": True})
        self.created = "2027-01-01T00:00:00+00:00"
        self.stamp = "2027-01-01T01:00:00+00:00"
        self.config = build_inventory_configuration_key(sku="SKU-1", preparation_state="ready_complete", specifications={})
        stock = {"item_type": "product", "product_id": "local-product", "mezan_product_id": "local-product",
            "sku": "SKU-1", "salla_variant_id": "v1", "receipt_id": "lot", "lot_id": "lot",
            "quantity": 100, "configuration_key": self.config, "source_type": "purchase_invoice",
            "source_id": "purchase", "source_line_id": "purchase-line", "preparation_state": "ready_complete",
            "specifications": {}}
        await self.db.warehouse_locations.insert_one({"id": "bin", "user_id": "owner", "warehouse_id": "warehouse",
            "state": "occupied", "occupancy": {"items": [stock], "total_quantity": 100}})
        await self.db.mezan_inventory_receipts_v2.insert_one({**deepcopy(stock), "id": "lot", "user_id": "owner",
            "location_id": "bin", "warehouse_id": "warehouse", "salla_product_id": "1001", "status": "posted"})

    async def asyncTearDown(self):
        self.assertTrue(self.db.name.startswith("inventory_pipeline_2703_"))
        await self.mongo.drop_database(self.db.name)
        self.mongo.close()

    def payload(self, number="order", quantity=2, status="under_review", **changes):
        raw = {"id": number, "reference_id": number, "date": self.created, "updated_at": self.stamp,
            "status": {"slug": status, "name": status}, "payment_method": "cod", "address_incomplete": True,
            "amounts": {"total": {"amount": 100, "currency": "SAR"}}, "items": [
                {"id": "line", "product_id": "1001", "variant_id": "v1", "sku": "SKU-1",
                 "name": "Synthetic stocked product", "quantity": quantity}]}
        return {**raw, **changes}

    async def source(self, raw, *, allow_new=True):
        number = raw["reference_id"]
        async def persist(scoped):
            result = await scoped.unified_orders.update_one({"user_id": "owner", "order_number": number},
                {"$set": {"user_id": "owner", "order_number": number, "order_date": raw["date"],
                          "order_status": raw["status"]["slug"], "order_status_slug": raw["status"]["slug"],
                          "raw_by_source.salla_direct": deepcopy(raw)}}, upsert=True)
            return {"created": bool(result.upserted_id)}
        return await persist_component_source_snapshot(self.db, user_id="owner", order_number=number,
            payload=raw, persist=persist, allow_inventory_intake=allow_new, allow_delivery_observation=False)

    async def balance(self):
        location = await self.db.warehouse_locations.find_one({"id": "bin"})
        holds = await self.db.mezan_inventory_reservations_v2.find({"status": "active"}).to_list(100)
        physical = location["occupancy"]["total_quantity"]
        reserved = sum(sum(a["quantity"] for a in h["allocations"]) for h in holds)
        return physical, reserved, physical-reserved

    async def drain(self):
        result = await run_once(self.db)
        self.assertEqual(result["retry"], 0, await self.db.unified_orders.find({}, {"inventory_order_intake": 1}).to_list(10))
        return result

    async def test_100_reserve2_duplicate_handoff_replay_and_metrics(self):
        self.assertEqual((await self.source(self.payload()))["snapshot_revision"], 1)
        await self.drain()
        self.assertEqual(await self.balance(), (100, 2, 98))
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertLessEqual(source["inventory_order_intake"]["reservation_latency_ms"], 10000)
        self.assertTrue(source["inventory_order_intake"]["reservation_target_met"])
        first_events = await self.db.warehouse_location_events.count_documents({"event_type": "inventory_reserved"})
        await self.source(self.payload())
        await self.drain()
        self.assertEqual(await self.balance(), (100, 2, 98))
        self.assertEqual(await self.db.warehouse_location_events.count_documents({"event_type": "inventory_reserved"}), first_events)
        self.assertEqual(await _consume_order_inventory_reservations(self.db, user_id="owner",
            order_numbers=["order"], actor_id="carrier", batch_id="carrier-batch"), 1)
        self.assertEqual(await self.balance(), (98, 0, 98))
        self.assertEqual(await _consume_order_inventory_reservations(self.db, user_id="owner",
            order_numbers=["order"], actor_id="carrier", batch_id="carrier-batch"), 0)
        await self.source(self.payload())
        await self.drain()
        self.assertEqual(await self.balance(), (98, 0, 98))
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertLessEqual(source["inventory_order_intake"]["first_reservation_latency_ms"], 10000)
        self.assertTrue(source["inventory_order_intake"]["first_reservation_target_met"])
        self.assertFalse(source["g47_salla_snapshot"].get("component_pending") is False)
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)
        for collection in ("accounting_general_ledger_v2", "accounting_journal_groups_v2", "payment_transactions"):
            self.assertEqual(await self.db[collection].count_documents({}), 0)

    async def test_mixed_missing_mapping_does_not_release_valid_line(self):
        raw = self.payload()
        raw["items"].append({"id": "unknown", "product_id": "not-mapped", "name": "Unmapped supplier line", "quantity": 1})
        await self.source(raw)
        await self.drain()
        self.assertEqual(await self.balance(), (100, 2, 98))
        decision = await self.db.mezan_fulfillment_decisions_v2.find_one({"order_number": "order"})
        self.assertTrue(decision["inventory_source_fence"]["exceptions"])

    async def test_concurrent_last_unit_is_reserved_once(self):
        await self.db.warehouse_locations.update_one({"id": "bin"}, {"$set": {
            "occupancy.items.0.quantity": 1, "occupancy.total_quantity": 1}})
        await self.source(self.payload("first", 1))
        await self.source(self.payload("second", 1))
        results = await asyncio.gather(run_once(self.db, limit=1), run_once(self.db, limit=1))
        self.assertEqual(sum(r["retry"] for r in results), 0)
        self.assertEqual(await self.balance(), (1, 1, 0))
        holds = await self.db.mezan_fulfillment_decisions_v2.find({}).to_list(10)
        self.assertEqual(sum(bool(d["inventory_source_fence"]["shortages"]) for d in holds), 1)

    async def test_partial_handoff_then_cancel_does_not_invent_a_return(self):
        await self.source(self.payload(quantity=3))
        await self.drain()
        hold = await self.db.mezan_inventory_reservations_v2.find_one({"status": "active"})
        await consume_inventory_reservations(self.db, user_id="owner", order_numbers=["order"],
            actor_id="carrier", batch_id="partial", line_quantities={"order": {hold["line_key"]: 1}})
        self.assertEqual(await self.balance(), (99, 2, 97))
        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(quantity=3, status="canceled"))
        await self.drain()
        self.assertEqual(await self.balance(), (99, 0, 99))
        hold = await self.db.mezan_inventory_reservations_v2.find_one({"line_key": hold["line_key"]})
        self.assertEqual(hold["issued_quantity"], 1)

    async def test_source_only_historical_sync_never_enrolls_backlog(self):
        await self.source(self.payload(), allow_new=False)
        self.assertEqual((await run_once(self.db))["claimed"], 0)
        self.assertEqual(await self.balance(), (100, 0, 100))

    async def test_shipping_blockers_remain_while_stock_stays_reserved(self):
        from fulfillment_v2_routes import build_order_fulfillment_decision
        from order_engine.repository import MongoOrderRepository
        from order_engine.service import get_order
        await self.source(self.payload())
        await self.drain()
        order = await get_order(MongoOrderRepository(self.db), user_id="owner", order_number="order")
        decision = await build_order_fulfillment_decision(self.db, user_id="owner", order=order)
        self.assertFalse(decision["ready_to_ship"])
        self.assertIn("shipping_address_incomplete", decision["blockers"])
        self.assertEqual(await self.balance(), (100, 2, 98))
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)

    async def test_source_quantity_increase_and_decrease_reconcile_the_delta(self):
        await self.source(self.payload())
        await self.drain()
        self.stamp = "2027-01-01T02:00:00+00:00"
        await self.source(self.payload(quantity=5))
        await self.drain()
        self.assertEqual(await self.balance(), (100, 5, 95))
        self.stamp = "2027-01-01T03:00:00+00:00"
        await self.source(self.payload(quantity=1))
        await self.drain()
        self.assertEqual(await self.balance(), (100, 1, 99))

    async def test_depleted_stock_remains_a_shortage_not_an_unlimited_service(self):
        await self.db.warehouse_locations.update_one({"id": "bin"}, {"$set": {
            "occupancy.items.0.quantity": 0, "occupancy.total_quantity": 0}})
        await self.source(self.payload())
        await self.drain()
        decision = await self.db.mezan_fulfillment_decisions_v2.find_one({"order_number": "order"})
        self.assertEqual(decision["inventory_source_fence"]["shortages"][0]["missing_quantity"], 2)
        self.assertEqual(await self.balance(), (0, 0, 0))

    async def seed_legacy_hold(self, number="legacy"):
        raw = self.payload(number, 1, "in_progress", date="2025-01-01T00:00:00+00:00")
        await self.source(raw, allow_new=False)
        await self.db.mezan_inventory_reservations_v2.insert_one({"id": "legacy-hold", "user_id": "owner",
            "order_number": number, "line_key": "legacy-line", "status": "active", "quantity": 1,
            "product_id": "1001", "mezan_product_id": "local-product", "allocations": [{
                "inventory_row_key": "receipt:lot", "location_id": "bin", "warehouse_id": "warehouse",
                "receipt_id": "lot", "item_index": 0, "quantity": 1}]})

    async def test_prospective_activation_preserves_untouched_legacy_shipping(self):
        from inventory_order_reconciliation import owns_order_inventory
        await self.seed_legacy_hold()
        self.assertFalse(await owns_order_inventory(self.db, user_id="owner", order_number="legacy"))
        self.assertEqual(await _consume_order_inventory_reservations(self.db, user_id="owner",
            order_numbers=["legacy"], actor_id="carrier", batch_id="legacy-batch"), 1)
        self.assertEqual(await self.balance(), (99, 0, 99))
        hold = await self.db.mezan_inventory_reservations_v2.find_one({"id": "legacy-hold"})
        self.assertNotIn("lifecycle_version", hold)

    async def test_mixed_batch_uses_one_owner_transaction_and_each_orders_original_writer(self):
        await self.source(self.payload())
        await self.drain()
        await self.seed_legacy_hold()
        self.assertEqual(await self.balance(), (100, 3, 97))
        self.assertEqual(await _consume_order_inventory_reservations(self.db, user_id="owner",
            order_numbers=["order", "legacy"], actor_id="carrier", batch_id="mixed-batch"), 2)
        self.assertEqual(await self.balance(), (97, 0, 97))
        self.assertEqual(await _consume_order_inventory_reservations(self.db, user_id="owner",
            order_numbers=["order", "legacy"], actor_id="carrier", batch_id="mixed-batch"), 0)

    async def test_mixed_batch_failure_rolls_back_both_writers(self):
        from fastapi import HTTPException
        await self.source(self.payload())
        await self.drain()
        await self.seed_legacy_hold()
        await self.db.mezan_inventory_reservations_v2.update_one({"id": "legacy-hold"}, {"$set": {
            "allocations.0.receipt_id": "missing-receipt"}})
        with self.assertRaises(HTTPException):
            await _consume_order_inventory_reservations(self.db, user_id="owner",
                order_numbers=["order", "legacy"], actor_id="carrier", batch_id="mixed-batch")
        self.assertEqual(await self.balance(), (100, 3, 97))
        self.assertEqual(await self.db.warehouse_location_events.count_documents({"event_type": "inventory_issue"}), 0)

    async def test_disable_keeps_pending_and_component_only_orders_owned(self):
        from fastapi import HTTPException
        from fulfillment_v2_routes import build_order_fulfillment_decision, _persist_order_inventory_reservations
        from inventory_order_reconciliation import owns_order_inventory
        from order_engine.repository import MongoOrderRepository
        from order_engine.service import get_order
        await self.source(self.payload())
        # First, an opted-in pending job before its first successful hold.
        with patch.dict(os.environ, {"MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "false"}):
            self.assertTrue(await owns_order_inventory(self.db, user_id="owner", order_number="order"))
            with self.assertRaises(HTTPException) as exc:
                await _persist_order_inventory_reservations(self.db, user_id="owner", order_number="order", lines=[])
            self.assertEqual(exc.exception.status_code, 423)
        # Then a component-only commitment fence, with no product hold row.
        await self.db.mezan_fulfillment_decisions_v2.insert_one({"user_id": "owner", "order_number": "order",
            "inventory_source_fence": {"source_revision": 1, "status": "not_reserved"}})
        order = await get_order(MongoOrderRepository(self.db), user_id="owner", order_number="order")
        with patch.dict(os.environ, {"MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "false"}):
            with self.assertRaises(HTTPException) as exc:
                await build_order_fulfillment_decision(self.db, user_id="owner", order=order)
            self.assertEqual(exc.exception.status_code, 423)
        self.assertEqual(await self.balance(), (100, 0, 100))

    async def test_incomplete_source_line_preserves_prior_hold_without_reserving_display_defaults(self):
        await self.source(self.payload())
        await self.drain()
        self.stamp = "2027-01-01T02:00:00+00:00"
        raw = self.payload()
        raw["items"][0].pop("id")
        raw["items"][0].pop("quantity")
        raw["items"].append({"id": "valid-sibling", "product_id": "1001", "variant_id": "v1",
            "sku": "SKU-1", "name": "Synthetic product", "quantity": 1})
        await self.source(raw)
        await self.drain()
        self.assertEqual(await self.balance(), (100, 3, 97))
        holds = await self.db.mezan_inventory_reservations_v2.find({"status": "active"}).to_list(10)
        self.assertEqual(len(holds), 2)
        self.assertFalse(any(":generated:" in row["line_key"] for row in holds))
        decision = await self.db.mezan_fulfillment_decisions_v2.find_one({"order_number": "order"})
        self.assertTrue(decision["inventory_source_fence"]["exceptions"])

    async def test_missing_source_quantity_cannot_create_a_unit_from_default_one(self):
        raw = self.payload()
        raw["items"][0].pop("quantity")
        await self.source(raw)
        await self.drain()
        self.assertEqual(await self.balance(), (100, 0, 100))
        self.assertEqual(await self.db.mezan_component_consumption_units_v1.count_documents({}), 0)

    async def test_historical_new_webhook_remains_preview_only(self):
        self.created = "2025-01-01T00:00:00+00:00"
        await self.source(self.payload())
        result = await run_once(self.db)
        self.assertEqual(result["retry"], 1)
        self.assertEqual(await self.balance(), (100, 0, 100))
