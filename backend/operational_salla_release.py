"""Read-only, pre-cutover availability. Never mutate or revalue an opening."""
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json

from salla_opening_adoption import amount_matches

SOURCE = "standalone_inventory_entry"
ENTRIES = "mz2_standalone_inventory_entries_v1"
PENDING = "PENDING_FINANCIAL_VALUATION"
CONSUMED_UNIT_LIMIT = 20000
CONSUMED_UNIT_COLUMNS = dict.fromkeys((
    "_id", "user_id", "state", "order_id", "consumption_id", "consumed_at",
    "allocations.id", "allocations.bundle_leaf_id", "allocations.location_id",
    "allocations.lot_id", "allocations.quantity", "allocations.inventory_identity.item_type",
    "allocations.inventory_identity.product_id", "allocations.inventory_identity.salla_product_id",
    "allocations.inventory_identity.variant_id",
), 1)


def units(value):
    return type(value) in (int, float) and 0 < value <= 10**12 and int(value) == value


def remainder_matches(original, remaining, consumed):
    return (units(original) and units(remaining) and type(consumed) is int
            and consumed >= 0 and remaining + consumed == original)


def _add_consumed_product_units(history, owner, rows, ids, evidence, spent, seen):
    """Credit only native consumed product allocations, never opaque resource keys."""
    from fastapi import HTTPException
    from purchase_receiving_service import same_identity
    from stock_component_consumption_service import quantity_decimal

    by_lot = {(loc.get("id"), item.get("receipt_id")): item for loc, item in rows}
    unit_ids, consumption_ids, allocation_ids = set(), set(), set()
    allocation_count = 0
    for unit in history:
        if (unit.get("user_id") != owner or unit.get("state") != "consumed"
                or any(not isinstance(unit.get(k), str) or not unit[k].strip()
                       for k in ("_id", "order_id", "consumption_id", "consumed_at"))
                or unit["_id"] in unit_ids or unit["consumption_id"] in consumption_ids
                or not isinstance(unit.get("allocations"), list)):
            return False
        unit_ids.add(unit["_id"])
        consumption_ids.add(unit["consumption_id"])
        allocation_count += len(unit["allocations"])
        if allocation_count > CONSUMED_UNIT_LIMIT:
            return False
        for allocation in unit["allocations"]:
            if not isinstance(allocation, dict) or not isinstance(allocation.get("lot_id"), str):
                return False
            rid = allocation["lot_id"]
            if rid not in ids:
                continue
            identity = allocation.get("inventory_identity")
            location_id = allocation.get("location_id")
            if not isinstance(location_id, str):
                seen[rid] += 1
                continue
            key = (location_id, rid)
            item = by_lot.get(key)
            valid = (isinstance(identity, dict) and identity.get("item_type") == "product"
                and all(type(identity.get(k)) in (str, int) and str(identity[k]).strip()
                        for k in ("product_id", "salla_product_id"))
                and "variant_id" in identity
                and (identity["variant_id"] is None or type(identity["variant_id"]) in (str, int))
                and all(isinstance(allocation.get(k), str) and allocation[k].strip()
                        for k in ("id", "bundle_leaf_id")))
            if not valid or item is None or key not in evidence or not same_identity(item, identity):
                seen[rid] += 1
                continue
            allocation_key = (unit["_id"], allocation["id"])
            if allocation_key in allocation_ids:
                return False
            allocation_ids.add(allocation_key)
            try:
                quantity = quantity_decimal(allocation.get("quantity"), positive=True)
            except HTTPException:
                seen[rid] += 1
                continue
            if quantity != quantity.to_integral_value():
                seen[rid] += 1
            else:
                spent[rid] += int(quantity)
    return True


def _opening_policy_matches(policy, pid, provider, options, configuration):
    """Share the catalog compatibility rule with order routing, never infer a stock choice."""
    from option_preparation_policy import _matching_policy, _policy_tokens
    current, legacy = _policy_tokens(pid, provider, options)
    if policy.get("token") == current:
        return True
    if not legacy or not _matching_policy(policy, current, legacy, options):
        return False
    rules = [row["id"] for row in policy["options"]]
    selected = [row["option_id"] for row in configuration.get("selections", [])]
    return all(rules.count(opt["id"]) == selected.count(opt["id"]) == 1
               and opt["id"] not in configuration.get("deferred_option_ids", [])
               for opt in options if opt.get("stock_count_variant"))


def candidate(owner, location, item, proof, entry, product, spent):
    from operational_balance_store import digest
    from operational_opening_inventory import projected_evidence, validate_insert
    from option_preparation_policy import FIELD, _catalog, deferred_supplier_ids
    from fastapi import HTTPException

    pid = product.get("mezan_product_id")
    provider = str(product.get("salla_product_id") or "")
    variant = str(item.get("salla_variant_id") or "")
    if (product.get("raw_salla") or {}).get("customized_sku_quantity") is False:
        variant = ""
    token = "salla-opening-" + sha256(json.dumps([provider, variant], separators=(",", ":")).encode()).hexdigest()
    batch = digest([SOURCE, owner, token])
    rid = digest([SOURCE, owner, batch, 0])
    original = proof.get("quantity")
    if (not pid or not provider.isdigit() or product.get("archived") or product.get("deleted_at")
            or product.get("active") is False or product.get("user_id") != owner
            or item.get("product_id") != pid or item.get("mezan_product_id") != pid
            or item.get("item_type") != "product" or item.get("condition") != "good"
            or item.get("valuation_status") != PENDING or location.get("valuation_status")
            or item.get("lot_id") != rid or item.get("receipt_id") != rid
            or proof.get("_id") != rid or proof.get("id") != rid or proof.get("currency") != "SAR"
            or proof.get("source_line_id") != "0" or proof.get("source_id") != batch
            or not item.get("configuration_key") or not location.get("warehouse_id")
            or entry.get("_id") != batch or entry.get("id") != batch
            or any(r.get("user_id") != owner or r.get("recorded_by") != owner for r in (proof, entry))
            or not validate_insert(ENTRIES, entry, source=SOURCE, batches=ENTRIES)
            or not entry.get("request_hash") or not entry.get("preview_hash")
            or not remainder_matches(original, item.get("quantity"), spent)):
        return None
    result = entry.get("result") or {}
    if (result.get("batch_id") != batch or result.get("preview_hash") != entry["preview_hash"]
            or not isinstance(proof.get("inventory_identity"), dict)
            or not projected_evidence(location, dict(item, quantity=original), [proof])):
        return None
    cost = Decimal(proof["operational_unit_cost"])
    if not amount_matches(entry, proof, original, cost):
        return None
    policy = product.get(FIELD) or {}
    deferred = (item.get("purchase_configuration") or {}).get("deferred_option_ids") or []
    services = set()
    if policy or deferred:
        try:
            options = _catalog(product).get("options", [])
            if not _opening_policy_matches(policy, pid, product.get("salla_product_id"), options,
                                           item.get("purchase_configuration") or {}):
                return None
            services = set(deferred) & deferred_supplier_ids(policy, options)
        except (HTTPException, ValueError, KeyError, TypeError):
            return None
        if (policy.get("updated_by") != owner
                or not (set(deferred) - services).issubset({r["id"] for r in policy.get("options", []) if r.get("physical") is False})):
            return None
    if item.get("preparation_state") != ("requires_preparation" if deferred else "ready_complete"):
        return None
    return sorted(services), {"operational_unit_cost": format(cost, ".2f"),
            "operational_inventory_value": format(cost * int(item["quantity"]), ".2f"),
            "operational_currency": "SAR", "financial_effect": "none"}


async def releases(db, owner, locations, evidence):
    from accounting_writer_transition import COLLECTION, _validate
    from fastapi import HTTPException
    rows = [(loc, item) for loc in locations for item in (loc.get("occupancy") or {}).get("items") or []
            if isinstance(item, dict) and item.get("source_type") == SOURCE and item.get("valuation_status") == PENDING
            and item.get("item_type") == "product" and units(item.get("quantity"))]
    if not rows or len(rows) > 20000:
        return {}
    async def read(name, query, limit=20000, projection=None):
        cursor = db[name].find(query) if projection is None else db[name].find(query, projection)
        return await cursor.to_list(length=limit+1)
    writers = await read(COLLECTION, {"_id": owner}, 1)
    try:
        if len(writers) > 1 or _validate(owner, writers[0] if writers else None)["state"] != "legacy_active":
            return {}
    except HTTPException:
        return {}
    scope = {"user_id": owner}
    if await read("mz2_opening_inventory_initializations", scope, 1):
        return {}
    ids = {item.get("receipt_id") for _, item in rows}
    products = {item.get("product_id") for _, item in rows}
    if None in ids or None in products:
        return {}
    entries = await read(ENTRIES, {**scope, "_id": {"$in": list({i.get("source_id") for _, i in rows})}})
    catalog = await read("mezan_products_v2", {**scope, "mezan_product_id": {"$in": list(products)}})
    warehouses = await read("warehouse_locations_warehouses", scope)
    costs = await read("mz2_inventory_cost_states", scope)
    history = await read("mezan_inventory_reservations_v2", {**scope, "$or": [
        {"status": "consumed", "allocations.receipt_id": {"$in": list(ids)}},
        {"lifecycle_version": 1, "issued_allocations.receipt_id": {"$in": list(ids)}},
    ]})
    from inventory_reservation_lifecycle import issued_history
    history = [issued_history(hold) for hold in history]
    # The native bundle writer records consumption in units, without creating
    # an ordinary reservation. Do not reload frozen bundle expansions/costs.
    consumed_units = await read("mezan_component_consumption_units_v1", {**scope, "state": "consumed",
        "allocations.lot_id": {"$in": list(ids)}}, CONSUMED_UNIT_LIMIT, CONSUMED_UNIT_COLUMNS)
    if any(len(data) > 20000 for data in (entries, catalog, warehouses, costs, history)):
        return {}
    if len(consumed_units) > CONSUMED_UNIT_LIMIT:
        return {}
    from salla_stock_opening import physical_key, physical_allowed
    definitions = await read("mezan_bundle_definitions_v2", {**scope, "product_id": {"$in": list(products)}})
    keys = [physical_key(owner, p) for p in catalog if p.get("salla_product_id") and p.get("mezan_product_id")]
    reviews = await read("mezan_salla_opening_reviews_v1", {**scope, "_id": {"$in": keys}})
    if len(definitions) > 20000 or len(reviews) > 20000:
        return {}
    physical = {r["_id"]: r for r in reviews}
    blocked = {(c.get("inventory_identity") or {}).get("product_id") for c in costs}
    blocked.update(d.get("product_id") for d in definitions
                   if d.get("product_type") in ("bundle", "composite", "digital"))
    for p in catalog:
        raw = p.get("raw_salla") or {}
        kinds = {p.get("product_type"), p.get("type"), raw.get("type"), raw.get("product_type")}
        if kinds - {None, "", "product"} and not (p.get("salla_product_id") and p.get("mezan_product_id")
                and physical_allowed(p, {}, physical.get(physical_key(owner, p), {}))):
            blocked.add(p.get("mezan_product_id"))
    enabled = {w["id"] for w in warehouses if w.get("id") and w.get("status") != "disabled"}
    counts = Counter(p.get("mezan_product_id") for p in catalog)
    by_pid = {p["mezan_product_id"]: p for p in catalog if counts[p.get("mezan_product_id")] == 1 and p.get("mezan_product_id")}
    by_batch = {e["_id"]: e for e in entries}
    seen = Counter(i.get("receipt_id") for loc in locations for i in (loc.get("occupancy") or {}).get("items") or [] if isinstance(i, dict))
    spent = Counter()
    for reservation in history:
        for a in reservation.get("allocations") or []:
            rid = a.get("receipt_id")
            if rid not in ids:
                continue
            if (not units(a.get("quantity")) or not reservation.get("consumed_at")
                    or not reservation.get("consumed_batch_id") or not reservation.get("order_number")
                    or a.get("inventory_row_key") != "receipt:" + rid or (a.get("location_id"), rid) not in evidence):
                seen[rid] += 1
            else:
                spent[rid] += int(a["quantity"])
    if history:
        from customer_return_restock import EVENT, EVENTS, apply_credits
        credits = await read(EVENTS, {**scope, "event_type": EVENT, "receipt_id": {"$in": list(ids)}})
        if len(credits) > 20000:
            return {}
        apply_credits(credits, history, spent, seen)
    if not _add_consumed_product_units(consumed_units, owner, rows, ids, evidence, spent, seen):
        return {}
    result = {}
    for loc, item in rows:
        key = (loc.get("id"), item.get("receipt_id"))
        proofs = evidence.get(key, [])
        if (seen[key[1]] != 1 or len(proofs) != 1 or item.get("product_id") in blocked
                or loc.get("warehouse_id") not in enabled or loc.get("state") != "occupied"):
            continue
        value = candidate(owner, loc, item, proofs[0], by_batch.get(item.get("source_id"), {}),
                          by_pid.get(item["product_id"], {}), spent[key[1]])
        if value:
            from copy import deepcopy
            services, amounts = value
            result[key] = _Verified(amounts=amounts, supplier_service_ids=services, item=deepcopy(item), proof=deepcopy(proofs[0]),
                                    location=(loc.get("id"), loc.get("warehouse_id"), loc.get("state")))
    return result


def matches_snapshot(location, item, proof, authorization):
    return (isinstance(authorization, _Verified)
            and authorization["item"] == item and authorization["proof"] == proof
            and authorization["location"] == (location.get("id"), location.get("warehouse_id"), location.get("state")))


class _Verified(dict):
    """Only produced by the scoped loader, never from a stored positive flag."""
