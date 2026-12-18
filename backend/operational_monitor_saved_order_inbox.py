"""Saved signed-Salla payment inbox exceptions: independent, review-only monitor.

The existing prospective writer owns all financial posting. We inspect its
persisted *metadata* without loading the signed webhook payload, claim secret,
or financial balances. A pending/done event is NOT automatically a sale due.
This module cannot issue a posting command, retry a job, or claim an absolute
missing-order count; it is deliberately unmounted and unscheduled.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re

INBOX = "salla_payment_update_inbox"
MAX_EVENTS = 300
HEX = re.compile(r"[a-f0-9]{64}\Z")
FIELDS = {
    "_id": 1, "user_id": 1, "merchant_id": 1, "order_number": 1,
    "state": 1, "event.event": 1, "created_at": 1,
    "operational_prospective_hold.reason": 1,
    "operational_prospective_payment.schema": 1,
    "operational_prospective_payment.status": 1,
    "operational_prospective_payment.effect": 1,
    "operational_prospective_payment.event_ref": 1,
    "operational_prospective_payment.order_number": 1,
    "manual_payment_check.status": 1,
}
SOURCE_EVENTS = frozenset({"order.created", "order.updated", "order.payment.updated"})


def _utc(value):
    # Mongo UTC datetime may be returned as naive, unlike external Salla time.
    if not isinstance(value, datetime):
        raise ValueError("signed Salla inbox timestamp missing")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _observation(as_of):
    now = datetime.now(timezone.utc) if as_of is None else as_of
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("signed order monitor observation timezone invalid")
    return now.astimezone(timezone.utc)


def prepared_saved_order_inbox(snapshot, events, *, owner_id, as_of=None):
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not isinstance(snapshot.get("started_at"), str)):
        raise ValueError("signed order monitor owner or active opening invalid")
    try:
        start = datetime.fromisoformat(snapshot["started_at"].replace("Z", "+00:00"))
        if start.utcoffset() is None:
            raise ValueError("opening timezone invalid")
    except (TypeError, ValueError) as exc:
        raise ValueError("signed order monitor opening invalid") from exc
    now = _observation(as_of)
    if start > now:
        raise ValueError("signed order monitor opening is in the future")
    if not isinstance(events, (list, tuple)) or len(events) > MAX_EVENTS:
        raise ValueError("signed order monitor inbox exceeds bounded scope")

    found, seen = [], set()
    for event in events:
        if not isinstance(event, dict) or event.get("user_id") != owner_id:
            raise ValueError("signed order monitor tenant mismatch")
        event_id = event.get("_id")
        number = event.get("order_number")
        merchant = event.get("merchant_id")
        if (not isinstance(event_id, str) or not HEX.fullmatch(event_id)
                or event_id in seen or not isinstance(number, str)
                or not number.strip() or len(number) > 150
                or not isinstance(merchant, str) or not merchant.strip()):
            raise ValueError("signed order monitor event identity invalid")
        seen.add(event_id)
        created = _utc(event.get("created_at"))
        if not start.astimezone(timezone.utc) <= created <= now:
            continue
        type_ = (event.get("event") or {}).get("event")
        if type_ not in SOURCE_EVENTS:
            continue
        state = event.get("state")
        if state not in {"pending", "done"}:
            # Cancelled or dead-letter attempts need their own source
            # provenance and never become fabricated missing sales.
            continue
        marker = event.get("operational_prospective_payment")
        if state == "done" and isinstance(marker, dict):
            # Marker is not the booked ledger authority. A plausible durable
            # posted marker is merely a reason not to flag the source event.
            if (marker.get("schema") == 1 and marker.get("status") == "posted"
                    and marker.get("effect") in {"posted", "already_posted"}
                    and marker.get("event_ref") == event_id
                    and marker.get("order_number") == number):
                continue
            code = "saved_paid_order_receipt_conflict"
            status = "needs_review"
            label = "تعارض مرجع ترحيل حدث دفع محفوظ؛ راجع القيد الفعلي"
        elif state == "done":
            # A successfully processed event without this OPTIONAL prospective
            # marker often belongs to the normal writer and is not a debt.
            # Show it only when an explicit, persisted financial hold exists.
            hold = event.get("operational_prospective_hold")
            manual = event.get("manual_payment_check")
            if not ((isinstance(hold, dict) and hold.get("reason"))
                    or (isinstance(manual, dict) and manual.get("status"))):
                continue
            code = "completed_order_event_requires_financial_review"
            status = "needs_review"
            label = "انتهى حدث الدفع وبقيت مراجعة مالية محفوظة دون مطابقة مثبتة"
        else:
            hold = event.get("operational_prospective_hold")
            manual = event.get("manual_payment_check")
            if isinstance(hold, dict) and isinstance(hold.get("reason"), str) and hold["reason"]:
                code = "pending_order_financial_source_hold"
                status = "needs_review"
                label = "حدث دفع معلق بسبب دليل المصدر أو حساب التحصيل"
            elif isinstance(manual, dict) and manual.get("status"):
                code = "pending_order_payment_manual_review"
                status = "needs_review"
                label = "حدث طلب بانتظار مراجعة إثبات دفع"
            else:
                # A queued event may be about a normal fulfillment update;
                # neither pending nor payment-updated status is payment proof.
                continue
        found.append({
            "source_id": event_id,
            "reference": number,
            "source_type": "signed_salla_order_inbox",
            "status": status,
            "reason_code": code,
            "reason_label": label,
            # Never surface signed event, merchant ID, token, customer data,
            # or a guessed amount/provider from fulfillment status.
        })
        hold = event.get("operational_prospective_hold")
        from operational_monitor_saved_source_issues import HOLD_LABELS
        reason = hold.get("reason") if isinstance(hold,dict) else None
        if isinstance(reason,str) and reason in HOLD_LABELS and code in {"pending_order_financial_source_hold", "completed_order_event_requires_financial_review"}:
            found[-1]["reason_code"] = reason
            found[-1]["reason_label"] = HOLD_LABELS[reason]
    return {
        "category": "orders", "coverage": "partial", "count": None,
        "observed_count": len(found), "findings": found,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_signed_order_event_inbox_without_complete_paid_inventory",
    }


async def collect_saved_order_inbox_candidates(db, owner_id):
    """Dedicated worker read, never in finance route or Salla writer."""
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("signed order monitor owner invalid")
    observed_at = _observation(None)
    from operational_state_pages import read_view
    state = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1},
    )
    try:
        start = datetime.fromisoformat(state["started_at"].replace("Z", "+00:00"))
        if start.utcoffset() is None:
            raise ValueError("opening must be zoned")
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("signed order monitor opening invalid") from exc
    # Query only events that have an *explicit* financial review/receipt fact.
    # Normal completed/no-money order updates must never crowd out genuine
    # cases on this small, owner-scoped candidate screen.
    query = {"user_id": owner_id,
         "created_at": {"$gte": start.astimezone(timezone.utc)},
         "event.event": {"$in": sorted(SOURCE_EVENTS)},
         "$or": [
             {"operational_prospective_hold.reason": {"$exists": True}},
             {"manual_payment_check.status": {"$exists": True}},
             {"operational_prospective_payment": {"$exists": True}},
         ]}
    from operational_monitor_source_batches import source_batches, combine_candidates
    pages = []
    async for events in source_batches(db, INBOX, query, FIELDS, owner_id=owner_id, size=MAX_EVENTS):
        pages.append(prepared_saved_order_inbox(state, events, owner_id=owner_id, as_of=observed_at))
    return combine_candidates("orders", pages,
        "paged_saved_signed_order_event_inbox_without_complete_paid_inventory")
