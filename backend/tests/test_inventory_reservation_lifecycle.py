"""Real transaction evidence for pending-review holds and physical handoff.

All database cases use a uniquely named disposable loopback replica-set DB.
No transaction, allocation, movement or database collaborator is mocked.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from inventory_reservation_lifecycle import (
    DECISIONS, EVENTS, LOCATIONS, RESERVATIONS, consume_inventory_reservations,
    issued_history, legacy_issue_allocations_hash, reconcile_inventory_reservations,
)
from operational_atomic import operational_owner
from product_inventory_rules import build_inventory_configuration_key
from fulfillment_v2_routes import ensure_fulfillment_indexes, _consume_order_inventory_reservations

STAMP = "2040-01-01T00:00:00+00:00"
LATER = "2040-01-01T00:01:00+00:00"
WORKER = r'''
import asyncio, os, sys
from motor.motor_asyncio import AsyncIOMotorClient
from operational_atomic import operational_owner
from inventory_reservation_lifecycle import consume_inventory_reservations
async def main():
    assert sys.argv[1].startswith('inventory_lifecycle_2703_')
    client = AsyncIOMotorClient(os.environ['MZ2_TEST_MONGO_URI'])
    db = client[sys.argv[1]]
    async def work(scoped):
        await consume_inventory_reservations(scoped, user_id='owner', order_numbers=['order'],
            actor_id='worker', batch_id='worker-issue')
        if sys.argv[2] == 'before':
            os._exit(71)
    await operational_owner(db, 'owner', work)
    os._exit(72)
asyncio.run(main())
'''


class InventoryLifecycleRules(unittest.TestCase):
    def test_legacy_issue_view_is_unchanged(self):
        old = {"status": "consumed", "quantity": 2, "allocations": [{"quantity": 2}]}
        self.assertIs(issued_history(old), old)

    def test_partial_issue_view_ignores_unissued_remainder(self):
        hold = {"lifecycle_version": 1, "status": "active", "quantity": 4,
            "allocations": [{"quantity": 4}], "issued_allocations": [
                {"quantity": 1, "consumed_at": STAMP, "consumed_batch_id": "first"},
                {"quantity": 2, "consumed_at": LATER, "consumed_batch_id": "second"}]}
        view = issued_history(hold)
        self.assertEqual(view["quantity"], 3)
        self.assertEqual(view["status"], "consumed")
        self.assertEqual(view["consumed_batch_id"], "second")
        self.assertEqual(hold["quantity"], 4)

    def test_legacy_origin_hash_normalizes_quantity_and_bson_time_without_reordering(self):
        parts = [{"receipt_id": "a", "quantity": 1.0, "consumed_at": datetime(2040, 1, 1)},
                 {"receipt_id": "b", "quantity": Decimal("2.00")}]
        equivalent = [{"receipt_id": "a", "quantity": 1, "consumed_at": datetime(2040, 1, 1, tzinfo=timezone.utc)},
                      {"receipt_id": "b", "quantity": 2}]
        normalized = [{"receipt_id": "a", "quantity": "1", "consumed_at": STAMP},
                      {"receipt_id": "b", "quantity": "2"}]
        expected = hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False,
            separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(legacy_issue_allocations_hash(parts), expected)
        self.assertEqual(legacy_issue_allocations_hash(equivalent), expected)
        self.assertNotEqual(legacy_issue_allocations_hash(list(reversed(parts))), expected)
        with self.assertRaises(HTTPException):
            legacy_issue_allocations_hash([])


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires local replica set")
class InventoryLifecycleMongo(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = os.environ["MZ2_TEST_MONGO_URI"]
        self.assertIn(urlsplit(uri).hostname, {"127.0.0.1", "localhost", "::1"})
        self.client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        self.assertTrue((await self.client.admin.command("hello")).get("setName"))
        self.db = self.client["inventory_lifecycle_2703_" + uuid.uuid4().hex]
        await self.db.mz2_atomic_owners.insert_one({"_id": "owner", "revision": 0,
            "writes_paused": True, "physical_inventory_writes_paused": False,
            "inventory_control_revision": 1})
        await ensure_fulfillment_indexes(self.db)
        self.config = build_inventory_configuration_key(sku="SKU-1",
            preparation_state="ready_complete", specifications={})
        await self.seed_lot("lot", "location", quantity=100)
        await self.source("order", 1)

    async def asyncTearDown(self):
        self.assertTrue(self.db.name.startswith("inventory_lifecycle_2703_"))
        await self.client.drop_database(self.db.name)
        self.client.close()

    async def source(self, order, revision, stamp=STAMP, **extra):
        await self.db.unified_orders.update_one({"user_id": "owner", "order_number": order},
            {"$set": {"g47_salla_snapshot": {"revision": revision,
                "source_updated_at": stamp, **extra}}}, upsert=True)

    async def seed_lot(self, receipt, location, quantity=100, variant="v1", quality="good"):
        item = {"item_type": "product", "product_id": "local-product", "mezan_product_id": "local-product",
            "sku": "SKU-1", "salla_variant_id": variant, "receipt_id": receipt, "lot_id": receipt,
            "quantity": quantity, "configuration_key": self.config, "source_type": "purchase_invoice",
            "source_id": "purchase", "source_line_id": receipt, "condition": quality,
            "preparation_state": "ready_complete", "specifications": {}}
        await self.db[LOCATIONS].insert_one({"id": location, "user_id": "owner", "warehouse_id": "warehouse",
            "state": "occupied", "occupancy": {"items": [item], "total_quantity": quantity}})
        await self.db.mezan_inventory_receipts_v2.insert_one({"id": receipt, "user_id": "owner",
            "location_id": location, "warehouse_id": "warehouse", "product_id": "local-product",
            "mezan_product_id": "local-product", "salla_product_id": "1001", "sku": "SKU-1",
            "salla_variant_id": variant, "source_type": "purchase_invoice", "source_id": "purchase",
            "source_line_id": receipt, "status": "posted", "quantity": quantity,
            "configuration_key": self.config})

    def line(self, quantity=2, key="line", allocated=None, **changes):
        amount = quantity if allocated is None else allocated
        return {"order_item_id": key, "salla_product_id": "1001", "mezan_product_id": "local-product",
            "sku": "SKU-1", "variant_id": "v1", "quantity": quantity,
            "stock_quantity": amount, "requires_branch_inventory": True,
            "inventory_available": amount > 0, "inventory_configuration_keys": [self.config],
            "inventory_allocations": [{"inventory_row_key": "receipt:lot", "location_id": "location",
                "receipt_id": "lot", "lot_id": "lot", "warehouse_id": "warehouse",
                "quantity": amount}] if amount else [], **changes}

    async def reconcile(self, lines=None, order="order", revision=1, stamp=STAMP, **extra):
        return await reconcile_inventory_reservations(self.db, user_id="owner", order_number=order,
            source_revision=revision, source_updated_at=stamp,
            lines=[self.line()] if lines is None else lines, **extra)

    async def issue(self, batch="handoff", orders=None, **extra):
        return await consume_inventory_reservations(self.db, user_id="owner", order_numbers=orders or ["order"],
            actor_id="employee", batch_id=batch, **extra)

    async def seed_legacy_consumed(self):
        allocations = [{"inventory_row_key": "receipt:lot", "location_id": "location",
            "receipt_id": "lot", "lot_id": "lot", "warehouse_id": "warehouse",
            "item_index": 0, "quantity": 1} for _ in range(2)]
        await self.db[RESERVATIONS].insert_one({"id": "legacy-hold", "user_id": "owner",
            "order_number": "order", "line_key": "line", "status": "active", "quantity": 2,
            "product_id": "1001", "mezan_product_id": "local-product", "variant_id": "v1",
            "sku": "SKU-1", "allocations": allocations, "source_revision": 0,
            "source_updated_at": "2039-12-31T23:59:00+00:00"})
        self.assertEqual(await _consume_order_inventory_reservations(self.db, user_id="owner",
            order_numbers=["order"], actor_id="legacy-employee", batch_id="legacy-handoff"), 1)
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(await self.db[EVENTS].count_documents({}), 0)
        return await self.hold()

    async def hold(self, key="line", order="order"):
        return await self.db[RESERVATIONS].find_one({"user_id": "owner", "order_number": order, "line_key": key})

    async def physical(self, location="location"):
        return (await self.db[LOCATIONS].find_one({"id": location}))["occupancy"]["total_quantity"]

    async def assert_code(self, code, action):
        with self.assertRaises(HTTPException) as error:
            await action
        self.assertEqual(error.exception.detail.get("code") if isinstance(error.exception.detail, dict)
                         else error.exception.detail, code)

    async def test_100_reserve2_replay_issue2_replay(self):
        result = await self.reconcile()
        self.assertEqual(result["status"], "active")
        self.assertEqual(await self.physical(), 100)
        self.assertEqual((await self.hold())["reserved_quantity"], 2)
        self.assertEqual(100 - (await self.hold())["reserved_quantity"], 98)
        before_events = await self.db[EVENTS].count_documents({})
        await self.reconcile()
        self.assertEqual(await self.db[EVENTS].count_documents({}), before_events)
        self.assertEqual(await self.issue(), 1)
        hold = await self.hold()
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(hold["reserved_quantity"], 0)
        self.assertEqual(hold["issued_quantity"], 2)
        self.assertEqual(hold["status"], "consumed")
        self.assertEqual(await self.issue(), 0)
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(await self.db[EVENTS].count_documents({"event_type": "inventory_issue"}), 1)
        self.assertEqual(await self.db.accounting_general_ledger_v2.count_documents({}), 0)

    async def test_financial_pause_does_not_block_explicitly_open_physical_control(self):
        self.assertTrue((await self.db.mz2_atomic_owners.find_one({"_id": "owner"}))["writes_paused"])
        await self.reconcile()
        self.assertEqual((await self.hold())["reserved_quantity"], 2)

    async def test_missing_or_paused_physical_control_is_closed(self):
        for patch in ({"$unset": {"inventory_control_revision": ""}},
                      {"$set": {"inventory_control_revision": 2, "physical_inventory_writes_paused": True}}):
            await self.db.mz2_atomic_owners.update_one({"_id": "owner"}, patch)
            await self.assert_code("physical_inventory_writes_paused", self.reconcile())
            self.assertIsNone(await self.hold())
        self.assertEqual(await self.physical(), 100)

    async def test_mixed_service_and_mapping_error_preserve_independent_valid_holds(self):
        await self.reconcile([self.line(2), self.line(1, key="unmapped", inventory_exception="identity_missing"),
            {"order_item_id": "service", "quantity": 1, "requires_branch_inventory": False}])
        self.assertEqual((await self.hold())["reserved_quantity"], 2)
        self.assertIsNone(await self.hold("service"))
        self.assertIsNone(await self.hold("unmapped"))
        await self.source("order", 2, LATER)
        result = await self.reconcile([self.line(2, inventory_exception="temporary_mapping_error"),
            self.line(3, key="other")], revision=2, stamp=LATER)
        self.assertEqual((await self.hold())["reserved_quantity"], 2)
        self.assertEqual((await self.hold("other"))["reserved_quantity"], 3)
        self.assertEqual(result["exceptions"][0]["line_key"], "line")

    async def test_partial_available_quantity_and_shortage_are_distinct(self):
        result = await self.reconcile([self.line(120, allocated=100)])
        self.assertEqual((await self.hold())["reserved_quantity"], 100)
        self.assertEqual(result["shortages"][0]["missing_quantity"], 20)
        self.assertEqual(await self.physical(), 100)

    async def test_last_unit_concurrency_uses_transactional_shared_pool(self):
        await self.db[LOCATIONS].update_one({"id": "location"}, {"$set": {
            "occupancy.items.0.quantity": 1, "occupancy.total_quantity": 1}})
        orders = ["race-" + str(index) for index in range(8)]
        for order in orders:
            await self.source(order, 1)
        results = await asyncio.gather(*(self.reconcile([self.line(1)], order=order) for order in orders))
        self.assertEqual(sum(result["status"] == "active" for result in results), 1)
        self.assertEqual(sum(result["status"] == "partial" for result in results), 7)
        holds = await self.db[RESERVATIONS].find({"status": "active"}).to_list(20)
        self.assertEqual(sum(row["reserved_quantity"] for row in holds), 1)
        self.assertEqual(await self.physical(), 1)

    async def test_quantity_increase_decrease_and_line_removal_apply_delta(self):
        await self.reconcile()
        for revision, quantity in ((2, 5), (3, 1)):
            await self.source("order", revision)
            await self.reconcile([self.line(quantity)], revision=revision)
            self.assertEqual((await self.hold())["reserved_quantity"], quantity)
            self.assertEqual(await self.physical(), 100)
        await self.source("order", 4)
        await self.reconcile([], revision=4)
        self.assertEqual((await self.hold())["status"], "released")

    async def test_removed_line_capacity_is_available_to_replacement_in_same_transaction(self):
        await self.db[LOCATIONS].update_one({"id": "location"}, {"$set": {
            "occupancy.items.0.quantity": 2, "occupancy.total_quantity": 2}})
        await self.reconcile([self.line(2, key="old")])
        await self.source("order", 2)
        result = await self.reconcile([self.line(2, key="new")], revision=2)
        self.assertEqual(result["shortages"], [])
        self.assertEqual((await self.hold("old"))["status"], "released")
        self.assertEqual((await self.hold("new"))["reserved_quantity"], 2)
        self.assertEqual(await self.physical(), 2)
        events = await self.db[EVENTS].count_documents({})
        await self.reconcile([self.line(2, key="new")], revision=2)
        self.assertEqual(await self.db[EVENTS].count_documents({}), events)

    async def test_sibling_quantity_transfer_counts_new_hold_in_same_transaction(self):
        await self.db[LOCATIONS].update_one({"id": "location"}, {"$set": {
            "occupancy.items.0.quantity": 3, "occupancy.total_quantity": 3}})
        await self.reconcile([self.line(2, key="a"), self.line(1, key="b")])
        await self.source("order", 2)
        # The growing sibling appears first to expose stale old-hold capacity.
        result = await self.reconcile([self.line(2, key="b"), self.line(1, key="a")], revision=2)
        self.assertEqual(result["shortages"], [])
        self.assertEqual((await self.hold("a"))["reserved_quantity"], 1)
        self.assertEqual((await self.hold("b"))["reserved_quantity"], 2)
        self.assertEqual(await self.physical(), 3)

    async def test_failed_replacement_keeps_capacity_before_valid_sibling_allocates(self):
        await self.db[LOCATIONS].update_one({"id": "location"}, {"$set": {
            "occupancy.items.0.quantity": 2, "occupancy.total_quantity": 2}})
        await self.reconcile([self.line(2, key="old")])
        await self.source("order", 2)
        result = await self.reconcile([self.line(2, key="new"), self.line(2, key="old", variant_id="bad")], revision=2)
        self.assertEqual(result["shortages"][0]["missing_quantity"], 2)
        self.assertEqual((await self.hold("old"))["reserved_quantity"], 2)
        self.assertEqual((await self.hold("new"))["reserved_quantity"], 0)
        holds = await self.db[RESERVATIONS].find({"status": "active"}).to_list(10)
        self.assertEqual(sum(row["reserved_quantity"] for row in holds), 2)

    async def test_stale_revision_and_provider_version_cannot_resurrect_cancel(self):
        await self.reconcile()
        await self.source("order", 2, LATER, cancelled=True)
        await self.reconcile([], revision=2, stamp=LATER, cancelled=True)
        stale = await self.reconcile(revision=1)
        self.assertTrue(stale["stale_event"])
        self.assertEqual((await self.hold())["status"], "released")
        await self.source("order", 3, STAMP)
        self.assertTrue((await self.reconcile(revision=3))["stale_event"])
        self.assertEqual((await self.hold())["status"], "released")

    async def test_same_revision_conflicting_quantity_does_not_replace_hold(self):
        await self.reconcile()
        result = await self.reconcile([self.line(3)])
        self.assertEqual(result["exceptions"][0]["code"], "inventory_source_revision_conflict")
        self.assertEqual((await self.hold())["reserved_quantity"], 2)

    async def test_source_cancel_or_edit_before_worker_drain_blocks_physical_issue(self):
        await self.reconcile()
        for cancelled in (False, True):
            await self.source("order", 2, LATER, cancelled=cancelled)
            await self.assert_code("inventory_issue_source_reconciliation_required", self.issue())
            self.assertEqual(await self.physical(), 100)
            self.assertEqual((await self.hold())["reserved_quantity"], 2)
        self.assertEqual(await self.db[EVENTS].count_documents({"event_type": "inventory_issue"}), 0)

    async def test_bad_variant_and_held_stock_do_not_release_unrelated_lines(self):
        result = await self.reconcile([self.line(2), self.line(1, key="bad-variant", variant_id="v2")])
        self.assertEqual(result["exceptions"][0]["code"], "inventory_allocation_identity_mismatch")
        self.assertEqual((await self.hold())["reserved_quantity"], 2)
        await self.db[LOCATIONS].update_one({"id": "location"}, {"$set": {"purpose": "damaged"}})
        await self.source("order", 2)
        result = await self.reconcile([self.line(2)], revision=2)
        self.assertEqual(result["exceptions"][0]["code"], "inventory_ineligible_or_unavailable_reconciliation_required")
        self.assertEqual((await self.hold())["reserved_quantity"], 2)
        await self.assert_code("inventory_issue_source_reconciliation_required", self.issue())
        self.assertEqual(await self.physical(), 100)

    async def test_partial_issue_cancel_keeps_issue_lineage_and_never_restocks(self):
        await self.reconcile([self.line(5)])
        self.assertEqual(await self.issue("partial", line_quantities={"order": {"line": 2}}), 1)
        hold = await self.hold()
        self.assertEqual((hold["reserved_quantity"], hold["issued_quantity"], await self.physical()), (3, 2, 98))
        view = issued_history(hold)
        original_parts = deepcopy(view["allocations"])
        await self.source("order", 2, LATER, cancelled=True)
        await self.reconcile([], revision=2, stamp=LATER, cancelled=True)
        cancelled = await self.hold()
        self.assertEqual(cancelled["status"], "consumed")
        self.assertEqual(cancelled["allocations"], original_parts)
        self.assertEqual(await self.physical(), 98)
        await self.assert_code("inventory_issue_exceeds_reservation",
            self.issue("more", line_quantities={"order": {"line": 1}}))

    async def test_partial_handoff_replay_mismatch_and_second_handoff(self):
        await self.reconcile([self.line(5)])
        await self.issue("first", line_quantities={"order": {"line": 2}})
        first = deepcopy((await self.hold())["issued_allocations"])
        self.assertEqual(await self.issue("first", line_quantities={"order": {"line": 2}}), 0)
        await self.assert_code("inventory_issue_replay_conflict",
            self.issue("first", line_quantities={"order": {"line": 1}}))
        await self.issue("second", line_quantities={"order": {"line": 3}})
        hold = await self.hold()
        self.assertEqual(hold["issued_allocations"][:len(first)], first)
        self.assertEqual(hold["issued_quantity"], 5)
        self.assertEqual(await self.physical(), 95)

    async def test_order_amendment_below_issued_is_exception_and_keeps_unissued_hold(self):
        await self.reconcile([self.line(5)])
        await self.issue("first", line_quantities={"order": {"line": 2}})
        await self.source("order", 2)
        result = await self.reconcile([self.line(1)], revision=2)
        self.assertEqual(result["exceptions"][0]["code"], "inventory_issued_amendment_requires_reconciliation")
        self.assertEqual((await self.hold())["reserved_quantity"], 3)
        self.assertEqual(await self.physical(), 98)

    async def test_reconciliation_after_partial_issue_holds_only_outstanding(self):
        await self.reconcile([self.line(5)])
        await self.issue("first", line_quantities={"order": {"line": 2}})
        await self.source("order", 2)
        result = await self.reconcile([self.line(5, allocated=3)], revision=2)
        self.assertEqual(result["shortages"], [])
        self.assertEqual((await self.hold())["reserved_quantity"], 3)
        self.assertEqual(await self.physical(), 98)

    async def test_fully_issued_replay_does_not_need_new_allocation_configuration(self):
        await self.reconcile([self.line(2)])
        await self.issue()
        original = deepcopy((await self.hold())["issued_allocations"])
        await self.source("order", 2)
        result = await self.reconcile([self.line(2, allocated=0,
            inventory_configuration_keys=[])], revision=2)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["shortages"], [])
        self.assertEqual((await self.hold())["status"], "consumed")
        self.assertEqual((await self.hold())["issued_allocations"], original)
        self.assertEqual(await self.physical(), 98)

    async def test_legacy_consumed_hold_is_adopted_without_second_issue(self):
        await self.reconcile()
        await self.issue()
        hold = await self.hold()
        original = deepcopy(hold["allocations"])
        await self.db[RESERVATIONS].update_one({"_id": hold["_id"]}, {"$unset": {
            "lifecycle_version": "", "issued_allocations": "", "issued_quantity": "",
            "demand_identity": "", "requested_quantity": "", "reserved_quantity": ""}})
        await self.source("order", 2)
        result = await self.reconcile([self.line(2, allocated=0, source_identity={
            "product_id": "local-product", "salla_product_id": "1001", "variant_id": "v1"})], revision=2)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual((await self.hold())["issued_allocations"], original)
        self.assertEqual(await self.issue("new-batch"), 0)
        self.assertEqual(await self.physical(), 98)

    async def test_legacy_origin_is_immutable_across_adoption_native_issue_amendment_and_cancel(self):
        from customer_return_restock import issue_id
        legacy = await self.seed_legacy_consumed()
        original_ids = [issue_id(legacy, index) for index in range(2)]
        expected_prefix = [{**deepcopy(part), "consumed_at": legacy["consumed_at"],
            "consumed_batch_id": legacy["consumed_batch_id"], "consumed_by": legacy["consumed_by"]}
            for part in legacy["allocations"]]
        await self.source("order", 2)
        result = await self.reconcile([self.line(2, allocated=0)], revision=2)
        self.assertEqual(result["exceptions"], [])
        adopted = await self.hold()
        origin = deepcopy(adopted["legacy_issue_origin"])
        self.assertEqual(origin, {"version": 1, "allocation_start": 0, "allocation_count": 2,
            "allocations_hash": legacy_issue_allocations_hash(expected_prefix),
            "reservation_id": legacy["id"], "reservation_mongo_id": str(legacy["_id"]),
            "consumed_at": legacy["consumed_at"], "consumed_batch_id": "legacy-handoff",
            "consumed_by": "legacy-employee", "source_revision": 0,
            "source_updated_at": "2039-12-31T23:59:00+00:00"})
        self.assertEqual(adopted["issued_allocations"], expected_prefix)
        self.assertEqual([issue_id(adopted, index) for index in range(2)], original_ids)
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(await self.db[EVENTS].count_documents({}), 0)
        await self.reconcile([self.line(2, allocated=0)], revision=2)
        self.assertEqual((await self.hold())["legacy_issue_origin"], origin)
        self.assertEqual(await self.db[EVENTS].count_documents({}), 0)

        await self.source("order", 3, LATER)
        await self.reconcile([self.line(5, allocated=3)], revision=3, stamp=LATER)
        self.assertEqual(await self.issue("new-partial", line_quantities={"order": {"line": 1}}), 1)
        self.assertEqual(await self.issue("new-partial", line_quantities={"order": {"line": 1}}), 0)
        issued = await self.hold()
        self.assertEqual(issued["issued_allocations"][:2], expected_prefix)
        self.assertEqual(issued["legacy_issue_origin"], origin)
        self.assertEqual(issued["issue_operations"][0]["allocation_start"], 2)
        self.assertEqual(issued["issue_operations"][0]["allocation_count"], 1)
        self.assertEqual((issued["issued_quantity"], issued["reserved_quantity"], await self.physical()), (3, 2, 97))
        self.assertEqual([issue_id(issued, index) for index in range(2)], original_ids)

        await self.source("order", 4, LATER)
        await self.reconcile([self.line(6, allocated=3)], revision=4, stamp=LATER)
        before_cancel = await self.hold()
        self.assertEqual(before_cancel["legacy_issue_origin"], origin)
        self.assertEqual(before_cancel["issued_allocations"][:2], expected_prefix)
        self.assertEqual(legacy_issue_allocations_hash(before_cancel["issued_allocations"][:2]), origin["allocations_hash"])
        await self.source("order", 5, LATER, cancelled=True)
        await self.reconcile([], revision=5, stamp=LATER, cancelled=True)
        cancelled = await self.hold()
        self.assertEqual(cancelled["legacy_issue_origin"], origin)
        self.assertEqual(cancelled["issued_allocations"], before_cancel["issued_allocations"])
        self.assertEqual([issue_id(cancelled, index) for index in range(2)], original_ids)
        self.assertEqual((cancelled["issued_quantity"], cancelled["reserved_quantity"], await self.physical()), (3, 0, 97))
        events = await self.db[EVENTS].count_documents({})
        await self.reconcile([], revision=5, stamp=LATER, cancelled=True)
        self.assertEqual(await self.issue("after-cancel"), 0)
        self.assertEqual(await self.db[EVENTS].count_documents({}), events)
        self.assertEqual(await self.db[EVENTS].count_documents({"event_type": "inventory_issue"}), 1)
        self.assertEqual(await self.db.accounting_general_ledger_v2.count_documents({}), 0)

    async def test_legacy_origin_keeps_unknown_original_context_explicit(self):
        legacy = await self.seed_legacy_consumed()
        await self.db[RESERVATIONS].update_one({"_id": legacy["_id"]}, {"$unset": {
            "consumed_at": "", "consumed_batch_id": "", "consumed_by": "",
            "source_revision": "", "source_updated_at": ""}})
        await self.source("order", 2)
        await self.reconcile([self.line(2, allocated=0)], revision=2)
        hold = await self.hold()
        origin = hold["legacy_issue_origin"]
        for key in ("consumed_at", "consumed_batch_id", "consumed_by", "source_revision", "source_updated_at"):
            self.assertIn(key, origin)
            self.assertIsNone(origin[key])
        self.assertEqual(origin["allocation_count"], 2)
        self.assertEqual(origin["allocations_hash"], legacy_issue_allocations_hash(hold["issued_allocations"]))
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(await self.db[EVENTS].count_documents({}), 0)

    async def test_already_v1_missing_native_operation_never_gains_legacy_origin(self):
        await self.reconcile()
        await self.issue("native-before-gap")
        hold = await self.hold()
        prefix = deepcopy(hold["issued_allocations"])
        await self.db[RESERVATIONS].update_one({"_id": hold["_id"]}, {"$unset": {"issue_operations": ""}})
        await self.source("order", 2)
        await self.reconcile([self.line(4, allocated=2)], revision=2)
        self.assertEqual(await self.issue("native-after-gap", line_quantities={"order": {"line": 1}}), 1)
        await self.source("order", 3, LATER, cancelled=True)
        await self.reconcile([], revision=3, stamp=LATER, cancelled=True)
        updated = await self.hold()
        self.assertNotIn("legacy_issue_origin", updated)
        self.assertEqual(updated["issued_allocations"][:len(prefix)], prefix)
        self.assertEqual(updated["issue_operations"][0]["allocation_start"], len(prefix))
        self.assertEqual(await self.physical(), 97)

    async def test_cancellation_does_not_convert_unchanged_legacy_consumed_row(self):
        legacy = await self.seed_legacy_consumed()
        await self.source("order", 2, LATER, cancelled=True)
        await self.reconcile([], revision=2, stamp=LATER, cancelled=True)
        self.assertEqual(await self.hold(), legacy)
        self.assertNotIn("legacy_issue_origin", await self.hold())
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(await self.db[EVENTS].count_documents({}), 0)

    async def test_legacy_origin_conversion_aborts_with_its_existing_owner_transaction(self):
        legacy = await self.seed_legacy_consumed()
        await self.source("order", 2)

        async def abort(scoped):
            await reconcile_inventory_reservations(scoped, user_id="owner", order_number="order",
                source_revision=2, source_updated_at=STAMP, lines=[self.line(2, allocated=0)])
            raise RuntimeError("synthetic abort after origin conversion")

        with self.assertRaisesRegex(RuntimeError, "synthetic abort"):
            await operational_owner(self.db, "owner", abort)
        self.assertEqual(await self.hold(), legacy)
        self.assertEqual(await self.physical(), 98)
        self.assertEqual(await self.db[EVENTS].count_documents({}), 0)
        self.assertIsNone(await self.db[DECISIONS].find_one({"user_id": "owner", "order_number": "order"}))

    async def test_missing_or_duplicate_line_identity_preserves_legacy_holds(self):
        await self.reconcile()
        await self.source("order", 2)
        result = await self.reconcile([self.line(1, key="")], revision=2)
        self.assertEqual(result["exceptions"][0]["code"], "inventory_order_line_identity_ambiguous")
        self.assertEqual((await self.hold())["reserved_quantity"], 2)

    async def test_atomic_abort_after_physical_issue_rolls_back_everything(self):
        await self.reconcile()
        async def work(scoped):
            await consume_inventory_reservations(scoped, user_id="owner", order_numbers=["order"],
                actor_id="employee", batch_id="aborted")
            raise RuntimeError("synthetic crash before transaction commit")
        with self.assertRaises(RuntimeError):
            await operational_owner(self.db, "owner", work)
        self.assertEqual(await self.physical(), 100)
        self.assertEqual((await self.hold())["reserved_quantity"], 2)
        self.assertEqual(await self.db[EVENTS].count_documents({"event_type": "inventory_issue"}), 0)

    async def test_independent_process_crash_before_and_after_commit(self):
        await self.reconcile()
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        for stage, expected, physical in (("before", 71, 100), ("after", 72, 98)):
            proc = await asyncio.create_subprocess_exec(sys.executable, "-c", WORKER, self.db.name, stage,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
            # A killed client leaves a server-owned transaction until Mongo's
            # bounded transaction lifetime expires; no process lock is used.
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=150)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                self.fail("isolated crash-recovery worker exceeded150seconds at " + stage)
            self.assertEqual(proc.returncode, expected, (stdout + stderr).decode(errors="replace"))
            self.assertEqual(await self.physical(), physical)
        self.assertEqual(await self.issue("worker-issue"), 0)
        self.assertEqual(await self.physical(), 98)

    async def test_native_bundle_hold_and_direct_sale_share_same_lot(self):
        await self.db.mezan_component_consumption_units_v1.insert_one({"_id": "bundle-unit", "user_id": "owner",
            "state": "reserved", "bundle_leaves": [{"leaf_id": "child"}], "allocations": [{
                "location_id": "location", "lot_id": "lot", "quantity": "99",
                "inventory_identity": {"item_type": "product"}}]})
        result = await self.reconcile([self.line(2)])
        self.assertEqual((await self.hold())["reserved_quantity"], 1)
        self.assertEqual(result["shortages"][0]["missing_quantity"], 1)
        self.assertEqual(await self.physical(), 100)

    async def test_corrupt_physical_total_aborts_issue(self):
        await self.reconcile()
        await self.db[LOCATIONS].update_one({"id": "location"}, {"$set": {"occupancy.total_quantity": 101}})
        await self.assert_code("inventory_physical_total_inconsistent", self.issue())
        self.assertEqual((await self.hold())["status"], "active")
        self.assertEqual((await self.db[LOCATIONS].find_one({"id": "location"}))["occupancy"]["items"][0]["quantity"], 100)

    async def test_legacy_overlapping_holds_stop_issue_without_debit(self):
        await self.reconcile([self.line(100)])
        duplicate = deepcopy(await self.hold())
        duplicate.pop("_id")
        duplicate.update(order_number="old-overlap", id="old-overlap")
        await self.db[RESERVATIONS].insert_one(duplicate)
        await self.assert_code("inventory_reservation_exceeds_physical", self.issue())
        self.assertEqual(await self.physical(), 100)
        self.assertEqual((await self.hold())["reserved_quantity"], 100)

    async def test_partial_cancel_stable_issue_ids_and_existing_inspected_return_endpoint(self):
        from httpx import ASGITransport, AsyncClient
        from tests.test_operational_salla_release import consumed_product_fixture
        from tests.test_customer_return_restock import app_for, inspect
        from inventory_stocktake_service import movements
        from fulfillment_v2_routes import _load_inventory_evidence, _inventory_eligibility

        _, owner, location, rid, _, _ = await consumed_product_fixture(self.db)
        await self.db.users.insert_one({"id": owner, "role": "owner", "is_active": True})
        await self.db.warehouse_locations_warehouses.update_one({"id": "w"}, {"$set": {"status": "active"}})
        await self.db.mz2_atomic_owners.insert_one({"_id": owner, "physical_inventory_writes_paused": False,
            "inventory_control_revision": 1, "writes_paused": True})
        await self.db.unified_orders.insert_one({"user_id": owner, "order_number": "order",
            "g47_salla_snapshot": {"revision": 1, "source_updated_at": STAMP}})
        line = {"order_item_id": "line", "quantity": 5, "salla_product_id": "123", "mezan_product_id": "product",
            "variant_id": "v1", "requires_branch_inventory": True, "inventory_allocations": [{
                "inventory_row_key": "receipt:" + rid, "receipt_id": rid, "lot_id": rid,
                "location_id": "l", "warehouse_id": "w", "quantity": 5}]}
        await reconcile_inventory_reservations(self.db, user_id=owner, order_number="order", source_revision=1,
            source_updated_at=STAMP, lines=[line])
        await consume_inventory_reservations(self.db, user_id=owner, order_numbers=["order"],
            actor_id=owner, batch_id="partial-one", line_quantities={"order": {"line": 2}})
        before = [row for row in (await movements(self.db, {"id": owner, "role": "owner"}))["items"]
                  if row["source_type"] == "order_fulfillment"]
        self.assertEqual(len(before), 1)
        original_issue = before[0]["id"]
        await consume_inventory_reservations(self.db, user_id=owner, order_numbers=["order"],
            actor_id=owner, batch_id="partial-two", line_quantities={"order": {"line": 1}})
        after = [row for row in (await movements(self.db, {"id": owner, "role": "owner"}))["items"]
                 if row["source_type"] == "order_fulfillment"]
        self.assertEqual(len(after), 2)
        self.assertIn(original_issue, {row["id"] for row in after})
        self.assertEqual(next(row for row in after if row["id"] == original_issue)["quantity"], "2")
        await self.db.unified_orders.update_one({"user_id": owner, "order_number": "order"}, {"$set": {
            "g47_salla_snapshot.revision": 2, "g47_salla_snapshot.source_updated_at": LATER,
            "g47_salla_snapshot.cancelled": True}})
        await reconcile_inventory_reservations(self.db, user_id=owner, order_number="order", source_revision=2,
            source_updated_at=LATER, lines=[], cancelled=True)
        self.assertEqual((await self.db[LOCATIONS].find_one({"id": "l"}))["occupancy"]["total_quantity"], 5)
        async with AsyncClient(transport=ASGITransport(app=app_for(self.db)), base_url="http://test") as api:
            await inspect(self.db, api, "case", 2)
            payload = {"expected_version": 3, "order_item_id": "line", "original_issue_id": original_issue,
                "receipt_id": rid, "location_id": "l", "quantity": 2}
            response = await api.post("/api/returns-v2/cases/case/restock", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["consumed_batch_id"], "partial-one")
            replay = await api.post("/api/returns-v2/cases/case/restock", json=payload)
            self.assertEqual(replay.json(), response.json())
        updated = await self.db[LOCATIONS].find_one({"id": "l"})
        self.assertEqual(updated["occupancy"]["total_quantity"], 7)
        evidence = await _load_inventory_evidence(self.db, owner, [updated])
        self.assertIsNone(_inventory_eligibility(updated, updated["occupancy"]["items"][0], evidence))
