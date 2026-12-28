"""Synthetic webhook -> paid stock file -> assembly. Loopback replica only."""
import os
import unittest
from unittest.mock import patch

import fulfillment_v2_routes as f
import option_preparation_policy as policy
import preparation_piece_operations as pieces
import stock_order_files as files
from tests import test_g47_component_lifecycle_integration as fixture
from order_review_export_controls import ASSIGNMENT_DEFAULTS
from order_review_product_defaults import DEFAULTS
from option_preparation_plan import READY, INTERNAL, SUPPLIER


class PaidIntake(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ComponentRouteTests.asyncTearDown
    source_payload = fixture.ComponentRouteTests.source_payload
    webhook = fixture.ComponentRouteTests.webhook

    async def asyncSetUp(self):
        await fixture.ComponentRouteTests.asyncSetUp(self)
        gate = patch.dict(os.environ, {"MEZAN_STOCK_ORDER_FILES_V1": "1"})
        gate.start()
        self.addCleanup(gate.stop)
        await self.db[fixture.PRODUCT_BINDINGS].delete_many({"user_id": "owner"})
        self.payload = self.source_payload(number="paid-test")
        self.payload.update(payment_method="mada", payment_status="paid")
        self.payload["paid_amount"] = 100
        self.selector = {"user_id": "owner", "order_number": "paid-test"}
        product = await self.db[f.PRODUCTS].find_one({"user_id": "owner", "salla_product_id": "p"})
        options = policy._catalog(product)["options"]
        saved = dict(default_route=READY, revision=1, options=[], token=policy._policy_tokens("mp", "p", options)[0])
        await self.db[f.PRODUCTS].update_one({"_id": product["_id"]}, {"$set": {policy.FIELD: saved}})
        item = dict(item_type="product", product_id="p", mezan_product_id="mp", sku="SYN-P",
                    quantity=2, preparation_state="ready_complete", specifications={},
                    source_type="purchase_invoice", source_line_id="line", source_id="purchase")
        await self.db[fixture.manufacturing.INVENTORY_RECEIPTS].insert_one(dict(item,
            id="lot", idempotency_key="lot", user_id="owner", location_id="finished", warehouse_id="wh", status="posted"))
        await self.db[f.LOCATIONS].update_one({"id": "finished"}, {"$set": dict(state="occupied",
            cabinet_number="5", occupancy=dict(items=[dict(item, receipt_id="lot")], total_quantity=2))})

    async def check_waiting(self, picks=2):
        result = (await self.webhook(self.payload))["auto_fulfillment"]
        self.assertTrue(result.get("promoted"), str(result)[:700])
        workflow = await self.db[f.WORKFLOWS].find_one(self.selector)
        self.assertEqual((workflow["stage"], workflow["stock_route"]), ("ready_to_ship", "full"))
        self.assertNotIn("stock_file", workflow)
        self.assertEqual(len(files.units(workflow)), picks)
        self.assertFalse(any(i.get("supplier_export") for i in workflow["items"]))
        self.assertFalse(any(i["assembly_status"] == "ready" for i in
                             pieces._workflow_assembly_pieces(workflow, order_number="paid-test")))
        return workflow

    async def check_review(self):
        result = (await self.webhook(self.payload))["auto_fulfillment"]
        self.assertFalse(result.get("promoted") or result.get("retry_required"), str(result)[:700])
        self.assertFalse((await self.db[f.WORKFLOWS].find_one(self.selector) or {}).get("stock_route"))
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(
            {**self.selector, "status": "active"}), 0)

    async def test_two_and_replay(self):
        w = await self.check_waiting()
        replay = (await self.webhook(self.payload, "order.updated"))["auto_fulfillment"]
        self.assertFalse(replay.get("promoted"))
        self.assertEqual(await self.db[f.WORKFLOWS].find_one(self.selector), w)
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(
            {**self.selector, "status": "active"}), 1)

    async def test_two_distinct_lines(self):
        row = self.payload["items"][0]
        row["quantity"] = 1
        self.payload["items"].append(dict(row, id="line-2"))
        w = await self.check_waiting()
        self.assertEqual(len({i["piece_id"] for i in files.units(w)}), 2)

    async def test_active_gift_and_operational_template(self):
        self.payload["items"][0]["options"] = [{"name": "gift", "value": "yes"}]
        await self.db[DEFAULTS].insert_one(dict(user_id="owner", product_key="product:p",
            operational_templates={"card": dict(id="card", name="card", linked_spec_keys=["gift"],
                                                 conditions={"gift": "yes"})}))
        saved = dict(default_route=READY, revision=2, options=[
            dict(id="gift", name="gift", physical=False, route=INTERNAL)])
        with patch.object(policy, "current_policy", return_value=saved):
            w = await self.check_waiting()
        self.assertEqual(w["items"][0]["option_plan"]["route"], INTERNAL)
        self.assertEqual(len(w["operational_items"]), 1)
        self.assertTrue(w["operational_items"][0]["blocks_order_completion"])
        self.assertTrue(files.units(w)[0]["specifications"])

    async def add_card(self, route):
        self.payload["items"].append(dict(id="extra", product_id="card", sku="SYN-CARD", name="Card", quantity=1))
        await self.db[f.PRODUCTS].insert_one(dict(id="card", user_id="owner", salla_product_id="card",
            mezan_product_id="mc", product_type="service", unlimited_quantity=True, type="service",
            raw_salla=dict(type="service", unlimited_quantity=True)))
        await self.db[ASSIGNMENT_DEFAULTS].insert_one(dict(user_id="owner", product_key="product:card",
                                                          preparation_route=route))

    async def test_internal_default_needs_separate_completion(self):
        await self.add_card(INTERNAL)
        w = await self.check_waiting()
        self.assertEqual(len(w["items"]), 2)
        self.assertEqual(len(w["fulfillment_decision"]["inventory_reservation_ids"]), 1)
        from order_engine.repository import MongoOrderRepository
        from order_engine.service import get_order
        order = await get_order(MongoOrderRepository(self.db), **self.selector)
        for item in w["items"]:
            if item.get("stock_pick"):
                item["assembly_ready_piece_ids"] = item["direct_assembly_piece_ids"]
        self.assertFalse(pieces._local_preparation_coverage_complete(order, w, []))
        for item in w["items"]:
            item["assembly_ready_piece_ids"] = item["direct_assembly_piece_ids"]
        self.assertTrue(pieces._local_preparation_coverage_complete(order, w, []))

    async def test_unlimited_direct_card(self):
        await self.add_card(READY)
        await self.check_waiting()

    async def test_supplier(self):
        await self.add_card(SUPPLIER)
        await self.check_review()

    async def test_missing_location_rolls_back(self):
        await self.db[f.LOCATIONS].update_one({"id": "finished"}, {"$unset": {"cabinet_number": ""}})
        await self.check_review()

    async def test_quantity_short(self):
        self.payload["items"][0]["quantity"] = 3
        await self.check_review()

    async def test_incomplete_gift(self):
        self.payload.update(source="buy_as_gift", address_incomplete=True)
        await self.check_review()

    async def test_cod(self):
        self.payload["payment_method"] = "cod"
        await self.check_review()

    async def test_bank(self):
        self.payload["payment_method"] = "bank_transfer"
        await self.check_review()

    async def test_disabled(self):
        with patch.dict(os.environ, {"MEZAN_STOCK_ORDER_FILES_V1": "0"}):
            await self.check_review()

    async def test_upload_then_assembly_must_include_service(self):
        await self.add_card(INTERNAL)
        w = await self.check_waiting()
        root = "/preparation-work-v1/stock-files"
        self.context["permissions"].update({"fulfillment.ready.read", "fulfillment.batch.claim"})
        self.context["responsibilities"].add("instant_ready")
        queue = await self.client.get(root + "/orders?scope=full")
        self.assertEqual(queue.status_code, 200, queue.text)
        self.assertEqual(queue.json()["waiting_count"], 1)
        picks = files.units(w)
        body = dict(scope="full", order_number="paid-test", revision=w["revision"],
                    unit_ids=[u["piece_id"] for u in picks], client_request_id="synthetic-request")
        calls = []

        async def provider(db, **kw):
            if await kw["reserve_dispatch"]():
                calls.append("status")
            kw["confirmed_order"]["status"] = {"slug": "in_progress", "name": "قيد التنفيذ"}
            return "sent", None

        with patch.object(files, "render", return_value=b"%PDF-synthetic"), patch.object(
                pieces, "_sync_salla_in_progress", provider):
            response = await self.client.post(root, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["salla_sync"], "sent")
            self.assertEqual((await self.client.post(root, json=body)).json(), response.json())
        self.assertEqual(calls, ["status"])
        self.assertEqual(await self.db[files.FILES].count_documents(self.selector), 1)

        async def ready(piece_id):
            async def mark(scoped):
                return await pieces._mark_virtual_assembly_piece_ready(
                    scoped, user_id="owner", actor_id="owner", actor_name="Synthetic",
                    piece_id=piece_id, client_request_id="ready-" + piece_id)
            return await f.operational_owner(self.db, "owner", mark)

        for pick in picks:
            self.assertFalse((await ready(pick["direct_piece_id"]))["progress"]["order_completed"])
        pending = await self.db[f.WORKFLOWS].find_one(self.selector)
        self.assertEqual(pending["stage"], "in_progress")
        self.assertFalse(pending.get("shipping_print_batch_id"))
        card = next(i for i in pending["items"] if not i.get("stock_pick"))
        result = await ready(card["direct_assembly_piece_ids"][0])
        self.assertTrue(result["progress"]["order_completed"], result["progress"])

    async def test_missing_address(self):
        self.payload.pop("shipping_address")
        await self.check_review()

    async def test_not_fully_paid(self):
        self.payload.update(paid_amount=60, remaining_amount=40)
        await self.check_review()

    async def test_stale_policy(self):
        await self.db[f.PRODUCTS].update_one({"salla_product_id": "p"},
            {"$set": {policy.FIELD + ".token": "obsolete"}})
        await self.check_review()

    async def test_physical_card_cannot_skip_stock(self):
        await self.add_card(INTERNAL)
        await self.db[f.PRODUCTS].update_one({"salla_product_id": "card"},
            {"$set": {"unlimited_quantity": False}})
        await self.check_review()

    async def test_saved_internal_work_on_stock(self):
        await self.db[ASSIGNMENT_DEFAULTS].insert_one(dict(user_id="owner", product_key="product:p",
                                                          preparation_route=INTERNAL))
        w = await self.check_waiting()
        self.assertEqual(w["items"][0]["option_plan"]["route"], INTERNAL)
        self.assertTrue(w["items"][0]["stock_pick"])
