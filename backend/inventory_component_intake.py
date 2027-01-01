"""Pending-review holds on the existing component plan and unit authority.

Inventory commitment does not grant review, preparation, supplier or shipping
authority. Frozen bundle definitions and financial selection policies remain
owned by the existing component lifecycle. Invalid siblings are reported per
line, while previously accepted holds are retained for explicit reconciliation.
"""
from __future__ import annotations

from copy import deepcopy
from collections import Counter
from decimal import Decimal
import hashlib
import re
from typing import Any

from fastapi import HTTPException

from operational_atomic import operational_owner
from stock_component_consumption_service import (
    PLANS, UNITS, PRODUCTS, RECEIPTS, _digest, _lines, _recipe, _recipe_shortages,
    _rows, _now, _text, reserve_component_stock, release_component_stock,
)


LIFECYCLES = "mezan_component_order_lifecycle_v1"
_CODE = re.compile(r"[a-z][a-z0-9_]{0,95}\Z")


def _exception(line_id: str | None, exc: HTTPException | str) -> dict:
    code = exc.detail.get("code") if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else exc
    code = code if isinstance(code, str) and _CODE.fullmatch(code) else "component_intake_mapping_required"
    return {"order_line_id": line_id, "code": code}


async def _version(db, owner, number, source_revision):
    identity = hashlib.sha256(f"{owner}:{number}".encode()).hexdigest()
    lifecycle = await db[LIFECYCLES].find_one({"_id": identity}) or {}
    plan = await db[PLANS].find_one({"user_id": owner, "order_id": number}) or {}
    prior_version = plan.get("source_version") or {}
    if prior_version and prior_version.get("kind") != "revision":
        raise HTTPException(409, detail={"code": "component_source_version_kind_conflict"})
    previous = max(int(lifecycle.get("generation") or 0), int(prior_version.get("value") or 0))
    same = ((lifecycle.get("inventory_intake") or {}).get("source_revision") == source_revision
            or lifecycle.get("snapshot_revision") == source_revision)
    return identity, lifecycle, plan, previous if same and previous else previous + 1


async def reserve_pending_components(
    db: Any, *, user_id: str, order: Any, source_revision: int,
    source_updated_at: Any = None, decision: dict | None = None,
) -> dict:
    """Reserve independently of payment/address; callers join the owner tx."""
    owner, number = _text(user_id), _text(order.order_number)
    from fulfillment_v2_routes import (
        legacy_component_cohort, component_source_time, _component_order_lines,
    )
    from bundle_fulfillment_v2 import (
        capture_intake, bundle_option_line, selected_ids, present_options,
        filled_options, option_answers,
    )
    from bundle_catalog_v2 import expand_bundle

    async def reserve(scoped):
        source = await scoped.unified_orders.find_one({"user_id": owner, "order_number": number}) or {}
        watermark = source.get("g47_salla_snapshot") or {}
        if (type(source_revision) is not int or watermark.get("revision") != source_revision
                or watermark.get("requires_authoritative_refresh")):
            raise HTTPException(409, detail={"code": "component_source_event_stale"})
        identity, previous, plan, generation = await _version(scoped, owner, number, source_revision)
        old_lines = {row["order_line_id"]: row for row in plan.get("lines") or []}
        if await legacy_component_cohort(scoped, user_id=owner, order_number=number):
            return {"bundle_line_ids": [], "component_line_ids": [], "blocked_line_ids": [],
                    "exceptions": [_exception(None, "component_historical_order_requires_review")],
                    "shortages": [], "historical": True}
        created = component_source_time(getattr(order, "created_at", None))
        captures = deepcopy(previous.get("bundle_intake_snapshots") or {})
        for key, frozen in (plan.get("bundle_snapshots") or {}).items():
            captures.setdefault(key, deepcopy(frozen))
        reporting = deepcopy(previous.get("reporting_cost_snapshots") or {})
        blocked_bundles = deepcopy(previous.get("bundle_financial_blocked") or {})
        valid, preserved, exceptions, component_ids, bundle_ids = [], [], [], [], []
        # Build one line at a time so an absent source ID cannot reject a valid
        # sibling before its own mapping is inspected.
        item_ids = [_text(getattr(item, "order_item_id", None)) for item in order.items]
        identity_counts = Counter(item_ids)
        source_errors = (decision or {}).get("source_line_errors") or {}
        if not isinstance(source_errors, dict):
            raise HTTPException(409, detail={"code": "component_source_validation_required"})
        uncertain_identity = (any(not key or identity_counts[key] != 1 for key in item_ids)
                              or (decision or {}).get("source_identity_uncertain") is True)
        from types import SimpleNamespace
        for item, line_id in zip(order.items, item_ids):
            source_error = source_errors.get(line_id)
            if ":generated:" in line_id:
                source_error = "inventory_source_line_identity_required"
            if source_error or line_id in source_errors:
                exceptions.append(_exception(line_id or None, source_error))
                if source_error == "inventory_source_line_identity_required":
                    uncertain_identity = True
                if line_id in old_lines:
                    preserved.append(line_id)
                    if line_id in (plan.get("bundle_snapshots") or {}):
                        bundle_ids.append(line_id)
                continue
            if not line_id or identity_counts[line_id] != 1:
                exceptions.append(_exception(line_id or None, "component_order_line_identity_required"))
                if line_id in old_lines:
                    preserved.append(line_id)
                continue
            try:
                line = _component_order_lines(SimpleNamespace(items=[item]), decision or {})[0]
                products = await scoped[PRODUCTS].find({"user_id": owner, "$or": [
                    {key: line["product_id"]} for key in ("id", "mezan_product_id", "salla_product_id")
                ]}).to_list(3)
                if len(products) != 1:
                    raise HTTPException(409, detail={"code": "component_product_mapping_required"})
                # Native manufacturing provenance is the only recipe exemption.
                # Preserve an existing frozen exemption; a source quantity
                # decrease keeps only the matching prefix of proven units.
                receipts, remaining = [], line["quantity"]
                current_identity = _lines([{**line, "prebuilt_receipts": []}])[0]
                frozen_identity = old_lines.get(line_id) or {}
                same_identity = all(current_identity.get(key) == frozen_identity.get(key)
                                    for key in ("product_id", "variant_id", "selected_context"))
                candidates = frozen_identity.get("prebuilt_receipts") if same_identity else None
                if candidates is None:
                    candidates = line.get("prebuilt_receipts") or []
                for candidate in candidates:
                    receipt = await scoped[RECEIPTS].find_one({"user_id": owner, "id": candidate["receipt_id"]}) or {}
                    if receipt.get("source_type") != "stock_preparation_order":
                        continue
                    amount = min(remaining, candidate["quantity"])
                    if amount > 0:
                        receipts.append({"receipt_id": candidate["receipt_id"], "quantity": amount})
                        remaining -= amount
                line["prebuilt_receipts"] = receipts
                current_blocked = {}
                captured = await capture_intake(
                    scoped, owner, [line], captures, reporting_costs=reporting,
                    blocked_intakes=current_blocked, order_created_at=created,
                )
                if line_id in blocked_bundles or current_blocked.get(line_id):
                    raise HTTPException(409, detail={"code": "bundle_component_policy_unresolved"})
                operational = bundle_option_line(line) if captured.get(line_id) else line
                normalized = _lines([operational])[0]
                frozen = captured.get(line_id)
                if frozen:
                    # Validate changed answers against the original definitions,
                    # before any allocation/claim write can affect siblings.
                    expanded = await expand_bundle(
                        scoped, owner, line["product_id"], variant_id=line.get("variant_id"),
                        selected_options=selected_ids(operational), option_answers=option_answers(operational),
                        present_option_ids=present_options(operational), filled_option_ids=filled_options(operational),
                        frozen_definitions=frozen.get("frozen_definitions"),
                    )
                    if not expanded:
                        raise HTTPException(409, detail={"code": "bundle_frozen_definition_missing"})
                    bundle_ids.append(line_id)
                else:
                    _, demands = await _recipe(scoped, owner, normalized,
                        include_demands=normalized["quantity"] > sum(r["quantity"] for r in normalized["prebuilt_receipts"]))
                    if demands:
                        component_ids.append(line_id)
                captures = captured
                valid.append(operational)
            except HTTPException as exc:
                exceptions.append(_exception(line_id, exc))
                if line_id in old_lines:
                    preserved.append(line_id)
                    if line_id in (plan.get("bundle_snapshots") or {}):
                        bundle_ids.append(line_id)
        if uncertain_identity:
            # An unidentified row cannot prove that an old line disappeared.
            # Preserve unmatched commitments while valid siblings still advance.
            identified = {_text(row.get("order_line_id")) for row in valid}
            preserved.extend(key for key in old_lines if key not in identified)
            bundle_ids.extend(key for key in preserved if key in (plan.get("bundle_snapshots") or {}))
        if not valid and not preserved and not plan:
            return {"bundle_line_ids": bundle_ids, "component_line_ids": component_ids,
                    "blocked_line_ids": [r["order_line_id"] for r in exceptions if r["order_line_id"]],
                    "exceptions": exceptions, "shortages": []}
        if plan:
            desired = _lines(valid)
            desired.extend(old_lines[key] for key in sorted(set(preserved)))
            desired.sort(key=lambda row: row["order_line_id"])
            fingerprint = _digest({"lines": desired, "warehouse_ids": plan.get("warehouse_ids") or []})
            if fingerprint != plan.get("input_hash"):
                # A repaired mapping can validate an originally blocked line
                # without another provider event. Advance the operational plan
                # generation only when its verified inputs actually changed.
                generation = max(generation, int(previous.get("generation") or 0) + 1,
                                 int((plan.get("source_version") or {}).get("value") or 0) + 1)
        # This marker carries only inventory acceptance. It cannot make the
        # existing execution ticket accepted or clear component_pending.
        await scoped[LIFECYCLES].update_one({"_id": identity}, {"$set": {
            "user_id": owner, "order_number": number, "generation": generation,
            "bundle_intake_snapshots": captures, "reporting_cost_snapshots": reporting,
            "inventory_intake": {"source_revision": source_revision, "updated_at": _now()},
        }}, upsert=True)
        result = await reserve_component_stock(
            scoped, merchant_id=owner, order_id=number, lines=valid,
            source_version=generation, source_created_at=created,
            warehouse_ids=plan.get("warehouse_ids") if plan else None,
            inventory_only=True, preserve_line_ids=sorted(set(preserved)),
        )
        keep_acceptance = (previous.get("accepted") is True and previous.get("snapshot_revision") == source_revision
                           and result.get("duplicate") is True and not exceptions and not uncertain_identity)
        patch = {"plan_id": result["plan_id"], "updated_at": _now()}
        if not keep_acceptance:
            patch.update(state="inventory_reserved_awaiting_review", accepted=False, retry_required=True,
                         error_code="component_review_acceptance_required")
        await scoped[LIFECYCLES].update_one({"_id": identity, "generation": generation}, {"$set": patch})
        units = await _rows(scoped[UNITS], {"user_id": owner, "plan_id": result["plan_id"], "state": "reserved"})
        shortages = []
        for unit in units:
            for shortage in _recipe_shortages(unit):
                shortages.append({"order_line_id": unit["order_line_id"], "unit_index": unit["unit_index"],
                                  "component_id": shortage["resource_id"], "missing_quantity": shortage["missing_quantity"],
                                  "code": "component_inventory_shortage"})
            for leaf in unit.get("bundle_leaves") or []:
                missing = Decimal(str(leaf["quantity"])) - Decimal(str(leaf.get("reserved_quantity") or "0"))
                if leaf.get("cost_only") or leaf.get("state") in {"ready", "consumed"} or missing <= 0:
                    continue
                shortages.append({"order_line_id": unit["order_line_id"], "unit_index": unit["unit_index"],
                                  "component_id": leaf["leaf_id"], "missing_quantity": str(missing),
                                  "code": "bundle_components_incomplete"})
        return {"bundle_line_ids": sorted(set(bundle_ids)), "component_line_ids": sorted(set(component_ids)),
                "blocked_line_ids": sorted({r["order_line_id"] for r in exceptions if r["order_line_id"]}),
                "exceptions": exceptions, "shortages": shortages, "plan_id": result["plan_id"],
                "reservation_count": sum(len(row.get("allocations") or []) for row in units)}

    return await operational_owner(db, owner, reserve)


async def release_pending_components(db: Any, *, user_id: str, order_number: str, source_revision: int) -> dict:
    """Cancellation releases only unconsumed native unit holds, never stock."""
    owner, number = _text(user_id), _text(order_number)

    async def release(scoped):
        source = await scoped.unified_orders.find_one({"user_id": owner, "order_number": number}) or {}
        watermark = source.get("g47_salla_snapshot") or {}
        if watermark.get("revision") != source_revision or not watermark.get("cancelled"):
            raise HTTPException(409, detail={"code": "component_source_event_stale"})
        identity, _, plan, generation = await _version(scoped, owner, number, source_revision)
        if not plan:
            return {"released": True, "reservation_count": 0}
        result = await release_component_stock(scoped, merchant_id=owner, order_id=number, source_version=generation)
        needs_reconciliation = bool(result.get("reconciliation_required"))
        await scoped[LIFECYCLES].update_one({"_id": identity}, {"$set": {
            "user_id": owner, "order_number": number, "generation": generation,
            "inventory_intake": {"source_revision": source_revision, "updated_at": _now()},
            "accepted": False, "state": "cancelled", "cancelled": True,
            "retry_required": needs_reconciliation,
            "error_code": "component_issued_cancellation_requires_reconciliation" if needs_reconciliation else None,
        }}, upsert=True)
        return {"released": True, "reconciliation_required": needs_reconciliation}

    return await operational_owner(db, owner, release)
