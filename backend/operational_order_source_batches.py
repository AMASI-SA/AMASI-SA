"""Owner-scoped, resumable source verification for operational balances."""

from collections import Counter
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

COLLECTION = "operational_order_source_verification_v1"
BATCH_SIZE = 100
READ_MS = 4000
PROJECTION = {
    "_id": 1, "user_id": 1, "order_number": 1,
    "raw_by_source.salla_direct.id": 1,
    "raw_by_source.salla_direct.reference_id": 1,
    "raw_by_source.salla_direct.order_number": 1,
    "g47_salla_snapshot.requires_authoritative_refresh": 1,
}
CATEGORIES = ("canonical", "missing_source", "identity_mismatch", "refresh_required")


def public_progress(row):
    if row is None:
        return {"status": "idle", "generation": None, "step": 0}
    return {key: row[key] for key in (
        "status", "generation", "step", "checked", "counts", "last_batch"
    )}


def source_category(row):
    sources = row.get("raw_by_source")
    raw = sources.get("salla_direct") if isinstance(sources, dict) else None
    if not isinstance(raw, dict) or not raw.get("id"):
        return "missing_source"
    number = row.get("order_number")
    reference = raw.get("reference_id") or raw.get("order_number")
    if not number or not reference or str(number) != str(reference):
        return "identity_mismatch"
    summary = row.get("g47_salla_snapshot")
    if isinstance(summary, dict) and summary.get("requires_authoritative_refresh"):
        return "refresh_required"
    return "canonical"


async def scan_batch(db, owner, *, generation, step, verify):
    """Check one batch and compare-and-swap its progress across clients.

    The high-water mark describes the scan's key range, not a financial
    snapshot. Retried requests return the saved progress without advancing it.
    """
    progress = db[COLLECTION]
    current = await progress.find_one({"_id": owner}, max_time_ms=READ_MS)
    current_position = (current["generation"], current["step"]) if current else (None, 0)
    if (generation, step) != current_position:
        return public_progress(current)

    if current is None or current["status"] == "completed":
        newest = await db["unified_orders"].find_one(
            {"user_id": owner}, {"_id": 1}, sort=[("_id", -1)], max_time_ms=READ_MS
        )
        scan = {"generation": uuid4().hex, "step": 0, "checked": 0,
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
        cursor = db["unified_orders"].find(query, PROJECTION, max_time_ms=READ_MS)
        rows = await cursor.sort("_id", 1).limit(BATCH_SIZE + 1).to_list(BATCH_SIZE + 1)
        if any(row.get("user_id") != owner for row in rows):
            raise ValueError("operational_order_scan_owner_mismatch")

    page = rows[:BATCH_SIZE]
    classified = Counter(source_category(row) for row in page)
    batch_counts = {key: classified[key] for key in CATEGORIES}
    replacement = {
        "_id": owner,
        "generation": scan["generation"], "step": scan["step"] + 1,
        "status": "pending" if len(rows) > BATCH_SIZE else "completed",
        "checked": scan["checked"] + len(page),
        "counts": {key: scan["counts"][key] + count for key, count in batch_counts.items()},
        "last_batch": {"checked": len(page), "counts": batch_counts},
        "cursor": page[-1]["_id"] if page else scan["cursor"], "upper": scan["upper"],
    }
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
