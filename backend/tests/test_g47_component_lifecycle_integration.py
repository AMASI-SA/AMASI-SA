"""Existing ASGI routes + real owner transactions/warehouse stock.

Only authentication/catalog enrichment/provider transport are test doubles.
No stock/transaction/service mock and no dependency on the repository conftest.
"""
import asyncio
import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

import fulfillment_v2_routes as fulfillment
import order_review_routes as review
import preparation_piece_operations as pieces
import stock_preparation_order_routes as manufacturing
import salla_integration.webhook_order_sync as webhook
import order_engine.salla_refresh as refresh
import order_engine.service as order_service
from order_engine.models import OrderDTO, OrderItemDTO, OrderSourceDTO, PaymentDTO, ShippingDTO, AddressDTO
from order_item_engine.mapper import map_order_item_identities
from stock_component_consumption_service import PLANS, UNITS, LOCATIONS, PRODUCTS, RESOURCES, PRODUCT_BINDINGS
from tests.review_legacy_contract_fixture import legacy_review_contract

WHEN = "2026-09-26T12:00:00+00:00"
LATER = "2026-09-26T13:00:00+00:00"


class ComponentRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = os.environ.get("MZ2_TEST_MONGO_URI", "")
        if not uri:
            self.skipTest("MZ2_TEST_MONGO_URI required; no production fallback")
        self.assertTrue(uri.startswith("mongodb://127.0.0.1:"))
        self.mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
        self.db = self.mongo["g47_integration_" + uuid4().hex]
        self.addCleanup(self.mongo.close)
        async def drop_fixture():
            self.assertTrue(self.db.name.startswith("g47_integration_"))
            await self.mongo.drop_database(self.db.name)
        self.addAsyncCleanup(drop_fixture)
        self.assertTrue((await self.db.command("hello")).get("setName"))
        # This successful-write fixture has explicit owner write-control state.
        await self.db.mz2_atomic_owners.insert_one({
            "_id": "owner", "revision": 0, "writes_paused": False, "control_revision": 0,
        })
        self.actor = {"id": "owner", "role": "owner", "name": "Synthetic operator"}
        await self.db.users.insert_one({**self.actor, "email": "operator@example.test"})
        await self.db.settings.insert_one({"user_id": "owner", "g47_inventory": {
            "component_lifecycle_starts_at": "2026-09-01T00:00:00+00:00",
        }})
        await self.db[PRODUCTS].insert_one({"id": "p", "mezan_product_id": "mp", "salla_product_id": "p",
            "user_id": "owner", "name": "Synthetic product", "sku": "SYN-P", "details_loaded": True})
        await self.db[RESOURCES].insert_many([
            {"id": "material", "user_id": "owner", "kind": "stock_component", "track_inventory": True},
            {"id": "service", "user_id": "owner", "kind": "service", "track_inventory": False},
        ])
        await self.db[PRODUCT_BINDINGS].insert_many([
            {"id": "recipe-material", "user_id": "owner", "salla_product_id": "p", "resource_id": "material", "quantity": 2},
            {"id": "recipe-service", "user_id": "owner", "salla_product_id": "p", "resource_id": "service", "quantity": 7},
        ])
        await self.db[LOCATIONS].insert_many([
            {"id": "materials", "user_id": "owner", "warehouse_id": "wh", "state": "occupied",
             "occupancy": {"items": [{"item_type": "stock_component", "resource_id": "material",
                 "receipt_id": "material-lot", "quantity": 20, "sku": "SYN-P",
                 "source_type": "purchase_invoice", "source_id": "material-invoice", "source_line_id": "material-line",
                 "preparation_state": "requires_preparation", "specifications": {}}], "total_quantity": 20}},
            {"id": "finished", "user_id": "owner", "warehouse_id": "wh", "state": "empty",
             "code": "FINISHED", "barcode_value": "FINISHED", "max_items": 100, "occupancy": None},
        ])
        # Seed the original posted purchase contract, not unproven positive occupancy.
        await self.db[manufacturing.INVENTORY_RECEIPTS].insert_one({
            "id": "material-lot", "idempotency_key": "material-lot", "user_id": "owner", "source_type": "purchase_invoice",
            "source_id": "material-invoice", "source_line_id": "material-line", "status": "posted",
            "location_id": "materials", "warehouse_id": "wh", "item_type": "stock_component",
            "resource_id": "material", "quantity": 20, "preparation_state": "requires_preparation", "specifications": {},
        })
        await self.db[manufacturing.WAREHOUSES].insert_one({"id": "wh", "user_id": "owner", "name": "Synthetic warehouse"})
        await self.db[manufacturing.SUPPLIERS].insert_one({"id": "supplier", "user_id": "owner", "company_name": "Synthetic supplier"})
        self.context = {"merchant_id": "owner", "actor_id": "owner", "is_owner": True,
            "permissions": {"fulfillment.pack.confirm", "fulfillment.carrier.handoff", "inventory.preparation.create", "inventory.preparation.work", "inventory.preparation.receive"},
            "responsibilities": set(), "warehouse_ids": ["wh"]}
        async def receipt_provider(db, owner, method, path, **kwargs):
            self.assertEqual(method, "GET")
            if path == "/orders":
                number = kwargs["params"]["keyword"]
                return {"data": [{"id": number, "reference_id": number}]}
            identity = path.removeprefix("/orders/")
            source = await self.db.unified_orders.find_one({"user_id": owner, "$or": [
                {"order_number": identity}, {"raw_by_source.salla_direct.id": identity}]}) or {}
            raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
            return {"data": {"id": identity, "reference_id": source.get("order_number"),
                             "status": raw.get("status"), "status_slug": raw.get("status_slug")}}
        self.patches = [
            patch("order_engine.shipping_label_service.call_salla", side_effect=receipt_provider),
            patch.object(fulfillment, "_actor_context", AsyncMock(return_value=self.context)),
            patch.object(pieces, "_actor_context", AsyncMock(return_value=self.context)),
            patch.object(manufacturing, "_actor_context", AsyncMock(return_value=self.context)),
            patch.object(manufacturing, "_validate_assigned_operator", AsyncMock(return_value={"id": "owner", "name": "Synthetic operator"})),
            patch.object(pieces, "sync_completed_carrier_label", AsyncMock(return_value={"ok": True})),
        ]
        for replacement in self.patches:
            replacement.start()
            self.addCleanup(replacement.stop)
        self.app = FastAPI()
        async def actor():
            return self.actor
        self.app.include_router(fulfillment.make_fulfillment_v2_router(self.db, actor))
        self.app.include_router(review.make_order_review_router(self.db, actor))
        self.app.include_router(pieces.make_preparation_piece_operations_router(self.db, actor))
        self.app.include_router(manufacturing.make_stock_preparation_order_router(self.db, actor))
        self.client = AsyncClient(transport=ASGITransport(app=self.app, raise_app_exceptions=False), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def asyncTearDown(self):
        if not hasattr(self, "client"):
            return
        await self.client.aclose()
        for replacement in reversed(self.patches):
            replacement.stop()
        # Registered cleanups also run when a subclass fails during asyncSetUp.
        self.assertTrue(self.db.name.startswith("g47_integration_"))

    def order(self, number="order-1", quantity=2, status="under_review", created=WHEN):
        return OrderDTO(order_id=number, order_number=number, created_at=datetime.fromisoformat(created),
            source=OrderSourceDTO(source_order_id=number), status=status,
            payment=PaymentDTO(method="cod"), shipping=ShippingDTO(address=AddressDTO(city="Synthetic city", street="Synthetic street")), items=[OrderItemDTO(
                order_item_id="line-1", product_id="p", name="Synthetic product", sku="SYN-P", quantity=quantity,
            )])

    async def on_hand(self):
        location = await self.db[LOCATIONS].find_one({"id": "materials"})
        return location["occupancy"]["items"][0]["quantity"]

    async def accept(self, order=None, sync=None, *, seed_canonical=True):
        order = order or self.order()
        # Review reads an already-ingested canonical order. Tests that mock the
        # presentation DTO still supply its original provider creation evidence.
        if seed_canonical and not await self.db.unified_orders.find_one({"user_id": "owner", "order_number": order.order_number}):
            await self.db.unified_orders.insert_one({"user_id": "owner", "order_number": order.order_number,
                "order_date": order.created_at.isoformat(),
                "order_status_slug": order.status, "order_status": order.status,
                "raw_by_source": {"salla_direct": {"date": order.created_at.isoformat(),
                    "id": order.order_id, "reference_id": order.order_number, "status": order.status}}})
        transport = sync or AsyncMock(return_value=("sent", None))
        # This helper explicitly exercises retained provider-call race guards.
        # The default fixture and direct new-route tests remain local.
        with legacy_review_contract(), \
             patch.object(review, "get_order", AsyncMock(return_value=order)), \
             patch.object(review, "_review_item_identities", AsyncMock(return_value=map_order_item_identities(order))), \
             patch.object(review, "_sync_salla_reviewed", transport):
            response = await self.client.post(f"/order-reviews-v1/{order.order_number}/complete", json={"expected_revision": 0})
        if response.status_code == 200:
            # Successful preparation fixtures explicitly include the subsequent
            # provider execution status required by assembly's positive gate.
            await self.db.unified_orders.update_one(
                {"user_id": "owner", "order_number": order.order_number}, {"$set": {
                    "order_status": "in_progress",
                    "order_status_slug": "in_progress",
                    "raw_by_source.salla_direct.status_slug": "in_progress",
                    "raw_by_source.salla_direct.status": {"slug": "in_progress", "name": "in_progress"},
                }})
        return response, transport

    async def seed_physical(self, order_number="order-1", quantity=2):
        await self.db[fulfillment.WORKFLOWS].update_one({"user_id": "owner", "order_number": order_number},
            {"$set": {"stage": "ready_to_ship", "items": [], "operational_items": []}}, upsert=True)
        await self.db[pieces.PIECES].insert_many([{
            "piece_id": f"piece-{i}", "id": f"piece-{i}", "user_id": "owner", "order_number": order_number,
            "order_item_id": "line-1", "unit_index": i, "product_id": "p",
            "status": pieces.PIECE_STATUS_READY_FOR_ASSEMBLY, "assembly_status": "pending",
        } for i in range(1, quantity + 1)])

    async def mark_piece(self, piece_id):
        return await self.client.post(f"/preparation-work-v1/assembly/pieces/{piece_id}/ready", json={"client_request_id": "synthetic-request-" + piece_id})

    async def test_acceptance_stockout_blocks_provider_and_retry_has_no_partial_reservation(self):
        await self.db[LOCATIONS].update_one({"id": "materials"}, {"$set": {"occupancy.items.0.quantity": 1, "occupancy.total_quantity": 1}})
        response, provider = await self.accept()
        self.assertEqual(response.status_code, 409, response.text)
        provider.assert_not_awaited()
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)
        self.assertEqual(await self.db[UNITS].count_documents({}), 0)
        intent = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(intent["state"], "blocked")
        self.assertTrue(intent["retry_required"])
        await self.db[LOCATIONS].update_one({"id": "materials"}, {"$set": {"occupancy.items.0.quantity": 20, "occupancy.total_quantity": 20}})
        response, provider = await self.accept()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "reserved"}), 2)
        self.assertEqual(await self.on_hand(), 20)
        units = await self.db[UNITS].find({}).to_list(10)
        self.assertTrue(all(len(unit["resource_demands"]) == 1 for unit in units))

    async def test_cancel_during_provider_call_blocks_final_acceptance(self):
        order = self.order()
        async def cancel_before_provider_response(*args):
            reserved = await self.db[UNITS].count_documents({"state": "reserved"})
            self.assertEqual(reserved, 2)
            await fulfillment.auto_route_instant_order(self.db, user_id="owner",
                order=order.model_copy(update={"status": "canceled"}), source_updated_at=LATER)
            return "sent", None
        response, _ = await self.accept(order, sync=AsyncMock(side_effect=cancel_before_provider_response))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"]["code"], "component_acceptance_changed")
        self.assertEqual(await self.db[fulfillment.WORKFLOWS].count_documents({"stage": "reviewed"}), 0)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "released"}), 2)
        self.assertEqual(await self.on_hand(), 20)

    async def _seed_approved_historical_snapshot_revision(self, *, order_number="order-1"):
        """Give the explicitly accepted legacy fixture a current source watermark."""
        await self.db[fulfillment.COMPONENT_LIFECYCLES].update_one(
            {"user_id": "owner", "order_number": order_number},
            {"$set": {"snapshot_revision": 0}},
        )
        await self.db.unified_orders.update_one(
            {"user_id": "owner", "order_number": order_number},
            {"$set": {"g47_salla_snapshot.revision": 0}},
        )

    async def _seed_current_supplier_assembly(self, *, quantity=2, direct=False, physical_quantity=None):
        """Opt in to real current Salla identities before component reservation."""
        from order_engine.mapper import map_salla_order
        raw = self.source_payload(number="order-1")
        raw["items"][0]["quantity"] = quantity
        if direct:
            raw["items"].append({**raw["items"][0], "id": "direct-line", "quantity": 1})
        order = map_salla_order(raw)
        self.assertEqual(order.items[0].order_item_id, "salla:order-1:line-1")
        await self.db.unified_orders.insert_one({
            "user_id": "owner", "order_number": order.order_number,
            "order_date": order.created_at.isoformat(),
            "order_status": order.status, "order_status_slug": order.status,
            "raw_by_source": {"salla_direct": raw},
        })
        response, _ = await self.accept(order, seed_canonical=False)
        self.assertEqual(response.status_code, 200, response.text)
        await self._seed_approved_historical_snapshot_revision()
        await self.seed_physical(quantity=quantity if physical_quantity is None else physical_quantity)
        await self.db[pieces.PIECES].update_many(
            {"user_id": "owner", "order_number": order.order_number},
            {"$set": {"order_item_id": order.items[0].order_item_id}},
        )
        return order

    async def _assert_reviewed_historical_snapshot_preserves_virtual_gates(self, *, missing):
        order = await self._seed_current_supplier_assembly(quantity=1, direct=True)
        await self.db[fulfillment.WORKFLOWS].update_one(
            {"user_id": "owner", "order_number": "order-1"},
            {"$set": {
                "stage": "reviewed",
                "items": [{
                    "order_item_id": order.items[1].order_item_id, "product_id": "p",
                    "preparation_route": "direct_assembly", "quantity": 1,
                    "direct_assembly_piece_ids": ["direct-regression"],
                }],
                "operational_items": [{
                    "operational_item_id": "operational-regression",
                    "name": "Synthetic operational work",
                }],
            }},
        )
        now = datetime.now(timezone.utc)
        await self.db[pieces.PIECES].update_one(
            {"user_id": "owner", "piece_id": "piece-1"},
            {"$set": {
                "supplier_dispatch_status": "received", "received_at": now,
                "preparation_receipt_status": "received",
                "preparation_received_at": now,
                "preparation_received_by": "synthetic-receiver",
            }},
        )
        self.context["permissions"].add("fulfillment.ready.read")
        initial = await self.client.get("/preparation-work-v1/assembly/search?q=order-1")
        self.assertEqual(initial.status_code, 200, initial.text)
        initial_rows = {row["piece_id"]: row for row in initial.json()["pieces"]}
        self.assertEqual(set(initial_rows), {
            "piece-1", "direct-regression", "operational-regression",
        })
        self.assertTrue(all(row["can_mark_ready"] for row in initial_rows.values()))

        if missing:
            await self.db[fulfillment.COMPONENT_LIFECYCLES].update_one(
                {"user_id": "owner", "order_number": "order-1"},
                {"$unset": {"snapshot_revision": ""}},
            )
        else:
            await self.db.unified_orders.update_one(
                {"user_id": "owner", "order_number": "order-1"},
                {"$set": {"g47_salla_snapshot.revision": 1}},
            )
        before_lifecycle = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        before_stock = await self.on_hand()
        preview = await self.client.get("/preparation-work-v1/assembly/search?q=order-1")
        self.assertEqual(preview.status_code, 200, preview.text)
        rows = {row["piece_id"]: row for row in preview.json()["pieces"]}
        self.assertTrue(rows["piece-1"]["can_mark_ready"])
        self.assertIsNone(rows["piece-1"]["assembly_blocker_code"])
        for piece_id in ("direct-regression", "operational-regression"):
            self.assertTrue(rows[piece_id]["can_mark_ready"], piece_id)
            self.assertIsNone(rows[piece_id]["assembly_blocker_code"])
        self.assertEqual(
            await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({}), before_lifecycle,
        )
        ready = await self.mark_piece("piece-1")
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertFalse(ready.json()["idempotent"])
        self.assertFalse(ready.json()["progress"]["order_completed"])
        saved = await self.db[pieces.PIECES].find_one({"piece_id": "piece-1"})
        self.assertEqual(saved["assembly_status"], "ready")
        deferred = {"state": "deferred", "reason": "component_source_snapshot_stale"}
        self.assertEqual(saved["assembly_component_consumption"], deferred)
        event = await self.db[pieces.PIECE_EVENTS].find_one({
            "piece_id": "piece-1", "event_type": "assembly_piece_marked_ready",
        })
        self.assertEqual(event["component_consumption"], deferred)
        self.assertEqual(await self.on_hand(), before_stock)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 0)
        self.assertEqual(await self.db[pieces.PIECE_EVENTS].count_documents({}), 1)
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 0)
        workflow = await self.db[fulfillment.WORKFLOWS].find_one({"order_number": "order-1"})
        self.assertEqual(workflow["stage"], "in_progress")

        # The current Salla order remains in progress. Virtual Ready is allowed
        # independently of component cancellation; stock consumption stays deferred.
        await self.db[fulfillment.COMPONENT_LIFECYCLES].update_one(
            {"user_id": "owner", "order_number": "order-1"},
            {"$set": {"cancelled": True}},
        )
        invalid_plan = await self.client.get("/preparation-work-v1/assembly/search?q=order-1")
        self.assertEqual(invalid_plan.status_code, 200, invalid_plan.text)
        cancelled_rows = {row["piece_id"]: row for row in invalid_plan.json()["pieces"]}
        self.assertTrue(cancelled_rows["piece-1"]["can_mark_ready"])
        self.assertIsNone(cancelled_rows["piece-1"]["assembly_blocker_code"])
        for piece_id in ("direct-regression", "operational-regression"):
            self.assertTrue(cancelled_rows[piece_id]["can_mark_ready"], piece_id)
            self.assertIsNone(cancelled_rows[piece_id]["assembly_blocker_code"])
            ready = await self.mark_piece(piece_id)
            self.assertEqual(ready.status_code, 200, ready.text)
            self.assertTrue(ready.json()["piece"]["assembly_ready"])
            self.assertEqual(ready.json()["progress"]["order_completed"],
                             piece_id == "operational-regression")
        retry = await self.mark_piece("piece-1")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()["idempotent"])
        self.assertTrue(retry.json()["progress"]["order_completed"])
        self.assertEqual(await self.on_hand(), before_stock)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 0)
        self.assertEqual(await self.db[pieces.PIECE_EVENTS].count_documents({}), 3)
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 1)

    async def test_reviewed_historical_missing_revision_preserves_virtual_readiness(self):
        await self._assert_reviewed_historical_snapshot_preserves_virtual_gates(missing=True)

    async def test_reviewed_historical_newer_revision_preserves_virtual_readiness(self):
        await self._assert_reviewed_historical_snapshot_preserves_virtual_gates(missing=False)

    async def test_reviewed_historical_received_supplier_ready_promotes_without_shipping(self):
        from product_fulfillment_rules import shipping_address_is_complete
        order = await self._seed_current_supplier_assembly()
        # All current source units exist; an explicitly missing delivery
        # address must still prevent shipment after every piece becomes Ready.
        await self.db.unified_orders.update_one(
            {"user_id": "owner", "order_number": order.order_number},
            {"$unset": {"raw_by_source.salla_direct.shipping_address": ""}},
        )
        current = await pieces._current_assembly_order(self.db, user_id="owner", order_number=order.order_number)
        self.assertFalse(shipping_address_is_complete(current.shipping))
        await self.db[fulfillment.WORKFLOWS].update_one(
            {"user_id": "owner", "order_number": "order-1"},
            {"$set": {"stage": "reviewed"}},
        )
        now = datetime.now(timezone.utc)
        await self.db[pieces.PIECES].update_one(
            {"user_id": "owner", "piece_id": "piece-1"},
            {"$set": {
                "supplier_dispatch_status": "received",
                "received_at": now,
                "preparation_receipt_status": "received",
                "preparation_received_at": now,
                "preparation_received_by": "synthetic-receiver",
            }},
        )
        self.context["permissions"].add("fulfillment.ready.read")
        preview = await self.client.get(
            "/preparation-work-v1/assembly/search?q=order-1"
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["stage"], "reviewed")
        rows = {row["piece_id"]: row for row in preview.json()["pieces"]}
        self.assertTrue(rows["piece-1"]["can_mark_ready"])
        self.assertFalse(rows["piece-2"]["can_mark_ready"])
        before_stock = await self.on_hand()
        ready = await self.mark_piece("piece-1")
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertFalse(ready.json()["idempotent"])
        self.assertFalse(ready.json()["progress"]["order_completed"])
        self.assertEqual(ready.json()["progress"]["stage"], "in_progress")
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 0)
        after_stock = await self.on_hand()
        self.assertEqual(before_stock, 20)
        self.assertEqual(after_stock, 18)
        repeat = await self.mark_piece("piece-1")
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertTrue(repeat.json()["idempotent"])
        self.assertEqual(await self.on_hand(), after_stock)
        self.assertEqual(await self.db[pieces.PIECE_EVENTS].count_documents({
            "piece_id": "piece-1", "event_type": "assembly_piece_marked_ready",
        }), 1)
        # The last unit has real supplier and employee receipt evidence;
        # incomplete shipping data must not discard either Ready or stock use.
        await self.db[pieces.PIECES].update_one(
            {"user_id": "owner", "piece_id": "piece-2"},
            {"$set": {
                "supplier_dispatch_status": "received",
                "received_at": now,
                "preparation_receipt_status": "received",
                "preparation_received_at": now,
                "preparation_received_by": "synthetic-receiver",
            }},
        )
        last = await self.mark_piece("piece-2")
        self.assertEqual(last.status_code, 200, last.text)
        # Current product coverage alone does not supply a missing address.
        self.assertFalse(last.json()["progress"]["order_completed"])
        self.assertEqual(last.json()["progress"]["stage"], "in_progress")
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 0)
        self.assertEqual(await self.on_hand(), 16)
        rows = await self.db[pieces.PIECES].find({
            "user_id": "owner", "order_number": "order-1",
        }).to_list(None)
        plan = await self.db[PLANS].find_one({
            "user_id": "owner", "order_id": "order-1",
        })
        units = await self.db[UNITS].find({
            "user_id": "owner", "plan_id": plan["_id"],
        }).to_list(None)
        identities = {
            (unit["order_line_id"], unit["unit_index"]) for unit in units
        }
        self.assertTrue(pieces._historical_reviewed_source_units_covered(
            current, rows, identities,
        ))
        self.assertTrue(all(unit["state"] == "consumed" for unit in units))
        replay = await self.mark_piece("piece-2")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["idempotent"])
        self.assertEqual(await self.on_hand(), 16)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 2)
        self.assertEqual(await self.db[pieces.PIECE_EVENTS].count_documents({
            "event_type": "assembly_piece_marked_ready",
        }), 2)
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 0)

    async def test_reviewed_historical_missing_source_unit_cannot_create_shipment(self):
        from product_fulfillment_rules import shipping_address_is_complete
        # Current source and stock plan require two units; only one card exists.
        order = await self._seed_current_supplier_assembly(physical_quantity=1)
        current = await pieces._current_assembly_order(self.db, user_id="owner", order_number=order.order_number)
        self.assertTrue(shipping_address_is_complete(current.shipping))
        await self.db[fulfillment.WORKFLOWS].update_one(
            {"user_id": "owner", "order_number": "order-1"},
            {"$set": {"stage": "reviewed"}},
        )
        now = datetime.now(timezone.utc)
        await self.db[pieces.PIECES].update_one(
            {"user_id": "owner", "piece_id": "piece-1"},
            {"$set": {
                "supplier_dispatch_status": "received",
                "received_at": now,
                "preparation_receipt_status": "received",
                "preparation_received_at": now,
                "preparation_received_by": "synthetic-receiver",
            }},
        )
        ready = await self.mark_piece("piece-1")
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertFalse(ready.json()["progress"]["order_completed"])
        self.assertEqual(ready.json()["progress"]["stage"], "in_progress")
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 0)

    async def test_physical_completion_rolls_back_stock_and_ready_state_on_event_failure(self):
        response, _ = await self.accept()
        self.assertEqual(response.status_code, 200, response.text)
        await self.seed_physical()
        response = await self.mark_piece("piece-1")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.on_hand(), 18)
        await self.db.command({"collMod": pieces.PIECE_EVENTS, "validator": {"event_type": {"$ne": "assembly_piece_marked_ready"}}, "validationLevel": "strict"})
        response = await self.mark_piece("piece-2")
        self.assertEqual(response.status_code, 500, response.text)
        self.assertEqual(await self.on_hand(), 18)
        self.assertEqual((await self.db[pieces.PIECES].find_one({"piece_id": "piece-2"}))["assembly_status"], "pending")
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 1)
        await self.db.command({"collMod": pieces.PIECE_EVENTS, "validator": {}})
        response = await self.mark_piece("piece-2")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.on_hand(), 16)
        response = await self.mark_piece("piece-2")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["idempotent"])
        self.assertEqual(await self.on_hand(), 16)

    async def test_partial_production_assembly_consumes_received_unit_once_without_shipping(self):
        order = await self._seed_current_supplier_assembly()
        await self.db[fulfillment.WORKFLOWS].update_one({"user_id": "owner", "order_number": "order-1"},
            {"$set": {"stage": "in_progress", "preparation_receipt_status": "partial"}})
        now = datetime.now(timezone.utc)
        await self.db[pieces.PIECES].update_one({"piece_id": "piece-1"}, {"$set": {
            "supplier_dispatch_status": "received", "received_at": now,
            "preparation_receipt_status": "received", "preparation_received_at": now,
            "preparation_received_by": "synthetic-receiver"}})
        await self.db[pieces.PIECES].update_one({"piece_id": "piece-2"}, {"$set": {
            "supplier_dispatch_status": "sent", "status": "in_progress", "preparation_receipt_status": "pending"}})
        self.assertEqual(await self.on_hand(), 20)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "reserved"}), 2)

        response = await self.mark_piece("piece-1")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["idempotent"])
        self.assertEqual(response.json()["progress"]["stage"], "in_progress")
        self.assertFalse(response.json()["progress"]["order_completed"])
        self.assertIsNone(response.json()["progress"]["print_batch_id"])
        self.assertEqual(await self.on_hand(), 18)
        unit_one = await self.db[UNITS].find_one({"order_id": "order-1", "order_line_id": order.items[0].order_item_id, "unit_index": 1})
        unit_two = await self.db[UNITS].find_one({"order_id": "order-1", "order_line_id": order.items[0].order_item_id, "unit_index": 2})
        self.assertEqual(unit_one["state"], "consumed")
        self.assertEqual(unit_two["state"], "reserved")
        self.assertEqual(unit_one["allocations"][0]["lot_id"], "material-lot")
        self.assertEqual(unit_one["allocations"][0]["quantity"], "2")

        retry = await self.mark_piece("piece-1")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()["idempotent"])
        self.assertEqual(await self.on_hand(), 18)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 1)
        self.assertEqual(await self.db[pieces.PIECE_EVENTS].count_documents({"piece_id": "piece-1", "event_type": "assembly_piece_marked_ready"}), 1)

        blocked = await self.mark_piece("piece-2")
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(blocked.json()["detail"]["code"], "assembly_piece_supplier_receipt_required")
        self.assertEqual(await self.on_hand(), 18)
        self.assertEqual((await self.db[pieces.PIECES].find_one({"piece_id": "piece-2"}))["assembly_status"], "pending")
        workflow = await self.db[fulfillment.WORKFLOWS].find_one({"user_id": "owner", "order_number": "order-1"})
        self.assertEqual(workflow["stage"], "in_progress")
        self.assertEqual(workflow["assembly_status"], "in_progress")
        self.assertFalse(workflow.get("shipping_print_batch_id"))
        self.assertEqual(await self.db[pieces.SHIPPING_BATCHES].count_documents({}), 0)
        self.assertEqual(await self.db.accounting_journal_groups_v2.count_documents({}), 0)
        self.assertEqual(await self.db.general_ledger.count_documents({}), 0)

    async def test_claimed_cancel_releases_only_unconsumed_and_stale_refresh_cannot_resurrect(self):
        order = self.order()
        response, _ = await self.accept(order)
        self.assertEqual(response.status_code, 200, response.text)
        await self.seed_physical()
        self.assertEqual((await self.mark_piece("piece-1")).status_code, 200)
        await self.db[fulfillment.WORKFLOWS].update_one({"order_number": order.order_number}, {"$set": {"claim_batch_id": "already-claimed"}})
        result = await fulfillment.auto_route_instant_order(self.db, user_id="owner",
            order=order.model_copy(update={"status": "canceled"}), source_updated_at=LATER)
        self.assertEqual(result["component_lifecycle"]["state"], "reconciliation_required")
        self.assertEqual(await self.db[UNITS].count_documents({"state": "released"}), 1)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 1)
        self.assertEqual(await self.on_hand(), 18)
        result = await fulfillment.auto_route_instant_order(self.db, user_id="owner", order=order, source_updated_at=WHEN)
        self.assertEqual(result["component_lifecycle"]["state"], "stale_ignored")
        result = await fulfillment.auto_route_instant_order(self.db, user_id="owner", order=order, source_updated_at="2026-09-26T14:00:00+00:00")
        self.assertFalse(result["component_lifecycle"]["accepted"])
        self.assertEqual(await self.db[UNITS].count_documents({"state": "reserved"}), 0)

    async def test_rollout_cutoff_is_explicit_and_historical_refresh_never_backfills(self):
        await self.db.settings.update_one({"user_id": "owner"}, {"$unset": {"g47_inventory": ""}})
        result = await fulfillment.auto_route_instant_order(self.db, user_id="owner", order=self.order(), source_updated_at=WHEN)
        self.assertEqual(result["component_lifecycle"]["error_code"], "component_canonical_order_required")
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)
        await self.db.settings.update_one({"user_id": "owner"}, {"$set": {"g47_inventory.component_lifecycle_starts_at": WHEN}})
        result = await fulfillment.auto_route_instant_order(self.db, user_id="owner",
            order=self.order(number="historical", created="2020-01-01T00:00:00+00:00"), source_updated_at=WHEN)
        self.assertEqual(result["component_lifecycle"]["error_code"], "component_canonical_order_required")
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)

    async def test_manufacturing_receipt_and_prebuilt_virtual_completion_do_not_consume_twice(self):
        await self.db[PRODUCTS].update_one({"id": "p"}, {"$set": {
            "options": [{"id": "color", "name": "اللون", "required": True, "values": [{"id": "gold", "name": "ذهبي"}]}],
            "custom_fields": [{"id": "engraving", "name": "الاسم", "required": True, "type": "text", "values": []}],
        }})
        response = await self.client.post("/inventory-v2/stock-preparation-orders", json={
            "idempotency_key": "manufacture-synthetic", "supplier_id": "supplier", "assigned_employee_id": "owner",
            "destination_warehouse_id": "wh", "items": [{"product_id": "mp", "quantity": 2, "specifications": [{"name": "اللون", "value": "ذهبي"}, {"name": "الاسم", "value": "AbC"}]}],
        })
        self.assertEqual(response.status_code, 201, response.text)
        work = response.json()["order"]
        order_id, item_id = work["id"], work["items"][0]["id"]
        self.assertEqual(await self.on_hand(), 20)
        for revision, action in ((1, "start_preparation"), (2, "mark_ready_for_receipt")):
            response = await self.client.post(f"/inventory-v2/stock-preparation-orders/{order_id}/actions", json={"action": action, "expected_revision": revision})
            self.assertEqual(response.status_code, 200, response.text)
        receipts = []
        for index in (1, 2):
            payload = {"idempotency_key": f"manufacture-receipt-{index}", "item_id": item_id,
                "location_id": "finished", "scanned_barcode": "FINISHED", "quantity": 1}
            response = await self.client.post(f"/inventory-v2/stock-preparation-orders/{order_id}/receipts", json=payload)
            self.assertEqual(response.status_code, 201, response.text)
            receipt = response.json()["receipt"]
            self.assertEqual(len(receipt["component_provenance"]["units"]), 1)
            self.assertEqual(receipt["component_provenance"]["units"][0]["unit_index"], index)
            receipts.append(receipt)
        self.assertEqual(await self.on_hand(), 16)
        replay = await self.client.post(f"/inventory-v2/stock-preparation-orders/{order_id}/receipts", json=payload)
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertTrue(replay.json()["duplicate"])
        self.assertEqual(await self.on_hand(), 16)
        await self.db[fulfillment.WORKFLOWS].insert_one({"user_id": "owner", "order_number": "prebuilt-sale", "stage": "pending_review",
            "revision": 0, "items": [{"order_item_id": "line-1", "preparation_route": "direct_assembly", "product_id": "p", "quantity": 1}]})
        order = self.order(number="prebuilt-sale", quantity=1)
        order.items[0] = order.items[0].model_copy(update={
            "options_raw": [{"id": "color", "name": "اللون", "value": {"id": "gold", "name": "ذهبي"}}],
            "options_normalized": {"اللون": "ذهبي"},
            "custom_fields": [{"id": "engraving", "name": "الاسم", "value": "AbC"}],
        })
        response, _ = await self.accept(order)
        self.assertEqual(response.status_code, 200, response.text)
        workflow = await self.db[fulfillment.WORKFLOWS].find_one({"order_number": "prebuilt-sale"})
        piece_id = workflow["items"][0]["direct_assembly_piece_ids"][0]
        response = await self.mark_piece(piece_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.on_hand(), 16)
        unit = await self.db[UNITS].find_one({"order_id": "prebuilt-sale"})
        self.assertTrue(unit["prebuilt"])
        self.assertEqual(unit["state"], "consumed")
        product_rows = fulfillment._inventory_rows(await self.db[LOCATIONS].find({}).to_list(10))
        self.assertFalse(any(row["location_id"] == "materials" for row in product_rows))
        await self.db[manufacturing.INVENTORY_RECEIPTS].insert_one({"id": "base-purchase", "user_id": "owner",
            "source_type": "purchase_invoice", "status": "posted", "quantity": 1,
            "idempotency_key": "base-purchase", "source_id": "base-invoice", "source_line_id": "base-line",
            "location_id": "base", "warehouse_id": "wh", "product_id": "mp",
            "preparation_state": "requires_preparation", "specifications": {}})
        await self.db[LOCATIONS].insert_one({"id": "base", "user_id": "owner", "warehouse_id": "wh", "state": "occupied",
            "occupancy": {"total_quantity": 1, "items": [{"receipt_id": "base-purchase", "source_type": "purchase_invoice",
                "product_id": "mp", "sku": "SYN-P", "quantity": 1, "preparation_state": "requires_preparation", "specifications": {}}]}})
        await self.db[fulfillment.WORKFLOWS].insert_one({"user_id": "owner", "order_number": "mixed-sale", "stage": "pending_review",
            "revision": 0, "items": [{"order_item_id": "line-1", "preparation_route": "direct_assembly", "product_id": "p", "quantity": 2}]})
        mixed_order = order.model_copy(update={"order_id": "mixed-sale", "order_number": "mixed-sale",
            "items": [order.items[0].model_copy(update={"quantity": 2})]})
        result, _ = await self.accept(mixed_order)
        self.assertEqual(result.status_code, 200, result.text)
        mixed_units = await self.db[UNITS].find({"order_id": "mixed-sale"}).to_list(10)
        self.assertEqual(sum(bool(unit.get("prebuilt")) for unit in mixed_units), 1)
        self.assertEqual(await self.on_hand(), 16)
        mixed_workflow = await self.db[fulfillment.WORKFLOWS].find_one({"order_number": "mixed-sale"})
        for unit_id in mixed_workflow["items"][0]["direct_assembly_piece_ids"]:
            result = await self.mark_piece(unit_id)
            self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(await self.on_hand(), 14)


    def source_payload(self, number="intake-order", version=WHEN, status="under_review"):
        return {"id": number, "reference_id": number, "date": WHEN, "updated_at": version,
            "status": {"slug": status, "name": status}, "payment_method": "cod",
            "amounts": {"total": {"amount": 100, "currency": "SAR"}},
            "shipping_address": {"city": "Synthetic city", "street": "Synthetic street"},
            "items": [{"id": "line-1", "product_id": "p", "name": "Synthetic product", "sku": "SYN-P", "quantity": 2}]}

    async def webhook(self, payload, event="order.created"):
        with patch.object(webhook, "_resolve_user_id", AsyncMock(return_value="owner")), \
             patch("mezan_attribution_ledger_sync.safe_sync_order_to_attribution_ledger", AsyncMock(return_value={"synced": False})), \
             patch("first_party_attribution.link_order_attribution", AsyncMock(return_value={"linked": False})):
            return await webhook.sync_order_from_verified_webhook(self.db, {"event": event, "merchant": "synthetic-store", "data": payload})

    async def refresh(self, payload, **refresh_options):
        async def provider(_db, _user, method, path, **kwargs):
            self.assertEqual(method, "GET")
            if path == "/orders/items":
                return {"data": payload["items"]}
            if path == "/orders/" + payload["id"]:
                return {"data": payload}
            self.fail("Unexpected external route: " + path)
        async def bank(_db, _user, details):
            return details
        with patch.object(refresh, "call_salla", provider), patch.object(refresh, "_enrich_order_receiving_bank", bank):
            return await refresh.refresh_order_from_salla(self.db, "owner", payload["reference_id"], force=True, **refresh_options)

    async def test_lookup_refresh_preserves_accepted_legacy_components(self):
        await self.db.settings.update_one({"user_id": "owner"}, {"$unset": {"g47_inventory": ""}})
        await self.assert_lookup_refresh_preserves_components(fulfillment.LEGACY_COMPONENT_COHORT)

    async def test_lookup_refresh_preserves_reserved_components(self):
        await self.assert_lookup_refresh_preserves_components("reserved")

    async def test_lookup_refresh_preserves_consumed_components(self):
        await self.assert_lookup_refresh_preserves_components("reserved", consume=True)

    async def test_lookup_newer_nonmaterial_snapshot_preserves_acceptance(self):
        payload = self.source_payload(status="in_progress")
        intake = await self.webhook(payload)
        self.assertTrue(intake["synced"], intake)
        before = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertTrue((before or {}).get("accepted") is True, {"initial_intake": intake.get("auto_fulfillment"),
            "initial_lifecycle": {key: (before or {}).get(key) for key in ("accepted", "retry_required", "state", "generation", "error_code")}})
        inventory = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
        payload["updated_at"] = LATER
        result = await self.refresh(payload, allow_auto_fulfillment=False)
        accepted = result["auto_fulfillment"]["component_revalidation"]["accepted"]
        diagnostic = None
        if not accepted:
            from order_engine.repository import MongoOrderRepository
            current_source = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]}) or {}
            current_order = await order_service.get_order(MongoOrderRepository(self.db),
                user_id="owner", order_number=payload["reference_id"])
            current_plan = await self.db[PLANS].find_one({"order_id": payload["reference_id"]}) or {}
            diagnostic = {"initial_intake": intake.get("auto_fulfillment"),
                "initial_lifecycle": {key: before.get(key) for key in (
                    "accepted", "retry_required", "state", "generation", "snapshot_revision",
                    "source_fingerprint", "source_updated_at", "error_code")},
                "revalidation": result["auto_fulfillment"]["component_revalidation"],
                "current_watermark": current_source.get("g47_salla_snapshot"),
                "current_fingerprint": fulfillment.component_order_fingerprint(current_order),
                "current_provider_version": fulfillment.component_provider_version(
                    (current_source.get("raw_by_source") or {}).get("salla_direct") or {}, created_event=True),
                "plan": {key: current_plan.get(key) for key in ("state", "source_version", "reconciliation_required")}}
        self.assertTrue(accepted, diagnostic)
        current = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(current["source_updated_at"], fulfillment.component_source_time(LATER))
        self.assertEqual(current["generation"], before["generation"])
        for name, documents in inventory.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def test_repeated_snapshot_does_not_wait_for_fulfillment_callback(self):
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        async def persist(scoped):
            return {}
        result = await fulfillment.persist_component_source_snapshot(self.db, user_id="owner",
            order_number=payload["reference_id"], payload=payload, persist=persist)
        source = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]})
        self.assertFalse(source["g47_salla_snapshot"]["component_pending"])
        lifecycle = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(lifecycle["snapshot_revision"], result["snapshot_revision"])

    async def test_employee_receipt_survives_identical_snapshot_between_two_pieces(self):
        await self.db.settings.update_one({"user_id": "owner"}, {"$unset": {"g47_inventory": ""}})
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        selector = {"user_id": "owner", "order_number": payload["reference_id"]}
        await self.db[fulfillment.WORKFLOWS].update_one(selector, {"$set": {
            "stage": "in_progress", "completion_mode": "mezan_local_v1",
            "review_completion_operation_id": "synthetic-proof", "items": [],
        }}, upsert=True)
        await self.db.order_review_completion_operations.insert_one({**selector,
            "_id": "synthetic-proof", "state": "completed", "completion_mode": "mezan_local_v1"})
        await self.db[pieces.PIECES].insert_many([{**selector,
            "id": f"receipt-{n}", "piece_id": f"receipt-{n}", "order_item_id": "line-1",
            "unit_index": n, "status": pieces.PIECE_STATUS_READY_FOR_RECEIPT,
            "responsible_employee_id": "synthetic-preparer", "assignment_status": "assigned",
            "supplier_dispatch_status": "received", "services": [],
            "execution_status": "received_from_supplier", "received_at": WHEN,
        } for n in (1, 2)])
        first = await self.client.post("/preparation-work-v1/receiving/pieces/receipt-1/receive",
            json={"client_request_id": "synthetic-first"})
        self.assertEqual(first.status_code, 200, first.text)
        inventory = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
        workflow = await self.db[fulfillment.WORKFLOWS].find_one(selector)
        async def persist(scoped):
            return {}
        await fulfillment.persist_component_source_snapshot(self.db, user_id="owner",
            order_number=payload["reference_id"], payload=payload, persist=persist)
        self.assertEqual(await self.db[fulfillment.WORKFLOWS].find_one(selector), workflow)
        second = await self.client.post("/preparation-work-v1/receiving/pieces/receipt-2/receive",
            json={"client_request_id": "synthetic-second"})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(await self.db[pieces.PIECES].count_documents({"preparation_receipt_status": "received"}), 2)
        for name, documents in inventory.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def seed_historical_receipt_gap(self):
        await self.db.settings.update_one({"user_id": "owner"}, {"$unset": {"g47_inventory": ""}})
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        selector = {"user_id": "owner", "order_number": payload["reference_id"]}
        await self.db[fulfillment.WORKFLOWS].update_one(selector, {"$set": {
            "stage": "in_progress", "completion_mode": "mezan_local_v1",
            "review_completion_operation_id": "synthetic-proof", "items": [],
        }}, upsert=True)
        await self.db.order_review_completion_operations.insert_one({**selector,
            "_id": "synthetic-proof", "state": "completed", "completion_mode": "mezan_local_v1"})
        await self.db[pieces.PIECES].insert_one({**selector,
            "id": "historical-piece", "piece_id": "historical-piece", "order_item_id": "line-1",
            "unit_index": 1, "status": pieces.PIECE_STATUS_READY_FOR_RECEIPT,
            "responsible_employee_id": "synthetic-preparer", "assignment_status": "assigned",
            "supplier_dispatch_status": "received", "services": [],
            "execution_status": "received_from_supplier", "received_at": WHEN,
        })
        await self.db.unified_orders.update_one(selector, {
            "$inc": {"g47_salla_snapshot.revision": 1},
            "$set": {"g47_salla_snapshot.component_pending": True},
        })
        return selector, payload

    async def test_employee_receipt_preserves_historical_pending_snapshot(self):
        selector, _ = await self.seed_historical_receipt_gap()
        inventory = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
        result = await self.client.post("/preparation-work-v1/receiving/pieces/historical-piece/receive",
            json={"client_request_id": "synthetic-historical-receipt"})
        self.assertEqual(result.status_code, 200, result.text)
        source = await self.db.unified_orders.find_one(selector)
        self.assertTrue(source["g47_salla_snapshot"]["component_pending"])
        self.assertEqual(await self.db[pieces.PIECES].count_documents({"preparation_receipt_status": "received"}), 1)
        for name, documents in inventory.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def test_historical_receipt_without_review_proof_keeps_components_unchanged(self):
        selector, _ = await self.seed_historical_receipt_gap()
        await self.db.order_review_completion_operations.delete_many({})
        names = ["unified_orders", PLANS, UNITS, LOCATIONS, fulfillment.COMPONENT_LIFECYCLES, "order_review_completion_operations"]
        before = {name: await self.db[name].find({}).to_list(100) for name in names}
        result = await self.client.post("/preparation-work-v1/receiving/pieces/historical-piece/receive",
            json={"client_request_id": "synthetic-missing-proof"})
        self.assertEqual(result.status_code, 200, result.text)
        for name, documents in before.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents, name)

    async def test_historical_receipt_with_changed_components_keeps_components_unchanged(self):
        selector, payload = await self.seed_historical_receipt_gap()
        payload["items"][0]["quantity"] = 3
        await self.refresh(payload, allow_auto_fulfillment=False)
        names = ["unified_orders", PLANS, UNITS, LOCATIONS, fulfillment.COMPONENT_LIFECYCLES, "order_review_completion_operations"]
        before = {name: await self.db[name].find({}).to_list(100) for name in names}
        result = await self.client.post("/preparation-work-v1/receiving/pieces/historical-piece/receive",
            json={"client_request_id": "synthetic-material-change"})
        self.assertEqual(result.status_code, 200, result.text)
        for name, documents in before.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents, name)

    async def test_revalidation_keeps_newer_timestamp_and_safety_flags_blocked(self):
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        selector = {"user_id": "owner", "order_number": payload["reference_id"]}
        snapshot = await self.db.unified_orders.find_one(selector)
        lifecycle = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one(selector)
        plan_selector = {"user_id": "owner", "order_id": payload["reference_id"]}
        plan = await self.db[PLANS].find_one(plan_selector)
        cases = [
            ("unified_orders", {"g47_salla_snapshot.requires_authoritative_refresh": True}),
            ("unified_orders", {"g47_salla_snapshot.source_updated_at": LATER}),
            (fulfillment.COMPONENT_LIFECYCLES, {"retry_required": True}),
            (fulfillment.COMPONENT_LIFECYCLES, {"cancelled": True}),
            (fulfillment.COMPONENT_LIFECYCLES, {"accepted": False}),
            (fulfillment.COMPONENT_LIFECYCLES, {"generation": lifecycle["generation"] + 1}),
            (PLANS, {"state": "cancelled"}),
            (PLANS, {"reconciliation_required": True}),
        ]
        for collection, changes in cases:
            with self.subTest(collection=collection, field=next(iter(changes))):
                await self.db.unified_orders.replace_one(selector, snapshot)
                await self.db[fulfillment.COMPONENT_LIFECYCLES].replace_one(selector, lifecycle)
                await self.db[PLANS].replace_one(plan_selector, plan)
                await self.db.unified_orders.update_one(selector,
                    {"$set": {"g47_salla_snapshot.component_pending": True}})
                await self.db[collection].update_one(plan_selector if collection == PLANS else selector, {"$set": changes})
                result = await fulfillment.revalidate_unchanged_component_snapshot(self.db, **selector,
                    source_revision=snapshot["g47_salla_snapshot"]["revision"])
                self.assertFalse(result["accepted"])
                self.assertTrue((await self.db.unified_orders.find_one(selector))["g47_salla_snapshot"]["component_pending"])

    async def assert_lookup_refresh_preserves_components(self, expected_state, consume=False):
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        before = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(before["state"], expected_state)
        if consume:
            from stock_component_consumption_service import consume_component_stock
            await consume_component_stock(self.db, merchant_id="owner", order_id=payload["reference_id"])
            self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 2)
        inventory = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
        result = await self.refresh(payload, allow_auto_fulfillment=False)
        self.assertTrue(result["ok"], result)
        source = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]})
        self.assertFalse(source["g47_salla_snapshot"]["component_pending"])
        current = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(current["snapshot_revision"], source["g47_salla_snapshot"]["revision"])
        self.assertEqual(current["generation"], before["generation"])
        self.assertFalse(result["auto_fulfillment"]["attempted"])
        for name, documents in inventory.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def test_lookup_changed_quantity_stays_pending_without_stock_writes(self):
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        inventory = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
        payload["items"][0]["quantity"] = 3
        result = await self.refresh(payload, allow_auto_fulfillment=False)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["auto_fulfillment"]["component_revalidation"]["accepted"])
        source = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]})
        self.assertTrue(source["g47_salla_snapshot"]["component_pending"])
        for name, documents in inventory.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def test_stuck_snapshot_preview_and_apply_recheck(self):
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        async def persist(scoped):
            return {}
        saved = await fulfillment.persist_component_source_snapshot(self.db, user_id="owner",
            order_number=payload["reference_id"], payload=payload, persist=persist)
        kwargs = {"user_id": "owner", "order_number": payload["reference_id"],
                  "source_revision": saved["snapshot_revision"]}
        # Recreate the historical pre-fix gap, which new persistence avoids.
        await self.db.unified_orders.update_one({"order_number": payload["reference_id"]},
            {"$set": {"g47_salla_snapshot.component_pending": True}})
        await self.db[fulfillment.COMPONENT_LIFECYCLES].update_one({},
            {"$set": {"snapshot_revision": saved["snapshot_revision"] - 1}})
        names = await self.db.list_collection_names()
        before = {name: await self.db[name].find({}).to_list(1000) for name in names}
        preview = await fulfillment.revalidate_unchanged_component_snapshot(self.db, **kwargs, dry_run=True)
        self.assertTrue(preview["eligible_for_revalidation"])
        for name, documents in before.items():
            self.assertEqual(await self.db[name].find({}).to_list(1000), documents)
        result = await fulfillment.revalidate_unchanged_component_snapshot(self.db, **kwargs)
        self.assertTrue(result["accepted"])
        for name in (PLANS, UNITS, LOCATIONS, fulfillment.WORKFLOWS):
            self.assertEqual(await self.db[name].find({}).to_list(1000), before.get(name, []))

    async def test_lookup_revalidation_cannot_clear_newer_snapshot(self):
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        previous = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]})
        async def persist(scoped):
            await scoped.unified_orders.update_one(
                {"user_id": "owner", "order_number": payload["reference_id"]},
                {"$set": {"raw_by_source.salla_direct.items.0.quantity": 3}})
            return {}
        inventory = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
        await fulfillment.persist_component_source_snapshot(self.db, user_id="owner",
            order_number=payload["reference_id"], payload=self.source_payload(version=LATER), persist=persist)
        result = await fulfillment.revalidate_unchanged_component_snapshot(self.db, user_id="owner",
            order_number=payload["reference_id"], source_revision=previous["g47_salla_snapshot"]["revision"])
        self.assertFalse(result["accepted"])
        source = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]})
        self.assertTrue(source["g47_salla_snapshot"]["component_pending"])
        for name, documents in inventory.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def test_component_revalidation_failure_rolls_back_acceptance_metadata(self):
        from motor.motor_asyncio import AsyncIOMotorCollection
        payload = self.source_payload(status="in_progress")
        self.assertTrue((await self.webhook(payload))["synced"])
        async def persist(scoped):
            return {}
        saved = await fulfillment.persist_component_source_snapshot(self.db, user_id="owner",
            order_number=payload["reference_id"], payload=payload, persist=persist)
        await self.db.unified_orders.update_one({"order_number": payload["reference_id"]},
            {"$set": {"g47_salla_snapshot.component_pending": True}})
        await self.db[fulfillment.COMPONENT_LIFECYCLES].update_one({},
            {"$set": {"snapshot_revision": saved["snapshot_revision"] - 1}})
        names = ("unified_orders", fulfillment.COMPONENT_LIFECYCLES, PLANS, UNITS, LOCATIONS)
        before = {name: await self.db[name].find({}).to_list(100) for name in names}
        original = AsyncIOMotorCollection.update_one
        async def fail_after_lifecycle(collection, query, update, *args, **kwargs):
            if (collection.name == "unified_orders"
                    and update.get("$set", {}).get("g47_salla_snapshot.component_pending") is False):
                raise RuntimeError("synthetic failure before snapshot acknowledgement")
            return await original(collection, query, update, *args, **kwargs)
        with patch.object(AsyncIOMotorCollection, "update_one", fail_after_lifecycle):
            with self.assertRaises(RuntimeError):
                await fulfillment.revalidate_unchanged_component_snapshot(self.db, user_id="owner",
                    order_number=payload["reference_id"], source_revision=saved["snapshot_revision"])
        for name, documents in before.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)

    async def test_real_webhook_refresh_replay_and_stale_canonical_snapshot(self):
        payload = self.source_payload()
        result = await self.webhook(payload)
        self.assertTrue(result["synced"], result)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "reserved"}), 2, result)
        first = await self.db[PLANS].find_one({})
        self.assertTrue((await self.webhook(payload))["synced"])
        result = await self.refresh(payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(await self.db[PLANS].count_documents({}), 1)
        self.assertEqual(await self.db[UNITS].count_documents({}), 2)
        self.assertEqual((await self.db[PLANS].find_one({}))["_id"], first["_id"])
        self.assertEqual(await self.on_hand(), 20)
        cancellation = self.source_payload(version=LATER)
        result = await self.webhook(cancellation, "order.cancelled")
        self.assertTrue(result["synced"], result)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "released"}), 2, result)
        result = await self.refresh(payload)
        self.assertEqual(result.get("reason"), "stale_salla_snapshot", result)
        stored = await self.db.unified_orders.find_one({"order_number": payload["reference_id"]})
        self.assertEqual(stored["order_status_slug"], "canceled")
        self.assertEqual(stored["raw_by_source"]["salla_direct"]["status"]["slug"], "canceled")
        equal = await self.webhook(self.source_payload(version=LATER), "order.updated")
        self.assertEqual(equal["reason"], "stale_salla_snapshot")
        self.assertEqual(await self.db[UNITS].count_documents({"state": "reserved"}), 0)

    async def test_verified_webhook_ack_exposes_durable_failure_and_replay_recovers(self):
        payload = self.source_payload()
        with patch.object(order_service, "get_order", AsyncMock(side_effect=RuntimeError("synthetic mapper interruption"))):
            result = await self.webhook(payload)
        self.assertTrue(result["synced"], result)
        self.assertTrue(result["auto_fulfillment"]["retry_required"])
        intent = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(intent["state"], "blocked")
        self.assertFalse(intent["accepted"])
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)
        result = await self.webhook(payload)
        self.assertTrue(result["synced"], result)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "reserved"}), 2)
        self.assertEqual((await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({}))["state"], "reserved")

    async def seed_batch(self, number="order-1"):
        await self.db[fulfillment.BATCHES].insert_one({"id": "batch", "user_id": "owner", "order_numbers": [number],
            "status": "printed", "print_count": 1, "claimed_by": "owner"})
        await self.db[fulfillment.WORKFLOWS].update_one({"user_id": "owner", "order_number": number},
            {"$set": {"stage": "ready_to_ship", "claim_batch_id": "batch"}}, upsert=True)

    async def test_pack_fallback_consumes_atomically_and_handoff_does_not_consume_twice(self):
        self.assertEqual((await self.accept())[0].status_code, 200)
        await self.seed_batch()
        await self.db.command({"collMod": fulfillment.BATCHES, "validator": {"status": {"$ne": "packed"}}, "validationLevel": "strict"})
        result = await self.client.post("/fulfillment-v2/batches/batch/pack", json={})
        self.assertEqual(result.status_code, 500, result.text)
        self.assertEqual(await self.on_hand(), 20)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 0)
        await self.db.command({"collMod": fulfillment.BATCHES, "validator": {}})
        for _ in range(2):
            result = await self.client.post("/fulfillment-v2/batches/batch/pack", json={})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(await self.on_hand(), 16)
        result = await self.client.post("/fulfillment-v2/batches/batch/handoff", json={})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(await self.on_hand(), 16)
        self.assertEqual((await self.db[fulfillment.WORKFLOWS].find_one({"order_number": "order-1"}))["stage"], "completed")

    async def test_unconfigured_legacy_batch_rechecks_new_cohort_and_cancellation(self):
        await self.db.settings.update_one({"user_id": "owner"}, {"$unset": {"g47_inventory": ""}})
        result = await self.webhook(self.source_payload())
        self.assertTrue(result["synced"], result)
        await self.seed_batch("intake-order")
        result = await self.client.post("/fulfillment-v2/batches/batch/pack", json={})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)
        self.assertEqual(await self.on_hand(), 20)
        await self.db.settings.update_one({"user_id": "owner"}, {"$set": {"g47_inventory.component_lifecycle_starts_at": "2026-09-01T00:00:00+00:00"}})
        result = await self.client.post("/fulfillment-v2/batches/batch/pack", json={})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["detail"]["code"], "component_reservation_missing")
        self.assertTrue((await self.webhook(self.source_payload()))["synced"])
        result = await self.client.post("/fulfillment-v2/batches/batch/pack", json={})
        self.assertEqual(result.status_code, 200, result.text)
        await self.webhook(self.source_payload(version=LATER), "order.cancelled")
        result = await self.client.post("/fulfillment-v2/batches/batch/handoff", json={})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual((await self.db[fulfillment.BATCHES].find_one({"id": "batch"}))["status"], "packed")
        self.assertEqual(await self.on_hand(), 16)


    async def test_changed_newer_intake_blocks_old_plan_piece_and_pack_execution(self):
        self.assertTrue((await self.webhook(self.source_payload(status="in_progress")))["synced"])
        await self.seed_physical("intake-order")
        await self.seed_batch("intake-order")
        changed = self.source_payload(version=LATER, status="in_progress")
        changed["items"][0]["quantity"] = 3
        result = await self.webhook(changed, "order.updated")
        self.assertTrue(result["synced"], result)
        intent = await self.db[fulfillment.COMPONENT_LIFECYCLES].find_one({})
        self.assertEqual(intent["state"], "blocked", result)
        self.assertEqual(intent["error_code"], "component_plan_conflict")
        for result in (await self.mark_piece("piece-1"), await self.client.post("/fulfillment-v2/batches/batch/pack", json={})):
            self.assertEqual(result.status_code, 409, result.text)
            self.assertEqual(result.json()["detail"]["code"], "component_execution_blocked")
        self.assertEqual(await self.on_hand(), 20)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "consumed"}), 0)

    async def test_unversioned_cancel_blocks_execution_until_authoritative_refresh(self):
        payload = self.source_payload()
        self.assertTrue((await self.webhook(payload))["synced"])
        await self.seed_batch("intake-order")
        ambiguous = dict(payload)
        ambiguous.pop("updated_at")
        result = await self.webhook(ambiguous, "order.cancelled")
        self.assertFalse(result["synced"], result)
        self.assertTrue(result["retry_required"])
        self.assertEqual(result["error_code"], "component_cancellation_version_required")
        review_result, provider = await self.accept(self.order(number="intake-order"))
        self.assertEqual(review_result.status_code, 409, review_result.text)
        self.assertEqual(review_result.json()["detail"]["code"], "component_authoritative_refresh_required")
        provider.assert_not_awaited()
        self.assertEqual((await self.client.post("/fulfillment-v2/batches/batch/pack", json={})).status_code, 409)
        # A repeated old accepted webhook cannot resolve an undated cancellation.
        self.assertFalse((await self.webhook(payload))["synced"])
        result = await self.refresh(self.source_payload(version=LATER, status="canceled"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(await self.db[UNITS].count_documents({"state": "released"}), 2)
        self.assertEqual(await self.on_hand(), 20)

    async def test_cancellation_releases_existing_plan_without_line_identity(self):
        self.assertEqual((await self.accept())[0].status_code, 200)
        order = self.order(status="canceled").model_copy(update={"items": [{"quantity": 2}]})
        result = await fulfillment.auto_route_instant_order(self.db, user_id="owner", order=order, source_updated_at=LATER)
        self.assertEqual(result["component_lifecycle"]["state"], "cancelled")
        self.assertEqual(await self.db[UNITS].count_documents({"state": "released"}), 2)

    async def test_purchased_ready_product_reserves_recipe_without_manufacturing_exemption(self):
        await self.db[manufacturing.INVENTORY_RECEIPTS].insert_one({"id": "purchased-finished", "user_id": "owner",
            "source_type": "purchase_invoice", "status": "posted", "quantity": 1, "product_id": "mp",
            "idempotency_key": "purchased-finished", "source_id": "finished-invoice", "source_line_id": "finished-line",
            "location_id": "finished", "warehouse_id": "wh",
            "preparation_state": "ready_complete", "specifications": {}})
        await self.db[LOCATIONS].update_one({"id": "finished"}, {"$set": {"state": "occupied", "occupancy": {
            "total_quantity": 1, "items": [{"receipt_id": "purchased-finished", "item_type": "product", "product_id": "mp",
                "salla_product_id": "p", "sku": "SYN-P", "quantity": 1, "preparation_state": "ready_complete", "specifications": {}}]}}})
        await self.db[fulfillment.WORKFLOWS].insert_one({"user_id": "owner", "order_number": "purchased-sale", "stage": "pending_review",
            "revision": 0, "items": [{"order_item_id": "line-1", "preparation_route": "direct_assembly", "product_id": "p", "quantity": 1}]})
        response, _ = await self.accept(self.order(number="purchased-sale", quantity=1))
        self.assertEqual(response.status_code, 200, response.text)
        unit = await self.db[UNITS].find_one({"order_id": "purchased-sale"})
        self.assertFalse(unit.get("prebuilt"))
        self.assertEqual(len(unit["resource_demands"]), 1)
        workflow = await self.db[fulfillment.WORKFLOWS].find_one({"order_number": "purchased-sale"})
        response = await self.mark_piece(workflow["items"][0]["direct_assembly_piece_ids"][0])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.on_hand(), 18)


    async def test_new_snapshot_during_provider_call_blocks_acceptance_before_callback(self):
        order = self.order()
        async def newer_snapshot_without_callback(*args):
            async def persist(scoped):
                await scoped.unified_orders.update_one({"user_id": "owner", "order_number": "order-1"},
                    {"$set": {"order_status_slug": "canceled"}}, upsert=True)
                return {"created": False}
            await fulfillment.persist_component_source_snapshot(self.db, user_id="owner", order_number="order-1",
                payload=self.source_payload(number="order-1", version=LATER, status="canceled"), persist=persist)
            return "sent", None
        result, _ = await self.accept(order, AsyncMock(side_effect=newer_snapshot_without_callback))
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["detail"]["code"], "component_acceptance_changed")
        self.assertEqual(await self.db[fulfillment.WORKFLOWS].count_documents({"stage": "reviewed"}), 0)


    async def test_stale_review_dto_cannot_adopt_newer_snapshot_revision(self):
        payload = self.source_payload(number="order-1")
        self.assertTrue((await self.webhook(payload))["synced"])
        order = await review.get_order(review.MongoOrderRepository(self.db),
                                       user_id="owner", order_number="order-1")
        injected = False
        async def change_source_after_read(_db, _user, _order, **_kwargs):
            nonlocal injected
            if injected:
                return map_order_item_identities(order)
            injected = True
            changed = self.source_payload(number="order-1", version=LATER)
            changed["items"][0]["quantity"] = 3
            async def persist(scoped):
                await scoped.unified_orders.update_one({"user_id": "owner", "order_number": "order-1"},
                    {"$set": {"raw_by_source.salla_direct": changed}})
                return {"created": False}
            await fulfillment.persist_component_source_snapshot(self.db, user_id="owner", order_number="order-1",
                payload=changed, persist=persist)
            return map_order_item_identities(order)
        provider = AsyncMock(return_value=("sent", None))
        with patch.dict(os.environ, {"JWT_SECRET": "isolated-review-signing-test-only"}):
            displayed = await self.client.get("/order-reviews-v1/order-1?local_only=true")
            self.assertEqual(displayed.status_code, 200, displayed.text)
            before = {name: await self.db[name].find({}).to_list(100) for name in (PLANS, UNITS, LOCATIONS)}
            with patch.object(review, "get_order", AsyncMock(return_value=order)), \
                 patch.object(review, "_review_item_identities", change_source_after_read), \
                 patch.object(review, "_sync_salla_reviewed", provider):
                result = await self.client.post("/order-reviews-v1/order-1/complete", json={
                    "expected_revision": 0, "approval_token": displayed.json()["approval_token"]})
        self.assertEqual(result.status_code, 409, result.text)
        provider.assert_not_awaited()
        self.assertEqual(result.json()["detail"]["code"], "component_source_event_stale")
        for name, documents in before.items():
            self.assertEqual(await self.db[name].find({}).to_list(100), documents)
        self.assertEqual(await self.db.order_review_completion_operations.count_documents({}), 0)


    async def test_historical_no_plan_quarantine_blocks_pack_without_backfill(self):
        payload = self.source_payload(number="historical-batch")
        payload["date"] = "2020-01-01T00:00:00+00:00"
        from orders_db import upsert_order
        from salla_integration.sync import _salla_order_to_doc
        await upsert_order(self.db, "owner", "historical-batch", _salla_order_to_doc(payload), source="salla_direct", raw=payload)
        await self.seed_batch("historical-batch")
        # Proven pre-cutoff stock work can close without creating any plan.
        result = await self.client.post("/fulfillment-v2/batches/batch/pack", json={})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)
        payload.pop("updated_at")
        self.assertTrue((await self.webhook(payload, "order.cancelled"))["blocked"])
        result = await self.client.post("/fulfillment-v2/batches/batch/handoff", json={})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["detail"]["code"], "component_execution_blocked")
        self.assertEqual(await self.db[PLANS].count_documents({}), 0)
        self.assertEqual(await self.on_hand(), 20)


    def test_manufacturing_provenance_projection_is_per_allocation_not_line_flag(self):
        lines = fulfillment._component_order_lines(self.order(), {"lines": [{"order_item_id": "line-1",
            "direct_assembly": False, "preparation_satisfied_by_ready_stock": False,
            "inventory_allocations": [{"receipt_id": "manufactured", "source_type": "stock_preparation_order", "quantity": 1},
                                      {"receipt_id": "purchased", "source_type": "purchase_invoice", "quantity": 1}]}]})
        self.assertEqual(lines[0]["prebuilt_receipts"], [
            {"receipt_id": "manufactured", "source_type": "stock_preparation_order", "quantity": 1},
            {"receipt_id": "purchased", "source_type": "purchase_invoice", "quantity": 1}])
