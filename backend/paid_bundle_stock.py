"""Project the accepted bundle into the existing stock file, never sell its parent twice."""
from decimal import Decimal

from bundle_fulfillment_v2 import (allocate_leaves, bundle_option_line, identity,
                                   selected_ids, PLANS, UNITS, _digest)
from order_cost_authority import line_fingerprint
from stock_order_files import conflict, locations, positive


def count(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or not 0 < amount <= 10000 or amount != int(amount):
        conflict("stock_bundle_quantity")
    return int(amount)


async def accepted(db, owner, number, key, quantity, *, consumed=False):
    import fulfillment_v2_routes as f
    life = await db[f.COMPONENT_LIFECYCLES].find_one({"user_id": owner, "order_number": number}) or {}
    snap = (life.get("bundle_intake_snapshots") or {}).get(key) or {}
    if (not life.get("accepted") or life.get("retry_required") or life.get("cancelled")
            or life.get("bundle_financial_blocked") or not snap.get("leaves")
            or (snap.get("option_answers") and not snap.get("supplier_base_leaf"))
            or any(snap.get(k) for k in ("needs_selection", "operational_blocked", "missing_options",
                                        "unresolved_components",))
            or count(snap["sale_quantity"]) != quantity):
        conflict("stock_bundle_incomplete")
    plan = await db[PLANS].find_one({"user_id": owner, "order_id": number})
    if life["state"] == f.LEGACY_COMPONENT_COHORT and not plan:
        if not await f.legacy_component_cohort(db, user_id=owner, order_number=number):
            conflict("stock_bundle_changed")
        return snap, None
    if (snap.get("supplier_base_leaf") or not plan or plan.get("_id") != life.get("plan_id") or plan.get("state") != "accepted"
            or plan.get("reconciliation_required")):
        conflict("stock_bundle_changed")
    await f.assert_component_execution(db, user_id=owner, order_number=number, plan=plan)
    units = await db[UNITS].find({"user_id": owner, "plan_id": plan["_id"], "order_id": number,
        "order_line_id": key, "state": {"$ne": "released"}}).to_list(quantity+1)
    units.sort(key=lambda u: u["unit_index"])
    if ([u["unit_index"] for u in units] != list(range(1, quantity+1))
            or any(u["state"] != ("consumed" if consumed else "reserved")
                   or u.get("bundle_revision") != snap["revision"] for u in units)):
        conflict("stock_bundle_changed")
    return snap, units


def packing(snap):
    """Only explicitly authorized, frozen in-house product bindings. No name inference."""
    instructions = []
    for leaf in snap["leaves"]:
        if leaf["kind"] != "resource":
            continue
        decisions = [d for d in snap.get("component_decisions", [])
                     if d.get("resource_id") == leaf["resource_id"] and d.get("use") is True]
        paths = [d["path"] + ["product_resource:" + d["binding_id"]] for d in decisions]
        if (not decisions or not leaf.get("name") or leaf.get("sourcing_mode") != "stock"
                or not leaf.get("track_inventory") or leaf.get("unit_cost") is None
                or sorted(paths) != sorted(leaf["paths"])
                or sum(count(d["quantity"]) for d in decisions) != count(leaf["quantity"])):
            conflict("stock_bundle_requires_review")
        for d in decisions:
            policy = d["policy"]
            if (d["status"] != "used" or d["binding_kind"] != "product_resource"
                    or policy.get("cost_treatment") != "independent" or policy.get("assembly_origin") != "inhouse"
                    or not str(policy.get("evidence_ref", "")).startswith("[packing-only-v1] ")):
                conflict("stock_bundle_requires_review")
        instructions.append(f'{leaf["name"]} × {count(leaf["quantity"])}')
    return instructions


def checked_parts(snap, unit):
    leaves = {leaf["leaf_id"]: leaf for leaf in unit["bundle_leaves"]}
    expected = {leaf["leaf_id"]: leaf for leaf in snap["leaves"]}
    if (not leaves or leaves.keys() != expected.keys() or len(expected) != len(snap["leaves"])
            or len(leaves) != len(unit["bundle_leaves"])):
        conflict("stock_bundle_changed")
    remaining = {}
    for key, leaf in leaves.items():
        if (leaf["kind"] not in ("product", "resource") or leaf["kind"] != expected[key]["kind"]
                or not leaf.get("track_inventory") or leaf.get("customization")
                or leaf.get("source_override") or leaf.get("supplier_receiving_channel")
                or leaf["sourcing_mode"] not in ("auto", "stock") or leaf["state"] != "reserved"
                or identity(leaf) != identity(expected[key]) or count(leaf["quantity"]) != count(expected[key]["quantity"])):
            conflict("stock_bundle_requires_review")
        remaining[key] = count(leaf["quantity"])
    for part in unit["allocations"]:
        key = part.get("bundle_leaf_id")
        if (key not in leaves or part.get("sourcing_mode", leaves[key]["sourcing_mode"]) != "stock"
                or part.get("inventory_identity") != identity(leaves[key])):
            conflict("stock_bundle_requires_review")
        amount = count(part["quantity"])
        remaining[key] -= amount
        if leaves[key]["kind"] == "product":
            yield leaves[key], part, amount
    if any(remaining.values()):
        conflict("stock_bundle_incomplete")


async def prepare(db, owner, number, source, rows, *, approved=False):
    from fulfillment_v2_routes import PRODUCTS
    from operational_balance_inventory import image_url
    key, qty = source["order_line_id"], positive(source["quantity"])
    snap, units = await accepted(db, owner, number, key, qty)
    from bundle_fulfillment_v2 import option_answers
    base = snap.get("supplier_base_leaf")
    if base and (not approved or units is not None):
        conflict("stock_bundle_requires_review")
    normalized = bundle_option_line(source)
    if (snap["line_fingerprint"] != line_fingerprint(source)
            or source.get("custom_fields") or selected_ids(normalized) != snap["selected_options"]
            or option_answers(normalized) != snap.get("option_answers", {})
            or len(normalized["options_raw"]) != len(snap["selected_options"]) + len(option_answers(normalized))):
        conflict("stock_bundle_changed")
    instructions = packing(snap)
    legacy = units is None
    if legacy:
        # Only before component cutover. Native units keep every material allocation.
        snap = {**snap, "leaves": [l for l in snap["leaves"] if l["kind"] != "resource" and l["leaf_id"] != base]}
        # These rows already exclude component holds and other orders. Share
        # the remaining budget with ordinary lines and subsequent sets.
        lots = [dict(item=r["eligibility_identity"], available=Decimal(str(r["remaining"])),
                     location_id=r["location_id"], lot_id=r["receipt_id"])
                for r in rows if r["remaining"] > 0 and r["receipt_id"] and not r.get("supplier_service_ids")]
        lots.sort(key=lambda r: (r["location_id"], r["lot_id"]))
        units = []
        for i in range(1, qty+1):
            leaves, parts = await allocate_leaves(db, owner, snap["leaves"], lots,
                                                unit_id=_digest([owner, number, key, i]))
            units.append(dict(unit_index=i, bundle_leaves=leaves, allocations=parts))
    picks, holds, products = [], [], {}
    for unit in units:
        first = len(picks)
        for leaf, part, amount in checked_parts(snap, unit):
            matches = [r for r in rows if r["location_id"] == part["location_id"] and r["receipt_id"] == part["lot_id"]]
            if len(matches) != 1 or matches[0]["eligibility_reason"] or matches[0].get("supplier_service_ids"):
                conflict("stock_bundle_ineligible")
            row = matches[0]
            pid = identity(leaf)["salla_product_id"]
            if pid not in products:
                products[pid] = await db[PRODUCTS].find_one({"user_id": owner, "salla_product_id": pid,
                    "mezan_product_id": identity(leaf)["product_id"]}) or {}
            child = products[pid]
            if (not child or child.get("active") is False or child.get("archived") or child.get("deleted")
                    or child.get("deleted_at") or not leaf.get("name") or len(picks)+amount > 10000):
                conflict("stock_bundle_product")
            try:
                photo = image_url(child.get("main_image"))
            except ValueError:
                photo = None
            if not photo:
                conflict("stock_bundle_product")
            if legacy:
                if row["remaining"] < amount:
                    conflict("stock_bundle_shortage")
                row["remaining"] -= amount
                alloc = {k: row[k] for k in ("location_id", "warehouse_id", "receipt_id", "item_index", "configuration_key")}
                alloc.update(inventory_row_key=row["key"], quantity=amount)
                holds.append(dict(order_item_id="bundle:"+part["id"], quantity=amount,
                    salla_product_id=pid, mezan_product_id=child["mezan_product_id"], sku=leaf.get("sku"),
                    requires_branch_inventory=True, inventory_available=True, inventory_allocations=[alloc],
                    warehouse_ids=[row["warehouse_id"]], inventory_configuration_keys=[row["configuration_key"]]))
            picks.extend(dict(sale_index=unit["unit_index"], location_id=row["location_id"],
                warehouse_id=row["warehouse_id"], receipt_id=row["receipt_id"], sku=leaf.get("sku"),
                product_name=leaf["name"], image_url=photo) for _ in range(amount))
        if len(picks) == first:
            conflict("stock_bundle_incomplete")
        if instructions:
            picks[first]["packing"] = "، ".join(instructions)
    return dict(bundle_picks=picks, bundle_holds=holds, bundle_ready=True,
                **({"supplier_base_leaf": base} if base else {}),
                bundle_unit_proof=None if legacy else proof(units),
                allocation_proof=None if legacy else allocation_proof(units))


def allocation_proof(units):
    # Consumption annotates cost and state. The physical inputs must not change.
    return _digest([[u["_id"], u["unit_index"], u["allocations"],
                     [[l["leaf_id"], identity(l), l["quantity"], l["sourcing_mode"]]
                      for l in u["bundle_leaves"]]] for u in units])


async def verify_issue(db, owner, number, line):
    _, units = await accepted(db, owner, number, line["order_item_id"], positive(line["quantity"]), consumed=True)
    if (not units or allocation_proof(units) != line.get("allocation_proof")
            or any(not u.get("consumed_at") or not u.get("bundle_leaves")
                   or any(l["state"] != "consumed" or count(l["consumed_quantity"]) != count(l["quantity"])
                          for l in u["bundle_leaves"]) for u in units)):
        conflict("stock_bundle_issue_changed")


def proof(units):
    return _digest([[u["_id"], u["allocations"], u["bundle_leaves"]] for u in units])


async def places(db, owner, number, line, decision):
    key = line["order_item_id"]
    snap, units = await accepted(db, owner, number, key, positive(line["quantity"]))
    from fulfillment_v2_routes import LOCATIONS, _inventory_rows, _load_inventory_evidence
    from purchase_receiving_service import same_identity
    if snap.get("supplier_base_leaf") != line.get("supplier_base_leaf"):
        conflict("stock_split_changed")
    ids = {p["location_id"] for p in line["bundle_picks"]}
    docs = await db[LOCATIONS].find({"user_id": owner, "id": {"$in": list(ids)}}).to_list(len(ids)+1)
    rows = _inventory_rows(docs, await _load_inventory_evidence(db, owner, docs))
    by_lot = {(r["location_id"], r["receipt_id"]): r for r in rows if r["receipt_id"]}
    if len(by_lot) != sum(bool(r["receipt_id"]) for r in rows):
        conflict("stock_bundle_changed")
    actual = []
    if units is None:
        if line.get("bundle_unit_proof") or not line.get("bundle_holds"):
            conflict("stock_bundle_changed")
        for hold in line["bundle_holds"]:
            for part in hold["inventory_allocations"]:
                row = by_lot.get((part["location_id"], part["receipt_id"]))
                if (not row or row["eligibility_reason"] or row["eligibility_identity"] != part["eligibility_identity"]
                        or row["remaining"] < part["quantity"]):
                    conflict("stock_bundle_changed")
                row["remaining"] -= part["quantity"]
            actual.extend(await locations(db, owner, number, hold, decision))
    else:
        if line.get("bundle_holds") or proof(units) != line.get("bundle_unit_proof"):
            conflict("stock_bundle_changed")
        if packing(snap):
            from stock_component_consumption_service import _plan_deductions
            await _plan_deductions(db, owner, [p for u in units for p in u["allocations"]])
        for unit in units:
            for leaf, part, amount in checked_parts(snap, unit):
                row = by_lot.get((part["location_id"], part["lot_id"]))
                if (not row or row["eligibility_reason"] or row["on_hand"] < amount
                        or not same_identity(row["eligibility_identity"], identity(leaf))):
                    conflict("stock_bundle_changed")
                row["on_hand"] -= amount
                loc = next(d for d in docs if d["id"] == part["location_id"])
                cabinet = str(loc.get("cabinet_number") or loc.get("cabinet_code") or "").strip()
                if not cabinet or loc.get("active") is False:
                    conflict("stock_cabinet_missing")
                actual.extend([dict(location_id=loc["id"], warehouse_id=loc["warehouse_id"],
                    display_code=loc.get("display_code") or loc.get("code") or cabinet, cabinet_number=cabinet)] * amount)
    if len(actual) != len(line["bundle_picks"]) or any(
            p["location_id"] != a["location_id"] or p["warehouse_id"] != a["warehouse_id"]
            for p, a in zip(line["bundle_picks"], actual)):
        conflict("stock_bundle_changed")
    return [{**p, **a} for p, a in zip(line["bundle_picks"], actual)]


async def review_projection(db, owner, number, decision, items):
    """After signed review, use only frozen physical sets. Keep supplier work on its own route."""
    from fulfillment_v2_routes import COMPONENT_LIFECYCLES
    life = await db[COMPONENT_LIFECYCLES].find_one({"user_id": owner, "order_number": number}) or {}
    snapshots = life.get("bundle_intake_snapshots") or {}
    states = {i["order_item_id"]: i for i in items}
    for row in decision["lines"]:
        if not row.get("bundle"):
            continue
        key = row["order_item_id"]
        snap = snapshots.get(key) or {}
        if snap.get("supplier_base_leaf"):
            continue
        if (not snap.get("leaves") or row.get("bundle_supplier") or row.get("forcing_services")
                or states[key].get("preparation_route") not in (None, "", "direct_assembly")
                or any(leaf.get("sourcing_mode") == "supplier" or leaf.get("customization")
                       or leaf.get("current_product_reference") for leaf in snap["leaves"])):
            return False
    return True


def split_base(snap):
    """One supplier-made base per sale, explicitly authorized by a service policy.

    The supplier line keeps its original commercial identity. It never receives
    the separately reserved child. A quoted service is not an invoice.
    """
    root = snap["product_id"]
    meta = snap["frozen_definitions"][root]["catalog_metadata"]
    policies = (meta.get("profile") or {}).get("composition_components") or {}
    marked = [b for b in meta.get("options", []) if str((policies.get(
        "option_resource:" + str(b.get("id"))) or {}).get("evidence_ref") or "").startswith("[supplier-base-v1] ")]
    if not marked:
        return
    if (len(marked) != 1 or snap["schema_version"] != 2 or snap.get("reporting_cost")
            or snap.get("needs_selection") or snap.get("missing_options")):
        conflict("stock_split_policy")
    link = marked[0]
    policy = policies["option_resource:" + str(link["id"])]
    resource = meta["resources"][link["resource_id"]]
    bases = [l for l in snap["leaves"] if l.get("current_product_reference")]
    children = [l for l in snap["leaves"] if l["kind"] == "product" and not l.get("current_product_reference")]
    if (len(bases) != 1 or bases[0]["product_id"] != root or count(bases[0]["quantity"]) != 1
            or bases[0]["sourcing_mode"] != "auto" or bases[0].get("supplier_id")
            or len(children) != 1 or children[0]["product_id"] == root or count(children[0]["quantity"]) != 1
            or children[0].get("customization") or children[0]["sourcing_mode"] not in ("auto","stock")
            or any(l["kind"] not in ("product","resource") for l in snap["leaves"])
            or resource.get("kind") != "service" or resource.get("track_inventory") is not False
            or policy.get("assembly_origin") != "supplier" or policy.get("cost_treatment") != "independent"):
        conflict("stock_split_policy")
    packing(snap)
    values = [s["value_id"] for s in snap["selected_options"] if s["option_id"] == str(link["option_id"])]
    if len(values) != 1:
        conflict("stock_split_choice")
    service = values[0] == str(link["value_id"])
    pending = snap["unresolved_components"]
    if len(pending) != int(service):
        conflict("stock_split_service")
    if service:
        d = pending[0]
        if (d["reason"] != "supplier_component_execution_required" or d["binding_kind"] != "option_resource"
                or d["product_id"] != root or d["binding_id"] != link["id"] or d["policy"] != policy
                or d["resource_id"] != link["resource_id"] or d["unit_cost"] is None or count(d["quantity"]) != 1):
            conflict("stock_split_service")
        d["status"] = "supplier_pending"
        snap["supplier_service"] = d
        snap["unresolved_components"] = []
        for decision in snap["component_decisions"]:
            if decision.get("reason") == d["reason"] and decision.get("binding_id") == d["binding_id"]:
                decision.update(status="supplier_pending")
    snap["supplier_base_leaf"] = bases[0]["leaf_id"]
    snap["historical_cost_verified"] = False


def split_tasks(owner, number, key, projected, state, tasks):
    if state.get("supplier_export") is False or state.get("preparation_route") not in (None, "", "supplier_file"):
        conflict("stock_split_route")
    state.update(supplier_export=True, preparation_route="supplier_file", supplier_base_leaf=projected["supplier_base_leaf"])
    for pick in projected["bundle_picks"]:
        task_id = "op:" + _digest([owner, number, key, pick["sale_index"], "stock-child"])[:32]
        if any(t.get("operational_item_id") == task_id for t in tasks):
            conflict("stock_split_duplicate")
        pick["stock_task"] = task_id
        tasks.append(dict(operational_item_id=task_id, source_order_item_id=key, item_type="internal_operational",
            name=pick["product_name"], quantity=1, image_url=pick["image_url"], preparation_status="pending",
            linked_specs=[], blocks_order_completion=True, supplier_export=False, salla_product=False,
            financial_item=False, inventory_item=False, mezan_only=True))


SUPPLIER_SPEC = dict(spec_key="supplier_base_only", name="نطاق المورد",
    value="المنتج الأساسي فقط، قطع المخزون منفصلة", text="نطاق المورد — المنتج الأساسي فقط، قطع المخزون منفصلة")


async def approved_supplier_base(db, owner, number, key, *, selections=None):
    """Both catalog and assignment require the same durable local approval and child holds."""
    from review_local_policy import WORKFLOWS, OPERATIONS, LOCAL_COMPLETION_MODE
    from stock_order_files import verify
    from order_engine.repository import MongoOrderRepository
    from order_engine.service import get_order
    selector = {"user_id": owner, "order_number": number}
    w = await db[WORKFLOWS].find_one({**selector, "completion_mode": LOCAL_COMPLETION_MODE, "stock_route":"mixed"})
    if not w:
        return False
    op = await db[OPERATIONS].find_one({**selector, "_id":w.get("review_completion_operation_id"),
        "state":"completed", "completion_mode":LOCAL_COMPLETION_MODE, "superseded_by":{"$exists":False}})
    if not op:
        return False
    def row(doc):
        matches = [i for i in doc["items"] if i["order_item_id"] == key]
        return matches[0] if len(matches) == 1 else {}
    state = row(w)
    if (not state.get("supplier_base_leaf") or state.get("supplier_export") is not True
            or state.get("preparation_route") != "supplier_file" or not state.get("stock_pick")
            or any(state.get(k) != row(op).get(k) for k in (
                "stock_locations","quantity","supplier_base_leaf","preparation_route","supplier_export","stock_pick"))):
        return False
    order = await get_order(MongoOrderRepository(db), user_id=owner, order_number=number)
    if not order:
        return False
    await verify(db, w, order)
    if selections is not None:
        item = next(i for i in order.items if i.order_item_id == key)
        seen = set()
        for selection in selections:
            indices = selection.get("unit_indices")
            if (SUPPLIER_SPEC not in (selection.get("file_spec_fields") or [])
                    or str(selection.get("product_id")) != str(item.product_id)
                    or not isinstance(indices, list) or not indices
                    or type(selection.get("quantity")) is not int or len(indices) != selection["quantity"]
                    or any(type(i) is not int or not 1 <= i <= positive(item.quantity) for i in indices)
                    or len(set(indices)) != len(indices) or seen.intersection(indices)):
                conflict("stock_split_selection_changed")
            seen.update(indices)
    return True
