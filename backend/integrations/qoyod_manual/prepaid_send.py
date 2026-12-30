"""Settled prepaid jobs, fenced by the existing accounting and sender proof."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .reference_review import (
    PRELOOKUP_ID_FIELDS, ReviewRequired, settled_facts, verified_accounting,
)
from .send import ManualSendRefused, _check_prepaid_scope


async def _current_settled_facts(db, owner, number):
    from .payment_recheck import recheck_payment_read_only

    try:
        payment = await recheck_payment_read_only(
            db, orders_user_id=owner, order_number=number)
        facts = settled_facts(payment, number)
    except ReviewRequired as exc:
        raise ManualSendRefused(
            "authoritative_payment_not_eligible",
            "لم يثبت سداد الطلب بالكامل من سلة؛ لم تُرسل الفاتورة.") from exc
    except Exception as exc:
        raise ManualSendRefused(
            "authoritative_payment_refresh_failed",
            "تعذر التحقق من السداد الحالي من سلة؛ لم تُرسل الفاتورة.") from exc
    _check_prepaid_scope(True, facts[0], facts[0])
    return facts


def _positive_id(value):
    text = str(value)
    return text.isascii() and text.isdigit() and int(text) > 0


async def _confirmed_receipt(db, number, actor, result):
    if (not isinstance(result, dict) or result.get("ok") is not True
            or str(result.get("order_number")) != number or result.get("invoice_only")
            or not all(_positive_id(result.get(key)) for key in ("invoice_id", "payment_id"))):
        raise ManualSendRefused(
            "prepaid_receipt_unconfirmed", "يلزم التحقق من الفاتورة والسداد قبل أي إعادة إرسال")
    lock = await db.qoyod_manual_send_locks.find_one({
        "user_id": "main", "order_number": number, "actor": actor, "status": "succeeded"})
    if (not lock or str(lock.get("manual_qoyod_invoice_id")) != str(result["invoice_id"])
            or str(lock.get("manual_qoyod_payment_id")) != str(result["payment_id"])):
        raise ManualSendRefused(
            "prepaid_receipt_unconfirmed", "يلزم مطابقة قفل الفاتورة والسداد قبل أي إعادة إرسال")


async def _resolve_same_amount_hold(db, hold, actor, result):
    if not hold or hold.get("code") != "qoyod_preflight_total_mismatch":
        return
    # A concurrent hold or changed retry evidence must retain its own history.
    fields = ("user_id", "order_number", "status", "code", "run_id", "last_seen_at",
              "attempt_count", "detail", "manual_retry_attempt_count", "last_manual_retry_at",
              "last_manual_retry_error", "resolved_at", *PRELOOKUP_ID_FIELDS)
    selector = {"_id": hold["_id"], **{key: {"$eq": hold.get(key)} for key in fields}}
    await db.qoyod_manual_auto_quarantines.update_one(selector, {"$set": {
        "status": "resolved", "resolved_by": actor,
        "resolved_at": datetime.now(timezone.utc), "resolution": "verified_prepaid_amount_retry",
        "resolved_invoice_id": result["invoice_id"], "resolved_payment_id": result["payment_id"],
    }})


def _same_hold(hold):
    fields = ("user_id", "order_number", "status", "code", "run_id", "last_seen_at",
              "attempt_count", "detail", "manual_retry_attempt_count", "last_manual_retry_at",
              "last_manual_retry_error", "resolved_at", *PRELOOKUP_ID_FIELDS)
    return {"_id": hold["_id"], **{key: {"$eq": hold.get(key)} for key in fields}}


async def send_settled_prepaid(db, row, actor, *, prewrite_codes):
    from . import auto_send
    from .canary_batch import SAFE_ALREADY_SENT_CODES
    from .diagnose import diagnose_totals

    number, owner = row["order_number"], row["orders_user_id"]
    hold = await db.qoyod_manual_auto_quarantines.find_one({
        "_id": f"main:{number}", "user_id": "main", "order_number": number,
        "status": "open"})
    if hold and (hold.get("code") not in prewrite_codes or hold.get("resolved_at")
                 or any(hold.get(key) for key in PRELOOKUP_ID_FIELDS)):
        raise ManualSendRefused(
            "prepaid_existing_hold_blocked", "الطلب محجوز؛ يلزم إثبات المحاولة السابقة قبل إعادة الإرسال")

    facts = await _current_settled_facts(db, owner, number)
    try:
        eligible, refresh = await auto_send._refresh_and_verify_salla_status(
            db, orders_user_id=owner, order_number=number)
    except ManualSendRefused as exc:
        if exc.code != "salla_status_refresh_failed":
            raise
        raise ManualSendRefused("manual_prewrite_salla_refresh_failed", exc.message) from exc
    after = refresh.get("after") or {}
    if (not eligible or str(after.get("order_number")) != number
            or str(after.get("user_id")) != str(owner)):
        raise ManualSendRefused("not_qoyod_eligible_status", "حالة الطلب الحالية غير مؤهلة للإرسال")

    try:
        snapshot = await verified_accounting(db, owner, number, facts)
        preview = await diagnose_totals(
            db, user_id="main", orders_user_id=owner, order_number=number,
            allow_verified_salla_recovery=True, reviewed_prepaid=True)
        if (not isinstance(preview, dict) or preview.get("ok") is not True or preview.get("diagnosis_status") != "pass"
                or str(preview.get("order_number")) != number):
            raise ReviewRequired()
        sar = Decimal(str(preview.get("salla_total")))
        if not sar.is_finite() or sar <= 0 or (facts[1] == "SAR" and sar != facts[2]):
            raise ReviewRequired()
    except (ReviewRequired, InvalidOperation) as exc:
        raise ManualSendRefused(
            "prepaid_preflight_unconfirmed", "تعذر إثبات المبلغ والمحاسبة الحالية قبل الإرسال") from exc
    if await _current_settled_facts(db, owner, number) != facts:
        raise ManualSendRefused("recovery_live_facts_changed", "تغيرت حقائق السداد قبل الإرسال")
    if hold:
        unchanged = await db.qoyod_manual_auto_quarantines.find_one(_same_hold(hold), {"_id": 1})
    else:
        unchanged = not await db.qoyod_manual_auto_quarantines.find_one({
            "_id": f"main:{number}", "user_id": "main", "status": "open"}, {"_id": 1})
    if not unchanged:
        raise ManualSendRefused("recovery_live_facts_changed", "تغير حجز الطلب قبل الإرسال")

    # The sender repeats its existing snapshot, method, total and lock fences.
    # Nothing raised after this call may be classified as a pre-write refusal.
    try:
        result = await auto_send.manual_send_one(
            db, user_id="main", orders_user_id=owner, order_number=number, actor=actor,
            prepaid_only=True, allow_missing_salla_order_date=True,
            allow_historical_positive_total=True, recovery_expected_total=str(sar),
            reviewed_salla_snapshot=snapshot)
    except ManualSendRefused as exc:
        if exc.code in SAFE_ALREADY_SENT_CODES:
            raise ManualSendRefused(
                "prepaid_receipt_unconfirmed", "الفاتورة موجودة؛ يلزم إثبات السداد دون إعادة إرسال") from exc
        raise
    await _confirmed_receipt(db, number, actor, result)
    await _resolve_same_amount_hold(db, hold, actor, result)
    return result
