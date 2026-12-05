"""Owner-scoped, resumable source verification for operational balances."""

from collections import Counter
from uuid import uuid4

import operational_order_change_verification as change_feed
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

COLLECTION = "operational_order_source_verification_v1"
BATCH_SIZE = 100
READ_MS = 4000
NATIVE_ID = "raw_by_source.salla_direct.id"
PAGE_INDEX = "operational_order_verification_owner_cursor"
NATIVE_INDEX = "operational_order_verification_owner_salla_id"
PROJECTION = {
    "_id": 1, "user_id": 1, "order_number": 1,
    "raw_by_source.salla_direct.id": 1,
    "raw_by_source.salla_direct.reference_id": 1,
    "raw_by_source.salla_direct.order_number": 1,
    "g47_salla_snapshot.requires_authoritative_refresh": 1,
}
CATEGORIES = ("canonical", "missing_source", "identity_mismatch", "refresh_required")


async def ensure_order_source_batch_indexes(db):
    orders = db["unified_orders"]
    await orders.create_index([("user_id", 1), ("_id", 1)], name=PAGE_INDEX)
    await orders.create_index([("user_id", 1), (NATIVE_ID, 1)], name=NATIVE_INDEX)
    await change_feed.ensure_indexes(db)


def public_progress(row):
    if row is None:
        return {"status": "idle", "generation": None, "step": 0}
    return {**{key: row[key] for key in (
        "status", "generation", "step", "checked", "counts", "last_batch"
    )}, "mode": row.get("mode", "full"), "phase": row.get("phase", "verify"),
        "changes_available": bool(row.get("anchor")), "full_recheck": bool(row.get("full_recheck"))}


def canonical_id(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    result = str(value)
    if (not result.isascii() or not result.isdecimal() or len(result) > 32
            or result.startswith("0")):
        return None
    return result


def source_identity(row):
    sources = row.get("raw_by_source")
    raw = sources.get("salla_direct") if isinstance(sources, dict) else None
    if not isinstance(raw, dict) or not raw.get("id"):
        return "missing_source", None, None
    native_id = canonical_id(raw["id"])
    number = canonical_id(row.get("order_number"))
    reference = canonical_id(raw.get("reference_id") or raw.get("order_number"))
    if native_id is None or number is None or number != reference:
        return "identity_mismatch", None, None
    summary = row.get("g47_salla_snapshot")
    if isinstance(summary, dict) and summary.get("requires_authoritative_refresh"):
        return "refresh_required", number, native_id
    return "canonical", number, native_id


def _variants(ids):
    keys = sorted(ids)
    numbers = map(int, keys)
    return keys + [number for number in numbers if number <= 2**63 - 1]


async def identity_counts(collection, owner, field, ids):
    if not ids:
        return {}
    # Match both stored forms and count after canonicalizing them. The two
    # independent indexes logically include siblings outside this scan page
    # and rows whose other identifying field is itself invalid.
    variants = _variants(ids)
    result = await collection.aggregate([
        {"$match": {"user_id": owner, field: {"$in": variants}}},
        # A multikey or noncanonical numeric BSON claim can collide with a
        # scalar key. Count it against all affected scalar candidates rather
        # than throwing on conversion (or granting the good-looking sibling).
        {"$project": {"value": "$" + field}},
        {"$unwind": "$value"},
        {"$match": {"$expr": {"$in": ["$value", {"$literal": variants}]}}},
        {"$group": {"_id": {"$toString": {"$cond": [
            {"$isNumber": "$value"}, {"$toLong": "$value"}, "$value"]}},
            "count": {"$sum": 1}}},
    ], maxTimeMS=READ_MS, hint=NATIVE_INDEX if field == NATIVE_ID else {"user_id": 1, "order_number": 1}
    ).to_list(len(ids) + 1)
    counts = {row["_id"]: row["count"] for row in result}
    if len(result) != len(ids) or counts.keys() != ids:
        raise ValueError("operational_order_scan_source_changed")
    return counts


async def classify(collection, owner, page):
    identities = [source_identity(row) for row in page]
    numbers = {number for _, number, _ in identities if number is not None}
    native_ids = {native_id for _, _, native_id in identities if native_id is not None}
    by_number = await identity_counts(collection, owner, "order_number", numbers)
    by_native_id = await identity_counts(collection, owner, NATIVE_ID, native_ids)
    classified = Counter(
        "identity_mismatch" if number is not None and (
            by_number[number] != 1 or by_native_id[native_id] != 1
        ) else category
        for category, number, native_id in identities
    )
    return {key: classified[key] for key in CATEGORIES}


async def _full_batch(db, owner, current, verify, *, full_recheck):
    if current is None or current["status"] == "completed" or full_recheck:
        anchor = await change_feed.initial_anchor(db, owner, verify)
        newest = await db["unified_orders"].find_one(
            {"user_id": owner}, {"_id": 1}, sort=[("_id", -1)], hint=PAGE_INDEX, max_time_ms=READ_MS
        )
        scan = {"mode": "full", "anchor": anchor, "full_recheck": full_recheck,
                "generation": uuid4().hex, "step": 0, "checked": 0,
                "counts": dict.fromkeys(CATEGORIES, 0), "cursor": None,
                "upper": newest}
    else:
        scan = current

    rows = []
    if scan["upper"] is not None:
        # Comparison expressions follow BSON sort order even when a legacy
        # document has a different _id type from the preceding document.
        bounds = [{"$lte": ["$_id", {"$literal": scan["upper"]["_id"]}]}]
        if scan["checked"]:
            bounds.append({"$gt": ["$_id", {"$literal": scan["cursor"]}]})
        query = {"user_id": owner, "$expr": {"$and": bounds}}
        cursor = db["unified_orders"].find(query, PROJECTION, hint=PAGE_INDEX, max_time_ms=READ_MS)
        rows = await cursor.sort("_id", 1).limit(BATCH_SIZE + 1).to_list(BATCH_SIZE + 1)
        if any(row.get("user_id") != owner for row in rows):
            raise ValueError("operational_order_scan_owner_mismatch")

    page = rows[:BATCH_SIZE]
    batch_counts = await classify(db["unified_orders"], owner, page)
    return {
        "_id": owner, "mode": "full", "anchor": scan.get("anchor"),
        "full_recheck": scan.get("full_recheck", False),
        "generation": scan["generation"], "step": scan["step"] + 1,
        "status": "pending" if len(rows) > BATCH_SIZE else "completed",
        "checked": scan["checked"] + len(page),
        "counts": {key: scan["counts"][key] + count for key, count in batch_counts.items()},
        "last_batch": {"checked": len(page), "counts": batch_counts},
        "cursor": page[-1]["_id"] if page else scan["cursor"], "upper": scan["upper"],
    }


async def scan_batch(db, owner, *, generation, step, verify, full_scan=False):
    """Check one batch and compare-and-swap its progress across clients.

    The high-water mark describes the scan's key range, not a financial
    snapshot. Retried requests return the saved progress without advancing it.
    """
    progress = db[COLLECTION]
    current = await progress.find_one({"_id": owner}, max_time_ms=READ_MS)
    current_position = (current["generation"], current["step"]) if current else (None, 0)
    if (generation, step) != current_position:
        return public_progress(current)

    replacement = None
    use_changes = current and (current["status"] == "completed" and current.get("anchor")
                               or current["status"] != "completed" and current.get("mode") == "changes")
    if full_scan and (current is None or current["status"] != "completed"):
        # Do not interrupt a running generation or discard its saved progress.
        return public_progress(current)
    if use_changes and not full_scan:
        try:
            replacement = await change_feed.next_batch(db, owner, current, verify, classify=classify,
                fields=PROJECTION, limit=BATCH_SIZE, categories=CATEGORIES)
        except change_feed.RebuildRequired:
            pass
    if replacement is None:
        replacement = await _full_batch(db, owner, current, verify, full_recheck=bool(use_changes and not full_scan))
    await verify()
    try:
        if current is None:
            await progress.insert_one(replacement)
            return public_progress(replacement)
        saved = await progress.find_one_and_replace(
            {"_id": owner, "generation": generation, "step": step}, replacement,
            return_document=ReturnDocument.AFTER,
        )
        if saved is not None:
            return public_progress(saved)
    except DuplicateKeyError:
        if current is not None:
            raise
    return public_progress(await progress.find_one({"_id": owner}, max_time_ms=READ_MS))
