"""Order-scoped preview. Call with owner-filtered rows after existing holds.
Never use a preview as a reservation or authority to export a supplier file.
"""
from math import isfinite
from product_inventory_rules import (canonical_specifications, normalize_specification_name,
                                     normalize_specification_text)

READY = "direct_assembly"
INTERNAL = "internal_preparation"
SUPPLIER = "supplier_file"
ROUTES = (READY, INTERNAL, SUPPLIER)


def declined_order_option(rule, value):
    """A declined yes/no add-on creates no work; physical choices remain exact.

    Require the saved two-choice catalogue, never guess from a text value or
    an option label. Older rules without that evidence retain their route.
    """
    choices = rule.get("values")
    if (rule.get("physical") is not False or not isinstance(choices, list)
            or len(choices) != 2 or any(not isinstance(row, dict)
                                      or not isinstance(row.get("text"), str)
                                      or not isinstance(row.get("id"), str)
                                      or not row["id"].strip() for row in choices)):
        return False
    if len({row["id"] for row in choices}) != 2:
        return False
    texts = {normalize_specification_text(row["text"]) for row in choices}
    selected = normalize_specification_text(value)
    return any(texts == {yes, no} and selected == no
               for yes, no in (("نعم", "لا"), ("yes", "no")))


def _units(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return False
    return isfinite(value) and value > 0 and int(value) == value


def plan_options(lines, stock_rows):
    """Policies keyed by stable option ID. Only explicitly designated
    order-only work (e.g. a gift card) is excluded from stock identity.
    Missing decisions block automatic routing. Exact units cover physical
    work, never outstanding order-only services.
    """
    pool = {}
    for row in stock_rows:
        key = row.get("key")
        if not key or key in pool:
            raise ValueError("ambiguous_inventory_row")
        pool[key] = dict(row)
    return [_line(line, pool) for line in lines]


def _line(line, pool):
    qty = line.get("quantity")
    ids = {str(line[k]) for k in ("salla_product_id", "mezan_product_id") if line.get(k)}
    base = line.get("default_route")
    review = {"review_required": True, "parts": []}
    if (line.get("bundle") or not ids or not _units(qty) or base not in ROUTES
            or not isinstance(line.get("selected_options"), list)):
        return review
    physical = {}
    pending = [READY]
    work = [base]
    seen = set()
    for opt in line["selected_options"]:
        oid = str(opt.get("id") or "")
        rule = (line.get("rules") or {}).get(oid, {})
        route = rule.get("route")
        name = normalize_specification_name(opt.get("name"))
        if (not oid or oid in seen or route not in ROUTES or not name
                or type(rule.get("physical")) is not bool):
            return review
        seen.add(oid)
        if declined_order_option(rule, opt.get("value")):
            continue
        if rule["physical"]:
            value = opt.get("value")
            if name in physical or not isinstance(value, str) or not value.strip():
                return review
            physical[name] = value
            work.append(route)
        else:
            pending.append(route)
    specs = canonical_specifications(physical)
    if not isinstance(line.get("physical_specifications"), dict) or specs != canonical_specifications(line["physical_specifications"]):
        return review
    parts = []
    valuation_hold = False
    remaining = int(qty)
    for key, row in pool.items():
        if (row.get("preparation_state") != "ready_complete" or not row.get("warehouse_id")
                or not row.get("partial_product_ids") or not ids.issuperset(row["partial_product_ids"])
                or not isinstance(row.get("specifications"), dict)
                or canonical_specifications(row["specifications"]) != specs):
            continue
        if row.get("eligibility_reason") == "inventory_valuation_reconciliation_required" and _units(row.get("on_hand")):
            valuation_hold = True
        if row.get("eligibility_reason") or not _units(row.get("remaining")):
            continue
        take = min(remaining, int(row["remaining"]))
        row["remaining"] -= take
        remaining -= take
        parts.append({"route": max(pending, key=ROUTES.index), "quantity": take,
                      "inventory_row_key": key, "reserved": False})
        if not remaining:
            break
    if remaining:
        if valuation_hold:
            for part in parts:
                pool[part["inventory_row_key"]]["remaining"] += part["quantity"]
            return {**review, "reason": "inventory_valuation_reconciliation_required"}
        route = max(work + pending, key=ROUTES.index)
        if route == READY:
            route = "review_shortage"
        parts.append({"route": route, "quantity": remaining})
    return {"review_required": any(p["route"] == "review_shortage" for p in parts),
            "parts": parts}
