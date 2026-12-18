"""Atomic monitor-only publication of large observed inventories in sealed pages.

Per-page bounds and the financial write boundary are unchanged. A partial
observation cannot certify original source or committed-effect completeness.
"""
from operational_monitor_projection_integrity import (
    FIELDS, MAX_PROJECTION_ROWS, MAX_SNAPSHOT_ROWS, SEGMENT_INTEGRITY_SCHEMA,
    row_digest, segment_digest, segment_identity,
)
from operational_monitor_snapshot_publisher import (
    HEADERS, ITEMS, SCHEMA, ProjectionConflict, fingerprint, normalize,
)


def prepare_segmented(proof, findings):
    if (not isinstance(findings, list) or not MAX_SNAPSHOT_ROWS < len(findings) <= MAX_PROJECTION_ROWS
            or proof.get("source_complete") is not False or proof.get("effects_complete") is not False
            or proof.get("source_available") is not True):
        raise ValueError("segmented observations require bounded partial-only evidence")
    normalized, seen = [], set()
    for offset in range(0, len(findings), MAX_SNAPSHOT_ROWS):
        prepared = normalize(proof, findings[offset:offset + MAX_SNAPSHOT_ROWS])
        for row in prepared["rows"]:
            clean = {k: row[k] for k in FIELDS if k in row}
            key = tuple(clean.get(k) for k in (
                "source_id", "case_id", "refund_reference", "expected_effect", "reason_code", "status",
            ))
            if key in seen:
                raise ValueError("monitor finding duplicated across segments")
            seen.add(key)
            normalized.append(clean)
    normalized.sort(key=lambda row: tuple(row.get(k, "") for k in (
        "business_date", "source_id", "case_id", "refund_reference", "expected_effect", "reason_code", "status",
    )))
    owner, category = proof["owner_id"], proof["category"]
    generation = fingerprint([
        SEGMENT_INTEGRITY_SCHEMA, owner, category, proof["source_digest"], proof["effects_digest"], normalized,
    ])
    segments, rows = [], []
    for offset in range(0, len(normalized), MAX_SNAPSHOT_ROWS):
        ordinal = offset // MAX_SNAPSHOT_ROWS
        digests = []
        for pos in range(offset, min(offset + MAX_SNAPSHOT_ROWS, len(normalized))):
            row = normalized[pos]
            digests.append(row_digest(owner, category, generation, pos, row))
            rows.append({"_id": fingerprint(["monitor-row", generation, pos]),
                "owner_id": owner, "schema": SCHEMA, "category": category,
                "generation": generation, "sort_key": pos, **row})
        segments.append({"_id": segment_identity(owner, category, generation, ordinal),
            "owner_id": owner, "schema": SCHEMA, "category": "_segments:" + category,
            "source_category": category, "generation": generation, "ordinal": ordinal,
            "row_integrity_schema": SEGMENT_INTEGRITY_SCHEMA, "row_digests": digests})
    header = {"_id": fingerprint(["monitor-header", owner, category]),
        "owner_id": owner, "schema": SCHEMA, "category": category,
        "coverage": "partial", "count": len(normalized), "scanned_at": proof["observed_at"],
        "generation": generation, "items_digest": fingerprint(["monitor-items-v1", normalized]),
        "row_integrity_schema": SEGMENT_INTEGRITY_SCHEMA, "segment_size": MAX_SNAPSHOT_ROWS,
        "segment_digests": [segment_digest(owner, category, generation, i, s["row_digests"])
                            for i, s in enumerate(segments)]}
    return header, segments, rows


async def publish_segmented_projection(db, proof, findings, *, expected_generation=None):
    header, segments, rows = prepare_segmented(proof, findings)
    query = {k: header[k] for k in ("_id", "owner_id", "schema", "category")}
    previous = await db[HEADERS].find_one(query, {"generation": 1})
    current = previous.get("generation") if previous else None
    if current != expected_generation:
        raise ProjectionConflict("monitor projection generation changed")
    if current == header["generation"]:
        return {"published": False, "reason": "already_published", "generation": current,
                "financial_posting_performed": False}
    collection = db[ITEMS]
    # Use only an explicitly implemented restricted capability. Motor's
    # dynamic attribute lookup must never be mistaken for a safe bulk method.
    stage = getattr(type(collection), "stage_monitor_items", None)
    if callable(stage):
        for offset in range(0, len(rows), MAX_SNAPSHOT_ROWS):
            await collection.stage_monitor_items(rows[offset:offset + MAX_SNAPSHOT_ROWS])
    else:
        for row in rows:
            await collection.update_one(
                {k: row[k] for k in ("_id", "owner_id", "generation")},
                {"$setOnInsert": row}, upsert=True)
    for segment in segments:
        segment_query = {k: segment[k] for k in ("_id", "owner_id", "schema", "category", "generation")}
        existing = await db[HEADERS].find_one(segment_query)
        if existing is None:
            await db[HEADERS].insert_one(segment)
        elif existing != segment:
            raise ProjectionConflict("immutable monitor segment changed")
    # Orphan rows/manifests stay invisible if any read, write, or lease check
    # fails before this single compare-and-swap publication point.
    if previous is None:
        await db[HEADERS].insert_one(header)
    else:
        result = await db[HEADERS].replace_one({**query, "generation": expected_generation}, header)
        if result.matched_count != 1:
            raise ProjectionConflict("monitor publication lost a CAS race")
    return {"published": True, "generation": header["generation"], "coverage": "partial", "count": None,
            "financial_posting_performed": False, "collections_written": [HEADERS, ITEMS]}


async def read_segment_digests(db, owner, category, header, positions):
    """Read at most the sealed segments touched by one public page."""
    result = {}
    generation = header["generation"]
    for ordinal in sorted({p // MAX_SNAPSHOT_ROWS for p in positions}):
        row = await db[HEADERS].find_one({
            "_id": segment_identity(owner, category, generation, ordinal),
            "owner_id": owner, "schema": SCHEMA, "category": "_segments:" + category,
            "source_category": category, "generation": generation, "ordinal": ordinal,
        })
        if not isinstance(row, dict) or row.get("row_integrity_schema") != SEGMENT_INTEGRITY_SCHEMA:
            return None
        digests = row.get("row_digests")
        expected = min(MAX_SNAPSHOT_ROWS, header["count"] - ordinal * MAX_SNAPSHOT_ROWS)
        if (type(digests) is not list or len(digests) != expected
                or segment_digest(owner, category, generation, ordinal, digests) != header["segment_digests"][ordinal]):
            return None
        result.update({ordinal * MAX_SNAPSHOT_ROWS + i: d for i, d in enumerate(digests)})
    return result
