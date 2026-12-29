"""Paid Salla choices, composed stock and order-only gift work. Loopback only."""
import unittest
from unittest.mock import patch
import hashlib
from inventory_option_configuration import configuration_specifications
from copy import deepcopy
import operational_salla_release as release
from operational_balance_store import digest
from operational_opening_inventory import SCHEMA, place_compiled, stable_configuration_key

import fulfillment_v2_routes as f
import option_preparation_policy as policy
import stock_order_files as files
from option_preparation_plan import INTERNAL, READY
from tests import test_bundle_fulfillment_v2 as bundle
from tests import test_paid_stock_routing as paid


class PaidBundle(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = paid.PaidIntake.asyncSetUp
    asyncTearDown = paid.PaidIntake.asyncTearDown
    webhook = paid.PaidIntake.webhook
    source_payload = paid.PaidIntake.source_payload
    check_waiting = paid.PaidIntake.check_waiting
    item = bundle.BundleMongoTests.item
    define = bundle.BundleMongoTests.define
    lot = bundle.BundleMongoTests.lot

    async def legacy(self):
        await self.db.settings.update_one({"user_id": "owner"}, {"$unset": {"g47_inventory": ""}})

    async def gift_opening(self):
        await self.legacy()
        choice = dict(id="1638720243", name="كرت اهداء", type="text", required=False, values=[])
        product = await self.db[f.PRODUCTS].find_one({"salla_product_id": "p"})
        product.update(salla_product_id="123", options=[choice], options_count=1)
        options = policy._catalog(product)["options"]
        rule = policy.build_policy(options, dict(default_route=READY,
            rules={str(choice["id"]): dict(route=INTERNAL, physical=False)}))
        rule.update(revision=1, updated_by="owner", token=digest(["mp", "123", options]))
        await self.db[f.PRODUCTS].update_one({"salla_product_id": "p"},
            {"$set": {"salla_product_id":"123", policy.FIELD: rule, "options": [choice],"options_count":1}})
        self.payload["items"][0].update(product_id="123", quantity=1, options=[dict(choice, id=888,
            product_option_id=choice["id"], value="هدية تجريبية")])
        self.payload["items"][0]["options"][0].pop("values")
        await self.db[f.LOCATIONS].update_one({"id":"finished"}, {"$set": dict(
            state="empty", cabinet_code="2", display_code="261", occupancy=None)})
        config = dict(state="raw", inputs=[], selections=[],
                      deferred_option_ids=["1638720243"])
        identity = dict(item_type="product", product_id="mp", mezan_product_id="mp", salla_variant_id=None,
                        sku="SYN-P", configuration_key=stable_configuration_key("mp", None, "SYN-P", config))
        line = dict(inventory_identity=identity, quantity=2, unit="piece", kind="product",
                    preparation_state="requires_preparation", specifications=configuration_specifications(config),
                    purchase_configuration=config, purchase_option_labels=[],
                    deferred_option_labels=[dict(option_id=i) for i in ["1638720243"]],
                    location_id="finished", warehouse_id="wh", unit_cost="6.00", total_cost="12.00")
        batch = digest([release.SOURCE, "owner", "salla-opening-" + hashlib.sha256(b'["123",""]').hexdigest()])
        compiled = dict(lines=[line], status="approved", batch_id=batch, preview_hash="h",
                        total_quantity=2, currency="SAR", total_cost="12.00", financial_effect="none")
        await self.db[release.ENTRIES].insert_one(dict(_id=batch, id=batch, user_id="owner", source_type=release.SOURCE,
            schema_version=SCHEMA, request_hash="r", preview_hash="h", result=deepcopy(compiled),
            recorded_by="owner", recorded_at="now", financial_effect="none"))
        await place_compiled(self.db, "owner", compiled, "now", batch, source=release.SOURCE)
        loc = await self.db[f.LOCATIONS].find_one({"id":"finished"})
        evidence = await f._load_inventory_evidence(self.db, "owner", [loc])
        self.assertTrue(evidence["verified_salla_openings"])

    async def test_text_gift(self):
        await self.gift_opening()
        self.payload.pop("payment_status")
        self.payload.pop("paid_amount")
        self.payload.update(address_incomplete=False, notes="", payment_actions={
            "refund_action": {"paid_amount": {"amount": 100, "currency": "SAR"}},
            "remaining_action": {"has_remaining_amount": False, "remaining_amount": 0}})
        w = await self.check_waiting(1)
        self.assertEqual(w["items"][0]["preparation_route"], INTERNAL)
        self.assertEqual(files.units(w)[0]["display_code"], "261")
        self.assertTrue(files.units(w)[0]["specifications"])

    async def test_bundle_can_share_the_same_opening(self):
        await self.gift_opening()
        await self.db[f.PRODUCTS].update_one({"salla_product_id":"123"},
            {"$set":{"main_image":"https://example.test/necklace.png", "cost_price":10}})
        await self.setup_offer(necklace="123")
        w = await self.check_waiting(1)
        self.assertEqual(files.units(w)[0]["display_code"], "261")

    async def setup_offer(self, full=False, supplier=False, necklace="necklace"):
        self.context["warehouse_ids"].append("warehouse")
        await self.db[f.LOCATIONS].insert_one(dict(user_id="owner", id="loc", state="occupied",
            cabinet_number="2", display_code="241", warehouse_id="wh",
            occupancy=dict(items=[], total_quantity=0)))
        for pid in ("root", "necklace", "bracelet"):
            await self.db[f.PRODUCTS].insert_one(dict(user_id="owner", id=pid,
                salla_product_id=pid, mezan_product_id=pid, name=pid, cost_price=10, sku=pid,
                details_loaded=True, main_image="https://example.test/"+pid+".png"))
        await self.db[f.PRODUCTS].update_one({"id":"root"}, {"$set":{"options":[
            dict(id="949427371", type="radio", name="المنتج", required=True, values=[
                dict(id="1857859850", name="سلسال فقط"), dict(id="949604363", name="سلسال + اسورة")])]}})
        await self.define([self.item(necklace, "auto"), {**self.item("bracelet","auto"),
            "condition":{"option_id":"949427371", "value_id":"949604363"}}])
        if necklace == "necklace":
            await self.lot("necklace", qty=2)
        if not supplier:
            await self.lot("bracelet", qty=2)
        await self.db[f.LOCATIONS].update_one({"id":"loc"}, {"$set":{"warehouse_id":"warehouse"}})
        self.payload["payment_method"] = "tamara_installment"
        self.payload["items"][0].update(product_id="root", name="طقم", sku="root", quantity=1, options=[
            dict(id=888, product_option_id=949427371, type="radio", name="المنتج",
                 value=dict(id=949604363 if full else 1857859850, name="سلسال + اسورة" if full else "سلسال فقط"))])

    async def test_selected_necklace(self):
        await self.legacy()
        await self.setup_offer()
        w = await self.check_waiting(1)
        self.assertEqual([p["sku"] for p in files.units(w)], ["necklace"])

    async def test_set(self):
        await self.setup_offer(full=True)
        w = await self.check_waiting(2)
        picks = files.units(w)
        self.assertCountEqual([p["sku"] for p in picks], ["necklace", "bracelet"])
        self.assertEqual(len({p["piece_id"] for p in picks}), 2)
        self.assertEqual(len({p["direct_piece_id"] for p in picks}), 1)
        self.assertEqual([p["display_code"] for p in picks], ["241", "241"])
        self.context["permissions"].update({"fulfillment.ready.read", "fulfillment.batch.claim"})
        self.context["responsibilities"].add("instant_ready")
        body = dict(scope="full", order_number="paid-test", revision=w["revision"],
                    unit_ids=[u["piece_id"] for u in picks], client_request_id="fixture-request")
        from io import BytesIO
        from PIL import Image
        import preparation_piece_operations as pieces
        import pymupdf
        photo = BytesIO()
        Image.new("RGB", (60, 60), "green").save(photo, format="PNG")
        async def provider(db, **kw):
            self.assertTrue(await kw["reserve_dispatch"]())
            kw["confirmed_order"]["status"] = {"slug": "in_progress", "name": "قيد التنفيذ"}
            return "sent", None
        with patch.object(files.httpx, "AsyncClient"), patch("reviewed_preparation_batches._download_card_image",
                   return_value=(photo.getvalue(), "image/png")), patch.object(
                   pieces, "_sync_salla_in_progress", provider):
            for _ in range(2):
                response = await self.client.post("/preparation-work-v1/stock-files", json=body)
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.db[files.FILES].count_documents(self.selector), 1)
        saved = await self.db[files.FILES].find_one(self.selector)
        with pymupdf.open(stream=saved["pdf"], filetype="pdf") as pdf:
            self.assertEqual(pdf[0].get_text().count("241"), 2)

    check_review = paid.PaidIntake.check_review

    async def test_shortage_does_not_hold_one_component(self):
        await self.legacy()
        await self.setup_offer(full=True, supplier=True)
        await self.check_review()

    async def test_cod_does_not_skip_review(self):
        await self.setup_offer(full=True)
        self.payload["payment_method"] = "cod"
        await self.check_review()

    async def test_legacy_full_set_replay_and_handoff(self):
        await self.legacy()
        await self.setup_offer(full=True)
        w = await self.check_waiting(2)
        holds = self.db[f.INVENTORY_RESERVATIONS]
        query = {**self.selector, "status": "active"}
        ids = sorted(w["fulfillment_decision"]["inventory_reservation_ids"])
        self.assertEqual(len(ids), 2)
        await self.webhook(self.payload, "order.updated")
        rows = await holds.find(query).to_list(10)
        self.assertEqual(sorted(r["id"] for r in rows), ids)
        self.assertCountEqual([r["product_id"] for r in rows], ["necklace", "bracelet"])
        for _ in range(2):
            await f._consume_order_inventory_reservations(self.db, user_id="owner",
                order_numbers=["paid-test"], actor_id="owner", batch_id="fixture")
        loc = await self.db[f.LOCATIONS].find_one({"id":"loc"})
        self.assertEqual([i["quantity"] for i in loc["occupancy"]["items"]], [1, 1])

    async def test_changed_bin_stops_file(self):
        await self.legacy()
        await self.setup_offer()
        w = await self.check_waiting(1)
        await self.db[f.LOCATIONS].update_one({"id":"loc"}, {"$set":{"display_code":"242"}})
        await self.reject_upload(w)

    async def reject_upload(self, w):
        self.context["permissions"].update({"fulfillment.ready.read", "fulfillment.batch.claim"})
        self.context["responsibilities"].add("instant_ready")
        body = dict(scope="full", order_number="paid-test", revision=w["revision"],
                    unit_ids=[u["piece_id"] for u in files.units(w)], client_request_id="fixture-request")
        with patch.object(files, "render", return_value=b"%PDF-fixture") as render:
            response = await self.client.post("/preparation-work-v1/stock-files", json=body)
            self.assertEqual(response.status_code, 409, response.text)
            render.assert_not_called()
        self.assertEqual(await self.db[files.FILES].count_documents(self.selector), 0)

    async def test_native_released_unit_stops_file(self):
        from stock_component_consumption_service import UNITS
        await self.setup_offer(full=True)
        w = await self.check_waiting(2)
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(self.selector), 0)
        await self.db[UNITS].update_one({"order_id":"paid-test"}, {"$set":{"state":"released"}})
        await self.reject_upload(w)

    async def test_ambiguous_identity(self):
        from fastapi import HTTPException
        from bundle_fulfillment_v2 import bundle_option_line
        with self.assertRaises(HTTPException):
            bundle_option_line(dict(options_raw=[dict(id=1, option_id=2, product_option_id=3)]))

    async def test_cancel_unprinted_legacy_set(self):
        await self.legacy()
        await self.setup_offer(full=True)
        await self.check_waiting(2)
        self.payload.update(status={"slug": "canceled", "name": "canceled"},
                            updated_at=paid.fixture.LATER)
        await self.webhook(self.payload, "order.updated")
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(
            {**self.selector, "status": "released"}), 2)
        self.assertFalse((await self.db[f.WORKFLOWS].find_one(self.selector)).get("stock_route"))

    async def test_two_sets_distinct_cards_and_holds(self):
        await self.legacy()
        await self.setup_offer(full=True)
        self.payload["items"][0]["quantity"] = 2
        w = await self.check_waiting(4)
        picks = files.units(w)
        self.assertEqual(len({p["piece_id"] for p in picks}), 4)
        self.assertEqual(len({p["direct_piece_id"] for p in picks}), 2)
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(
            {**self.selector, "status": "active"}), 4)
