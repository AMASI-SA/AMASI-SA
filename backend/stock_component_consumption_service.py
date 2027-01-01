"""Transactional component reservations and physical consumption.

On-hand stock belongs only to typed warehouse occupancy items. Active unit
allocations below are the reservation authority, never a second stock balance.
All public mutations join the existing owner transaction; callers can include
their workflow transition in that same transaction. No journal is written here.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any

from bson.decimal128 import Decimal128
from fastapi import HTTPException

from operational_atomic import operational_owner

PLANS = "mezan_component_consumption_plans_v1"
UNITS = "mezan_component_consumption_units_v1"
CLAIMS = "mezan_component_prebuilt_claims_v1"
LOCATIONS = "warehouse_locations"
PRODUCTS = "mezan_products_v2"
RESOURCES = "mezan_cost_resources_v2"
PRODUCT_BINDINGS = "mezan_product_resource_bindings_v2"
OPTION_BINDINGS = "mezan_product_option_cost_bindings_v2"
RECEIPTS = "mezan_inventory_receipts_v2"
AUTHORITY = "stock_component_consumption_v1"
MAX_UNITS = 10000
MAX_ROWS = 20000


def _fail(code: str, **details: Any) -> None:
    raise HTTPException(409, detail={"code": "component_" + code, **details})


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _norm(value: Any) -> str:
    return " ".join(_text(value).replace("_", " ").casefold().split())


def _filled(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return bool(str(value).strip())


def _digest(value: Any) -> str:
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        _fail("identity_payload_invalid")
    return hashlib.sha256(encoded.encode()).hexdigest()


def _id(kind: str, *parts: Any) -> str:
    return kind + "_" + _digest(parts)


def _context_hash(value: Any) -> str:
    # Match the receipt contract's outer-whitespace normalization, retain case.
    return _digest(value.strip() if isinstance(value, str) else value)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def quantity_decimal(value: Any, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool) or value is None:
        _fail("quantity_invalid")
    try:
        result = value.to_decimal() if isinstance(value, Decimal128) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        _fail("quantity_invalid")
    if (not result.is_finite() or result < 0 or (positive and result == 0)
            or result > Decimal("1000000000") or result.as_tuple().exponent < -6):
        _fail("quantity_invalid")
    return result


def _stored(value: Decimal) -> int | float:
    # Existing occupancy readers and Mongo $inc use ordinary BSON numbers.
    # Decimal is the arithmetic boundary; reject an unrepresentable round trip.
    if value == value.to_integral_value():
        return int(value)
    number = float(value)
    if Decimal(str(number)) != value:
        _fail("quantity_precision_loss")
    return number


def _whole(value: Any) -> int:
    amount = quantity_decimal(value, positive=True)
    if amount != amount.to_integral_value() or amount > MAX_UNITS:
        _fail("unit_quantity_invalid")
    return int(amount)


def _version(value: Any) -> dict[str, Any]:
    if type(value) is int and value >= 0:
        return {"kind": "revision", "value": value}
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is not None and stamp.utcoffset() is not None:
                return {"kind": "timestamp", "value": stamp.astimezone(timezone.utc).isoformat()}
        except ValueError:
            pass
    _fail("source_version_required")


def _compare_version(incoming: dict, current: dict) -> int:
    if incoming["kind"] != current["kind"]:
        _fail("source_version_kind_conflict")
    return (incoming["value"] > current["value"]) - (incoming["value"] < current["value"])


def _timestamp(value: Any) -> datetime:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timezone required")
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        _fail("source_created_at_required")


async def _new_cohort(db: Any, owner: str, source_created_at: Any) -> str:
    settings = await db["settings"].find_one({"user_id": owner}) or {}
    configuration = settings.get("g47_inventory")
    cutoff = configuration.get("component_lifecycle_starts_at") if isinstance(configuration, dict) else None
    try:
        starts = _timestamp(cutoff)
    except HTTPException:
        _fail("configuration_required", setting="g47_inventory.component_lifecycle_starts_at")
    created = _timestamp(source_created_at)
    if created < starts:
        _fail("historical_backfill_forbidden")
    return created.isoformat()


def selection_tokens(line: dict[str, Any]) -> list[list[str]]:
    """Original canonical options; never PDF display replacements or current recipe."""
    tokens: set[tuple[str, str]] = set()
    rows = line.get("options_raw") or line.get("selected_options") or line.get("options") or []
    if not isinstance(rows, list):
        _fail("selected_context_invalid")
    for row in rows:
        if not isinstance(row, dict):
            _fail("selected_context_invalid")
        row = row.get("raw") or row
        option = row.get("option") if isinstance(row.get("option"), dict) else {}
        oid = row.get("option_id") or row.get("id") or option.get("id")
        name = row.get("option_name") or row.get("name") or option.get("name")
        values = row.get("values") if "values" in row else row.get("value", row.get("value_name"))
        values = values if isinstance(values, list) else [values]
        for value in values:
            data = value if isinstance(value, dict) else {}
            vid = row.get("value_id") or data.get("id")
            label = data.get("name", data.get("value", data.get("label", data.get("text")))) if data else value
            if oid not in (None, ""):
                tokens.add(("option", _text(oid)))
                if name:
                    tokens.add(("option-name:" + _norm(name), "id:" + _text(oid)))
            if oid not in (None, "") and vid not in (None, ""):
                tokens.add(("id:" + _text(oid), "id:" + _text(vid)))
            if name and _filled(label):
                tokens.add(("name:" + _norm(name), "name:" + _norm(label)))
            if _filled(label) or _filled(row.get("text", row.get("answer"))):
                if oid not in (None, ""):
                    tokens.add(("id:" + _text(oid), "id:filled"))
                if name:
                    tokens.add(("name:" + _norm(name), "filled"))
                if vid in (None, "", "filled"):
                    actual = label if _filled(label) else row.get("text", row.get("answer"))
                    context_key = "id:" + _text(oid) if oid not in (None, "") else "name:" + _norm(name)
                    tokens.add(("option-context:" + context_key, _context_hash(actual)))
    normalized = line.get("options_normalized") or {}
    if not isinstance(normalized, dict):
        _fail("selected_context_invalid")
    raw_names = {key for key, value in tokens if key.startswith("name:")}
    for key, value in normalized.items():
        for part in value if isinstance(value, list) else [value]:
            if _filled(part):
                tokens.add(("name:" + _norm(key), "name:" + _norm(part)))
                tokens.add(("name:" + _norm(key), "filled"))
                if "name:" + _norm(key) not in raw_names:
                    tokens.add(("normalized-context:name:" + _norm(key), _context_hash(part)))
    for row in line.get("custom_fields") or []:
        if not isinstance(row, dict):
            _fail("selected_context_invalid")
        field = row.get("field") if isinstance(row.get("field"), dict) else {}
        fid = row.get("field_id") or row.get("id") or field.get("id")
        name = row.get("field_name") or row.get("name") or field.get("name")
        value = row.get("value", row.get("text", row.get("answer")))
        if _filled(value):
            if fid not in (None, ""):
                tokens.add(("id:field:" + _text(fid), "id:filled"))
            if name:
                tokens.add(("name:" + _norm(name), "filled"))
            # Filled decides demand eligibility; the actual choice freezes the
            # unit and prevents a differently personalized item reusing proof.
            # Store a hash, not customer text/uploads in inventory allocations.
            context_key = "id:" + _text(fid) if fid not in (None, "") else "name:" + _norm(name)
            tokens.add(("field-context:" + context_key, _context_hash(value)))
    return [list(pair) for pair in sorted(tokens)]


def binding_selected(binding: dict, selected: list[list[str]]) -> bool:
    tokens = {tuple(pair) for pair in selected}
    oid, vid = _text(binding.get("option_id")), _text(binding.get("value_id"))
    named_ids = {pair[1] for pair in tokens if pair[0] == "option-name:" + _norm(binding.get("option_name"))}
    if named_ids and "id:" + oid not in named_ids:
        return False
    if vid == "__option__":
        if named_ids or ("option", oid) in tokens:
            return ("option", oid) in tokens
        return any(pair[0] == "name:" + _norm(binding.get("option_name")) for pair in tokens)
    id_tokens = {pair for pair in tokens if pair[0] == "id:" + oid and (vid == "filled" or pair[1] != "id:filled")}
    if id_tokens:
        return ("id:" + oid, "id:" + vid) in tokens
    name = "name:" + _norm(binding.get("option_name"))
    if vid == "filled":
        return (name, "filled") in tokens
    return (name, "name:" + _norm(binding.get("value_name"))) in tokens


def _lines(lines: list[dict]) -> list[dict]:
    if not isinstance(lines, list):
        _fail("lines_invalid")
    result, seen = [], set()
    for line in lines:
        if not isinstance(line, dict):
            _fail("line_identity_invalid")
        key = _text(line.get("order_line_id") or line.get("order_item_id"))
        product = _text(line.get("product_id") or line.get("salla_product_id"))
        if not key or not product or key in seen:
            _fail("line_identity_invalid")
        seen.add(key)
        entries = line.get("prebuilt_receipts") or []
        if not isinstance(entries, list) or any(not isinstance(r, dict) for r in entries):
            _fail("provenance_invalid")
        prebuilt = [{"receipt_id": _text(r.get("receipt_id")), "quantity": _whole(r.get("quantity"))} for r in entries]
        qty = _whole(line.get("quantity"))
        if (any(not r["receipt_id"] for r in prebuilt) or sum(r["quantity"] for r in prebuilt) > qty
                or len({r["receipt_id"] for r in prebuilt}) != len(prebuilt)):
            _fail("provenance_invalid")
        result.append({"order_line_id": key, "product_id": product, "quantity": qty,
                       "variant_id": _text(line.get("variant_id") or line.get("salla_variant_id")) or None,
                       "selected_context": selection_tokens(line),
                       "prebuilt_receipts": sorted(prebuilt, key=lambda r: r["receipt_id"])})
    if sum(row["quantity"] for row in result) > MAX_UNITS:
        _fail("unit_limit_exceeded")
    return sorted(result, key=lambda row: row["order_line_id"])


async def _rows(collection: Any, query: dict, limit: int = MAX_ROWS) -> list[dict]:
    rows = await collection.find(query).to_list(limit + 1)
    if len(rows) > limit:
        _fail("safe_scan_limit_exceeded")
    return rows


async def _recipe(db: Any, owner: str, line: dict, *, include_demands: bool = True) -> tuple[str, list[dict]]:
    product = await db[PRODUCTS].find_one({"user_id": owner, "$or": [
        {field: line["product_id"]} for field in ("id", "mezan_product_id", "salla_product_id")
    ]})
    if not product:
        _fail("product_missing", order_line_id=line["order_line_id"])
    product_id = _text(product.get("salla_product_id") or product.get("mezan_product_id") or product.get("id"))
    if not include_demands:
        return product_id, []
    base = await _rows(db[PRODUCT_BINDINGS], {"user_id": owner, "salla_product_id": product_id})
    options = await _rows(db[OPTION_BINDINGS], {"user_id": owner, "salla_product_id": product_id, "mode": "resource"})
    bindings = [("product", row) for row in base] + [
        ("option", row) for row in options if binding_selected(row, line["selected_context"])]
    demands = []
    for source, binding in bindings:
        resource_id = _text(binding.get("resource_id"))
        resource = await db[RESOURCES].find_one({"user_id": owner, "id": resource_id})
        if not resource:
            _fail("resource_missing", resource_id=resource_id)
        if resource.get("kind") == "service" or resource.get("track_inventory") is not True:
            continue
        qty = quantity_decimal(binding.get("quantity", 1), positive=True)
        binding_id = _text(binding.get("id")) or _id("binding", source, product_id, resource_id,
                                                        binding.get("option_id"), binding.get("value_id"))
        demands.append({"binding_id": source + ":" + binding_id, "resource_id": resource_id,
                        "quantity": str(qty), "selected_context_hash": _digest({
                            "options": line["selected_context"], "variant_id": line["variant_id"]})})
    return product_id, sorted(demands, key=lambda row: (row["binding_id"], row["resource_id"]))


def _lot(item: dict) -> str:
    identity = _text(item.get("receipt_id") or item.get("lot_id") or item.get("id"))
    if not identity:
        _fail("stock_identity_missing")
    return identity


async def _available(db: Any, owner: str, warehouse_ids: list[str]) -> list[dict]:
    query: dict[str, Any] = {"user_id": owner, "state": {"$ne": "disabled"}, "cabinet_archive": {"$exists": False}}
    if warehouse_ids:
        query["warehouse_id"] = {"$in": warehouse_ids}
    locations = await _rows(db[LOCATIONS], query)
    return await _availability_at_locations(db, owner, locations, warehouse_ids=warehouse_ids)


async def _availability_at_locations(
    db: Any, owner: str, locations: list[dict], *, warehouse_ids: list[str], pin: bool = True,
) -> list[dict]:
    """Validate the captured locations; optional preflight must not pin them."""
    from fulfillment_v2_routes import _load_inventory_evidence, _inventory_eligibility, _pin_inventory_locations
    from operational_atomic import OperationalDatabase
    from accounting_atomic import SessionDatabase
    evidence = await _load_inventory_evidence(db, owner, locations)
    if pin and isinstance(db, (OperationalDatabase, SessionDatabase)):
        await _pin_inventory_locations(db, owner, locations)
    reserved: dict[tuple[str, str, str], Decimal] = {}
    for unit in await _rows(db[UNITS], {"user_id": owner, "state": "reserved"}):
        for allocation in unit.get("allocations", []):
            if (allocation.get("inventory_identity") or {}).get("item_type") == "product":
                continue
            key = (allocation["location_id"], allocation["lot_id"], allocation["resource_id"])
            reserved[key] = reserved.get(key, Decimal(0)) + quantity_decimal(allocation["quantity"])
    result, identities = [], set()
    for location in sorted(locations, key=lambda row: _text(row.get("id"))):
        for item in (location.get("occupancy") or {}).get("items", []):
            if item.get("item_type") != "stock_component" or not _text(item.get("resource_id")):
                continue
            key = (_text(location.get("id")), _lot(item), _text(item["resource_id"]))
            if key in identities:
                _fail("stock_identity_ambiguous")
            identities.add(key)
            available = quantity_decimal(item.get("quantity")) - reserved.get(key, Decimal(0))
            if available < 0:
                _fail("reservation_exceeds_stock", resource_id=key[2])
            reason = _inventory_eligibility(location, item, evidence)
            result.append({"location_id": key[0], "lot_id": key[1], "resource_id": key[2],
                           "available": Decimal(0) if reason else available,
                           "on_hand": quantity_decimal(item.get("quantity")),
                           "reserved_quantity": reserved.get(key, Decimal(0)), "eligibility_reason": reason})
    included_locations = {_text(row.get("id")) for row in locations}
    if any(amount > 0 and key not in identities and (not warehouse_ids or key[0] in included_locations)
           for key, amount in reserved.items()):
        _fail("reserved_lot_missing")
    return result


async def _prebuilt(db: Any, owner: str, plan_id: str, line: dict, product_id: str) -> list[dict]:
    result = []
    for entry in line["prebuilt_receipts"]:
        receipt = await db[RECEIPTS].find_one({"user_id": owner, "id": entry["receipt_id"], "status": "posted"})
        provenance = (receipt or {}).get("component_provenance") or {}
        source_order = _text(provenance.get("source_order_id"))
        if (provenance.get("authority") != AUTHORITY or not source_order.startswith("stock-preparation:")
                or receipt.get("source_type") != "stock_preparation_order"
                or source_order != "stock-preparation:" + _text(receipt.get("source_id"))
                or provenance.get("plan_id") != _id("component_plan", owner, source_order)):
            _fail("provenance_invalid")
        receipt_variant = _text(receipt.get("salla_variant_id") or receipt.get("variant_id")) or None
        if receipt_variant is not None and receipt_variant != line["variant_id"]:
            _fail("provenance_invalid")
        references = provenance.get("units")
        if (not isinstance(references, list) or len(references) != _whole(receipt.get("quantity"))
                or entry["quantity"] > len(references)):
            _fail("provenance_invalid")
        chosen = 0
        seen = set()
        for reference in references:
            if not isinstance(reference, dict) or _text(reference.get("order_line_id")) != _text(receipt.get("source_line_id")):
                _fail("provenance_invalid")
            source_unit_id = _id("component_unit", owner, provenance["source_order_id"],
                                 reference.get("order_line_id"), reference.get("unit_index"))
            if source_unit_id in seen:
                _fail("provenance_invalid")
            seen.add(source_unit_id)
            source = await db[UNITS].find_one({"_id": source_unit_id, "user_id": owner, "state": "consumed"})
            if (not source or source.get("plan_id") != provenance["plan_id"]
                    or source.get("consumption_id") != reference.get("consumption_id")
                    or source.get("product_id") != product_id
                    or (_text(source.get("variant_id")) or None) != line["variant_id"]
                    or source.get("selected_context") != line["selected_context"]
                    or source.get("prebuilt")):
                _fail("provenance_invalid")
            if await db[CLAIMS].find_one({"_id": source_unit_id}):
                continue
            unit_index = len(result) + 1
            await db[CLAIMS].insert_one({"_id": source_unit_id, "user_id": owner, "plan_id": plan_id,
                                       "order_line_id": line["order_line_id"], "unit_index": unit_index})
            result.append({"source_unit_id": source_unit_id, "receipt_id": entry["receipt_id"],
                           "source_consumption_id": source["consumption_id"], "resource_demands": source["resource_demands"]})
            chosen += 1
            if chosen == entry["quantity"]:
                break
        if chosen != entry["quantity"]:
            _fail("provenance_already_claimed")
    return result


async def _public(db: Any, owner: str, plan: dict, *, duplicate: bool = False, proof_unit_ids: set | None = None) -> dict:
    rows = await _rows(db[UNITS], {"user_id": owner, "plan_id": plan["_id"]})
    rows.sort(key=lambda row: (row["order_line_id"], row["unit_index"]))
    units = [{key: row.get(key) for key in ("order_line_id", "unit_index", "variant_id", "state", "consumption_id", "resource_demands", "prebuilt")} for row in rows]
    consumed = [row for row in rows if row["state"] == "consumed" and (proof_unit_ids is None or row["_id"] in proof_unit_ids)]
    return {"plan_id": plan["_id"], "order_id": plan["order_id"], "state": plan["state"],
            "source_version": plan["source_version"]["value"], "duplicate": duplicate,
            "reconciliation_required": bool(plan.get("reconciliation_required")), "units": units,
            "component_provenance": {"authority": AUTHORITY, "source_order_id": plan["order_id"], "plan_id": plan["_id"],
                                     "units": [{key: row[key] for key in ("order_line_id", "unit_index", "consumption_id")} for row in consumed]}}


async def _require_added_line_review_context(db: Any, owner: str, order: str) -> None:
    """Append intake never grants review or preparation authority to new items."""
    from review_local_policy import LOCAL_COMPLETION_MODE, load_local_review_workflows, execution_status_allowed
    source = await db["unified_orders"].find_one({"user_id": owner, "order_number": order}) or {}
    watermark = source.get("g47_salla_snapshot") or {}
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    status = raw.get("status")
    statuses = [source.get("order_status_slug"), source.get("order_status"), raw.get("status_slug")]
    statuses += [status.get("slug"), status.get("name")] if isinstance(status, dict) else [status]
    statuses = [value for value in statuses if _text(value)]
    if (not statuses or not _text(raw.get("id")) or _text(raw.get("reference_id")) != order
            or watermark.get("cancelled") or watermark.get("requires_authoritative_refresh")
            or any(not execution_status_allowed(value) for value in statuses)):
        _fail("addition_source_status_required")
    workflow = await db["order_review_workflows"].find_one({"user_id": owner, "order_number": order}) or {}
    if workflow.get("stage") not in {"reviewed", "in_progress"} or not workflow.get("items"):
        _fail("addition_review_context_required")
    mode = workflow.get("completion_mode")
    if mode == LOCAL_COMPLETION_MODE:
        proof = await load_local_review_workflows(db, user_id=owner, order_numbers=[order], workflows=[workflow])
        if order not in proof:
            _fail("addition_review_context_required")
    elif mode is not None or not any(
        row.get("review_status") == "reviewed" and _text(row.get("order_item_id"))
        for row in workflow["items"] if isinstance(row, dict)
    ):
        _fail("addition_review_context_required")


async def _reserve_plan_lines(scoped: Any, owner: str, plan: dict, lines: list[dict],
                              normalized: list[dict], additions: list[dict], *,
                              inventory_only: bool = False, replace_units: bool = False,
                              frozen_demands: dict | None = None) -> None:
    """Insert only the supplied new lines using the original allocation path."""
    order, plan_id, warehouses = plan["order_id"], plan["_id"], plan["warehouse_ids"]
    available = await _available(scoped, owner, warehouses)
    lifecycle = await scoped["mezan_component_order_lifecycle_v1"].find_one({"user_id": owner, "order_number": order}) or {}
    intake = lifecycle.get("bundle_intake_snapshots") or {}
    for line in additions:
        needs_recipe = line["quantity"] > sum(row["quantity"] for row in line["prebuilt_receipts"])
        from bundle_catalog_v2 import expand_bundle
        from bundle_fulfillment_v2 import allocate_leaves, inventory_lots, MAX_ORDER_LEAVES, present_options, filled_options, option_answers
        selected_options = [{"option_id": k[3:], "value_id": v[3:]} for k, v in line["selected_context"]
                            if k.startswith("id:") and v.startswith("id:") and v != "id:filled"]
        captured = intake.get(line["order_line_id"])
        if line["order_line_id"] in intake and captured is None:
            bundle = None
        else:
            bundle = await expand_bundle(scoped, owner, line["product_id"], variant_id=line["variant_id"],
                option_answers=option_answers(next(row for row in lines if _text(row.get("order_line_id") or row.get("order_item_id")) == line["order_line_id"])),
                selected_options=selected_options, frozen_definitions=(captured or {}).get("frozen_definitions"),
                present_option_ids=present_options(line), filled_option_ids=filled_options(line))
        if bundle:
            if line["prebuilt_receipts"]:
                _fail("bundle_prebuilt_requires_review")
            plan.setdefault("bundle_snapshots", {})[line["order_line_id"]] = bundle
            if sum(len(s["leaves"]) * next(l["quantity"] for l in normalized if l["order_line_id"] == key)
                   for key, s in plan["bundle_snapshots"].items()) > MAX_ORDER_LEAVES:
                _fail("bundle_order_leaf_limit")
            product_id, demands = bundle["product_id"], []
            bundle_lots = await inventory_lots(scoped, owner, warehouses)
        else:
            product_id, demands = await _recipe(scoped, owner, line, include_demands=needs_recipe)
            if needs_recipe and line["order_line_id"] in (frozen_demands or {}):
                demands = deepcopy(frozen_demands[line["order_line_id"]])
            available = await _available(scoped, owner, warehouses)
        prebuilt = await _prebuilt(scoped, owner, plan_id, line, product_id)
        for index in range(1, line["quantity"] + 1):
            unit_id = _id("component_unit", owner, order, line["order_line_id"], index)
            proof = prebuilt[index - 1] if index <= len(prebuilt) else None
            unit_demands = proof["resource_demands"] if proof else demands
            allocations = []
            shortages = []
            for demand in [] if proof else demands:
                remaining = quantity_decimal(demand["quantity"], positive=True)
                for lot in available:
                    if lot["resource_id"] != demand["resource_id"] or lot["available"] <= 0:
                        continue
                    taken = min(remaining, lot["available"])
                    allocations.append({"id": _id("component_allocation", owner, order, line["order_line_id"], index,
                                                     demand["binding_id"], demand["resource_id"], demand["selected_context_hash"], lot["location_id"], lot["lot_id"]),
                                        **{key: lot[key] for key in ("location_id", "lot_id", "resource_id")},
                                        "binding_id": demand["binding_id"], "quantity": str(taken)})
                    lot["available"] -= taken
                    remaining -= taken
                    if not remaining:
                        break
                if remaining:
                    if not inventory_only:
                        _fail("insufficient_stock", resource_id=demand["resource_id"], missing_quantity=str(remaining))
                    shortages.append({"binding_id": demand["binding_id"], "resource_id": demand["resource_id"],
                                      "missing_quantity": str(remaining)})
            bundle_fields = {}
            if bundle:
                leaves, allocations = await allocate_leaves(scoped, owner, bundle["leaves"], bundle_lots, unit_id=unit_id)
                bundle_fields = {"bundle_leaves": leaves, "bundle_revision": bundle["revision"]}
            unit = {"_id": unit_id, "user_id": owner, "plan_id": plan_id, "order_id": order,
                                           "order_line_id": line["order_line_id"], "unit_index": index,
                                           "product_id": product_id, "variant_id": line["variant_id"], "selected_context": line["selected_context"],
                                           "resource_demands": unit_demands, "allocations": allocations,
                                           "prebuilt": proof, "state": "reserved",
                                           "consumption_id": _id("component_consumption", unit_id, unit_demands, bundle_fields),
                                           **bundle_fields, "created_at": _now(),
                                           **({"inventory_shortages": shortages} if inventory_only else {})}
            if replace_units:
                await scoped[UNITS].replace_one({"_id": unit_id, "user_id": owner}, unit, upsert=True)
            else:
                await scoped[UNITS].insert_one(unit)
    if plan.get("bundle_snapshots"):
        await scoped[PLANS].update_one({"_id": plan_id, "user_id": owner}, {"$set": {"bundle_snapshots": plan["bundle_snapshots"]}})


def _recipe_shortages(row: dict) -> list[dict]:
    if row.get("prebuilt") or row.get("bundle_leaves"):
        return []
    demands = row.get("resource_demands")
    native = "inventory_shortages" in row
    if not native and (demands is None or demands == []):
        # Legacy reservations recorded physical allocations without a frozen
        # recipe. Their existing lot/provenance/deduction guards remain the
        # authority; today's recipe cannot supply missing historic identities.
        return []
    if not isinstance(demands, list):
        _fail("recipe_demand_invalid")
    allocations = row.get("allocations", [])
    if not isinstance(allocations, list):
        _fail("allocation_identity_invalid")
    if native:
        if not isinstance(row["inventory_shortages"], list):
            _fail("inventory_shortage_evidence_invalid")
        # Zero-stock recipes are valid only with no physical commitment and no
        # shortage evidence. Native incomplete units cannot take the legacy path.
        if not demands and (allocations or row["inventory_shortages"]):
            _fail("recipe_demand_invalid")
    demanded, allocated = {}, {}
    for demand in demands:
        if (not isinstance(demand, dict)
                or any(not isinstance(demand.get(key), str) or not demand[key].strip()
                       for key in ("binding_id", "resource_id"))):
            _fail("recipe_demand_invalid")
        key = (demand["binding_id"], demand["resource_id"])
        demanded[key] = demanded.get(key, Decimal(0)) + quantity_decimal(demand.get("quantity"), positive=True)
    for allocation in allocations:
        if (not isinstance(allocation, dict)
                or any(not isinstance(allocation.get(key), str) or not allocation[key].strip()
                       for key in ("binding_id", "resource_id"))):
            _fail("allocation_identity_invalid")
        key = (allocation["binding_id"], allocation["resource_id"])
        allocated[key] = allocated.get(key, Decimal(0)) + quantity_decimal(allocation.get("quantity"), positive=True)
    if any(key not in demanded or amount > demanded[key] for key, amount in allocated.items()):
        _fail("allocation_exceeds_requirement")
    return [{"binding_id": key[0], "resource_id": key[1], "missing_quantity": str(amount - allocated.get(key, 0))}
            for key, amount in demanded.items() if amount > allocated.get(key, 0)]


async def _assert_complete_recipe_units(db: Any, owner: str, plan: dict) -> None:
    units = await _rows(db[UNITS], {"user_id": owner, "plan_id": plan["_id"], "state": "reserved"})
    if any(_recipe_shortages(row) for row in units):
        _fail("inventory_shortage")


async def _refresh_inventory_shortages(db: Any, owner: str, plan: dict, actor_id: str) -> None:
    """Top up only unmet frozen demands; receipts never invent physical stock."""
    rows = await _rows(db[UNITS], {"user_id": owner, "plan_id": plan["_id"], "state": "reserved"})
    available = None
    for row in rows:
        shortages = _recipe_shortages(row)
        if not shortages:
            continue
        if available is None:
            available = await _available(db, owner, plan.get("warehouse_ids") or [])
        allocations = deepcopy(row.get("allocations") or [])
        for shortage in shortages:
            remaining = quantity_decimal(shortage["missing_quantity"], positive=True)
            demand = next(d for d in row["resource_demands"]
                          if (d["binding_id"], d["resource_id"]) == (shortage["binding_id"], shortage["resource_id"]))
            for lot in available:
                if lot["resource_id"] != demand["resource_id"] or lot["available"] <= 0:
                    continue
                taken = min(remaining, lot["available"])
                identity = _id("component_allocation", owner, plan["order_id"], row["order_line_id"], row["unit_index"],
                               demand["binding_id"], demand["resource_id"], demand["selected_context_hash"],
                               lot["location_id"], lot["lot_id"])
                previous = next((a for a in allocations if a["id"] == identity), None)
                if previous:
                    previous["quantity"] = str(quantity_decimal(previous["quantity"]) + taken)
                else:
                    allocations.append({"id": identity, **{key: lot[key] for key in ("location_id", "lot_id", "resource_id")},
                                        "binding_id": demand["binding_id"], "quantity": str(taken)})
                lot["available"] -= taken
                remaining -= taken
                if not remaining:
                    break
        patch = {"allocations": allocations, "inventory_shortages": _recipe_shortages({**row, "allocations": allocations}),
                 "updated_at": _now(), "actor_id": actor_id}
        await db[UNITS].update_one({"_id": row["_id"], "user_id": owner, "state": "reserved"}, {"$set": patch})
    from bundle_fulfillment_v2 import ready, refresh_requirements
    if any(row.get("bundle_leaves") and not ready(row["bundle_leaves"]) for row in rows):
        await refresh_requirements(db, owner, plan["order_id"], actor_id=actor_id)


async def _amend_inventory_intake(db: Any, owner: str, plan: dict, lines: list[dict], normalized: list[dict],
                                  version: dict, fingerprint: str, actor_id: str) -> dict:
    """Reconcile unconsumed recipe deltas inside the established owner fence."""
    old = {row["order_line_id"]: row for row in plan.get("lines") or []}
    new = {row["order_line_id"]: row for row in normalized}
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    bundle_changed = changed & (plan.get("bundle_snapshots") or {}).keys()
    if bundle_changed:
        # Stage ordinary recipe deltas first, then reuse the established frozen
        # bundle amendment. Both stages share this owner's one transaction;
        # consumed/frozen-policy conflicts roll every staged hold back.
        ordinary = {key: row for key, row in new.items() if key not in bundle_changed}
        ordinary.update({key: old[key] for key in bundle_changed})
        staged_lines = sorted(ordinary.values(), key=lambda row: row["order_line_id"])
        staged_fingerprint = _digest({"lines": staged_lines, "warehouse_ids": plan["warehouse_ids"]})
        staged = await _amend_inventory_intake(
            db, owner, plan, lines, staged_lines, version, staged_fingerprint, actor_id,
        )
        from bundle_fulfillment_v2 import amend_order, option_answers
        answers = {_text(row.get("order_line_id") or row.get("order_item_id")): option_answers(row) for row in lines}
        return await amend_order(db, owner, staged, normalized, version, fingerprint, actor_id, answers_by_line=answers)
    rows = await _rows(db[UNITS], {"user_id": owner, "plan_id": plan["_id"]})
    affected = [row for row in rows if row["order_line_id"] in changed]
    if (plan.get("reconciliation_required") or any(row["state"] == "consumed" for row in affected)
            or any(row.get("bundle_supplier_bridge_version") for row in affected)):
        _fail("consumed_amendment_requires_reconciliation")
    history = [*(plan.get("inventory_amendments") or []), {"source_version": plan["source_version"],
        "lines": plan.get("lines") or [], "units": affected, "at": _now(), "actor_id": actor_id}]
    if len(history) > 100 or len(json.dumps(history, default=str).encode()) > 8_000_000:
        _fail("amendment_history_limit")
    frozen_demands = {}
    for key in changed & old.keys() & new.keys():
        identity_fields = ("product_id", "variant_id", "selected_context", "prebuilt_receipts")
        if all(old[key].get(field) == new[key].get(field) for field in identity_fields):
            recipes = [row["resource_demands"] for row in affected if row["order_line_id"] == key and not row.get("prebuilt")]
            if recipes:
                if any(recipe != recipes[0] for recipe in recipes):
                    _fail("frozen_recipe_ambiguous")
                frozen_demands[key] = recipes[0]
    for row in affected:
        if row.get("prebuilt"):
            await db[CLAIMS].delete_one({"_id": row["prebuilt"]["source_unit_id"], "plan_id": plan["_id"],
                                         "order_line_id": row["order_line_id"], "unit_index": row["unit_index"]})
        await db[UNITS].update_one({"_id": row["_id"], "user_id": owner}, {"$set": {
            "state": "released", "allocations": [], "released_at": _now()}})
    patch = {"lines": normalized, "source_version": version, "input_hash": fingerprint,
             "inventory_amendments": history, "inventory_intake": True, "updated_at": _now()}
    amended = {**plan, **patch}
    await db[PLANS].update_one({"_id": plan["_id"], "user_id": owner}, {"$set": patch})
    replacements = [row for row in normalized if row["order_line_id"] in changed]
    if replacements:
        await _reserve_plan_lines(db, owner, amended, lines, normalized, replacements, inventory_only=True,
                                  replace_units=True, frozen_demands=frozen_demands)
    return amended


async def reserve_component_stock(db: Any, *, merchant_id: str, order_id: str,
                                  lines: list[dict], source_version: Any,
                                  source_created_at: Any = None,
                                  warehouse_ids: list[str] | None = None, actor_id: str = "system",
                                  inventory_only: bool = False, preserve_line_ids: list[str] | None = None) -> dict:
    owner, order = _text(merchant_id), _text(order_id)
    if not owner or not order:
        _fail("owner_order_required")
    normalized = _lines(lines)
    if type(inventory_only) is not bool or (preserve_line_ids and not inventory_only):
        _fail("inventory_intake_invalid")
    preserved = set(preserve_line_ids or [])
    if any(not isinstance(key, str) or not key for key in preserved):
        _fail("line_identity_invalid")
    warehouses = sorted(set(warehouse_ids or []))
    version, plan_id = _version(source_version), _id("component_plan", owner, order)

    async def reserve(scoped):
        accepted_lines = deepcopy(normalized)
        current = await scoped[PLANS].find_one({"_id": plan_id, "user_id": owner})
        if preserved:
            old = {row["order_line_id"]: row for row in (current or {}).get("lines") or []}
            if not preserved <= old.keys() or preserved & {row["order_line_id"] for row in accepted_lines}:
                _fail("preserved_line_identity_invalid")
            accepted_lines = sorted([*accepted_lines, *(old[key] for key in preserved)], key=lambda r: r["order_line_id"])
        fingerprint = _digest({"lines": accepted_lines, "warehouse_ids": warehouses})
        if current:
            comparison = _compare_version(version, current["source_version"])
            if current["state"] == "cancelled":
                _fail("reaccept_review_required", plan_id=plan_id)
            if comparison < 0:
                _fail("stale_source_version", plan_id=plan_id)
            if not inventory_only and current.get("inventory_intake"):
                await _assert_complete_recipe_units(scoped, owner, current)
            if current.get("input_hash") != fingerprint:
                old_lines = {row["order_line_id"]: row for row in current.get("lines") or []}
                new_lines = {row["order_line_id"]: row for row in accepted_lines}
                changed_ids = {key for key in old_lines.keys() | new_lines.keys() if old_lines.get(key) != new_lines.get(key)}
                additions = [row for row in accepted_lines if row["order_line_id"] not in old_lines]
                append_only = bool(old_lines and additions) and all(
                    new_lines.get(key) == row for key, row in old_lines.items())
                if (append_only and comparison > 0 and current.get("state") == "accepted"
                        and not current.get("reconciliation_required")
                        and warehouses == current.get("warehouse_ids", [])):
                    if not inventory_only:
                        await _require_added_line_review_context(scoped, owner, order)
                    await _reserve_plan_lines(scoped, owner, current, lines, accepted_lines, additions,
                                              inventory_only=inventory_only)
                    patch = {"lines": accepted_lines, "source_version": version, "input_hash": fingerprint,
                             "updated_at": _now()}
                    await scoped[PLANS].update_one({"_id": plan_id, "user_id": owner}, {"$set": patch})
                    current = {**current, **patch}
                    if inventory_only:
                        await _refresh_inventory_shortages(scoped, owner, current, actor_id)
                    return await _public(scoped, owner, current)
                if (current.get("bundle_snapshots") and comparison > 0 and warehouses == current.get("warehouse_ids", [])
                        and (not inventory_only or changed_ids <= current["bundle_snapshots"].keys())):
                    from bundle_fulfillment_v2 import amend_order, option_answers
                    answers = {_text(row.get("order_line_id") or row.get("order_item_id")): option_answers(row) for row in lines}
                    current = await amend_order(scoped, owner, current, accepted_lines, version, fingerprint, actor_id, answers_by_line=answers)
                    if inventory_only:
                        await _refresh_inventory_shortages(scoped, owner, current, actor_id)
                    return await _public(scoped, owner, current)
                if inventory_only and comparison > 0 and warehouses == current.get("warehouse_ids", []):
                    current = await _amend_inventory_intake(
                        scoped, owner, current, lines, accepted_lines, version, fingerprint, actor_id,
                    )
                    await _refresh_inventory_shortages(scoped, owner, current, actor_id)
                    return await _public(scoped, owner, current)
                _fail("plan_conflict", plan_id=plan_id)
            if comparison > 0:
                await scoped[PLANS].update_one({"_id": plan_id}, {"$set": {"source_version": version}})
                current["source_version"] = version
            if inventory_only:
                await _refresh_inventory_shortages(scoped, owner, current, actor_id)
            elif current.get("inventory_intake"):
                await _assert_complete_recipe_units(scoped, owner, current)
            return await _public(scoped, owner, current, duplicate=True)
        created = await _new_cohort(scoped, owner, source_created_at)
        plan = {"_id": plan_id, "user_id": owner, "order_id": order, "state": "accepted", "source_created_at": created,
                "input_hash": fingerprint, "source_version": version, "lines": accepted_lines, "warehouse_ids": warehouses,
                "created_at": _now(), "actor_id": actor_id}
        if inventory_only:
            plan["inventory_intake"] = True
        await scoped[PLANS].insert_one(plan)
        await _reserve_plan_lines(scoped, owner, plan, lines, accepted_lines, accepted_lines, inventory_only=inventory_only)
        return await _public(scoped, owner, plan)
    return await operational_owner(db, owner, reserve)


async def _selected_units(db: Any, owner: str, plan_id: str, units: dict | None) -> list[dict]:
    rows = await _rows(db[UNITS], {"user_id": owner, "plan_id": plan_id})
    if units is None:
        return rows
    if not isinstance(units, dict):
        _fail("unit_selection_invalid")
    if any(not _text(line) or not isinstance(indices, (list, tuple)) for line, indices in units.items()):
        _fail("unit_selection_invalid")
    keys = {(_text(line), _whole(index)) for line, indices in units.items() for index in indices}
    found = {(row["order_line_id"], row["unit_index"]): row for row in rows}
    if keys - found.keys():
        _fail("unit_selection_unknown")
    return [found[key] for key in sorted(keys)]


async def _plan_deductions(db: Any, owner: str, allocations: list[dict]) -> list[dict]:
    """Read and validate every location before any deduction is applied."""
    from fulfillment_v2_routes import _load_inventory_evidence, _inventory_eligibility
    grouped: dict[str, list[dict]] = {}
    for allocation in allocations:
        grouped.setdefault(allocation["location_id"], []).append(allocation)
    locations = await _rows(db[LOCATIONS], {"user_id": owner, "id": {"$in": list(grouped)}, "state": {"$ne": "disabled"}, "cabinet_archive": {"$exists": False}})
    by_id = {location["id"]: location for location in locations}
    evidence = await _load_inventory_evidence(db, owner, locations)
    deductions = []
    for location_id, demands in grouped.items():
        location = by_id.get(location_id)
        if not location:
            _fail("reserved_location_missing")
        before = location.get("occupancy") or {}
        after = deepcopy(before)
        total_taken = Decimal(0)
        for demand in demands:
            if demand.get("inventory_identity"):
                from purchase_receiving_service import same_identity
                matches = [item for item in after.get("items", []) if same_identity(item, demand["inventory_identity"])
                           and _lot(item) == demand["lot_id"]]
            else:
                matches = [item for item in after.get("items", []) if item.get("item_type") == "stock_component"
                           and _text(item.get("resource_id")) == demand["resource_id"] and _lot(item) == demand["lot_id"]]
            if len(matches) != 1:
                _fail("reserved_lot_missing")
            item = matches[0]
            reason = _inventory_eligibility(location, item, evidence)
            if reason:
                _fail("stock_ineligible_reconciliation_required", reason=reason)
            taken = quantity_decimal(demand["quantity"], positive=True)
            remainder = quantity_decimal(item.get("quantity")) - taken
            if remainder < 0:
                _fail("insufficient_stock", resource_id=demand["resource_id"])
            item["quantity"] = _stored(remainder)
            total_taken += taken
        before_sum = sum((quantity_decimal(item.get("quantity")) for item in before.get("items", [])), Decimal(0))
        cache = before.get("total_quantity")
        try:
            cached_total = cache.to_decimal() if isinstance(cache, Decimal128) else Decimal(str(cache))
        except (InvalidOperation, ValueError, TypeError):
            _fail("stock_total_invalid")
        # Mongo's existing receipt writer $inc's the BSON double cache. Items
        # are the authority: tolerate only sub-micro-unit binary roundoff in
        # that cache, never round or forgive an invalid physical lot quantity.
        if not cached_total.is_finite() or abs(cached_total - before_sum) > Decimal("0.0000005"):
            _fail("stock_total_invalid")
        after["total_quantity"] = _stored(before_sum - total_taken)
        deductions.append({
            "selector": {"user_id": owner, "id": location_id,
                         "state": location.get("state"), "occupancy": before},
            "occupancy": after,
        })
    return deductions


async def _apply_deductions(db: Any, deductions: list[dict]) -> None:
    """Apply prevalidated CAS updates; failures must abort the owner transaction."""
    for deduction in deductions:
        result = await db[LOCATIONS].update_one(
            deduction["selector"],
            {"$set": {"occupancy": deduction["occupancy"], "updated_at": _now()}},
        )
        if result.matched_count != 1:
            _fail("stock_conflict")


async def _deduct(db: Any, owner: str, allocations: list[dict]) -> None:
    from operational_atomic import OperationalDatabase
    from accounting_atomic import SessionDatabase
    if not isinstance(db, (OperationalDatabase, SessionDatabase)):
        async def deduct(scoped):
            await _deduct(scoped, owner, allocations)
        return await operational_owner(db, owner, deduct)
    await _apply_deductions(db, await _plan_deductions(db, owner, allocations))


_SUPPLIER_DEFER_REASONS = frozenset({
    "component_inventory_shortage",
    "component_reservation_missing", "component_order_cancelled",
    "component_configuration_required", "component_canonical_order_required",
    "component_source_created_at_required", "component_execution_blocked",
    "component_source_snapshot_stale",
    "component_unit_selection_unknown", "component_unit_released",
    "component_safe_scan_limit_exceeded", "component_stock_identity_missing",
    "component_stock_identity_ambiguous", "component_reservation_exceeds_stock",
    "component_reserved_location_missing", "component_reserved_lot_missing",
    "component_stock_ineligible_reconciliation_required", "component_insufficient_stock",
    "component_stock_total_invalid", "component_quantity_invalid",
    "component_quantity_precision_loss", "inventory_evidence_limit_reconciliation_required",
    "bundle_inventory_scan_limit", "bundle_components_incomplete",
})


async def consume_component_stock(db: Any, *, merchant_id: str, order_id: str,
                                  units: dict | None = None, actor_id: str = "system",
                                  defer_unavailable: bool = False,
                                  require_reviewed_snapshot: bool = True) -> dict:
    owner, order = _text(merchant_id), _text(order_id)
    if not owner or not order:
        _fail("owner_order_required")
    plan_id = _id("component_plan", owner, order)
    async def consume(scoped):
        async def validate():
            plan = await scoped[PLANS].find_one({"_id": plan_id, "user_id": owner})
            if not plan:
                _fail("reservation_missing")
            if plan["state"] == "cancelled":
                _fail("order_cancelled")
            if defer_unavailable:
                from fulfillment_v2_routes import assert_component_execution
                await assert_component_execution(scoped, user_id=owner, order_number=order, plan=plan)
                # Supplier custody authorizes Ready independently. Inventory
                # still needs the exact approved/current canonical revision,
                # checked read-only before pins, deductions or unit writes.
                if require_reviewed_snapshot:
                    from preparation_piece_operations import _assert_reviewed_physical_snapshot_current
                    await _assert_reviewed_physical_snapshot_current(
                        scoped, user_id=owner, order_number=order,
                    )
            rows = await _selected_units(scoped, owner, plan_id, units)
            # Validate all active reservations before consuming the selected
            # units. In deferrable mode even the location pins wait until every
            # source, stock, bundle-cost and deduction check has passed.
            locations = None
            if defer_unavailable:
                locations = await _rows(scoped[LOCATIONS], {"user_id": owner, "state": {"$ne": "disabled"}, "cabinet_archive": {"$exists": False}})
                await _availability_at_locations(scoped, owner, locations, warehouse_ids=[], pin=False)
            else:
                await _available(scoped, owner, [])
            duplicate = all(row["state"] == "consumed" for row in rows)
            pending = [row for row in rows if row["state"] != "consumed"]
            if any(row["state"] != "reserved" for row in pending):
                _fail("unit_released")
            if any(_recipe_shortages(row) for row in pending):
                _fail("inventory_shortage")
            from bundle_fulfillment_v2 import capture_actual_cost
            bundle_costs = {row["_id"]: await capture_actual_cost(scoped, owner, row)
                            for row in pending if row.get("bundle_leaves")}
            deductions = await _plan_deductions(scoped, owner, [
                allocation for row in pending for allocation in row["allocations"]
            ])
            return plan, rows, duplicate, bundle_costs, deductions, locations

        if defer_unavailable:
            try:
                prepared = await validate()
            except HTTPException as exc:
                reason = exc.detail.get("code") if isinstance(exc.detail, dict) else None
                if exc.status_code == 409 and reason in _SUPPLIER_DEFER_REASONS:
                    return {"deferred": True, "reason": reason}
                raise
        else:
            prepared = await validate()
        plan, rows, duplicate, bundle_costs, deductions, locations = prepared
        # No exception below this point is converted into a deferral. A failed
        # pin, CAS, unit update or response read must roll the transaction back.
        if defer_unavailable:
            from fulfillment_v2_routes import _pin_inventory_locations
            await _pin_inventory_locations(scoped, owner, locations)
        await _apply_deductions(scoped, deductions)
        for row in rows:
            if row["state"] == "consumed":
                continue
            if row["state"] != "reserved":
                _fail("unit_released")
            await scoped[UNITS].update_one({"_id": row["_id"], "state": "reserved"},
                                         {"$set": {"state": "consumed", "consumed_at": _now(), "actor_id": actor_id,
                                             **({"bundle_leaves": bundle_costs[row["_id"]]} if row["_id"] in bundle_costs else {})}})
        return await _public(scoped, owner, plan, duplicate=duplicate, proof_unit_ids={row["_id"] for row in rows})
    return await operational_owner(db, owner, consume)


async def release_component_stock(db: Any, *, merchant_id: str, order_id: str,
                                  source_version: Any, units: dict | None = None,
                                  actor_id: str = "system") -> dict:
    owner, order = _text(merchant_id), _text(order_id)
    if not owner or not order:
        _fail("owner_order_required")
    version, plan_id = _version(source_version), _id("component_plan", owner, order)
    async def release(scoped):
        plan = await scoped[PLANS].find_one({"_id": plan_id, "user_id": owner})
        if plan and _compare_version(version, plan["source_version"]) < 0:
            return {**await _public(scoped, owner, plan, duplicate=True), "stale_event": True}
        if not plan:
            plan = {"_id": plan_id, "user_id": owner, "order_id": order, "state": "cancelled", "source_version": version,
                    "created_at": _now(), "actor_id": actor_id}
            await scoped[PLANS].insert_one(plan)
        rows = await _selected_units(scoped, owner, plan_id, units)
        for row in rows:
            if row["state"] != "reserved":
                continue
            if row.get("prebuilt"):
                await scoped[CLAIMS].delete_one({"_id": row["prebuilt"]["source_unit_id"], "plan_id": plan_id,
                                                "order_line_id": row["order_line_id"], "unit_index": row["unit_index"]})
            await scoped[UNITS].update_one({"_id": row["_id"], "state": "reserved"},
                                         {"$set": {"state": "released", "released_at": _now(), "actor_id": actor_id}})
        all_units = await _rows(scoped[UNITS], {"user_id": owner, "plan_id": plan_id})
        patch = {"source_version": version, "reconciliation_required": any(row["state"] == "consumed" for row in all_units),
                 "updated_at": _now()}
        if units is None:
            patch["state"] = "cancelled"
        await scoped[PLANS].update_one({"_id": plan_id}, {"$set": patch})
        return await _public(scoped, owner, {**plan, **patch})
    return await operational_owner(db, owner, release)


async def ensure_component_consumption_indexes(db: Any) -> None:
    """Startup only; never called inside an owner transaction."""
    await db[PLANS].create_index([("user_id", 1), ("order_id", 1)], unique=True, name="uq_component_order_plan")
    await db[UNITS].create_index([("user_id", 1), ("plan_id", 1), ("order_line_id", 1), ("unit_index", 1)],
                                unique=True, name="uq_component_order_unit")
    await db[UNITS].create_index([("user_id", 1), ("state", 1)], name="ix_component_active_reservations")
