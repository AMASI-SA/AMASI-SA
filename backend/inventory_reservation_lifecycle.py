"""Version-fenced product holds in Mezan's existing operational inventory.

The stock balance remains warehouse_locations.  This module only amends the
existing order/line reservations and appends evidence to the existing movement
history, under the same owner transaction used by receipts and component plans.
It never calls a provider or writes a financial journal.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from typing import Any

from fastapi import HTTPException

from inventory_write_gate import writes_paused
from operational_atomic import operational_owner
from stock_component_consumption_service import quantity_decimal, _stored

RESERVATIONS = "mezan_inventory_reservations_v2"
DECISIONS = "mezan_fulfillment_decisions_v2"
EVENTS = "warehouse_location_events"
LOCATIONS = "warehouse_locations"
MAX_ROWS = 50000
MAX_LINES = 10000
VERSION = 1


def _text(value: Any) -> str:
    return str(value or "").strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


def _fail(code: str, **details: Any) -> None:
    raise HTTPException(409, detail={"code": code, **details})


def _number(value: Any, *, positive: bool = False) -> Decimal:
    return quantity_decimal(value, positive=positive)


async def _rows(collection: Any, query: dict, limit: int = MAX_ROWS) -> list[dict]:
    rows = await collection.find(query).to_list(length=limit + 1)
    if len(rows) > limit:
        _fail("inventory_reservation_scope_reconciliation_required")
    return rows


def _line_key(line: dict) -> str:
    return _text(line.get("order_item_id") or line.get("inventory_reservation_key")
                 or line.get("order_line_id") or line.get("line_key"))


def _line_identity(line: dict) -> dict:
    return {"product_id": _text(line.get("salla_product_id") or line.get("product_id")),
            "mezan_product_id": _text(line.get("mezan_product_id")),
            "variant_id": _text(line.get("salla_variant_id") or line.get("variant_id")),
            "sku": _text(line.get("sku")),
            "source_identity": deepcopy(line.get("source_identity") or {
                "specifications": line.get("order_specifications") or {}}),
            "configuration_keys": sorted(line.get("inventory_configuration_keys")
                                         or line.get("configuration_keys") or [])}


def _input_hash(lines: list[dict], cancelled: bool) -> str:
    # Physical allocations may improve on a retry as stock is received.  They
    # are not the canonical demand identity and do not create a new source rev.
    return _hash({"cancelled": cancelled, "lines": [{
        "line_key": _line_key(line), "quantity": str(line.get("quantity")),
        "product_id": _text(line.get("salla_product_id") or line.get("product_id")),
        "variant_id": _text(line.get("salla_variant_id") or line.get("variant_id")),
        "specifications": line.get("order_specifications") or {},
    } for line in lines]})


def _source_time(value: Any) -> str | None:
    if value is None:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("timezone required")
        return stamp.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        _fail("inventory_source_version_required")


def issued_history(hold: dict) -> dict:
    """Read compatibility view for immutable issues, including partial handoff.

    Allocation indices append monotonically.  Existing return issue IDs based
    on reservation Mongo identity + allocation index therefore never change.
    """
    if hold.get("lifecycle_version") != VERSION:
        return hold
    parts = deepcopy(hold.get("issued_allocations") or [])
    if not parts:
        return {**hold, "allocations": [], "quantity": 0}
    return {**hold, "allocations": parts, "quantity": _stored(sum(
        (_number(part["quantity"]) for part in parts), Decimal(0))),
        "status": "consumed", "consumed_at": parts[-1].get("consumed_at"),
        "consumed_batch_id": parts[-1].get("consumed_batch_id")}


def _active(hold: dict) -> list[dict]:
    return deepcopy(hold.get("allocations") or []) if hold.get("status") == "active" else []


def _issued(hold: dict) -> list[dict]:
    if hold.get("lifecycle_version") == VERSION:
        return deepcopy(hold.get("issued_allocations") or [])
    if hold.get("status") != "consumed":
        return []
    return [{**deepcopy(part), "consumed_at": hold.get("consumed_at"),
             "consumed_batch_id": hold.get("consumed_batch_id"),
             "consumed_by": hold.get("consumed_by")} for part in hold.get("allocations") or []]


def _issue_hash_value(value: Any) -> Any:
    if isinstance(value, datetime):
        # Mongo's default datetime view is naive UTC. Normalize this trusted
        # persisted value identically to a timezone-aware read of the same BSON.
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {key: _issue_hash_value(part) for key, part in value.items()}
    if isinstance(value, list):
        return [_issue_hash_value(part) for part in value]
    return value


def legacy_issue_allocations_hash(parts: list[dict]) -> str:
    """Hash an original legacy issue prefix without numeric/BSON ambiguity.

    The allocation order is significant: existing return issue identities use
    the reservation Mongo identity plus this immutable allocation index.
    """
    if (not isinstance(parts, list) or not parts or len(parts) > MAX_LINES
            or any(not isinstance(part, dict) for part in parts)):
        _fail("inventory_legacy_issue_origin_invalid")
    normalized = _issue_hash_value(deepcopy(parts))
    for part in normalized:
        part["quantity"] = format(_number(part.get("quantity"), positive=True).normalize(), "f")
    return _hash(normalized)


def _legacy_issue_origin(hold: dict, issues: list[dict]) -> dict | None:
    if hold.get("lifecycle_version") == VERSION or hold.get("status") != "consumed" or not issues:
        return None
    if "legacy_issue_origin" in hold:
        _fail("inventory_legacy_issue_origin_conflict")
    reservation_id, mongo_id = _text(hold.get("id")), hold.get("_id")
    if not reservation_id or mongo_id is None:
        _fail("inventory_legacy_issue_origin_identity_required")
    revision = hold.get("source_revision")
    if revision is not None and (type(revision) is not int or revision < 0):
        _fail("inventory_legacy_issue_origin_context_invalid")
    context = {}
    for key in ("consumed_at", "consumed_batch_id", "consumed_by", "source_updated_at"):
        value = _issue_hash_value(hold.get(key))
        if value is not None and not isinstance(value, str):
            _fail("inventory_legacy_issue_origin_context_invalid")
        context[key] = value or None
    return {"version": 1, "allocation_start": 0, "allocation_count": len(issues),
        "allocations_hash": legacy_issue_allocations_hash(issues),
        "reservation_id": reservation_id, "reservation_mongo_id": str(mongo_id),
        "source_revision": revision, **context}


def _sum(parts: list[dict]) -> Decimal:
    return sum((_number(part["quantity"], positive=True) for part in parts), Decimal(0))


async def _control(db: Any, owner: str) -> None:
    state = await db["mz2_atomic_owners"].find_one({"_id": owner})
    if writes_paused(state):
        raise HTTPException(423, "physical_inventory_writes_paused")


async def _event(db: Any, *, owner: str, number: str, hold: dict,
                 kind: str, before: list[dict], after: list[dict],
                 actor_id: str, source_revision: int | None = None,
                 reason: str = "", batch_id: str | None = None) -> None:
    identity = _hash([owner, number, hold["id"], kind, source_revision,
                      batch_id, before, after])
    event_id = "inventory-lifecycle:" + identity
    existing = await db[EVENTS].find_one({"user_id": owner, "id": event_id})
    if existing:
        return
    await db[EVENTS].insert_one({"_id": event_id, "id": event_id, "user_id": owner,
        "event_type": kind, "status": "committed", "order_number": number,
        "order_item_id": hold["line_key"], "reservation_id": hold["id"],
        "source_revision": source_revision, "batch_id": batch_id,
        "before_allocations": deepcopy(before), "allocations": deepcopy(after),
        "quantity_before": _stored(_sum(before)), "quantity_after": _stored(_sum(after)),
        "physical_quantity_delta": _stored(-_sum(after)) if kind == "inventory_issue" else 0,
        "financial_effect": "none", "inventory_authority": "mezan_operational_inventory_v2",
        "recorded_by": actor_id, "reason": reason, "occurred_at": _now()})


async def _save_hold(db: Any, selector: dict, existing: dict, patch: dict) -> dict:
    row = {**existing, **selector, **patch}
    await db[RESERVATIONS].update_one(selector, {"$set": {**selector, **patch},
        "$setOnInsert": {"created_at": _now()}}, upsert=True)
    return row


def _status(active: list[dict], issued: list[dict]) -> str:
    return "active" if active else "consumed" if issued else "released"


def _result(fence: dict, *, stale: bool = False) -> dict:
    return {"reservation_ids": fence.get("reservation_ids") or [],
            "status": fence.get("status", "not_reserved"),
            "shortages": fence.get("shortages") or [],
            "exceptions": fence.get("exceptions") or [], "stale_event": stale,
            "source_revision": fence.get("source_revision")}


async def reconcile_inventory_reservations(
    db: Any, *, user_id: str, order_number: str, source_revision: int,
    lines: list[dict], cancelled: bool = False, actor_id: str = "system",
    reason: str = "canonical_intake", source_updated_at: Any = None,
) -> dict:
    """Reconcile independent validated line allocations without changing stock.

    An unresolved mapped line explicitly carries inventory_exception (or
    reservation_exception); its valid prior hold remains intact.  Omitted lines
    are removed only when all incoming line identities are unambiguous.
    """
    if (not _text(user_id) or not _text(order_number) or type(source_revision) is not int
            or source_revision < 0 or not isinstance(lines, list) or len(lines) > MAX_LINES
            or any(not isinstance(line, dict) for line in lines) or type(cancelled) is not bool):
        _fail("inventory_source_identity_required")
    owner, number = _text(user_id), _text(order_number)
    source_updated_at = _source_time(source_updated_at)
    fingerprint = _input_hash(lines, cancelled)

    async def reconcile(scoped):
        selector = {"user_id": owner, "order_number": number}
        decision = await scoped[DECISIONS].find_one(selector) or {}
        previous = decision.get("inventory_source_fence") or {}
        canonical = await scoped["unified_orders"].find_one(selector) or {}
        watermark = canonical.get("g47_salla_snapshot") or {}
        if (("revision" in watermark and watermark["revision"] != source_revision)
                or source_revision < previous.get("source_revision", -1)
                or (source_updated_at and watermark.get("source_updated_at")
                    and source_updated_at != _source_time(watermark["source_updated_at"]))
                or (previous.get("source_updated_at") and (not source_updated_at
                    or source_updated_at < _source_time(previous["source_updated_at"])))):
            return _result(previous, stale=True)
        if watermark.get("requires_authoritative_refresh"):
            return {**_result(previous), "status": "blocked", "exceptions": [
                {"line_key": None, "code": "inventory_authoritative_refresh_required"}]}
        if (previous.get("source_revision") == source_revision
                and previous.get("input_hash") != fingerprint):
            return {**_result(previous), "status": "blocked", "exceptions": [
                {"line_key": None, "code": "inventory_source_revision_conflict"}]}
        await _control(scoped, owner)
        existing = await _rows(scoped[RESERVATIONS], selector)
        by_key = {row["line_key"]: row for row in existing}
        if len(by_key) != len(existing):
            _fail("inventory_reservation_identity_ambiguous")
        keys = [_line_key(line) for line in lines]
        ambiguous = not all(keys) or len(keys) != len(set(keys))
        exceptions, shortages, reservation_ids, touched = [], [], [], set()
        if ambiguous:
            exceptions.append({"line_key": None, "code": "inventory_order_line_identity_ambiguous"})
        incoming = {key for key in keys if key and keys.count(key) == 1}
        removed = {row["line_key"] for row in existing if row.get("status") == "active"
                   and row["line_key"] not in incoming} if not ambiguous else set()
        candidates = {key for line, key in zip(lines, keys) if key in incoming
                      and not (line.get("inventory_exception") or line.get("reservation_exception"))}
        prepared = {}
        errors = {}
        # Prove every replacement first.  Only proved replacements and genuine
        # removals may free their old capacity; an unresolved line keeps its
        # exact hold.  No balance or reservation is changed by this preflight.
        for line in [] if cancelled else lines:
            key = _line_key(line)
            if key not in candidates:
                continue
            old = by_key.get(key) or {}
            if line.get("requires_branch_inventory") is not True and not old:
                continue
            try:
                wanted, issues, issued, identity = _demand(line, old)
                if line.get("requires_branch_inventory") is True:
                    await _validated_allocations(scoped, owner, number, key, line,
                        max(Decimal(0), wanted - issued),
                        ignored_line_keys=candidates | removed, pin=False)
                prepared[key] = (wanted, issues, issued, identity, _legacy_issue_origin(old, issues))
            except HTTPException as exc:
                errors[key] = exc.detail.get("code") if isinstance(exc.detail, dict) else _text(exc.detail)
        ignored = set(prepared) | removed
        for line in [] if cancelled else lines:
            key = _line_key(line)
            if not key or keys.count(key) != 1:
                continue
            touched.add(key)
            old = by_key.get(key) or {}
            error = line.get("inventory_exception") or line.get("reservation_exception") or errors.get(key)
            if error:
                exceptions.append({"line_key": key, "code": error.get("code")
                                   if isinstance(error, dict) else _text(error)})
                if old.get("status") == "active":
                    reservation_ids.append(old["id"])
                continue
            if line.get("requires_branch_inventory") is not True and not old:
                continue
            wanted, issues, issued, identity, legacy_origin = prepared[key]
            # A failure after preflight is a transaction conflict, not a line
            # exclusion: abort all prior replacements so no overlap can commit.
            allocations = (await _validated_allocations(scoped, owner, number, key,
                line, max(Decimal(0), wanted - issued), ignored_line_keys=ignored)
                if line.get("requires_branch_inventory") is True else [])
            held = _sum(allocations)
            row_selector = {**selector, "line_key": key}
            reservation_id = old.get("id") or _hash(["product-hold", owner, number, key])
            patch = {"id": reservation_id, "status": _status(allocations, issues),
                "allocations": allocations if allocations else issues,
                "quantity": _stored(held if allocations else issued),
                "requested_quantity": _stored(wanted), "reserved_quantity": _stored(held),
                "issued_quantity": _stored(issued), "issued_allocations": issues,
                "demand_identity": identity, "lifecycle_version": VERSION,
                "source_revision": source_revision, "source_updated_at": source_updated_at,
                "product_id": identity["product_id"], "mezan_product_id": identity["mezan_product_id"],
                "variant_id": identity["variant_id"], "sku": identity["sku"],
                "warehouse_ids": sorted({part["warehouse_id"] for part in allocations}),
                "configuration_keys": identity["configuration_keys"], "updated_at": _now()}
            if issues:
                patch.update(consumed_at=issues[-1].get("consumed_at"),
                             consumed_batch_id=issues[-1].get("consumed_batch_id"))
            if legacy_origin is not None:
                patch["legacy_issue_origin"] = legacy_origin
            old_parts = _active(old)
            changed = old_parts != allocations or old.get("requested_quantity") != patch["requested_quantity"]
            row = await _save_hold(scoped, row_selector, old, patch)
            # Subsequent siblings count this newly saved hold, while ignoring
            # only old capacity which is still scheduled for replacement.
            ignored.discard(key)
            if allocations:
                reservation_ids.append(reservation_id)
            if line.get("requires_branch_inventory") is True and wanted > held + issued:
                shortages.append({"line_key": key, "requested_quantity": _stored(wanted),
                    "reserved_quantity": _stored(held), "issued_quantity": _stored(issued),
                    "missing_quantity": _stored(wanted - held - issued)})
            if changed and (legacy_origin is None or old_parts or allocations):
                await _event(scoped, owner=owner, number=number, hold=row,
                    kind="inventory_reservation_amended" if old_parts else "inventory_reserved",
                    before=old_parts, after=allocations, actor_id=actor_id,
                    source_revision=source_revision, reason=reason)
        for old in existing:
            if old.get("status") != "active" or (not cancelled and (ambiguous or old["line_key"] in touched)):
                continue
            issues = _issued(old)
            patch = {"status": _status([], issues), "allocations": issues,
                "quantity": _stored(_sum(issues)), "reserved_quantity": 0,
                "issued_quantity": _stored(_sum(issues)), "issued_allocations": issues,
                "lifecycle_version": VERSION, "source_revision": source_revision,
                "source_updated_at": source_updated_at, "released_at": _now(),
                "release_reason": "order_cancelled" if cancelled else "order_line_removed",
                "updated_at": _now()}
            row = await _save_hold(scoped, {**selector, "line_key": old["line_key"]}, old, patch)
            await _event(scoped, owner=owner, number=number, hold=row,
                kind="inventory_released", before=_active(old), after=[], actor_id=actor_id,
                source_revision=source_revision, reason=patch["release_reason"])
        status = ("cancelled" if cancelled else "partial" if shortages or exceptions
                  else "active" if reservation_ids else "not_reserved")
        fence = {"source_revision": source_revision, "source_updated_at": source_updated_at,
            "input_hash": fingerprint, "cancelled": cancelled, "status": status,
            "reservation_ids": sorted(set(reservation_ids)), "shortages": shortages,
            "exceptions": exceptions, "updated_at": _now()}
        await scoped[DECISIONS].update_one(selector, {"$set": {
            **selector, "inventory_source_fence": fence}}, upsert=True)
        return _result(fence)

    return await operational_owner(db, owner, reconcile)


def _demand(line: dict, old: dict) -> tuple[Decimal, list[dict], Decimal, dict]:
    wanted = _number(line.get("quantity"), positive=True)
    issues = _issued(old)
    issued = _sum(issues)
    identity = _line_identity(line)
    old_identity = old.get("demand_identity") or _line_identity(old)
    if issued and (wanted < issued or any(old_identity.get(field) and
            identity.get(field) != old_identity[field] for field in
            ("product_id", "mezan_product_id", "variant_id")) or (
            (old.get("demand_identity") or {}).get("source_identity")
            and identity["source_identity"] != old["demand_identity"]["source_identity"])):
        _fail("inventory_issued_amendment_requires_reconciliation")
    return wanted, issues, issued, identity


async def _validated_allocations(db: Any, owner: str, number: str, key: str,
                                  line: dict, needed: Decimal, *,
                                  ignored_line_keys: set[str] | None = None,
                                  pin: bool = True) -> list[dict]:
    from fulfillment_v2_routes import (_inventory_rows, _load_inventory_evidence,
                                      _pin_inventory_locations)
    proposed = deepcopy(line.get("inventory_allocations") or [])
    if not proposed or not needed:
        return []
    if (not isinstance(proposed, list) or len(proposed) > MAX_LINES
            or any(not isinstance(part, dict) for part in proposed)):
        _fail("inventory_allocation_identity_ambiguous")
    ids = sorted({_text(part.get("location_id")) for part in proposed})
    if not all(ids):
        _fail("inventory_allocation_identity_required")
    locations = await _rows(db[LOCATIONS], {"user_id": owner, "id": {"$in": ids}}, 20000)
    evidence = await _load_inventory_evidence(db, owner, locations)
    stock = _inventory_rows(locations, evidence,
        allow_supplier_service=line.get("option_preparation_route") == "supplier_file")
    rows_by_key = {}
    for row in stock:
        stock_key = (row["location_id"], row["key"])
        if stock_key in rows_by_key:
            _fail("inventory_allocation_identity_ambiguous")
        rows_by_key[stock_key] = row
    holds = await _rows(db[RESERVATIONS], {"user_id": owner, "status": "active"})
    for hold in holds:
        if hold.get("order_number") == number and (hold.get("line_key") == key
                or hold.get("line_key") in (ignored_line_keys or set())):
            continue
        for part in hold.get("allocations") or []:
            row = rows_by_key.get((part.get("location_id"), part.get("inventory_row_key")))
            if row:
                row["remaining"] = _number(row["remaining"]) - _number(part["quantity"], positive=True)
                if row["remaining"] < 0:
                    _fail("inventory_reservation_exceeds_physical")
    result, remaining = [], needed
    identity = _line_identity(line)
    if not identity["product_id"] or not identity["mezan_product_id"]:
        _fail("inventory_product_identity_required")
    for part in proposed:
        amount = _number(part.get("quantity"), positive=True)
        row = rows_by_key.get((part.get("location_id"), part.get("inventory_row_key")))
        if not row or row["eligibility_reason"]:
            _fail("inventory_ineligible_or_unavailable_reconciliation_required")
        snapshot = row["eligibility_identity"]
        if (identity["mezan_product_id"] and identity["mezan_product_id"] not in {
                _text(snapshot.get("product_id")), _text(snapshot.get("mezan_product_id"))}
                or identity["variant_id"] and identity["variant_id"] != _text(row.get("salla_variant_id"))
                or identity["configuration_keys"] and row.get("configuration_key") not in identity["configuration_keys"]
                or part.get("receipt_id") != row.get("receipt_id")
                or (row.get("supplier_service_ids") or []) != (line.get("supplier_service_ids") or [])):
            _fail("inventory_allocation_identity_mismatch")
        if part.get("eligibility_identity") is not None and part["eligibility_identity"] != snapshot:
            _fail("inventory_allocation_identity_mismatch")
        taken = min(amount, remaining, _number(row["remaining"]))
        if taken > 0:
            result.append({**part, "quantity": _stored(taken),
                "warehouse_id": row["warehouse_id"], "receipt_id": row["receipt_id"],
                "item_index": row["item_index"], "eligibility_identity": deepcopy(snapshot),
                **({"supplier_service_ids": row["supplier_service_ids"]}
                   if row.get("supplier_service_ids") else {})})
            row["remaining"] = _number(row["remaining"]) - taken
            remaining -= taken
    if pin:
        await _pin_inventory_locations(db, owner, locations)
    return result


async def consume_inventory_reservations(
    db: Any, *, user_id: str, order_numbers: list[str], actor_id: str,
    batch_id: str, line_quantities: dict[str, dict[str, Any]] | None = None,
) -> int:
    """Issue selected active units once; replay of the same batch is read-only.

    line_quantities is {order_number: {line_key: quantity}}.  Without it all
    active holds in the supplied orders are issued, preserving existing handoff.
    """
    owner, batch = _text(user_id), _text(batch_id)
    if (not owner or not batch or not isinstance(order_numbers, list) or not order_numbers
            or len(order_numbers) > MAX_LINES):
        _fail("inventory_issue_identity_required")
    numbers = sorted(set(_text(number) for number in order_numbers))
    if not all(numbers):
        _fail("inventory_issue_identity_required")

    async def consume(scoped):
        await _control(scoped, owner)
        rows = await _rows(scoped[RESERVATIONS], {"user_id": owner,
            "order_number": {"$in": numbers}})
        selected, deductions = [], []
        for row in rows:
            number, key = row["order_number"], row["line_key"]
            if line_quantities is not None and key not in line_quantities.get(number, {}):
                continue
            prior = next((operation for operation in row.get("issue_operations") or []
                          if operation.get("batch_id") == batch), None)
            parts = _active(row)
            requested = (_number(line_quantities[number][key], positive=True)
                         if line_quantities is not None else _sum(parts))
            if prior:
                if line_quantities is not None and _number(prior["quantity"]) != requested:
                    _fail("inventory_issue_replay_conflict")
                continue
            if not parts:
                if line_quantities is not None:
                    _fail("inventory_issue_exceeds_reservation")
                continue
            if requested <= 0 or requested > _sum(parts):
                _fail("inventory_issue_exceeds_reservation")
            await _assert_current_source(scoped, owner, row)
            remaining, issued, active = requested, [], []
            for part in parts:
                taken = min(_number(part["quantity"], positive=True), remaining)
                if taken:
                    issued.append({**part, "quantity": _stored(taken), "consumed_at": _now(),
                        "consumed_batch_id": batch, "consumed_by": actor_id})
                    remaining -= taken
                leftover = _number(part["quantity"]) - taken
                if leftover:
                    active.append({**part, "quantity": _stored(leftover)})
            selected.append((row, issued, active, requested))
            deductions.extend(issued)
        if line_quantities is not None:
            found = {(row["order_number"], row["line_key"]) for row in rows}
            wanted = {(number, key) for number, values in line_quantities.items() for key in values}
            if not wanted <= found or not set(line_quantities) <= set(numbers):
                _fail("inventory_issue_reservation_missing")
        await _deduct(scoped, owner, deductions)
        for old, issued, active, requested in selected:
            issues = [*_issued(old), *issued]
            operations = [*(old.get("issue_operations") or []), {"batch_id": batch,
                "quantity": _stored(requested), "allocation_start": len(issues) - len(issued),
                "allocation_count": len(issued), "occurred_at": _now()}]
            if len(operations) > 1000:
                _fail("inventory_issue_history_limit")
            patch = {"status": _status(active, issues),
                "allocations": active if active else issues,
                "quantity": _stored(_sum(active) if active else _sum(issues)),
                "reserved_quantity": _stored(_sum(active)), "issued_quantity": _stored(_sum(issues)),
                "issued_allocations": issues, "issue_operations": operations,
                "lifecycle_version": VERSION, "consumed_at": issues[-1]["consumed_at"],
                "consumed_by": actor_id, "consumed_batch_id": batch, "updated_at": _now()}
            row = await _save_hold(scoped, {"user_id": owner, "order_number": old["order_number"],
                "line_key": old["line_key"]}, old, patch)
            await _event(scoped, owner=owner, number=old["order_number"], hold=row,
                kind="inventory_issue", before=[], after=issued, actor_id=actor_id,
                source_revision=old.get("source_revision"), batch_id=batch, reason="carrier_handoff")
        return len(selected)

    return await operational_owner(db, owner, consume)


async def _assert_current_source(db: Any, owner: str, hold: dict) -> None:
    selector = {"user_id": owner, "order_number": hold["order_number"]}
    canonical = await db["unified_orders"].find_one(selector) or {}
    watermark = canonical.get("g47_salla_snapshot") or {}
    decision = await db[DECISIONS].find_one(selector) or {}
    fence = decision.get("inventory_source_fence") or {}
    cancelled = (watermark.get("cancelled") or fence.get("cancelled")
        or _text(canonical.get("order_status_slug")).lower() in {"cancelled", "canceled", "refunded"})
    if cancelled or watermark.get("requires_authoritative_refresh"):
        _fail("inventory_issue_source_reconciliation_required")
    if hold.get("lifecycle_version") == VERSION:
        if (type(watermark.get("revision")) is not int
                or watermark["revision"] != hold.get("source_revision")
                or (hold.get("source_updated_at") and watermark.get("source_updated_at")
                    and _source_time(hold["source_updated_at"]) != _source_time(watermark["source_updated_at"]))):
            _fail("inventory_issue_source_reconciliation_required")
    elif "revision" in watermark and watermark["revision"] != hold.get("source_revision"):
        # A legacy hold with no revision must first be revalidated by the
        # opted-in source lifecycle.  It cannot claim a newer canonical edit.
        _fail("inventory_issue_source_reconciliation_required")


async def _deduct(db: Any, owner: str, allocations: list[dict]) -> None:
    if not allocations:
        return
    from fulfillment_v2_routes import (_inventory_eligibility, _inventory_identity_snapshot,
                                      _load_inventory_evidence, _pin_inventory_locations)
    locations = await _rows(db[LOCATIONS], {"user_id": owner,
        "id": {"$in": sorted({part["location_id"] for part in allocations})}}, 20000)
    by_id = {location["id"]: location for location in locations}
    evidence = await _load_inventory_evidence(db, owner, locations)
    reserved = {}
    for hold in await _rows(db[RESERVATIONS], {"user_id": owner, "status": "active"}):
        for part in hold.get("allocations") or []:
            key = (part.get("location_id"), part.get("receipt_id"), part.get("item_index"))
            reserved[key] = reserved.get(key, Decimal(0)) + _number(part["quantity"], positive=True)
    for location in locations:
        for index, item in enumerate((location.get("occupancy") or {}).get("items") or []):
            receipt = item.get("receipt_id")
            # Receipt-backed legacy holds need not have stored an item index.
            held = sum((amount for (loc, rid, item_index), amount in reserved.items()
                        if loc == location["id"] and (rid == receipt if receipt else item_index == index)), Decimal(0))
            bundle = _number(evidence.get("bundle_product_holds", {}).get((location["id"], receipt), 0))
            if held + bundle > _number(item["quantity"]):
                _fail("inventory_reservation_exceeds_physical")
    after = {key: deepcopy(location.get("occupancy") or {}) for key, location in by_id.items()}
    for part in allocations:
        location = by_id.get(part["location_id"])
        if not location:
            _fail("reserved_inventory_changed_reconciliation_required")
        items = after[part["location_id"]].get("items") or []
        if part.get("receipt_id"):
            matches = [item for item in items if item.get("receipt_id") == part["receipt_id"]]
        else:
            index = part.get("item_index")
            matches = [items[index]] if type(index) is int and 0 <= index < len(items) else []
        if len(matches) != 1:
            _fail("reserved_inventory_identity_reconciliation_required")
        item = matches[0]
        original_items = (location.get("occupancy") or {}).get("items") or []
        original_item = next((candidate for candidate in original_items
            if candidate.get("receipt_id") == part.get("receipt_id")), None) if part.get("receipt_id") else original_items[part["item_index"]]
        snapshot = part.get("eligibility_identity")
        if snapshot is not None and snapshot != _inventory_identity_snapshot(item):
            _fail("reserved_inventory_identity_reconciliation_required")
        if snapshot is None:
            _fail("reserved_inventory_identity_reconciliation_required")
        if _inventory_eligibility(location, original_item, evidence, allow_supplier_service=True):
            _fail("reserved_inventory_changed_reconciliation_required")
        proof = evidence.get("verified_salla_openings", {}).get((location["id"], part.get("receipt_id")))
        if ((proof or {}).get("supplier_service_ids") or []) != (part.get("supplier_service_ids") or []):
            _fail("stock_service_changed")
        amount = _number(part["quantity"], positive=True)
        current = _number(item["quantity"])
        if amount > current:
            _fail("inventory_issue_exceeds_physical")
        item["quantity"] = _stored(current - amount)
    await _pin_inventory_locations(db, owner, locations)
    for key, occupancy in after.items():
        # The cache is validated rather than incrementally trusting an old sum.
        original = by_id[key].get("occupancy") or {}
        original_sum = sum((_number(item["quantity"]) for item in original.get("items") or []), Decimal(0))
        if _number(original.get("total_quantity")) != original_sum:
            _fail("inventory_physical_total_inconsistent")
        total = sum((_number(item["quantity"]) for item in occupancy.get("items") or []), Decimal(0))
        occupancy["total_quantity"] = _stored(total)
        patch = {"occupancy": occupancy, "updated_at": _now()}
        if not total:
            patch["state"] = "empty"
        result = await db[LOCATIONS].update_one({"user_id": owner, "id": key,
            "occupancy": original, "state": by_id[key].get("state")}, {"$set": patch})
        if result.modified_count != 1:
            _fail("inventory_consumption_conflict")
