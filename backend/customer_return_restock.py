"""Explicit physical confirmation on inspected returns, before inventory cutover.

Only ordinary consumed product allocations backed by native Salla opening lots.
The issue and its proof remain immutable. No accounting, pricing or Salla write.
"""
from collections import Counter
from contextvars import ContextVar
from decimal import Decimal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from accounting_module_contract import require_owner
from accounting_write_control import fresh_actor
from inventory_bin_occupancy import read_occupancy
from inventory_write_gate import admitted, root_db
from operational_atomic import operational_owner
from operational_salla_release import SOURCE, units
from purchase_receiving_service import now, stable_id
from standalone_inventory_warehouse import allows_standalone_entry

EVENT = "customer_return_restock"
EVENTS = "warehouse_location_events"
HOLDS = "mezan_inventory_reservations_v2"
READY = "ready_for_sellable_quantity_movement"
# Limit the new transactional capability to the exact server-built writes.
_authorized = ContextVar("return_restock_write", default=None)


class Restock(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    expected_version: int = Field(ge=1)
    order_item_id: str = Field(min_length=1, max_length=256)
    original_issue_id: str = Field(pattern=r"^inventory-issue:[0-9a-f]{64}$")
    receipt_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    location_id: str = Field(min_length=1, max_length=256)
    quantity: int = Field(gt=0, le=10**12)


def check(ok, code="return_restock_evidence_unresolved"):
    if not ok:
        raise HTTPException(409, code)


def authorized(db, name, method, args):
    return _authorized.get() == (db, name, method, args)


def issue_id(hold, index):
    return stable_id("inventory-issue", str(hold["_id"]), index)


def movement_id(owner, case, issue):
    return stable_id(EVENT, owner, case, issue)


def matches(event, hold, index):
    """Validate a committed credit against the immutable debit, not its SKU alone."""
    from inventory_reservation_lifecycle import issued_history
    hold = issued_history(hold)
    a = hold["allocations"][index]
    identity = a.get("eligibility_identity") or {}
    issue = issue_id(hold, index)
    owner = hold["user_id"]
    return (isinstance(identity, dict) and event.get("event_type") == EVENT and event.get("status") == "committed"
            and event.get("user_id") == owner == event.get("recorded_by")
            and event.get("case_id") and event.get("occurred_at") and event.get("financial_effect") == "none"
            and event.get("product_id") == identity.get("product_id") and event.get("product_id")
            and event.get("variant_id") == identity.get("salla_variant_id")
            and event.get("configuration_key") == identity.get("configuration_key")
            and event.get("salla_product_id") == str(hold.get("product_id"))
            and event.get("id") == event.get("_id") == movement_id(owner, event["case_id"], issue)
            and event.get("original_issue_id") == issue and event.get("allocation_index") == index
            and event.get("reservation_id") == hold.get("id") and hold.get("id")
            and event.get("order_number") == hold["order_number"]
            and event.get("order_item_id") == hold.get("line_key")
            and event.get("consumed_batch_id") == a.get("consumed_batch_id", hold.get("consumed_batch_id"))
            and event.get("product_id") == hold.get("mezan_product_id")
            and event.get("location_id") == a.get("location_id")
            and event.get("warehouse_id") == a.get("warehouse_id")
            and event.get("receipt_id") == event.get("proof_id") == a.get("receipt_id")
            and units(a.get("quantity")) and event.get("original_quantity") == a["quantity"]
            and type(event.get("quantity")) is int and 0 < event["quantity"] <= a["quantity"])


def apply_credits(events, history, spent, seen):
    """Net validated customer returns only against their own ordinary issues."""
    from inventory_reservation_lifecycle import issued_history
    history = [issued_history(hold) for hold in history]
    events = [e for e in events if e.get("event_type") == EVENT]
    if not events:
        return
    issues = {issue_id(h, i): (h, i) for h in history if "_id" in h and h.get("user_id")
              for i, a in enumerate(h.get("allocations") or []) if a.get("receipt_id") in spent}
    totals = Counter()
    for event in events:
        rid = event.get("receipt_id")
        if not isinstance(rid, str):
            seen.update(list(spent))
            return
        issue = event.get("original_issue_id")
        if not isinstance(issue, str) or issue not in issues or not matches(event, *issues[issue]):
            seen[rid] += 1
            continue
        totals[issue] += event["quantity"]
        if totals[issue] > event["original_quantity"]:
            seen[rid] += 1
        spent[rid] -= event["quantity"]


def one(rows):
    check(len(rows) == 1)
    return rows[0]


async def unique(collection, **query):
    return one(await collection.find(query).to_list(length=2))


def inspected(case, request):
    check(case.get("status") == "inspected" and case.get("version") == request.expected_version
          and (case.get("execution_gates") or {}).get("inventory") == READY
          and (case.get("approval") or {}).get("selected_option") in {"return_refund", "return_replace"},
          "return_restock_not_ready")
    inspection = case.get("inspection") or {}
    check(inspection.get("inspected_at") and (inspection.get("inspected_by") or {}).get("id") == case["user_id"])
    selected = one([r for r in case["selected_items"] if r["order_item_id"] == request.order_item_id])
    rows = inspection.get("items") or []
    line = one([r for r in rows if r["order_item_id"] == request.order_item_id])
    check(all(type(line.get(k)) is int for k in (
        "received_quantity", "accepted_quantity", "sellable_quantity", "damaged_quantity")))
    check(0 <= line["damaged_quantity"] and 0 < line["sellable_quantity"]
          and line["sellable_quantity"] + line["damaged_quantity"] <= line["accepted_quantity"]
          <= line["received_quantity"] <= selected["quantity_return"] <= selected["quantity_ordered"])
    previous = [e for e in case["events"] if e.get("type") == EVENT]
    credited = sum(e["quantity"] for e in previous if e["order_item_id"] == request.order_item_id)
    check(credited + request.quantity <= line["sellable_quantity"], "return_restock_exceeds_inspection")
    total = sum(r["sellable_quantity"] for r in rows)
    check(total == case["inspection"]["sellable_quantity"])
    complete = sum(e["quantity"] for e in previous) + request.quantity == total
    return selected, complete, line["sellable_quantity"] - credited


async def original(db, owner, case, request, selected, remaining):
    from inventory_reservation_lifecycle import issued_history
    hold = await unique(db[HOLDS], user_id=owner, order_number=case["order_number"],
                        line_key=request.order_item_id)
    hold = issued_history(hold)
    check(hold.get("status") == "consumed" and hold.get("consumed_at") and hold.get("consumed_batch_id")
          and hold.get("id") and selected.get("product_id") and hold.get("mezan_product_id")
          and str(hold.get("product_id")) == str(selected["product_id"])
          and units(hold.get("quantity")) and hold["quantity"] <= selected["quantity_ordered"])
    parts = hold.get("allocations") or []
    check(all(units(a.get("quantity")) for a in parts)
          and sum(a["quantity"] for a in parts) == hold["quantity"])
    index, a = one([(i, a) for i, a in enumerate(parts) if issue_id(hold, i) == request.original_issue_id])
    # Partial handoffs can have distinct batches.  Read their original batch;
    # the inspected-return writer and its authorization remain unchanged.
    hold = {**hold, "consumed_batch_id": a.get("consumed_batch_id", hold["consumed_batch_id"])}
    check(a.get("receipt_id") == a.get("lot_id") == request.receipt_id
          and a.get("inventory_row_key") == "receipt:" + request.receipt_id
          and a.get("location_id") == request.location_id and a.get("warehouse_id"))
    prior = await db[EVENTS].find({"user_id": owner, "event_type": EVENT,
                                   "original_issue_id": request.original_issue_id}).to_list(length=501)
    check(len(prior) <= 500 and all(matches(e, hold, index) for e in prior))
    available = int(a["quantity"]) - sum(e["quantity"] for e in prior)
    check(request.quantity <= available, "return_restock_exceeds_issue")
    # One deterministic credit per case and allocation. Do not strand a partial
    # confirmation or allow a second request key to credit the same goods.
    check(request.quantity == min(remaining, available), "return_restock_quantity_mismatch")
    return hold, index, a


async def destination(db, owner, request, hold, allocation):
    from fulfillment_v2_routes import _inventory_identity_snapshot
    loc = await unique(db.warehouse_locations, user_id=owner, id=request.location_id)
    witness = await unique(db.warehouse_locations, user_id=owner, **{
        "$or": [{"occupancy.items.receipt_id": request.receipt_id}, {"occupancy.items.lot_id": request.receipt_id}]})
    check(witness["_id"] == loc["_id"])
    warehouse = await unique(db.warehouse_locations_warehouses, user_id=owner, id=allocation["warehouse_id"])
    check(allows_standalone_entry(warehouse)
          and loc.get("warehouse_id") == allocation["warehouse_id"]
          and loc.get("state") in {"occupied", "empty"} and "cabinet_archive" not in loc
          and loc.get("purpose") not in {"returns", "damaged"})
    parsed = read_occupancy(loc)
    check(parsed is not None)
    items, total = parsed
    check(total == Decimal(str(loc["occupancy"]["total_quantity"])))
    capacity = loc.get("max_items")
    check(capacity is None or (units(capacity) and total + request.quantity <= capacity),
          "return_restock_capacity_exceeded")
    index, item = one([(i, row) for i, row in enumerate(items)
                       if request.receipt_id in (row.get("receipt_id"), row.get("lot_id"))])
    check(item.get("source_type") == SOURCE and item.get("item_type") == "product"
          and item.get("product_id") == hold["mezan_product_id"]
          and allocation.get("eligibility_identity") == _inventory_identity_snapshot(item)
          and not allocation.get("supplier_service_ids"))
    catalog = await unique(db.mezan_products_v2, user_id=owner, mezan_product_id=item["product_id"])
    check(str(catalog.get("salla_product_id")) == str(hold["product_id"]))
    return loc, index, item


async def commit(db, owner, user, case_id, request):
    from fulfillment_v2_routes import _load_inventory_evidence, _inventory_eligibility
    require_owner(await fresh_actor(db, user))
    case = await unique(db.return_cases, user_id=owner, id=case_id)
    key = movement_id(owner, case_id, request.original_issue_id)
    prior = await db[EVENTS].find_one({"_id": key, "user_id": owner})
    saved = [e for e in case["events"] if e.get("type") == EVENT and e.get("id") == key]
    if prior or saved:
        check(prior and prior.get("event_type") == EVENT and prior.get("id") == key
              and prior.get("recorded_by") == owner and prior.get("order_number") == case["order_number"]
              and prior.get("status") == "committed" and prior.get("case_id") == case_id
              and all(prior.get(k) == v for k, v in request.model_dump().items())
              and saved == [case_event(prior)], "return_restock_replay_conflict")
        return public(prior)
    selected, complete, remaining = inspected(case, request)
    hold, index, a = await original(db, owner, case, request, selected, remaining)
    loc, position, item = await destination(db, owner, request, hold, a)
    # A case inspection is not a commit. Only the following atomic operation
    # records physical placement and the existing case exposes the same ID.
    stamp = now()
    event = dict(_id=key, id=key, user_id=owner, case_id=case_id, event_type=EVENT, status="committed",
                 order_number=case["order_number"], reservation_id=hold["id"], allocation_index=index,
                 consumed_batch_id=hold["consumed_batch_id"], original_quantity=int(a["quantity"]),
                 proof_id=request.receipt_id, warehouse_id=loc["warehouse_id"], product_id=item["product_id"],
                 salla_product_id=str(hold["product_id"]), variant_id=item.get("salla_variant_id"),
                 configuration_key=item.get("configuration_key"), recorded_by=owner, occurred_at=stamp,
                 financial_effect="none", **request.model_dump())
    check(matches(event, hold, index))

    async def write(name, method, *args):
        token = _authorized.set((db, name, method, args))
        try:
            result = await getattr(db[name], method)(*args)
            if method == "update_one":
                check(result.modified_count == 1, "return_restock_conflict")
        finally:
            _authorized.reset(token)


    await write(EVENTS, "insert_one", event)
    await write("warehouse_locations", "update_one",
                 {"user_id": owner, "_id": loc["_id"], "occupancy": loc["occupancy"], "state": loc["state"]},
                 {"$inc": {f"occupancy.items.{position}.quantity": request.quantity,
                           "occupancy.total_quantity": request.quantity},
                  "$set": {"state": "occupied", "updated_at": stamp}})
    # Prove the new residual (including a formerly empty bin) in the same transaction.
    updated = await unique(db.warehouse_locations, user_id=owner, id=request.location_id)
    evidence = await _load_inventory_evidence(db, owner, [updated])
    check(not _inventory_eligibility(updated, updated["occupancy"]["items"][position], evidence))
    await write("return_cases", "update_one",
                 {"_id": case["_id"], "user_id": owner, "status": "inspected", "version": case["version"],
                  "execution_gates.inventory": READY},
                 {"$inc": {"version": 1}, "$push": {"events": case_event(event)},
                  "$set": {"execution_gates.inventory": "committed" if complete else READY, "updated_at": stamp}})
    return public(event)


def public(event):
    return {k: v for k, v in event.items() if k not in {"_id", "user_id"}}


def case_event(event):
    return dict(type=EVENT, at=event["occurred_at"], actor={"id": event["recorded_by"]},
                version=event["expected_version"] + 1, **public(event))


async def restock(db, user, case_id, request):
    db = root_db(db)
    owner = user["id"]
    require_owner(await fresh_actor(db, user))

    async def execute():
        return await operational_owner(
            db, owner, lambda scoped: commit(scoped, owner, user, case_id, request), profile=EVENT)

    return await admitted(db, owner, movement_id(owner, case_id, request.original_issue_id), execute)
