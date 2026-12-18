"""Read-only saved driver cash and noncash direct-post job exception monitor.

The EXISTING durable delivery event/job remains the sole producer and its
existing financial worker remains the only writer. Held jobs are source-review
candidates, NEVER proof that a second journal entry should be created.
Unscheduled, owner scoped, bounded and off all finance/report request paths.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from datetime import datetime, timezone

EVENTS = "store_delivery_events"
MAX_ROWS = 300
SOURCE = {
    "cash_receipts": ("cash", "operational_cash_job", "operational_cash_posting"),
    "drivers": ("noncash", "operational_noncash_job", "operational_noncash_posting"),
}
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "event_type": 1,
    "order_id": 1, "order_number": 1, "payment_method": 1,
    "occurred_at": 1, "operational_cash_job.status": 1,
    "operational_cash_job.reason": 1,
    "operational_cash_posting.status": 1,
    "operational_cash_posting.order_id": 1,
    "operational_noncash_job.status": 1,
    "operational_noncash_job.reason": 1,
    "operational_noncash_posting.status": 1,
    "operational_noncash_posting.order_id": 1,
}


def _date(value):
    if isinstance(value, datetime):
        return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None
                else value).astimezone(timezone.utc)
    if not isinstance(value, str):
        raise ValueError("delivery job source time missing")
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if t.utcoffset() is None:
            raise ValueError("delivery timestamp has no timezone")
        return t.astimezone(timezone.utc)
    except (ValueError, TypeError) as exc:
        raise ValueError("delivery source time invalid") from exc


def _observation(as_of):
    now = datetime.now(timezone.utc) if as_of is None else as_of
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("delivery job observation timezone invalid")
    return now.astimezone(timezone.utc)


def prepared_delivery_job_cases(snapshot, events, *, owner_id, category, as_of=None):
    if category not in SOURCE:
        raise ValueError("unsupported delivery job monitor category")
    if (not isinstance(owner_id, str) or not owner_id
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"):
        raise ValueError("delivery job monitor owner/source invalid")
    start = _date(snapshot.get("started_at"))
    now = _observation(as_of)
    if start > now:
        raise ValueError("delivery job opening is in the future")
    if not isinstance(events, (list, tuple)) or len(events) > MAX_ROWS:
        raise ValueError("saved delivery job monitor cursor too large")
    group, jobkey, markerkey = SOURCE[category]
    findings, seen = [], set()
    for event in events:
        if not isinstance(event, dict) or event.get("user_id") != owner_id:
            raise ValueError("delivery job tenant mismatch")
        identity, number = event.get("id"), event.get("order_number")
        if number in (None, ""):
            # Native saved delivery events link order_id, not order_number.
            # Label that actual source identifier without inventing a number.
            order_id = event.get("order_id")
            if isinstance(order_id, str) and 0 < len(order_id) <= 140:
                number = "معرف الطلب " + order_id
        if (not isinstance(identity, str) or not identity or len(identity) > 160
                or identity in seen or not isinstance(number, (str, int))
                or not str(number).strip() or len(str(number)) > 160):
            raise ValueError("delivery job identity missing or duplicated")
        seen.add(identity)
        if event.get("event_type") != "store_delivery_delivered":
            continue
        method = event.get("payment_method")
        if not (method == "cash" if group == "cash"
                else method in (None, "card_terminal", "bank_transfer")):
            continue
        if not start <= _date(event.get("occurred_at")) <= now:
            continue
        job = event.get(jobkey)
        if not isinstance(job, dict):
            continue
        status = job.get("status")
        marker = event.get(markerkey)
        if status == "done":
            # Job completion is NOT complete proof of the saved financial
            # effect. A matching posted marker is only enough to omit it
            # from the review queue, not certify total accounting coverage.
            if (isinstance(marker, dict) and marker.get("status") == "posted"
                    and marker.get("order_id") == str(event.get("order_id") or "")):
                continue
            code = "driver_delivery_job_marker_inconsistent"
            note = "انتهت معالجة التوصيل لكن دليل أثر القيد محفوظ بصورة غير مطابقة"
        elif status == "held" and isinstance(job.get("reason"), str) and job["reason"]:
            code = "driver_delivery_post_held_for_review"
            note = "حركة توصيل متعثرة بسبب دليل المصدر أو شروط الاستحقاق الحالية"
        else:
            # A pending/processing/retry job can legitimately be in progress.
            # Do not flag it as missing money without explicit hold evidence.
            continue
        findings.append({
            **identity_fields(owner_id, "event", identity),
            "source_id": identity, "reference": str(number),
            "source_type": "saved_cash_delivery_job" if group == "cash"
                            else "saved_noncash_driver_job",
            "status": "needs_review", "reason_code": code,
            "reason_label": note, "currency": "SAR",
        })
    return {
        "category": category, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_delivery_post_job_metadata_not_committed_effect_inventory",
    }


async def collect_saved_delivery_job_cases(db, owner_id, *, category):
    """Worker-only bounded saved delivery event read; no binary or PII."""
    if category not in SOURCE or not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("delivery monitor reader scope invalid")
    observed_at = _observation(None)
    from operational_state_pages import read_view
    snapshot = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1},
    )
    # An empty advancing cursor has no page on which to run validation.
    # Check the same active period and observation clock before source reads.
    prepared_delivery_job_cases(
        snapshot, [], owner_id=owner_id, category=category, as_of=observed_at,
    )
    group, jobkey, _ = SOURCE[category]
    methods = ["cash"] if group == "cash" else [None, "card_terminal", "bank_transfer"]
    query = {"user_id": owner_id, "event_type": "store_delivery_delivered",
         "payment_method": {"$in": methods},
         jobkey + ".status": {"$in": ["held", "done"]}}
    from operational_monitor_source_batches import source_batches, combine_candidates
    pages = []
    async for rows in source_batches(db, EVENTS, query, FIELDS, owner_id=owner_id, size=MAX_ROWS):
        pages.append(prepared_delivery_job_cases(snapshot, rows, owner_id=owner_id, category=category, as_of=observed_at))
    return combine_candidates(category, pages,
        "paged_saved_delivery_post_job_metadata_not_committed_effect_inventory")
