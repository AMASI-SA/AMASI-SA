"""Transport and state tests with synthetic orders only."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient, ASGITransport

import stock_order_files as stock
from order_engine.models import OrderItemDTO, PaymentDTO
from reviewed_preparation_batches import plan_preparation_allocations
from supplier_receiving_routes import supplier_piece_product_charge_eligible
from preparation_piece_barcode import parse_preparation_piece_barcode
from preparation_piece_operations import make_preparation_piece_operations_router


def order(method="mada"):
    return SimpleNamespace(order_number="12345", order_id="11", created_at=datetime.now(timezone.utc),
        shipping=SimpleNamespace(company="AMASI", address=SimpleNamespace(city="الرياض", street="شارع")),
        status="under_review", payment=PaymentDTO(method=method, status="paid", collection_status="paid"),
        items=[OrderItemDTO(order_item_id="i", quantity=2, name="necklace", sku="AMS100",
                            image_url="https://example.test/product.jpg", options_normalized={"اللون": "ذهبي"})])


@pytest.mark.parametrize("method", ["cod", "bank_transfer", "bank", "تحويل بنكي", "الدفع عند الاستلام"])
def test_manual(method):
    assert stock.manual_payment(order(method))
    assert not stock.manual_payment(order())


def test_only_service_charged():
    assert not supplier_piece_product_charge_eligible({"stock_service_only": True})
    assert supplier_piece_product_charge_eligible({})
    products = [{"group_key": k, "quantity": 1, "source_lines": [{"order_item_id": k,
        "order_number": "12345", "quantity": 1, "stock_service_only": k == "svc",
        "cabinet_number": "024", "available_unit_indices": [1]}]} for k in ["svc", "regular"]]
    picks = [{"group_key": k, "quantity": 1} for k in ["svc", "regular"]]
    with pytest.raises(ValueError, match="stock_service_requires_separate_file"):
        plan_preparation_allocations(products, picks)
    assert plan_preparation_allocations(products, picks[:1])[0]["line"]["cabinet_number"] == "024"


async def fixture(db=None):
    from fulfillment_v2_routes import COMPONENT_LIFECYCLES, LEGACY_COMPONENT_COHORT
    if db is None:
        db = pytest.importorskip("mongomock_motor").AsyncMongoMockClient().test_db
    await db[COMPONENT_LIFECYCLES].insert_one(dict(user_id="m", order_number="12345",
        state=LEGACY_COMPONENT_COHORT, accepted=True))
    o = order()
    allocations = [dict(location_id="a", warehouse_id="w", quantity=2)]
    decision = dict(inventory_reservation_ids=["h"], lines=[dict(order_item_id="i", quantity=2,
        inventory_available=True, requires_branch_inventory=True, resolved_type="instant",
        inventory_allocations=allocations)])
    await db.unified_orders.insert_one({"user_id": "m", "order_number": "12345",
        "raw_by_source": {"salla_direct": {"items": [{"id": "i", "quantity": 2}]}}})
    await db.mezan_inventory_reservations_v2.insert_one(dict(user_id="m", order_number="12345",
        line_key="i", status="active", id="h", allocations=allocations, quantity=2))
    await db.warehouse_locations.insert_one(dict(user_id="m", id="a", warehouse_id="w",
        cabinet_code="024", code="W-024-004", display_code="024-10-1"))
    w = dict(user_id="m", order_number="12345", revision=1, stage="ready_to_ship",
             fulfillment_decision=decision, **await stock.classify(db, "m", o, decision))
    await db[stock.WORKFLOWS].insert_one(w)
    return db, o, w


@pytest.mark.asyncio
async def test_frozen_units_and_review_blocks():
    import review_direct_preparation_sync as sync
    db, o, w = await fixture()
    units = stock.units(w)
    assert len(units) == 2 and units[0]["cabinet_number"] == "024"
    assert units[0]["specifications"][0]["value"] == "ذهبي"
    assert len({u["piece_id"] for u in units}) == 2
    assert all(parse_preparation_piece_barcode("MEZAN-PIECE:"+u["piece_id"]) == u["piece_id"] for u in units)
    coverage = await sync.preparation_routing_coverage(db, user_id="m", order=o, workflow=w)
    assert not coverage["fully_routed"]
    await stock.verify(db, w, o)
    o.shipping.address = None
    with pytest.raises(HTTPException):
        await stock.verify(db, w, o)
    await db.warehouse_locations.update_one({}, {"$set": {"cabinet_code": "099"}})
    with pytest.raises(HTTPException) as err:
        await stock.verify(db, w, order())
    assert err.value.detail["code"] == "stock_location_changed"


@pytest.mark.asyncio
async def test_queue_upload_replay_and_reprint(monkeypatch):
    await exercise_upload(monkeypatch)


async def exercise_upload(monkeypatch, replica=None):
    import review_direct_preparation_sync as sync
    import preparation_piece_operations as pieces
    from PIL import Image
    from io import BytesIO
    db, o, w = await fixture(replica)
    actor = {"id": "m", "role": "owner"}
    async def owner(db, user_id, callback):
        return await callback(db)
    if replica is None:
        monkeypatch.setattr("operational_atomic.operational_owner", owner)
        monkeypatch.setattr(sync, "operational_owner", owner)
    else:
        await db.mezan_role_assignments_v2.insert_one(dict(owner_user_id="m", user_id="picker",
            warehouse_ids=["w"], fulfillment_responsibilities=["instant_ready"],
            extra_permissions=["fulfillment.ready.read", "fulfillment.batch.claim"]))
        actor.update(id="picker", role="employee", created_by="m")
    monkeypatch.setattr("order_engine.service.get_order", AsyncMock(return_value=o))
    monkeypatch.setattr(sync, "get_order", AsyncMock(return_value=o))
    monkeypatch.setattr("order_tracking_notes.enforce_stage_instructions", AsyncMock())
    posts = []
    async def provider(db, **kw):
        assert await db[stock.FILES].count_documents({}) == 1
        if await kw["reserve_dispatch"]():
            posts.append(True)
        kw["confirmed_order"]["status"] = {"slug": "in_progress"}
        return "sent", None
    monkeypatch.setattr(pieces, "_sync_salla_in_progress", provider)
    monkeypatch.setattr(stock, "httpx", SimpleNamespace(AsyncClient=lambda **kw: AsyncMock()))
    photo = BytesIO()
    Image.new("RGB", (100, 100), "maroon").save(photo, format="JPEG")
    monkeypatch.setattr("reviewed_preparation_batches._download_card_image",
                        AsyncMock(return_value=(photo.getvalue(), "image/jpeg")))
    app = FastAPI()
    app.include_router(make_preparation_piece_operations_router(db, lambda: actor))
    root = "/preparation-work-v1/stock-files"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        wait = (await client.get(root+"/orders?scope=full")).json()
        assert wait["waiting_count"] == 1 and wait["working_count"] == 0
        ids = [unit["piece_id"] for unit in wait["items"][0]["units"]]
        payload = dict(scope="full", order_number="12345", unit_ids=ids, revision=1, client_request_id="one")
        for invalid in ({"unit_ids": ids[:1]}, {"unit_ids": [ids[0]]*2}, {"revision": 0}):
            assert (await client.post(root, json={**payload, **invalid})).status_code == 409
        assert not posts
        res = await client.post(root, json=payload)
        assert res.status_code == 200 and res.json()["salla_sync"] == "sent", res.text
        assert (await client.post(root, json=payload)).json() == res.json()
        assert (await client.post(root, json={**payload, "client_request_id": "two"})).status_code == 409
        work = (await client.get(root+"/orders?scope=full&state=working")).json()
        assert work["working_count"] == 1 and work["waiting_count"] == 0
        for field, value in (("order_status", "ملغي"), ("order_status_slug", "cancelled"),
                             ("raw_by_source.salla_direct.status", {"slug": "canceled"})):
            await db.unified_orders.update_one({}, {"$set": {field: value}})
            hidden = (await client.get(root+"/orders?scope=full&state=working")).json()
            assert hidden["working_count"] == hidden["total"] == 0 and not hidden["items"]
            await db.unified_orders.update_one({}, {"$unset": {field: ""}})
        url = root+"/"+res.json()["batch_id"]+"/pdf"
        pdf = (await client.get(url)).content
        assert pdf.startswith(b"%PDF") and (await client.get(url)).content == pdf
        import pymupdf
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            assert len(doc[0].search_for("024-10-1")) == 2
        assert len(posts) == 1
        o.status = "in_progress"
        o.status_native = "قيد التنفيذ"
        assert (await client.get(url)).content == pdf
        assert len(posts) == 1
        monkeypatch.setattr(pieces, "_current_assembly_order", AsyncMock(return_value=o))
        found = await pieces._assembly_search(db, user_id="m", query="MEZAN-PIECE:"+ids[1])
        assert found["matched_piece_id"] == stock.units(w)[1]["direct_piece_id"]
        assert found["order_number"] == "12345"
        actor.update(_mobile_actor_id="employee", _mobile_app_permissions=["app.page.reviewed_preparation"])
        assert (await client.get(url)).status_code == 403
        actor.clear()
        actor.update(id="foreign", role="owner")
        assert (await client.get(url)).status_code == 404


def test_replica_stock_upload_and_immutable_pdf(monkeypatch):
    from test_operational_balance_integration import run
    from operational_atomic import operational_owner

    async def scenario(db):
        await exercise_upload(monkeypatch, db)
        original = await db[stock.FILES].find_one({"user_id": "m"})
        assert (await db[stock.WORKFLOWS].find_one({"user_id": "m"}))["stock_file"]["actor_id"] == "picker"
        for change in ({"_id": "0"*32}, {"user_id": "other"}, {"stock_route": "mixed"},
                       {"pdf": b"invalid"}, {"file_number": "wrong"}, {"extra": True}):
            async def refused(scoped):
                await scoped[stock.FILES].insert_one({**original, **change})
            with pytest.raises(HTTPException) as err:
                await operational_owner(db, "m", refused)
            assert err.value.status_code == 409
        for action in (
            lambda s: s[stock.FILES].update_one({}, {"$set": {"pdf": b"new"}}),
            lambda s: s[stock.FILES].delete_one({}),
            lambda s: s.mezan_role_assignments_v2.find_one({"owner_user_id":"other","user_id":"picker"}),
        ):
            with pytest.raises(HTTPException):
                await operational_owner(db, "m", action)
        assert await db[stock.FILES].count_documents({}) == 1
        assert await db[stock.FILES].find_one({}) == original
    run(scenario)


@pytest.mark.asyncio
async def test_gift_block_even_when_buyer_address_present():
    db, o, w = await fixture()
    await db.unified_orders.update_one({}, {"$set": {"raw_by_source.salla_direct.source": "buy_as_gift"}})
    with pytest.raises(HTTPException) as err:
        await stock.verify(db, w, o)
    assert err.value.detail["code"] == "gift_recipient_address_incomplete"


@pytest.mark.asyncio
async def test_mixed_keeps_supplier_out_of_file():
    db, o, w = await fixture()
    o.items.append(OrderItemDTO(order_item_id="s", quantity=1, name="supplier"))
    decision = w["fulfillment_decision"]
    decision["lines"].append(dict(order_item_id="s", quantity=1, requires_branch_inventory=False))
    rows = [dict(order_item_id=i.order_item_id, quantity=i.quantity, preparation_route="supplier_file",
                 supplier_export=True, route_source="product_default") for i in o.items]
    w.update(await stock.classify(db, "m", o, decision, rows))
    assert w["stock_route"] == "mixed"
    assert [r["supplier_export"] for r in rows] == [False, True]
    assert [u["order_item_id"] for u in stock.units(w)] == ["i", "i"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,expected", [("cod", False), ("bank_transfer", False), ("mada", True)])
async def test_auto_path_does_not_bypass_manual_review(monkeypatch, method, expected):
    from fulfillment_v2_routes import _apply_auto_route_decision
    monkeypatch.setenv("MEZAN_STOCK_ORDER_FILES_V1", "1")
    db, o, w = await fixture()
    await db[stock.WORKFLOWS].delete_many({})
    o.payment.method = method
    result = await _apply_auto_route_decision(db, user_id="m", order=o, workflow=None,
        current_stage="pending_review", decision={**w["fulfillment_decision"], "ready_to_ship": True})
    assert result["promoted"] is expected
    assert await db[stock.WORKFLOWS].count_documents({"stock_route": "full"}) == int(expected)


@pytest.mark.asyncio
async def test_supplier_service_has_cabinet_and_is_not_a_pick():
    db, o, w = await fixture()
    decision = w["fulfillment_decision"]
    decision["lines"][0].update(resolved_type="requires_preparation")
    state = dict(order_item_id="i", quantity=2, preparation_route="supplier_file", supplier_export=True,
                 option_plan={"route": "supplier_file", "covered": True}, route_source="option_policy")
    assert not await stock.classify(db, "m", o, decision, [state])
    assert state["stock_service_only"] and not state.get("stock_pick")
    assert state["stock_locations"][1]["cabinet_number"] == "024"


def test_stock_pdf_keeps_assignment_renderer_and_media_unchanged():
    from copy import deepcopy
    import pymupdf
    from reportlab.lib.units import mm
    from preparation_pdf import ProductLine
    import preparation_pdf_amasi_a4_layout as original
    from stock_file_pdf import render_stock_pdf
    from reviewed_preparation_batches import _line_from_batch_storage
    cards = [ProductLine(str(i+1000), "2026-12-27", None, None, None, 1, 16,
                         file_spec_fields=[{"name": "اللون", "value": "ذهبي"}]) for i in range(16)]
    snapshots = deepcopy(cards)
    opts = dict(file_number="PF-20261227-1000", file_date="2026-12-27")
    before = original.generate_amasi_product_file_pdf(cards, **opts)
    modified = render_stock_pdf(cards, ["024"]*15+["081"], **opts)
    after = original.generate_amasi_product_file_pdf(cards, **opts)
    assert snapshots == cards
    assert not hasattr(_line_from_batch_storage({"order_number": "123"}), "cabinet_number")
    with pymupdf.open(stream=before, filetype="pdf") as a, pymupdf.open(stream=modified, filetype="pdf") as b, pymupdf.open(stream=after, filetype="pdf") as c:
        assert len(a) == len(b) == len(c) == 2
        for n, cabinet in enumerate(("024", "081")):
            assert a[n].get_pixmap().samples == c[n].get_pixmap().samples
            assert cabinet in b[n].get_text() and cabinet not in a[n].get_text()
            width, height = a[n].rect.width, a[n].rect.height
            x, y, w, h = original._card_origin(0, width, height)
            area = pymupdf.Rect(x, height-y-h+7.4*mm, x+w, height-y-3*mm)
            assert a[n].get_pixmap(clip=area).samples == b[n].get_pixmap(clip=area).samples


@pytest.mark.asyncio
@pytest.mark.parametrize("stock_first", [True, False])
async def test_both_mixed_sequences_require_all_pieces(monkeypatch, stock_first):
    import preparation_piece_operations as pieces
    import review_direct_preparation_sync as sync
    from order_engine.models import OrderDTO
    from review_local_policy import LOCAL_COMPLETION_MODE
    db, sample, w = await fixture()
    o = OrderDTO(**{**vars(sample), "source": {"source_order_id": "11"},
                    "shipping": {"company": "AMASI", "address": {"city": "الرياض", "street": "شارع"}}})
    o.items.append(OrderItemDTO(order_item_id="s", quantity=2, name="supplier"))
    decision = w["fulfillment_decision"]
    decision["lines"].append(dict(order_item_id="s", quantity=2, requires_branch_inventory=False))
    rows = [dict(order_item_id=i.order_item_id, quantity=i.quantity, preparation_route="supplier_file",
                 supplier_export=True, route_source="product_default") for i in o.items]
    w.update(await stock.classify(db, "m", o, decision, rows), stage="reviewed",
             completion_mode=LOCAL_COMPLETION_MODE, review_completion_operation_id="approval")
    await db[stock.WORKFLOWS].replace_one({"_id": w["_id"]}, w)
    await db[sync.OPERATIONS].insert_one({"_id": "approval", "user_id": "m", "order_number": "12345",
        "state": "completed", "completion_mode": LOCAL_COMPLETION_MODE, "items": rows})
    async def owner(db, user_id, fn):
        return await fn(db)
    monkeypatch.setattr(sync, "operational_owner", owner)
    monkeypatch.setattr(sync, "get_order", AsyncMock(return_value=o))
    monkeypatch.setattr(pieces, "load_reviewed_product_context", AsyncMock(return_value={"pairs": [(o, w)]}))
    calls = []
    async def provider(db, **kw):
        if await kw["reserve_dispatch"]():
            calls.append("POST")
        kw["confirmed_order"]["status"] = {"slug": "in_progress"}
        return "sent", None
    monkeypatch.setattr(pieces, "_sync_salla_in_progress", provider)
    args = dict(user_id="m", order_number="12345", actor={"id": "m"})
    async def upload():
        await db[stock.WORKFLOWS].update_one({"_id": w["_id"]}, {"$set": {
            "stock_file": {"units": stock.units(w), "batch_id": "stock", "file_number": "PF-1"}}})
        await sync.reconcile_direct_preparation_after_review(db, **args, result={}, batch_id="stock")
    async def supplier(index):
        await db[sync.PREPARATION_UNIT_ALLOCATIONS].insert_one({"user_id": "m", "order_number": "12345",
            "order_item_id": "s", "unit_index": index, "status": "committed"})
        await pieces._assigned_reconcile_order_stage(db, **args, batch_id="supplier")
    if stock_first:
        await upload()
    await supplier(1)
    assert not calls
    await supplier(2)
    if not stock_first:
        assert not calls
        await upload()
    assert calls == ["POST"]
    await sync.reconcile_direct_preparation_after_review(db, **args, result={}, batch_id="stock")
    assert calls == ["POST"]
    assert (await db[stock.WORKFLOWS].find_one({"_id": w["_id"]}))["stage"] == "in_progress"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["timeout", "hold", "cancel", "quantity", "reservation", "competing"])
async def test_stock_commit_races_and_confirmation(monkeypatch, change):
    import asyncio
    import preparation_piece_operations as pieces
    import review_direct_preparation_sync as sync
    from order_tracking_notes import ORDER_TRACKING_INSTRUCTIONS
    db, o, w = await fixture()
    actor = {"id": "m", "role": "owner"}
    lock = asyncio.Lock()
    async def owner(db, user_id, fn):
        async with lock:
            return await fn(db)
    monkeypatch.setattr("operational_atomic.operational_owner", owner)
    monkeypatch.setattr(sync, "operational_owner", owner)
    monkeypatch.setattr("order_engine.service.get_order", AsyncMock(return_value=o))
    monkeypatch.setattr(sync, "get_order", AsyncMock(return_value=o))
    calls = []
    confirmed = False
    async def salla(db, user_id, method, path, **kwargs):
        if method == "POST":
            assert kwargs.get("single_post_attempt")
            assert await db[stock.FILES].count_documents({}) == 1
            calls.append(path)
            raise TimeoutError("lost response")
        if path == "/orders/statuses":
            return {"data": [{"id": 71, "name": "قيد التنفيذ", "slug": "in_progress"}]}
        return {"data": {"id": "11", "reference_id": "12345",
                         "status": {"slug": "in_progress" if confirmed else "under_review"}}}
    monkeypatch.setattr(pieces, "call_salla", salla)
    barrier = asyncio.Barrier(2)
    async def render(*_args):
        if change == "hold":
            await db[ORDER_TRACKING_INSTRUCTIONS].insert_one(dict(user_id="m", order_number="12345",
                status="active", scope="order", target_stages=["reviewed"], action_type="cancel_order",
                enforcement="completion_required", activation_state="active"))
        if change == "cancel":
            o.status = "cancelled"
        if change == "quantity":
            o.items[0].quantity = 3
        if change == "reservation":
            await db.mezan_inventory_reservations_v2.update_one({}, {"$set": {"status": "released"}})
        if change == "competing":
            await asyncio.wait_for(barrier.wait(), 3)
        return b"%PDF-synthetic"
    monkeypatch.setattr(stock, "render", render)
    app = FastAPI()
    app.include_router(make_preparation_piece_operations_router(db, lambda: actor))
    root = "/preparation-work-v1/stock-files"
    payload = dict(scope="full", order_number="12345", unit_ids=[u["piece_id"] for u in stock.units(w)],
                   revision=1, client_request_id="first")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        if change == "competing":
            results = await asyncio.gather(client.post(root, json=payload),
                client.post(root, json={**payload, "client_request_id": "second"}))
            assert sorted(r.status_code for r in results) == [200, 409]
            assert len(calls) == 1 and await db[stock.FILES].count_documents({}) == 1
            return
        response = await client.post(root, json=payload)
        if change != "timeout":
            assert response.status_code in (409, 423), response.text
            assert not calls and not await db[stock.FILES].count_documents({})
            assert not (await db[stock.WORKFLOWS].find_one({})).get("stock_file")
            return
        assert response.json()["salla_sync"] == "pending"
        check = root + "/" + response.json()["batch_id"] + "/confirm"
        assert (await client.post(check)).json()["salla_sync"] == "pending"
        confirmed = True
        assert (await client.post(check)).json()["salla_sync"] == "sent"
        assert (await client.post(check)).json()["salla_sync"] == "sent"
        assert calls == ["/orders/11/status"]
        assert await db[stock.FILES].count_documents({}) == 1
        assert (await db[stock.WORKFLOWS].find_one({}))["stage"] == "in_progress"


@pytest.mark.asyncio
async def test_service_bin_is_per_unit_through_employee_and_supplier_pdf():
    from reviewed_products_catalog import expand_reviewed_ready_units
    from reviewed_preparation_v3 import stable_ready_item_id
    from reviewed_preparation_batches import _build_batch_lines, _line_from_batch_storage
    from supplier_dispatch_pdf import _assert_saved_customer_options_preserved
    from preparation_pdf_amasi_a4_layout import _spec_rows, generate_amasi_product_file_pdf
    import pymupdf

    source = dict(order_number="12345", order_item_id="i", quantity=3, stock_service_only=True,
                  available_unit_indices=[1, 2, 3], identity_source="reviewed_ready",
                  ready_item_identity=dict(order_item_id="i", quantity=3, product_name="chain"),
                  stock_locations=[dict(cabinet_number="2", display_code="241"),
                                   dict(cabinet_number="2", display_code="02-10-01"),
                                   dict(cabinet_number="024")],
                  file_spec_fields=[{"name": "الاسم", "value": "Sara"}])
    source["ready_item_id"] = stable_ready_item_id(source)
    cards = expand_reviewed_ready_units({"products": [dict(group_key="g", source_lines=[source])]})["products"]
    cards.sort(key=lambda row: row["unit_index"], reverse=True)
    assert [row.get("display_code") for row in cards] == [None, "02-10-01", "241"]
    planned = plan_preparation_allocations(cards, [dict(group_key=c["group_key"], quantity=1) for c in cards])
    result = await _build_batch_lines(dict(pairs=[(order(), {"order_number": "12345"})],
                                           _defer_preparation_images=True), planned)
    assert [row["cabinet_number"] for row in result] == ["024", "2", "2"]
    batch = {"id": "b", "user_id": "owner"}
    lines = [_line_from_batch_storage(row, batch) for row in result]
    for row, line, value in zip(result, lines, ["024", "02-10-01", "241"]):
        assert row["stock_service_only"]
        label = "خدمة فقط • رقم الخانة" if value != "024" else "خدمة فقط • رقم الدولاب"
        assert _spec_rows(line) == [(label, value), ("الاسم", "Sara")]
        _assert_saved_customer_options_preserved(row, line, piece={})
    assert len({line.barcode_payload for line in lines}) == 3
    with pymupdf.open(stream=generate_amasi_product_file_pdf(lines), filetype="pdf") as pdf:
        assert len(pdf) == 1
        assert "241" in pdf[0].get_text()

    import supplier_dispatch_pdf as dispatch
    db = pytest.importorskip("mongomock_motor").AsyncMongoMockClient().test_db
    await db[dispatch.BATCHES].insert_one({**batch, "lines": result})
    await db[dispatch.PIECES].insert_many([
        dict(user_id="owner", batch_id="b", order_item_id="i", unit_index=i, piece_id=str(i))
        for i in (1, 2, 3)
    ])
    data = await dispatch.build_supplier_dispatch_pdf(
        db, user_id="owner", dispatch={"piece_ids": ["1"], "file_number": "PF-1234"})
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        printed = pdf[0].get_text()
        assert "241" in printed and "Sara" in printed and "02-10-01" not in printed

@pytest.mark.asyncio
async def test_pdf_diagnostic_preserves_write_guards():
    db, o, w = await fixture()
    o.status = "in_progress"
    o.status_native = "قيد التنفيذ"
    w["stage"] = "in_progress"
    for key, value, code in [
        ("claim_batch_id", "claimed", "shipping_claimed"),
        ("stock_source", "stale", "source_changed"),
        ("stage", "waiting", "stage_changed"),
    ]:
        for reading in (True, False):
            with pytest.raises(HTTPException) as exc:
                await stock.verify(db, {**w, key: value}, o, reading_pdf=reading)
            assert exc.value.status_code == 409
            assert exc.value.detail["code"] == ("stock_pdf_" + code if reading else "stock_review_required")
    o.payment = order("cod").payment
    with pytest.raises(HTTPException) as exc:
        await stock.verify(db, w, o, reading_pdf=True)
    assert exc.value.detail["code"] == "stock_pdf_manual_review_required"


@pytest.mark.asyncio
async def test_confirmed_cod_reprint_duplicate_carrier_only():
    from order_review_completion import source_fingerprint
    from review_local_policy import LOCAL_COMPLETION_MODE, OPERATIONS
    db, o, w = await fixture()
    o.payment = PaymentDTO(method="cod", status="unpaid")
    o.status = "in_progress"
    o.status_native = "قيد التنفيذ"
    await db[OPERATIONS].insert_one(dict(_id="approved", user_id="m", order_number="12345",
        state="completed", completion_mode=LOCAL_COMPLETION_MODE))
    shipping = {"company": {"name": "AMASI"}, "address": {"city": "Riyadh"}}

    async def refresh(value):
        await db.unified_orders.update_one({}, {"$set": {"raw_by_source.salla_direct.shipping": value}})
    await refresh(shipping)
    w.update(stock_source=source_fingerprint(await db.unified_orders.find_one({})),
             stock_auto=False, completion_mode=LOCAL_COMPLETION_MODE,
             review_completion_operation_id="approved", stage="in_progress",
             salla_status_sync_state="sent", stock_file={"units": stock.units(w)})
    duplicate = dict(shipping, company_name="AMASI")
    await refresh(duplicate)
    with pytest.raises(HTTPException):
        await stock.verify(db, w, o)
    await stock.verify(db, w, o, reading_pdf=True)
    for change in [dict(stage="reviewed"), dict(stock_file=None), dict(salla_status_sync_state="pending")]:
        with pytest.raises(HTTPException):
            await stock.verify(db, {**w, **change}, o, reading_pdf=True)
    for changed in [dict(duplicate, company_name="other"), dict(duplicate, address={"city": "Jeddah"}),
                    dict(duplicate, company="other", company_name="other")]:
        await refresh(changed)
        with pytest.raises(HTTPException) as error:
            await stock.verify(db, w, o, reading_pdf=True)
        assert error.value.detail["code"] == "stock_pdf_source_changed"
    await refresh(duplicate)
    await db[OPERATIONS].delete_many({})
    with pytest.raises(HTTPException) as error:
        await stock.verify(db, w, o, reading_pdf=True)
    assert error.value.detail["code"] == "stock_approval_changed"


@pytest.mark.asyncio
async def test_paid_assembly_duplicate_carrier_requires_exact_confirmed_units():
    from order_review_completion import source_fingerprint
    from review_direct_preparation_sync import _direct_identity

    db, o, w = await fixture()
    o.status, o.status_native = "in_progress", "قيد التنفيذ"
    shipping = {"company": {"name": "iMile Delivery"}, "address": {"city": "Riyadh"}}

    async def refresh(value):
        await db.unified_orders.update_one({}, {"$set": {"raw_by_source.salla_direct.shipping": value}})

    await refresh(shipping)
    w["items"][0].update(option_plan={"route": "direct_assembly"}, supplier_export=False,
                         direct_assembly_piece_ids=[_direct_identity("12345", "i", i) for i in (1, 2)])
    w["fulfillment_decision"]["lines"][0]["option_preparation_route"] = "direct_assembly"
    w.update(stock_source=source_fingerprint(await db.unified_orders.find_one({})),
             paid_stock_intake=True, stock_auto=True, stage="in_progress",
             salla_status_sync_state="sent", stock_file={"units": stock.units(w)})
    alias = dict(shipping, company_name="iMile Delivery")
    await refresh(alias)
    await stock.verify(db, w, o, assembled=True)
    with pytest.raises(HTTPException):
        await stock.verify(db, w, o)
    for change in [dict(stock_file={"units": stock.units(w)[:1]}), dict(paid_stock_intake=False),
                   dict(salla_status_sync_state="pending"), dict(stage="ready_to_ship")]:
        with pytest.raises(HTTPException):
            await stock.verify(db, {**w, **change}, o, assembled=True)
    for changed in [dict(alias, company_name="other"), dict(alias, address={"city": "Jeddah"})]:
        await refresh(changed)
        with pytest.raises(HTTPException):
            await stock.verify(db, w, o, assembled=True)


def test_paid_upload_source_transport_requires_original_proof():
    from order_review_completion import source_fingerprint
    from copy import deepcopy

    o = order()
    address = {"city": "Riyadh", "street": "A"}
    raw = {"items": [{"id": "i", "quantity": 1}], "shipping": {"company": {"name": "AMASI"}}}
    source = {"raw_by_source": {"salla_direct": raw}, "shipping_company": "AMASI",
              "shipping_address_found": True, "shipping_address_raw": address,
              "salla_address_verified_at": "2026-01-01"}
    w = dict(stock_carrier="AMASI", stock_auto=True, paid_stock_intake=True,
             stage="ready_to_ship", stock_source=source_fingerprint(source))

    def check(doc=source, workflow=w, current=o):
        return stock._paid_source_equivalent(doc, workflow, current, assembled=False, reading_pdf=False)

    raw["shipping"]["company_name"] = "AMASI"
    original = deepcopy(source)
    assert check()
    assert source == original
    for change in [dict(stock_auto=False), dict(stock_file={"units": [1]}), dict(stage="reviewed"),
                   dict(paid_stock_intake=False), dict(stock_carrier="Other"), dict(salla_status_sync_state="sent")]:
        assert not check(workflow={**w, **change})
    assert not check(current=order("cod"))
    assert not check(current=order("bank_transfer"))
    raw["shipping"] = {"address": address}
    w["stock_source"] = source_fingerprint(source)
    del raw["shipping"]
    assert check()
    for change in [dict(shipping_address_raw={"city": "Jeddah"}), dict(salla_address_verified_at=None),
                   dict(shipping_address_found=False), dict(shipping_company="Other")]:
        assert not check(doc={**source, **change})
    for change in [dict(shipping=None), dict(shipping_address=None), dict(shipping={"address": {}}),
                   dict(items=[{"id": "i", "quantity": 2}]), dict(notes="gift"), dict(address_incomplete=True),
                   dict(options=["new"]), dict(amounts={"total": 200}), dict(customer={"id": "changed"})]:
        assert not check(doc={**source, "raw_by_source": {"salla_direct": {**raw, **change}}})


@pytest.mark.asyncio
async def test_stock_check_reports_source_reason_without_file_or_write(monkeypatch):
    db, o, w = await fixture()
    await db[stock.WORKFLOWS].update_one({}, {"$set": {"stock_source": "stale"}})
    before = await db[stock.WORKFLOWS].find_one({})
    monkeypatch.setattr("order_engine.service.get_order", AsyncMock(return_value=o))
    app = FastAPI()
    app.include_router(make_preparation_piece_operations_router(db, lambda: {"id": "m", "role": "owner"}))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get("/preparation-work-v1/stock-files/check/12345?scope=full")
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["phase"] == "upload"
        assert result.json()["reason"] == "source_changed"
        assert not result.json()["stock_check_passed"]
    assert await db[stock.WORKFLOWS].find_one({}) == before
    assert await db[stock.FILES].count_documents({}) == 0


def test_paid_business_source_keeps_customer_intent_and_ignores_tracking():
    from copy import deepcopy

    o = order()
    data = {"order_id": "11", "order_number": "12345",
            "items": [{"order_item_id": "i", "sku": "AMS100", "quantity": 1,
                       "options_raw": [{"name": "gift", "value": "A"}]}],
            "shipping": {"company": "AMASI", "address": {"street": "A"}, "status": "pending"},
            "payment": {"method": "mada", "paid_amount": 105}, "totals": {"total": 105}}
    o.model_dump = lambda **kw: deepcopy(data)
    raw = {"id": 11, "items": [{"id": "i"}], "customer": {"id": 1}}
    source = {"raw_by_source": {"salla_direct": raw}}
    proof = stock._paid_business_source(source, o)
    assert proof
    w = dict(stock_auto=True, paid_stock_intake=True, stock_route="full", stock_carrier="AMASI",
             paid_business_source_v1=proof)
    data["shipping"].update(status="creating", tracking_number="123")
    raw["status"] = "in_progress"
    assert stock._same_paid_business_source(source, w, o)
    for change in [{"stock_auto": False}, {"paid_business_source_v1": None}, {"stock_route": "mixed"}]:
        assert not stock._same_paid_business_source(source, {**w, **change}, o)
    for obj, field, value in [(data["items"][0], "sku", "AMS101"), (data["items"][0], "quantity", 2),
                               (data["items"][0], "options_raw", []), (data["payment"], "paid_amount", 0),
                               (data["shipping"], "address", {"street": "B"}), (raw, "customer", {"id": 2})]:
        old = obj[field]
        obj[field] = value
        assert not stock._same_paid_business_source(source, w, o)
        obj[field] = old


@pytest.mark.asyncio
async def test_legacy_auto_stock_revalidates_hold_without_replacement():
    from product_inventory_rules import order_item_specifications
    from copy import deepcopy

    db, o, w = await fixture()
    w.update(paid_stock_intake=True)
    item = o.items[0]
    item.product_id = "123"
    row = w["items"][0]
    row.update(product_id="123", option_plan={"route": "direct_assembly"})
    line = w["fulfillment_decision"]["lines"][0]
    line.update(sku=item.sku, salla_product_id="123", order_specifications=order_item_specifications(item),
                option_preparation_route="direct_assembly")
    o.payment.paid_amount = 105
    o.totals = SimpleNamespace(total=105)
    await db.unified_orders.update_one({}, {"$set": {
        "raw_by_source.salla_direct.reference_id": 12345,
        "raw_by_source.salla_direct.customer": {"updated_at": "later"}}})
    holds = db.mezan_inventory_reservations_v2
    before = await holds.find_one({})
    await stock.verify(db, w, o)
    w.update(stage="in_progress", salla_status_sync_state="sent", stock_file={"units": stock.units(w)})
    o.status = "in_progress"
    await stock.verify(db, w, o, assembled=True)
    await stock.verify(db, w, o, reading_pdf=True)
    assert await holds.find_one({}) == before
    assert await holds.count_documents({}) == 1
    for key, value in [("sku", "other"), ("product_id", "999"), ("quantity", 1),
                       ("options_normalized", {"اللون": "فضي"})]:
        original = deepcopy(getattr(item, key))
        setattr(item, key, value)
        with pytest.raises(HTTPException):
            await stock.verify(db, w, o, assembled=True)
        setattr(item, key, original)
    await holds.update_one({}, {"$set": {"status": "released"}})
    with pytest.raises(HTTPException):
        await stock.verify(db, w, o, assembled=True)
