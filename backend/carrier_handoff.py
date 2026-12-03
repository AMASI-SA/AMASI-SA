"""Barcode-governed custody between Mezan labeling and external carriers."""

from __future__ import annotations

import uuid
import hashlib
from datetime import datetime, timezone
from typing import Any

from order_tracking_notes import enforce_stage_instructions
from assembly_status_policy import status_values

WORKFLOWS = "order_review_workflows"
EVENTS = "mezan_fulfillment_events_v2"

DELIVERING_STATUS_SLUGS = {
    "delivering",
    "in_delivery",
    "in_transit",
    "out_for_delivery",
}
DELIVERED_STATUS_SLUGS = {"delivered"}


class CarrierHandoffError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 409,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.details = details or {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_shipping_barcode(value: Any) -> str:
    """Normalize camera/scanner output without accepting a partial AWB."""
    return "".join(
        character for character in _text(value).upper() if character.isalnum()
    )


def handoff_tracking_barcode(workflow: dict[str, Any], source: dict[str, Any] | None = None) -> str:
    """Use the issued tracking identity, not the employee's optional print ACK.

    Old, already-confirmed rows may lack the newer assembly/label-ready fields;
    keep their existing exact barcode proof. Never infer a barcode from an order
    number, or turn an unconfirmed scan into a print confirmation.
    """
    tracking = normalize_shipping_barcode(workflow.get("carrier_tracking_number"))
    saved = normalize_shipping_barcode(workflow.get("carrier_label_barcode"))
    current = normalize_shipping_barcode(((source or {}).get("salla_shipping_current") or {}).get("tracking_number"))
    if saved and tracking and saved != tracking:
        return ""
    expected = tracking or saved
    if not expected or (current and current != expected):
        return ""
    if tracking and workflow.get("assembly_status") == "completed" and workflow.get("carrier_label_ready") is True:
        return tracking
    if workflow.get("carrier_label_print_confirmed") is True and saved == expected:
        return expected
    return ""


def _tracking_variants(scanned, barcode):
    """Indexable exact identities; keep leading zeroes, never partial matches."""
    raw = _text(scanned)
    variants = list(dict.fromkeys([raw, raw.upper(), raw.lower(), barcode, barcode.lower()]))
    if barcode.isascii() and barcode.isdecimal() and len(barcode) <= 18 and str(int(barcode)) == barcode:
        variants.append(int(barcode))
    return variants


def workflow_stage_for_salla_status(
    status_slug: Any,
    status_name: Any = None,
) -> str | None:
    slug = _text(status_slug).casefold().replace("-", "_").replace(" ", "_")
    name = _text(status_name).casefold()
    if slug in DELIVERED_STATUS_SLUGS or name == "تم التوصيل":
        return "delivered"
    if slug in DELIVERING_STATUS_SLUGS or name == "جاري التوصيل":
        return "delivering"
    return None


def carrier_handoff_custody_is_visible(
    *,
    workflow_stage: Any,
    handoff_state: Any,
    order_status_slug: Any,
    order_status_name: Any = None,
) -> bool:
    """Keep only shipments that are still physically with the handoff employee.

    The workflow transition and the canonical order refresh are persisted in
    separate collections.  During the short window between those writes, the
    workflow can still say ``completed`` while the current Salla order status
    already says delivering/delivered.  The employee must never keep seeing
    that stale custody card.
    """
    if _text(workflow_stage).casefold() != "completed":
        return False
    if _text(handoff_state).casefold() != "with_handoff_employee":
        return False
    return (status_values(order_status_slug) | status_values(order_status_name)) == {"completed"}


def _snapshot(workflow: dict[str, Any]) -> dict[str, Any]:
    return {
        "order_number": workflow.get("order_number"),
        "stage": workflow.get("stage"),
        "carrier_label_type": workflow.get("carrier_label_type"),
        "carrier_label_print_confirmed": bool(
            workflow.get("carrier_label_print_confirmed")
        ),
        "carrier_label_print_confirmed_at": workflow.get(
            "carrier_label_print_confirmed_at"
        ),
        "carrier_label_print_confirmed_by": workflow.get(
            "carrier_label_print_confirmed_by"
        ),
        "carrier_label_print_confirmed_by_name": workflow.get(
            "carrier_label_print_confirmed_by_name"
        ),
        "carrier_handoff_state": workflow.get("carrier_handoff_state"),
        "carrier_handoff_employee_id": workflow.get("carrier_handoff_employee_id"),
        "carrier_handoff_employee_name": workflow.get("carrier_handoff_employee_name"),
        "carrier_handoff_scanned_at": workflow.get("carrier_handoff_scanned_at"),
        "carrier_handoff_custody_active": bool(
            workflow.get("carrier_handoff_custody_active")
        ),
        "carrier_tracking_number": workflow.get("carrier_tracking_number"),
        "carrier_name": workflow.get("carrier_name"),
    }


async def confirm_carrier_label_print(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    scanned_barcode: str,
    actor_id: str,
    actor_name: str,
) -> dict[str, Any]:
    normalized_order = _text(order_number)
    barcode = normalize_shipping_barcode(scanned_barcode)
    if not barcode:
        raise CarrierHandoffError(
            "carrier_label_barcode_required",
            "صوّر باركود بوليصة الشحن أولًا.",
        )
    workflow = await db[WORKFLOWS].find_one(
        {
            "user_id": user_id,
            "order_number": normalized_order,
            "stage": "completed",
            "assembly_status": "completed",
        },
        {"_id": 0},
    )
    if not workflow:
        raise CarrierHandoffError(
            "completed_order_not_found",
            "الطلب غير موجود في مرحلة تم التنفيذ.",
            status_code=404,
        )
    is_store_courier = (
        _text(workflow.get("carrier_label_type")) == "store_courier"
    )
    if not workflow.get("carrier_label_ready"):
        raise CarrierHandoffError(
            "carrier_label_not_ready",
            (
                "جهّز بوليصة مندوب المتجر قبل تأكيد الطباعة."
                if is_store_courier
                else "انتظر حتى تصبح بوليصة شركة الشحن جاهزة."
            ),
        )
    expected = (
        normalize_shipping_barcode(normalized_order)
        if is_store_courier
        else normalize_shipping_barcode(workflow.get("carrier_tracking_number"))
    )
    if not expected and not is_store_courier:
        raise CarrierHandoffError(
            "carrier_tracking_number_missing",
            "رقم تتبع البوليصة غير محفوظ؛ أعد التحقق من سلة.",
        )
    if barcode != expected:
        if is_store_courier:
            raise CarrierHandoffError(
                "store_courier_label_barcode_mismatch",
                (
                    f"هذه البوليصة تخص الطلب رقم {barcode} ولا تخص الطلب "
                    f"رقم {normalized_order}."
                ),
                details={
                    "expected_order_number": normalized_order,
                    "scanned_order_number": barcode,
                },
            )
        raise CarrierHandoffError(
            "carrier_label_barcode_mismatch",
            "هذه ليست بوليصة الشحن الخاصة بهذا الطلب.",
        )
    if not is_store_courier and workflow.get("carrier_handoff_employee_id"):
        raise CarrierHandoffError(
            "carrier_shipment_already_received",
            "استلم موظف تسليم الشحن هذه الشحنة مسبقًا.",
            details={
                "employee_name": workflow.get("carrier_handoff_employee_name"),
                "scanned_at": workflow.get("carrier_handoff_scanned_at"),
            },
        )
    await enforce_stage_instructions(
        db,
        user_id=user_id,
        order_number=normalized_order,
        stage=("assembly_labeling" if is_store_courier else "carrier_handoff"),
        actor_id=actor_id,
        order_wide=True,
    )
    if workflow.get("carrier_label_print_confirmed"):
        return {"ok": True, "already_confirmed": True, **_snapshot(workflow)}

    now = _now()
    waiting_state = (
        "awaiting_store_courier_assignment"
        if is_store_courier
        else "awaiting_carrier_handoff"
    )
    workflow_patch: dict[str, Any] = {
        "carrier_label_print_confirmed": True,
        "carrier_label_print_confirmed_at": now,
        "carrier_label_print_confirmed_by": actor_id,
        "carrier_label_print_confirmed_by_name": actor_name,
        "carrier_label_barcode": barcode,
        "carrier_handoff_state": waiting_state,
        "completed_operational_status": "label_printed",
        "updated_at": now,
    }
    if is_store_courier:
        workflow_patch["store_courier_assignment_state"] = "awaiting_assignment"
    result = await db[WORKFLOWS].update_one(
        {
            "user_id": user_id,
            "order_number": normalized_order,
            "stage": "completed",
            # An external handoff can now occur before print confirmation.
            # A late labeling ACK must never move a received shipment back.
            **({"carrier_handoff_employee_id": {"$in": [None, ""]},
                "carrier_tracking_number": workflow.get("carrier_tracking_number")} if not is_store_courier else {}),
            "$or": [
                {"carrier_label_print_confirmed": {"$exists": False}},
                {"carrier_label_print_confirmed": False},
            ],
        },
        {"$set": workflow_patch},
    )
    if not result.modified_count:
        raise CarrierHandoffError(
            "carrier_label_print_conflict_refresh_required",
            "تغيّرت حالة الطلب؛ حدّث الصفحة ثم حاول مرة أخرى.",
        )
    await db[EVENTS].insert_one(
        {
            "id": uuid.uuid4().hex,
            "user_id": user_id,
            "order_number": normalized_order,
            "event_type": "carrier_label_print_confirmed",
            "tracking_number": workflow.get("carrier_tracking_number"),
            "carrier_label_type": workflow.get("carrier_label_type"),
            "scanned_barcode": barcode,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "occurred_at": now,
        }
    )
    updated = {
        **workflow,
        "carrier_label_print_confirmed": True,
        "carrier_label_print_confirmed_at": now,
        "carrier_label_print_confirmed_by": actor_id,
        "carrier_label_print_confirmed_by_name": actor_name,
        "carrier_label_barcode": barcode,
        "carrier_handoff_state": waiting_state,
    }
    if is_store_courier:
        updated["store_courier_assignment_state"] = "awaiting_assignment"
    return {"ok": True, "already_confirmed": False, **_snapshot(updated)}


async def receive_carrier_shipment(
    db: Any,
    *,
    user_id: str,
    scanned_barcode: str,
    actor_id: str,
    actor_name: str,
    receipt_context: dict[str, str] | None = None,
    require_current_status: bool = False,
) -> dict[str, Any]:
    """Claim once; a native acknowledgement is saved in the same workflow CAS.

    HTTP callers run this existing writer under operational_owner so source
    synchronization, custody and the audit event share the same owner fence.
    Replay reads the saved acknowledgement, including after a status release.
    """
    from mobile_carrier_handoff import RECEIPT, public_receipt

    def rejected(code, message, *, status_code=409, details=None):
        return CarrierHandoffError(code, message, status_code=status_code,
            details={**(details or {}), "not_applied": True})

    barcode = normalize_shipping_barcode(scanned_barcode)
    if not barcode:
        raise rejected(
            "carrier_label_barcode_required",
            "صوّر باركود بوليصة الشحن أولًا.",
        )
    barcode_hash = hashlib.sha256(barcode.encode()).hexdigest()
    if receipt_context:
        previous = await db[WORKFLOWS].find_one({"user_id": user_id,
            "carrier_handoff_employee_id": actor_id, RECEIPT + ".request_id": receipt_context["request_id"]},
            {"_id": 0, RECEIPT: 1, "order_number": 1})
        if previous:
            receipt = previous.get(RECEIPT) or {}
            if (any(receipt.get(key) != value for key, value in receipt_context.items())
                    or receipt.get("employee_id") != actor_id or receipt.get("barcode_hash") != barcode_hash):
                raise rejected("carrier_handoff_request_conflict", "استُخدم معرّف المحاولة لشحنة أو جلسة مختلفة.")
            return {"ok": True, "order_number": receipt["order_number"], "idempotent": True,
                "outcome": "replayed", "receipt": public_receipt(receipt)}
    # Search the original printed-label identity AND the saved issued AWB.
    # Both queries are tenant-scoped and indexed; two matches are ambiguous,
    # not permission to arbitrarily claim the first order.
    variants = _tracking_variants(scanned_barcode, barcode)
    candidates = await db[WORKFLOWS].find(
        {"user_id": user_id, "$or": [
            {"carrier_label_barcode": barcode},
            {"carrier_tracking_number": {"$in": variants}},
            {"carrier_tracking_barcode": barcode},
        ]}, {"_id": 0},
    ).to_list(length=2)
    if not candidates:
        raise rejected("carrier_label_barcode_mismatch",
            "لم نجد شحنة مطابقة لرقم التتبع المصوّر.", status_code=404)
    if len(candidates) != 1:
        raise rejected("carrier_handoff_barcode_ambiguous",
            "رقم التتبع مرتبط بأكثر من طلب؛ راجع البوليصة قبل الاستلام.")
    workflow = candidates[0]
    if _text(workflow.get("carrier_label_type")) == "store_courier":
        raise rejected(
            "store_courier_separate_flow",
            "طلبات مندوب المتجر لا تدخل حساب تسليم شركات الشحن.",
        )
    if workflow.get("carrier_handoff_employee_id"):
        raise rejected(
            "carrier_shipment_already_received",
            "أُضيفت هذه الشحنة مسبقًا إلى حساب موظف تسليم الشحن.",
            details={
                "employee_name": workflow.get("carrier_handoff_employee_name"),
                "scanned_at": workflow.get("carrier_handoff_scanned_at"),
            },
        )
    if _text(workflow.get("stage")) != "completed":
        raise rejected(
            "carrier_shipment_no_longer_waiting",
            "هذه الشحنة لم تعد بانتظار التسليم لشركة الشحن.",
        )
    carrier = None
    source = None
    if require_current_status or receipt_context:
        from assembly_status_policy import canonical_status
        from mobile_carrier_handoff import LIST_PROJECTION, source_identity, external_carrier
        source = await db["unified_orders"].find_one(
            {"user_id": user_id, "order_number": workflow.get("order_number")}, LIST_PROJECTION)
        if not source or not source_identity(source, user_id) or canonical_status(source) != "completed":
            raise rejected("carrier_shipment_current_status_not_completed", "حالة الطلب الحالية ليست «تم التنفيذ»؛ لم تُستلم الشحنة.")
        carrier = external_carrier(source, workflow)
        if not carrier:
            raise rejected("store_courier_separate_flow", "هذه الشحنة ليست لشركة شحن خارجية؛ لم تُستلم الشحنة.")
    if handoff_tracking_barcode(workflow, source) != barcode:
        raise rejected("carrier_handoff_tracking_unverified",
            "تعذّر مطابقة رقم التتبع مع بوليصة الشحنة الحالية؛ راجع البوليصة.")
    if workflow.get("customer_service_hold_active"):
        raise rejected("carrier_shipment_no_longer_waiting", "الشحنة موقوفة؛ راجع تعليمات خدمة العملاء.")
    try:
        await enforce_stage_instructions(
            db, user_id=user_id, order_number=_text(workflow.get("order_number")),
            stage="carrier_handoff", actor_id=actor_id, order_wide=True,
        )
    except Exception as exc:
        from fastapi import HTTPException
        if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
            raise HTTPException(exc.status_code, detail={**exc.detail, "not_applied": True}) from exc
        raise

    now = _now()
    receipt = None
    if receipt_context:
        receipt = {**receipt_context, "receipt_id": str(uuid.uuid4()), "employee_id": actor_id,
            "order_number": workflow["order_number"], "carrier_key": carrier[0], "carrier_name": carrier[1],
            "received_at": now, "barcode_hash": barcode_hash}
    result = await db[WORKFLOWS].update_one(
        {
            "user_id": user_id,
            "order_number": workflow.get("order_number"),
            "stage": "completed",
            # Preserve the exact observed AWB/label/readiness, not a positive
            # print-confirmation prerequisite. The same document CAS claims
            # custody once even if print confirmation is concurrent.
            **{field: workflow.get(field) for field in (
                "carrier_tracking_number", "carrier_tracking_barcode", "carrier_label_barcode",
                "carrier_label_type", "carrier_label_ready", "assembly_status",
                "shipping_status_epoch", "customer_service_hold_active",
                "store_delivery_assignment_id", "store_courier_assignee_id",
            )},
            "$or": [
                {"carrier_handoff_employee_id": {"$exists": False}},
                {"carrier_handoff_employee_id": None},
                {"carrier_handoff_employee_id": ""},
            ],
        },
        {
            "$set": {
                "carrier_handoff_state": "with_handoff_employee",
                "carrier_handoff_employee_id": actor_id,
                "carrier_handoff_employee_name": actor_name,
                "carrier_handoff_scanned_at": now,
                "carrier_handoff_custody_active": True,
                "carrier_label_barcode": barcode,
                "updated_at": now,
                **({RECEIPT: receipt} if receipt else {}),
            }
        },
    )
    if not result.modified_count:
        # A guarded update which matched no document applied no receipt. A DB
        # exception is deliberately not translated into this definitive result.
        raise rejected(
            "carrier_shipment_receive_conflict",
            "استلم موظف آخر الشحنة في اللحظة نفسها؛ حدّث الصفحة.",
        )
    await db[EVENTS].insert_one(
        {
            "id": uuid.uuid4().hex,
            "user_id": user_id,
            "order_number": workflow.get("order_number"),
            "event_type": "carrier_shipment_received_by_handoff_employee",
            "tracking_number": workflow.get("carrier_tracking_number"),
            "actor_id": actor_id,
            "actor_name": actor_name,
            "occurred_at": now,
        }
    )
    updated = {
        **workflow,
        "carrier_handoff_state": "with_handoff_employee",
        "carrier_handoff_employee_id": actor_id,
        "carrier_handoff_employee_name": actor_name,
        "carrier_handoff_scanned_at": now,
        "carrier_handoff_custody_active": True,
    }
    return {"ok": True, **_snapshot(updated), **({"idempotent": False, "outcome": "received",
        "receipt": public_receipt(receipt)} if receipt else {})}


async def advance_carrier_handoff_from_salla_status(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    status_slug: Any,
    status_name: Any = None,
    source: str = "salla_status_sync",
) -> dict[str, Any]:
    stage = workflow_stage_for_salla_status(status_slug, status_name)
    if not stage:
        return {"advanced": False, "reason": "status_not_delivery_stage"}
    now = _now()
    patch: dict[str, Any] = {
        "stage": stage,
        "salla_order_status": _text(status_slug) or _text(status_name),
        "salla_order_status_name": _text(status_name) or None,
        "carrier_handoff_released_at": now,
        "carrier_handoff_release_source": _text(source) or "salla_status_sync",
        "carrier_handoff_state": (
            "carrier_in_delivery" if stage == "delivering" else "delivered"
        ),
        "carrier_handoff_custody_active": False,
        "updated_at": now,
    }
    if stage == "delivering":
        patch["delivering_at"] = now
    else:
        patch["delivered_at"] = now
    result = await db[WORKFLOWS].update_one(
        {
            "user_id": user_id,
            "order_number": _text(order_number),
            "stage": {"$in": ["completed", "delivering"]},
            # Custody/state is the proof of handoff, even when the labeler
            # never acknowledged printing. Store-courier states remain separate.
            "carrier_handoff_state": {
                "$in": [
                    "awaiting_carrier_handoff",
                    "with_handoff_employee",
                    "carrier_in_delivery",
                ]
            },
        },
        {"$set": patch},
    )
    if not result.modified_count:
        return {"advanced": False, "reason": "workflow_not_waiting"}
    await db[EVENTS].insert_one(
        {
            "id": uuid.uuid4().hex,
            "user_id": user_id,
            "order_number": _text(order_number),
            "event_type": f"carrier_status_{stage}",
            "salla_status_slug": _text(status_slug) or None,
            "salla_status_name": _text(status_name) or None,
            "occurred_at": now,
        }
    )
    return {"advanced": True, "stage": stage}


__all__ = [
    "CarrierHandoffError",
    "advance_carrier_handoff_from_salla_status",
    "carrier_handoff_custody_is_visible",
    "confirm_carrier_label_print",
    "normalize_shipping_barcode",
    "receive_carrier_shipment",
    "workflow_stage_for_salla_status",
]
