"""Bounded owner-only read of previously staged native Salla source-gap audits.

No Salla call, no order sync, no payments, no financial writes and no monitor
producer run on HTTP GET. This is a separate saved-source evidence view under
the existing monitoring *orders* section, not a replacement of signed-inbox
monitor findings or proof that a journal entry is due.
"""
from __future__ import annotations

from datetime import date, datetime
from operational_monitor_native_salla_audit_store import (
    COLLECTION, LABELS, _digest,
)

SCHEMA = "operational-native-salla-source-audit-v1"
MAX_AUDITS = 5
MAX_ITEMS = 25
PROJECTION = {
    "_id": 1, "owner_id": 1, "schema": 1,
    "from_date": 1, "to_date": 1, "observed_at": 1,
    "fingerprint": 1, "coverage": 1, "count": 1, "observed_count": 1,
    "financial_effects_checked": 1,
    "source_full_inventory_verified": 1,
    "date_windows_checked": 1, "pages_checked": 1, "findings": 1,
}


def _verified(document, owner):
    """Never expose a corrupted, tampered or cross-tenant saved observation."""
    if not isinstance(document, dict) or document.get("owner_id") != owner:
        raise ValueError("source audit tenant invalid")
    if (document.get("schema") != SCHEMA
            or document.get("coverage") != "partial"
            or document.get("count") is not None
            or document.get("financial_effects_checked") is not False
            or document.get("source_full_inventory_verified") is not False):
        raise ValueError("source audit is not a partial source-only observation")
    first, last = document.get("from_date"), document.get("to_date")
    if not isinstance(first, str) or not isinstance(last, str):
        raise ValueError("source audit window invalid")
    try:
        lower, upper = date.fromisoformat(first), date.fromisoformat(last)
    except ValueError as exc:
        raise ValueError("source audit date window invalid") from exc
    count = (upper - lower).days + 1
    if (not 1 <= count <= 7
            or document.get("date_windows_checked") != count
            or type(document.get("pages_checked")) is not int
            or not count <= document["pages_checked"] <= count * 6):
        raise ValueError("source audit scanned window count invalid")
    stamp = document.get("observed_at")
    if not isinstance(stamp, str):
        raise ValueError("source audit timestamp invalid")
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError("source audit timestamp not zoned")
    except ValueError as exc:
        raise ValueError("source audit timestamp invalid") from exc
    rows = document.get("findings")
    if (not isinstance(rows, list) or len(rows) > 1260
            or type(document.get("observed_count")) is not int
            or len(rows) != document["observed_count"]):
        raise ValueError("source audit rows incomplete")
    safe, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "source_id", "reference", "source_type", "status",
            "reason_code", "reason_label",
        }:
            raise ValueError("source audit row payload invalid")
        code = row["reason_code"]
        if (code not in LABELS
                or row["reason_label"] != LABELS[code]
                or row["status"] != ("source_unavailable"
                     if code == "salla_order_created_at_unverified" else "needs_review")
                or row["source_type"] != "native_salla_order_list"
                or not isinstance(row["source_id"], str)
                or not row["source_id"].startswith("salla-source:")
                or len(row["source_id"]) > 77
                or not row["source_id"][len("salla-source:"):].isascii()
                or not row["source_id"][len("salla-source:"):].isdecimal()
                or not isinstance(row["reference"], str)
                or not row["reference"].isascii() or not row["reference"].isdecimal()
                or len(row["reference"]) > 64
                or row["source_id"] in seen):
            raise ValueError("source audit row identity invalid")
        seen.add(row["source_id"])
        safe.append(dict(row))
    if (document.get("fingerprint") != _digest([owner,first,last,safe])
            or document.get("_id") != _digest([
                "original-salla-monitor-audit", owner, first, last,
                document["fingerprint"]
            ])):
        raise ValueError("source audit generation integrity invalid")
    return safe, stamp, first, last


def unknown(reason="not_connected"):
    return {
        "category": "orders", "origin": "original_salla_source",
        "coverage": reason, "count": None,
        "observed_count": None, "as_of": None,
        "items": [], "more_items": False, "more_audits": False,
        "source_full_inventory_verified": False,
        "financial_effects_checked": False,
        "financial_posting_performed": False,
    }


async def saved_native_salla_gaps(db, owner, *, limit=MAX_ITEMS):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("source audit owner invalid")
    if type(limit) is not int or not 1 <= limit <= MAX_ITEMS:
        raise ValueError("source audit response limit invalid")
    audits = await db[COLLECTION].find(
        {"owner_id": owner, "schema": SCHEMA}, PROJECTION,
        max_time_ms=1800,
    ).sort([("observed_at",-1),("_id",1)]).limit(MAX_AUDITS+1).to_list(MAX_AUDITS+1)
    if not audits:
        return unknown()
    views = audits[:MAX_AUDITS]
    observed, used, dates = [], set(), []
    for document in views:
        try:
            rows, scanned, first, last = _verified(document, owner)
        except ValueError:
            return unknown("invalid_projection")
        dates.append({"from_date":first,"to_date":last,"observed_at":scanned})
        for row in rows:
            if row["source_id"] in used:
                continue   # newest observed source identity takes precedence
            used.add(row["source_id"])
            observed.append(row)
    return {
        "category": "orders", "origin": "original_salla_source",
        "coverage": "partial", "count": None,
        "observed_count": len(observed), "as_of": dates[0]["observed_at"],
        "items": observed[:limit],
        "more_items": len(observed) > limit,
        "more_audits": len(audits) > MAX_AUDITS,
        "date_windows": dates,
        "source_full_inventory_verified": False,
        "financial_effects_checked": False,
        "financial_posting_performed": False,
    }
