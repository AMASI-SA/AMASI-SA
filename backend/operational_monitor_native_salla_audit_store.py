"""Optional immutable source-audit evidence for original Salla order gaps.

Unlike the shared 'orders' monitor header, this collection stores one
independent original-Salla date-window observation without overwriting the
signed-event review inventory. It is private/owner-scoped, off by default and
contains ONLY fixed source identity/review codes, never financial money,
customer PII, payment credentials or original Salla API payloads.

Publishing these source diagnostics is NOT posting a financial journal and is
NOT certifying a complete source-to-ledger reconciliation.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os

COLLECTION = "operational_accounting_monitor_native_salla_audits_v1"
FLAG = "MEZAN_MONITOR_NATIVE_SALLA_ORDER_SCAN_ENABLED"
SOURCE = "native_salla_daily_source_gap_review_only_not_posted_ledger"
MAX_DAYS = 7
MAX_ROWS = 1260
ALLOWED = {
    "needs_review": frozenset({
        "salla_order_absent_from_mezan_source",
        "salla_order_local_identity_or_freshness_conflict",
    }),
    "source_unavailable": frozenset({"salla_order_created_at_unverified"}),
}
FIELDS = frozenset({
    "source_id", "reference", "source_type", "currency",
    "status", "reason_code", "reason_label",
})
LABELS = {
    "salla_order_absent_from_mezan_source":
        "الطلب موجود في سلة ولم يصل مصدره إلى ميزان؛ راجع المزامنة والقيد",
    "salla_order_local_identity_or_freshness_conflict":
        "هوية الطلب أو حداثة مصدره في ميزان تحتاج مراجعة",
    "salla_order_created_at_unverified":
        "تاريخ إنشاء طلب سلة غير مثبت ضمن فترة المراقبة",
}


def _utc(value):
    if not isinstance(value, str):
        raise ValueError("native Salla source audit observation time invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.utcoffset() is None:
            raise ValueError("missing timezone")
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("native Salla source audit observation time invalid") from exc
    return result.astimezone(timezone.utc).isoformat()


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def make_audit_document(source, *, owner_id, observed_at):
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 200 or not isinstance(source, dict)
            or source.get("enabled") is not True
            or source.get("category") != "orders"
            or source.get("coverage") != "partial"
            or source.get("count") is not None
            or source.get("source_full_inventory_verified") is not False
            or source.get("financial_effects_checked") is not False
            or source.get("source_reads_performed") is not True
            or source.get("financial_posting_performed") is not False
            or source.get("provenance") != SOURCE):
        raise ValueError("native Salla audit source authority incomplete")
    found = source.get("findings")
    if (not isinstance(found, list) or len(found) > MAX_ROWS
            or type(source.get("observed_count")) is not int
            or source["observed_count"] != len(found)
            or type(source.get("date_windows_checked")) is not int
            or not 1 <= source["date_windows_checked"] <= MAX_DAYS
            or type(source.get("pages_checked")) is not int
            or not source["date_windows_checked"] <= source["pages_checked"] <= MAX_DAYS * 6):
        raise ValueError("native Salla audit candidate list incomplete")
    first, last = source.get("from_date"), source.get("to_date")
    if (not isinstance(first, str) or not isinstance(last, str)
            or len(first) != 10 or len(last) != 10):
        raise ValueError("native Salla audit date window missing")
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last)
    except ValueError as exc:
        raise ValueError("native Salla audit date window invalid") from exc
    if end < start or (end - start).days + 1 != source["date_windows_checked"]:
        raise ValueError("native Salla audit date window inconsistent")
    rows, seen = [], set()
    for item in found:
        if (not isinstance(item, dict) or set(item) - FIELDS
                or item.get("source_type") != "native_salla_order_list"
                or not isinstance(item.get("status"), str)
                or item.get("reason_code") not in ALLOWED.get(item.get("status"), ())
                or item.get("currency") not in (None, "")
                or not isinstance(item.get("source_id"), str)
                or not item["source_id"].startswith("salla-source:")
                or len(item["source_id"]) > len("salla-source:") + 64
                or not item["source_id"][len("salla-source:"):].isascii()
                or not item["source_id"][len("salla-source:"):].isdecimal()
                or not isinstance(item.get("reference"), str)
                or not item["reference"].isascii()
                or not item["reference"].isdecimal()
                or len(item["reference"]) > 64
                or not isinstance(item.get("reason_label"), str)
                or len(item["reason_label"]) > 180):
            raise ValueError("native Salla audit finding invalid or unsafe")
        if item["source_id"] in seen:
            raise ValueError("native Salla audit repeated source identity")
        seen.add(item["source_id"])
        rows.append({
            "source_id": item["source_id"],
            "reference": item["reference"],
            "source_type": "native_salla_order_list",
            "status": item["status"],
            "reason_code": item["reason_code"],
            "reason_label": LABELS[item["reason_code"]],
        })
    rows.sort(key=lambda value: (value["source_id"], value["reason_code"]))
    scanned = _utc(observed_at)
    fingerprint = _digest([owner_id, first, last, rows])
    return {
        "_id": _digest(["original-salla-monitor-audit",owner_id,first,last,fingerprint]),
        "schema": "operational-native-salla-source-audit-v1",
        "owner_id": owner_id, "from_date": first, "to_date": last,
        "observed_at": scanned, "fingerprint": fingerprint,
        "coverage": "partial", "count": None,
        "observed_count": len(rows), "financial_effects_checked": False,
        "source_full_inventory_verified": False,
        "date_windows_checked": source["date_windows_checked"],
        "pages_checked": source["pages_checked"],
        "findings": rows,
    }


async def stage_native_salla_source_audit(
        db, *, owner_id, bound_owner_id, source, observed_at):
    """Optional one-way insert-only monitor evidence, NEVER ledger posting.

    No existing source gets modified. The source call must have completed
    separately in the authenticated owner-bound worker. A duplicate audit
    generation is idempotent through its deterministic immutable _id.
    """
    if os.environ.get(FLAG) != "1":
        return {"enabled": False, "financial_posting_performed": False,
                "source_reads_performed": False}
    if (not isinstance(owner_id, str) or not owner_id
            or owner_id != bound_owner_id):
        raise ValueError("native Salla source audit owner binding invalid")
    document = make_audit_document(source, owner_id=owner_id,
                                   observed_at=observed_at)
    await db[COLLECTION].update_one(
        {"_id": document["_id"], "owner_id": owner_id},
        {"$setOnInsert": document}, upsert=True,
    )
    return {
        "enabled": True, "generation": document["_id"],
        "coverage": "partial", "certified_count": None,
        "observed_count": document["observed_count"],
        "financial_posting_performed": False,
        "collections_written": [COLLECTION],
    }
