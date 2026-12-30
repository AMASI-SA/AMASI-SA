"""Per-order stock preparation. Never create supplier receipts or inventory moves."""
from __future__ import annotations

import os
import uuid
from typing import Literal

import httpx
from fastapi import Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from preparation_piece_barcode import preparation_piece_id
from review_gift_address import require_gift_address
from product_fulfillment_rules import (_is_cod, order_is_active, payment_is_eligible,
                                       shipping_address_is_complete)

WORKFLOWS = "order_review_workflows"
FILES = "stock_preparation_documents_v1"


def enabled():
    return os.getenv("MEZAN_STOCK_ORDER_FILES_V1") == "1"


def conflict(code):
    raise HTTPException(409, detail={"code": code})


def manual_payment(order):
    payment = order.payment
    methods = " ".join(str(getattr(payment, key, "") or "").lower()
                       for key in ("method", "method_native"))
    return _is_cod(payment) or any(key in methods for key in
        ("bank", "transfer", "تحويل", "بنكي", "إيصال", "ايصال", "استلام"))


def positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 10000 or int(value) != value:
        conflict("invalid_stock_quantity")
    return int(value)


async def locations(db, owner, number, line, decision):
    from fulfillment_v2_routes import INVENTORY_RESERVATIONS
    hold = await db[INVENTORY_RESERVATIONS].find_one({
        "user_id": owner, "order_number": number, "line_key": line["order_item_id"],
        "status": "active", "id": {"$in": decision.get("inventory_reservation_ids") or []}})
    if (not hold or not line.get("inventory_available") or
            hold.get("allocations") != line.get("inventory_allocations")):
        conflict("stock_reservation_changed")
    result = []
    for allocation in hold["allocations"]:
        location = await db["warehouse_locations"].find_one({
            "user_id": owner, "id": allocation["location_id"],
            "warehouse_id": allocation["warehouse_id"]}) or {}
        cabinet = str(location.get("cabinet_number") or location.get("cabinet_code") or "").strip()
        if not cabinet or location.get("active") is False:
            conflict("stock_cabinet_missing")
        result.extend([dict(cabinet_number=cabinet, warehouse_id=allocation["warehouse_id"],
                            display_code=location.get("display_code") or location.get("code") or cabinet,
                            location_id=allocation["location_id"])] * positive(allocation["quantity"]))
    if len(result) != positive(hold["quantity"]) or len(result) != positive(line["quantity"]):
        conflict("stock_allocation_incomplete")
    return result


def _paid_business_source(source, order):
    """Versioned preparation evidence, independent of shipment tracking and display metadata."""
    from order_review_completion import _digest, provider_fingerprint

    if not callable(getattr(order, "model_dump", None)):
        return None
    row = order.model_dump(mode="json")
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    shipping = row.get("shipping") or {}
    if (not raw.get("items") or not row.get("items") or not row.get("order_id")
            or not shipping.get("address") or not shipping.get("company")
            or not raw.get("id") or raw.get("address_incomplete")):
        return None
    return _digest({
        "version": 1, "provider": provider_fingerprint(order),
        "order": {k: row.get(k) for k in ("order_id", "order_number", "customer_notes",
                                         "staff_notes", "is_gift", "totals", "payment")},
        "shipping": {k: v for k, v in shipping.items() if k not in (
            "status", "tracking_number", "tracking_url", "shipment_id")},
        "source": {k: raw.get(k) for k in ("id", "reference_id", "customer", "notes", "options",
                                           "payment_method", "payment_status", "amounts")},
    })


def _same_paid_business_source(source, workflow, order):
    saved = workflow.get("paid_business_source_v1")
    if (not saved or not workflow.get("stock_auto") or not workflow.get("paid_stock_intake")
            or workflow.get("stock_route") != "full" or manual_payment(order)
            or workflow.get("stock_carrier") != order.shipping.company):
        return False
    return saved == _paid_business_source(source, order)


async def classify(db, owner, order, decision, rows=None, *, intake=None):
    from review_direct_preparation_sync import _direct_identity
    from order_review_completion import source_fingerprint
    number = order.order_number
    lines = decision.get("lines") or []
    by_id = {
        r.order_item_id: r for r in order.items}
    automatic = rows is None
    if intake is not None:
        rows = intake
    elif automatic:
        rows = [{"order_item_id": item.order_item_id, "quantity": item.quantity,
                 "product_name": item.name, "sku": item.sku,
                 "selected_image_url": getattr(item, "image_url", None)}
                for item in order.items]
    states = {r["order_item_id"]: r for r in rows}
    if (not states or len(states) != len(rows) or len(by_id) != len(order.items)
            or set(states) != set(by_id) or len(lines) != len(states)
            or {line.get("order_item_id") for line in lines} != set(states)):
        conflict("stock_identity_changed")
    count = services = 0
    for line in lines:
        key = line["order_item_id"]
        state = states[key]
        internal = ((state.get("option_plan") or {}).get("route") == "internal_preparation"
                    or (not automatic and state.get("preparation_route") == "internal_preparation"
                        and not line.get("requires_branch_inventory") and not line.get("bundle")
                        and state.get("supplier_export") is False))
        if internal:
            from reviewed_products_catalog import reviewed_customer_spec_fields
            state["specifications_snapshot"] = reviewed_customer_spec_fields(by_id[key].model_dump(mode="json"), state)
            if not line.get("requires_branch_inventory") and not line.get("bundle_picks"):
                services += 1
                continue
        if (intake is not None or not automatic) and line.get("bundle_picks"):
            from paid_bundle_stock import places as bundle_places
            from reviewed_products_catalog import reviewed_customer_spec_fields
            specs = reviewed_customer_spec_fields(by_id[key].model_dump(mode="json"), state)
            if line.get("supplier_base_leaf"):
                specs = [dict(name="التجهيز", value="قطعة المخزون فقط، المنتج الأساسي لدى المورد")]
            state.update(stock_pick=True, stock_specs=specs, specifications_snapshot=specs,
                         stock_locations=await bundle_places(db, owner, number, line, decision))
            count += 1
            continue
        if not line.get("requires_branch_inventory") or line.get("bundle"):
            continue
        if line.get("direct_prefix") or (not internal and (state.get("option_plan") or {}).get("route") == "internal_preparation"):
            continue
        direct = internal or (line.get("resolved_type") == "instant" or line.get("preparation_satisfied_by_ready_stock"))
        if state.get("route_source") not in (None, "", "product_default") and state.get("preparation_route") == "supplier_file":
            direct = False
        if not direct and state.get("preparation_route") == "direct_assembly":
            continue
        if not line.get("inventory_available"):
            if direct:
                conflict("stock_reservation_missing")
            continue
        if not direct and not (line.get("forcing_services") or
                (state.get("option_plan") or {}).get("route") == "supplier_file"):
            continue
        places = await locations(db, owner, number, line, decision)
        if len(places) != positive(state["quantity"]) or len(places) != positive(by_id[key].quantity):
            conflict("stock_quantity_changed")
        state["stock_locations"] = places
        if not direct:
            if automatic:
                conflict("stock_service_requires_review")
            state["stock_service_only"] = True
            continue
        state["stock_pick"] = True
        if not internal:
            state.update(preparation_route="direct_assembly", supplier_export=False,
                         preparation_status="awaiting_assembly", assigned_employee_id=None,
                         direct_assembly_piece_ids=[_direct_identity(number, key, i+1) for i in range(len(places))])
        from reviewed_products_catalog import reviewed_customer_spec_fields
        state["stock_specs"] = reviewed_customer_spec_fields(by_id[key].model_dump(mode="json"), state)
        state["selected_image_url"] = state.get("selected_image_url") or by_id[key].image_url
        if automatic:
            state["specifications_snapshot"] = state["stock_specs"]
        count += 1
    if automatic and (not count or count + services != len(rows)):
        conflict("stock_auto_incomplete")
    if not count:
        return {}
    source = await db.unified_orders.find_one({"user_id": owner, "order_number": number})
    if not source or not (source.get("raw_by_source") or {}).get("salla_direct", {}).get("items"):
        conflict("stock_source_missing")
    require_gift_address(source)
    proof = _paid_business_source(source, order) if automatic and intake is not None else None
    return {**({"paid_business_source_v1": proof} if proof else {}),
            "stock_route": "full" if count + services == len(rows) and not any(
                r.get("supplier_base_leaf") for r in lines) else "mixed",
            "stock_created_at": order.created_at.isoformat(), "stock_carrier": order.shipping.company,
            "stock_source": source_fingerprint(source), "stock_auto": automatic, "items": rows}


def units(workflow):
    result = []
    for item in workflow["items"]:
        if not item.get("stock_pick"):
            continue
        key = item["order_item_id"]
        for i, place in enumerate(item["stock_locations"], 1):
            specs = item.get("stock_specs") or []
            if "sale_index" in place:
                specs = [dict(name="قطعة البكج", value=place["product_name"]), *specs]
                if place.get("packing"):
                    specs.append(dict(name="التغليف", value=place["packing"]))
            result.append({**place, "order_item_id": key, "unit_index": i, "quantity": 1,
                "direct_piece_id": place.get("stock_task") or item["direct_assembly_piece_ids"][place.get("sale_index", i)-1],
                "piece_id": preparation_piece_id(user_id=workflow["user_id"],
                    order_number=workflow["order_number"], order_item_id=place.get("stock_task") or key, unit_index=i),
                "product_name": place.get("product_name") or item.get("product_name"),
                "sku": place.get("sku") or item.get("sku"),
                "image_url": place.get("image_url") or item.get("selected_image_url") or item.get("image_url"),
                "specifications": specs})
    return result


def _same_carrier_reprint(source, workflow):
    """Undo only a duplicate carrier alias added on refresh of a confirmed file."""
    from order_review_completion import source_fingerprint
    if (workflow.get("stage") != "in_progress" or not workflow.get("stock_file")
            or workflow.get("salla_status_sync_state") != "sent"):
        return False
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    shipping = raw.get("shipping")
    if not isinstance(shipping, dict):
        return False
    company = shipping.get("company")
    name = company.get("name") if isinstance(company, dict) else company
    if not isinstance(name, str) or not name.strip() or shipping.get("company_name") != name:
        return False
    original = dict(shipping)
    original.pop("company_name")
    candidate = {"raw_by_source": {"salla_direct": {**raw, "shipping": original}}}
    return source_fingerprint(candidate) == workflow["stock_source"]


def _confirmed_paid_assembly(workflow, order):
    if not workflow.get("paid_stock_intake") or manual_payment(order):
        return False
    confirmed = (workflow.get("stock_file") or {}).get("units")
    return bool(confirmed) and confirmed == units(workflow)


_STOCK_REVIEW_MESSAGES = {
    "source_missing": "تعذّر العثور على بيانات الطلب في ميزان.",
    "order_inactive": "الطلب غير نشط. راجع حالته في سلة.",
    "address_incomplete": "عنوان التوصيل غير مكتمل.",
    "payment_ineligible": "حالة الدفع لا تسمح بالتجهيز.",
    "shipping_claimed": "الطلب مرتبط بدفعة شحن.",
    "source_changed": "تغيّرت بيانات الطلب بعد حجز المخزون. راجع المنتجات والخيارات والشحن قبل المتابعة.",
    "status_ineligible": "حالة الطلب الحالية لا تسمح بالتجهيز.",
    "stage_changed": "تغيّرت مرحلة التجهيز. حدّث قائمة الطلبات.",
    "manual_review_required": "طريقة الدفع تتطلب مراجعة يدوية.",
    "intake_mismatch": "بيانات القطع أو المبلغ المتبقي لا تطابق ملف التجهيز.",
}


def _paid_source_equivalent(source, workflow, order, *, assembled, reading_pdf):
    """Prove an additive alias or a missing verified address against the original hash."""
    from order_review_completion import source_fingerprint

    if not workflow.get("stock_auto") or not workflow.get("paid_stock_intake") or manual_payment(order):
        return False
    if workflow.get("stage") == "ready_to_ship":
        if assembled or reading_pdf or workflow.get("stock_file") or workflow.get("salla_status_sync_state"):
            return False
    elif (workflow.get("stage") != "in_progress" or not (assembled or reading_pdf)
          or workflow.get("salla_status_sync_state") != "sent"
          or not _confirmed_paid_assembly(workflow, order)):
        return False
    carrier = workflow.get("stock_carrier")
    if not carrier or carrier != order.shipping.company or source.get("shipping_company") != carrier:
        return False
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    if not raw.get("items") or raw.get("address_incomplete"):
        return False
    shipping = raw.get("shipping", {})
    if not isinstance(shipping, dict):
        return False

    def matches(candidate):
        restored = {"raw_by_source": {"salla_direct": {**raw, "shipping": candidate}}}
        return source_fingerprint(restored) == workflow["stock_source"]

    company = shipping.get("company")
    name = company.get("name") if isinstance(company, dict) else company
    if name == carrier and shipping.get("company_name") == carrier:
        if matches({k: v for k, v in shipping.items() if k != "company_name"}):
            return True
    # Absence only. Explicit nulls, replacements and conflicting addresses must fail.
    address = source.get("shipping_address_raw")
    if ("address" in shipping or "shipping_address" in raw
            or not source.get("salla_address_verified_at")
            or source.get("shipping_address_found") is not True
            or not isinstance(address, dict) or not address):
        return False
    return matches({**shipping, "address": address})


async def _legacy_paid_reservation_matches(db, source, w, order, *, assembled, reading_pdf):
    """Validate an old automatic file against its original decision and live reservation.

    This read grants no authority on its own. verify still checks current acceptance,
    piece IDs, operational route, exact allocations and physical locations.
    """
    from fulfillment_v2_routes import INVENTORY_RESERVATIONS, order_item_specifications
    from reviewed_products_catalog import reviewed_customer_spec_fields
    from math import isfinite

    if ("paid_business_source_v1" in w or not w.get("stock_auto") or not w.get("paid_stock_intake")
            or w.get("stock_route") != "full" or not w.get("stock_source") or manual_payment(order)
            or not w.get("stock_carrier") or w["stock_carrier"] != order.shipping.company
            or w.get("order_number") != order.order_number or not order.items):
        return False
    if w.get("stage") == "ready_to_ship":
        if assembled or reading_pdf or w.get("stock_file") or w.get("salla_status_sync_state"):
            return False
    elif (w.get("stage") != "in_progress" or not (assembled or reading_pdf)
          or w.get("salla_status_sync_state") != "sent" or not _confirmed_paid_assembly(w, order)):
        return False
    payment = order.payment
    paid = float(getattr(payment, "paid_amount", None) or 0)
    total = float(getattr(getattr(order, "totals", None), "total", None) or 0)
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    if (not isfinite(paid) or not isfinite(total) or total <= 0 or paid < total
            or getattr(payment, "has_remaining_amount", False) or getattr(payment, "remaining_amount", 0)
            or raw.get("address_incomplete") or raw.get("notes") or raw.get("options")
            or not raw.get("items") or len(raw["items"]) != len(order.items)
            or str(raw.get("reference_id")) != str(order.order_number)
            or (source.get("g47_salla_snapshot") or {}).get("cancelled")):
        return False
    decision = w.get("fulfillment_decision") or {}
    saved = {r["order_item_id"]: r for r in w["items"]}
    lines = {r["order_item_id"]: r for r in decision.get("lines") or []}
    ids = decision.get("inventory_reservation_ids") or []
    if (not ids or len(set(ids)) != len(ids) or len(saved) != len(order.items)
            or len(lines) != len(saved) or decision.get("blockers")):
        return False
    for item in order.items:
        key = item.order_item_id
        row, line = saved.get(key), lines.get(key)
        if (not row or not line or not row.get("stock_pick") or line.get("bundle_picks")
                or line.get("supplier_base_leaf") or not line.get("requires_branch_inventory")
                or not item.product_id or str(row.get("product_id")) != str(item.product_id)
                or str(line.get("salla_product_id")) != str(item.product_id)
                or not item.sku or row.get("sku") != item.sku or line.get("sku") != item.sku
                or positive(item.quantity) != row.get("quantity") or line.get("quantity") != item.quantity
                or line.get("order_specifications") != order_item_specifications(item)
                or row.get("stock_specs") != reviewed_customer_spec_fields(item.model_dump(mode="json"), {})):
            return False
        holds = await db[INVENTORY_RESERVATIONS].find({
            "user_id": w["user_id"], "order_number": w["order_number"],
            "line_key": key, "status": "active"}).to_list(2)
        if (len(holds) != 1 or holds[0].get("id") not in ids
                or holds[0].get("quantity") != item.quantity or not holds[0].get("allocations")
                or holds[0]["allocations"] != line.get("inventory_allocations")):
            return False
    return True


async def verify(db, workflow, order, *, assembled=False, reading_pdf=False):
    from order_review_completion import source_fingerprint
    from review_local_policy import (
        execution_status_allowed, load_local_assignment_workflows,
        load_source_current_assignment_workflows, local_review_stage_eligible,
    )
    owner, number = workflow["user_id"], workflow["order_number"]
    source = await db.unified_orders.find_one({"user_id": owner, "order_number": number})
    def reject(reason):
        if reading_pdf:
            conflict("stock_pdf_" + reason)
        raise HTTPException(409, detail={"code": "stock_review_required", "reason": reason,
                                         "message": _STOCK_REVIEW_MESSAGES[reason]})

    if not source:
        reject("source_missing")
    if not order_is_active(order):
        reject("order_inactive")
    if not shipping_address_is_complete(order.shipping):
        reject("address_incomplete")
    if not payment_is_eligible(order.payment):
        reject("payment_ineligible")
    if workflow.get("claim_batch_id"):
        reject("shipping_claimed")
    if (source_fingerprint(source) != workflow["stock_source"]
            and not ((reading_pdf or (assembled and _confirmed_paid_assembly(workflow, order)))
                     and _same_carrier_reprint(source, workflow))
            and not _same_paid_business_source(source, workflow, order)
            and not _paid_source_equivalent(source, workflow, order, assembled=assembled, reading_pdf=reading_pdf)
            and not await _legacy_paid_reservation_matches(
                db, source, workflow, order, assembled=assembled, reading_pdf=reading_pdf)):
        reject("source_changed")
    require_gift_address(source)
    if not execution_status_allowed(order.status, getattr(order, "status_native", None)):
        reject("status_ineligible")
    if workflow.get("stock_auto"):
        current = await load_source_current_assignment_workflows(db, user_id=owner, workflows=[workflow])
        if number not in current:
            conflict("stock_source_not_current")
        if workflow["stage"] not in ("ready_to_ship", "in_progress"):
            reject("stage_changed")
        if manual_payment(order):
            reject("manual_review_required")
    else:
        approved = await load_local_assignment_workflows(db, user_id=owner, workflows=[workflow])
        if not local_review_stage_eligible(order, approved.get(number), {"reviewed", "in_progress"}):
            conflict("stock_approval_changed")
    current_items = {item.order_item_id: positive(item.quantity) for item in order.items}
    if (len(order.items) != len(current_items) or len(current_items) != len(workflow["items"])
            or current_items != {r["order_item_id"]: positive(r["quantity"]) for r in workflow["items"]}):
        conflict("stock_quantity_changed")
    decision = workflow["fulfillment_decision"]
    lines = {row["order_item_id"]: row for row in decision["lines"]}
    if workflow.get("paid_stock_intake"):
        from review_direct_preparation_sync import _direct_identity
        if (not units(workflow) or len(lines) != len(current_items)
                or set(lines) != set(current_items)
                or float(getattr(order.payment, "remaining_amount", None) or 0) != 0
                or getattr(order.payment, "has_remaining_amount", False)):
            reject("intake_mismatch")
        for item in workflow["items"]:
            key = item["order_item_id"]
            line = lines[key]
            route = (item.get("option_plan") or {}).get("route")
            if (route not in ("direct_assembly", "internal_preparation")
                    or route != line.get("option_preparation_route")
                    or item.get("supplier_export") is not False
                    or bool(item.get("stock_pick")) != bool(line.get("requires_branch_inventory") or line.get("bundle_picks"))
                    or (not item.get("stock_pick") and route != "internal_preparation")
                    or item.get("direct_assembly_piece_ids") != [
                        _direct_identity(number, key, i+1) for i in range(current_items[key])]):
                conflict("stock_identity_changed")
    for item in workflow["items"]:
        if not item.get("stock_pick"):
            continue
        from paid_bundle_stock import places as bundle_places
        line = lines[item["order_item_id"]]
        if line.get("supplier_base_leaf"):
            tasks = [p.get("stock_task") for p in item["stock_locations"]]
            actual = [t.get("operational_item_id") for t in workflow.get("operational_items", [])
                      if t.get("source_order_item_id") == item["order_item_id"] and t.get("mezan_only")
                      and t.get("blocks_order_completion") and t.get("operational_item_id") in tasks]
            if (workflow.get("stock_route") != "mixed" or item.get("supplier_base_leaf") != line["supplier_base_leaf"]
                    or not tasks or not all(tasks) or len(set(tasks)) != len(tasks) or actual != tasks
                    or item.get("supplier_export") is not True):
                conflict("stock_split_changed")
        if assembled and line.get("bundle_unit_proof"):
            from paid_bundle_stock import verify_issue
            if ((workflow.get("stock_file") or {}).get("units") != units(workflow)
                    or workflow.get("salla_status_sync_state") != "sent"):
                conflict("stock_file_not_confirmed")
            await verify_issue(db, owner, number, line)
            continue
        resolve = bundle_places if line.get("bundle_picks") else locations
        if item["stock_locations"] != await resolve(db, owner, number, line, decision):
            conflict("stock_location_changed")


class Upload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    order_number: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)
    scope: Literal["full", "mixed"]
    unit_ids: list[str] = Field(min_length=1, max_length=10000)
    client_request_id: str = Field(min_length=1, max_length=128)


def check_selection(w, request):
    ids = {unit["piece_id"] for unit in units(w)}
    if (len(ids) != len(units(w)) or request.scope != w["stock_route"] or request.revision != w["revision"]
            or len(ids) != len(request.unit_ids) or ids != set(request.unit_ids)):
        conflict("stock_file_requires_all_units")


async def render(row, number, date):
    from reviewed_preparation_batches import _download_card_image
    from preparation_pdf import ProductLine
    from stock_file_pdf import render_stock_pdf
    from starlette.concurrency import run_in_threadpool
    cache, cards = {}, []
    async with httpx.AsyncClient(timeout=8) as client:
        for i, unit in enumerate(row["units"]):
            photo, mime = await _download_card_image(client, unit["image_url"], cache)
            if not photo:
                conflict("stock_product_image_unavailable")
            cards.append(ProductLine(order_number=row["order_number"], order_date=row["order_created_at"],
                product_name=None, customer_name=None, note=None, quantity=1, item_index=i,
                total_products_in_order=len(row["units"]), image_bytes=photo, image_mime=mime,
                shipping_company=row["shipping_company"], file_spec_fields=unit["specifications"],
                barcode_payload="MEZAN-PIECE:"+unit["piece_id"]))
    # Keep the exact frozen bin label, including leading zeroes and separators.
    codes = [str(u.get("display_code") or "").strip() or u["cabinet_number"] for u in row["units"]]
    return await run_in_threadpool(render_stock_pdf, cards, codes,
                                   file_number=number, file_date=date)


def visible(ctx, workflow):
    from fulfillment_v2_routes import _warehouse_allowed
    return _warehouse_allowed(ctx, [p["warehouse_id"] for item in workflow["items"]
                                    if item.get("stock_pick") for p in item["stock_locations"]])


async def _active_queue_rows(db, selector):
    """Join status before paging so cancelled files never inflate either counter."""
    from types import SimpleNamespace

    async def active_numbers(batch):
        numbers = [w["order_number"] for w in batch]
        active = set()
        projection = {"order_number": 1, "order_status": 1, "order_status_slug": 1,
                      "raw_by_source.salla_direct.status": 1, "raw_by_source.salla_direct.status_slug": 1}
        async for src in db.unified_orders.find(
                {"user_id": selector["user_id"], "order_number": {"$in": numbers}}, projection):
            raw = (src.get("raw_by_source") or {}).get("salla_direct") or {}
            states = (src.get("order_status"), src.get("order_status_slug"),
                      raw.get("status"), raw.get("status_slug"))
            def labels(value):
                if isinstance(value, dict):
                    for key in ("name", "label", "slug", "customized"):
                        yield from labels(value.get(key))
                elif isinstance(value, str) and value.strip():
                    yield value

            if all(order_is_active(SimpleNamespace(status=label))
                   for value in states for label in labels(value)):
                active.add(src["order_number"])
        return active

    batch = []
    async for row in db[WORKFLOWS].find(selector).sort([("stock_created_at", 1), ("order_number", 1)]):
        batch.append(row)
        if len(batch) == 100:
            allowed = await active_numbers(batch)
            for w in batch:
                if w["order_number"] in allowed:
                    yield w
            batch.clear()
    if batch:
        allowed = await active_numbers(batch)
        for w in batch:
            if w["order_number"] in allowed:
                yield w


def card(w):
    saved = w.get("stock_file") or {}
    picked = units(w)
    ready = {key for row in w["items"] for key in row.get("assembly_ready_piece_ids") or []}
    ready.update(t.get("operational_item_id") for t in w.get("operational_items", []) if t.get("assembly_status") == "ready")
    return {"order_number": w["order_number"], "revision": w["revision"],
            "order_created_at": w.get("stock_created_at"), "shipping_company": w.get("stock_carrier"),
            "total_count": len(picked), "ready_count": sum(u["direct_piece_id"] in ready for u in picked),
            "file_number": saved.get("file_number"), "batch_id": saved.get("batch_id"),
            "salla_sync": "sent" if w.get("salla_status_sync_state") == "sent" else "pending", "units": picked}


async def instructions(scoped, w, actor, *, read_only=False):
    from order_tracking_notes import active_stage_instructions, enforce_instruction_rows, enforce_stage_instructions
    for item in w["items"]:
        if not item.get("stock_pick") and not w.get("paid_stock_intake"):
            continue
        query = dict(user_id=w["user_id"], order_number=w["order_number"],
                     order_item_id=item["order_item_id"], stage="reviewed")
        if read_only:
            rows = await active_stage_instructions(scoped, **query)
            enforce_instruction_rows(rows, stage="reviewed", actor_id=actor["id"],
                                     order_item_id=item["order_item_id"])
        else:
            await enforce_stage_instructions(scoped, **query, actor_id=actor["id"])


def mount(router, db, current_user):
    from fulfillment_v2_routes import _actor_context, _require_permission, effective_operation_actor
    from order_review_routes import _require_reviewer, _merchant_user_id
    from order_engine.repository import MongoOrderRepository
    from order_engine.service import get_order
    from operational_atomic import operational_owner
    from preparation_file_registry import _next_file_sequence, preparation_file_number
    from review_direct_preparation_sync import reconcile_direct_preparation_after_review
    from tz_utils import riyadh_now_aware

    async def access(scoped, user, scope, write=False):
        if user.get("_mobile_actor_id"):
            page = "app.page.reviewed_preparation" if scope == "mixed" else "app.page.assembly_shipping"
            if page not in (user.get("_mobile_app_permissions") or []):
                raise HTTPException(403)
        ctx = await _actor_context(scoped, user)
        if scope == "mixed":
            if _merchant_user_id(_require_reviewer(user)) != ctx["merchant_id"]:
                raise HTTPException(403)
        else:
            _require_permission(ctx, "fulfillment.ready.read", responsibility="instant_ready")
            if write:
                _require_permission(ctx, "fulfillment.batch.claim", responsibility="instant_ready")
        return ctx

    @router.get("/stock-files/orders")
    async def queue(scope: Literal["full", "mixed"], state: Literal["waiting", "working"]="waiting",
                    offset: int=Query(0, ge=0), limit: int=Query(50, ge=1, le=100),
                    query: str=Query("", max_length=100), user: dict=Depends(current_user)):
        ctx = await access(db, user, scope)
        counts = {"waiting": 0, "working": 0}
        rows = []
        selector = {"user_id": ctx["merchant_id"], "stock_route": scope,
                    "stage": {"$in": ["ready_to_ship", "reviewed", "in_progress"]},
                    "assembly_status": {"$ne": "completed"}}
        async for w in _active_queue_rows(db, selector):
            if not visible(ctx, w) or query.strip().lstrip("#") not in w["order_number"]:
                continue
            bucket = "working" if w.get("stock_file") else "waiting"
            if bucket == state and offset <= counts[bucket] < offset+limit:
                rows.append(card(w))
            counts[bucket] += 1
        return {"items": rows, "routing_enabled": enabled(), "total": counts[state], "waiting_count": counts["waiting"],
                "working_count": counts["working"]}

    @router.get("/stock-files/check/{order_number}")
    async def stock_check(order_number: str, response: Response, scope: Literal["full", "mixed"],
                          user: dict = Depends(current_user)):
        """Check current stock evidence only. No allocation, file generation or dispatch."""
        response.headers["Cache-Control"] = "no-store"
        ctx = await access(db, user, scope)
        owner = ctx["merchant_id"]
        w = await db[WORKFLOWS].find_one({"user_id": owner, "order_number": order_number,
                                         "stock_route": scope})
        if not w or not visible(ctx, w):
            raise HTTPException(404)
        order = await get_order(MongoOrderRepository(db), user_id=owner, order_number=order_number)
        phase = "assembly" if w.get("stock_file") else "upload"
        try:
            await verify(db, w, order, assembled=phase == "assembly")
        except HTTPException as exc:
            detail = exc.detail
            if exc.status_code != 409 or not isinstance(detail, dict) or detail.get("code") != "stock_review_required":
                raise
            return {"phase": phase, "stock_check_passed": False, "reason": detail["reason"],
                    "message": detail["message"]}
        return {"phase": phase, "stock_check_passed": True}

    @router.post("/stock-files")
    async def upload(payload: Upload, user: dict=Depends(current_user)):
        ctx = await access(db, user, payload.scope, True)
        owner, number = ctx["merchant_id"], payload.order_number
        actor = effective_operation_actor(user, ctx)
        selector = {"user_id": owner, "order_number": number, "stock_route": payload.scope}

        async def authorize(scoped):
            fresh = await access(scoped, user, payload.scope, True)
            w = await scoped[WORKFLOWS].find_one(selector)
            if not w or owner != fresh["merchant_id"] or not visible(fresh, w):
                raise HTTPException(404)
            return w

        async def validate(scoped):
            w = await authorize(scoped)
            if w.get("stock_file"):
                await instructions(scoped, w, actor)
                if (w["stock_file"]["request"] != payload.model_dump() or
                        w["stock_file"]["actor_id"] != actor["id"]):
                    conflict("stock_file_already_issued")
                return w
            check_selection(w, payload)
            order = await get_order(MongoOrderRepository(scoped), user_id=owner, order_number=number)
            await verify(scoped, w, order)
            await instructions(scoped, w, actor)
            return w

        initial = await validate(db)
        saved = initial.get("stock_file")
        if not saved:
            now = riyadh_now_aware()
            date = now.date().isoformat()
            file_number = preparation_file_number(date, await _next_file_sequence(db, owner))
            snapshot = card(initial)
            data = await render(snapshot, file_number, date)
            if len(data) > 15_000_000:
                conflict("stock_pdf_too_large")
            async def commit(scoped):
                w = await validate(scoped)
                if w.get("stock_file"):
                    return w["stock_file"]
                if card(w) != snapshot:
                    conflict("stock_snapshot_changed")
                # Fence concurrent source changes in the same owner transaction.
                fence = await scoped.unified_orders.update_one({"user_id": owner, "order_number": number},
                    {"$inc": {"preparation_assignment_fence": 1}})
                if fence.matched_count != 1:
                    conflict("stock_source_missing")
                record = {"batch_id": uuid.uuid4().hex, "file_number": file_number,
                          "units": snapshot["units"], "actor_id": actor["id"],
                          "request": payload.model_dump(), "created_at": now.isoformat()}
                updated = await scoped[WORKFLOWS].update_one({**selector, "revision": payload.revision,
                    "stock_file": {"$exists": False}}, {"$set": {"stock_file": record}})
                if updated.modified_count != 1:
                    conflict("stock_file_already_issued")
                await scoped[FILES].insert_one({**selector, "_id": record["batch_id"],
                                                "pdf": data, "file_number": file_number})
                return record
            saved = await operational_owner(db, owner, commit)
        result = await reconcile_direct_preparation_after_review(db, user_id=owner, order_number=number,
            actor=actor, result={}, batch_id=saved["batch_id"], authorize=authorize)
        return {"file_number": saved["file_number"], "batch_id": saved["batch_id"],
                "salla_sync": result.get("preparation_status_sync", {}).get("state", "pending")}

    @router.post("/stock-files/{batch_id}/confirm")
    async def confirm(batch_id: str, user: dict=Depends(current_user)):
        # Re-open only an existing file. Never issue a second provider POST
        # after a dispatch was reserved, even if the response was lost.
        owner = (await _actor_context(db, user))["merchant_id"]
        selector = {"user_id": owner, "stock_file.batch_id": batch_id}

        async def authorize(scoped):
            w = await scoped[WORKFLOWS].find_one(selector)
            if not w:
                raise HTTPException(404)
            ctx = await access(scoped, user, w["stock_route"], True)
            if ctx["merchant_id"] != owner or not visible(ctx, w):
                raise HTTPException(404)
            await instructions(scoped, w, effective_operation_actor(user, ctx))
            return w, ctx

        w, ctx = await authorize(db)
        if w.get("salla_status_sync_state") == "sent":
            return {"salla_sync": "sent"}
        result = await reconcile_direct_preparation_after_review(db, user_id=owner, order_number=w["order_number"],
            actor=effective_operation_actor(user, ctx), result={}, batch_id=batch_id, authorize=authorize,
            allow_dispatch="salla_status_sync_state" not in w)
        status = result.get("preparation_status_sync") or {}
        return {"salla_sync": status.get("state", "pending"),
                "awaiting_pieces": status.get("reason") == "preparation_routing_incomplete"}

    @router.get("/stock-files/{batch_id}/pdf")
    async def pdf(batch_id: str, user: dict=Depends(current_user)):
        ctx = await _actor_context(db, user)
        owner = ctx["merchant_id"]
        w = await db[WORKFLOWS].find_one({"user_id": owner, "stock_file.batch_id": batch_id})
        if not w or not visible(ctx, w):
            raise HTTPException(404)
        await access(db, user, w["stock_route"])
        order = await get_order(MongoOrderRepository(db), user_id=owner, order_number=w["order_number"])
        await verify(db, w, order, reading_pdf=True)
        if w["stock_file"].get("units") != units(w):
            conflict("stock_pdf_units_changed")
        await instructions(db, w, effective_operation_actor(user, ctx), read_only=True)
        document = await db[FILES].find_one({"user_id": owner, "_id": batch_id,
            "order_number": w["order_number"], "stock_route": w["stock_route"],
            "file_number": w["stock_file"]["file_number"]})
        if not document:
            raise HTTPException(404)
        return Response(document["pdf"], media_type="application/pdf", headers={"Cache-Control": "no-store"})
