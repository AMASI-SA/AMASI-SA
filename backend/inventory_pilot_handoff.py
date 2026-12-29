"""Opt-in owner evidence on GET movements. No balance, valuation or cutover decision."""
from bson import BSON, ObjectId, Timestamp
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from accounting_module_contract import require_owner
from accounting_atomic import SessionDatabase
from inventory_stocktake_service import COUNTS, LOCATIONS, RECEIPTS, scope
from inventory_write_gate import root_db
from product_fulfillment_rules import FULFILLMENT_DECISIONS

# Fixed, unambiguous base products only. No client-supplied owner, product or query.
PILOT = {
    "AMS10010": "1846625714",
    "AMS10012": "1442449138",
    "AMS10013": "263815903",
    "AMS10015": "1496471055",
    "AMS10019": "1675141548",
    "AMS10020": "865092653",
    "AMS10021": "760411129",
    "AMS10022": "1953977018",
    "AMS10027": "826645306",
    "AMS11912": "1081589450",
    "AMS12095": "1765741918",
    "AMS12109": "661484896",
    "AMS12110": "350005851",
}
LIMIT = 500
IDENTITY = "item_type product_id mezan_product_id salla_product_id sku variant_id salla_variant_id configuration_key"
SOURCE = "source_type source_id source_line_id quantity unit valuation_status preparation_state"
LINKS = "receipt_id lot_id"
PLACE = "warehouse_id location_id"
PROOF = (f"id {LINKS} {IDENTITY} {SOURCE} {PLACE} status invoice_id line_id operation_id "
         "source_document_id supplier_id recorded_by created_at posted_at occurred_at financial_effect "
         "currency operational_unit_cost operational_total_cost unit_purchase_cost total_purchase_cost "
         "returned_quantity adopted_quantity")
ALLOCATION = f"id {LINKS} {PLACE} quantity item_index inventory_row_key configuration_key binding_id bundle_leaf_id"
EVENT = (f"id event_type {SOURCE} {PLACE} {LINKS} proof_id invoice_id invoice_line_id source_operation_id "
         "original_quantity recorded_by occurred_at financial_writer financial_effect currency return_date")
HOLD = ("id order_number line_key status quantity product_id mezan_product_id sku created_at "
        "updated_at released_at consumed_at consumed_by consumed_batch_id")
UNIT = "order_id order_line_id plan_id consumption_id unit_index state created_at consumed_at actor_id"


def check(condition):
    if not condition:
        raise HTTPException(409, "pilot13_evidence_unresolved")


def fields(names, prefix=""):
    return {prefix + key: 1 for key in names.split()}


def pick(row, names):
    result = {k: row[k] for k in names.split() if k in row}
    check(not any(isinstance(v, (dict, list, bytes)) for v in result.values()))
    return result


async def read_handoff(db, user):
    raw = root_db(db)
    try:
        async with await raw.client.start_session(snapshot=True) as session:
            # Capture the server's exact snapshot point, never operationTime, wall time
            # or a financial revision. Motor pins subsequent reads to this atClusterTime.
            actor_id = user.get("id")
            if not isinstance(actor_id, str) or not actor_id:
                raise HTTPException(403, "pilot13_owner_required")
            anchor = await raw.command({
                "find": "users", "filter": {"id": actor_id}, "projection": {"_id": 0, "id": 1},
                "limit": 2, "readConcern": {"level": "snapshot"}, "maxTimeMS": 3000,
            }, session=session)
            cursor = anchor["cursor"]
            point = cursor.get("atClusterTime")
            if not isinstance(point, Timestamp):
                raise HTTPException(503, "pilot13_snapshot_unavailable")
            if cursor["firstBatch"] != [{"id": actor_id}]:
                raise HTTPException(403, "pilot13_owner_required")
            scoped = SessionDatabase(raw, session)
            scoped._owner = actor_id
            actor, owner, context = await scope(scoped, user)
            require_owner(actor)
            check(context["is_owner"] and owner == actor_id)
            data = await _read(scoped, owner)
            return {"schema": "pilot13-v1", "read_only": True,
                    "atClusterTime": {"t": point.time, "i": point.inc}, **data}
    except PyMongoError:
        raise HTTPException(503, "pilot13_snapshot_unavailable") from None


async def _read(db, owner):
    remaining = 4 * 1024 * 1024

    async def rows(collection, query, projection):
        nonlocal remaining
        cursor = db[collection].find({"user_id": owner, **query}, projection)
        result = []
        async for doc in cursor.max_time_ms(4000).limit(LIMIT + 1):
            remaining -= len(BSON.encode(doc))
            if len(result) >= LIMIT or remaining < 0:
                raise HTTPException(413, "pilot13_evidence_limit")
            result.append(doc)
        return result

    expected = {sku: "mpv2_" + pid for sku, pid in PILOT.items()}
    aliases = {key: sku for sku, pid in PILOT.items() for key in (pid, int(pid), expected[sku])}
    ids = list(aliases)
    catalog = await rows("mezan_products_v2", {"$or": [
        {"sku": {"$in": list(PILOT)}}, {"mezan_product_id": {"$in": list(expected.values())}},
        {"salla_product_id": {"$in": ids}}]},
        {"_id": 0, **fields("sku mezan_product_id salla_product_id")})
    check(len(catalog) == len(PILOT) and {p.get("sku") for p in catalog} == set(PILOT))
    for p in catalog:
        check(p.get("mezan_product_id") == expected[p["sku"]] and str(p.get("salla_product_id")) == PILOT[p["sku"]])

    def match(prefix):
        return [{prefix + key: {"$in": ids}} for key in ("mezan_product_id", "product_id", "salla_product_id")]

    def selected(item):
        return any(item.get(k) in ids for k in ("product_id", "mezan_product_id", "salla_product_id"))

    receipts = await rows(RECEIPTS, {"$or": match("") + match("inventory_identity.")},
                          {**fields(PROOF), **fields(IDENTITY, "inventory_identity.")})
    proofs = []
    covered = set()
    for doc in receipts:
        identity = doc.get("inventory_identity") or {}
        check(isinstance(doc.get("id"), str) and doc["id"] and doc["id"] == doc["_id"])
        keys = {aliases.get(row[k]) for row in (doc, identity)
                for k in ("mezan_product_id", "product_id", "salla_product_id") if row.get(k)}
        check(len(keys) == 1 and None not in keys)
        for row in (doc, identity):
            check(not row.get("variant_id") and not row.get("salla_variant_id"))
            check(not row.get("sku") or row["sku"] in keys)
        covered.update(keys)
        proofs.append({**pick(doc, PROOF), "inventory_identity": pick(identity, IDENTITY)})
    proof_ids = [p["id"] for p in proofs]
    check(len(proof_ids) == len(set(proof_ids)))
    check(covered == set(PILOT))

    def links(prefix):
        return [{prefix + k: {"$in": proof_ids}} for k in LINKS.split()]

    lots = []
    item_fields = f"{IDENTITY} {SOURCE} {LINKS} placed_at condition"
    locations = await rows(LOCATIONS, {"$or": match("occupancy.items.") + links("occupancy.items.")},
                           {**fields("id warehouse_id code display_code state"), **fields(item_fields, "occupancy.items.")})
    for loc in locations:
        for index, item in enumerate((loc.get("occupancy") or {}).get("items") or []):
            if selected(item) or item.get("receipt_id") in proof_ids or item.get("lot_id") in proof_ids:
                lots.append({**pick(loc, "id warehouse_id code display_code state"),
                             "item_index": index, "item": pick(item, item_fields)})

    async def holds(collection, header, identity_key, direct):
        key = "allocations." + identity_key + "."
        row_keys = ["receipt:" + rid for rid in proof_ids]
        criteria = match(key) + links(key) + links("allocations.")
        criteria.append({"allocations.inventory_row_key": {"$in": row_keys}})
        docs = await rows(collection, {"$or": criteria + (match("") if direct else [])},
                          {**fields(header), **fields(ALLOCATION, "allocations."), **fields(IDENTITY + " " + LINKS, key)})
        result = []
        for doc in docs:
            allocations = []
            for index, a in enumerate(doc.get("allocations") or []):
                identity = a.get(identity_key) or {}
                if (selected(identity) or any(row.get(k) in proof_ids for row in (identity, a) for k in LINKS.split())
                        or a.get("inventory_row_key") in row_keys or (direct and selected(doc) and not identity)):
                    allocations.append({"index": index, **pick(a, ALLOCATION),
                                        identity_key: pick(identity, IDENTITY + " " + LINKS)})
            if allocations or (direct and selected(doc)):
                check(isinstance(doc["_id"], (str, ObjectId)))
                result.append({"document_id": str(doc["_id"]), **pick(doc, header), "allocations": allocations})
        return result

    reservations = await holds("mezan_inventory_reservations_v2", HOLD, "eligibility_identity", True)
    units = await holds("mezan_component_consumption_units_v1", UNIT, "inventory_identity", False)
    hold_ids = {h["id"] for h in reservations if h.get("id")}
    check(len(hold_ids) == len(reservations))
    # Read both saved decisions independently. A mismatch is evidence, not permission to repair.
    orders = {"order_number": {"$in": list({h["order_number"] for h in reservations if h.get("order_number")})}}
    decision_fields = "id evaluated_at inventory_reservation_status inventory_reservation_ids"
    decisions = []
    for collection, prefix in ((FULFILLMENT_DECISIONS, ""), ("order_review_workflows", "fulfillment_decision.")):
        projection = {"order_number": 1, **fields(decision_fields, prefix)}
        for doc in await rows(collection, orders, projection):
            decision = (doc.get("fulfillment_decision") or {}) if prefix else doc
            refs = decision.get("inventory_reservation_ids")
            check(refs is None or isinstance(refs, list))
            decisions.append({"collection": collection, **pick(doc, "order_number"),
                              **pick(decision, "id evaluated_at inventory_reservation_status"),
                              "inventory_reservation_ids": None if refs is None else [i for i in refs if i in hold_ids]})

    events = []
    for doc in await rows("warehouse_location_events", {"$or": links("") + [{"proof_id": {"$in": proof_ids}}]},
                          {**fields(EVENT), **fields("net tax gross", "amounts.")}):
        events.append({**pick(doc, EVENT), "amounts": pick(doc.get("amounts") or {}, "net tax gross")})
    differences = []
    delta = f"id product_id variant_id sku {PLACE} difference difference_value unit_cost unit"
    for doc in await rows(COUNTS, {"status": "posted", "$or": match("posted_differences.")},
                          {**fields("id posted_at posted_by"), **fields(delta, "posted_differences.")}):
        for item in doc.get("posted_differences", []):
            if selected(item):
                differences.append({**pick(doc, "id posted_at posted_by"), "line": pick(item, delta)})
    return {"products": catalog, "receipts": proofs, "lots": lots, "reservations": reservations,
            "component_units": units, "decisions": decisions, "warehouse_events": events,
            "posted_differences": differences, "actual_restock": None,
            "coverage": "stored product IDs and linked proof IDs only; no inference from inspection or absence"}
