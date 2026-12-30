"""Owner-only policy. No provider, stock or ledger writes."""
from datetime import datetime, timezone

from option_preparation_plan import ROUTES
from product_inventory_rules import normalize_specification_name, normalize_specification_text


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
        if option.get("stock_count_variant"):
            rule = {"route": "direct_assembly", "physical": True}
        if (not key or not name or name in names or not isinstance(rule, dict)
                or rule.get("route") not in ROUTES or type(rule.get("physical")) is not bool
                or (option.get("stock_identity") and not rule["physical"])):
            raise ValueError("option")
        names.add(name)
        values = [{"id": str(v["id"]), "text": normalize_specification_text(v["name"])}
                  for v in option.get("values") or []]
        result.append(dict(id=key, name=name, route=rule["route"], physical=rule["physical"],
                           values=values))
    if len({r["id"] for r in result}) != len(result) or set(rules) - {r["id"] for r in result}:
        raise ValueError("catalog")
    return dict(default_route=payload["default_route"], options=result)


def _catalog(row):
    from operational_purchase_metadata import _products
    from operational_balance_store import fail
    products = _products([row], opening_cached_options=True, salla_review=True)
    if len(products) != 1 or products[0].get("configuration_issues"):
        fail("preparation_catalog", "تعذر التحقق من خيارات المنتج.", 409)
    return products[0]

def _matching_policy(saved, token, legacy_token, options):
    """An unchanged, already-ready stock variant remains valid across the UI flag addition."""
    if saved.get("token") == token:
        return True
    if not legacy_token or saved.get("token") != legacy_token:
        return False
    rules = {row["id"]: row for row in saved.get("options", [])}
    return all(rules.get(option["id"], {}).get("route") == "direct_assembly"
               and rules[option["id"]].get("physical") is True
               for option in options if option.get("stock_count_variant"))


def _policy_tokens(product_id, salla_id, options):
    from operational_balance_store import digest
    token = digest([product_id, salla_id, options])
    if not any(option.get("stock_count_variant") for option in options):
        return token, None
    legacy = [{key: value for key, value in option.items() if key != "stock_count_variant"}
              for option in options]
    return token, digest([product_id, salla_id, legacy])


async def policy(db, user, product_id, payload=None):
    from inventory_option_policy import _product, _selector, PRODUCTS
    from operational_opening_inventory import owner_actor
    from operational_balance_store import fail

    owner = (await owner_actor(db, user))["id"]
    row = await _product(db, owner, product_id)
    options = _catalog(row).get("options", [])
    token, legacy_token = _policy_tokens(product_id, row.get("salla_product_id"), options)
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
    current = old if _matching_policy(old, token, legacy_token, options) else {}
    rules = {r["id"]: dict(route=r["route"], physical=r["physical"])
             for r in current.get("options", [])}
    for option in options:
        if option.get("stock_count_variant"):
            rules[option["id"]] = {"route": "direct_assembly", "physical": True}
    return dict(options=options, token=token, revision=revision, stale=bool(old and not current),
                default_route=current.get("default_route"), rules=rules)


def deferred_supplier_ids(policy, catalog):
    """Only explicit, deferrable personalization. Never a stock dimension."""
    from option_preparation_plan import SUPPLIER
    permitted = {opt["id"] for opt in catalog
                 if opt.get("inventory_role") == "customization"
                 and opt.get("defer_allowed") is True and opt.get("stock_identity") is False
                 and not opt.get("stock_count_variant") and not opt.get("role_locked")}
    return {r["id"] for r in policy.get("options", [])
            if r["id"] in permitted and r.get("physical") is True and r.get("route") == SUPPLIER}


def resolve(policy, specs, ids, quantity, stock, *, variant_id=None):
    """Prefer an exact finished item. Only a certified raw lot can defer physical work."""
    from option_preparation_plan import SUPPLIER
    from product_inventory_rules import canonical_specifications

    product_ids = set(ids.values()) - {None, ""}
    raw = [r for r in stock if r.get("supplier_service_ids")
           and product_ids.intersection(r.get("partial_product_ids") or ())]
    if not raw:
        return _resolve(policy, specs, ids, quantity, stock)
    ordinary = [r for r in stock if not r.get("supplier_service_ids")]
    selected = canonical_specifications(specs)
    service_ids = {r["id"] for r in policy["options"]
                   if r["id"] in policy.get("_deferred_supplier_ids", ())
                   and r["name"] in selected and selected[r["name"]].strip()}
    if not service_ids:
        raise ValueError("review_stock")
    exact = _resolve(policy, specs, ids, quantity, ordinary)
    if exact["stock_quantity"] == quantity:
        return exact
    if exact["covered"]:
        raise ValueError("mixed_work")
    # Reuse the order-only work planner for this lot only. Preserve original
    # customer specs and the stored policy for ready items and service billing.
    eligible = [r for r in raw if set(r["supplier_service_ids"]) == service_ids
                and (not variant_id or r.get("salla_variant_id") == str(variant_id))]
    projected = dict(policy, options=[dict(r, physical=False) if r["id"] in service_ids else r
                                      for r in policy["options"]])
    plan = _resolve(projected, specs, ids, quantity, eligible)
    if (not plan["covered"] or plan["stock_quantity"] != quantity or plan["route"] != SUPPLIER):
        raise ValueError("review_stock")
    return dict(plan, supplier_service_ids=sorted(service_ids))


def _resolve(policy, specs, ids, quantity, stock):
    """Reserve a contiguous prefix of ready units and export only the suffix.
    Combinations requiring independent internal and supplier work stop review.
    """
    from option_preparation_plan import declined_order_option, plan_options, INTERNAL, SUPPLIER
    from product_inventory_rules import canonical_specifications

    by_name = {o["name"]: o for o in policy["options"]}
    selected, physical = [], {}
    for name, value in canonical_specifications(specs).items():
        if name not in by_name:
            raise ValueError("unknown_option")
        opt = by_name[name]
        if declined_order_option(opt, value):
            continue
        selected.append(dict(id=opt["id"], name=name, value=value))
        if opt["physical"]:
            physical[name] = value
    line = dict(**ids, quantity=quantity, selected_options=selected,
                physical_specifications=physical, default_route=policy["default_route"],
                rules={o["id"]: o for o in policy["options"]})
    from inventory_option_configuration import configuration_specifications
    config = {"selections": [], "inputs": []}
    for name, value in physical.items():
        opt = by_name[name]
        if opt.get("values"):
            matches = [v["id"] for v in opt["values"] if v["text"] == value]
            if len(matches) != 1:
                raise ValueError("ambiguous_value")
            config["selections"].append({"option_id": opt["id"], "value_id": matches[0]})
        else:
            config["inputs"].append({"option_id": opt["id"], "value": value})
    stable = canonical_specifications(configuration_specifications(config))
    pending_allowed = {o["id"] for o in policy["options"] if not o["physical"]}
    matching = []
    product_ids = set(ids.values()) - {None, ""}
    for row in stock:
        if product_ids.isdisjoint(row.get("partial_product_ids") or ()):
            continue
        snapshot = row.get("purchase_configuration")
        if isinstance(snapshot, dict) and "deferred_option_ids" in snapshot:
            if canonical_specifications(row.get("specifications")) != stable:
                continue
            deferred = set(snapshot["deferred_option_ids"])
            if deferred and not deferred.issubset(pending_allowed):
                continue
            exact = dict(row, specifications=physical)
            if (deferred and snapshot.get("state") == "raw"
                    and row.get("preparation_state") == "requires_preparation"):
                exact["preparation_state"] = "ready_complete"
            matching.append(exact)
        else:
            matching.append(row)
    plan = plan_options([line], matching)[0]
    parts = plan["parts"]
    if plan["review_required"] or not parts:
        raise ValueError(plan.get("reason") or "review_stock")
    covered = sum(p["quantity"] for p in parts if p.get("inventory_row_key"))
    split = 0 < covered < quantity
    if split and (parts[-1]["route"] != SUPPLIER or any(
            p["route"] != "direct_assembly" for p in parts[:-1])):
        raise ValueError("mixed_work")
    route = parts[-1]["route"]
    if (not covered and policy["default_route"] == "direct_assembly"
            and not any(o["physical"] and o["route"] != "direct_assembly"
                        and o["name"] in physical for o in policy["options"])):
        raise ValueError("review_stock")
    if covered and not split and route == SUPPLIER:
        from stock_order_files import enabled
        if not enabled():
            raise ValueError("external_work_on_stock")
    active_names = {option["name"] for option in selected}
    if route == SUPPLIER and any(o["route"] == INTERNAL for o in by_name.values()
                                 if o["name"] in active_names and not o["physical"]):
        raise ValueError("mixed_work")
    return dict(route=route, physical=physical, covered=bool(covered),
                stock_quantity=int(covered), direct_prefix=int(covered) if split else 0,
                keys=[p["inventory_row_key"] for p in parts if p.get("inventory_row_key")],
                stable=stable, allowed_deferred=sorted(pending_allowed),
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
                     for i in range(1, (int(quantity) if route in (READY, INTERNAL) else result["direct_prefix"]) + 1)
                 ])
    if route != INTERNAL:
        state["assigned_employee_id"] = None


async def current_policy(db, owner, product):
    from inventory_option_policy import _product
    row = await _product(db, owner, product["mezan_product_id"])
    saved = row.get(FIELD) or {}
    options = _catalog(row).get("options", [])
    token, legacy_token = _policy_tokens(row["mezan_product_id"], row.get("salla_product_id"), options)
    if not _matching_policy(saved, token, legacy_token, options) or row.get("salla_product_id") != product.get("salla_product_id"):
        raise ValueError("stale_catalog")
    return dict(saved, _deferred_supplier_ids=sorted(deferred_supplier_ids(saved, options))
                if saved.get("updated_by") == owner else [])


def allocation_rows(plan, rows, ids):
    """Recheck the original stock keys. Only project verified rows onto
    the order signature for the existing allocator. Keep receipt proof intact.
    """
    from product_inventory_rules import canonical_specifications
    candidates = []
    for row in rows:
        if (row["key"] not in plan["keys"] or not row.get("partial_product_ids")
                or not ids.issuperset(row["partial_product_ids"])):
            continue
        config = row.get("purchase_configuration") or {}
        required = set(plan.get("supplier_service_ids") or ())
        if required != set(row.get("supplier_service_ids") or ()):
            continue
        if required and (config.get("state") != "raw" or row.get("preparation_state") != "requires_preparation"
                         or not required.issubset(config.get("deferred_option_ids") or ())):
            continue
        specs = canonical_specifications(row.get("specifications"))
        if "deferred_option_ids" in config:
            if specs != plan["stable"]:
                continue
            pending = set(config["deferred_option_ids"])
            if not pending.issubset(plan["allowed_deferred"]):
                continue
            if pending and config.get("state") == "raw" and row.get("preparation_state") == "requires_preparation":
                row = dict(row, preparation_state="ready_complete")
        elif specs != plan["physical"]:
            continue
        if row.get("preparation_state") == "ready_complete":
            candidates.append(dict(row, specifications=plan["physical"]))
    return candidates


def resolve_review(policy, specs, ids, quantity, stock, *, variant_id, order_number,
                   item, state, tasks):
    """Keep independently tracked assembly work off a supplier personalization."""
    from option_preparation_plan import INTERNAL, SUPPLIER, READY, declined_order_option
    from product_inventory_rules import canonical_specifications
    from operational_balance_store import digest

    try:
        return resolve(policy, specs, ids, quantity, stock, variant_id=variant_id)
    except ValueError as error:
        if str(error) != "mixed_work" or tasks is None or quantity != 1:
            raise

    selected = canonical_specifications(specs)
    internal = {r["name"] for r in policy["options"]
                if r["route"] == INTERNAL and r["physical"] is False
                and r["name"] in selected and not declined_order_option(r, selected[r["name"]])}
    if not internal:
        raise ValueError("mixed_work")
    # Re-run the full inventory resolver. Never drop physical dimensions,
    # select a different variant or turn a partial allocation into a full one.
    projected = dict(policy, options=[
        dict(r, route=READY) if r["name"] in internal else r for r in policy["options"]])
    plan = resolve(projected, specs, ids, quantity, stock, variant_id=variant_id)
    if plan["route"] != SUPPLIER or plan["direct_prefix"]:
        raise ValueError("mixed_work")

    key = item.order_item_id
    linked = set()
    for task in tasks:
        if task.get("source_order_item_id") != key:
            continue
        for field in task.get("linked_specs") or []:
            name = normalize_specification_name(field.get("name"))
            if name not in internal:
                continue
            if (not task.get("operational_item_id") or task.get("supplier_export") is not False
                    or task.get("blocks_order_completion") is not True
                    or task.get("item_type") != "internal_operational"
                    or normalize_specification_text(field.get("value")) != selected[name]):
                raise ValueError("mixed_work")
            linked.add(name)

    # Use original display values, never manufacture a card from normalized text.
    pending = []
    for name, value in (getattr(item, "options_normalized", None) or {}).items():
        normalized = normalize_specification_name(name)
        if normalized not in internal - linked:
            continue
        if not isinstance(value, str) or normalize_specification_text(value) != selected[normalized]:
            raise ValueError("mixed_work")
        pending.append(dict(name=name, key=normalized, value=value))
    if len(pending) != len(internal - linked) or {p["key"] for p in pending} != internal - linked:
        raise ValueError("mixed_work")
    if pending:
        task_id = "op:" + digest([order_number, key, "internal-options"])[:32]
        if any(t.get("operational_item_id") == task_id for t in tasks):
            raise ValueError("mixed_work")
        tasks.append(dict(operational_item_id=task_id, source_order_item_id=key,
                          source_product_name=getattr(item, "name", None),
                          name="إضافات التجهيز الداخلي", quantity=1, linked_specs=pending,
                          item_type="internal_operational", preparation_status="pending",
                          blocks_order_completion=True, supplier_export=False,
                          financial_item=False, salla_product=False, mezan_only=True))
    state["supplier_export_excluded_spec_keys"] = sorted(
        set(state.get("supplier_export_excluded_spec_keys") or []) | internal)
    return plan
