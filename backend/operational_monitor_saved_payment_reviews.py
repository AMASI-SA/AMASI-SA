"""Owner-scoped saved electronic payment evidence exceptions for monitoring.

Uses the EXISTING payment_evidence_review_inbox already recorded by the signed
Salla ingestion workflow. It does NOT classify an unverified payment as paid,
does not retry posting, and does not claim an absent financial journal.
No changes to order/payment writers or operational reports.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from datetime import datetime, timezone

from operational_payment_evidence_review import (
    PENDING_KEY, ALLOWED_PROVIDERS, ALLOWED_EVENTS, ALLOWED_REASONS,
)

MAX_REVIEWS = 600
MAX_ID = 256


def _instant(value):
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def prepared_saved_payment_reviews(snapshot, *, owner_id, as_of=None):
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not isinstance(snapshot.get("started_at"), str)
            or not snapshot["started_at"]):
        raise ValueError("payment evidence monitor owner or active window invalid")
    now = datetime.now(timezone.utc) if as_of is None else as_of
    start = _instant(snapshot["started_at"])
    if (not isinstance(now, datetime) or now.utcoffset() is None
            or start is None or start > now):
        raise ValueError("payment evidence monitor active window invalid")
    reviews = snapshot.get(PENDING_KEY, {})
    if not isinstance(reviews, dict) or len(reviews) > MAX_REVIEWS:
        raise ValueError("saved payment evidence review inventory unbounded")
    findings, seen = [], set()
    for key, record in reviews.items():
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("unverified payment review key malformed")
        if not isinstance(record, dict) or record.get("key") != key:
            raise ValueError("unverified payment review identity conflict")
        if key in seen:
            raise ValueError("duplicated saved payment evidence review")
        seen.add(key)
        if record.get("status") != "pending_evidence":
            # A reviewed/resolved record never becomes an artificial missing
            # payment merely because it remains in historical metadata.
            continue
        order_id, provider, event = (
            record.get("order_id"), record.get("provider"), record.get("event_type"))
        # This is the date the native workflow queued a SOURCE REVIEW, not
        # a capture date. An old order may have a current review action.
        reviewed_at = _instant(record.get("created_at"))
        if reviewed_at is None:
            findings.append({
                "source_id": key,
                "reference": order_id if isinstance(order_id, str) and 0 < len(order_id) <= MAX_ID
                             else "مراجعة غير محددة",
                "source_type": "existing_salla_payment_evidence_review",
                "status": "source_unavailable",
                "reason_code": "payment_evidence_review_date_unverified",
                "reason_label": "تاريخ إنشاء مراجعة دليل الدفع غير مثبت؛ لا يمكن نسبتها للفترة الحالية",
            })
            continue
        if not start <= reviewed_at <= now:
            continue
        reasons = record.get("reason_codes")
        if (not isinstance(order_id, str) or not order_id or len(order_id) > MAX_ID
                or provider not in ALLOWED_PROVIDERS or event not in ALLOWED_EVENTS
                or not isinstance(reasons, list) or len(reasons) > 20
                or any(not isinstance(r, str) or r not in ALLOWED_REASONS for r in reasons)):
            findings.append({
                "source_id": key,
                "reference": order_id if isinstance(order_id, str) and 0 < len(order_id) <= MAX_ID
                             else "مراجعة غير محددة",
                "source_type": "existing_salla_payment_evidence_review",
                "status": "source_unavailable",
                "reason_code": "payment_evidence_review_incomplete",
                "reason_label": "بيانات مراجعة الدفع غير مكتملة؛ يلزم فحص المصدر",
            })
            continue
        findings.append({
            **identity_fields(owner_id, "order", order_id, "provider", provider),
            "source_id": key, "reference": order_id,
            "source_type": "existing_salla_payment_evidence_review",
            "status": "needs_review",
            "reason_code": "payment_capture_evidence_pending",
            "reason_label": "إثبات التحصيل الإلكتروني لهذا الطلب لم يكتمل ويحتاج مراجعة",
            # No amount: order status or gross is not actual paid cash.
        })
    return {
        "category": "order_payments", "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "existing_salla_electronic_payment_review_not_paid_inventory",
    }


async def collect_saved_payment_evidence_reviews(db, owner_id):
    """Independent worker-only saved read. No live Salla, capture or GL calls."""
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("payment monitor owner invalid")
    from operational_state_pages import read_view
    state = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1,
         "started_at": 1, PENDING_KEY: 1},
    )
    return prepared_saved_payment_reviews(state, owner_id=owner_id)
