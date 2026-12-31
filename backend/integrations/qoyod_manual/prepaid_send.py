"""Settled prepaid jobs, fenced by the existing accounting and sender proof."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .reference_review import (
    PRELOOKUP_ID_FIELDS, ReviewRequired, _utc, settled_facts, verified_accounting,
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


async def _resolve_same_prewrite_hold(db, hold, actor, result, *, initial_refresh=False):
    if not hold or (hold.get("code") != "qoyod_preflight_total_mismatch" and not initial_refresh):
        return
    # A concurrent hold or changed retry evidence must retain its own history.
    await db.qoyod_manual_auto_quarantines.update_one(_same_hold(hold), {"$set": {
        "status": "resolved", "resolved_by": actor,
        "resolved_at": datetime.now(timezone.utc), "resolution": (
            "verified_prepaid_initial_refresh_retry" if initial_refresh else "verified_prepaid_amount_retry"),
        "resolved_invoice_id": result["invoice_id"], "resolved_payment_id": result["payment_id"],
    }})


def _same_hold(hold):
    fields = ("user_id", "order_number", "status", "code", "run_id", "last_seen_at",
              "attempt_count", "detail", "manual_retry_attempt_count", "last_manual_retry_at",
              "last_manual_retry_error", "resolved_at", "first_seen_at", *PRELOOKUP_ID_FIELDS)
    return {"_id": hold["_id"], **{key: {"$eq": hold.get(key)} for key in fields}}


async def check_hold(db, number, hold):
    if hold:
        unchanged = await db.qoyod_manual_auto_quarantines.find_one(_same_hold(hold), {"_id": 1})
    else:
        unchanged = not await db.qoyod_manual_auto_quarantines.find_one({
            "_id": f"main:{number}", "user_id": "main", "status": "open"}, {"_id": 1})
    if not unchanged:
        raise ManualSendRefused("recovery_live_facts_changed", "تغير حجز الطلب قبل الإرسال")


def _read_only_refusal(lock, error):
    phase = (lock or {}).get("reference_phase") or {}
    if (not lock or lock.get("status") != "failed" or not lock.get("lock_id")
            or lock.get("last_error") != {"code": error.code, "message": error.message, "detail": error.extra}
            or set(phase) != {"lock_id", "stage", "at"}
            or phase.get("lock_id") != lock["lock_id"] or phase.get("stage") != "lookup"
            or any(lock.get(key) for key in PRELOOKUP_ID_FIELDS)):
        return False
    try:
        return _utc(lock.get("started_at")) <= _utc(phase.get("at")) <= _utc(lock.get("finished_at"))
    except ReviewRequired:
        return False


async def _initial_refresh_recovery(db, row, hold):
    """Admit one audited first Salla GET refusal; never reopen an unknown job."""
    number = row["order_number"]
    try:
        run = hold.get("run_id")
        detail = hold.get("detail") or {}
        if not (hold.get("_id") == f"main:{number}" and hold.get("user_id") == "main"
                and hold.get("order_number") == number and hold.get("status") == "open"
                and hold.get("code") == "salla_status_refresh_failed"
                and not hold.get("resolved_at")
                and not any(hold.get(key) for key in PRELOOKUP_ID_FIELDS)
                and not hold.get("manual_retry_attempt_count") and not hold.get("last_manual_retry_at")
                and not hold.get("last_manual_retry_error")
                and isinstance(run, str) and run.startswith("qoyod-auto-")
                and type(hold.get("attempt_count")) is int and hold["attempt_count"] == 1
                and isinstance(detail, dict) and detail.get("order_number") == number
                and detail.get("stage") == "fetch_order_details"
                and _utc(hold.get("first_seen_at")) == _utc(hold.get("last_seen_at"))):
            raise ReviewRequired()
        audit = await db.qoyod_manual_auto_runs.find_one({"run_id": run}) or {}
        dispositions = audit.get("results")
        if not (isinstance(dispositions, list) and all(isinstance(r, dict) for r in dispositions)
                and isinstance(audit.get("order_numbers"), list)
                and isinstance(audit.get("candidate_snapshot"), dict)):
            raise ReviewRequired()
        rows = [r for r in dispositions if r.get("order_number") == number]
        if not (audit.get("actor") == "auto-plan-b" and audit.get("status") == "succeeded"
                and (audit.get("candidate_snapshot") or {}).get("orders_user_id") == row["orders_user_id"]
                and not audit.get("active_order_number")
                and (audit.get("order_numbers") or []).count(number) == 1
                and len(rows) == 1 and rows[0].get("outcome") == "retry_later"
                and rows[0].get("code") == "salla_status_refresh_failed"
                and rows[0].get("detail") == detail
                and not any(rows[0].get(key) for key in PRELOOKUP_ID_FIELDS)
                and _utc(audit.get("started_at")) <= _utc(hold["last_seen_at"])
                <= _utc(audit.get("finished_at")) <= datetime.now(timezone.utc)):
            raise ReviewRequired()
        if await db.qoyod_manual_send_locks.find_one(
                {"user_id": "main", "order_number": number}, {"_id": 1}):
            raise ReviewRequired()
        if await db.qoyod_manual_send_jobs.find_one(
                {"user_id": "main", "order_number": number, "_id": {"$ne": row.get("_id")},
                 "status": {"$in": ["queued", "running", "reference_queued", "needs_review"]}}, {"_id": 1}):
            raise ReviewRequired()
    except ReviewRequired as exc:
        raise ManualSendRefused("prepaid_existing_hold_blocked",
            "لم يثبت توقف المحاولة الأولى قبل الكتابة؛ يلزم فحص سجلها") from exc
    return True


async def inspect_initial_refresh(db, *, user, order_number):
    """Owner-only metadata preview. Execution must independently recheck it."""
    from fastapi import HTTPException
    from security_sensitive_routes import require_qoyod_security_owner

    owner = await require_qoyod_security_owner(db, user)
    number = str(order_number).strip()
    if not number or len(number) > 80 or not number.isascii() or not number.isdigit():
        raise HTTPException(422, "invalid_order_number")
    result = {"ok": True, "read_only": True, "order_number": number,
              "eligible": False, "code": "prepaid_existing_hold_blocked"}
    hold = await db.qoyod_manual_auto_quarantines.find_one({
        "_id": f"main:{number}", "user_id": "main", "order_number": number, "status": "open"})
    if hold is None:
        return result
    try:
        await _initial_refresh_recovery(db, {"order_number": number, "orders_user_id": owner["id"]}, hold)
    except ManualSendRefused:
        return result
    return {**result, "eligible": True, "code": "initial_refresh_retry_proven"}


async def send_settled_prepaid(db, row, actor, *, prewrite_codes):
    from . import auto_send
    from .canary_batch import SAFE_ALREADY_SENT_CODES
    from .diagnose import diagnose_totals

    number, owner = row["order_number"], row["orders_user_id"]
    hold = await db.qoyod_manual_auto_quarantines.find_one({
        "_id": f"main:{number}", "user_id": "main", "order_number": number,
        "status": "open"})
    initial_refresh = bool(hold and hold.get("code") == "salla_status_refresh_failed")
    if hold and ((hold.get("code") not in prewrite_codes and not initial_refresh) or hold.get("resolved_at")
                 or any(hold.get(key) for key in PRELOOKUP_ID_FIELDS)
                 or hold.get("manual_retry_attempt_count") or hold.get("last_manual_retry_at")
                 or hold.get("last_manual_retry_error")):
        raise ManualSendRefused(
            "prepaid_existing_hold_blocked", "الطلب محجوز؛ يلزم إثبات المحاولة السابقة قبل إعادة الإرسال")
    if initial_refresh:
        await _initial_refresh_recovery(db, row, hold)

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
    await check_hold(db, number, hold)
    # In-memory only, shared with this worker's existing before-every-POST
    # callback. It composes the hold fence with lease and owner checks.
    row["_prepaid_hold"] = hold

    # The sender repeats its existing snapshot, method, total and lock fences.
    # A repeated business code is not proof that the sender made no writes:
    # its final payload check follows customer/product calls. Only its exact
    # actor-bound read-only phase can establish that fact after an exception.
    try:
        result = await auto_send.manual_send_one(
            db, user_id="main", orders_user_id=owner, order_number=number, actor=actor,
            prepaid_only=True, allow_missing_salla_order_date=True,
            allow_historical_positive_total=True, recovery_expected_total=str(sar),
            reviewed_salla_snapshot=snapshot, **({"require_new_lock": True} if initial_refresh else {}))
    except ManualSendRefused as exc:
        if exc.code in SAFE_ALREADY_SENT_CODES:
            raise ManualSendRefused(
                "prepaid_receipt_unconfirmed", "الفاتورة موجودة؛ يلزم إثبات السداد دون إعادة إرسال") from exc
        if exc.code in prewrite_codes:
            lock = await db.qoyod_manual_send_locks.find_one({
                "user_id": "main", "order_number": number, "actor": actor})
            if not _read_only_refusal(lock, exc):
                raise ManualSendRefused(
                    "prepaid_outcome_unconfirmed", "يلزم فحص نتيجة المحاولة قبل إعادة إرسال الطلب") from exc
        raise
    await _confirmed_receipt(db, number, actor, result)
    await _resolve_same_prewrite_hold(db, hold, actor, result, initial_refresh=initial_refresh)
    return result
