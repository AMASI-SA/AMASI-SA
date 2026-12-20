"""Owner-only policy. No provider, stock or ledger writes."""
from datetime import datetime, timezone

from option_preparation_plan import ROUTES
from product_inventory_rules import normalize_specification_name


FIELD = "mezan_preparation_routes_v1"


def build_policy(options, payload):
    rules = payload.get("rules")
    if not isinstance(rules, dict) or payload.get("default_route") not in ROUTES:
        raise ValueError("route")
    result, names = [], set()
    for option in options:
        key = str(option.get("id") or "")
        name = normalize_specification_name(option.get("name"))
        rule = rules.get(key)
        if (not key or not name or name in names or not isinstance(rule, dict)
                or rule.get("route") not in ROUTES or type(rule.get("physical")) is not bool
                or (option.get("stock_identity") and not rule["physical"])):
            raise ValueError("option")
        names.add(name)
        result.append(dict(id=key, name=name, route=rule["route"], physical=rule["physical"]))
    if len({r["id"] for r in result}) != len(result) or len(result) != len(rules):
        raise ValueError("catalog")
    return dict(default_route=payload["default_route"], options=result)


async def policy(db, user, product_id, payload=None):
    from inventory_option_policy import _product, _catalog, _selector, PRODUCTS
    from operational_opening_inventory import owner_actor
    from operational_balance_store import digest, fail

    owner = (await owner_actor(db, user))["id"]
    row = await _product(db, owner, product_id)
    options = _catalog(row).get("options", [])
    token = digest([product_id, row.get("salla_product_id"), options])
    old = row.get(FIELD) or {}
    revision = old.get("revision", 0)
    if payload is not None:
        if payload.get("token") != token or payload.get("revision") != revision:
            fail("preparation_conflict", "تغيّرت الإعدادات أو الخيارات. افتح النافذة من جديد.", 409)
        try:
            saved = build_policy(options, payload)
        except ValueError:
            fail("preparation_invalid", "حدّد طريقة التجهيز وعلاقة كل خيار بالمخزون.", 422)
        saved.update(revision=revision + 1, token=token, updated_by=owner,
                     updated_at=datetime.now(timezone.utc).isoformat())
        selector = _selector(owner, row)
        selector[FIELD] = {"$eq": row[FIELD]} if FIELD in row else {"$exists": False}
        await owner_actor(db, user, owner)
        result = await db[PRODUCTS].update_one(selector, {"$set": {FIELD: saved}})
        if result.matched_count != 1:
            fail("preparation_conflict", "تغيّر المنتج أثناء الحفظ. أعد فتح الإعدادات.", 409)
        return {"ok": True, "revision": saved["revision"]}
    await owner_actor(db, user, owner)
    current = old if old.get("token") == token else {}
    return dict(options=options, token=token, revision=revision, stale=bool(old and not current),
                default_route=current.get("default_route"),
                rules={r["id"]: dict(route=r["route"], physical=r["physical"])
                       for r in current.get("options", [])})


def resolve(policy, specs, ids, quantity, stock):
    """Resolve a whole review line. The current workflow cannot represent
    multiple routes for one item, so ambiguous or mixed lines stop review.
    """
    from option_preparation_plan import plan_options, INTERNAL, SUPPLIER
    from product_inventory_rules import canonical_specifications

    by_name = {o["name"]: o for o in policy["options"]}
    selected, physical = [], {}
    for name, value in canonical_specifications(specs).items():
        if name not in by_name:
            raise ValueError("unknown_option")
        opt = by_name[name]
        selected.append(dict(id=opt["id"], name=name, value=value))
        if opt["physical"]:
            physical[name] = value
    line = dict(**ids, quantity=quantity, selected_options=selected,
                physical_specifications=physical, default_route=policy["default_route"],
                rules={o["id"]: o for o in policy["options"]})
    matching = [r for r in stock if not set(ids.values()).isdisjoint(r.get("partial_product_ids") or ())]
    plan = plan_options([line], matching)[0]
    parts = plan["parts"]
    if plan["review_required"] or not parts:
        raise ValueError("review_stock")
    covered = sum(p["quantity"] for p in parts if p.get("inventory_row_key"))
    if covered and covered != quantity:
        raise ValueError("partial_stock")
    route = parts[0]["route"]
    if covered and route == SUPPLIER:
        raise ValueError("external_work_on_stock")
    if route == SUPPLIER and any(o["route"] == INTERNAL for o in by_name.values()
                                 if o["name"] in specs and not o["physical"]):
        raise ValueError("mixed_work")
    return dict(route=route, physical=physical, covered=bool(covered),
                keys=[p["inventory_row_key"] for p in parts if p.get("inventory_row_key")],
                revision=policy["revision"])


def apply_route(state, result, order_number, item_id, quantity):
    import hashlib
    from option_preparation_plan import READY, INTERNAL, SUPPLIER
    route = result["route"]
    state.update(preparation_route=route, supplier_export=route == SUPPLIER,
                 preparation_status={READY: "awaiting_assembly", INTERNAL: "in_progress",
                                     SUPPLIER: "pending_file"}[route],
                 route_source="option_policy", option_plan=result,
                 direct_assembly_piece_ids=[
                     "direct_" + hashlib.sha256(
                         f"{order_number}:{item_id}:{i}".encode("utf-8")).hexdigest()[:32]
                     for i in range(1, int(quantity) + 1)
                 ] if route == READY else [])
    if route != INTERNAL:
        state["assigned_employee_id"] = None


async def current_policy(db, owner, product):
    from inventory_option_policy import _product, _catalog
    from operational_balance_store import digest
    row = await _product(db, owner, product["mezan_product_id"])
    saved = row.get(FIELD) or {}
    token = digest([row["mezan_product_id"], row.get("salla_product_id"),
                    _catalog(row).get("options", [])])
    if saved.get("token") != token or row.get("salla_product_id") != product.get("salla_product_id"):
        raise ValueError("stale_catalog")
    return saved
