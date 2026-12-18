"""Bounded partial source cursor batches; no truncated prefix becomes success."""
from operational_monitor_projection_integrity import MAX_PROJECTION_ROWS

MAX_SOURCE_ROWS = MAX_PROJECTION_ROWS


async def source_batches(db, collection, query, fields, *, owner_id, size, **kwargs):
    if (not owner_id or not isinstance(query, dict)
            or query.get("user_id", query.get("owner_id")) != owner_id
            or type(size) is not int or not 1 <= size <= 2000):
        raise ValueError("monitor source batch must be bounded and owner scoped")
    # One advancing native cursor, with immutable _id order. The authorization
    # wrapper rechecks the active owner before and after EVERY batch read.
    # Concurrent source changes keep this an observation, never a certificate.
    cursor = db[collection].find(query, {**fields, "_id": 1}, **kwargs).sort([("_id", 1)])
    seen, total = set(), 0
    while True:
        rows = await cursor.to_list(size)
        if not isinstance(rows, list) or len(rows) > size:
            raise ValueError("monitor source cursor batch invalid")
        if not rows:
            return
        for row in rows:
            if not isinstance(row, dict) or row.get("_id") is None:
                raise ValueError("monitor source cursor identity missing")
            identity = (type(row["_id"]).__name__, str(row["_id"]))
            if identity in seen:
                raise ValueError("monitor source cursor repeated a record")
            seen.add(identity)
        total += len(rows)
        if total > MAX_SOURCE_ROWS:
            raise ValueError("monitor source cursor exceeds bounded inventory")
        yield rows
        if len(rows) < size:
            return


def combine_candidates(category, pages, provenance, *, deduplicate=False):
    findings, seen = [], {}
    for page in pages:
        if (page.get("category") != category or page.get("coverage") != "partial"
                or page.get("count") is not None or page.get("financial_posting_performed") is not False):
            raise ValueError("monitor source page proof invalid")
        for row in page["findings"]:
            key = tuple(row.get(k) for k in ("source_id", "reason_code", "case_id", "expected_effect", "status"))
            if key in seen:
                if deduplicate and seen[key] == row:
                    continue
                raise ValueError("monitor source cases duplicated across pages")
            seen[key] = row
            findings.append(row)
            if len(findings) > MAX_PROJECTION_ROWS:
                raise ValueError("monitor source findings exceed bounded segments")
    return {"category": category, "coverage": "partial", "count": None,
            "observed_count": len(findings), "findings": findings,
            "source_reads_performed": True, "financial_posting_performed": False,
            "provenance": provenance}
