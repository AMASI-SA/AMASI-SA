"""One owner-reviewed, prepaid-only recovery of a failed invoice GET.

The quarantine stays open during execution. Never convert an unproven
attempt, product failure, partial payment or an old lock into authorization.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation


class ReviewRequired(Exception):
    pass


# This is a review-selection window, never an extension of invoice-absence
# evidence. Every selected job still proves current payment/accounting facts
# and performs the sender's live reference lookup before any provider write.
REVIEW_SELECTION_GRACE = timedelta(hours=24)

PRELOOKUP_ID_FIELDS = (
    "manual_qoyod_invoice_id", "manual_qoyod_payment_id", "qoyod_invoice_id",
    "qoyod_payment_id", "resolved_invoice_id", "resolved_payment_id",
    "invoice_id", "payment_id",
)


def _utc(value):
    if not isinstance(value, datetime):
        raise ReviewRequired()
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def prelookup_lock_snapshot(lock, user_id, number):
    """Preserve exact CAS values; an elapsed timeout is never this proof."""
    if not (isinstance(lock, dict) and user_id == "main"
            and lock.get("user_id") == user_id and lock.get("order_number") == number
            and lock.get("status") == "in_progress" and lock.get("lock_id")
            and str(lock.get("actor", "")).startswith("auto-plan-b:qoyod-auto-")
            and lock.get("last_error") is None
            and not any(lock.get(key) for key in PRELOOKUP_ID_FIELDS)):
        raise ReviewRequired()
    phase = lock.get("reference_phase")
    if not (isinstance(phase, dict) and set(phase) == {"lock_id", "stage", "at"}
            and phase.get("lock_id") == lock["lock_id"] and phase.get("stage") == "lookup"
            and _utc(lock.get("started_at")) <= _utc(phase.get("at"))):
        raise ReviewRequired()
    return {"lock_id": lock["lock_id"], "actor": lock["actor"],
            "started_at": lock["started_at"], "reference_phase": dict(phase)}


def reference_failure(error):
    detail = error.get("detail") if isinstance(error, dict) else None
    return (isinstance(detail, dict) and error.get("code") == "qoyod_http_error"
            and detail.get("endpoint") == "GET /invoices"
            and type(detail.get("status_code")) is int and detail["status_code"] == 404)


def evidence(hold, lock, number):
    run = hold.get("run_id") if isinstance(hold, dict) else None
    if not (isinstance(hold, dict) and isinstance(lock, dict) and isinstance(run, str) and run.startswith("qoyod-auto-")
            and hold.get("_id") == f"main:{number}" and hold.get("status") == "open"
            and reference_failure(hold) and lock and lock.get("status") == "failed"
            and lock.get("actor") == f"auto-plan-b:{run}"
            and lock.get("lock_id") and reference_failure(lock.get("last_error"))
            and isinstance(hold.get("last_seen_at"), datetime)
            and isinstance(lock.get("finished_at"), datetime)
            and not hold.get("last_manual_retry_at") and not hold.get("last_manual_retry_error")
            and not hold.get("manual_retry_attempt_count") and not hold.get("resolved_at")):
        raise ReviewRequired()
    for row in (hold, lock):
        if (row.get("user_id") != "main" or row.get("order_number") != number
                or any(row.get(key) for key in (
                    "manual_qoyod_invoice_id", "manual_qoyod_payment_id",
                    "resolved_invoice_id", "resolved_payment_id", "qoyod_invoice_id"))):
            raise ReviewRequired()
    return {"hold_id": hold["_id"], "run_id": run, "last_seen_at": hold["last_seen_at"],
            "lock_id": lock["lock_id"]}


def interruption_evidence(hold, lock, number):
    """Prove the previous run stopped before writes. An aged lock proves nothing."""
    run = hold.get("run_id")
    detail = hold.get("detail") or {}
    if not (isinstance(run, str) and run.startswith("qoyod-auto-")
            and hold.get("_id") == f"main:{number}" and hold.get("status") == "open"
            and hold.get("code") == "automatic_run_interrupted"
            and isinstance(hold.get("last_seen_at"), datetime)
            and hold.get("attempt_count") == 1 and isinstance(detail, dict)
            and type(detail.get("provider_outcome_unconfirmed")) is bool):
        raise ReviewRequired()
    for item in (hold, lock) if lock is not None else (hold,):
        if (item.get("user_id") != "main" or item.get("order_number") != number
                or any(item.get(k) for k in (
                    "last_manual_retry_at", "last_manual_retry_error", "manual_retry_attempt_count",
                    "resolved_at", "manual_qoyod_invoice_id", "manual_qoyod_payment_id",
                    "resolved_invoice_id", "resolved_payment_id", "qoyod_invoice_id", "qoyod_payment_id"))):
            raise ReviewRequired()
    started = detail["provider_outcome_unconfirmed"]
    prelookup = None
    if started and lock and lock.get("status") == "in_progress":
        prelookup = prelookup_lock_snapshot(lock, "main", number)
        if (prelookup["actor"] != f"auto-plan-b:{run}"
                or _utc(prelookup["reference_phase"]["at"]) > _utc(hold["last_seen_at"])):
            raise ReviewRequired()
    elif started:
        error = (lock or {}).get("last_error") or {}
        provider = error.get("detail") or {}
        if not (lock and lock.get("status") == "failed" and lock.get("lock_id")
                and lock.get("actor") == f"auto-plan-b:{run}"
                and isinstance(lock.get("finished_at"), datetime)
                and error.get("code") == "qoyod_http_error"
                and error.get("message") == "تعذر التأكد من مرجع الفاتورة في قيود (0)"
                and provider.get("endpoint") == "GET /invoices"
                and type(provider.get("status_code")) is int and provider["status_code"] == 0):
            raise ReviewRequired()
    elif lock is not None:
        raise ReviewRequired()
    return {"hold_id": hold["_id"], "run_id": run, "last_seen_at": hold["last_seen_at"],
            "lock_id": lock["lock_id"] if lock else None, "interrupted": True,
            "provider_started": started,
            **({"prelookup_lock": prelookup} if prelookup is not None else {})}


def confirmed_run(audit, proof, number):
    if not (audit and audit.get("actor") == "auto-plan-b"
            and audit.get("status") in {"cancelled", "interrupted", "round_failed"}
            and audit.get("run_id") == proof["run_id"]
            and isinstance(audit.get("finished_at"), datetime)
            and not audit.get("active_order_number") and number in (audit.get("order_numbers") or [])):
        return False
    if proof.get("prelookup_lock") is not None:
        previous = proof["prelookup_lock"]
        try:
            if not (_utc(audit.get("started_at")) <= _utc(previous["started_at"])
                    <= _utc(previous["reference_phase"]["at"])
                    <= _utc(audit["finished_at"])):
                return False
        except ReviewRequired:
            return False
    results = [r for r in audit.get("results", []) if r.get("order_number") == number]
    return (len(results) == 1 and results[0].get("outcome") == "manual_review"
            and results[0].get("code") == "automatic_run_interrupted"
            and (results[0].get("detail") or {}).get("provider_outcome_unconfirmed") is proof["provider_started"]
            and not results[0].get("invoice_id") and not results[0].get("payment_id"))


def interruption_blocker(hold, lock, number, audit, has_job):
    """Explain a refusal without authorizing a retry or inferring absent evidence."""
    if has_job:
        return "prior_job"
    if not hold:
        return "missing_hold"
    try:
        proof = interruption_evidence(hold, lock, number)
    except ReviewRequired:
        if lock and lock.get("status") == "in_progress":
            return "open_lock"
        return "lock_evidence" if lock else "missing_start_evidence"
    if not confirmed_run(audit, proof, number):
        return "run_evidence"
    return None


async def interruption_candidates(db, requested, *, reasons=None):
    """Read-only preview. Admission and execution repeat the evidence checks."""
    await require_idle(db)
    holds = await db.qoyod_manual_auto_quarantines.find({
        "user_id": "main", "code": "automatic_run_interrupted", "status": "open",
        "order_number": {"$in": requested}}).limit(1001).to_list(length=1001)
    if len(holds) > 1000:
        raise ReviewRequired()
    numbers = [h["order_number"] for h in holds]
    match = {"order_number": {"$in": numbers}}
    jobs = set(await db.qoyod_manual_send_jobs.distinct("order_number", match))
    locks = {x["order_number"]: x async for x in db.qoyod_manual_send_locks.find(match)}
    runs = {x["run_id"]: x async for x in db.qoyod_manual_auto_runs.find(
        {"run_id": {"$in": [h.get("run_id") for h in holds]}},
        {"run_id": 1, "actor": 1, "status": 1, "started_at": 1, "finished_at": 1,
         "active_order_number": 1, "order_numbers": 1, "results": 1})}
    holds_by_number = {h["order_number"]: h for h in holds}
    ready = []
    for n in dict.fromkeys(requested):
        hold = holds_by_number.get(n)
        reason = interruption_blocker(hold, locks.get(n), n,
                                      runs.get((hold or {}).get("run_id")), n in jobs)
        if reason is None:
            ready.append(n)
        elif reasons is not None:
            reasons[n] = reason
    return ready


async def reviewed_generation(db, owner, number, interrupted=False):
    # The display proof only limits selection. It never replaces the live GET.
    # A failed/in-progress display refresh retains the last completed generation.
    doc = await db.qoyod_full_scans.find_one(
        {"_id": "main", "last_success.orders_user_id": str(owner)},
        {"last_success.generation": 1, "last_success.unsent_meta": 1,
         "last_success.invoice_presence": 1})
    saved = (doc or {}).get("last_success") or {}
    meta = saved.get("unsent_meta") or {}
    proof = saved.get("invoice_presence") or {}
    generation = saved.get("generation")
    try:
        expiry = datetime.fromisoformat(str(proof.get("expires_at")).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReviewRequired() from exc
    if (not generation or proof.get("orders_user_id") != str(owner)
            or proof.get("complete") is not True or not expiry.tzinfo
            or expiry <= datetime.now(timezone.utc) - REVIEW_SELECTION_GRACE
            or meta.get("from_date") != "2026-07-01"
            or meta.get("duplicate_qoyod_reference_count") != 0
            or meta.get("scan_truncated") is not False or meta.get("truncated") is not False
            or number not in (meta.get("invoice_presence") or {}).get("order_numbers", [])):
        raise ReviewRequired()
    cause = ({"failure_code": "automatic_run_interrupted"} if interrupted else {
        "failure_code": "qoyod_http_error", "provider_failure.endpoint": "GET /invoices",
        "provider_failure.status_code": 404})
    selected = await db.qoyod_scan_views.find_one({
        "tenant": "main", "generation": generation, "rows": {"$elemMatch": {
            "order_number": number, "status": "لم يُرسل", "retry_allowed": True,
            "failure_source": "auto_quarantine", **cause,
            "payment_eligibility": "eligible", "has_qoyod_reference_match": False,
            "payment_method": {"$in": ["mada", "credit_card", "bank", "bank_transfer",
                "tamara_installment", "tabby_installment", "stc_pay", "apple_pay",
                "emkan_installment", "paypal"]},
        }}}, {"_id": 1})
    if not selected:
        raise ReviewRequired()
    return generation


async def require_idle(db):
    if not await db.qoyod_auto_cycles.find_one({
            "_id": "main", "status": "idle", "phase": "complete",
            "manual_requested": {"$ne": True}}, {"_id": 1}):
        raise ReviewRequired()


async def inspect_failure(db, number, *, interrupted=False):
    await require_idle(db)
    match = {"user_id": "main", "order_number": number}
    hold = await db.qoyod_manual_auto_quarantines.find_one(
        {**match, "_id": f"main:{number}"})
    lock = await db.qoyod_manual_send_locks.find_one(match)
    if interrupted:
        proof = interruption_evidence(hold or {}, lock, number)
        audit = await db.qoyod_manual_auto_runs.find_one({"run_id": proof["run_id"]})
        if not confirmed_run(audit, proof, number):
            raise ReviewRequired()
        return proof
    return evidence(hold, lock, number)


def same_hold(proof):
    if proof.get("interrupted"):
        return {"_id": proof["hold_id"], "user_id": "main", "status": "open",
                "run_id": proof["run_id"], "last_seen_at": proof["last_seen_at"],
                "code": "automatic_run_interrupted", "attempt_count": 1,
                "detail.provider_outcome_unconfirmed": proof["provider_started"],
                "last_manual_retry_at": None, "last_manual_retry_error": None,
                "manual_retry_attempt_count": {"$in": [0, None]}, "resolved_at": None,
                "manual_qoyod_invoice_id": None, "manual_qoyod_payment_id": None,
                "resolved_invoice_id": None, "resolved_payment_id": None,
                "qoyod_invoice_id": None, "qoyod_payment_id": None}
    return {"_id": proof["hold_id"], "user_id": "main", "status": "open",
            "run_id": proof["run_id"], "last_seen_at": proof["last_seen_at"],
            "code": "qoyod_http_error", "detail.endpoint": "GET /invoices",
            "detail.status_code": 404, "last_manual_retry_at": None,
            "last_manual_retry_error": None, "resolved_at": None}


async def check_hold(db, proof):
    await require_idle(db)
    if not await db.qoyod_manual_auto_quarantines.find_one(same_hold(proof), {"_id": 1}):
        raise ReviewRequired()


def validate_payment(result, number):
    if (result.get("ok") is not True or result.get("read_only") is not True
            or str(result.get("order_number")) != number or result.get("outcome") != "ready"
            or result.get("code") == "qoyod_preflight_deferred_to_sender_projection"):
        raise ReviewRequired()
    try:
        total = Decimal(str(result.get("total_amount")))
    except InvalidOperation as exc:
        raise ReviewRequired() from exc
    if not total.is_finite() or total <= 0:
        raise ReviewRequired()
    return str(total)


def same_method(first, second):
    # Salla's bank key is mapped by the normalizer to bank_transfer.
    if not first or not second:
        return False
    return first == second or {first, second} == {"bank", "bank_transfer"}


def stable_snapshot(canon):
    # Re-normalization stamps received_at on every read, even for identical data.
    return {**canon, "metadata": {key: value for key, value in
            (canon.get("metadata") or {}).items() if key != "received_at"}}


async def mark_reference_phase(db, user_id, number, actor, lock_id, *, before_lookup):
    """Fence the read-only phase. Never infer no writes from a missing phase."""
    selector = {"order_number": number, "user_id": user_id, "status": "in_progress",
                "actor": actor, "lock_id": lock_id, "manual_qoyod_invoice_id": None,
                "manual_qoyod_payment_id": None}
    if not before_lookup:
        selector.update({"reference_phase.lock_id": lock_id,
                         "reference_phase.stage": "lookup"})
    marker = {"lock_id": lock_id, "at": datetime.now(timezone.utc),
              "stage": "lookup" if before_lookup else "write_possible"}
    changed = await db.qoyod_manual_send_locks.update_one(
        selector, {"$set": {"reference_phase": marker}})
    if changed.matched_count != 1:
        raise ReviewRequired()


def settled_facts(payment, number):
    """Compare payment amounts in the order currency before any SAR conversion."""
    total = Decimal(validate_payment(payment, number))
    try:
        paid = Decimal(str(payment.get("paid_amount")))
        remaining = Decimal(str(payment.get("remaining_amount")))
    except InvalidOperation as exc:
        raise ReviewRequired() from exc
    currency = payment.get("currency")
    if (not paid.is_finite() or not remaining.is_finite()
            or paid != total or remaining != 0 or not currency
            or payment.get("is_pending_payment")):
        raise ReviewRequired()
    return payment.get("payment_method"), currency, total


async def verified_accounting(db, owner, number, facts):
    from .send import _find_unified_salla_accounting_canon
    method, currency, total = facts
    canon = await _find_unified_salla_accounting_canon(
        db, unified_owner_id=owner, order_number=number)
    if (not canon or not canon.get("items") or canon.get("currency") != currency
            or not same_method(canon.get("payment_method"), method)):
        raise ReviewRequired()
    try:
        actual = Decimal(str(canon.get("total_amount")))
    except InvalidOperation as exc:
        raise ReviewRequired() from exc
    if not actual.is_finite() or actual != total:
        raise ReviewRequired()
    return stable_snapshot(canon)


async def recover(db, row, actor):
    from .auto_send import _refresh_and_verify_salla_status
    from .payment_recheck import recheck_payment_read_only
    from .send import manual_send_one, ManualSendRefused, _check_prepaid_scope

    number, owner = row["order_number"], row["orders_user_id"]
    proof = row["reference_failure"]
    if await inspect_failure(db, number, interrupted=bool(proof.get("interrupted"))) != proof:
        raise ReviewRequired()
    # A status-only inbox trace must not veto a full Salla refresh. Exclude
    # unknown, COD, partial and overpaid orders before touching local data.
    payment = await recheck_payment_read_only(
        db, orders_user_id=owner, order_number=number)
    facts = settled_facts(payment, number)
    _check_prepaid_scope(True, facts[0], facts[0])
    eligible, refresh = await _refresh_and_verify_salla_status(
        db, orders_user_id=owner, order_number=number)
    after = refresh.get("after") or {}
    if (not eligible or str(after.get("order_number")) != number
            or str(after.get("user_id")) != str(owner)):
        raise ReviewRequired()
    snapshot = await verified_accounting(db, owner, number, facts)
    from .diagnose import diagnose_totals
    from functools import partial
    current = await recheck_payment_read_only(
        db, orders_user_id=owner, order_number=number, qoyod_user_id="main",
        preflight_fn=partial(diagnose_totals, allow_verified_salla_recovery=True, reviewed_prepaid=True))
    if settled_facts(current, number) != facts:
        raise ReviewRequired()
    preview = current.get("qoyod_preflight") or {}
    if (preview.get("ok") is not True or preview.get("diagnosis_status") != "pass"
            or str(preview.get("order_number")) != number):
        raise ReviewRequired()
    try:
        sar = Decimal(str(preview.get("salla_total")))
    except InvalidOperation as exc:
        raise ReviewRequired() from exc
    if not sar.is_finite() or sar <= 0 or (facts[1] == "SAR" and sar != facts[2]):
        raise ReviewRequired()
    if await inspect_failure(db, number, interrupted=bool(proof.get("interrupted"))) != proof:
        raise ReviewRequired()
    lock_options = ({"expected_prelookup_lock": proof["prelookup_lock"]}
                    if proof.get("prelookup_lock") is not None
                    else {"expected_failed_lock": proof["lock_id"]})
    if proof.get("interrupted") and not proof["lock_id"]:
        lock_options = {"require_new_lock": True}
    try:
        result = await manual_send_one(
            db, user_id="main", orders_user_id=owner, order_number=number,
            actor=actor, prepaid_only=True, recovery_expected_total=str(sar),
            reviewed_salla_snapshot=snapshot,
            **lock_options)
    except ManualSendRefused as exc:
        # Even an existing invoice isn't a confirmed paid recovery.
        raise ReviewRequired() from exc
    invoice, payment_id = result.get("invoice_id"), result.get("payment_id")
    if (not result.get("ok") or result.get("invoice_only")
            or str(result.get("order_number")) != number
            or not all(str(v).isascii() and str(v).isdigit() and int(v) > 0
                       for v in (invoice, payment_id))):
        raise ReviewRequired()
    lock = await db.qoyod_manual_send_locks.find_one({
        "user_id": "main", "order_number": number, "actor": actor, "status": "succeeded"})
    if (not lock or str(lock.get("manual_qoyod_invoice_id")) != str(invoice)
            or str(lock.get("manual_qoyod_payment_id")) != str(payment_id)):
        raise ReviewRequired()
    changed = await db.qoyod_manual_auto_quarantines.update_one(
        same_hold(proof), {"$set": {"status": "resolved", "resolved_by": actor,
            "resolved_at": datetime.now(timezone.utc), "resolution": "verified_prepaid_reference",
            "resolved_invoice_id": invoice, "resolved_payment_id": payment_id}})
    if changed.matched_count != 1:
        raise ReviewRequired()
    return result
