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


async def accepted(db, owner, number, key, quantity):
    import fulfillment_v2_routes as f
    life = await db[f.COMPONENT_LIFECYCLES].find_one({"user_id": owner, "order_number": number}) or {}
    snap = (life.get("bundle_intake_snapshots") or {}).get(key) or {}
    if (not life.get("accepted") or life.get("retry_required") or life.get("cancelled")
            or life.get("bundle_financial_blocked") or not snap.get("leaves")
            or any(snap.get(k) for k in ("needs_selection", "operational_blocked", "missing_options",
                                        "unresolved_components", "option_answers"))
            or count(snap["sale_quantity"]) != quantity):
        conflict("stock_bundle_incomplete")
    plan = await db[PLANS].find_one({"user_id": owner, "order_id": number})
    if life["state"] == f.LEGACY_COMPONENT_COHORT and not plan:
        if not await f.legacy_component_cohort(db, user_id=owner, order_number=number):
            conflict("stock_bundle_changed")
        return snap, None
    if (not plan or plan.get("_id") != life.get("plan_id") or plan.get("state") != "accepted"
            or plan.get("reconciliation_required")):
        conflict("stock_bundle_changed")
    await f.assert_component_execution(db, user_id=owner, order_number=number, plan=plan)
    units = await db[UNITS].find({"user_id": owner, "plan_id": plan["_id"], "order_id": number,
        "order_line_id": key, "state": {"$ne": "released"}}).to_list(quantity+1)
    units.sort(key=lambda u: u["unit_index"])
    if ([u["unit_index"] for u in units] != list(range(1, quantity+1))
            or any(u["state"] != "reserved" or u.get("bundle_revision") != snap["revision"] for u in units)):
        conflict("stock_bundle_changed")
    return snap, units


def checked_parts(snap, unit):
    leaves = {leaf["leaf_id"]: leaf for leaf in unit["bundle_leaves"]}
    expected = {leaf["leaf_id"]: leaf for leaf in snap["leaves"]}
    if (not leaves or leaves.keys() != expected.keys() or len(expected) != len(snap["leaves"])
            or len(leaves) != len(unit["bundle_leaves"])):
        conflict("stock_bundle_changed")
    remaining = {}
    for key, leaf in leaves.items():
        if (leaf["kind"] != "product" or not leaf.get("track_inventory") or leaf.get("customization")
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
        yield leaves[key], part, amount
    if any(remaining.values()):
        conflict("stock_bundle_incomplete")


async def prepare(db, owner, number, source, rows):
    from fulfillment_v2_routes import PRODUCTS
    from operational_balance_inventory import image_url
    key, qty = source["order_line_id"], positive(source["quantity"])
    snap, units = await accepted(db, owner, number, key, qty)
    normalized = bundle_option_line(source)
    if (snap["line_fingerprint"] != line_fingerprint(source)
            or source.get("custom_fields") or selected_ids(normalized) != snap["selected_options"]
            or len(normalized["options_raw"]) != len(snap["selected_options"])):
        conflict("stock_bundle_changed")
    legacy = units is None
    if legacy:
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
            picks.extend([dict(sale_index=unit["unit_index"], location_id=row["location_id"],
                warehouse_id=row["warehouse_id"], receipt_id=row["receipt_id"], sku=leaf.get("sku"),
                product_name=leaf["name"], image_url=photo)] * amount)
    return dict(bundle_picks=picks, bundle_holds=holds, bundle_ready=True,
                bundle_unit_proof=None if legacy else proof(units))


def proof(units):
    return _digest([[u["_id"], u["allocations"], u["bundle_leaves"]] for u in units])


async def places(db, owner, number, line, decision):
    key = line["order_item_id"]
    snap, units = await accepted(db, owner, number, key, positive(line["quantity"]))
    from fulfillment_v2_routes import LOCATIONS, _inventory_rows, _load_inventory_evidence
    from purchase_receiving_service import same_identity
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
