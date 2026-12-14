"""Withdraw an unapproved customer cancellation, without completing delivery."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from pymongo.errors import DuplicateKeyError, PyMongoError

from store_courier_domain import WORKFLOWS
from store_delivery_domain import normalize_text
from store_delivery_handover_routes import ASSIGNMENTS, EVENTS, ORDERS

CANCEL = "customer_requested_cancel"
EVENT = "store_delivery_customer_cancellation_withdrawn"
ASSIGNMENT_FIELDS = tuple("delivery_exception_" + name for name in (
    "code", "note", "at", "by_driver_id", "evidence_reference", "evidence_url"))
ORDER_FIELDS = tuple("store_delivery_exception_" + name for name in (
    "code", "note", "at", "driver_id", "evidence_reference", "evidence_url"))
WORKFLOW_FIELDS = tuple("store_courier_exception_" + name for name in (
    "code", "note", "at", "driver_id", "evidence_reference", "evidence_url"))


class CancellationWithdrawal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_exception_at: str = Field(min_length=1, max_length=80)
    request_id: str = Field(min_length=8, max_length=150)
    customer_reconfirmed: StrictBool
    reason: str = Field(default="عدل العميل عن الإلغاء ووافق على الاستلام", min_length=3, max_length=500)


class StaffCancellationWithdrawal(CancellationWithdrawal):
    expected_driver_id: str = Field(min_length=1, max_length=80)


def _error(code: str, message: str, status=409):
    return HTTPException(status, detail={"code": code, "message": message})


def _clock(value: Any) -> str:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).isoformat() if parsed.tzinfo else ""
    except (ValueError, TypeError, OverflowError):
        return ""


def _pending(assignment: dict, driver_id: str) -> str:
    if (assignment.get("active") is not True or assignment.get("status") not in {"assigned", "out_for_delivery"}
            or assignment.get("delivered_at")):
        raise _error("cancel_assignment_not_active", "تغيرت حالة الشحنة؛ حدّث بيانات الطلب قبل المتابعة.")
    if normalize_text(assignment.get("cancel_approval_state")):
        raise _error("cancel_approval_in_progress", "بدأ الموظف اعتماد الإلغاء أو حسمه؛ راجع الموظف قبل متابعة التوصيل.")
    if assignment.get("noncash_delivery_attempt") or assignment.get("pending_delivery_completion"):
        raise _error("cancel_delivery_attempt_requires_review", "توجد محاولة تسليم سابقة قيد التحقق؛ حدّث الشحنة وراجع الموظف.")
    if assignment.get("delivery_exception_code") != CANCEL:
        raise _error("cancel_request_not_pending", "طلب الإلغاء لم يعد معلّقًا؛ حدّث بيانات الشحنة.")
    at = _clock(assignment.get("delivery_exception_at"))
    if not at or assignment.get("delivery_exception_by_driver_id") != driver_id:
        raise _error("cancel_request_requires_review", "يلزم مراجعة أصل طلب الإلغاء لدى الموظف.")
    return at


def assert_delivery_may_proceed(assignment):
    """A late request or staff reservation must never be erased by capture."""
    if (assignment.get("delivery_exception_code") == CANCEL
            or normalize_text(assignment.get("cancel_approval_state"))):
        raise _error("driver_cancellation_pending_staff_approval",
            "تغير طلب الإلغاء أو بدأ الموظف اعتماده؛ حدّث الشحنة قبل تأكيد التسليم.")


async def _driver_authority(db, owner, aid, driver_id, actor_id, at, proof, *, session=None):
    actor = await db.users.find_one({"id": actor_id}, session=session)
    profile = await db.store_drivers.find_one({"user_id": owner, "id": driver_id,
        "account_user_id": actor_id, "status": "active"}, session=session)
    if (not actor or actor.get("role") != "store_driver" or actor.get("created_by") != owner
            or actor.get("disabled") is True or actor.get("is_active") is False
            or actor.get("deleted_at") or not profile):
        raise _error("store_driver_account_required", "تعذر التحقق من حساب الموصل الحالي.", 403)
    if proof is not None:
        row = await db.store_delivery_delivery_proofs.find_one({"user_id": owner, "assignment_id": aid,
            "driver_id": driver_id, "token": proof, "status": "uploaded",
            "created_by_account_user_id": actor_id}, session=session)
        if not row or not _clock(row.get("created_at")) or _clock(row["created_at"]) < at:
            raise _error("cancel_delivery_proof_before_request",
                "أرفق إثبات تسليم جديدًا بعد طلب الإلغاء لتأكيد استلام العميل.", 422)


async def _one(db, collection, query, *, session=None):
    rows = await db[collection].find(query, {"_id": 0}, session=session).limit(2).to_list(2)
    if len(rows) != 1:
        raise _error("cancel_assignment_projection_changed", "تغير ربط الشحنة؛ حدّث الطلب وراجع الموظف.")
    return rows[0]


async def _context(db, owner, aid, driver_id, expected_at, *, session=None):
    assignment = await _one(db, ASSIGNMENTS, {"user_id": owner, "id": aid, "driver_id": driver_id}, session=session)
    at = _pending(assignment, driver_id)
    if at != expected_at:
        raise _error("cancel_request_changed", "ورد طلب إلغاء أحدث؛ حدّث الشحنة وراجع طلب العميل الحالي.")
    order = await _one(db, ORDERS, {"user_id": owner, "store_delivery_assignment_id": aid,
        "$or": [{"order_id": assignment.get("order_id")}, {"order_number": assignment.get("order_number")}]}, session=session)
    workflow = await _one(db, WORKFLOWS, {"user_id": owner, "order_number": assignment.get("order_number"),
        "store_delivery_assignment_id": aid}, session=session)
    if (order.get("store_delivery_driver_id") != driver_id or order.get("store_delivery_status") != assignment["status"]
            or workflow.get("store_courier_driver_profile_id") != driver_id
            or workflow.get("stage") in {"delivered", "canceled", "cancelled"}
            or workflow.get("store_courier_delivered_at")):
        raise _error("cancel_assignment_projection_changed", "تغيرت حالة الشحنة أو الموصل؛ حدّث بيانات الطلب.")
    for row, prefix in ((order, "store_delivery_exception_"), (workflow, "store_courier_exception_")):
        if (row.get(prefix + "code") != CANCEL or _clock(row.get(prefix + "at")) != at
                or row.get(prefix + "driver_id") != driver_id):
            raise _error("cancel_assignment_projection_changed", "بيانات طلب الإلغاء تحتاج مطابقة لدى الموظف.")
    return assignment, order, workflow


def _response(event, *, replayed=False):
    return {"ok": True, "status": "cancellation_withdrawn", "assignment_id": event["assignment_id"],
        "resolved_exception_at": event["request_at"], "replayed": replayed,
        "message": "رُفع طلب الإلغاء؛ يمكن للموصل متابعة تأكيد التسليم بعد استلام العميل."}


async def withdraw_cancellation(db, *, owner, aid, driver_id, actor_id, actor_kind, payload,
                              confirmation_source="explicit_request", delivery_proof_reference=None, authorize=None):
    """One audited transaction clears only this request's three active projections.

    Authority, request clock and approval state are rechecked after provider GET.
    Evidence, custody, status, fee snapshots, global attention/other instructions,
    bank/cash state and the original cancellation event remain unchanged.
    """
    at = _clock(payload.expected_exception_at)
    request_id, reason = normalize_text(payload.request_id), normalize_text(payload.reason)
    if not at or not re.fullmatch(r"[A-Za-z0-9_.:-]{8,150}", request_id) or len(reason) < 3:
        raise _error("cancel_withdrawal_input_invalid", "حدّث طلب الإلغاء وأكمل سبب العدول.", 422)
    if payload.customer_reconfirmed is not True:
        raise _error("cancel_customer_reconfirmation_required", "أكد عدول العميل عن الإلغاء وموافقته على الاستلام.", 422)
    if not actor_id:
        raise _error("cancel_actor_required", "تعذر التحقق من حساب منفذ القرار.", 403)
    event_key = "cancel-withdrawal:" + hashlib.sha256((owner + "\0" + request_id).encode()).hexdigest()
    fingerprint = hashlib.sha256(json.dumps([owner, aid, driver_id, actor_id, actor_kind, at, reason,
        confirmation_source, delivery_proof_reference],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    async def replay(session=None):
        event = await db[EVENTS].find_one({"_id": event_key, "user_id": owner}, session=session)
        if event:
            if event.get("withdrawal_fingerprint") != fingerprint:
                raise _error("cancel_request_id_reused", "تغيرت بيانات القرار؛ حدّث الطلب قبل إعادة المحاولة.")
            return _response(event, replayed=True)
        return None

    existing = await replay()
    if existing:
        return existing
    if authorize is not None:
        await authorize(None)
    assignment, order, _ = await _context(db, owner, aid, driver_id, at)
    if actor_kind == "driver":
        await _driver_authority(db, owner, aid, driver_id, actor_id, at, delivery_proof_reference)
    # No provider POST and no revival of a canceled/delivered external order.
    from store_delivery_cancel_approval import _read_salla, _ALLOWED_SALLA
    from store_delivery_driver_app_routes import _salla_order_id
    sid = _salla_order_id(order, assignment)
    if not sid or not sid.isdecimal():
        raise _error("cancel_salla_order_id_unverified", "تعذر مطابقة هوية الطلب في سلة.")
    reference, slug = await _read_salla(db, owner=owner, order_id=sid)
    if reference != normalize_text(assignment.get("order_number")) or slug not in _ALLOWED_SALLA:
        raise _error("cancel_withdrawal_salla_conflict", "حالة الطلب في سلة لا تسمح باستئناف التوصيل؛ راجع الموظف.")
    try:
        async with await db.client.start_session() as tx:
            async with tx.start_transaction():
                existing = await replay(tx)
                if existing:
                    return existing
                if authorize is not None:
                    await authorize(tx)
                a, order, workflow = await _context(db, owner, aid, driver_id, at, session=tx)
                if actor_kind == "driver":
                    await _driver_authority(db, owner, aid, driver_id, actor_id, at, delivery_proof_reference, session=tx)
                if _salla_order_id(order, a) != sid:
                    raise _error("cancel_assignment_projection_changed", "تغير ربط طلب سلة؛ حدّث الشحنة.")
                now = datetime.now(timezone.utc).isoformat()
                decision = {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, event_key)), "at": now,
                    "actor_id": actor_id, "actor_kind": actor_kind, "request_at": at,
                    "confirmation_source": confirmation_source}
                changes = (
                    (ASSIGNMENTS, {"user_id": owner, "id": aid, "driver_id": driver_id, "active": True,
                        "status": a["status"], "delivery_exception_code": CANCEL,
                        "delivery_exception_at": a["delivery_exception_at"],
                        "cancel_approval_state": {"$in": [None, ""]}}, ASSIGNMENT_FIELDS,
                        {"updated_at": now, "cancellation_withdrawal": decision}),
                    (ORDERS, {"user_id": owner, "order_id": order.get("order_id"),
                        "order_number": order.get("order_number"), "store_delivery_assignment_id": aid,
                        "store_delivery_driver_id": driver_id, "store_delivery_status": a["status"],
                        "store_delivery_exception_code": CANCEL,
                        "store_delivery_exception_at": order["store_delivery_exception_at"]}, ORDER_FIELDS,
                        {"store_delivery_updated_at": now}),
                    (WORKFLOWS, {"user_id": owner, "order_number": a.get("order_number"),
                        "store_delivery_assignment_id": aid, "store_courier_driver_profile_id": driver_id,
                        "store_courier_exception_code": CANCEL,
                        "store_courier_exception_at": workflow["store_courier_exception_at"]}, WORKFLOW_FIELDS,
                        {"updated_at": now}),
                )
                for collection, selector, fields, patch in changes:
                    result = await db[collection].update_one(selector,
                        {"$unset": {field: "" for field in fields}, "$set": patch}, session=tx)
                    if result.matched_count != 1:
                        raise _error("cancel_request_changed", "تغير طلب الإلغاء أثناء التنفيذ؛ حدّث الشحنة.")
                event = {"_id": event_key, "id": decision["id"], "user_id": owner, "event_type": EVENT,
                    "assignment_id": aid, "driver_id": driver_id, "order_id": a.get("order_id"),
                    "order_number": a.get("order_number"), "driver_name_snapshot": a.get("driver_name_snapshot"),
                    "actor_account_user_id": actor_id, "actor_kind": actor_kind, "occurred_at": now,
                    "request_at": at, "note": reason, "customer_reconfirmed": True,
                    "confirmation_source": confirmation_source, "delivery_proof_reference": delivery_proof_reference,
                    "original_request": {field: a[field] for field in ASSIGNMENT_FIELDS if field in a},
                    "withdrawal_fingerprint": fingerprint}
                await db[EVENTS].insert_one(event, session=tx)
        return _response(event)
    except HTTPException:
        raise
    except DuplicateKeyError:
        existing = await replay()
        if existing:
            return existing
        raise _error("cancel_request_changed", "تغير طلب الإلغاء؛ حدّث الشحنة.")
    except PyMongoError as exc:
        if exc.has_error_label("TransientTransactionError"):
            raise _error("cancel_request_changed", "تغير الطلب أثناء التنفيذ؛ حدّث الشحنة قبل المحاولة مجددًا.") from exc
        raise _error("cancel_withdrawal_result_unconfirmed", "تعذر تأكيد نتيجة العدول؛ حدّث الشحنة قبل إعادة المحاولة.", 503) from exc


async def withdraw_for_delivery(db, *, owner, assignment, driver, actor, proof_reference):
    """The installed app's proof-backed 'delivered' command is the withdrawal intent.

    No new client field or separate approval is required. A newly uploaded proof
    binds this intent to the current request; an old retry cannot erase a later
    cancellation. Ordinary delivery/collection validation and capture still run.
    """
    at = _pending(assignment, driver["id"])
    identity = [owner, assignment["id"], driver["id"], actor["id"], at, proof_reference]
    key = "confirm-delivery:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    await withdraw_cancellation(db, owner=owner, aid=assignment["id"], driver_id=driver["id"],
        actor_id=actor["id"], actor_kind="driver", confirmation_source="driver_delivery_confirmation",
        delivery_proof_reference=proof_reference, payload=CancellationWithdrawal(expected_exception_at=at,
            request_id=key, customer_reconfirmed=True, reason="أكد الموصل استلام العميل للطلب بعد طلب الإلغاء"))


def attach_staff_withdrawal_routes(router, db, current_user, *, require_operator, merchant_user_id):
    async def current_actor(user, session=None):
        from mobile_app_permissions import MOBILE_APP_ACCESS, MOBILE_APP_CLIENT, effective_mobile_app_permissions
        principal = require_operator(user)
        owner = merchant_user_id(principal)
        identity = normalize_text(principal.get("_mobile_actor_id") or principal.get("id"))
        actor = await db.users.find_one({"id": identity}, {"_id": 0}, session=session)
        if (not actor or actor.get("disabled") is True or actor.get("is_active") is False or actor.get("deleted_at")
                or "store_delivery.handover" in set(actor.get("denied_permissions") or [])):
            raise _error("store_delivery_handover_permission_required", "حساب الموظف غير مخول.", 403)
        if principal.get("_mobile_actor_id"):
            if principal.get("_session_client") != MOBILE_APP_CLIENT:
                raise _error("store_delivery_handover_permission_required", "جلسة الموظف غير مخولة.", 403)
            linked = normalize_text(actor.get("created_by"))
            if not linked:
                rows = await db.mezan_employees_v2.find({"account_user_id": identity}, {"user_id": 1}, session=session).limit(2).to_list(2)
                linked = normalize_text(rows[0].get("user_id")) if len(rows) == 1 else ""
            access = await db[MOBILE_APP_ACCESS].find_one({"owner_user_id": owner, "user_id": identity}, session=session)
            if linked != owner or "app.page.couriers" not in effective_mobile_app_permissions(access):
                raise _error("store_delivery_handover_permission_required", "صلاحية إدارة الموصلين غير متاحة.", 403)
            return {**actor, "created_by": owner}
        actor = require_operator(actor)
        if merchant_user_id(actor) != owner:
            raise _error("store_delivery_handover_permission_required", "تغير ارتباط الموظف بالمتجر.", 403)
        return actor

    @router.get("/cancellation-request")
    async def pending_request(order_number: str = Query(min_length=1, max_length=80), user=Depends(current_user)):
        actor = await current_actor(user)
        owner = merchant_user_id(actor)
        rows = await db[ASSIGNMENTS].find({"user_id": owner, "order_number": normalize_text(order_number),
            "active": True}, {"_id": 0}).limit(2).to_list(2)
        if not rows or (len(rows) == 1 and rows[0].get("delivery_exception_code") != CANCEL):
            return {"pending": False}
        if len(rows) != 1:
            raise _error("cancel_assignment_projection_changed", "تعدد إسناد الشحنة؛ راجع الموظف.")
        row = rows[0]
        blocked = ""
        try:
            _pending(row, row.get("driver_id"))
        except HTTPException as exc:
            blocked = exc.detail["message"]
        return {"pending": True, "assignment_id": row["id"], "driver_id": row["driver_id"],
            "driver_name": row.get("driver_name_snapshot"), "expected_exception_at": _clock(row.get("delivery_exception_at")),
            "note": row.get("delivery_exception_note"), "can_withdraw": not blocked, "blocked_message": blocked}

    @router.post("/{assignment_id}/reject-cancellation")
    async def reject_request(assignment_id: str, payload: StaffCancellationWithdrawal, user=Depends(current_user)):
        actor = await current_actor(user)
        async def authorize(session):
            await current_actor(user, session)
        return await withdraw_cancellation(db, owner=merchant_user_id(actor), aid=normalize_text(assignment_id),
            driver_id=normalize_text(payload.expected_driver_id), actor_id=normalize_text(actor.get("id")),
            actor_kind="staff", payload=payload, authorize=authorize)


def attach_driver_withdrawal_route(router, db, current_user, *, require_driver, driver_for_user, merchant_id):
    @router.post("/deliveries/{assignment_id}/withdraw-cancellation")
    async def withdraw_request(assignment_id: str, payload: CancellationWithdrawal, user=Depends(current_user)):
        actor = require_driver(user)
        driver = await driver_for_user(db, actor)
        return await withdraw_cancellation(db, owner=merchant_id(driver), aid=normalize_text(assignment_id),
            driver_id=driver["id"], actor_id=normalize_text(actor.get("id")), actor_kind="driver", payload=payload)
