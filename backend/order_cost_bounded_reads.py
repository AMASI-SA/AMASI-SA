"""Explicit one-order read limits, indexes and server-side cancellation budgets.

Opt-in only. Existing reporting callers retain their own read contracts.
Index installation is an operator action, never a side effect of a read.
"""
import hashlib
import json

MAX_ROWS = 200
MAX_TIME_MS = 1000
INDEXES = {
    "mezan_bundle_definitions_v2": [[("user_id", 1), ("product_id", 1)]],
    "mezan_order_item_cost_snapshots_v2": [[("user_id", 1), ("order_number", 1)]],
    "mezan_component_order_lifecycle_v1": [[("user_id", 1), ("order_number", 1)]],
    "mezan_order_cost_corrections_v1": [[("user_id", 1), ("order_number", 1)]],
    "mezan_component_consumption_plans_v1": [[("user_id", 1), ("order_id", 1)]],
    "mezan_component_consumption_units_v1": [[("user_id", 1), ("plan_id", 1)]],
    "mezan_preparation_pieces_v1": [[("user_id", 1), ("piece_id", 1)]],
    "mezan_supplier_receiving_events_v1": [[("user_id", 1), ("piece_id", 1)]],
    "mezan_supplier_invoices_v2": [[("user_id", 1), ("id", 1)]],
    "mezan_supplier_receiving_sessions_v1": [[("user_id", 1), ("id", 1)]],
}


def matching_index(info, keys):
    return next((name for name, value in info.items()
        if list(value.get("key", []))[:len(keys)] == keys
        and not value.get("partialFilterExpression") and not value.get("sparse")), None)


async def bounded_indexes(db, *, install=False):
    from accounting_ledger_v2 import bounded_order_evidence_indexes_v2
    result = {}
    for collection, definitions in INDEXES.items():
        info = await db[collection].index_information()
        result[collection] = []
        for keys in definitions:
            name = matching_index(info, keys)
            if not name and install:
                suffix = hashlib.sha256(json.dumps(keys).encode()).hexdigest()[:12]
                name = await db[collection].create_index(keys, name="wa_one_order_" + suffix)
            if not name:
                raise ValueError("single_order_evidence_indexes_missing")
            result[collection].append(name)
    result.update(await bounded_order_evidence_indexes_v2(db, install=install))
    return result


async def bounded_read(db, collection, query, projection, limit, *, aggregate_projection=False, sort=None):
    if (not isinstance(query.get("user_id"), str) or not query["user_id"]
            or not isinstance(limit, int) or not 1 <= limit <= MAX_ROWS):
        raise ValueError("single_order_read_scope_invalid")
    for value in query.values():
        if isinstance(value, dict) and "$in" in value:
            if not value["$in"]:
                return []
            if len(value["$in"]) > MAX_ROWS:
                raise ValueError("single_order_read_scope_too_large")
    if isinstance(query.get("_id"), str):
        hint = "_id_"
    else:
        keys = next((keys for keys in INDEXES.get(collection, [])
                     if all(key in query for key, _ in keys)), None)
        hint = matching_index(await db[collection].index_information(), keys) if keys else None
        if not hint:
            raise ValueError("single_order_evidence_indexes_missing")
    if aggregate_projection:
        cursor = db[collection].aggregate([{"$match": query}, {"$limit": limit + 1},
            {"$project": projection}], hint=hint, maxTimeMS=MAX_TIME_MS)
    else:
        cursor = db[collection].find(query, projection).hint(hint).max_time_ms(MAX_TIME_MS).limit(limit + 1)
        if sort:
            cursor = cursor.sort(sort)
    try:
        rows = await cursor.to_list(length=limit + 1)
    finally:
        await cursor.close()
    if len(rows) > limit:
        raise ValueError("order_cost_authority_read_limit:" + collection)
    return rows


async def bounded_supplier_journal_headers(db, *, user_id, txn_group_ids):
    from accounting_ledger_v2 import read_bounded_supplier_invoice_journal_evidence_v2
    return await read_bounded_supplier_invoice_journal_evidence_v2(
        db, user_id=user_id, txn_group_ids=txn_group_ids)


async def bounded_verified_journal(db, *, user_id, txn_group_id):
    """Compatibility entry point; sealed ledger storage stays behind its API."""
    from accounting_ledger_v2 import read_bounded_verified_journal_v2
    return await read_bounded_verified_journal_v2(db, user_id=user_id, txn_group_id=txn_group_id)
