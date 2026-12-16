"""Restricted API surface for the standalone Amasi Delivery driver app.

A ``store_driver`` sees only assignments linked to their own driver profile and
can only transition assigned -> out_for_delivery -> delivered. Customer COD is
always read from the canonical unified order at the moment of delivery; a driver
can never type or override the amount owed.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException
from mobile_app_permissions import MOBILE_APP_CLIENT
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from store_delivery_bank_identity import public_collection_bank_accounts, collection_bank_snapshot, find_collection_bank
from order_tracking_notes import enforce_stage_instructions
from store_delivery_current_status import is_current_driver_delivery
from order_engine.recipient_enrichment import resolve_salla_recipient


async def enforce_driver_instruction_gate(db, *, merchant_id, actor_id, assignment):
    """Gate before Salla, delivery, proof binding or financial writes."""
    await enforce_stage_instructions(db, user_id=merchant_id,
        order_number=normalize_text(assignment.get("order_number") or assignment.get("order_id")),
        stage="store_courier", actor_id=actor_id, order_wide=True)

from store_delivery_domain import (
    DELIVERY_STATUS_ASSIGNED,
    DELIVERY_STATUS_DELIVERED,
    DELIVERY_STATUS_OUT_FOR_DELIVERY,
    PAYMENT_METHOD_BANK_TRANSFER,
    PAYMENT_METHOD_CARD_TERMINAL,
    StoreDeliveryRuleError,
    assignment_carrier_changed,
    collection_requirements,
    driver_earning,
    normalize_text,
)
from store_delivery_driver_routes import STORE_DRIVERS
from store_delivery_handover_routes import (
    ASSIGNMENTS, EVENTS, ORDERS, SESSIONS, SessionCreate, ScanIn,
    _barcode_candidates, _order_id, _order_number, _order_shipping_company, create_session_service,
    scan_shipment_service, confirm_session_service,
)
from store_courier_domain import (
    DELIVERED as WORKFLOW_DELIVERED,
    DELIVERING as WORKFLOW_DELIVERING,
    WORKFLOWS,
)
from store_delivery_payment_evidence_routes import (
    CUSTOMER_CONVERSATION_EVIDENCE,
    DELIVERY_PROOFS,
    CUSTOMER_CONVERSATION_EVIDENCE,
    DELIVERY_PROOFS,
    RECEIPTS,
    authoritative_outstanding_amount,
    canonical_order_for_assignment,
    validate_customer_conversation_reference,
    validate_delivery_proof_reference,
    validate_customer_conversation_reference,
    validate_delivery_proof_reference,
    validate_receipt_reference,
)

DRIVER_EARNINGS = "store_delivery_driver_earnings"
DRIVER_COLLECTIONS = "store_delivery_collections"
DRIVER_PAYMENT_REVIEWS = "store_delivery_payment_reviews"
DRIVER_SETTLEMENTS = "store_delivery_driver_settlements"
DRIVER_RECEIVE_SESSIONS = "store_delivery_driver_receive_sessions"
DRIVER_RECEIVE_SESSIONS = "store_delivery_driver_receive_sessions"

DELIVERY_EXCEPTION_CUSTOMER_UNREACHABLE = "customer_unreachable"
DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_DELAY = "customer_requested_delay"
DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL = "customer_requested_cancel"
DELIVERY_EXCEPTION_CODES = frozenset({
    DELIVERY_EXCEPTION_CUSTOMER_UNREACHABLE,
    DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_DELAY,
    DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL,
})
DELIVERY_EXCEPTION_CUSTOMER_UNREACHABLE = "customer_unreachable"
DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_DELAY = "customer_requested_delay"
DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL = "customer_requested_cancel"
DELIVERY_EXCEPTION_CODES = frozenset({
    DELIVERY_EXCEPTION_CUSTOMER_UNREACHABLE,
    DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_DELAY,
    DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL,
})

ASSIGNMENT_EXCEPTION_FIELDS = (
    "delivery_exception_code",
    "delivery_exception_note",
    "delivery_exception_at",
    "delivery_exception_by_driver_id",
    "delivery_exception_evidence_reference",
    "delivery_exception_evidence_url",
)
ORDER_EXCEPTION_FIELDS = (
    "store_delivery_exception_code",
    "store_delivery_exception_note",
    "store_delivery_exception_at",
    "store_delivery_exception_driver_id",
    "store_delivery_exception_evidence_reference",
    "store_delivery_exception_evidence_url",
    "store_delivery_customer_service_attention_required",
)
WORKFLOW_EXCEPTION_FIELDS = (
    "store_courier_exception_code",
    "store_courier_exception_note",
    "store_courier_exception_at",
    "store_courier_exception_driver_id",
    "store_courier_exception_evidence_reference",
    "store_courier_exception_evidence_url",
    "customer_service_attention_required",
)

DRIVER_STATUS_TRANSITIONS = {
    DELIVERY_STATUS_ASSIGNED: frozenset({
        DELIVERY_STATUS_OUT_FOR_DELIVERY,
        DELIVERY_STATUS_DELIVERED,
    }),
    DELIVERY_STATUS_OUT_FOR_DELIVERY: frozenset({
        DELIVERY_STATUS_OUT_FOR_DELIVERY,
        DELIVERY_STATUS_DELIVERED,
    }),
    DELIVERY_STATUS_DELIVERED: frozenset(),
}


def _unset_fields(fields: tuple[str, ...]) -> dict[str, str]:
    return {field: "" for field in fields}


ASSIGNMENT_EXCEPTION_FIELDS = (
    "delivery_exception_code",
    "delivery_exception_note",
    "delivery_exception_at",
    "delivery_exception_by_driver_id",
    "delivery_exception_evidence_reference",
    "delivery_exception_evidence_url",
)
ORDER_EXCEPTION_FIELDS = (
    "store_delivery_exception_code",
    "store_delivery_exception_note",
    "store_delivery_exception_at",
    "store_delivery_exception_driver_id",
    "store_delivery_exception_evidence_reference",
    "store_delivery_exception_evidence_url",
    "store_delivery_customer_service_attention_required",
)
WORKFLOW_EXCEPTION_FIELDS = (
    "store_courier_exception_code",
    "store_courier_exception_note",
    "store_courier_exception_at",
    "store_courier_exception_driver_id",
    "store_courier_exception_evidence_reference",
    "store_courier_exception_evidence_url",
    "customer_service_attention_required",
)

DRIVER_STATUS_TRANSITIONS = {
    DELIVERY_STATUS_ASSIGNED: frozenset({
        DELIVERY_STATUS_OUT_FOR_DELIVERY,
        DELIVERY_STATUS_DELIVERED,
    }),
    DELIVERY_STATUS_OUT_FOR_DELIVERY: frozenset({
        DELIVERY_STATUS_OUT_FOR_DELIVERY,
        DELIVERY_STATUS_DELIVERED,
    }),
    DELIVERY_STATUS_DELIVERED: frozenset(),
}


def _unset_fields(fields: tuple[str, ...]) -> dict[str, str]:
    return {field: "" for field in fields}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _require_store_driver(user: Any) -> dict[str, Any]:
    if not isinstance(user, dict) or normalize_text(user.get("role")).casefold() != "store_driver":
        raise HTTPException(status_code=403, detail={"code": "store_driver_account_required"})
    if normalize_text(user.get("_session_client")) != MOBILE_APP_CLIENT:
        raise HTTPException(status_code=403, detail={"code": "store_driver_native_session_required"})
    return user


async def _driver_for_user(db: Any, user: dict[str, Any]) -> dict[str, Any]:
    owner_id = normalize_text(user.get("created_by"))
    row = await db[STORE_DRIVERS].find_one(
        {
            "user_id": owner_id,
            "account_user_id": normalize_text(user.get("id")),
            "status": "active",
        },
        {"_id": 0},
    )
    if not row:
        raise HTTPException(status_code=403, detail={"code": "store_driver_profile_not_linked"})
    return row


def _merchant_id(driver: dict[str, Any]) -> str:
    return normalize_text(driver.get("user_id"))


def _barcode_match(value: str) -> list[dict[str, Any]]:
    value = normalize_text(value)
    return [
        {"order_number": value},
        {"order_id": value},
        {"barcode": value},
        {"shipping_barcode": value},
        {"tracking_number": value},
    ]


async def _resolve_receive_assignment(db, *, actor, driver, barcode):
    """Claim only a ready unassigned store shipment for the authenticated driver.

    Reuse the operator handover service's city, fee snapshot, instruction and
    workflow CAS rules. No client-supplied driver or merchant identity is used.
    A failed provider pickup leaves an assigned shipment which its owner can retry.
    """
    merchant_id = _merchant_id(driver)
    order = await db[ORDERS].find_one(
        {"user_id": merchant_id, "$or": _barcode_candidates(barcode)}, {"_id": 0})
    if not order or not _order_id(order):
        return None, {"accepted": False, "code": "shipment_not_found"}
    identity = _order_id(order)
    existing = await db[ASSIGNMENTS].find_one(
        {"user_id": merchant_id, "order_id": identity, "active": True}, {"_id": 0})
    if existing:
        if normalize_text(existing.get("driver_id")) == normalize_text(driver["id"]):
            return existing, None
        # Deliberately omit customer, address, phone, amounts and assignment ID.
        return None, {
            "accepted": False, "code": "driver_shipment_assigned_to_another",
            "order_number": existing.get("order_number"),
            "current_driver_name": existing.get("driver_name_snapshot"),
            "current_status": existing.get("status"),
            "assigned_at": existing.get("assigned_at"),
            "out_for_delivery_at": existing.get("out_for_delivery_at"),
            "delivered_at": existing.get("delivered_at"),
        }
    session = await create_session_service(db, actor=actor, user_id=merchant_id,
        payload=SessionCreate(driver_id=driver["id"]))
    try:
        scanned = await scan_shipment_service(db, actor=actor, user_id=merchant_id,
            session_id=session["id"], payload=ScanIn(barcode=barcode))
        if not scanned.get("accepted"):
            return None, {"accepted": False, "code": scanned.get("code"),
                "order_number": order.get("order_number"),
                "shipping_company": scanned.get("shipping_company"),
                "driver_shipping_company": scanned.get("driver_shipping_company")}
        confirmed = await confirm_session_service(db, actor=actor, user_id=merchant_id,
            session_id=session["id"], physical_label_scanned=False)
        return confirmed["assignments"][0], None
    finally:
        # No reusable operator session is exposed to the driver application.
        await db[SESSIONS].update_one(
            {"user_id": merchant_id, "id": session["id"], "status": "open"},
            {"$set": {"status": "closed", "closed_at": _now(), "source": "driver_self_assignment"}})


def _true_barcode_match(value: str) -> list[dict[str, Any]]:
    value = normalize_text(value)
    return [
        {"barcode": value},
        {"shipping_barcode": value},
        {"tracking_number": value},
    ]


def _salla_order_id(order: dict[str, Any], assignment: dict[str, Any]) -> str:
    raw_sources = order.get("raw_by_source") if isinstance(order.get("raw_by_source"), dict) else {}
    raw_salla = raw_sources.get("salla_direct") if isinstance(raw_sources.get("salla_direct"), dict) else {}
    return normalize_text(
        raw_salla.get("id")
        or order.get("order_id")
        or assignment.get("order_id")
    )


class DriverSallaStatusError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502, needs_reauth: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.needs_reauth = needs_reauth


async def _call_salla(
    db: Any,
    user_id: str,
    method: str,
    path: str,
    **kwargs: Any,
) -> dict[str, Any]:
    # Lazy import keeps the focused Store Delivery test job purpose-bound and
    # avoids loading the full Salla router/crypto stack merely to import this
    # driver module.
    from salla_integration.service import SallaError, call_salla
    try:
        return await call_salla(db, user_id, method, path, **kwargs)
    except SallaError as exc:
        raise DriverSallaStatusError(
            str(exc),
            status_code=int(exc.status_code or 502),
            needs_reauth=bool(exc.needs_reauth),
        ) from exc


async def _push_salla_delivery_status(
    db: Any,
    *,
    user_id: str,
    assignment: dict[str, Any],
    order: dict[str, Any],
    slug: str,
    single_post_attempt: bool = False,
) -> dict[str, Any]:
    salla_order_id = _salla_order_id(order, assignment)
    if not salla_order_id:
        raise HTTPException(status_code=409, detail={"code": "salla_order_id_missing"})
    try:
        await _call_salla(
            db,
            user_id,
            "POST",
            f"/orders/{salla_order_id}/status",
            json={"slug": slug, "send_status_sms": False},
            **({"single_post_attempt": True} if single_post_attempt else {}),
        )
        readback = await _call_salla(
            db,
            user_id,
            "GET",
            f"/orders/{salla_order_id}",
            params={"format": "light"},
        )
    except DriverSallaStatusError as exc:
        raise HTTPException(
            status_code=exc.status_code if 400 <= int(exc.status_code or 0) < 600 else 502,
            detail={
                "code": "salla_delivery_status_update_failed",
                "message": str(exc),
                "needs_reauth": bool(exc.needs_reauth),
            },
        ) from exc
    data = readback.get("data") if isinstance(readback, dict) else None
    status = data.get("status") if isinstance(data, dict) else None
    actual_slug = normalize_text(status.get("slug") if isinstance(status, dict) else "")
    if single_post_attempt and (not isinstance(data, dict)
            or normalize_text(data.get("id")) != salla_order_id
            or (data.get("reference_id") is not None
                and normalize_text(data["reference_id"]) != normalize_text(assignment.get("order_number")))
            or actual_slug != slug):
        raise HTTPException(502, detail={"code": "salla_delivery_status_unconfirmed"})
    if actual_slug and actual_slug != slug:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "salla_delivery_status_readback_mismatch",
                "expected_slug": slug,
                "actual_slug": actual_slug,
            },
        )
    return {"order_id": salla_order_id, "slug": slug, "verified_slug": actual_slug or slug}


def _true_barcode_match(value: str) -> list[dict[str, Any]]:
    value = normalize_text(value)
    return [
        {"barcode": value},
        {"shipping_barcode": value},
        {"tracking_number": value},
    ]


def _salla_order_id(order: dict[str, Any], assignment: dict[str, Any]) -> str:
    raw_sources = order.get("raw_by_source") if isinstance(order.get("raw_by_source"), dict) else {}
    raw_salla = raw_sources.get("salla_direct") if isinstance(raw_sources.get("salla_direct"), dict) else {}
    return normalize_text(
        raw_salla.get("id")
        or order.get("order_id")
        or assignment.get("order_id")
    )


class DriverSallaStatusError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502, needs_reauth: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.needs_reauth = needs_reauth


async def _call_salla(
    db: Any,
    user_id: str,
    method: str,
    path: str,
    **kwargs: Any,
) -> dict[str, Any]:
    # Lazy import keeps the focused Store Delivery test job purpose-bound and
    # avoids loading the full Salla router/crypto stack merely to import this
    # driver module.
    from salla_integration.service import SallaError, call_salla
    try:
        return await call_salla(db, user_id, method, path, **kwargs)
    except SallaError as exc:
        raise DriverSallaStatusError(
            str(exc),
            status_code=int(exc.status_code or 502),
            needs_reauth=bool(exc.needs_reauth),
        ) from exc


async def _push_salla_delivery_status(
    db: Any,
    *,
    user_id: str,
    assignment: dict[str, Any],
    order: dict[str, Any],
    slug: str,
    single_post_attempt: bool = False,
) -> dict[str, Any]:
    salla_order_id = _salla_order_id(order, assignment)
    if not salla_order_id:
        raise HTTPException(status_code=409, detail={"code": "salla_order_id_missing"})
    try:
        await _call_salla(
            db,
            user_id,
            "POST",
            f"/orders/{salla_order_id}/status",
            json={"slug": slug, "send_status_sms": False},
            **({"single_post_attempt": True} if single_post_attempt else {}),
        )
        readback = await _call_salla(
            db,
            user_id,
            "GET",
            f"/orders/{salla_order_id}",
            params={"format": "light"},
        )
    except DriverSallaStatusError as exc:
        raise HTTPException(
            status_code=exc.status_code if 400 <= int(exc.status_code or 0) < 600 else 502,
            detail={
                "code": "salla_delivery_status_update_failed",
                "message": str(exc),
                "needs_reauth": bool(exc.needs_reauth),
            },
        ) from exc
    data = readback.get("data") if isinstance(readback, dict) else None
    status = data.get("status") if isinstance(data, dict) else None
    actual_slug = normalize_text(status.get("slug") if isinstance(status, dict) else "")
    if single_post_attempt and (not isinstance(data, dict)
            or normalize_text(data.get("id")) != salla_order_id
            or (data.get("reference_id") is not None
                and normalize_text(data["reference_id"]) != normalize_text(assignment.get("order_number")))
            or actual_slug != slug):
        raise HTTPException(502, detail={"code": "salla_delivery_status_unconfirmed"})
    if actual_slug and actual_slug != slug:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "salla_delivery_status_readback_mismatch",
                "expected_slug": slug,
                "actual_slug": actual_slug,
            },
        )
    return {"order_id": salla_order_id, "slug": slug, "verified_slug": actual_slug or slug}


async def _read_salla_delivered_status(db, *, user_id, assignment, order, phase="delivery"):
    """Resolve a journaled phase with GET only; never move delivered backwards."""
    internal_id = _salla_order_id(order, assignment)
    if not internal_id:
        raise HTTPException(409, detail={"code": "salla_order_id_missing"})
    response = await _call_salla(db, user_id, "GET", f"/orders/{internal_id}", params={"format": "light"})
    data = response.get("data") if isinstance(response, dict) else None
    status = data.get("status") if isinstance(data, dict) else None
    allowed = {"delivering", "delivered"} if phase == "pickup" else {"delivered"}
    if (not isinstance(data, dict) or normalize_text(data.get("id")) != internal_id
            or (data.get("reference_id") is not None
                and normalize_text(data["reference_id"]) != normalize_text(assignment.get("order_number")))
            or not isinstance(status, dict) or normalize_text(status.get("slug")) not in allowed):
        raise HTTPException(503, detail={"code": "salla_delivery_status_unconfirmed"})
    return {"order_id": internal_id, "slug": normalize_text(status["slug"]), "verified_slug": normalize_text(status["slug"])}


async def _finish_driver_noncash_delivery(db, *, merchant_id, actor, driver, assignment, payload, collection=None, earning=None):
    from store_delivery_noncash_retry import complete_noncash_delivery
    async def sync(order, phase):
        return await _push_salla_delivery_status(db, user_id=merchant_id,
            assignment=assignment, order=order, slug="delivering" if phase == "pickup" else "delivered", single_post_attempt=True)
    async def read(order, phase):
        return await _read_salla_delivered_status(db, user_id=merchant_id,
            assignment=assignment, order=order, phase=phase)
    result = await complete_noncash_delivery(db, owner=merchant_id, actor=actor, driver=driver,
        assignment=assignment, payload=payload, collection=collection, earning=earning,
        sync_status=sync, read_status=read, clock=_now)
    if result.pop("_noncash_capture_replayed", False):
        return result
    # Recognition retains its existing financial gates. Payment review
    # remains pending, and no bank receipt/settlement is posted here.
    try:
        from accounting_shipping_native_observer import observe_driver_delivery
        await observe_driver_delivery(db, owner=merchant_id, assignment_id=assignment["id"])
    except Exception:
        import logging
        logging.getLogger(__name__).exception("MZ2 driver responsibility observation failed after delivery")
    return result


class DriverStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=180)
    target_status: str
    # Deprecated input retained for backward compatibility only. It is ignored.
    outstanding_amount: float | None = Field(default=None, ge=0, le=1_000_000)
    payment_method: str | None = None
    physical_cash_amount: str | None = Field(default=None, max_length=32, pattern=r"^\d+(?:\.\d{1,2})?$")
    physical_cash_confirmed: StrictBool = False
    receipt_reference: str | None = Field(default=None, max_length=500)
    delivery_proof_reference: str | None = Field(default=None, max_length=500)
    conversation_evidence_reference: str | None = Field(default=None, max_length=500)
    delivery_proof_reference: str | None = Field(default=None, max_length=500)
    conversation_evidence_reference: str | None = Field(default=None, max_length=500)
    bank_account_id: str | None = Field(default=None, max_length=200)


class DriverDeliveryException(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=180)
    exception_code: str = Field(min_length=1, max_length=80)
    note: str | None = Field(default=None, max_length=2000)
    evidence_reference: str | None = Field(default=None, max_length=500)


class DriverReceiveScan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=180)


class DriverDeliveryException(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=180)
    exception_code: str = Field(min_length=1, max_length=80)
    note: str | None = Field(default=None, max_length=2000)
    evidence_reference: str | None = Field(default=None, max_length=500)


class DriverReceiveScan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=180)


class DriverSettlementDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]
    reason: str = Field(default="", max_length=1000)


async def ensure_store_delivery_driver_app_indexes(db: Any) -> None:
    await db[DRIVER_EARNINGS].create_index([("user_id", 1), ("assignment_id", 1)], unique=True)
    await db[DRIVER_COLLECTIONS].create_index([("user_id", 1), ("assignment_id", 1)], unique=True)
    await db[DRIVER_PAYMENT_REVIEWS].create_index([("user_id", 1), ("assignment_id", 1)], unique=True)
    await db[DRIVER_RECEIVE_SESSIONS].create_index([("user_id", 1), ("id", 1)], unique=True)
    await db[DRIVER_RECEIVE_SESSIONS].create_index([("user_id", 1), ("driver_id", 1), ("status", 1)])
    await db[DRIVER_RECEIVE_SESSIONS].create_index([("user_id", 1), ("id", 1)], unique=True)
    await db[DRIVER_RECEIVE_SESSIONS].create_index([("user_id", 1), ("driver_id", 1), ("status", 1)])


async def _enrich_assignments_with_order_state(
    db: Any, user_id: str, items: list[dict[str, Any]], *, current_only: bool = False, driver_id: str | None = None,
) -> list[dict[str, Any]]:
    from store_delivery_noncash_retry import ATTEMPT, _order_scope, pending_delivery_completion
    ids = sorted({normalize_text(row.get("order_id")) for row in items if normalize_text(row.get("order_id"))})
    numbers = sorted({normalize_text(row.get("order_number")) for row in items if normalize_text(row.get("order_number"))})
    if not ids and not numbers:
        return [{key: value for key, value in row.items() if key != ATTEMPT} for row in items
                if not current_only and row.get("status") == DELIVERY_STATUS_DELIVERED]
    lookup_values = ids + numbers + [int(value) for value in set(ids + numbers) if value.isdecimal()]
    orders = await db[ORDERS].find(
        {
            "user_id": user_id,
            "$or": [
                {"order_id": {"$in": lookup_values}},
                {"order_number": {"$in": lookup_values}},
            ],
        },
        {
            "_id": 0,
            "order_id": 1,
            "order_number": 1,
            "remaining_amount": 1,
            "paid_amount": 1,
            "total_amount": 1,
            "currency": 1,
            "has_remaining_amount": 1,
            "payment_status": 1,
            "payment_method": 1,
            "payment_collection_status": 1,
            "order_status": 1,
            "order_status_slug": 1,
            "shipping_company": 1,
            "salla_shipping_current": 1,
            "g47_salla_snapshot.requires_authoritative_refresh": 1,
            "raw_by_source.salla_direct": 1,
            "customer_name": 1,
            "customer_mobile": 1,
            "shipping_district": 1,
            "shipping_street": 1,
        },
    ).to_list(length=5000)
    by_key: dict[str, list[dict[str, Any]]] = {}
    for order in orders:
        for key in (normalize_text(order.get("order_id")), normalize_text(order.get("order_number"))):
            if key:
                by_key.setdefault(key, []).append(order)
    result: list[dict[str, Any]] = []
    for assignment in items:
        row = dict(assignment)
        row.pop(ATTEMPT, None)
        row.pop("pending_delivery_completion", None)
        keys = {normalize_text(row.get("order_id")), normalize_text(row.get("order_number"))} - {""}
        candidates = {id(order): order for key in keys for order in by_key.get(key, [])}
        order = next(iter(candidates.values())) if len(candidates) == 1 else None
        if order:
            sources = order.get("raw_by_source") or {}
            raw = (sources.get("salla_direct") or {}) if isinstance(sources, dict) else {}
            raw = raw if isinstance(raw, dict) else {}
            canonical_id = normalize_text(order.get("order_id") or raw.get("id"))
            canonical_number = normalize_text(order.get("order_number") or raw.get("reference_id"))
            assignment_id = normalize_text(row.get("order_id"))
            assignment_number = normalize_text(row.get("order_number"))
            if ((assignment_number and canonical_number and assignment_number != canonical_number)
                    or (assignment_id and canonical_id and assignment_id not in {canonical_id, canonical_number})):
                order = None
        pending = pending_delivery_completion(assignment, owner=user_id, driver_id=driver_id)
        if pending:
            try:
                _order_scope(order, user_id, assignment)
            except HTTPException:
                pending = None
        historical = not current_only and row.get("status") == DELIVERY_STATUS_DELIVERED
        if not historical and (
            row.get("status") not in {DELIVERY_STATUS_ASSIGNED, DELIVERY_STATUS_OUT_FOR_DELIVERY}
            or (not pending and not is_current_driver_delivery(order))
            or assignment_carrier_changed(row, _order_shipping_company(order))
        ):
            continue
        if pending:
            row["pending_delivery_completion"] = pending
        if order:
            try:
                row["outstanding_amount"] = authoritative_outstanding_amount(order)
                row["outstanding_amount_available"] = True
            except StoreDeliveryRuleError:
                row["outstanding_amount"] = None
                row["outstanding_amount_available"] = False
            recipient = resolve_salla_recipient(raw)
            if recipient is None:
                recipient = {"name": order.get("customer_name"), "mobile": order.get("customer_mobile")}
            row["recipient_name"] = recipient.get("name")
            row["recipient_mobile"] = recipient.get("mobile")
            # Installed courier apps use these original keys for delivery contact.
            row["customer_name"] = row["recipient_name"]
            row["customer_mobile"] = row["recipient_mobile"]
            row["shipping_district"] = order.get("shipping_district")
            row["shipping_street"] = order.get("shipping_street")
            row["total_amount"] = order.get("total_amount")
            row["paid_amount"] = order.get("paid_amount")
            row["total_amount"] = order.get("total_amount")
            row["paid_amount"] = order.get("paid_amount")
        else:
            row["outstanding_amount"] = None
            row["outstanding_amount_available"] = False
        result.append(row)
    return result



def _safe_session_amount(value: Any) -> float:
    """Fail closed on invalid historic amount data."""
    try:
        amount = float(value)
        if amount < 0 or amount > 1_000_000_000 or not __import__("math").isfinite(amount):
            return 0.0
        return amount
    except (TypeError, ValueError, OverflowError):
        return 0.0


async def driver_receive_session_views(
    db: Any, *, user_id: str, driver_id: str, sessions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One driver's scanner sessions, with historical counters verified by assignment ID.

    Never rewrite saved sessions, shipment assignments, fees or payment records.
    """
    visible = [session for session in sessions
               if normalize_text(session.get("driver_id")) == normalize_text(driver_id)]
    ids = {
        normalize_text(entry.get("assignment_id"))
        for session in visible for entry in session.get("accepted") or []
        if isinstance(entry, dict) and normalize_text(entry.get("assignment_id"))
    }
    owned_ids: set[str] = set()
    if ids:
        owned = await db[ASSIGNMENTS].find(
            {"user_id": user_id, "driver_id": driver_id,
             "id": {"$in": list(ids)},
             "status": {"$ne": "unassigned"}}, {"_id": 0, "id": 1},
        ).to_list(length=len(ids))
        owned_ids = {normalize_text(row.get("id")) for row in owned}
    result = []
    for session in visible:
        seen: set[str] = set()
        accepted = []
        for entry in session.get("accepted") or []:
            if not isinstance(entry, dict):
                continue
            identity = normalize_text(entry.get("assignment_id"))
            if not identity or identity in seen or identity not in owned_ids:
                continue
            seen.add(identity)
            accepted.append(entry)
        row = {key: value for key, value in session.items() if key not in {"_id", "user_id"}}
        row["accepted"] = accepted
        row["accepted_count"] = len(accepted)
        row["collection_count"] = sum(
            1 for item in accepted if item.get("outstanding_amount_available") is True
            and _safe_session_amount(item.get("outstanding_amount")) > 0
        )
        row["collection_total"] = round(sum(
            _safe_session_amount(item.get("outstanding_amount"))
            for item in accepted if item.get("outstanding_amount_available") is True
        ), 2)
        result.append(row)
    return result


def make_store_delivery_driver_app_router(db: Any, current_user: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/store-delivery/app", tags=["Amasi Delivery Driver App"])

    @router.get("/me")
    async def me(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        return {
            "id": driver["id"],
            "name": driver.get("name"),
            "phone": driver.get("phone"),
            "city": driver.get("city"),
            "region": driver.get("region"),
            "district": driver.get("district"),
            "street": driver.get("street"),
            "coverage_mode": driver.get("coverage_mode") or "city",
        }

    @router.get("/bank-accounts")
    async def official_bank_accounts(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        return await public_collection_bank_accounts(db, _merchant_id(driver), actor_id=normalize_text(actor.get("id")))

    @router.get("/deliveries")
    async def deliveries(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        items = await db[ASSIGNMENTS].find(
            {"user_id": merchant_id, "driver_id": driver["id"], "active": True},
            {"_id": 0, "user_id": 0},
        ).sort("assigned_at", -1).to_list(length=1000)
        items = await _enrich_assignments_with_order_state(db, merchant_id, items, driver_id=driver["id"])
        return {"items": items, "total": len(items)}

    @router.get("/deliveries/home")
    async def deliveries_home(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        items = await db[ASSIGNMENTS].find(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "status": {"$in": [DELIVERY_STATUS_ASSIGNED, DELIVERY_STATUS_OUT_FOR_DELIVERY]},
            },
            {"_id": 0, "user_id": 0},
        ).sort("assigned_at", 1).to_list(length=2000)
        items = await _enrich_assignments_with_order_state(db, merchant_id, items, current_only=True, driver_id=driver["id"])
        district_counts: dict[str, int] = {}
        for row in items:
            district = normalize_text(row.get("shipping_district")) or "بدون حي"
            district_counts[district] = district_counts.get(district, 0) + 1
        districts = [
            {"district": name, "count": count}
            for name, count in sorted(
                district_counts.items(),
                key=lambda pair: (-pair[1], pair[0]),
            )
        ]
        return {
            "items": items,
            "total": len(items),
            "districts": districts,
            "assigned_count": sum(1 for row in items if row.get("status") == DELIVERY_STATUS_ASSIGNED),
            "out_for_delivery_count": sum(1 for row in items if row.get("status") == DELIVERY_STATUS_OUT_FOR_DELIVERY),
        }

    @router.get("/deliveries/search/{query}")
    async def search_delivery(query: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        value = normalize_text(query)
        if not value:
            raise HTTPException(status_code=422, detail={"code": "driver_delivery_search_required"})
        row = await db[ASSIGNMENTS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "$or": _barcode_match(value),
            },
            {"_id": 0, "user_id": 0},
        )
        if not row:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})
        enriched = await _enrich_assignments_with_order_state(db, merchant_id, [row], current_only=True, driver_id=driver["id"])
        if not enriched:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})
        return {"item": enriched[0]}

    @router.get("/deliveries/report")
    async def deliveries_report(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        rows = await db[DRIVER_COLLECTIONS].find(
            {"user_id": merchant_id, "driver_id": driver["id"]},
            {
                "_id": 0,
                "assignment_id": 1,
                "order_id": 1,
                "order_number": 1,
                "amount": 1,
                "payment_method": 1,
                "cod_custody_amount": 1,
                "receipt_reference": 1,
                "receipt_url": 1,
                "delivery_proof_reference": 1,
                "delivery_proof_url": 1,
                "bank_account_id": 1,
                "bank_name_snapshot": 1,
                "review_status": 1,
                "accounting_status": 1,
                "financial_handoff_status": 1,
                "financial_source": 1,
                "collected_at": 1,
            },
        ).sort("collected_at", -1).to_list(length=5000)
        assignment_ids = [normalize_text(row.get("assignment_id")) for row in rows if normalize_text(row.get("assignment_id"))]
        assignments = await db[ASSIGNMENTS].find(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "id": {"$in": assignment_ids},
            },
            {
                "_id": 0,
                "id": 1,
                "status": 1,
                "delivered_at": 1,
                "delivery_fee_snapshot": 1,
            },
        ).to_list(length=5000)
        by_assignment = {normalize_text(row.get("id")): row for row in assignments}
        items = []
        for row in rows:
            assignment = by_assignment.get(normalize_text(row.get("assignment_id"))) or {}
            items.append({
                **row,
                "delivery_status": assignment.get("status"),
                "delivered_at": assignment.get("delivered_at"),
                "delivery_fee": assignment.get("delivery_fee_snapshot"),
            })
        return {"items": items, "total": len(items)}

    async def _move_out_for_delivery(
        *,
        assignment: dict[str, Any],
        actor: dict[str, Any],
        driver: dict[str, Any],
        merchant_id: str,
    ) -> dict[str, Any]:
        if normalize_text(assignment.get("status")) != DELIVERY_STATUS_ASSIGNED:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_transition_invalid"})
        await enforce_driver_instruction_gate(db, merchant_id=merchant_id,
            actor_id=normalize_text(actor.get("id")), assignment=assignment)
        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        salla_sync = await _push_salla_delivery_status(
            db,
            user_id=merchant_id,
            assignment=assignment,
            order=order,
            slug="delivering",
        )
        now = _now()
        result = await db[ASSIGNMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": assignment["id"],
                "driver_id": driver["id"],
                "active": True,
                "status": DELIVERY_STATUS_ASSIGNED,
                "delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "cancel_approval_state": {"$in": [None, ""]},
            },
            {
                "$set": {
                    "status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                    "out_for_delivery_at": now,
                    "updated_at": now,
                    "salla_status_slug": "delivering",
                    "salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ASSIGNMENT_EXCEPTION_FIELDS),
            },
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not result:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_conflict"})
        await db[ORDERS].update_one(
            {
                "user_id": merchant_id,
                "store_delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "$or": [
                    {"order_id": assignment.get("order_id")},
                    {"order_number": assignment.get("order_number")},
                ],
            },
            {
                "$set": {
                    "store_delivery_status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                    "store_delivery_updated_at": now,
                    "store_delivery_salla_status_slug": "delivering",
                    "store_delivery_salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ORDER_EXCEPTION_FIELDS),
            },
        )
        await db[WORKFLOWS].update_one(
            {
                "user_id": merchant_id,
                "store_courier_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "order_number": assignment.get("order_number"),
                "store_delivery_assignment_id": assignment["id"],
            },
            {
                "$set": {
                    "stage": WORKFLOW_DELIVERING,
                    "store_courier_assignment_state": WORKFLOW_DELIVERING,
                    "store_courier_picked_up_at": now,
                    "store_courier_picked_up_by_id": normalize_text(actor.get("id")),
                    "updated_at": now,
                },
                "$unset": _unset_fields(WORKFLOW_EXCEPTION_FIELDS),
            },
        )
        await db[EVENTS].insert_one({
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": "store_delivery_out_for_delivery",
            "assignment_id": assignment["id"],
            "driver_id": driver["id"],
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "salla_status_slug": salla_sync["slug"],
            "occurred_at": now,
            "actor_account_user_id": normalize_text(actor.get("id")),
        })
        return result

    async def _resume_out_for_delivery(
        *,
        assignment: dict[str, Any],
        actor: dict[str, Any],
        driver: dict[str, Any],
        merchant_id: str,
    ) -> dict[str, Any]:
        if normalize_text(assignment.get("status")) != DELIVERY_STATUS_OUT_FOR_DELIVERY:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_transition_invalid"})
        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        salla_sync = await _push_salla_delivery_status(
            db,
            user_id=merchant_id,
            assignment=assignment,
            order=order,
            slug="delivering",
        )
        now = _now()
        result = await db[ASSIGNMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": assignment["id"],
                "driver_id": driver["id"],
                "active": True,
                "status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                "delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "cancel_approval_state": {"$in": [None, ""]},
            },
            {
                "$set": {
                    "updated_at": now,
                    "delivery_resumed_at": now,
                    "salla_status_slug": salla_sync["slug"],
                    "salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ASSIGNMENT_EXCEPTION_FIELDS),
            },
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not result:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_conflict"})
        await db[ORDERS].update_one(
            {
                "user_id": merchant_id,
                "store_delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "$or": [
                    {"order_id": assignment.get("order_id")},
                    {"order_number": assignment.get("order_number")},
                ],
            },
            {
                "$set": {
                    "store_delivery_status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                    "store_delivery_updated_at": now,
                    "store_delivery_salla_status_slug": salla_sync["slug"],
                    "store_delivery_salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ORDER_EXCEPTION_FIELDS),
            },
        )
        await db[WORKFLOWS].update_one(
            {
                "user_id": merchant_id,
                "store_courier_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "order_number": assignment.get("order_number"),
                "store_delivery_assignment_id": assignment["id"],
            },
            {
                "$set": {
                    "stage": WORKFLOW_DELIVERING,
                    "store_courier_assignment_state": WORKFLOW_DELIVERING,
                    "updated_at": now,
                },
                "$unset": _unset_fields(WORKFLOW_EXCEPTION_FIELDS),
            },
        )
        await db[EVENTS].insert_one({
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": "store_delivery_resumed",
            "assignment_id": assignment["id"],
            "driver_id": driver["id"],
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "salla_status_slug": salla_sync["slug"],
            "occurred_at": now,
            "actor_account_user_id": normalize_text(actor.get("id")),
        })
        return result

    @router.get("/deliveries/receive-sessions/me")
    async def my_receive_session_report(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        rows = await db[DRIVER_RECEIVE_SESSIONS].find(
            {"user_id": merchant_id, "driver_id": driver["id"]},
            {"_id": 0},
        ).sort("started_at", -1).to_list(length=100)
        result = await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=rows,
        )
        return {"items": result, "total": len(result), "driver_id": driver["id"]}

    @router.post("/deliveries/receive-sessions", status_code=201)
    async def open_receive_session(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        await ensure_store_delivery_driver_app_indexes(db)
        existing = await db[DRIVER_RECEIVE_SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "status": "open",
            },
            {"_id": 0, "user_id": 0},
            sort=[("started_at", -1)],
        )
        if existing:
            return (await driver_receive_session_views(
                db, user_id=merchant_id, driver_id=driver["id"], sessions=[existing],
            ))[0]
        now = _now()
        row = {
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "driver_id": driver["id"],
            "driver_name_snapshot": driver.get("name"),
            "status": "open",
            "accepted": [],
            "accepted_count": 0,
            "collection_count": 0,
            "collection_total": 0.0,
            "started_at": now,
            "closed_at": None,
            "started_by_account_user_id": normalize_text(actor.get("id")),
        }
        await db[DRIVER_RECEIVE_SESSIONS].insert_one(row)
        return (await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=[row],
        ))[0]

    @router.post("/deliveries/receive-sessions/{session_id}/scan")
    async def scan_receive_session(
        session_id: str,
        payload: DriverReceiveScan,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        session = await db[DRIVER_RECEIVE_SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "id": normalize_text(session_id),
                "driver_id": driver["id"],
                "status": "open",
            },
            {"_id": 0},
        )
        if not session:
            raise HTTPException(status_code=404, detail={"code": "driver_receive_session_not_found"})
        barcode = normalize_text(payload.barcode)
        assignment, rejection = await _resolve_receive_assignment(
            db, actor=actor, driver=driver, barcode=barcode)
        if rejection:
            return {**rejection, "barcode": barcode}
        if normalize_text(assignment.get("status")) == DELIVERY_STATUS_DELIVERED:
            return {"accepted": False, "code": "driver_delivery_already_delivered", "barcode": barcode}
        if normalize_text(assignment.get("status")) == DELIVERY_STATUS_OUT_FOR_DELIVERY:
            return {
                "accepted": False,
                "code": "driver_delivery_already_received",
                "barcode": barcode,
                "order_number": assignment.get("order_number"),
                "current_driver_name": assignment.get("driver_name_snapshot"),
                "current_status": assignment.get("status"),
                "assigned_at": assignment.get("assigned_at"),
                "out_for_delivery_at": assignment.get("out_for_delivery_at"),
            }
        if assignment.get("id") in {row.get("assignment_id") for row in session.get("accepted") or []}:
            return {"accepted": False, "code": "driver_delivery_already_scanned_in_session", "barcode": barcode}

        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        try:
            amount = authoritative_outstanding_amount(order)
            amount_available = True
        except StoreDeliveryRuleError:
            amount = 0.0
            amount_available = False
        updated = await _move_out_for_delivery(
            assignment=assignment,
            actor=actor,
            driver=driver,
            merchant_id=merchant_id,
        )
        accepted = {
            "assignment_id": assignment["id"],
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "barcode": barcode,
            "outstanding_amount": amount,
            "outstanding_amount_available": amount_available,
            "received_at": updated.get("out_for_delivery_at") or _now(),
        }
        update_result = await db[DRIVER_RECEIVE_SESSIONS].update_one(
            {
                "user_id": merchant_id,
                "id": session["id"],
                "driver_id": driver["id"],
                "status": "open",
            },
            {
                "$push": {"accepted": accepted},
                "$inc": {
                    "accepted_count": 1,
                    "collection_count": 1 if amount > 0 else 0,
                    "collection_total": float(amount),
                },
                "$set": {"updated_at": _now()},
            },
        )
        if update_result.modified_count != 1:
            raise HTTPException(status_code=409, detail={"code": "driver_receive_session_conflict"})
        refreshed = await db[DRIVER_RECEIVE_SESSIONS].find_one(
            {"user_id": merchant_id, "id": session["id"], "driver_id": driver["id"]},
            {"_id": 0},
        )
        session_view = await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=[refreshed] if refreshed else [],
        )
        return {"accepted": True, "delivery": updated,
                "session": session_view[0] if session_view else None}

    @router.post("/deliveries/receive-sessions/{session_id}/close")
    async def close_receive_session(session_id: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        now = _now()
        row = await db[DRIVER_RECEIVE_SESSIONS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": normalize_text(session_id),
                "driver_id": driver["id"],
                "status": "open",
            },
            {"$set": {
                "status": "closed",
                "closed_at": now,
                "closed_by_account_user_id": normalize_text(actor.get("id")),
            }},
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not row:
            raise HTTPException(status_code=404, detail={"code": "driver_receive_session_not_found"})
        return (await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=[row],
        ))[0]

    @router.post("/deliveries/exception")
    async def report_delivery_exception(
        payload: DriverDeliveryException,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        assignment = await db[ASSIGNMENTS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "status": {"$in": [DELIVERY_STATUS_ASSIGNED, DELIVERY_STATUS_OUT_FOR_DELIVERY]},
                "$or": _barcode_match(payload.barcode),
            },
            {"_id": 0},
        )
        if not assignment:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})
        exception_code = normalize_text(payload.exception_code)
        if (normalize_text(assignment.get("cancel_approval_state"))
                or assignment.get("noncash_delivery_attempt") or assignment.get("pending_delivery_completion")):
            raise HTTPException(409, detail={"code": "driver_delivery_in_progress",
                "message": "توجد عملية إلغاء أو تسليم قيد التحقق؛ حدّث الشحنة قبل تسجيل طلب جديد."})
        if (normalize_text(assignment.get("delivery_exception_code")) ==
                DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL
                and exception_code != DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL):
            raise HTTPException(status_code=409, detail={
                "code": "driver_cancellation_pending_staff_approval",
            })
        if exception_code not in DELIVERY_EXCEPTION_CODES:
            raise HTTPException(status_code=422, detail={"code": "driver_delivery_exception_invalid"})
        note = normalize_text(payload.note)
        evidence_reference = normalize_text(payload.evidence_reference)
        evidence_row = None
        if evidence_reference:
            evidence_row = await validate_customer_conversation_reference(
                db,
                user_id=merchant_id,
                driver_id=driver["id"],
                assignment_id=assignment["id"],
                evidence_reference=evidence_reference,
            )
        now = _now()
        evidence_url = (
            f"/api/store-delivery/evidence/customer-conversation/{evidence_reference}"
            if evidence_reference else None
        )
        patch = {
            "delivery_exception_code": exception_code,
            "delivery_exception_note": note or None,
            "delivery_exception_at": now,
            "delivery_exception_by_driver_id": driver["id"],
            "delivery_exception_evidence_reference": evidence_reference or None,
            "delivery_exception_evidence_url": evidence_url,
            "updated_at": now,
        }
        result = await db[ASSIGNMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": assignment["id"],
                "driver_id": driver["id"],
                "active": True,
                "status": assignment.get("status"),
                "delivery_exception_at": assignment.get("delivery_exception_at"),
                "cancel_approval_state": {"$in": [None, ""]},
                "noncash_delivery_attempt": {"$in": [None, {}]},
                "pending_delivery_completion": {"$in": [None, False, {}]},
            },
            {"$set": patch},
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not result:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_exception_conflict"})
        await db[ORDERS].update_one(
            {
                "user_id": merchant_id,
                "$or": [
                    {"order_id": assignment.get("order_id")},
                    {"order_number": assignment.get("order_number")},
                ],
            },
            {"$set": {
                "store_delivery_exception_code": exception_code,
                "store_delivery_exception_note": note or None,
                "store_delivery_exception_at": now,
                "store_delivery_exception_driver_id": driver["id"],
                "store_delivery_exception_evidence_reference": evidence_reference or None,
                "store_delivery_exception_evidence_url": evidence_url,
                "store_delivery_customer_service_attention_required": True,
                "store_delivery_updated_at": now,
            }},
        )
        await db[WORKFLOWS].update_one(
            {
                "user_id": merchant_id,
                "order_number": assignment.get("order_number"),
                "store_delivery_assignment_id": assignment["id"],
            },
            {"$set": {
                "store_courier_exception_code": exception_code,
                "store_courier_exception_note": note or None,
                "store_courier_exception_at": now,
                "store_courier_exception_driver_id": driver["id"],
                "store_courier_exception_evidence_reference": evidence_reference or None,
                "store_courier_exception_evidence_url": evidence_url,
                "customer_service_attention_required": True,
                "updated_at": now,
            }},
        )
        event = {
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": f"store_delivery_{exception_code}",
            "assignment_id": assignment["id"],
            "driver_id": driver["id"],
            "driver_name_snapshot": assignment.get("driver_name_snapshot") or driver.get("name"),
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "exception_code": exception_code,
            "note": note or None,
            "evidence_reference": evidence_reference or None,
            "evidence_url": evidence_url,
            "customer_service_visible": True,
            "occurred_at": now,
            "actor_account_user_id": normalize_text(actor.get("id")),
        }
        await db[EVENTS].insert_one(event)
        if evidence_row:
            await db[CUSTOMER_CONVERSATION_EVIDENCE].update_one(
                {"user_id": merchant_id, "token": evidence_reference, "status": "uploaded"},
                {"$set": {"status": "bound", "bound_at": now, "bound_event_id": event["id"]}},
            )
        event.pop("_id", None)
        event.pop("user_id", None)
        return {"ok": True, "assignment": result, "event": event}

    @router.get("/deliveries/home")
    async def deliveries_home(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        items = await db[ASSIGNMENTS].find(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "status": {"$in": [DELIVERY_STATUS_ASSIGNED, DELIVERY_STATUS_OUT_FOR_DELIVERY]},
            },
            {"_id": 0, "user_id": 0},
        ).sort("assigned_at", 1).to_list(length=2000)
        items = await _enrich_assignments_with_order_state(db, merchant_id, items, current_only=True, driver_id=driver["id"])
        district_counts: dict[str, int] = {}
        for row in items:
            district = normalize_text(row.get("shipping_district")) or "بدون حي"
            district_counts[district] = district_counts.get(district, 0) + 1
        districts = [
            {"district": name, "count": count}
            for name, count in sorted(
                district_counts.items(),
                key=lambda pair: (-pair[1], pair[0]),
            )
        ]
        return {
            "items": items,
            "total": len(items),
            "districts": districts,
            "assigned_count": sum(1 for row in items if row.get("status") == DELIVERY_STATUS_ASSIGNED),
            "out_for_delivery_count": sum(1 for row in items if row.get("status") == DELIVERY_STATUS_OUT_FOR_DELIVERY),
        }

    @router.get("/deliveries/search/{query}")
    async def search_delivery(query: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        value = normalize_text(query)
        if not value:
            raise HTTPException(status_code=422, detail={"code": "driver_delivery_search_required"})
        row = await db[ASSIGNMENTS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "$or": _barcode_match(value),
            },
            {"_id": 0, "user_id": 0},
        )
        if not row:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})
        enriched = await _enrich_assignments_with_order_state(db, merchant_id, [row], current_only=True, driver_id=driver["id"])
        if not enriched:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})
        return {"item": enriched[0]}

    @router.get("/deliveries/report")
    async def deliveries_report(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        rows = await db[DRIVER_COLLECTIONS].find(
            {"user_id": merchant_id, "driver_id": driver["id"]},
            {
                "_id": 0,
                "assignment_id": 1,
                "order_id": 1,
                "order_number": 1,
                "amount": 1,
                "payment_method": 1,
                "cod_custody_amount": 1,
                "receipt_reference": 1,
                "receipt_url": 1,
                "delivery_proof_reference": 1,
                "delivery_proof_url": 1,
                "bank_account_id": 1,
                "bank_name_snapshot": 1,
                "review_status": 1,
                "accounting_status": 1,
                "financial_handoff_status": 1,
                "financial_source": 1,
                "collected_at": 1,
            },
        ).sort("collected_at", -1).to_list(length=5000)
        assignment_ids = [normalize_text(row.get("assignment_id")) for row in rows if normalize_text(row.get("assignment_id"))]
        assignments = await db[ASSIGNMENTS].find(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "id": {"$in": assignment_ids},
            },
            {
                "_id": 0,
                "id": 1,
                "status": 1,
                "delivered_at": 1,
                "delivery_fee_snapshot": 1,
            },
        ).to_list(length=5000)
        by_assignment = {normalize_text(row.get("id")): row for row in assignments}
        items = []
        for row in rows:
            assignment = by_assignment.get(normalize_text(row.get("assignment_id"))) or {}
            items.append({
                **row,
                "delivery_status": assignment.get("status"),
                "delivered_at": assignment.get("delivered_at"),
                "delivery_fee": assignment.get("delivery_fee_snapshot"),
            })
        return {"items": items, "total": len(items)}

    async def _move_out_for_delivery(
        *,
        assignment: dict[str, Any],
        actor: dict[str, Any],
        driver: dict[str, Any],
        merchant_id: str,
    ) -> dict[str, Any]:
        if normalize_text(assignment.get("status")) != DELIVERY_STATUS_ASSIGNED:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_transition_invalid"})
        await enforce_driver_instruction_gate(db, merchant_id=merchant_id,
            actor_id=normalize_text(actor.get("id")), assignment=assignment)
        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        salla_sync = await _push_salla_delivery_status(
            db,
            user_id=merchant_id,
            assignment=assignment,
            order=order,
            slug="delivering",
        )
        now = _now()
        result = await db[ASSIGNMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": assignment["id"],
                "driver_id": driver["id"],
                "active": True,
                "status": DELIVERY_STATUS_ASSIGNED,
                "delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "cancel_approval_state": {"$in": [None, ""]},
            },
            {
                "$set": {
                    "status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                    "out_for_delivery_at": now,
                    "updated_at": now,
                    "salla_status_slug": "delivering",
                    "salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ASSIGNMENT_EXCEPTION_FIELDS),
            },
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not result:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_conflict"})
        await db[ORDERS].update_one(
            {
                "user_id": merchant_id,
                "store_delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "$or": [
                    {"order_id": assignment.get("order_id")},
                    {"order_number": assignment.get("order_number")},
                ],
            },
            {
                "$set": {
                    "store_delivery_status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                    "store_delivery_updated_at": now,
                    "store_delivery_salla_status_slug": "delivering",
                    "store_delivery_salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ORDER_EXCEPTION_FIELDS),
            },
        )
        await db[WORKFLOWS].update_one(
            {
                "user_id": merchant_id,
                "store_courier_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "order_number": assignment.get("order_number"),
                "store_delivery_assignment_id": assignment["id"],
            },
            {
                "$set": {
                    "stage": WORKFLOW_DELIVERING,
                    "store_courier_assignment_state": WORKFLOW_DELIVERING,
                    "store_courier_picked_up_at": now,
                    "store_courier_picked_up_by_id": normalize_text(actor.get("id")),
                    "updated_at": now,
                },
                "$unset": _unset_fields(WORKFLOW_EXCEPTION_FIELDS),
            },
        )
        await db[EVENTS].insert_one({
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": "store_delivery_out_for_delivery",
            "assignment_id": assignment["id"],
            "driver_id": driver["id"],
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "salla_status_slug": salla_sync["slug"],
            "occurred_at": now,
            "actor_account_user_id": normalize_text(actor.get("id")),
        })
        return result

    async def _resume_out_for_delivery(
        *,
        assignment: dict[str, Any],
        actor: dict[str, Any],
        driver: dict[str, Any],
        merchant_id: str,
    ) -> dict[str, Any]:
        if normalize_text(assignment.get("status")) != DELIVERY_STATUS_OUT_FOR_DELIVERY:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_transition_invalid"})
        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        salla_sync = await _push_salla_delivery_status(
            db,
            user_id=merchant_id,
            assignment=assignment,
            order=order,
            slug="delivering",
        )
        now = _now()
        result = await db[ASSIGNMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": assignment["id"],
                "driver_id": driver["id"],
                "active": True,
                "status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                "delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "cancel_approval_state": {"$in": [None, ""]},
            },
            {
                "$set": {
                    "updated_at": now,
                    "delivery_resumed_at": now,
                    "salla_status_slug": salla_sync["slug"],
                    "salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ASSIGNMENT_EXCEPTION_FIELDS),
            },
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not result:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_conflict"})
        await db[ORDERS].update_one(
            {
                "user_id": merchant_id,
                "store_delivery_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "$or": [
                    {"order_id": assignment.get("order_id")},
                    {"order_number": assignment.get("order_number")},
                ],
            },
            {
                "$set": {
                    "store_delivery_status": DELIVERY_STATUS_OUT_FOR_DELIVERY,
                    "store_delivery_updated_at": now,
                    "store_delivery_salla_status_slug": salla_sync["slug"],
                    "store_delivery_salla_status_updated_at": now,
                },
                "$unset": _unset_fields(ORDER_EXCEPTION_FIELDS),
            },
        )
        await db[WORKFLOWS].update_one(
            {
                "user_id": merchant_id,
                "store_courier_exception_code": {"$ne": DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL},
                "order_number": assignment.get("order_number"),
                "store_delivery_assignment_id": assignment["id"],
            },
            {
                "$set": {
                    "stage": WORKFLOW_DELIVERING,
                    "store_courier_assignment_state": WORKFLOW_DELIVERING,
                    "updated_at": now,
                },
                "$unset": _unset_fields(WORKFLOW_EXCEPTION_FIELDS),
            },
        )
        await db[EVENTS].insert_one({
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": "store_delivery_resumed",
            "assignment_id": assignment["id"],
            "driver_id": driver["id"],
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "salla_status_slug": salla_sync["slug"],
            "occurred_at": now,
            "actor_account_user_id": normalize_text(actor.get("id")),
        })
        return result

    @router.post("/deliveries/receive-sessions", status_code=201)
    async def open_receive_session(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        await ensure_store_delivery_driver_app_indexes(db)
        existing = await db[DRIVER_RECEIVE_SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "status": "open",
            },
            {"_id": 0, "user_id": 0},
            sort=[("started_at", -1)],
        )
        if existing:
            return (await driver_receive_session_views(
                db, user_id=merchant_id, driver_id=driver["id"], sessions=[existing],
            ))[0]
        now = _now()
        row = {
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "driver_id": driver["id"],
            "driver_name_snapshot": driver.get("name"),
            "status": "open",
            "accepted": [],
            "accepted_count": 0,
            "collection_count": 0,
            "collection_total": 0.0,
            "started_at": now,
            "closed_at": None,
            "started_by_account_user_id": normalize_text(actor.get("id")),
        }
        await db[DRIVER_RECEIVE_SESSIONS].insert_one(row)
        return (await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=[row],
        ))[0]

    @router.post("/deliveries/receive-sessions/{session_id}/scan")
    async def scan_receive_session(
        session_id: str,
        payload: DriverReceiveScan,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        session = await db[DRIVER_RECEIVE_SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "id": normalize_text(session_id),
                "driver_id": driver["id"],
                "status": "open",
            },
            {"_id": 0},
        )
        if not session:
            raise HTTPException(status_code=404, detail={"code": "driver_receive_session_not_found"})
        barcode = normalize_text(payload.barcode)
        assignment, rejection = await _resolve_receive_assignment(
            db, actor=actor, driver=driver, barcode=barcode)
        if rejection:
            return {**rejection, "barcode": barcode}
        if normalize_text(assignment.get("status")) == DELIVERY_STATUS_DELIVERED:
            return {"accepted": False, "code": "driver_delivery_already_delivered", "barcode": barcode}
        if normalize_text(assignment.get("status")) == DELIVERY_STATUS_OUT_FOR_DELIVERY:
            return {
                "accepted": False,
                "code": "driver_delivery_already_received",
                "barcode": barcode,
                "order_number": assignment.get("order_number"),
                "current_driver_name": assignment.get("driver_name_snapshot"),
                "current_status": assignment.get("status"),
                "assigned_at": assignment.get("assigned_at"),
                "out_for_delivery_at": assignment.get("out_for_delivery_at"),
            }
        if assignment.get("id") in {row.get("assignment_id") for row in session.get("accepted") or []}:
            return {"accepted": False, "code": "driver_delivery_already_scanned_in_session", "barcode": barcode}

        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        try:
            amount = authoritative_outstanding_amount(order)
            amount_available = True
        except StoreDeliveryRuleError:
            amount = 0.0
            amount_available = False
        updated = await _move_out_for_delivery(
            assignment=assignment,
            actor=actor,
            driver=driver,
            merchant_id=merchant_id,
        )
        accepted = {
            "assignment_id": assignment["id"],
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "barcode": barcode,
            "outstanding_amount": amount,
            "outstanding_amount_available": amount_available,
            "received_at": updated.get("out_for_delivery_at") or _now(),
        }
        update_result = await db[DRIVER_RECEIVE_SESSIONS].update_one(
            {
                "user_id": merchant_id,
                "id": session["id"],
                "driver_id": driver["id"],
                "status": "open",
            },
            {
                "$push": {"accepted": accepted},
                "$inc": {
                    "accepted_count": 1,
                    "collection_count": 1 if amount > 0 else 0,
                    "collection_total": float(amount),
                },
                "$set": {"updated_at": _now()},
            },
        )
        if update_result.modified_count != 1:
            raise HTTPException(status_code=409, detail={"code": "driver_receive_session_conflict"})
        refreshed = await db[DRIVER_RECEIVE_SESSIONS].find_one(
            {"user_id": merchant_id, "id": session["id"], "driver_id": driver["id"]},
            {"_id": 0},
        )
        session_view = await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=[refreshed] if refreshed else [],
        )
        return {"accepted": True, "delivery": updated,
                "session": session_view[0] if session_view else None}

    @router.post("/deliveries/receive-sessions/{session_id}/close")
    async def close_receive_session(session_id: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        now = _now()
        row = await db[DRIVER_RECEIVE_SESSIONS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": normalize_text(session_id),
                "driver_id": driver["id"],
                "status": "open",
            },
            {"$set": {
                "status": "closed",
                "closed_at": now,
                "closed_by_account_user_id": normalize_text(actor.get("id")),
            }},
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not row:
            raise HTTPException(status_code=404, detail={"code": "driver_receive_session_not_found"})
        return (await driver_receive_session_views(
            db, user_id=merchant_id, driver_id=driver["id"], sessions=[row],
        ))[0]

    @router.post("/deliveries/exception")
    async def report_delivery_exception(
        payload: DriverDeliveryException,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        assignment = await db[ASSIGNMENTS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "status": {"$in": [DELIVERY_STATUS_ASSIGNED, DELIVERY_STATUS_OUT_FOR_DELIVERY]},
                "$or": _barcode_match(payload.barcode),
            },
            {"_id": 0},
        )
        if not assignment:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})
        exception_code = normalize_text(payload.exception_code)
        if (normalize_text(assignment.get("cancel_approval_state"))
                or assignment.get("noncash_delivery_attempt") or assignment.get("pending_delivery_completion")):
            raise HTTPException(409, detail={"code": "driver_delivery_in_progress",
                "message": "توجد عملية إلغاء أو تسليم قيد التحقق؛ حدّث الشحنة قبل تسجيل طلب جديد."})
        if (normalize_text(assignment.get("delivery_exception_code")) ==
                DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL
                and exception_code != DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL):
            raise HTTPException(status_code=409, detail={
                "code": "driver_cancellation_pending_staff_approval",
            })
        if exception_code not in DELIVERY_EXCEPTION_CODES:
            raise HTTPException(status_code=422, detail={"code": "driver_delivery_exception_invalid"})
        note = normalize_text(payload.note)
        evidence_reference = normalize_text(payload.evidence_reference)
        evidence_row = None
        if evidence_reference:
            evidence_row = await validate_customer_conversation_reference(
                db,
                user_id=merchant_id,
                driver_id=driver["id"],
                assignment_id=assignment["id"],
                evidence_reference=evidence_reference,
            )
        now = _now()
        evidence_url = (
            f"/api/store-delivery/evidence/customer-conversation/{evidence_reference}"
            if evidence_reference else None
        )
        patch = {
            "delivery_exception_code": exception_code,
            "delivery_exception_note": note or None,
            "delivery_exception_at": now,
            "delivery_exception_by_driver_id": driver["id"],
            "delivery_exception_evidence_reference": evidence_reference or None,
            "delivery_exception_evidence_url": evidence_url,
            "updated_at": now,
        }
        result = await db[ASSIGNMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": assignment["id"],
                "driver_id": driver["id"],
                "active": True,
                "status": assignment.get("status"),
                "delivery_exception_at": assignment.get("delivery_exception_at"),
                "cancel_approval_state": {"$in": [None, ""]},
                "noncash_delivery_attempt": {"$in": [None, {}]},
                "pending_delivery_completion": {"$in": [None, False, {}]},
            },
            {"$set": patch},
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not result:
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_exception_conflict"})
        await db[ORDERS].update_one(
            {
                "user_id": merchant_id,
                "$or": [
                    {"order_id": assignment.get("order_id")},
                    {"order_number": assignment.get("order_number")},
                ],
            },
            {"$set": {
                "store_delivery_exception_code": exception_code,
                "store_delivery_exception_note": note or None,
                "store_delivery_exception_at": now,
                "store_delivery_exception_driver_id": driver["id"],
                "store_delivery_exception_evidence_reference": evidence_reference or None,
                "store_delivery_exception_evidence_url": evidence_url,
                "store_delivery_customer_service_attention_required": True,
                "store_delivery_updated_at": now,
            }},
        )
        await db[WORKFLOWS].update_one(
            {
                "user_id": merchant_id,
                "order_number": assignment.get("order_number"),
                "store_delivery_assignment_id": assignment["id"],
            },
            {"$set": {
                "store_courier_exception_code": exception_code,
                "store_courier_exception_note": note or None,
                "store_courier_exception_at": now,
                "store_courier_exception_driver_id": driver["id"],
                "store_courier_exception_evidence_reference": evidence_reference or None,
                "store_courier_exception_evidence_url": evidence_url,
                "customer_service_attention_required": True,
                "updated_at": now,
            }},
        )
        event = {
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": f"store_delivery_{exception_code}",
            "assignment_id": assignment["id"],
            "driver_id": driver["id"],
            "driver_name_snapshot": assignment.get("driver_name_snapshot") or driver.get("name"),
            "order_id": assignment.get("order_id"),
            "order_number": assignment.get("order_number"),
            "exception_code": exception_code,
            "note": note or None,
            "evidence_reference": evidence_reference or None,
            "evidence_url": evidence_url,
            "customer_service_visible": True,
            "occurred_at": now,
            "actor_account_user_id": normalize_text(actor.get("id")),
        }
        await db[EVENTS].insert_one(event)
        if evidence_row:
            await db[CUSTOMER_CONVERSATION_EVIDENCE].update_one(
                {"user_id": merchant_id, "token": evidence_reference, "status": "uploaded"},
                {"$set": {"status": "bound", "bound_at": now, "bound_event_id": event["id"]}},
            )
        event.pop("_id", None)
        event.pop("user_id", None)
        return {"ok": True, "assignment": result, "event": event}

    @router.post("/deliveries/status")
    async def update_status(payload: DriverStatusUpdate, user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        await ensure_store_delivery_driver_app_indexes(db)
        assignment = await db[ASSIGNMENTS].find_one(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "active": True,
                "$or": _barcode_match(payload.barcode),
            },
            {"_id": 0},
        )
        if not assignment:
            raise HTTPException(status_code=404, detail={"code": "driver_assignment_not_found"})

        pending_cancellation = (normalize_text(assignment.get("delivery_exception_code")) ==
            DELIVERY_EXCEPTION_CUSTOMER_REQUESTED_CANCEL)
        # A courier may confirm actual delivery after its own pending request.
        # Staff decisions already started, unknown states and proofless commands
        # remain blocked. The audited withdrawal occurs only after validation.
        if (normalize_text(assignment.get("cancel_approval_state"))
                or pending_cancellation and (payload.target_status != DELIVERY_STATUS_DELIVERED
                    or not normalize_text(payload.delivery_proof_reference)
                    or assignment.get("noncash_delivery_attempt") or assignment.get("pending_delivery_completion"))):
            raise HTTPException(status_code=409, detail={
                "code": "driver_cancellation_pending_staff_approval",
                "message": "لتأكيد التسليم بعد طلب الإلغاء، أرفق إثبات استلام العميل. إذا بدأ الموظف اعتماد الإلغاء فراجعه أولًا.",
            })
        current = normalize_text(assignment.get("status"))
        target = normalize_text(payload.target_status)
        if (current == DELIVERY_STATUS_DELIVERED and target == DELIVERY_STATUS_DELIVERED
                and payload.payment_method == "cash" and assignment.get("collection_method") == "cash"):
            from store_delivery_delivery_commit import cash_delivery_retry
            result = await cash_delivery_retry(db, owner=merchant_id, actor=actor, driver=driver, assignment=assignment,
                payment_method=payload.payment_method, actual_amount=payload.physical_cash_amount,
                confirmed=payload.physical_cash_confirmed, proof_reference=normalize_text(payload.delivery_proof_reference),
                receipt_reference=normalize_text(payload.receipt_reference), bank_account_id=normalize_text(payload.bank_account_id))
            result.pop("_cash_capture_replayed", None)
            return result
        if (current == DELIVERY_STATUS_DELIVERED and target == DELIVERY_STATUS_DELIVERED
                and payload.payment_method in {None, "cash", PAYMENT_METHOD_BANK_TRANSFER, PAYMENT_METHOD_CARD_TERMINAL}):
            from store_delivery_noncash_retry import noncash_delivery_retry
            return await noncash_delivery_retry(db, owner=merchant_id, actor=actor,
                driver=driver, assignment=assignment, payload=payload)
        if assignment.get("noncash_delivery_attempt") and target != DELIVERY_STATUS_DELIVERED:
            from store_delivery_noncash_retry import _pending
            _pending()
        if target not in DRIVER_STATUS_TRANSITIONS.get(current, frozenset()):
            raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_transition_invalid"})
        await enforce_driver_instruction_gate(db, merchant_id=merchant_id,
            actor_id=normalize_text(actor.get("id")), assignment=assignment)

        if target == DELIVERY_STATUS_DELIVERED and assignment.get("noncash_delivery_attempt"):
            # Reuse the captured amount/evidence even if a delivery webhook has
            # already changed remaining_amount after an uncertain provider IO.
            return await _finish_driver_noncash_delivery(db, merchant_id=merchant_id, actor=actor,
                driver=driver, assignment=assignment, payload=payload)

        # Delivery proof is a system-level prerequisite for every new delivered
        # transition. Validate it before any assigned -> out_for_delivery shortcut
        # or Salla status write so a missing/invalid proof cannot partially mutate
        # the operational delivery state.
        proof_reference = normalize_text(payload.delivery_proof_reference)
        proof_row = None
        if target == DELIVERY_STATUS_DELIVERED:
            if not proof_reference:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "delivery_proof_required"},
                )
            proof_row = await validate_delivery_proof_reference(
                db,
                user_id=merchant_id,
                driver_id=driver["id"],
                assignment_id=assignment["id"],
                proof_reference=proof_reference,
            )

        # Validate the distinct physical observation before any external status
        # push, including the assigned -> out_for_delivery shortcut below.
        from store_delivery_cash_evidence import validate_cash_confirmation
        physical_cash_amount = None
        if target == DELIVERY_STATUS_DELIVERED:
            cash_order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
            try:
                cash_requirements = collection_requirements(
                    outstanding_amount=authoritative_outstanding_amount(cash_order), payment_method=payload.payment_method)
            except StoreDeliveryRuleError as exc:
                raise HTTPException(status_code=422, detail={"code": str(exc)}) from exc
            physical_cash_amount = validate_cash_confirmation(
                cash_requirements, payload.physical_cash_amount, payload.physical_cash_confirmed)
        elif payload.physical_cash_amount is not None or payload.physical_cash_confirmed:
            raise HTTPException(status_code=422, detail={"code": "driver_physical_cash_not_applicable"})

        conversation_reference = normalize_text(payload.conversation_evidence_reference)
        conversation_row = None
        if conversation_reference:
            conversation_row = await validate_customer_conversation_reference(
                db,
                user_id=merchant_id,
                driver_id=driver["id"],
                assignment_id=assignment["id"],
                evidence_reference=conversation_reference,
            )

        if pending_cancellation:
            # Validate the complete installed-client command before withdrawing
            # the refusal. These resource/evidence checks also run unchanged in
            # the normal delivery path below and at transactional capture.
            if cash_requirements["receipt_required"]:
                if not normalize_text(payload.receipt_reference):
                    raise HTTPException(422, detail={"code": "collection_receipt_required"})
                await validate_receipt_reference(db, user_id=merchant_id, driver_id=driver["id"],
                    assignment_id=assignment["id"], receipt_reference=payload.receipt_reference)
            if cash_requirements["bank_account_required"]:
                if not normalize_text(payload.bank_account_id):
                    raise HTTPException(422, detail={"code": "business_bank_account_required"})
                if not await find_collection_bank(db, merchant_id, normalize_text(payload.bank_account_id)):
                    raise HTTPException(422, detail={"code": "business_bank_account_invalid"})
            from store_delivery_cancel_withdrawal import withdraw_for_delivery, assert_delivery_may_proceed
            await withdraw_for_delivery(db, owner=merchant_id, assignment=assignment, driver=driver,
                actor=actor, proof_reference=proof_reference)
            assignment = await db[ASSIGNMENTS].find_one({"user_id": merchant_id, "id": assignment["id"],
                "driver_id": driver["id"], "active": True}, {"_id": 0})
            if not assignment:
                raise HTTPException(409, detail={"code": "driver_delivery_status_conflict"})
            assert_delivery_may_proceed(assignment)

        async def _bind_status_conversation(result: dict[str, Any]) -> dict[str, Any]:
            if not conversation_reference or not conversation_row:
                return result
            occurred_at = _now()
            evidence_url = f"/api/store-delivery/evidence/customer-conversation/{conversation_reference}"
            await db[ASSIGNMENTS].update_one(
                {
                    "user_id": merchant_id,
                    "id": assignment["id"],
                    "driver_id": driver["id"],
                    "active": True,
                },
                {"$set": {
                    "delivery_status_evidence_reference": conversation_reference,
                    "delivery_status_evidence_url": evidence_url,
                    "delivery_status_evidence_at": occurred_at,
                }},
            )
            await db[ORDERS].update_one(
                {
                    "user_id": merchant_id,
                    "$or": [
                        {"order_id": assignment.get("order_id")},
                        {"order_number": assignment.get("order_number")},
                    ],
                },
                {"$set": {
                    "store_delivery_status_evidence_reference": conversation_reference,
                    "store_delivery_status_evidence_url": evidence_url,
                    "store_delivery_status_evidence_at": occurred_at,
                }},
            )
            event = {
                "id": str(uuid.uuid4()),
                "user_id": merchant_id,
                "event_type": "store_delivery_status_evidence",
                "assignment_id": assignment["id"],
                "driver_id": driver["id"],
                "order_id": assignment.get("order_id"),
                "order_number": assignment.get("order_number"),
                "target_status": target,
                "evidence_reference": conversation_reference,
                "evidence_url": evidence_url,
                "occurred_at": occurred_at,
                "actor_account_user_id": normalize_text(actor.get("id")),
            }
            await db[EVENTS].insert_one(event)
            await db[CUSTOMER_CONVERSATION_EVIDENCE].update_one(
                {"user_id": merchant_id, "token": conversation_reference, "status": "uploaded"},
                {"$set": {
                    "status": "bound",
                    "bound_at": occurred_at,
                    "bound_event_id": event["id"],
                }},
            )
            enriched = dict(result)
            enriched["delivery_status_evidence_reference"] = conversation_reference
            enriched["delivery_status_evidence_url"] = evidence_url
            return enriched

        if target == DELIVERY_STATUS_OUT_FOR_DELIVERY:
            if current == DELIVERY_STATUS_ASSIGNED:
                updated = await _move_out_for_delivery(
                    assignment=assignment,
                    actor=actor,
                    driver=driver,
                    merchant_id=merchant_id,
                )
            else:
                updated = await _resume_out_for_delivery(
                    assignment=assignment,
                    actor=actor,
                    driver=driver,
                    merchant_id=merchant_id,
                )
            return await _bind_status_conversation(updated)

        if (target == DELIVERY_STATUS_DELIVERED and current == DELIVERY_STATUS_ASSIGNED
                and physical_cash_amount is not None):
            await _move_out_for_delivery(
                assignment=assignment,
                actor=actor,
                driver=driver,
                merchant_id=merchant_id,
            )
            assignment = await db[ASSIGNMENTS].find_one(
                {
                    "user_id": merchant_id,
                    "id": assignment["id"],
                    "driver_id": driver["id"],
                    "active": True,
                },
                {"_id": 0},
            )
            if not assignment:
                raise HTTPException(status_code=409, detail={"code": "driver_delivery_status_conflict"})
            from store_delivery_cancel_withdrawal import assert_delivery_may_proceed
            assert_delivery_may_proceed(assignment)
            current = DELIVERY_STATUS_OUT_FOR_DELIVERY

        now = _now()
        now = _now()
        order = await canonical_order_for_assignment(db, user_id=merchant_id, assignment=assignment)
        try:
            outstanding_amount = authoritative_outstanding_amount(order)
            requirements = collection_requirements(
                outstanding_amount=outstanding_amount,
                payment_method=payload.payment_method,
            )
        except StoreDeliveryRuleError as exc:
            raise HTTPException(status_code=422, detail={"code": str(exc)}) from exc

        receipt_row = None
        if requirements["receipt_required"]:
            if not normalize_text(payload.receipt_reference):
                raise HTTPException(status_code=422, detail={"code": "collection_receipt_required"})
            receipt_row = await validate_receipt_reference(
                db,
                user_id=merchant_id,
                driver_id=driver["id"],
                assignment_id=assignment["id"],
                receipt_reference=payload.receipt_reference,
            )
        if requirements["bank_account_required"] and not normalize_text(payload.bank_account_id):
            raise HTTPException(status_code=422, detail={"code": "business_bank_account_required"})
        if requirements["bank_account_required"]:
            bank = await find_collection_bank(db, merchant_id, normalize_text(payload.bank_account_id))
            if not bank:
                raise HTTPException(status_code=422, detail={"code": "business_bank_account_invalid"})
        else:
            bank = None

        earning = driver_earning(assignment=assignment, delivered=True)
        earning_row = {
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "assignment_id": assignment["id"],
            "order_id": assignment["order_id"],
            "order_number": assignment.get("order_number"),
            "driver_id": driver["id"],
            "driver_name_snapshot": assignment.get("driver_name_snapshot"),
            "amount": earning,
            "status": "due",
            "accounting_status": "operational_only",
            "financial_handoff_status": "pending_mz2_driver_balance_link",
            "financial_source": "store_delivery_operational",
            "earned_at": now,
        }
        collection_row = {
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "assignment_id": assignment["id"],
            "order_id": assignment["order_id"],
            "order_number": assignment.get("order_number"),
            "driver_id": driver["id"],
            "amount": requirements["amount"],
            "amount_source": "unified_orders.remaining_amount",
            "payment_method": requirements["payment_method"],
            "cod_custody_amount": requirements["cod_custody_amount"],
            "receipt_reference": normalize_text(payload.receipt_reference),
            "receipt_url": (receipt_row or {}).get("token") and f"/api/store-delivery/evidence/receipt/{receipt_row['token']}",
            "delivery_proof_reference": proof_reference or None,
            "delivery_proof_url": (
                f"/api/store-delivery/evidence/delivery-proof/{proof_reference}"
                if proof_reference
                else None
            ),
            "bank_account_id": normalize_text(payload.bank_account_id),
            "bank_name_snapshot": (bank or {}).get("name") or (bank or {}).get("provider"),
            "review_status": requirements["review_status"],
            "accounting_status": "operational_only",
            "financial_handoff_status": "pending_mz2_driver_balance_link",
            "financial_source": "store_delivery_operational",
            "collected_at": now,
        }
        if bank is not None:
            collection_row.update(collection_bank_snapshot(bank))
        if physical_cash_amount is None:
            return await _finish_driver_noncash_delivery(db, merchant_id=merchant_id, actor=actor,
                driver=driver, assignment=assignment, payload=payload, collection=collection_row, earning=earning_row)

        salla_sync = await _push_salla_delivery_status(
            db,
            user_id=merchant_id,
            assignment=assignment,
            order=order,
            slug="delivered",
        )

        if physical_cash_amount is not None:
            from store_delivery_delivery_commit import commit_cash_delivery
            delivered_result = await commit_cash_delivery(db, owner=merchant_id, actor=actor, driver=driver,
                assignment=assignment, collection=collection_row, earning=earning_row,
                actual_amount=physical_cash_amount, confirmed_at=now, salla_slug=salla_sync["slug"])
            if delivered_result.pop("_cash_capture_replayed", False):
                return delivered_result
            # Same original gated recognition, only after the operational commit.
            # The observer consumes expected COD, never the physical observation.
            try:
                from accounting_shipping_native_observer import observe_driver_delivery
                await observe_driver_delivery(db, owner=merchant_id, assignment_id=assignment["id"])
            except Exception:
                import logging
                logging.getLogger(__name__).exception("MZ2 driver responsibility observation failed after delivery")
            return await _bind_status_conversation(delivered_result)
    @router.get("/settlements/pending")
    async def pending_settlements(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        items = await db[DRIVER_SETTLEMENTS].find(
            {
                "user_id": merchant_id,
                "driver_id": driver["id"],
                "status": "pending_driver_confirmation",
            },
            {"_id": 0, "user_id": 0},
        ).sort("created_at", 1).to_list(length=500)
        return {"items": items, "total": len(items)}

    @router.post("/settlements/{settlement_id}/decision")
    async def decide_settlement(
        settlement_id: str,
        payload: DriverSettlementDecision,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        reason = normalize_text(payload.reason)
        if payload.decision == "rejected" and not reason:
            raise HTTPException(
                status_code=422,
                detail={"code": "driver_settlement_rejection_reason_required"},
            )
        now = _now()
        final_status = "posted" if payload.decision == "approved" else "rejected"
        if payload.decision == "approved":
            from store_delivery_settlement_routes import _operational_context
            context = await _operational_context(db, merchant_id)
            if context is not None:
                from operational_balance_service import active_gate
                from operational_driver_settlement_bridge import capture_accounts, cash_source, pending
                from store_delivery_domain import money
                await active_gate(db, merchant_id, context)
                original = await db[DRIVER_SETTLEMENTS].find_one({"user_id": merchant_id,
                    "id": normalize_text(settlement_id), "driver_id": driver["id"], "status": "pending_driver_confirmation"})
                if original is not None:
                    valid = pending(original, merchant_id, context["started_at"], now)
                    if money(original.get("amount")) > 0:
                        source = cash_source(original)
                        allowed = await capture_accounts(db, merchant_id, [original], context)
                        valid = valid and source is not None and (source["kind"], source["id"]) in allowed
                    if not valid:
                        raise HTTPException(409, detail={"code": "operational_driver_settlement_source_review_required",
                            "message": "تحتاج التسوية مطابقة البنك أو الصندوق التشغيلي قبل اعتمادها"})
        patch: dict[str, Any] = {
            "status": final_status,
            "driver_decision": payload.decision,
            "driver_decision_at": now,
            "driver_decision_by": driver["id"],
            "driver_decision_by_account_user_id": normalize_text(actor.get("id")),
            "driver_rejection_reason": reason if payload.decision == "rejected" else None,
            "updated_at": now,
        }
        if payload.decision == "approved":
            patch["posted_at"] = now
        else:
            patch["rejected_at"] = now
        updated = await db[DRIVER_SETTLEMENTS].find_one_and_update(
            {
                "user_id": merchant_id,
                "id": normalize_text(settlement_id),
                "driver_id": driver["id"],
                "status": "pending_driver_confirmation",
            },
            {"$set": patch},
            return_document=True,
            projection={"_id": 0, "user_id": 0},
        )
        if not updated:
            existing = await db[DRIVER_SETTLEMENTS].find_one(
                {
                    "user_id": merchant_id,
                    "id": normalize_text(settlement_id),
                    "driver_id": driver["id"],
                },
                {"_id": 0, "status": 1},
            )
            if not existing:
                raise HTTPException(
                    status_code=404,
                    detail={"code": "driver_settlement_not_found"},
                )
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "driver_settlement_already_final",
                    "status": existing.get("status"),
                },
            )
        await db[EVENTS].insert_one({
            "id": str(uuid.uuid4()),
            "user_id": merchant_id,
            "event_type": (
                "store_delivery_settlement_posted"
                if payload.decision == "approved"
                else "store_delivery_settlement_rejected"
            ),
            "driver_id": driver["id"],
            "settlement_id": updated.get("id"),
            "settlement_type": updated.get("settlement_type"),
            "amount": updated.get("amount"),
            "decision": payload.decision,
            "reason": reason or None,
            "actor_account_user_id": normalize_text(actor.get("id")),
            "occurred_at": now,
            "accounting_status": "operational_only",
            "ledger_txn_group_id": None,
        })
        return {"ok": True, "settlement": updated}

    @router.get("/payment-reviews")
    async def driver_payment_reviews(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        items = await db[DRIVER_PAYMENT_REVIEWS].find(
            {"user_id": merchant_id, "driver_id": driver["id"]},
            {"_id": 0, "user_id": 0},
        ).sort("submitted_at", -1).to_list(length=250)
        for row in items:
            # Production accounting keeps the durable review state as "pending".
            # The driver app exposes the clearer UI contract without rewriting
            # the accounting-owned source state.
            if row.get("status") == "pending":
                row["status"] = "pending_accountant_review"
        return {"items": items, "total": len(items)}

    @router.get("/accounts/physical-cash")
    async def physical_cash(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        from store_delivery_cash_evidence import read_custody
        return await read_custody(db, _merchant_id(driver), driver["id"])

    @router.get("/accounts/summary")
    async def accounts_summary(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_store_driver(user)
        driver = await _driver_for_user(db, actor)
        merchant_id = _merchant_id(driver)
        assignments = await db[ASSIGNMENTS].find(
            {"user_id": merchant_id, "driver_id": driver["id"], "active": True},
            {"_id": 0, "status": 1, "order_id": 1, "order_number": 1},
        ).to_list(length=5000)
        assignments = await _enrich_assignments_with_order_state(db, merchant_id, assignments)
        collections = await db[DRIVER_COLLECTIONS].find(
            {"user_id": merchant_id, "driver_id": driver["id"]},
            {"_id": 0, "amount": 1, "payment_method": 1, "review_status": 1},
        ).to_list(length=5000)
        # Staff and driver screens share the canonical operational account.
        # Local import avoids the route modules' existing constants dependency.
        from store_delivery_settlement_routes import _totals
        totals = await _totals(db, merchant_id, driver["id"])
        counts = {state: sum(1 for row in assignments if row.get("status") == state)
                  for state in (DELIVERY_STATUS_ASSIGNED, DELIVERY_STATUS_OUT_FOR_DELIVERY, DELIVERY_STATUS_DELIVERED)}
        if "operational_delivered_count" in totals:
            counts[DELIVERY_STATUS_DELIVERED] = totals["operational_delivered_count"]
        def collected(method, *, pending=False):
            return round(sum(float(row.get("amount") or 0) for row in collections
                if row.get("payment_method") == method
                and (not pending or row.get("review_status") in {"pending", "pending_accountant_review"})), 2)
        return {
            "driver_id": driver["id"], **totals, "delivery_counts": counts,
            "earnings_total": totals["delivery_earnings_total"],
            "earnings_paid": totals["delivery_earnings_paid"],
            "earnings_due": totals["delivery_earnings_due"],
            "cash_collected": collected("cash"),
            "card_collected": collected(PAYMENT_METHOD_CARD_TERMINAL),
            "bank_transfer_collected": collected(PAYMENT_METHOD_BANK_TRANSFER),
            "card_pending_review": collected(PAYMENT_METHOD_CARD_TERMINAL, pending=True),
            "bank_transfer_pending_review": collected(PAYMENT_METHOD_BANK_TRANSFER, pending=True),
        }

    from store_delivery_cancel_withdrawal import attach_driver_withdrawal_route
    attach_driver_withdrawal_route(router, db, current_user, require_driver=_require_store_driver,
        driver_for_user=_driver_for_user, merchant_id=_merchant_id)
    return router


__all__ = [
    "make_store_delivery_driver_app_router",
    "ensure_store_delivery_driver_app_indexes",
    "DRIVER_EARNINGS",
    "DRIVER_COLLECTIONS",
    "DRIVER_PAYMENT_REVIEWS",
]

