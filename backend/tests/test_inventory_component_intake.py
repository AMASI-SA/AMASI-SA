"""Pending-review bundles/recipes on actual owner transactions and native lots."""
import asyncio
from datetime import datetime
from decimal import Decimal
import os
import unittest

from fastapi import HTTPException

from tests import test_bundle_fulfillment_v2 as fixtures
from order_engine.models import OrderDTO, OrderItemDTO, OrderSourceDTO, PaymentDTO, ShippingDTO
import inventory_component_intake as intake
import stock_component_consumption_service as stock
import bundle_catalog_v2 as catalog


AT = "2027-01-01T10:00:00+00:00"


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires isolated loopback replica set")
class PendingComponentMongoTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.BundleMongoTests.asyncSetUp
    asyncTearDown = fixtures.BundleMongoTests.asyncTearDown
    item = fixtures.BundleMongoTests.item
    define = fixtures.BundleMongoTests.define
    lot = fixtures.BundleMongoTests.lot

    def order(self, quantity=2, number="order", items=None, method="card"):
        return OrderDTO(order_id="native-" + number, order_number=number,
            created_at=datetime.fromisoformat(AT), status="under_review",
            source=OrderSourceDTO(source_order_id="native-" + number),
            payment=PaymentDTO(method=method, status="unpaid"), shipping=ShippingDTO(),
            items=items or [OrderItemDTO(order_item_id="bundle", product_id="root", name="Synthetic bundle", quantity=quantity)])

    async def source(self, order, revision=1, cancelled=False):
        await self.db.unified_orders.update_one({"user_id": "owner", "order_number": order.order_number}, {"$set": {
            "order_date": AT, "order_status_slug": "canceled" if cancelled else "under_review",
            "raw_by_source.salla_direct": {"id": order.order_id, "reference_id": order.order_number,
                "date": AT, "updated_at": AT, "status": "canceled" if cancelled else "under_review"},
            "g47_salla_snapshot": {"revision": revision, "source_updated_at": AT,
                "cancelled": cancelled, "component_pending": True},
        }}, upsert=True)

    async def reserve(self, order=None, revision=1, decision=None):
        order = order or self.order()
        return await intake.reserve_pending_components(self.db, user_id="owner", order=order,
            source_revision=revision, source_updated_at=AT, decision=decision)

    async def units(self, number="order"):
        return await self.db[stock.UNITS].find({"order_id": number}).sort("unit_index", 1).to_list(50)

    async def recipe(self, quantity=3):
        await self.db[stock.RESOURCES].insert_one({"user_id": "owner", "id": "material",
            "kind": "stock_component", "track_inventory": True})
        await self.db[stock.PRODUCT_BINDINGS].insert_one({"user_id": "owner", "id": "recipe",
            "salla_product_id": "a", "resource_id": "material", "quantity": 2})
        item = {"item_type": "stock_component", "resource_id": "material", "receipt_id": "material-lot",
                "quantity": quantity, "configuration_key": "component-material"}
        await self.db[stock.RECEIPTS].insert_one({**item, "id": "material-lot", "user_id": "owner",
            "location_id": "loc", "warehouse_id": "warehouse", "status": "posted", "source_type": "purchase_invoice",
            "source_id": "material-purchase", "source_line_id": "material-line"})
        await self.db[stock.LOCATIONS].update_one({"id": "loc"}, {"$push": {"occupancy.items": item},
            "$inc": {"occupancy.total_quantity": quantity}})

    async def test_unpaid_missing_address_bundle_two_reserves_leaves_and_ignores_bad_sibling(self):
        await self.define([self.item("a"), self.item("b")])
        await self.lot("a", qty=3)
        await self.lot("b", qty=3)
        order = self.order()
        order.items.append(OrderItemDTO(order_item_id="missing", product_id="missing-product", name="Unknown", quantity=1))
        await self.source(order)
        result = await self.reserve(order)
        self.assertEqual(result["bundle_line_ids"], ["bundle"])
        self.assertEqual(result["blocked_line_ids"], ["missing"])
        self.assertEqual(result["shortages"], [])
        units = await self.units()
        allocated = [part for row in units for part in row["allocations"]]
        self.assertEqual(sum(Decimal(part["quantity"]) for part in allocated), 4)
        self.assertEqual({part["inventory_identity"]["product_id"] for part in allocated}, {"a", "b"})
        lifecycle = await self.db[intake.LIFECYCLES].find_one({"order_number": "order"})
        self.assertFalse(lifecycle["accepted"])
        self.assertEqual(lifecycle["state"], "inventory_reserved_awaiting_review")
        self.assertTrue((await self.db.unified_orders.find_one({"order_number": "order"}))["g47_salla_snapshot"]["component_pending"])
        self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)
        self.assertEqual(await self.db.financial_movements.count_documents({}), 0)
        self.assertEqual((await self.db[stock.LOCATIONS].find_one({"id": "loc"}))["occupancy"]["total_quantity"], 6)
        await self.reserve(order)
        self.assertEqual(units, await self.units())

    async def test_customer_selection_reserves_only_selected_leaf(self):
        await self.db[stock.PRODUCTS].update_one({"id": "root"}, {"$set": {"options": [{"id": "choice",
            "name": "Choice", "required": True, "values": [{"id": "necklace", "name": "Necklace"},
            {"id": "bracelet", "name": "Bracelet"}]}]}})
        await catalog.save_bundle(self.db, "owner", "root", {"product_type": "composite", "schema_version": 2,
            "expected_revision": 0, "items": [
                {**self.item("a"), "condition": {"option_id": "choice", "value_id": "necklace"}},
                {**self.item("b"), "condition": {"option_id": "choice", "value_id": "bracelet"}}]}, "owner")
        await self.lot("a", qty=5)
        await self.lot("b", qty=5)
        order = self.order()
        order.items[0].options_raw = [{"product_option_id": "choice", "value_id": "necklace", "value": "Necklace"}]
        await self.source(order)
        await self.reserve(order)
        allocated = [part for row in await self.units() for part in row["allocations"]]
        self.assertEqual({part["inventory_identity"]["product_id"] for part in allocated}, {"a"})
        self.assertEqual(sum(Decimal(part["quantity"]) for part in allocated), 2)

    async def test_bundle_partial_shortage_and_same_source_receipt_topup(self):
        await self.define([self.item("a"), self.item("b")])
        await self.lot("a", qty=2)
        await self.lot("b", qty=1)
        order = self.order()
        await self.source(order)
        result = await self.reserve(order)
        self.assertEqual(sum(Decimal(s["missing_quantity"]) for s in result["shortages"]), 1)
        self.assertEqual(sum(Decimal(a["quantity"]) for row in await self.units() for a in row["allocations"]), 3)
        with self.assertRaises(HTTPException) as failure:
            await stock.consume_component_stock(self.db, merchant_id="owner", order_id="order")
        self.assertEqual(failure.exception.detail["code"], "bundle_components_incomplete")
        await self.lot("b", qty=1)
        result = await self.reserve(order)
        self.assertEqual(result["shortages"], [])
        self.assertEqual(sum(Decimal(a["quantity"]) for row in await self.units() for a in row["allocations"]), 4)

    async def test_concurrent_bundle_orders_share_the_last_physical_unit(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=1)
        one, two = self.order(quantity=1, number="one"), self.order(quantity=1, number="two")
        await self.source(one)
        await self.source(two)
        results = await asyncio.gather(self.reserve(one), self.reserve(two))
        self.assertEqual(sum(len(result["shortages"]) for result in results), 1)
        rows = await self.db[stock.UNITS].find({"state": "reserved"}).to_list(10)
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 1)

    async def test_recipe_shortage_is_explicit_and_cannot_be_consumed(self):
        await self.recipe(quantity=3)
        order = self.order(items=[OrderItemDTO(order_item_id="recipe", product_id="a", name="Recipe", quantity=2)])
        await self.source(order)
        result = await self.reserve(order)
        self.assertEqual(result["component_line_ids"], ["recipe"])
        self.assertEqual(sum(Decimal(s["missing_quantity"]) for s in result["shortages"]), 1)
        rows = await self.units()
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 3)
        with self.assertRaises(HTTPException) as failure:
            await stock.consume_component_stock(self.db, merchant_id="owner", order_id="order")
        self.assertEqual(failure.exception.detail["code"], "component_inventory_shortage")
        location = await self.db[stock.LOCATIONS].find_one({"id": "loc"})
        self.assertEqual(location["occupancy"]["total_quantity"], 3)
        # Receiving is represented by an additional proven original receipt;
        # the unchanged-source inventory check consumes no new source event.
        await self.db[stock.LOCATIONS].update_one({"id": "loc"}, {"$inc": {
            "occupancy.items.0.quantity": 1, "occupancy.total_quantity": 1}})
        await self.db[stock.RECEIPTS].update_one({"id": "material-lot"}, {"$inc": {"quantity": 1}})
        result = await self.reserve(order)
        self.assertEqual(result["shortages"], [])
        self.assertEqual(sum(Decimal(a["quantity"]) for row in await self.units() for a in row["allocations"]), 4)

    async def test_recipe_quantity_decrease_releases_delta_and_keeps_frozen_recipe(self):
        await self.recipe(quantity=10)
        order = self.order(items=[OrderItemDTO(order_item_id="recipe", product_id="a", name="Recipe", quantity=3)])
        await self.source(order)
        await self.reserve(order)
        await self.db[stock.PRODUCT_BINDINGS].update_one({"id": "recipe"}, {"$set": {"quantity": 99}})
        order.items[0].quantity = 1
        await self.source(order, revision=2)
        await self.reserve(order, revision=2)
        rows = await self.units()
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows if row["state"] == "reserved" for a in row["allocations"]), 2)
        plan = await self.db[stock.PLANS].find_one({"order_id": "order"})
        self.assertEqual(len(plan["inventory_amendments"]), 1)
        self.assertEqual((await self.db[stock.LOCATIONS].find_one({"id": "loc"}))["occupancy"]["total_quantity"], 10)

    async def test_cancel_releases_only_unconsumed_holds_without_returning_stock(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=2)
        order = self.order()
        await self.source(order)
        await self.reserve(order)
        await stock.consume_component_stock(self.db, merchant_id="owner", order_id="order", units={"bundle": [1]})
        before = (await self.db[stock.LOCATIONS].find_one({"id": "loc"}))["occupancy"]["total_quantity"]
        await self.source(order, revision=2, cancelled=True)
        result = await intake.release_pending_components(self.db, user_id="owner", order_number="order", source_revision=2)
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual({row["state"] for row in await self.units()}, {"consumed", "released"})
        self.assertEqual((await self.db[stock.LOCATIONS].find_one({"id": "loc"}))["occupancy"]["total_quantity"], before)

    async def test_stale_revision_and_historical_source_create_no_holds(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=2)
        order = self.order()
        await self.source(order)
        with self.assertRaises(HTTPException) as failure:
            await self.reserve(order, revision=2)
        self.assertEqual(failure.exception.detail["code"], "component_source_event_stale")
        await self.db.unified_orders.update_one({"order_number": "order"}, {"$set": {
            "raw_by_source.salla_direct.date": "2026-01-01T00:00:00+00:00"}})
        result = await self.reserve(order)
        self.assertTrue(result["historical"])
        self.assertEqual(await self.db[stock.UNITS].count_documents({}), 0)

    async def test_invalid_edited_sibling_preserves_its_original_component_holds(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=5)
        order = self.order(items=[
            OrderItemDTO(order_item_id="first", product_id="root", name="Bundle", quantity=1),
            OrderItemDTO(order_item_id="second", product_id="root", name="Bundle", quantity=1)])
        await self.source(order)
        await self.reserve(order)
        original = [r for r in await self.units() if r["order_line_id"] == "second"]
        order.items[0].quantity = 2
        order.items[1].product_id = "unknown-edited-product"
        await self.source(order, revision=2)
        result = await self.reserve(order, revision=2)
        self.assertEqual(result["blocked_line_ids"], ["second"])
        self.assertEqual(original, [r for r in await self.units() if r["order_line_id"] == "second"])
        self.assertEqual(sum(Decimal(a["quantity"]) for row in await self.units() for a in row["allocations"]), 3)

    async def test_financially_blocked_bundle_cannot_become_executable_inventory(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=5)
        order = self.order()
        await self.source(order)
        import hashlib
        await self.db[intake.LIFECYCLES].insert_one({"_id": hashlib.sha256(b"owner:order").hexdigest(),
            "user_id": "owner", "order_number": "order", "generation": 3,
            "bundle_financial_blocked": {"bundle": "bundle_component_policy_unresolved"}})
        result = await self.reserve(order)
        self.assertEqual(result["blocked_line_ids"], ["bundle"])
        self.assertEqual(result["exceptions"][0]["code"], "bundle_component_policy_unresolved")
        self.assertEqual(await self.db[stock.UNITS].count_documents({}), 0)

    async def test_consumed_recipe_amendment_rolls_back_every_new_hold(self):
        await self.recipe(quantity=10)
        order = self.order(items=[OrderItemDTO(order_item_id="recipe", product_id="a", name="Recipe", quantity=2)])
        await self.source(order)
        await self.reserve(order)
        await stock.consume_component_stock(self.db, merchant_id="owner", order_id="order", units={"recipe": [1]})
        before = await self.units()
        order.items[0].quantity = 3
        await self.source(order, revision=2)
        with self.assertRaises(HTTPException) as failure:
            await self.reserve(order, revision=2)
        self.assertEqual(failure.exception.detail["code"], "component_consumed_amendment_requires_reconciliation")
        self.assertEqual(before, await self.units())
        self.assertEqual((await self.db[stock.LOCATIONS].find_one({"id": "loc"}))["occupancy"]["total_quantity"], 8)

    async def test_normal_acceptance_cannot_hide_old_shortage_by_appending_nonstock_line(self):
        await self.recipe(quantity=1)
        order = self.order(items=[OrderItemDTO(order_item_id="recipe", product_id="a", name="Recipe", quantity=1)])
        await self.source(order)
        await self.reserve(order)
        with self.assertRaises(HTTPException) as failure:
            await stock.reserve_component_stock(self.db, merchant_id="owner", order_id="order",
                source_version=2, source_created_at=AT, lines=[
                    {"order_line_id": "recipe", "product_id": "a", "quantity": 1},
                    {"order_line_id": "nonstock", "product_id": "b", "quantity": 1}])
        self.assertEqual(failure.exception.detail["code"], "component_inventory_shortage")
        self.assertEqual(await self.db[stock.UNITS].count_documents({"order_line_id": "nonstock"}), 0)

    async def test_simultaneous_bundle_and_recipe_edits_reallocate_one_shared_resource_pool(self):
        await self.recipe(quantity=7)
        await self.db[stock.RESOURCES].update_one({"id": "material"}, {"$set": {"unit_cost": 3, "unit": "piece"}})
        await self.define([{"kind": "resource", "resource_id": "material", "quantity": 1, "sourcing_mode": "stock"}])
        order = self.order(items=[
            OrderItemDTO(order_item_id="bundle", product_id="root", name="Bundle", quantity=2),
            OrderItemDTO(order_item_id="recipe", product_id="a", name="Recipe", quantity=2)])
        await self.source(order)
        await self.reserve(order)
        order.items[0].quantity = 1
        order.items[1].quantity = 3
        await self.source(order, revision=2)
        result = await self.reserve(order, revision=2)
        self.assertEqual(result["shortages"], [])
        rows = [row for row in await self.units() if row["state"] == "reserved"]
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 7)
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows if row["order_line_id"] == "bundle" for a in row["allocations"]), 1)
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows if row["order_line_id"] == "recipe" for a in row["allocations"]), 6)
        order.items[0].quantity = 2
        order.items[1].quantity = 2
        await self.source(order, revision=3)
        result = await self.reserve(order, revision=3)
        self.assertEqual(result["shortages"], [])
        rows = [row for row in await self.units() if row["state"] == "reserved"]
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 6)
        self.assertEqual((await self.db[stock.LOCATIONS].find_one({"id": "loc"}))["occupancy"]["total_quantity"], 7)

    async def test_unidentified_source_row_cannot_release_old_hold_and_valid_sibling_still_reserves(self):
        await self.recipe(quantity=10)
        order = self.order(items=[OrderItemDTO(order_item_id="recipe", product_id="a", name="Recipe", quantity=2)])
        await self.source(order)
        await self.reserve(order)
        before = await self.units()
        order.items[0].order_item_id = None
        order.items.append(OrderItemDTO(order_item_id="new", product_id="a", name="New recipe", quantity=1))
        await self.source(order, revision=2)
        result = await self.reserve(order, revision=2)
        self.assertIn({"order_line_id": None, "code": "component_order_line_identity_required"}, result["exceptions"])
        rows = await self.units()
        self.assertEqual(before, [row for row in rows if row["order_line_id"] == "recipe"])
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 6)

    async def test_inventory_metadata_does_not_invalidate_current_accepted_execution_ticket(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=3)
        order = self.order()
        await self.source(order)
        accepted = await stock.reserve_component_stock(self.db, merchant_id="owner", order_id="order",
            source_version=7, source_created_at=AT, lines=[{"order_line_id": "bundle", "product_id": "root", "quantity": 2}])
        import hashlib
        await self.db[intake.LIFECYCLES].insert_one({"_id": hashlib.sha256(b"owner:order").hexdigest(),
            "user_id": "owner", "order_number": "order", "generation": 7, "snapshot_revision": 1,
            "accepted": True, "state": "reserved", "plan_id": accepted["plan_id"]})
        await self.reserve(order)
        lifecycle = await self.db[intake.LIFECYCLES].find_one({"order_number": "order"})
        self.assertEqual(lifecycle["generation"], 7)
        self.assertTrue(lifecycle["accepted"])
        self.assertEqual(lifecycle["state"], "reserved")

    async def test_existing_native_plan_keeps_original_frozen_bundle_on_catalog_edit(self):
        await self.define([self.item("a")])
        await self.lot("a", qty=3)
        await self.lot("b", qty=3)
        order = self.order()
        await self.source(order)
        await stock.reserve_component_stock(self.db, merchant_id="owner", order_id="order",
            source_version=1, source_created_at=AT, lines=[{"order_line_id": "bundle", "product_id": "root", "quantity": 2}])
        before = await self.db[stock.PLANS].find_one({"order_id": "order"})
        await self.define([self.item("b")], revision=1)
        await self.reserve(order)
        lifecycle = await self.db[intake.LIFECYCLES].find_one({"order_number": "order"})
        self.assertEqual(lifecycle["bundle_intake_snapshots"]["bundle"]["frozen_definitions"],
                         before["bundle_snapshots"]["bundle"]["frozen_definitions"])
        rows = await self.units()
        self.assertEqual({a["inventory_identity"]["product_id"] for row in rows for a in row["allocations"]}, {"a"})

    async def mapped_source(self, items, revision=1):
        from order_engine.mapper import map_salla_order
        raw = {"id": "native-order", "reference_id": "order", "date": AT, "updated_at": AT,
               "status": {"slug": "under_review"}, "payment_method": "cod", "items": items}
        order = map_salla_order(raw)
        await self.source(order, revision=revision)
        await self.db.unified_orders.update_one({"order_number": "order"},
            {"$set": {"raw_by_source.salla_direct": raw}})
        return order, raw

    async def test_generated_canonical_id_cannot_reserve_or_prove_an_old_line_was_removed(self):
        from inventory_order_reconciliation import validate_source_items
        await self.recipe(quantity=10)
        initial = [{"id": "recipe", "product_id": "a", "name": "Recipe", "quantity": 2}]
        order, raw = await self.mapped_source(initial)
        await self.reserve(order, decision=validate_source_items(order, raw))
        before = await self.units()
        edited = [{"product_id": "a", "name": "Recipe", "quantity": 2},
                  {"id": "valid", "product_id": "a", "name": "Valid recipe", "quantity": 1}]
        order, raw = await self.mapped_source(edited, revision=2)
        self.assertIn(":generated:", order.items[0].order_item_id)
        decision = validate_source_items(order, raw)
        result = await self.reserve(order, revision=2, decision=decision)
        rows = await self.units()
        self.assertEqual(before, [r for r in rows if r["order_line_id"] == before[0]["order_line_id"]])
        self.assertFalse(any(":generated:" in r["order_line_id"] for r in rows))
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 6)
        self.assertIn("inventory_source_line_identity_required", {r["code"] for r in result["exceptions"]})

    async def test_canonical_default_quantity_cannot_reduce_an_existing_component_hold(self):
        from inventory_order_reconciliation import validate_source_items
        await self.recipe(quantity=10)
        order, raw = await self.mapped_source([
            {"id": "recipe", "product_id": "a", "name": "Recipe", "quantity": 2}])
        await self.reserve(order, decision=validate_source_items(order, raw))
        before = await self.units()
        order, raw = await self.mapped_source([
            {"id": "recipe", "product_id": "a", "name": "Recipe"},
            {"id": "valid", "product_id": "a", "name": "Valid recipe", "quantity": 1}], revision=2)
        self.assertEqual(order.items[0].quantity, 1)
        decision = validate_source_items(order, raw)
        self.assertFalse(decision["source_identity_uncertain"])
        result = await self.reserve(order, revision=2, decision=decision)
        rows = await self.units()
        self.assertEqual(before, [r for r in rows if r["order_line_id"] == before[0]["order_line_id"]])
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 6)
        self.assertIn("inventory_source_quantity_required", {r["code"] for r in result["exceptions"]})

    async def test_new_component_line_with_invalid_source_quantity_has_no_native_units(self):
        from inventory_order_reconciliation import validate_source_items
        await self.recipe(quantity=10)
        order, raw = await self.mapped_source([
            {"id": "invalid", "product_id": "a", "name": "Recipe", "quantity": "not-a-number"},
            {"id": "valid", "product_id": "a", "name": "Valid recipe", "quantity": 1}])
        self.assertEqual(order.items[0].quantity, 1)
        result = await self.reserve(order, decision=validate_source_items(order, raw))
        rows = await self.units()
        self.assertEqual({r["order_line_id"] for r in rows}, {order.items[1].order_item_id})
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 2)
        self.assertIn("inventory_source_quantity_required", {r["code"] for r in result["exceptions"]})

    async def test_mapping_repair_retries_same_source_with_a_new_operational_generation(self):
        from inventory_order_reconciliation import validate_source_items
        await self.recipe(quantity=10)
        order, raw = await self.mapped_source([
            {"id": "valid", "product_id": "a", "name": "Valid recipe", "quantity": 1},
            {"id": "missing", "product_id": "unmapped", "name": "Unmapped recipe", "quantity": 2}])
        decision = validate_source_items(order, raw)
        result = await self.reserve(order, decision=decision)
        self.assertIn("component_product_mapping_required", {r["code"] for r in result["exceptions"]})
        first = await self.units()
        self.assertEqual(len(first), 1)
        await self.db[stock.PRODUCTS].insert_one({"user_id": "owner", "id": "unmapped",
            "mezan_product_id": "unmapped", "salla_product_id": "unmapped", "name": "Repaired recipe"})
        await self.db[stock.PRODUCT_BINDINGS].insert_one({"user_id": "owner", "id": "repaired-binding",
            "salla_product_id": "unmapped", "resource_id": "material", "quantity": 1})
        result = await self.reserve(order, decision=decision)
        self.assertEqual(result["exceptions"], [])
        rows = await self.units()
        self.assertEqual(first, [r for r in rows if r["order_line_id"] == order.items[0].order_item_id])
        self.assertEqual(sum(Decimal(a["quantity"]) for row in rows for a in row["allocations"]), 4)
        plan = await self.db[stock.PLANS].find_one({"order_id": "order"})
        self.assertEqual(plan["source_version"]["value"], 2)
        source = await self.db.unified_orders.find_one({"order_number": "order"})
        self.assertEqual(source["g47_salla_snapshot"]["revision"], 1)
        await self.reserve(order, decision=decision)
        self.assertEqual(rows, await self.units())
        self.assertEqual((await self.db[stock.PLANS].find_one({"order_id": "order"}))["source_version"]["value"], 2)
