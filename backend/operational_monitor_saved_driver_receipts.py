"""Read-only saved driver POS/bank receipt review candidates.

Unscheduled, unmounted and independent of delivery/financial posting. Reads
existing review and receipt metadata, NEVER receipt bytes or customer data.
An approved review is not proof of a committed monetary effect; this candidate
scan always has PARTIAL coverage until validated financial facts are supplied.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re

MAX_REVIEWS = 250
MAX_RECEIPTS = 500
HEX = re.compile(r"[a-f0-9]{64}\Z")
REVIEWS = "store_delivery_payment_reviews"
RECEIPTS = "store_delivery_receipts"
OPERATIONAL_STATE = "operational_balance_states_v1"
PERIOD_FIELDS = {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1}
MANUAL_POLICY = "employee_manual_receipt_approval_v1"
FIELDS_REVIEW = {
    "_id": 0, "user_id": 1, "id": 1, "assignment_id": 1,
    "driver_id": 1, "order_id": 1, "order_number": 1,
    "status": 1, "payment_method": 1, "receipt_reference": 1,
    "amount": 1, "currency": 1,
    "manual_approval_policy": 1, "manual_approval_event_id": 1,
    "financial_source": 1, "accounting_posting_status": 1,
    "operational_event_id": 1,
    "submitted_at": 1, "reviewed_at": 1,
}
FIELDS_RECEIPT = {
    "_id": 0, "user_id": 1, "assignment_id": 1, "driver_id": 1,
    "token": 1, "status": 1, "sha256": 1, "review_status": 1,
    # No `content`, `receipt_url`, bank identifiers, address or phone.
}


def _instant(value):
    if isinstance(value, datetime):
        result = value
    elif type(value) is str and value and value == value.strip():
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("receipt action date invalid")
    if result.utcoffset() is None:
        raise ValueError("receipt action date has no timezone")
    return result.astimezone(timezone.utc)


def _period(started_at, as_of):
    try:
        start = _instant(started_at)
        clock = _instant(as_of if as_of is not None else datetime.now(timezone.utc))
        if start > clock:
            raise ValueError("operational period has not started")
        return start, clock
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("receipt monitor operational period invalid") from exc


async def receipt_operational_period(db, owner_id, *, as_of=None):
    """Read only the active exact owner's period, before source queue reads."""
    period = await db[OPERATIONAL_STATE].find_one(
        {"_id": owner_id, "owner_id": owner_id}, PERIOD_FIELDS,
        max_time_ms=1500,
    )
    if (type(period) is not dict or period.get("_id") != owner_id
            or period.get("owner_id") != owner_id or period.get("status") != "active"):
        raise ValueError("receipt monitor operational period unavailable")
    return _period(period.get("started_at"), as_of)


def _amount(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = Decimal(str(value))
        return format(n, ".2f") if n.is_finite() and n > 0 and n == n.quantize(Decimal("0.01")) else None
    except (ValueError, InvalidOperation, TypeError):
        return None


def prepared_driver_receipt_candidates(reviews, receipts, *, owner_id, started_at,
                                       as_of=None):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("driver monitor owner missing")
    if (not isinstance(reviews, (list, tuple)) or len(reviews) > MAX_REVIEWS
            or not isinstance(receipts, (list, tuple)) or len(receipts) > MAX_RECEIPTS):
        raise ValueError("driver monitor source scope too large")
    start, clock = _period(started_at, as_of)
    by_assignment = {}
    for receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("user_id") != owner_id:
            raise ValueError("driver monitor receipt tenant mismatch")
        assignment = receipt.get("assignment_id")
        if not isinstance(assignment, str) or not assignment:
            raise ValueError("driver monitor receipt assignment missing")
        by_assignment.setdefault(assignment, []).append(receipt)

    found, seen = [], set()
    for review in reviews:
        if not isinstance(review, dict) or review.get("user_id") != owner_id:
            raise ValueError("driver monitor review tenant mismatch")
        rid, assignment, driver = (review.get(key) for key in ("id", "assignment_id", "driver_id"))
        number = review.get("order_number")
        if (not isinstance(rid, str) or not rid or rid in seen
                or not isinstance(assignment, str) or not assignment
                or not isinstance(driver, str) or not driver
                or not isinstance(number, (str, int)) or not str(number)):
            raise ValueError("driver monitor review identity missing or duplicated")
        seen.add(rid)
        status, method = review.get("status"), review.get("payment_method")
        if status in {"rejected", "cancelled"}:
            continue
        row = {
            **identity_fields(owner_id, "receipt", rid, "store_driver", driver),
            "source_id": rid, "reference": str(number),
            "source_type": "store_driver_payment_receipt",
            "currency": "SAR",
        }
        # Pending work belongs to the submission's period. Approval is a
        # separate current action, so an old receipt approved now is retained.
        # Every native approval rail stores reviewed_at; a missing timestamp
        # cannot be replaced by the submission date or today's date.
        try:
            action = _instant(review.get("reviewed_at" if status == "approved" else "submitted_at"))
        except (ValueError, TypeError, OverflowError):
            row.update(
                status="source_unavailable", reason_code="driver_receipt_action_date_unverified",
                reason_label="تاريخ تقديم الإيصال أو اعتماده غير مثبت؛ يلزم دليل التاريخ لتحديد فترة المتابعة")
            found.append(row)
            continue
        if action < start or action > clock:
            continue
        amount = _amount(review.get("amount")) if review.get("currency", "SAR") == "SAR" else None
        if amount is None:
            row.update(
                status="needs_review", reason_code="driver_collection_amount_unverified",
                reason_label="مبلغ التحصيل أو عملته غير مثبتين")
            found.append(row)
            continue
        row["amount"] = amount
        if method not in {"bank_transfer", "card_terminal"} or status not in {"pending", "approved"}:
            row.update(
                status="source_unavailable", reason_code="driver_receipt_status_unverified",
                reason_label="نوع أو حالة إيصال الموصل لا يطابق مصدر الاعتماد")
            found.append(row)
            continue

        token = review.get("receipt_reference")
        candidates = by_assignment.get(assignment, [])
        matches = [receipt for receipt in candidates
                   if receipt.get("driver_id") == driver and receipt.get("token") == token]
        if status == "approved":
            # The approved #2446 policy separately acknowledges a receipt
            # BEFORE the existing financial worker has posted any bank/POS
            # effect. These are saved source-status observations ONLY, not
            # signed-decision/GL/bank proof. Do not read or trigger the worker.
            if review.get("manual_approval_policy") == MANUAL_POLICY:
                ack = review.get("manual_approval_event_id")
                stage = review.get("accounting_posting_status")
                financial = review.get("financial_source")
                if (type(ack) is not str or not HEX.fullmatch(ack)):
                    row.update(
                        status="needs_review",
                        reason_code="manual_driver_receipt_acknowledgement_unverified",
                        reason_label="اعتماد الإيصال مسجل لكن رابط القرار الأصلي غير مثبت")
                elif stage == "queued" and financial == "manual":
                    row.update(
                        status="awaiting_execution",
                        reason_code="manual_driver_receipt_accounting_queued",
                        reason_label="اعتماد الإيصال محفوظ والمعالجة المحاسبية في الانتظار؛ لم يثبت تسجيل الأثر المالي")
                elif stage == "pending_accounting" and financial == "manual":
                    row.update(
                        status="needs_review",
                        reason_code="manual_driver_receipt_accounting_pending",
                        reason_label="اعتماد الإيصال محفوظ لكن المعالجة المحاسبية تحتاج مراجعة")
                elif stage == "posted" and financial == "operational":
                    row.update(
                        status="source_unavailable",
                        reason_code="manual_driver_receipt_posted_effect_unverified",
                        reason_label="تظهر علامة تسجيل الأثر المالي؛ يلزم تحقق مستقل من الحركة الأصلية")
                else:
                    row.update(
                        status="needs_review",
                        reason_code="manual_driver_receipt_accounting_status_conflict",
                        reason_label="حالة الاعتماد لا تطابق حالة معالجة الإيصال؛ راجع المصدر")
            else:
                # A legacy approval still needs independent canonical effect
                # verification, never treat approved as a sealed journal.
                row.update(
                    status="source_unavailable", reason_code="approved_receipt_effect_not_checked",
                    reason_label="تم اعتماد الإيصال ولم تكتمل مطابقة القيد الفعلي")
            found.append(row)
            continue
        if (not isinstance(token, str) or not token.strip() or len(matches) != 1
                or matches[0].get("status") != "bound"
                or not isinstance(matches[0].get("sha256"), str)
                or not HEX.fullmatch(matches[0]["sha256"])
                or matches[0].get("review_status") == "approved"):
            row.update(
                status="needs_review", reason_code="driver_receipt_proof_missing",
                reason_label="إيصال الموصل غير مربوط أو يحتاج فحص إثباته")
        else:
            row.update(
                status="awaiting_approval", reason_code="driver_receipt_approval_pending",
                reason_label="إيصال شبكة أو تحويل مرفق بانتظار اعتماد المحاسب")
        found.append(row)
    return {
        "category": "driver_receipts", "coverage": "partial",
        "count": None, "observed_count": len(found), "findings": found,
        "source_reads_performed": False, "financial_posting_performed": False,
        "provenance": "saved_driver_receipt_metadata_only",
    }


async def collect_saved_driver_receipt_candidates(db, owner_id, *, as_of=None):
    """Worker-only DB collector. Never approve receipts or read their binary."""
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("driver monitor owner missing")
    start, clock = await receipt_operational_period(db, owner_id, as_of=as_of)
    reviews = await db[REVIEWS].find(
        {"user_id": owner_id, "status": {"$in": ["pending", "approved"]}},
        FIELDS_REVIEW, max_time_ms=1500,
    ).sort([("id", 1)]).limit(MAX_REVIEWS + 1).to_list(MAX_REVIEWS + 1)
    if len(reviews) > MAX_REVIEWS:
        raise ValueError("driver monitor review cursor not fully bounded")
    assignment_ids = [r.get("assignment_id") for r in reviews]
    if not assignment_ids:
        return {**prepared_driver_receipt_candidates(
            [], [], owner_id=owner_id, started_at=start, as_of=clock,
        ), "source_reads_performed": True}
    receipts = await db[RECEIPTS].find(
        {"user_id": owner_id, "assignment_id": {"$in": assignment_ids},
         "status": "bound"}, FIELDS_RECEIPT, max_time_ms=1500,
    ).sort([("assignment_id", 1), ("token", 1)]).limit(MAX_RECEIPTS + 1).to_list(MAX_RECEIPTS + 1)
    if len(receipts) > MAX_RECEIPTS:
        raise ValueError("driver monitor receipt cursor not fully bounded")
    result = prepared_driver_receipt_candidates(
        reviews, receipts, owner_id=owner_id, started_at=start, as_of=clock,
    )
    return {**result, "source_reads_performed": True}
