"""Canonical intake planning on Mezan's existing physical reservation authority.

This module never routes an order, calls a provider, changes on-hand, or posts a
journal. Shipping eligibility stays with fulfillment. Historical adoption is an
explicitly reviewed operation, not a side effect of source synchronization.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any

from fastapi import HTTPException

from operational_atomic import operational_owner
from product_inventory_rules import (
    choose_inventory_rows, order_item_specifications,
)


MAX_LOCATIONS = 20000
MAX_RESERVATIONS = 50000
MAX_LINES = 1000


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(409, detail={"code": "inventory_quantity_invalid"})


def _intake_status(values: list[Any], *, cancelled: bool = False) -> str:
    values = [_text(value).casefold().replace("-", "_").replace(" ", "_") for value in values]
    if cancelled or set(values) & {"cancel", "cancelled", "canceled", "refunded", "ملغي", "ملغى", "مسترجع"}:
        return "cancelled"
    # A stale display label cannot turn a known cart/payment/progress state
    # into its first review entry. Unknown custom slugs may retain an explicit
    # review parent/native name, as supported by the canonical source mapper.
    if values and values[0] in {
        "pending_payment", "awaiting_payment", "payment_pending", "unpaid", "abandoned", "cart", "draft",
        "processing", "in_progress", "reviewed", "completed", "delivered", "shipped", "delivering",
        "بانتظار_الدفع", "بإنتظار_الدفع", "قيد_التنفيذ", "جاري_التنفيذ",
        "تمت_المراجعة", "تم_المراجعة", "تم_التنفيذ", "تم_التوصيل", "تم_الشحن",
    }:
        return "outside_intake"
    if set(values) & {"under_review", "pending_review", "waiting_review", "review_pending",
                 "بانتظار_المراجعة", "بإنتظار_المراجعة", "انتظار_المراجعة"}:
        return "pending_review"
    return "outside_intake"


def source_intake_status(raw: dict) -> str:
    """Recognize the authoritative receipt before a later status coalesces it."""
    status = raw.get("status")
    native = (status.get("name") or status.get("customized")) if isinstance(status, dict) else status
    primary = (status.get("slug") if isinstance(status, dict) else None) or raw.get("status_slug") or native
    return _intake_status([primary, native],
        cancelled=bool(raw.get("cancelled_at") or raw.get("refunded_at")))


def intake_status(order: Any) -> str:
    """Reserve pending-review orders regardless of payment/address readiness.

    Unpaid carts and pending-payment orders outside review do not gain a hold.
    A refund releases a remaining hold; it never proves returned physical stock.
    """
    return _intake_status([getattr(order, k, None) for k in ("status", "status_native")],
        cancelled=bool(getattr(order, "cancelled_at", None) or getattr(order, "refunded_at", None)))


def validate_source_items(order: Any, raw: dict) -> dict:
    """Display fallbacks never authorize a physical quantity or line identity."""
    raw_items = raw.get("items")
    if not isinstance(raw_items, list):
        raw_items = []
    indexed: dict[str, list[dict]] = {}
    uncertain = len(raw_items) != len(order.items)
    for source in raw_items:
        if not isinstance(source, dict):
            uncertain = True
            continue
        key = _text(source.get("id") or source.get("item_id") or source.get("order_item_id"))
        if not key:
            uncertain = True
        else:
            indexed.setdefault(key, []).append(source)
    errors = {}
    for item in order.items:
        key = _text(getattr(item, "source_item_id", None))
        matches = indexed.get(key) or []
        if not key or len(matches) != 1 or ":generated:" in _text(item.order_item_id):
            errors[item.order_item_id] = "inventory_source_line_identity_required"
            uncertain = True
            continue
        value = matches[0].get("quantity")
        try:
            if value is None or isinstance(value, bool):
                raise ValueError
            quantity = _number(value)
            if quantity <= 0 or quantity != _number(item.quantity):
                raise ValueError
        except (ValueError, HTTPException):
            errors[item.order_item_id] = "inventory_source_quantity_required"
    return {"source_line_errors": errors, "source_identity_uncertain": uncertain}


def _source_line(item: Any) -> dict:
    return {"order_item_id": item.order_item_id, "quantity": item.quantity,
        "salla_product_id": _text(getattr(item, "parent_product_id", None) or getattr(item, "product_id", None)) or None,
        "variant_id": _text(getattr(item, "variant_id", None)) or None,
        "order_specifications": order_item_specifications(item)}


def select_line_stock(item: Any, product: dict, rows: list[dict], *,
                      issued_quantity: Any = 0, preparation_required: bool = False) -> dict:
    """Allocate the available delta using exact product/variant/options identity.

    The shared planning pool is depleted per line. A shortage is explicit and
    does not undo another valid line or pretend the missing units exist.
    """
    quantity, issued = _number(item.quantity), _number(issued_quantity)
    requested = max(Decimal(0), quantity - issued)
    ids = {_text(product.get(k)) for k in ("salla_product_id", "mezan_product_id")} - {""}
    variant = _text(getattr(item, "variant_id", None))
    compatible = [r for r in rows if ids.intersection(r.get("partial_product_ids") or ())
                  and (not variant or _text(r.get("salla_variant_id")) == variant)
                  and not r.get("supplier_service_ids")]
    specifications = order_item_specifications(item)
    if requested and not variant and not specifications and any(r.get("salla_variant_id") for r in compatible):
        raise HTTPException(409, detail={"code": "inventory_variant_identity_required"})
    if requested and not variant and not specifications and getattr(item, "options_raw", None):
        raise HTTPException(409, detail={"code": "inventory_option_identity_unresolved"})
    # The first selection reports the compatible quantity without consuming
    # anything if the whole request cannot be covered. Retry only that amount.
    selected = choose_inventory_rows(rows=compatible, identifiers=ids,
        quantity=float(requested), order_specifications=specifications,
        preparation_required=preparation_required) if requested else {
            "available": False, "available_quantity": 0, "allocations": [],
            "warehouse_ids": [], "configuration_keys": [], "match_type": None}
    if requested and not selected["available"] and selected["available_quantity"] > 0:
        selected = choose_inventory_rows(rows=compatible, identifiers=ids,
            quantity=min(float(requested), float(selected["available_quantity"])),
            order_specifications=specifications, preparation_required=preparation_required)
    allocations = selected["allocations"]
    covered = sum((_number(a["quantity"]) for a in allocations), Decimal(0))
    identity = {"product_id": product.get("mezan_product_id"),
                "salla_product_id": product.get("salla_product_id"), "variant_id": variant or None,
                "specifications": specifications}
    return {
        "order_item_id": item.order_item_id, "quantity": float(quantity),
        "salla_product_id": product.get("salla_product_id"),
        "mezan_product_id": product.get("mezan_product_id"), "sku": getattr(item, "sku", None),
        "variant_id": variant or None, "source_identity": identity,
        "inventory_identity_hash": hashlib.sha256(json.dumps(identity, sort_keys=True,
            ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
        "requires_branch_inventory": True, "inventory_available": bool(covered),
        "inventory_allocations": allocations, "stock_quantity": float(covered),
        "issued_quantity": float(issued), "shortage_quantity": float(max(Decimal(0), requested-covered)),
        "warehouse_ids": selected["warehouse_ids"],
        "inventory_configuration_keys": selected["configuration_keys"],
        "inventory_match_type": selected["match_type"], "order_specifications": specifications,
        **({"inventory_exception": "source_quantity_below_issued"} if issued > quantity else {}),
    }


async def plan_order_inventory(db: Any, *, user_id: str, order: Any,
                               bundle_line_ids: set[str] | None = None) -> dict:
    from fulfillment_v2_routes import (
        INVENTORY_RESERVATIONS, INVENTORY_LOCATION_ELIGIBILITY_FIELDS,
        _apply_inventory_reservations, _inventory_rows, _load_inventory_evidence,
    )
    from product_fulfillment_rules import PRODUCT_OPERATION_PROFILES, INVENTORY_POLICY_BRANCH_STOCK
    from product_v2_routes import PRODUCTS
    from warehouse_location_routes import LOCATIONS
    from bundle_fulfillment_v2 import routing_lines

    if len(order.items) > MAX_LINES:
        raise HTTPException(409, detail={"code": "inventory_order_scope_reconciliation_required"})
    canonical = await db.unified_orders.find_one({"user_id": user_id, "order_number": _text(order.order_number)}) or {}
    source_validation = validate_source_items(order, (canonical.get("raw_by_source") or {}).get("salla_direct") or {})
    product_ids = {_text(getattr(i, "parent_product_id", None) or getattr(i, "product_id", None))
                   for i in order.items} - {""}
    products = await db[PRODUCTS].find({"user_id": user_id,
        "salla_product_id": {"$in": sorted(product_ids)}}, {"_id": 0}).to_list(MAX_LINES*2+1)
    profiles = await db[PRODUCT_OPERATION_PROFILES].find({"user_id": user_id,
        "salla_product_id": {"$in": sorted(product_ids)}}, {"_id": 0}).to_list(MAX_LINES*2+1)
    counts = Counter(_text(p.get("salla_product_id")) for p in products)
    product_map = {_text(p.get("salla_product_id")): p for p in products}
    profile_map = {_text(p.get("salla_product_id")): p for p in profiles}
    locations = await db[LOCATIONS].find({"user_id": user_id, "state": {"$ne": "disabled"},
        "occupancy": {"$ne": None}, "cabinet_archive": {"$exists": False}},
        {"_id": 0, "id": 1, "code": 1, "warehouse_id": 1, "state": 1,
         "occupancy": 1, **INVENTORY_LOCATION_ELIGIBILITY_FIELDS}).to_list(MAX_LOCATIONS+1)
    holds = await db[INVENTORY_RESERVATIONS].find({"user_id": user_id,
        "$or": [{"status": "active"}, {"order_number": _text(order.order_number)}]},
        {"_id": 0}).to_list(MAX_RESERVATIONS+1)
    if len(locations) > MAX_LOCATIONS or len(holds) > MAX_RESERVATIONS:
        raise HTTPException(409, detail={"code": "inventory_scope_reconciliation_required"})
    rows = _inventory_rows(locations, await _load_inventory_evidence(db, user_id, locations))
    _apply_inventory_reservations(rows, holds, current_order_number=_text(order.order_number))
    own_holds = {h["line_key"]: h for h in holds if h.get("order_number") == _text(order.order_number)}
    bundle_ids = set(bundle_line_ids or ()) | set(await routing_lines(db, user_id, order))
    line_counts = Counter(_text(i.order_item_id) for i in order.items)
    lines, exceptions = [], []
    for item in order.items:
        key = _text(item.order_item_id)
        source_error = source_validation["source_line_errors"].get(key)
        if source_error:
            lines.append({**_source_line(item), "order_item_id": "" if source_error == "inventory_source_line_identity_required" else key,
                          "quantity": item.quantity, "inventory_exception": source_error})
            exceptions.append({"line_key": None if source_error == "inventory_source_line_identity_required" else key,
                               "code": source_error})
            continue
        if key in bundle_ids:
            # The offer is not an additional unit; native component units own
            # its frozen leaf/option quantities and the shared physical pool.
            lines.append({**_source_line(item),
                          "requires_branch_inventory": False, "bundle": True})
            continue
        pid = _text(getattr(item, "parent_product_id", None) or item.product_id)
        product = product_map.get(pid) or {}
        error = None
        if not key or line_counts[key] != 1:
            error = "inventory_line_identity_ambiguous"
        elif counts[pid] != 1 or not product.get("mezan_product_id"):
            error = "inventory_product_identity_unresolved"
        elif any(product.get(k) for k in ("deleted", "archived", "deleted_at", "is_deleted", "is_archived")):
            error = "inventory_product_inactive"
        if error:
            lines.append({**_source_line(item), "inventory_exception": error})
            exceptions.append({"line_key": key, "code": error})
            continue
        ids = {pid, _text(product.get("mezan_product_id"))} - {""}
        physical = any(ids.intersection(r.get("partial_product_ids") or ()) for r in rows)
        # A depleted lot still declares a stocked product. It must become a
        # visible shortage, never an unlimited/nonstock line at zero on-hand.
        declared_physical = any(ids.intersection({_text(stock.get("product_id")),
            _text(stock.get("mezan_product_id")), _text(stock.get("salla_product_id"))} - {""})
            for location in locations for stock in (location.get("occupancy") or {}).get("items") or []
            if not stock.get("resource_id") and stock.get("item_type") != "stock_component")
        profile = profile_map.get(pid) or {}
        tracked = physical or declared_physical or profile.get("inventory_policy") == INVENTORY_POLICY_BRANCH_STOCK or key in own_holds
        if not tracked:
            # Cost-only services/gift/packaging and supplier-only lines have no
            # physical commitment until their inventory is explicitly enabled.
            lines.append({**_source_line(item),
                          "requires_branch_inventory": False, "nonstock": True})
            continue
        hold = own_holds.get(key) or {}
        issued = hold.get("issued_quantity", hold.get("quantity", 0) if hold.get("status") == "consumed" else 0)
        try:
            line = select_line_stock(item, product, rows, issued_quantity=issued,
                preparation_required=profile.get("fulfillment_type") == "requires_preparation")
        except HTTPException as exc:
            error = exc.detail.get("code", "inventory_line_invalid") if isinstance(exc.detail, dict) else "inventory_line_invalid"
            line = {**_source_line(item), "inventory_exception": error}
            exceptions.append({"line_key": key, "code": error})
        lines.append(line)
    if source_validation["source_identity_uncertain"] and not any(not row.get("order_item_id") for row in lines):
        lines.append({"order_item_id": "", "quantity": 1, "inventory_exception": "inventory_source_line_identity_required"})
    return {"lines": lines, "exceptions": exceptions, "bundle_line_ids": sorted(bundle_ids), **source_validation}


def _created(value: Any) -> datetime:
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise HTTPException(409, detail={"code": "inventory_intake_cutoff_required"})


async def owns_order_inventory(db: Any, *, user_id: str, order_number: str) -> bool:
    """Select one writer per order; prospective activation cannot adopt history."""
    query = {"user_id": user_id, "order_number": order_number}
    if await db.mezan_inventory_reservations_v2.find_one({**query, "lifecycle_version": 1}, {"_id": 1}):
        return True
    decision = await db.mezan_fulfillment_decisions_v2.find_one(query, {"inventory_source_fence": 1}) or {}
    if decision.get("inventory_source_fence"):
        return True
    source = await db.unified_orders.find_one(query) or {}
    if (source.get("inventory_order_intake") or {}).get("version") != 1:
        return False
    settings = await db.settings.find_one({"user_id": user_id}) or {}
    cutoff = (settings.get("g47_inventory") or {}).get("pending_review_reservations_starts_at")
    if not cutoff:
        return True  # Explicit new intent fails closed on missing activation proof.
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    # The root order_date is a display day from the real Salla producer, not
    # the original creation instant. Use the same source timezone parser as
    # the canonical DTO so a pre-cutoff legacy order keeps its original writer.
    from order_engine.mapper import _parse_datetime
    created = _parse_datetime(raw.get("date") or raw.get("created_at") or raw.get("order_date"))
    try:
        return _created(created) >= _created(cutoff)
    except HTTPException:
        return True  # Unknown creation identity must not fall into the old writer.


async def reconcile_order_inventory(db: Any, *, user_id: str, order_number: str,
                                    source_revision: int, source_updated_at: str | None = None) -> dict:
    from inventory_order_intake import enabled
    if not enabled():
        return {"status": "disabled", "reservation_ids": []}

    async def reconcile(scoped):
        from inventory_reservation_lifecycle import reconcile_inventory_reservations
        from inventory_write_gate import writes_paused
        from order_engine.repository import MongoOrderRepository
        from order_engine.service import get_order
        query = {"user_id": user_id, "order_number": order_number}
        source = await scoped.unified_orders.find_one(query) or {}
        watermark = source.get("g47_salla_snapshot") or {}
        if source_revision != watermark.get("revision"):
            return {"status": "stale_ignored", "stale_event": True, "reservation_ids": []}
        if watermark.get("requires_authoritative_refresh"):
            raise HTTPException(409, detail={"code": "inventory_authoritative_refresh_required"})
        if writes_paused(await scoped.mz2_atomic_owners.find_one({"_id": user_id})):
            raise HTTPException(423, detail={"code": "physical_inventory_writes_paused"})
        order = await get_order(MongoOrderRepository(scoped), user_id=user_id, order_number=order_number)
        status = intake_status(order)
        previous = await scoped.mezan_fulfillment_decisions_v2.find_one(query) or {}
        fence = previous.get("inventory_source_fence") or {}
        if status == "outside_intake" and not fence:
            # A pending-review receipt can be superseded by a processing/status
            # refresh before the worker starts. Keep the eligibility event,
            # while planning quantities/options exclusively from this revision.
            entry = (source.get("inventory_order_intake") or {}).get("pending_review_entry") or {}
            entered = entry.get("source_revision") if isinstance(entry, dict) else None
            if type(entered) is not int or not 1 <= entered <= source_revision:
                return {"status": "outside_intake", "state": "outside_intake", "reservation_ids": []}
        if status != "cancelled" and not fence:
            settings = await scoped.settings.find_one({"user_id": user_id}) or {}
            # This release needs its own approved activation boundary. Reusing
            # an older recipe cutover would silently adopt unreviewed backlog.
            cutoff = (settings.get("g47_inventory") or {}).get("pending_review_reservations_starts_at")
            if _created(order.created_at) < _created(cutoff):
                raise HTTPException(409, detail={"code": "inventory_historical_order_requires_review"})
        if status == "cancelled":
            from inventory_component_intake import release_pending_components
            components = await release_pending_components(scoped, user_id=user_id,
                order_number=order_number, source_revision=source_revision)
            result = await reconcile_inventory_reservations(scoped, user_id=user_id,
                order_number=order_number, source_revision=source_revision, source_updated_at=source_updated_at,
                lines=[], cancelled=True)
        else:
            from inventory_component_intake import reserve_pending_components
            plan = await plan_order_inventory(scoped, user_id=user_id, order=order)
            components = await reserve_pending_components(scoped, user_id=user_id, order=order,
                source_revision=source_revision, source_updated_at=source_updated_at, decision=plan)
            # Native bundle/product leaves and standalone orders share the same
            # pool. Re-read it after components have committed their holds.
            plan = await plan_order_inventory(scoped, user_id=user_id, order=order,
                bundle_line_ids=set(components.get("bundle_line_ids") or ()))
            result = await reconcile_inventory_reservations(scoped, user_id=user_id,
                order_number=order_number, source_revision=source_revision, source_updated_at=source_updated_at,
                lines=plan["lines"])
        result["component_intake"] = components
        result["exceptions"] = [*(result.get("exceptions") or []), *(components.get("exceptions") or [])]
        result["shortages"] = [*(result.get("shortages") or []), *(components.get("shortages") or [])]
        if result["exceptions"] and result.get("status") not in {"cancelled", "released", "stale_ignored"}:
            result["status"] = "exceptions"
        held = len(result.get("reservation_ids") or []) + int(components.get("reservation_count") or 0)
        result.update(reservation_count=held, shortage_count=len(result["shortages"]),
                      exception_count=len(result["exceptions"]), reservation_completed=held > 0)
        if status != "cancelled":
            tracked = [line for line in plan["lines"] if line.get("requires_branch_inventory")]
            fully_issued = bool(tracked) and all(_number(line.get("issued_quantity", 0)) >= _number(line["quantity"])
                                                for line in tracked)
            result["inventory_job_terminal"] = bool(fully_issued and not held and not result["shortages"]
                and not result["exceptions"] and not components.get("reconciliation_required"))
        result["state"] = ("partially_reserved" if held and (result["shortages"] or result["exceptions"])
                           else "reserved" if held else result.get("status", "not_reserved"))
        # The direct-demand fence is also used for stale-event rejection.
        # Persist the combined operational view separately so component-only
        # shortages are durable without changing that demand fingerprint.
        await scoped.mezan_fulfillment_decisions_v2.update_one(query, {"$set": {
            "inventory_commitment_summary": {"state": result["state"], "status": result["status"],
                "source_revision": source_revision, "reservation_count": held,
                "shortages": result["shortages"], "exceptions": result["exceptions"],
                "component_plan_id": components.get("plan_id"),
                "updated_at": datetime.now(timezone.utc).isoformat()}}})
        return result

    return await operational_owner(db, user_id, reconcile)
