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
        await self.assert_queue("full")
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
        async def mark(scoped):
            return await pieces._mark_virtual_assembly_piece_ready(scoped,user_id="owner",actor_id="owner",
                actor_name="test",piece_id=picks[0]["direct_piece_id"],client_request_id="ready-set")
        result = await f.operational_owner(self.db,"owner",mark)
        self.assertTrue(result["progress"]["order_completed"])
        for _ in range(2):
            await f._consume_batch_components(self.db,user_id="owner",batch=dict(order_numbers=["paid-test"]),actor_id="owner")
        loc = await self.db[f.LOCATIONS].find_one({"id":"loc"})
        self.assertEqual(loc["occupancy"]["total_quantity"],2)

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

    async def assert_no_reservations(self):
        from bundle_fulfillment_v2 import UNITS
        self.assertEqual(await self.db[UNITS].count_documents(
            {"order_id":"paid-test", "state":"reserved"}), 0)
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(
            {**self.selector, "status":"active"}), 0)

    async def test_cod_waits_for_local_approval(self):
        await self.setup_offer(full=True)
        self.payload.update(payment_method="cod", payment_status="unpaid", paid_amount=0)
        await self.check_review()
        await self.assert_no_reservations()
        response = await self.approve()
        self.assertEqual(response.status_code,200,response.text[:450])
        w = await self.db[f.WORKFLOWS].find_one(self.selector)
        self.assertEqual(w.get("stock_route"),"full")
        self.assertEqual(len(files.units(w)),2)
        self.assertFalse(w.get("stock_auto"))
        await self.assert_queue("full")

    async def test_incomplete_address_waits(self):
        await self.setup_offer()
        self.payload.update(address_incomplete=True)
        await self.check_review()
        await self.assert_no_reservations()

    async def test_bank_waits(self):
        await self.setup_offer()
        self.payload.update(payment_method="bank_transfer")
        await self.check_review()
        await self.assert_no_reservations()

    async def test_shortage_atomic_native(self):
        await self.setup_offer(full=True,supplier=True)
        await self.check_review()
        await self.assert_no_reservations()

    async def test_paid_with_notes_waits(self):
        await self.setup_offer()
        self.payload["notes"] = "verify"
        await self.check_review()
        await self.assert_no_reservations()

    async def approve(self):
        with patch.dict("os.environ", {"JWT_SECRET": "loopback-only-signed-approval"}):
            path = "/order-reviews-v1/paid-test"
            detail = await self.client.get(path+"?local_only=true")
            self.assertEqual(detail.status_code,200,detail.text[:500])
            return await self.client.post(path+"/complete", json={
                "expected_revision":detail.json()["revision"],"approval_token":detail.json()["approval_token"]})

    async def with_box(self, approved=True):
        await self.setup_offer(full=True)
        cat = bundle.catalog
        await self.db[cat.RESOURCES].update_one({"id":"material"},{"$set":dict(name="Box",unit_cost=1.76)})
        await self.db[cat.PRODUCT_RESOURCE_BINDINGS].insert_one(dict(id="box",user_id="owner",
            salla_product_id="necklace",resource_id="material",quantity=1))
        await self.db[cat.COST_PROFILES].insert_one(dict(user_id="owner",salla_product_id="necklace",
            base_cost=5, composition_components={"product_resource:box":dict(assembly_origin="inhouse",
                cost_treatment="independent",evidence_ref="[packing-only-v1] test" if approved else "unmarked")}))
        await self.define([self.item("necklace","auto"),self.item("bracelet","auto")],revision=1,schema_version=2)

    async def test_legacy_packing_without_bin(self):
        await self.legacy()
        await self.with_box()
        await self.db[f.LOCATIONS].delete_one({"id":"materials"})
        w = await self.check_waiting(2)
        self.assertEqual(len(w["fulfillment_decision"]["inventory_reservation_ids"]),2)
        self.assertEqual([s["value"] for u in files.units(w) for s in u["specifications"]
                          if s["name"]=="التغليف"],["Box × 1"])

    async def test_no_exemption_for_unmarked_material(self):
        await self.legacy()
        await self.with_box(approved=False)
        await self.check_review()
        await self.assert_no_reservations()

    async def test_native_material_and_products_once(self):
        await self.with_box()
        await self.check_waiting(2)
        docs = await self.db[f.LOCATIONS].find({"id":"loc"}).to_list(1)
        rows = f._inventory_rows(docs, await f._load_inventory_evidence(self.db,"owner",docs))
        self.assertEqual([(r["reserved_quantity"],r["remaining"]) for r in rows],[(1,1),(1,1)])
        for _ in range(2):
            await bundle.stock.consume_component_stock(self.db,merchant_id="owner",order_id="paid-test")
        import inventory_stocktake_service as audit
        with patch.object(audit,"scope",return_value=(None,"owner",self.context)):
            events = (await audit.movements(self.db,self.actor))["items"]
        issued = [e for e in events if e["direction"]=="out" and e["source_id"]=="paid-test"]
        self.assertCountEqual([i["kind"] for i in issued],["product","product","component"])
        self.assertEqual((await self.db[f.LOCATIONS].find_one({"id":"materials"}))["occupancy"]["total_quantity"],19)

    async def assert_queue(self, scope):
        import order_review_routes as review
        from order_engine.repository import MongoOrderRepository
        self.context["permissions"].add("fulfillment.ready.read")
        self.context["responsibilities"].add("instant_ready")
        pending = await MongoOrderRepository(self.db).numbered_pending_review_order_numbers(
            user_id="owner",page=1,limit=50,workflow_collection=f.WORKFLOWS,
            completed_stages=review.REVIEW_COMPLETED_STAGES)
        self.assertEqual(pending, ([], 0))
        for route in ("full","mixed"):
            reply = await self.client.get("/preparation-work-v1/stock-files/orders?scope="+route)
            self.assertEqual(reply.status_code, 200, reply.text[:240])
            self.assertEqual(reply.json()["waiting_count"], int(scope == route))
        source = await self.db.unified_orders.find_one(self.selector)
        self.assertEqual(source["raw_by_source"]["salla_direct"]["status"]["slug"],"under_review")

    async def test_bank_after_approval_only(self):
        await self.legacy()
        await self.with_box()
        self.payload.update(payment_method="bank_transfer")
        await self.check_review()
        response = await self.approve()
        self.assertEqual(response.status_code,200,response.text[:450])
        await self.assert_queue("full")

    async def shawl(self, custom=True):
        await self.legacy()
        await self.with_box()
        self.payload["items"][0]["options"][0]["value"] = dict(id=949604363 if custom else 1857859850,
            name="سلسال + اسورة" if custom else "سلسال فقط")
        cat = bundle.catalog
        await self.db[f.PRODUCTS].update_one({"id":"root"},{"$push":{"options":{"$each":[
            dict(id="2105552377",type="radio",name="Color",required=True,values=[
                dict(id="552943960",name="Light"),dict(id="1926389849",name="Black")]),
            dict(id="165900263",type="text",name="Name",required=False,values=[])]}},
            "$set":{"variants":[dict(id="1318229711"),dict(id="1782895817")]}})
        self.payload["items"][0]["options"].append(dict(id=222,product_option_id=2105552377,type="radio",
            name="Color",value=dict(id=552943960,name="Light")))
        if custom:
            self.payload["items"][0]["options"].append(dict(id=223,product_option_id=165900263,type="text",
                name="Name",value="test"))
        await self.db[cat.RESOURCES].insert_one(dict(id="bag",user_id="owner",name="Bag",kind="stock_component",
            track_inventory=True,unit_cost=1.32))
        await self.db[cat.PRODUCT_RESOURCE_BINDINGS].insert_one(dict(id="bag",user_id="owner",
            salla_product_id="necklace",resource_id="bag",quantity=1))
        await self.db[cat.COST_PROFILES].update_one({"salla_product_id":"necklace"},{"$set":{
            "composition_components.product_resource:bag":dict(assembly_origin="inhouse",cost_treatment="independent",
                evidence_ref="[packing-only-v1] test")}})
        await self.db[cat.RESOURCES].update_one({"id":"service"},{"$set":dict(name="Name",unit_cost=8)})
        await self.db[cat.BINDINGS].insert_one(dict(id="name",user_id="owner",salla_product_id="root",
            option_id="949427371",value_id="949604363",resource_id="service",quantity=1))
        await self.db[cat.COST_PROFILES].insert_one(dict(user_id="owner",salla_product_id="root",
            base_cost=18,composition_components={"option_resource:name":dict(assembly_origin="supplier",
                cost_treatment="independent",evidence_ref="[supplier-base-v1] test")}))
        child = dict(self.item("necklace","auto"),component_overrides=[
            dict(binding_kind="product_resource",binding_id="bag",use=False)])
        base = dict(kind="current_product",quantity=1,sourcing_mode="auto",slots=[dict(slot_id="1",variant_rules=[
            dict(variant_id="1318229711",conditions=[dict(option_id="2105552377",value_id="552943960")]),
            dict(variant_id="1782895817",conditions=[dict(option_id="2105552377",value_id="1926389849")])])])
        await self.define([base,child],revision=2,schema_version=2,component_scopes={"service":"per_bundle"})
        await self.check_review()
        await self.assert_no_reservations()
        response = await self.approve()
        self.assertEqual(response.status_code,200,response.text[:450])
        w = await self.db[f.WORKFLOWS].find_one(self.selector)
        self.assertEqual(w.get("stock_route"),"mixed")
        self.assertEqual([u["sku"] for u in files.units(w)],["necklace"])
        self.assertEqual(files.units(w)[0]["packing"],"Box × 1")
        life = await self.db[f.COMPONENT_LIFECYCLES].find_one(self.selector)
        snap = next(iter(life["bundle_intake_snapshots"].values()))
        self.assertEqual(bool(snap.get("supplier_service")),custom)
        if custom:
            self.assertEqual(float(snap["supplier_service"]["unit_cost"]),8)
            self.assertEqual(snap["option_answers"],{"165900263":"test"})
        self.assertEqual(len(w["fulfillment_decision"]["inventory_reservation_ids"]),1)
        self.assertEqual(files.units(w)[0]["direct_piece_id"],w["operational_items"][-1]["operational_item_id"])
        await self.assert_queue("mixed")
        import reviewed_products_catalog as catview
        pairs, _ = await catview._load_catalog_pairs(self.db,user_id="owner",workflows=[w])
        self.assertEqual(len(pairs),1)
        catalog = catview.aggregate_reviewed_products(pairs,[])
        self.assertEqual(len(catalog["products"]),1)
        line = catalog["products"][0]["source_lines"][0]
        self.assertEqual(line["quantity"],1)
        self.assertIn("فقط", line["file_spec_fields"][0]["value"])
        import preparation_piece_operations as pieces
        from review_direct_preparation_sync import preparation_routing_coverage, PREPARATION_UNIT_ALLOCATIONS
        from operational_atomic import operational_owner
        from fastapi import HTTPException
        from bundle_supplier_pieces import supplier_bundle_print_preview
        selected = dict(line, unit_indices=[1])
        cards, references = await supplier_bundle_print_preview(self.db, "owner", [selected], "test")
        self.assertEqual((cards, references), ([selected], {}))
        async def assign(lines):
            async def build(scoped):
                return await pieces.prepare_preparation_piece_documents(scoped, user_id="owner",
                    registry=dict(assignment_request_id="test", file_number="sample"),
                    batch=dict(id="test",allocated_quantity=len(lines),lines=lines))
            return await operational_owner(self.db,"owner",build,profile="preparation_assignment")
        for invalid in ([selected, selected], [selected, dict(selected, file_spec_fields=[])],
                        [dict(selected, unit_indices=[2])], [dict(selected, product_id="necklace")]):
            with self.assertRaises(HTTPException) as failure:
                await assign(invalid)
            self.assertEqual(failure.exception.detail["code"], "stock_split_selection_changed")
        rows = await assign([selected])
        self.assertEqual(len(rows),1)
        self.assertNotEqual(rows[0]["piece_id"],files.units(w)[0]["piece_id"])
        self.assertEqual(rows[0]["product_id"],"root")
        order = pairs[0][0]
        async def coverage():
            return (await preparation_routing_coverage(self.db,user_id="owner",order=order,workflow=w))["fully_routed"]
        self.assertFalse(await coverage())
        w["stock_file"] = dict(units=files.units(w))
        self.assertFalse(await coverage())
        await self.db[PREPARATION_UNIT_ALLOCATIONS].insert_one(dict(**self.selector,
            order_item_id=line["order_item_id"],status="committed",unit_index=1))
        self.assertTrue(await coverage())
        await self.db[f.INVENTORY_RESERVATIONS].update_many(self.selector,{"$set":{"status":"released"}})
        pairs,_ = await catview._load_catalog_pairs(self.db,user_id="owner",workflows=[w])
        self.assertFalse(catview.aggregate_reviewed_products(pairs,[])["products"])
        return w

    async def test_shawl_embroidery(self):
        await self.shawl()

    async def test_shawl_plain(self):
        await self.shawl(custom=False)

    async def test_dashboard_legacy_estimate_after_reservation(self):
        from order_cost_authority import load_order_cost_authority, resolve_order_line_cost
        from order_engine.service import get_order
        from order_engine.repository import MongoOrderRepository
        await self.legacy()
        await self.with_box()
        await self.check_waiting(2)
        order = await get_order(MongoOrderRepository(self.db),**self.selector)
        dto = order.model_dump(mode="json")
        for estimate in (False,True):
            auth = await load_order_cost_authority(self.db,"owner",[dto],current_profitability_estimate=estimate)
            result = resolve_order_line_cost(dto["items"][0],order_number="paid-test",catalog_cost={},authority=auth)
            self.assertFalse(result["historical_cost_verified"])
            self.assertEqual(result["calculation_cost_available"],estimate,str(result)[:800])
            if estimate:
                self.assertEqual(result["line_total"],16.76)

    async def test_paid_bundle_with_separate_internal_card(self):
        await self.legacy()
        await self.with_box()
        await paid.PaidIntake.add_card(self, INTERNAL)
        w = await self.check_waiting(2)
        await self.assert_queue("full")
        self.assertEqual(len(w["items"]),2)
        self.assertEqual(len(w["fulfillment_decision"]["inventory_reservation_ids"]),2)
        self.assertEqual(w["items"][1]["preparation_route"], INTERNAL)

    async def test_manual_bundle_assembly_preserves_physical_holds(self):
        import preparation_piece_operations as pieces
        await self.legacy()
        await self.with_box()
        self.payload.update(payment_method="cod",payment_status="unpaid",paid_amount=0)
        await self.check_review()
        self.assertEqual((await self.approve()).status_code,200)
        await self.assert_queue("full")
        w = await self.db[f.WORKFLOWS].find_one(self.selector)
        self.context["permissions"].add("fulfillment.batch.claim")
        picks = files.units(w)
        body = dict(scope="full",order_number="paid-test",revision=w["revision"],
                    unit_ids=[p["piece_id"] for p in picks],client_request_id="manual")
        async def provider(db, **kw):
            if not await kw["reserve_dispatch"]():
                raise AssertionError("double dispatch")
            kw["confirmed_order"]["status"] = {"slug":"in_progress","name":"قيد التنفيذ"}
            return "sent", None
        with patch.object(files, "render", return_value=b"%PDF-synthetic"), patch.object(
                pieces,"_sync_salla_in_progress",provider):
            reply = await self.client.post("/preparation-work-v1/stock-files",json=body)
            self.assertEqual(reply.status_code,200,reply.text[:500])
            self.assertEqual(reply.json()["salla_sync"],"sent")
        async def mark(scoped):
            return await pieces._mark_virtual_assembly_piece_ready(scoped,user_id="owner",actor_id="owner",
                actor_name="test",piece_id=picks[0]["direct_piece_id"],client_request_id="ready-manual")
        self.assertTrue((await f.operational_owner(self.db,"owner",mark))["progress"]["order_completed"])
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents({**self.selector,"status":"active"}),2)

    async def test_two_realistic_paid_orders_share_opening_without_replay(self):
        from order_review_export_controls import ASSIGNMENT_DEFAULTS
        await self.db[ASSIGNMENT_DEFAULTS].insert_one(dict(user_id="owner", product_key="product:123", preparation_route="supplier_file"))
        from salla_stock_opening import physical_key
        from stock_route_observation import stock_route_observation
        from order_engine.service import get_order
        from order_engine.repository import MongoOrderRepository
        await self.db[f.PRODUCTS].update_one({"salla_product_id":"p"}, {"$set":{
            "type":"service", "product_type":"service", "raw_salla.type":"service",
            "raw_salla.unlimited_quantity":False}})
        key = physical_key("owner", dict(mezan_product_id="mp", salla_product_id="123"))
        await self.db["mezan_salla_opening_reviews_v1"].insert_one(dict(
            _id=key, user_id="owner", physical=True, revision=1, product="mp", provider_id="123"))
        await self.gift_opening()
        self.payload.pop("payment_status")
        self.payload.pop("paid_amount")
        self.payload.update(payment_method="credit_card",
            status=dict(slug="under_review", name="بإنتظار المراجعة"),
            date=dict(date="2026-12-29 19:58:30.000000", timezone="Asia/Riyadh", timezone_type=3),
            updated_at=dict(date="2026-12-29 20:08:34.000000", timezone="Asia/Riyadh", timezone_type=3),
            payment_actions=dict(remaining_action=dict(has_remaining_amount=False,
                paid_amount=dict(amount=100, currency="SAR"), remaining_amount=None)))
        for number in ("paid-test", "second-test"):
            await self.db[f.WORKFLOWS].insert_one(dict(user_id="owner",order_number=number,stage="pending_review"))
            self.payload.update(id=number, reference_id=number)
            if number == "second-test":
                self.payload["items"][0].update(options=[], id="other-line")
            result = (await self.webhook(self.payload))["auto_fulfillment"]
            self.assertTrue(result.get("promoted"), str(result)[:400])
            order = await get_order(MongoOrderRepository(self.db), user_id="owner", order_number=number)
            self.assertEqual(await stock_route_observation(self.db, "owner", order), "waiting")
            await self.webhook(self.payload, "order.updated")
            self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents({
                "user_id":"owner", "order_number":number, "status":"active"}), 1)

    async def test_route_observation_read_only(self):
        from stock_route_observation import stock_route_observation
        from order_engine.service import get_order
        from order_engine.repository import MongoOrderRepository
        self.payload["payment_method"] = "cod"
        await self.check_review()
        order = await get_order(MongoOrderRepository(self.db), user_id="owner", order_number="paid-test")
        async def snapshot():
            return [await self.db[name].find({}).to_list(50) for name in
                    (f.WORKFLOWS, f.INVENTORY_RESERVATIONS, f.COMPONENT_LIFECYCLES, files.FILES)]
        before = await snapshot()
        self.assertEqual(await stock_route_observation(self.db, "owner", order), "manual")
        with patch.dict("os.environ", {"MEZAN_STOCK_ORDER_FILES_V1":"0"}):
            self.assertEqual(await stock_route_observation(self.db, "owner", order), "disabled")
        self.assertEqual(await snapshot(), before)

    async def test_gift_after_address(self):
        await self.setup_offer()
        self.payload.update(source="buy_as_gift", address_incomplete=True)
        await self.check_review()
        await self.assert_no_reservations()
        self.payload.update(address_incomplete=False)
        result = (await self.webhook(self.payload, "order.updated"))["auto_fulfillment"]
        self.assertTrue(result.get("promoted"), str(result)[:400])
        await self.assert_queue("full")

    async def test_supplier_default_without_verified_policy_stays_in_review(self):
        from order_review_export_controls import ASSIGNMENT_DEFAULTS
        await self.setup_offer()
        await self.db[ASSIGNMENT_DEFAULTS].insert_one(dict(
            user_id="owner", product_key="product:root", preparation_route="supplier_file"))
        await self.check_review()
        await self.assert_no_reservations()


    async def test_aborted_transient_commit_retries_paid_bundle_stock_once(self):
        from motor.motor_asyncio import AsyncIOMotorClientSession
        from pymongo.errors import OperationFailure
        from accounting_ledger_v2 import (
            GROUPS_COLLECTION, GENERAL_LEDGER_COLLECTION, AUDIT_COLLECTION, SEQUENCES_COLLECTION,
        )
        import preparation_piece_operations as pieces

        # Reuse the real two-child-hold paid bundle and its separate internal card.
        await self.legacy()
        await self.with_box()
        await paid.PaidIntake.add_card(self, INTERNAL)
        self.assertTrue(self.db.name.startswith("g47_integration_"))
        finance = (
            "general_ledger", GROUPS_COLLECTION, GENERAL_LEDGER_COLLECTION,
            AUDIT_COLLECTION, SEQUENCES_COLLECTION, "liabilities", "mz2_recognition_events",
            "purchase_invoices", "mz2_opening_balance_drafts", "mezan_inventory_cost_events_v1",
            "mz2_inventory_cost_states", "mz2_purchase_receiving_operations",
        )
        before_finance = {
            name: await self.db[name].find({}).sort("_id", 1).to_list(None) for name in finance
        }
        owner_before = await self.db.mz2_atomic_owners.find_one({"_id": "owner"})
        occupancy_before = (await self.db[f.LOCATIONS].find_one({"id": "loc"}))["occupancy"]
        event_query = {**self.selector, "event_type": "instant_order_auto_routed"}
        self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(self.selector), 0)
        self.assertEqual(await self.db[f.WORKFLOWS].count_documents(self.selector), 0)
        self.assertEqual(await self.db[f.EVENTS].count_documents(event_query), 0)
        original_commit = AsyncIOMotorClientSession.commit_transaction
        target_session = None
        target_commits = 0
        successful_target_commits = 0
        task_witnesses = []

        async def commit(session):
            nonlocal target_session, target_commits, successful_target_commits
            # Registration/other transactions retain their original native commit.
            if target_session is not None and session is not target_session:
                return await original_commit(session)
            workflow = await self.db[f.WORKFLOWS].find_one(self.selector, session=session)
            if target_session is None and (not workflow or workflow.get("stage") != "ready_to_ship"
                                           or workflow.get("stock_route") != "full"):
                return await original_commit(session)
            target_session = session
            target_commits += 1
            self.assertIs(session.client, self.mongo)
            self.assertTrue(session.in_transaction)
            self.assertEqual((workflow["stage"], workflow["stock_route"]), ("ready_to_ship", "full"))
            self.assertTrue(workflow["paid_stock_intake"])
            holds = await self.db[f.INVENTORY_RESERVATIONS].find(
                self.selector, session=session).to_list(3)
            self.assertEqual(len(holds), 2)
            self.assertTrue(all(row["status"] == "active" for row in holds))
            self.assertCountEqual([row["product_id"] for row in holds], ["necklace", "bracelet"])
            self.assertEqual([row["quantity"] for row in holds], [1, 1])
            hold_ids = [row["id"] for row in holds]
            self.assertEqual(len(set(hold_ids)), 2)
            self.assertCountEqual(workflow["fulfillment_decision"]["inventory_reservation_ids"], hold_ids)
            task_ids = [piece_id for item in workflow["items"]
                        for piece_id in item.get("direct_assembly_piece_ids", [])]
            self.assertEqual(len(task_ids), 2)
            self.assertEqual(len(set(task_ids)), 2)
            task_witnesses.append(sorted(task_ids))
            self.assertEqual(await self.db[f.EVENTS].count_documents(event_query, session=session), 1)
            if target_commits == 1:
                # Prove these rows are uncommitted, then abort the real server transaction.
                self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(self.selector), 0)
                outside_workflow_before_abort = await self.db[f.WORKFLOWS].find_one(self.selector)
                outside_owner_before_abort = await self.db.mz2_atomic_owners.find_one({"_id": "owner"})
                self.assertNotEqual((outside_workflow_before_abort or {}).get("stage"), "ready_to_ship")
                self.assertEqual(await self.db[f.EVENTS].count_documents(event_query), 0)
                await session.abort_transaction()
                self.assertFalse(session.in_transaction)
                self.assertEqual(await self.db[f.WORKFLOWS].find_one(self.selector),
                                 outside_workflow_before_abort)
                self.assertEqual(await self.db.mz2_atomic_owners.find_one({"_id": "owner"}),
                                 outside_owner_before_abort)
                self.assertEqual(await self.db[f.INVENTORY_RESERVATIONS].count_documents(self.selector), 0)
                self.assertEqual(await self.db[f.EVENTS].count_documents(event_query), 0)
                raise OperationFailure("synthetic aborted paid bundle commit conflict", 112,
                    {"errorLabels": ["TransientTransactionError"]})
            result = await original_commit(session)
            successful_target_commits += 1
            return result

        with patch.object(AsyncIOMotorClientSession, "commit_transaction", commit):
            workflow = await self.check_waiting(2)
        # These are targeted commit boundaries, not counts of driver callback invocations.
        self.assertEqual(target_commits, 2)
        self.assertEqual(successful_target_commits, 1)
        self.assertEqual(task_witnesses[0], task_witnesses[1])
        self.assertEqual(await self.db[f.WORKFLOWS].count_documents(self.selector), 1)
        holds = await self.db[f.INVENTORY_RESERVATIONS].find(self.selector).to_list(3)
        self.assertEqual(len(holds), 2)
        self.assertTrue(all(row["status"] == "active" for row in holds))
        self.assertCountEqual([row["product_id"] for row in holds], ["necklace", "bracelet"])
        self.assertEqual([row["quantity"] for row in holds], [1, 1])
        self.assertCountEqual(workflow["fulfillment_decision"]["inventory_reservation_ids"],
                              [row["id"] for row in holds])
        self.assertEqual(len({row["id"] for row in holds}), 2)
        self.assertEqual(await self.db[f.EVENTS].count_documents(event_query), 1)
        tasks = pieces._workflow_assembly_pieces(workflow, order_number="paid-test")
        self.assertEqual(len(tasks), 2)
        self.assertCountEqual([row["piece_id"] for row in tasks], task_witnesses[-1])
        self.assertTrue(all(row["assembly_status"] == "pending" for row in tasks))
        # These are the existing workflow's virtual tasks, not supplier/physical piece rows.
        self.assertEqual(await self.db[pieces.PIECES].count_documents(self.selector), 0)
        self.assertEqual((await self.db[f.LOCATIONS].find_one({"id": "loc"}))["occupancy"], occupancy_before)
        await self.assert_queue("full")
        # One public webhook replay after native success must retain the committed set.
        committed_hold_ids = sorted(row["id"] for row in holds)
        committed_events = await self.db[f.EVENTS].find(event_query).to_list(2)
        self.assertEqual(len(committed_events), 1)
        replay_envelope = await self.webhook(self.payload, "order.updated")
        self.assertIs(replay_envelope.get("synced"), True, str(replay_envelope)[:700])
        replay = replay_envelope["auto_fulfillment"]
        self.assertFalse(replay.get("retry_required"), str(replay)[:700])
        self.assertNotIn("error_code", replay, str(replay)[:700])
        self.assertIsNot(replay.get("accepted"), False, str(replay)[:700])
        self.assertEqual(replay.get("reason"), "workflow_locked", str(replay)[:700])
        self.assertFalse(replay.get("promoted"), str(replay)[:700])
        replay_workflow = await self.db[f.WORKFLOWS].find_one(self.selector)
        self.assertEqual(replay_workflow, workflow)
        self.assertEqual(await self.db[f.WORKFLOWS].count_documents(self.selector), 1)
        replay_holds = await self.db[f.INVENTORY_RESERVATIONS].find(self.selector).to_list(3)
        self.assertEqual(len(replay_holds), 2)
        self.assertEqual(sorted(row["id"] for row in replay_holds), committed_hold_ids)
        self.assertTrue(all(row["status"] == "active" for row in replay_holds))
        self.assertCountEqual([row["product_id"] for row in replay_holds], ["necklace", "bracelet"])
        self.assertEqual([row["quantity"] for row in replay_holds], [1, 1])
        self.assertCountEqual(replay_workflow["fulfillment_decision"]["inventory_reservation_ids"],
                              committed_hold_ids)
        replay_events = await self.db[f.EVENTS].find(event_query).to_list(2)
        self.assertEqual(len(replay_events), 1)
        self.assertEqual([row["id"] for row in replay_events], [row["id"] for row in committed_events])
        replay_tasks = pieces._workflow_assembly_pieces(replay_workflow, order_number="paid-test")
        self.assertEqual(len(replay_tasks), 2)
        self.assertCountEqual([row["piece_id"] for row in replay_tasks], task_witnesses[-1])
        self.assertTrue(all(row["assembly_status"] == "pending" for row in replay_tasks))
        self.assertEqual(await self.db[pieces.PIECES].count_documents(self.selector), 0)
        self.assertEqual((await self.db[f.LOCATIONS].find_one({"id": "loc"}))["occupancy"], occupancy_before)
        await self.assert_queue("full")
        for name in finance:
            self.assertEqual(await self.db[name].find({}).sort("_id", 1).to_list(None),
                             before_finance[name], name)
        owner_after = await self.db.mz2_atomic_owners.find_one({"_id": "owner"})
        self.assertEqual({key: value for key, value in owner_after.items() if key != "revision"},
                         {key: value for key, value in owner_before.items() if key != "revision"})
