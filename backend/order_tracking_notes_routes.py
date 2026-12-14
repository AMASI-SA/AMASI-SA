"""Unified customer-service order tracking and cross-stage instructions."""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from bson.binary import Binary
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from alerts_routes import _fp, _upsert_alert
from operational_instruction_notifications import (NOTIFICATIONS, TASKS, recipients,
    emit_instruction_notification, notification_feed, ensure_instruction_tasks, scoped_instruction, instruction_inbox)
from operational_instruction_conversations import ConversationRead, ConversationMessage
from carrier_handoff import EVENTS as CARRIER_EVENTS
from fulfillment_experiment_routes import (
    ACTIVE_PIECE_STATUSES,
    FULFILLMENT_HOLDS,
    STOP_TYPE_LABELS,
    _can_manage_stops,
    hold_piece_patch,
    release_piece_update,
)
from fulfillment_v2_routes import _actor_context
from order_revision_contracts import ContractRunnerError
from order_revision_eligibility import (READY_STATES, read_preparation, item_revision_decision,
    validate_ready_confirmation, validate_order_state)
from order_engine.repository import MongoOrderRepository
from order_engine.service import OrderNotFoundError, get_order
from order_review_routes import EVENTS as REVIEW_EVENTS, WORKFLOWS, _can_review
from instruction_edit_flow import snapshot as edit_snapshot, revision as edit_revision, candidate as edit_candidate, require_sent, can_resume as can_resume_edit
from order_tracking_notes import (
    BLOCKING_ACTION_TYPES,
    ENFORCEMENT_LEVELS,
    ORDER_TRACKING_INSTRUCTIONS,
    ORDER_TRACKING_INSTRUCTION_EVENTS,
    TARGET_STAGES,
    instruction_snapshot,
    instruction_targets,
    public_instruction,
    text,
)
from preparation_piece_operations import PIECES, PIECE_EVENTS
from store_delivery_customer_instruction_routes import (
    STORE_DELIVERY_INSTRUCTIONS,
    STORE_DELIVERY_INSTRUCTION_EVENTS,
)
from supplier_receiving_routes import RECEIVING_EVENTS


STORE_DELIVERY_EVENTS = "store_delivery_events"
ORDER_TRACKING_EVIDENCE = "mezan_order_tracking_instruction_evidence_v1"
MAX_EVIDENCE_IMAGE_BYTES = 8 * 1024 * 1024
MAX_EVIDENCE_IMAGES = 8
ALLOWED_EVIDENCE_TYPES = {"image/jpeg", "image/png", "image/webp"}
NOTE_PRIORITIES = {"normal", "high", "urgent"}
REQUIRED_ACTIONS = {
    "none",
    "arrival_confirmation",
    "write_result",
    "upload_photos",
    "upload_photos_and_result",
}
ACTION_TYPES = {
    "general",
    "edit_product",
    "edit_order",
    "delete_product",
    "cancel_order",
    "urgent_preparation",
    "delivery_instruction",
}
SCOPES = {"order", "item", "piece"}
TRACKING_MANAGE_PERMISSION = "customer_intelligence.inbox.read"

ACTION_LABELS = {
    "general": "ملاحظة عامة",
    "edit_product": "تعديل منتج",
    "edit_order": "تعديل الطلب كاملًا",
    "delete_product": "حذف منتج",
    "cancel_order": "إلغاء الطلب كاملًا",
    "urgent_preparation": "تجهيز مستعجل",
    "delivery_instruction": "تعليمات توصيل",
}

STAGE_LABELS = {
    "pending_review": "انتظار المراجعة",
    "reviewed": "تم المراجعة",
    "preparation": "تجهيز الموظف",
    "supplier_dispatch": "الإرسال إلى المورد",
    "supplier_receiving": "الاستلام من المورد",
    "preparation_receiving": "الاستلام من موظف التجهيز",
    "assembly_labeling": "التجميع والعنونة",
    "carrier_handoff": "تسليم الشحنة لشركة الشحن",
    "store_courier": "مندوب توصيل المتجر",
}

EVENT_LABELS = {
    "store_delivery_customer_cancellation_withdrawn": "عدل العميل عن الإلغاء واستؤنف التوصيل",
    "order_reviewed": "تمت مراجعة الطلب",
    "order_review_completed": "تمت مراجعة الطلب",
    "preparation_batch_created": "أُنشئ ملف التجهيز",
    "order_preparation_fully_assigned": "اكتمل إسناد قطع الطلب",
    "order_moved_to_in_progress": "انتقل الطلب إلى قيد التنفيذ",
    "order_ready_to_ship": "انتقل الطلب إلى التجميع والعنونة",
    "order_fulfillment_completed": "اكتمل التجهيز وأصبح الطلب جاهزًا للشحن",
    "preparation_file_started": "بدأ موظف التجهيز الملف",
    "preparation_pieces_sent_to_supplier": "أُرسلت القطع إلى المورد",
    "supplier_piece_scanned": "استُلمت القطعة من المورد",
    "supplier_receiving_session_closed": "أُغلق استلام المورد",
    "preparation_piece_ready_for_receipt": "جهّز الموظف القطعة",
    "preparation_piece_received_for_assembly": "استُلمت القطعة من موظف التجهيز",
    "carrier_label_print_confirmed": "طُبعت بوليصة شركة الشحن",
    "carrier_shipment_received_by_handoff_employee": "استلم موظف تسليم الشحن الشحنة",
    "carrier_status_delivering": "سلّمت الشحنة لشركة الشحن وبدأ التوصيل",
    "carrier_status_delivered": "تم توصيل الشحنة",
    "store_courier_shipment_assigned": "أُسندت الشحنة إلى مندوب المتجر",
    "store_courier_shipment_picked_up": "استلم مندوب المتجر الشحنة",
    "store_courier_shipment_delivered": "سلّم مندوب المتجر الطلب",
    "fulfillment_stop_created": "أوقفت خدمة العملاء المسار",
    "fulfillment_stop_released": "استأنف المسار بعد الإيقاف",
    "customer_service_instruction_created": "أضافت خدمة العملاء تعليمات",
    "customer_service_instruction_acknowledged": "أكد الموظف الاطلاع على التعليمات",
    "customer_service_instruction_submitted_for_approval": "أرسل الموظف التنفيذ إلى خدمة العملاء للموافقة",
    "customer_service_instruction_rejected": "رفضت خدمة العملاء التنفيذ وأعادته للموظف",
    "customer_service_instruction_completed": "تم تنفيذ تعليمات خدمة العملاء",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except (TypeError, ValueError):
            pass
    return text(value) or None


def _model_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    legacy = getattr(value, "dict", None)
    return legacy() if callable(legacy) else {}


def _has_orders_page_access(user: dict[str, Any]) -> bool:
    if text(user.get("role")).casefold() == "store_driver":
        return False
    if user.get("_session_client") == "amasi_mobile":
        # Supplied by the authenticated native bridge, never the request body.
        return "app.page.orders" in (user.get("mobile_app_permissions") or [])
    # The server resolves this with the same legacy permission function as
    # /auth/me, including role defaults and explicit orders.view denials.
    return user.get("_tracking_orders_page_allowed") is True


def _can_manage_tracking_instructions(
    user: dict[str, Any],
    context: dict[str, Any],
) -> bool:
    """Orders-page staff may create instructions without broader admin ACLs."""
    role = text(user.get("role")).casefold()
    granted = (
        set(user.get("extra_permissions") or [])
        | set(user.get("permissions") or [])
        | set(user.get("effective_permissions") or [])
    )
    denied = set(user.get("denied_permissions") or [])
    if TRACKING_MANAGE_PERMISSION in denied:
        return False
    return bool(
        context.get("is_owner")
        or user.get("is_owner") is True
        or role in {"owner", "admin", "customer_service"}
        or _has_orders_page_access(user)
        or TRACKING_MANAGE_PERMISSION in granted
        or _can_manage_stops(context)
    )


class ProposedChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(min_length=1, max_length=120)
    previous: str = Field(max_length=1000)
    requested: str = Field(max_length=1000)
    order_item_id: str | None = Field(default=None, max_length=180)


class TaskSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_ids: list[str] = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=1000)
    confirmation: Literal["modified", "removed_from_preparation"]
    revision: str | None = Field(default=None, max_length=64)


class StopAcknowledgment(BaseModel):
    task_ids: list[str] = Field(min_length=1, max_length=200)
    note: str = Field(min_length=1, max_length=1000)


class SendEditRevision(BaseModel):
    revision: str = Field(min_length=64, max_length=64)


class TrackingInstructionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["order", "item", "piece"] = "order"
    target_id: str | None = Field(default=None, max_length=180)
    target_ids: list[str] = Field(default_factory=list, max_length=200)
    action_type: str = Field(min_length=1, max_length=40)
    priority: str = Field(default="normal", max_length=16)
    note: str = Field(min_length=3, max_length=1500)
    target_stages: list[str] = Field(min_length=1, max_length=10)
    enforcement: str = Field(default="notice", max_length=40)
    required_action: str = Field(default="none", max_length=40)
    approval_required: bool = False
    edit_flow: bool = False
    proposed_changes: list[ProposedChange] = Field(default_factory=list, max_length=100)
    ready_item_confirmations: dict[str, dict[str, Any]] = Field(default_factory=dict)
    delivery_date: str | None = Field(default=None, max_length=10)
    delivery_time: str | None = Field(default=None, max_length=5)

    @field_validator("target_stages")
    @classmethod
    def validate_stages(cls, value: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(text(row) for row in value if text(row)))
        allowed = TARGET_STAGES | {"current_stage"}
        if not normalized or any(row not in allowed for row in normalized):
            raise ValueError("customer_service_instruction_stage_invalid")
        return normalized


class InstructionActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=1000)


class InstructionApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_ids: list[str] = Field(default_factory=list, max_length=200)
    note: str | None = Field(default=None, max_length=1000)


def _detected_image_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _current_stage(workflow: dict[str, Any], pieces: list[dict[str, Any]]) -> str:
    workflow_stage = text(workflow.get("stage"))
    if workflow_stage in {"completed", "delivering", "delivered"}:
        if text(workflow.get("carrier_label_type")) == "store_courier":
            return "store_courier"
        return "carrier_handoff"
    active = [row for row in pieces if row.get("experiment_archived_at") is None]
    if active:
        if any(text(row.get("status")) == "ready_for_assembly" for row in active):
            return "assembly_labeling"
        if any(text(row.get("status")) == "ready_for_employee_receipt" for row in active):
            return "preparation_receiving"
        if any(text(row.get("supplier_receiving_session_id")) for row in active):
            return "supplier_receiving"
        if any(text(row.get("supplier_dispatch_status")) in {"sent", "ready"} for row in active):
            return "supplier_receiving"
        if any(text(row.get("status")) in {"assigned", "in_progress", "blocked"} for row in active):
            return "preparation"
    stage = workflow_stage
    if stage in {"", "pending_review"}:
        return "pending_review"
    if stage == "reviewed":
        return "reviewed"
    if stage == "in_progress":
        return "preparation"
    if stage == "ready_to_ship":
        return "assembly_labeling"
    return "pending_review"


def _current_stage_label(workflow: dict[str, Any], pieces: list[dict[str, Any]]) -> str:
    workflow_stage = text(workflow.get("stage"))
    if workflow_stage == "delivering":
        return "جاري التوصيل"
    if workflow_stage == "delivered":
        return "تم التوصيل"
    stage = _current_stage(workflow, pieces)
    return STAGE_LABELS.get(stage, stage)


def _piece_stage(
    piece: dict[str, Any],
    workflow: dict[str, Any] | None = None,
) -> str:
    workflow = workflow or {}
    workflow_stage = text(workflow.get("stage"))
    if workflow_stage in {"completed", "delivering", "delivered"}:
        if text(workflow.get("carrier_label_type")) == "store_courier":
            return "store_courier"
        return "carrier_handoff"
    status = text(piece.get("status")) or "assigned"
    if status == "ready_for_assembly":
        return "assembly_labeling"
    if status == "ready_for_employee_receipt":
        return "preparation_receiving"
    if text(piece.get("supplier_receiving_session_id")):
        return "supplier_receiving"
    if text(piece.get("supplier_dispatch_status")) in {"sent", "ready"}:
        return "supplier_receiving"
    if status in {"assigned", "in_progress", "blocked", "cancelled"}:
        return "preparation"
    return "preparation"


def _piece_custody(
    piece: dict[str, Any],
    workflow: dict[str, Any] | None = None,
    order: dict[str, Any] | None = None,
) -> dict[str, Any]:
    workflow = workflow or {}
    order = order or {}
    stage = _piece_stage(piece, workflow)
    workflow_stage = text(workflow.get("stage"))
    if workflow_stage == "delivered":
        customer = order.get("customer") if isinstance(order.get("customer"), dict) else {}
        return {
            "type": "customer",
            "name": text(customer.get("name") or order.get("customer_name")) or "تم التسليم للعميل",
        }
    if stage == "store_courier":
        return {
            "type": "store_courier",
            "name": text(workflow.get("store_courier_assignee_name")) or "مندوب المتجر",
        }
    if stage == "carrier_handoff":
        handoff_state = text(workflow.get("carrier_handoff_state"))
        if workflow_stage == "delivering" or handoff_state == "carrier_in_delivery":
            shipping = order.get("shipping") if isinstance(order.get("shipping"), dict) else {}
            return {
                "type": "carrier",
                "name": text(workflow.get("carrier_name") or shipping.get("company")) or "شركة الشحن",
            }
        if handoff_state == "with_handoff_employee":
            return {
                "type": "handoff_employee",
                "name": text(workflow.get("carrier_handoff_employee_name")) or "موظف تسليم الشحن",
            }
        return {"type": "assembly", "name": "قسم التجميع والعنونة"}
    if stage == "supplier_receiving":
        return {
            "type": "supplier",
            "name": text(piece.get("supplier_name")) or "المورد",
        }
    if stage == "assembly_labeling":
        return {
            "type": "assembly",
            "name": text(piece.get("preparation_received_by_name")) or "قسم التجميع والعنونة",
        }
    return {
        "type": "employee",
        "name": text(piece.get("responsible_employee_name")) or "غير مسند",
    }


def _event_public(row: dict[str, Any], source: str) -> dict[str, Any]:
    event_type = text(row.get("event_type") or row.get("type"))
    return {
        "id": text(row.get("id")) or uuid.uuid4().hex,
        "event_type": event_type,
        "label": EVENT_LABELS.get(event_type, event_type.replace("_", " ") or "تحديث"),
        "occurred_at": _iso(row.get("occurred_at") or row.get("created_at") or row.get("updated_at")),
        "actor_id": text(row.get("actor_id")) or None,
        "actor_name": text(row.get("actor_name") or row.get("created_by_name")) or None,
        "piece_id": text(row.get("piece_id")) or None,
        "piece_ids": list(row.get("piece_ids") or []),
        "instruction_id": text(row.get("instruction_id")) or None,
        "note": text(row.get("note") or row.get("message")) or None,
        "source": source,
    }


def _workflow_events(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    fields = [
        ("reviewed_at", "order_reviewed", "reviewed_by_name"),
        ("in_progress_at", "order_moved_to_in_progress", "in_progress_by_name"),
        ("ready_to_ship_at", "order_ready_to_ship", None),
        ("completed_at", "order_fulfillment_completed", "completed_by_name"),
        ("carrier_label_print_confirmed_at", "carrier_label_print_confirmed", "carrier_label_print_confirmed_by_name"),
        ("carrier_handoff_scanned_at", "carrier_shipment_received_by_handoff_employee", "carrier_handoff_employee_name"),
        ("store_courier_assigned_at", "store_courier_shipment_assigned", "store_courier_assignee_name"),
        ("store_courier_picked_up_at", "store_courier_shipment_picked_up", "store_courier_assignee_name"),
        ("delivering_at", "carrier_status_delivering", None),
        ("delivered_at", "carrier_status_delivered", None),
    ]
    for field, event_type, actor_field in fields:
        if workflow.get(field):
            rows.append(_event_public({
                "id": f"workflow:{event_type}:{_iso(workflow.get(field))}",
                "event_type": event_type,
                "occurred_at": workflow.get(field),
                "actor_name": workflow.get(actor_field) if actor_field else None,
            }, "workflow"))
    return rows


async def _events_for_order(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    piece_ids: list[str],
) -> list[dict[str, Any]]:
    piece_query = {
        "user_id": user_id,
        "$or": [
            {"order_number": order_number},
            {"order_numbers": order_number},
            {"piece_id": {"$in": piece_ids or ["__none__"]}},
            {"piece_ids": {"$in": piece_ids or ["__none__"]}},
        ],
    }
    sources = [
        (REVIEW_EVENTS, {"user_id": user_id, "$or": [{"order_number": order_number}, {"order_numbers": order_number}]}, "review"),
        (PIECE_EVENTS, piece_query, "preparation"),
        (RECEIVING_EVENTS, piece_query, "supplier_receiving"),
        (CARRIER_EVENTS, {"user_id": user_id, "order_number": order_number}, "delivery"),
        (STORE_DELIVERY_EVENTS, {"user_id": user_id, "$or": [{"order_number": order_number}, {"order_id": order_number}]}, "store_delivery"),
        (ORDER_TRACKING_INSTRUCTION_EVENTS, {"user_id": user_id, "order_number": order_number}, "customer_service"),
    ]
    events: list[dict[str, Any]] = []
    for collection, query, source in sources:
        rows = await db[collection].find(query, {"_id": 0}).sort("occurred_at", 1).limit(1000).to_list(1000)
        events.extend(_event_public(row, source) for row in rows)
    unique: dict[str, dict[str, Any]] = {}
    for row in events:
        unique[row["id"]] = row
    return sorted(unique.values(), key=lambda row: row.get("occurred_at") or "")


async def ensure_order_tracking_instruction_indexes(db: Any) -> None:
    await db[ORDER_TRACKING_INSTRUCTIONS].create_index(
        [("user_id", ASCENDING), ("id", ASCENDING)], unique=True,
        name="uq_order_tracking_instruction_v1",
    )
    await db[ORDER_TRACKING_INSTRUCTIONS].create_index(
        [("user_id", ASCENDING), ("order_number", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)],
        name="ix_order_tracking_instruction_order_v1",
    )
    await db[ORDER_TRACKING_INSTRUCTIONS].create_index(
        [("user_id", ASCENDING), ("target_stages", ASCENDING), ("status", ASCENDING)],
        name="ix_order_tracking_instruction_stage_v1",
    )
    await db[ORDER_TRACKING_INSTRUCTION_EVENTS].create_index(
        [("user_id", ASCENDING), ("instruction_id", ASCENDING), ("occurred_at", DESCENDING)],
        name="ix_order_tracking_instruction_events_v1",
    )
    await db[ORDER_TRACKING_EVIDENCE].create_index(
        [("user_id", ASCENDING), ("id", ASCENDING)], unique=True,
        name="uq_order_tracking_instruction_evidence_v1",
    )
    await db[ORDER_TRACKING_EVIDENCE].create_index(
        [("user_id", ASCENDING), ("instruction_id", ASCENDING), ("created_at", DESCENDING)],
        name="ix_order_tracking_instruction_evidence_instruction_v1",
    )


async def _notify_current_responsibilities(
    db: Any,
    *,
    merchant_id: str,
    workflow: dict[str, Any],
    pieces: list[dict[str, Any]],
    instruction: dict[str, Any],
) -> int:
    target_ids = await recipients(db, merchant_id, instruction)
    await ensure_instruction_tasks(db, merchant_id, instruction)
    await emit_instruction_notification(db, merchant_id=merchant_id, instruction=instruction, event_type="created")
    delivered = 0
    for target_id in target_ids:
        try:
            await _upsert_alert(db, target_id, {
                "alert_type": "customer_service_instruction",
                "severity": "critical" if instruction["priority"] == "urgent" else "warning",
                "title": f"تعليمات خدمة العملاء للطلب #{instruction['order_number']}",
                "message": instruction["note"],
                "related_entity_type": "order",
                "related_entity_id": instruction["order_number"],
                "related_entity_url": "/order-tracking-notes",
                "fingerprint": _fp("customer_service_instruction", "instruction", instruction["id"]),
                "metadata": {
                    "instruction_id": instruction["id"],
                    "target_stages": instruction["target_stages"],
                    "enforcement": instruction["enforcement"],
                },
            })
            delivered += 1
        except Exception:
            continue
    return delivered


async def _sync_instruction_snapshot(
    db: Any,
    *,
    merchant_id: str,
    instruction: dict[str, Any],
) -> None:
    """Refresh denormalized copies without making them authoritative."""
    snapshot = instruction_snapshot(instruction)
    identity = {"id": instruction["id"]}
    workflow_query = {
        "user_id": merchant_id,
        "order_number": instruction["order_number"],
    }
    order_piece_query = {
        "user_id": merchant_id,
        "order_number": instruction["order_number"],
        "customer_service_instructions.id": instruction["id"],
    }
    # MongoDB rejects $pull and $addToSet on the same field in one update.
    await db[WORKFLOWS].update_one(
        workflow_query,
        {"$pull": {"customer_service_instructions": identity}},
    )
    await db[WORKFLOWS].update_one(
        workflow_query,
        {"$addToSet": {"customer_service_instructions": snapshot}, "$set": {"updated_at": _now()}},
    )
    await db[PIECES].update_many(
        order_piece_query,
        {"$pull": {"customer_service_instructions": identity}},
    )
    target_values = [
        text(value)
        for value in (
            list(instruction.get("target_ids") or [])
            + [instruction.get("target_id")]
        )
        if text(value)
    ]
    target_query: dict[str, Any] = {
        "user_id": merchant_id,
        "order_number": instruction["order_number"],
    }
    if instruction.get("scope") == "piece":
        target_query["piece_id"] = {"$in": target_values}
    elif instruction.get("scope") == "item":
        target_query["order_item_id"] = {"$in": target_values}
    target_pieces = await db[PIECES].find(target_query, {"_id": 0, "piece_id": 1}).to_list(10000)
    for piece in target_pieces:
        piece_snapshot = {**snapshot, "scope": "piece", "target_id": piece["piece_id"], "target_ids": [piece["piece_id"]]}
        await db[PIECES].update_one({**target_query, "piece_id": piece["piece_id"]},
            {"$addToSet": {"customer_service_instructions": piece_snapshot}, "$set": {"updated_at": _now()}})


async def _notify_customer_service_approval(
    db: Any,
    *,
    merchant_id: str,
    instruction: dict[str, Any],
) -> int:
    """Alert the owner and every active customer-service team account."""
    target_ids = {merchant_id}
    try:
        rows = await db.users.find(
            {
                "$or": [
                    {"id": merchant_id},
                    {
                        "created_by": merchant_id,
                        "$or": [
                            {"role": "customer_service"},
                            {"extra_permissions": "customer_intelligence.inbox.read"},
                        ],
                    },
                ],
                "disabled": {"$ne": True},
                "is_active": {"$ne": False},
                "deleted_at": {"$in": [None, ""]},
            },
            {"_id": 0, "id": 1},
        ).to_list(5000)
    except Exception:
        rows = []
    target_ids.update(text(row.get("id")) for row in rows if text(row.get("id")))
    if instruction.get("task_protocol") or instruction.get("thread_protocol"):
        target_ids = {text(instruction.get("created_by"))} - {""}
    delivered = 0
    for target_id in target_ids:
        try:
            await _upsert_alert(db, target_id, {
                "alert_type": "customer_service_instruction_approval",
                "severity": "critical" if instruction.get("priority") == "urgent" else "warning",
                "title": f"تنفيذ بانتظار الموافقة للطلب #{instruction['order_number']}",
                "message": (
                    f"أرسل {text(instruction.get('submitted_by_name')) or 'الموظف'} تنفيذ المهمة: "
                    f"{instruction['note']}"
                ),
                "related_entity_type": "order",
                "related_entity_id": instruction["order_number"],
                "related_entity_url": f"/order-tracking-notes?order={instruction['order_number']}",
                "fingerprint": _fp(
                    "customer_service_instruction_approval",
                    "instruction",
                    instruction["id"],
                ),
                "metadata": {
                    "instruction_id": instruction["id"],
                    "order_number": instruction["order_number"],
                    "submitted_at": _iso(instruction.get("submitted_at")),
                },
            })
            delivered += 1
        except Exception:
            continue
    return delivered


async def _record_approval_submission(
    db: Any,
    *,
    merchant_id: str,
    instruction: dict[str, Any],
    actor_id: str,
    actor_name: str,
) -> None:
    await _sync_instruction_snapshot(
        db,
        merchant_id=merchant_id,
        instruction=instruction,
    )
    await db[ORDER_TRACKING_INSTRUCTION_EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": merchant_id,
        "order_number": instruction["order_number"],
        "instruction_id": instruction["id"],
        "event_type": "customer_service_instruction_submitted_for_approval",
        "actor_id": actor_id,
        "actor_name": actor_name,
        "note": instruction.get("submitted_result"),
        "occurred_at": instruction.get("submitted_at") or _now(),
    })
    await emit_instruction_notification(db, merchant_id=merchant_id,
        instruction={**instruction, "note": text(instruction.get("submitted_result")) or "تم إرسال نتيجة التنفيذ للمراجعة."},
        event_type="submitted", sender_id=actor_id)
    await _notify_customer_service_approval(
        db,
        merchant_id=merchant_id,
        instruction=instruction,
    )


async def _resolve_instruction_alerts(
    db: Any,
    *,
    instruction_id: str,
    approval_only: bool = False,
) -> None:
    alert_types = ["customer_service_instruction_approval"]
    if not approval_only:
        alert_types.append("customer_service_instruction")
    fingerprints = [
        _fp(alert_type, "instruction", instruction_id)
        for alert_type in alert_types
    ]
    now = _iso(_now())
    try:
        await db.settlement_alerts.update_many(
            {
                "fingerprint": {"$in": fingerprints},
                "status": {"$in": ["new", "snoozed"]},
            },
            {"$set": {"status": "resolved", "resolved_at": now, "updated_at": now}},
        )
    except Exception:
        return


async def _revision_hold_confirmations(db, *, merchant_id, order_number, item_ids,
                                       order, workflow, payload, actor_id):
    if payload.action_type not in {"edit_product", "delete_product"}:
        return []
    if payload.scope != "item":
        raise HTTPException(422, detail={"code": "product_revision_requires_item_scope",
            "message": "اختر المنتجات المطلوب تعديلها أو حذفها."})
    try:
        validate_order_state({"status": order.get("status_native") or order.get("status")})
        validate_order_state({"status": workflow.get("stage") or "pending_review"})
        decisions = {}
        for item_id in item_ids:
            records = await read_preparation(db, merchant_id, order_number, item_id)
            decisions[item_id] = item_revision_decision(
                {"status": order.get("status_native") or order.get("status")},
                method="DELETE" if payload.action_type == "delete_product" else "PUT",
                item_id=item_id, preparation_records=records)
        missing = {key: value for key, value in decisions.items()
                   if value["confirmation_required"]
                   and not payload.ready_item_confirmations.get(key)}
        if missing:
            raise HTTPException(409, detail={
                "code": "ready_item_customer_confirmation_required",
                "message": "هذا المنتج جاهز. هل أكد العميل طلب تعديله أو حذفه رغم اكتمال التجهيز؟",
                "items": missing,
            })
        return [confirmation for key, decision in decisions.items()
                if (confirmation := validate_ready_confirmation(decision,
                    payload.ready_item_confirmations.get(key), actor_id=actor_id, item_id=key))]
    except ContractRunnerError as exc:
        raise HTTPException(409, detail={"code": str(exc)}) from None


async def _create_operational_hold(
    db: Any,
    *,
    merchant_id: str,
    order_number: str,
    pieces: list[dict[str, Any]],
    instruction: dict[str, Any],
    actor: dict[str, Any],
) -> tuple[str | None, list[dict[str, Any]]]:
    eligible_statuses = ACTIVE_PIECE_STATUSES | (READY_STATES if instruction["action_type"] in {"edit_product", "delete_product"} else set())
    eligible = [row for row in pieces if text(row.get("status")) in eligible_statuses]
    if not eligible:
        return None, []
    conflicting = [text(row.get("piece_id")) for row in eligible if text(row.get("active_hold_id"))]
    if conflicting:
        raise HTTPException(status_code=409, detail={
            "code": "fulfillment_stop_already_active",
            "piece_ids": conflicting,
        })
    hold_id = f"fulfillment-hold-{uuid.uuid4().hex}"
    now = _now()
    stop_type = "cancel" if instruction["action_type"] in {"delete_product", "cancel_order"} else "edit"
    before_states = [{
        "piece_id": text(row.get("piece_id")),
        "status": text(row.get("status")) or "assigned",
        "execution_status": text(row.get("execution_status")) or "assigned",
    } for row in eligible]
    piece_ids = [row["piece_id"] for row in before_states]
    patch = hold_piece_patch(
        hold_id=hold_id,
        stop_type="edit" if instruction["action_type"] == "delete_product" else stop_type,
        # Product deletion remains a pause until the revision succeeds.
        note=instruction["note"],
        actor=actor,
        stopped_at=now,
    )
    patch.update({"hold_stop_type": stop_type, "hold_stop_label": STOP_TYPE_LABELS[stop_type]})
    changed = []
    try:
        for row in eligible:
            result = await db[PIECES].update_one(
                {"user_id": merchant_id, "piece_id": row["piece_id"],
                 "status": row.get("status"), "updated_at": row.get("updated_at"),
                 "assembly_status": row.get("assembly_status"),
                 "$or": [{"active_hold_id": {"$exists": False}},
                         {"active_hold_id": None}, {"active_hold_id": ""}]},
                {"$set": patch})
            if result.modified_count != 1:
                break
            changed.append(row["piece_id"])
    except Exception:
        # A failed response can follow a committed piece update. Restore every
        # target still owned by this hold, including the uncertain last write.
        for before in before_states:
            await db[PIECES].update_one(
                {"user_id": merchant_id, "piece_id": before["piece_id"], "active_hold_id": hold_id},
                release_piece_update(before, now),
            )
        raise
    if len(changed) != len(piece_ids):
        before_by_id = {row["piece_id"]: row for row in before_states}
        for piece_id in piece_ids:
            await db[PIECES].update_one(
                {"user_id": merchant_id, "piece_id": piece_id, "active_hold_id": hold_id},
                release_piece_update(before_by_id[piece_id], now),
            )
        raise HTTPException(status_code=409, detail={"code": "fulfillment_stop_piece_conflict"})
    hold = {
        "id": hold_id,
        "user_id": merchant_id,
        "order_number": order_number,
        "scope": instruction["scope"],
        "target_id": instruction.get("target_id") or order_number,
        "stop_type": stop_type,
        "stop_label": STOP_TYPE_LABELS[stop_type],
        "note": instruction["note"],
        "status": "active",
        "piece_ids": piece_ids,
        "employee_ids": sorted({text(row.get("responsible_employee_id")) for row in eligible if text(row.get("responsible_employee_id"))}),
        "before_states": before_states,
        "created_at": now,
        "created_by": text(actor.get("id")),
        "created_by_name": text(actor.get("name") or actor.get("email")),
        "source": "customer_service_order_tracking",
        "instruction_id": instruction["id"],
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }
    try:
        await db[FULFILLMENT_HOLDS].insert_one(dict(hold))
    except Exception:
        before_by_id = {row["piece_id"]: row for row in before_states}
        for piece_id in piece_ids:
            await db[PIECES].update_one(
                {"user_id": merchant_id, "piece_id": piece_id, "active_hold_id": hold_id},
                release_piece_update(before_by_id[piece_id], now),
            )
        raise
    return hold_id, before_states


async def _claim_instruction_resolution(db, *, merchant_id, instruction, actor_id, kind, task_ids=None):
    """Durable CAS intent; same creator retries recover, competing actions fail closed."""
    existing = instruction.get("resolution_intent") or {}
    if existing:
        if existing.get("actor_id") == actor_id and existing.get("kind") == kind and (not task_ids or sorted(existing.get("task_ids") or []) == sorted(task_ids)):
            return existing
        raise HTTPException(409, detail={"code": "instruction_resolution_in_progress"})
    intent = {"id": uuid.uuid4().hex, "actor_id": actor_id, "kind": kind,
        "task_ids": sorted(set(task_ids or [])), "started_at": _now()}
    updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update({"user_id": merchant_id,
        "id": instruction["id"], "status": instruction.get("status"), "resolution_intent": None},
        {"$set": {"resolution_intent": intent}}, return_document=ReturnDocument.AFTER)
    if not updated:
        current = await db[ORDER_TRACKING_INSTRUCTIONS].find_one({"user_id": merchant_id, "id": instruction["id"]})
        previous = (current or {}).get("resolution_intent") or {}
        if previous.get("actor_id") == actor_id and previous.get("kind") == kind and (not task_ids or sorted(previous.get("task_ids") or []) == sorted(task_ids)):
            return previous
        raise HTTPException(409, detail={"code": "instruction_resolution_in_progress"})
    return intent


async def _release_linked_hold(
    db: Any,
    *,
    merchant_id: str,
    instruction: dict[str, Any],
    actor: dict[str, Any],
    note: str,
    employee_edit_resume: bool = False,
) -> None:
    if not employee_edit_resume and instruction.get("action_type") in BLOCKING_ACTION_TYPES and text(instruction.get("created_by")) != text(actor.get("id")):
        raise HTTPException(status_code=403, detail={"code": "instruction_creator_resume_required"})
    hold_id = text(instruction.get("hold_id"))
    if not hold_id:
        return
    hold = await db[FULFILLMENT_HOLDS].find_one(
        {"user_id": merchant_id, "id": hold_id}, {"_id": 0},
    )
    if not hold or text(hold.get("status")) != "active":
        return
    now = _now()
    restored: list[str] = []
    for before in hold.get("before_states") or []:
        piece_id = text(before.get("piece_id"))
        restore = release_piece_update(before, now)
        if employee_edit_resume:
            restore["$set"]["last_instruction_resume_id"] = instruction["id"]
        result = await db[PIECES].update_one(
            {"user_id": merchant_id, "piece_id": piece_id, "active_hold_id": hold_id}, restore,
        )
        if result.modified_count or (employee_edit_resume and await db[PIECES].find_one({"user_id": merchant_id, "piece_id": piece_id, "last_instruction_resume_id": instruction["id"], "active_hold_id": None})):
            restored.append(piece_id)
    if len(restored) != len(hold.get("piece_ids") or []):
        raise HTTPException(status_code=409, detail={"code": "fulfillment_hold_release_piece_conflict"})
    await db[FULFILLMENT_HOLDS].update_one(
        {"user_id": merchant_id, "id": hold_id, "status": "active"},
        {"$set": {
            "status": "released",
            "released_at": now,
            "released_by": text(actor.get("id")),
            "released_by_name": text(actor.get("name") or actor.get("email")),
            "release_note": note or None,
            "updated_at": now,
        }},
    )


async def _materialize_driver_instruction(
    db: Any,
    *,
    merchant_id: str,
    instruction: dict[str, Any],
) -> str | None:
    if "store_courier" not in instruction["target_stages"]:
        return None
    assignment = await db.store_delivery_assignments.find_one(
        {
            "user_id": merchant_id,
            "$or": [
                {"order_id": instruction["order_number"]},
                {"order_number": instruction["order_number"]},
            ],
            "active": True,
            "status": {"$in": ["assigned", "out_for_delivery"]},
        },
        {"_id": 0},
    )
    if not assignment:
        return None
    instruction_id = f"tracking-{instruction['id']}"
    now = _iso(_now())
    await db[STORE_DELIVERY_INSTRUCTIONS].update_one(
        {"user_id": merchant_id, "id": instruction_id},
        {"$setOnInsert": {
            "id": instruction_id,
            "user_id": merchant_id,
            "order_id": assignment.get("order_id") or instruction["order_number"],
            "driver_id": assignment.get("driver_id"),
            "driver_name_snapshot": assignment.get("driver_name_snapshot"),
            "instruction_type": (
                "scheduled"
                if instruction.get("delivery_date")
                else "urgent"
                if instruction.get("priority") == "urgent"
                else "general"
            ),
            "priority": instruction["priority"],
            "note": instruction["note"],
            "delivery_date": instruction.get("delivery_date"),
            "delivery_time": instruction.get("delivery_time"),
            "status": "active",
            "acknowledged_at": None,
            "acknowledged_by_driver_id": None,
            "version": 1,
            "created_at": now,
            "created_by": instruction["created_by"],
            "updated_at": now,
            "source_tracking_instruction_id": instruction["id"],
        }},
        upsert=True,
    )
    return instruction_id


def make_order_tracking_notes_router(
    db: Any,
    current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(
        prefix="/order-tracking-notes",
        tags=["Order Tracking and Customer Service Instructions"],
    )
    repository = MongoOrderRepository(db)

    async def instruction_user(user: dict = Depends(current_user)):
        if user.get("_session_client") == "amasi_mobile" and user.get("_mobile_actor_id"):
            actual = await db["users"].find_one({"id": text(user["_mobile_actor_id"]),
                "$or": [{"created_by": text(user.get("_mobile_owner_id"))}, {"id": text(user.get("_mobile_owner_id"))}],
                "disabled": {"$ne": True}, "is_active": {"$ne": False}}, {"_id": 0})
            if not actual:
                raise HTTPException(status_code=403, detail={"code": "instruction_actor_not_active"})
            return {**actual, "_session_client": "amasi_mobile",
                "mobile_app_permissions": user.get("_mobile_app_permissions") or []}
        return user

    async def tracking_manager_context(user):
        context = await _actor_context(db, user)
        if not _can_manage_tracking_instructions(user, context):
            raise HTTPException(status_code=403, detail={"code": "customer_service_instruction_manage_permission_required"})
        return user, context


    async def can_claim_review(instruction, user, context):
        if not _can_review(user) or instruction.get("status") != "active" or "pending_review" not in instruction.get("target_stages", []):
            return False
        workflow = await db[WORKFLOWS].find_one({"user_id": context["merchant_id"], "order_number": instruction["order_number"]}) or {}
        return workflow.get("stage", "pending_review") == "pending_review"

    async def authorized_instruction(instruction_id, user, *, history=False):
        context = await _actor_context(db, user)
        row = await db[ORDER_TRACKING_INSTRUCTIONS].find_one({"user_id": context["merchant_id"], "id": text(instruction_id)}, {"_id": 0})
        can_manage = _can_manage_tracking_instructions(user, context)
        allowed = row and (text(row.get("created_by")) == context["actor_id"] or (can_manage and not (row.get("task_protocol") or row.get("thread_protocol"))) or context["actor_id"] in await recipients(db, context["merchant_id"], row))
        if row and not allowed and history and await can_claim_review(row, user, context):
            allowed = True
        if row and not allowed and history and row.get("status") not in {"active", "waiting_customer_service_approval"}:
            allowed = bool(await db[NOTIFICATIONS].find_one({"merchant_id": context["merchant_id"], "recipient_id": context["actor_id"], "instruction_id": row["id"]}))
        if not allowed:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_not_found"})
        return context, row, can_manage

    @router.get("/notifications/me/unread-preview")
    async def my_unread_preview(response: Response, user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        from operational_unread_preview import unread_preview
        response.headers["Cache-Control"] = "no-store"
        return await unread_preview(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"])

    @router.get("/notifications/me")
    async def my_notifications(response: Response, directory_only: bool = False, count_only: bool = False,
        sender_id: str = Query(default="", max_length=128),
        read_state: Literal["all", "unread", "read"] = "all",
        conversation_only: bool = False, include_financial: bool = False,
        view: Literal["alerts", "history"] = "alerts",
        q: str = Query(default="", max_length=120),
        cursor: str | None = Query(default=None, max_length=1024), user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        async def with_financial_count(result):
            if count_only and include_financial:
                from employee_finance_notifications import financial_unread_count
                financial = await financial_unread_count(db,
                    merchant_id=context["merchant_id"], actor_id=context["actor_id"])
                response.headers["Cache-Control"] = "no-store"
                return {**result, "unread_count": result["unread_count"] + financial,
                    "financial_unread_count": financial, "financial_included": True}
            return result
        if conversation_only:
            from operational_instruction_conversations import conversation_listing
            result = await conversation_listing(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"],
                directory_only=directory_only, count_only=count_only, sender_id=sender_id,
                read_state=read_state, cursor=cursor, q=q, view=view)
            return await with_financial_count(result)
        if count_only:
            return await with_financial_count({"count_only": True,
                "unread_count": await db[NOTIFICATIONS].count_documents({
                    "merchant_id": context["merchant_id"], "recipient_id": context["actor_id"], "read_at": None})})
        if directory_only or sender_id:
            from operational_notification_directory import sender_directory, sender_page
            if directory_only:
                return await sender_directory(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"])
            return await sender_page(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"],
                sender_id=sender_id, read_state=read_state, cursor=cursor)
        return await notification_feed(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"])

    @router.get("/instructions/inbox")
    async def my_instruction_inbox(status: Literal["active", "completed"] = "active", cursor: str | None = Query(default=None, max_length=1024), user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        return await instruction_inbox(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"], status=status, cursor=cursor)

    @router.get("/instructions/mine/history")
    async def authored_instructions(cursor: str | None = Query(default=None, max_length=1024), user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        return await instruction_inbox(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"], status="all", cursor=cursor, authored_only=True)

    @router.post("/notifications/{notification_id}/read")
    async def read_notification(notification_id: str, user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        result = await db[NOTIFICATIONS].update_one({"id": notification_id, "merchant_id": context["merchant_id"], "recipient_id": context["actor_id"]}, {"$set": {"read_at": _now()}})
        if not result.matched_count:
            raise HTTPException(status_code=404, detail={"code": "notification_not_found"})
        return {"ok": True}

    @router.post("/instructions/{instruction_id}/conversation/read")
    async def read_instruction_conversation(instruction_id: str, payload: ConversationRead, user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        from operational_instruction_conversations import read_conversation
        return await read_conversation(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"],
            instruction_id=instruction_id, payload=payload)

    @router.post("/instructions/{instruction_id}/conversation/messages")
    async def send_conversation_message(instruction_id: str, payload: ConversationMessage, user: dict = Depends(instruction_user)):
        context = await _actor_context(db, user)
        from operational_instruction_conversations import create_message
        return await create_message(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"],
            instruction_id=instruction_id, payload=payload)

    async def current_edit_snapshot(row, merchant_id):
        order = await get_order(repository, user_id=merchant_id, order_number=row["order_number"])
        return edit_snapshot(_model_dict(order).get("items") or [], (row.get("edit_baseline") or {}).keys(), require_all=row.get("scope") == "order")

    @router.post("/instructions/{instruction_id}/stop-acknowledgment")
    async def acknowledge_edit_stop(instruction_id: str, payload: StopAcknowledgment, user: dict = Depends(instruction_user)):
        context, row, _ = await authorized_instruction(instruction_id, user)
        if row.get("edit_flow") != 1 or row.get("edit_phase") not in {"awaiting_stop", "awaiting_salla", "revision_sent"} or row.get("status") != "active":
            raise HTTPException(409, detail={"code": "edit_flow_stop_not_pending"})
        if row.get("resolution_intent"):
            raise HTTPException(409, detail={"code": "instruction_resolution_in_progress"})
        if row.get("edit_phase") == "revision_sent":
            require_sent(row, await current_edit_snapshot(row, context["merchant_id"]), row.get("edit_revision"))
        tasks = await ensure_instruction_tasks(db, context["merchant_id"], row)
        own = {task["id"] for task in tasks if task.get("assignee_id") == context["actor_id"] and task.get("current", True) and task.get("status") == "pending"}
        if not set(payload.task_ids).issubset(own) or not text(payload.note):
            raise HTTPException(403, detail={"code": "instruction_task_not_assigned"})
        now = _now()
        await db[TASKS].update_many({"merchant_id": context["merchant_id"], "instruction_id": row["id"], "id": {"$in": payload.task_ids}, "assignee_id": context["actor_id"], "status": "pending"}, {"$set": {"stop_acknowledged_by": context["actor_id"], "stop_acknowledged_at": now, "stop_note": text(payload.note)}})
        tasks = await ensure_instruction_tasks(db, context["merchant_id"], row)
        if tasks and all(task.get("stop_acknowledged_by") == task.get("assignee_id") and task.get("stop_acknowledged_at") for task in tasks):
            await db[ORDER_TRACKING_INSTRUCTIONS].update_one({"user_id": context["merchant_id"], "id": row["id"], "edit_phase": "awaiting_stop", "status": "active"}, {"$set": {"edit_phase": "awaiting_salla", "updated_at": now}})
        await emit_instruction_notification(db, merchant_id=context["merchant_id"], instruction={**row, "notification_revision": now.isoformat(), "note": text(payload.note)}, event_type="stop_acknowledged", recipient_ids={text(row.get("created_by"))}, sender_id=context["actor_id"])
        return {"ok": True}

    @router.post("/instructions/{instruction_id}/send-edit")
    async def send_edit_revision(instruction_id: str, payload: SendEditRevision, user: dict = Depends(instruction_user)):
        context, row, can_manage = await authorized_instruction(instruction_id, user)
        if not can_manage or text(row.get("created_by")) != context["actor_id"]:
            raise HTTPException(403, detail={"code": "instruction_creator_resume_required"})
        if row.get("edit_flow") != 1 or row.get("status") != "active" or row.get("edit_phase") not in {"awaiting_salla", "revision_sent"}:
            raise HTTPException(409, detail={"code": "edit_flow_stop_not_confirmed"})
        tasks = await ensure_instruction_tasks(db, context["merchant_id"], row)
        if not tasks or any(not task.get("current", True) or task.get("stop_acknowledged_by") != task.get("assignee_id") or not task.get("stop_acknowledged_at") or task.get("status") != "pending" for task in tasks):
            raise HTTPException(409, detail={"code": "edit_flow_stop_not_confirmed"})
        current = await current_edit_snapshot(row, context["merchant_id"])
        preview = edit_candidate(row, current)
        if not preview["changed"] or preview["revision"] != payload.revision:
            raise HTTPException(409, detail={"code": "edit_flow_revision_mismatch"})
        if row.get("edit_phase") == "revision_sent" and row.get("edit_revision") == payload.revision and not row.get("resolution_intent"):
            return {"ok": True, "revision": payload.revision}
        updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update({"user_id": context["merchant_id"], "id": row["id"], "status": "active", "edit_phase": row["edit_phase"], "edit_revision": row.get("edit_revision"), "edit_submission_started": {"$ne": True}, "resolution_intent": None}, {"$set": {"edit_phase": "revision_sent", "edit_revision": preview["revision"], "edit_requested": current, "edit_sent_at": _now(), "edit_sent_by": context["actor_id"]}}, return_document=ReturnDocument.AFTER)
        if not updated:
            raise HTTPException(409, detail={"code": "edit_flow_revision_mismatch"})
        await emit_instruction_notification(db, merchant_id=context["merchant_id"], instruction={**updated, "notification_revision": preview["revision"]}, event_type="edit_sent")
        return {"ok": True, "revision": preview["revision"]}

    @router.get("/instructions/{instruction_id}")
    async def instruction_detail(instruction_id: str, conversation_only: bool = False,
        conversation_id: str = Query(default="", max_length=128), notice_id: str = Query(default="", max_length=128),
        user: dict = Depends(instruction_user)):
        if conversation_only:
            context = await _actor_context(db, user)
            from operational_instruction_conversations import conversation_detail
            conversation = await conversation_detail(db, merchant_id=context["merchant_id"], actor_id=context["actor_id"],
                instruction_id=instruction_id, cid=conversation_id, notice_id=notice_id)
            if conversation.get("conversation") is None:
                return conversation
            # Existing edit/approval capability checks remain authoritative.
            # A historical conversation does not restore operational authority.
            try:
                legacy = await instruction_detail(instruction_id, conversation_only=False, user=user)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                legacy = {"capabilities": {}, "evidence": []}
            # The creator's legacy events and edit preview span all assignees.
            # They are not a private thread payload. Keep only authoritative
            # capabilities and evidence produced by the selected employee.
            assignee_id = (conversation["conversation"]["peer"]["id"]
                if conversation["instruction"].get("created_by") == context["actor_id"] else context["actor_id"])
            visible_pieces = {card["piece_id"] for card in conversation["product_cards"]}
            current_instruction = legacy.get("instruction") or {}
            live_tasks = [task for task in current_instruction.get("tasks", [])
                if task.get("assignee_id") == assignee_id and task.get("piece_id") in visible_pieces]
            if live_tasks:
                conversation["instruction"]["tasks"] = live_tasks
            for field in ("status", "edit_flow", "edit_phase", "edit_revision", "edit_submission_started", "required_action",
                    "approval_required", "enforcement", "activation_state", "can_approve_resume", "can_close_instruction"):
                if field in current_instruction:
                    conversation["instruction"][field] = current_instruction[field]
            preview = legacy.get("edit_preview")
            safe_preview = {key: preview[key] for key in ("changed", "revision", "error") if key in preview} if isinstance(preview, dict) else None
            return {"capabilities": legacy.get("capabilities", {}),
                "evidence": [entry for entry in legacy.get("evidence", []) if entry.get("created_by") == assignee_id],
                "edit_preview": safe_preview, "edit_revision_current": legacy.get("edit_revision_current", False), **conversation}
        context, row, can_manage = await authorized_instruction(instruction_id, user, history=True)
        current_recipients = await recipients(db, context["merchant_id"], row)
        current = context["actor_id"] in current_recipients
        result = await scoped_instruction(db, context["merchant_id"], row, context["actor_id"], can_manage)
        if row.get("status") in {"active", "waiting_customer_service_approval"}:
            result["activation_state"] = "active" if current_recipients else "scheduled"
        evidence = await db[ORDER_TRACKING_EVIDENCE].find({"user_id": context["merchant_id"], "instruction_id": row["id"]}, {"_id": 0, "content": 0, "user_id": 0}).to_list(100)
        if text(row.get("created_by")) != context["actor_id"]:
            evidence = [entry for entry in evidence if entry.get("created_by") == context["actor_id"]]
        own_current = [task for task in result["tasks"] if task.get("assignee_id") == context["actor_id"] and task.get("current", True)]
        active = row.get("status") == "active" and current
        events = await db[NOTIFICATIONS].find({"merchant_id": context["merchant_id"], "recipient_id": context["actor_id"], "instruction_id": row["id"]}, {"_id": 0, "merchant_id": 0, "recipient_id": 0}).sort("created_at", -1).to_list(100)
        from instruction_product_cards import product_cards
        card_pieces = await db[PIECES].find({"user_id": context["merchant_id"], "order_number": row["order_number"]}, {"_id": 0}).to_list(5000)
        try:
            card_order = await get_order(repository, user_id=context["merchant_id"], order_number=row["order_number"])
            card_items = _model_dict(card_order).get("items") or []
        except OrderNotFoundError:
            card_items = []
        edit_revision_current = False
        if row.get("edit_flow") == 1 and row.get("edit_phase") == "revision_sent":
            try:
                edit_revision_current = edit_revision(edit_snapshot(card_items, (row.get("edit_baseline") or {}).keys(), require_all=row.get("scope") == "order")) == row.get("edit_revision")
            except HTTPException:
                pass
        edit_preview = None
        if row.get("edit_flow") == 1 and text(row.get("created_by")) == context["actor_id"] and row.get("edit_phase") in {"awaiting_salla", "revision_sent"}:
            try:
                edit_preview = edit_candidate(row, edit_snapshot(card_items, (row.get("edit_baseline") or {}).keys(), require_all=row.get("scope") == "order"))
            except HTTPException as exc:
                edit_preview = {"changed": False, "error": exc.detail}
        cards = product_cards(row, result["tasks"], card_pieces, card_items,
                              creator=text(row.get("created_by")) == context["actor_id"])
        edit_resume_pending = False
        if row.get("edit_flow") == 1 and row.get("status") == "active":
            edit_resume_pending = can_resume_edit(row, await ensure_instruction_tasks(db, context["merchant_id"], row), context["actor_id"]) and (not row.get("resolution_intent") or row["resolution_intent"].get("actor_id") == context["actor_id"])
        edit_active = row.get("edit_flow") == 1 and row.get("status") == "active" and not row.get("resolution_intent")
        can_send_edit = bool(edit_active and can_manage and text(row.get("created_by")) == context["actor_id"]
            and row.get("edit_phase") in {"awaiting_salla", "revision_sent"}
            and not row.get("edit_submission_started") and edit_preview and edit_preview.get("changed")
            and edit_preview.get("revision") != row.get("edit_revision") and result["tasks"]
            and all(t.get("current", True) and t.get("status") == "pending" and t.get("stop_acknowledged_at")
                    and t.get("stop_acknowledged_by") == t.get("assignee_id") for t in result["tasks"]))
        can_ack_edit = bool(edit_active and row.get("edit_phase") in {"awaiting_stop", "awaiting_salla", "revision_sent"}
            and (row.get("edit_phase") != "revision_sent" or edit_revision_current)
            and any(t.get("status") == "pending" and (not t.get("stop_acknowledged_at")
                    or t.get("stop_acknowledged_by") != context["actor_id"]) for t in own_current))
        return {"instruction": result, "edit_preview": edit_preview, "edit_revision_current": edit_revision_current, "product_cards": cards, "evidence": evidence, "events": events, "capabilities": {
            "edit_flow_version": 1, "can_send_edit_revision": can_send_edit,
            "can_acknowledge_edit_stop": can_ack_edit,
            "can_manage": can_manage, "can_approve_resume": result["can_approve_resume"], "can_close_instruction": result["can_close_instruction"], "can_acknowledge": active and (bool(own_current) or not row.get("thread_protocol")),
            "can_complete": result["can_close_instruction"] or edit_resume_pending,
            "can_claim_task": await can_claim_review(row, user, context) and bool(await db[TASKS].find_one({"merchant_id": context["merchant_id"], "instruction_id": row["id"], "assignee_id": "", "status": "pending"})),
            "can_submit_tasks": active and bool(row.get("task_protocol")) and any(task["assignee_id"] == context["actor_id"] and task["status"] == "pending" for task in result["tasks"]),
            "can_submit_evidence": active and bool(own_current) and row.get("required_action") in {"upload_photos", "upload_photos_and_result"}}}

    @router.get("/orders/{order_number}/instructions/active")
    async def active_order_instructions(order_number: str, stage: str = Query(...), user: dict = Depends(instruction_user)):
        if stage not in TARGET_STAGES:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_stage_invalid"})
        context = await _actor_context(db, user)
        rows = await db[ORDER_TRACKING_INSTRUCTIONS].find({"user_id": context["merchant_id"], "order_number": text(order_number).lstrip("#"), "status": {"$in": ["active", "waiting_customer_service_approval"]}, "$or": [{"target_stages": stage}, {"activation_state": "active", "action_type": {"$in": list(BLOCKING_ACTION_TYPES)}}]}, {"_id": 0}).to_list(200)
        result = []
        for row in rows:
            current_recipients = await recipients(db, context["merchant_id"], row)
            if context["actor_id"] in current_recipients or (stage == "pending_review" and await can_claim_review(row, user, context)):
                projected = await scoped_instruction(db, context["merchant_id"], row, context["actor_id"], _can_manage_tracking_instructions(user, context))
                projected["activation_state"] = "active"
                result.append(projected)
        return {"items": result}

    @router.post("/instructions/{instruction_id}/tasks/claim")
    async def claim_review_task(instruction_id: str, user: dict = Depends(instruction_user)):
        context, row, _ = await authorized_instruction(instruction_id, user, history=True)
        if not await can_claim_review(row, user, context):
            raise HTTPException(status_code=403, detail={"code": "instruction_review_claim_not_allowed"})
        await ensure_instruction_tasks(db, context["merchant_id"], row)
        claimed = await db[TASKS].find_one_and_update({"merchant_id": context["merchant_id"], "instruction_id": row["id"], "assignee_id": "", "status": "pending"}, {"$set": {"assignee_id": context["actor_id"], "claimed_for_review": True}}, return_document=ReturnDocument.AFTER)
        if not claimed:
            raise HTTPException(status_code=409, detail={"code": "instruction_task_already_claimed"})
        await emit_instruction_notification(db, merchant_id=context["merchant_id"], instruction=row, event_type="assigned", recipient_ids={context["actor_id"], text(row.get("created_by"))} - {""}, sender_id=context["actor_id"])
        return {"ok": True, "instruction": await scoped_instruction(db, context["merchant_id"], row, context["actor_id"])}

    @router.post("/instructions/{instruction_id}/tasks/submit")
    async def submit_tasks(instruction_id: str, payload: TaskSubmission, user: dict = Depends(instruction_user)):
        # A lost successful response must not require another write or notification.
        # Authorize replay from immutable submission ownership, not page access.
        replay_context = await _actor_context(db, user)
        completed = await db[ORDER_TRACKING_INSTRUCTIONS].find_one({
            "user_id": replay_context["merchant_id"], "id": text(instruction_id),
            "status": "completed", "edit_flow": 1}, {"_id": 0})
        if completed:
            submitted = await db[TASKS].find({
                "merchant_id": replay_context["merchant_id"], "instruction_id": completed["id"],
                "id": {"$in": payload.task_ids}, "status": "submitted",
                "submitted_by": replay_context["actor_id"], "assignee_id": replay_context["actor_id"],
                "submitted_revision": payload.revision, "confirmation": payload.confirmation,
                "result_note": text(payload.note)}, {"_id": 0, "id": 1}).to_list(200)
            if not payload.revision or payload.revision != completed.get("edit_revision") or {t["id"] for t in submitted} != set(payload.task_ids):
                raise HTTPException(403, detail={"code": "instruction_task_not_assigned"})
            return {"ok": True, "already_completed": True,
                    "instruction": {"id": completed["id"], "status": "completed"}}
        context, row, _ = await authorized_instruction(instruction_id, user)
        if context["actor_id"] not in await recipients(db, context["merchant_id"], row):
            raise HTTPException(status_code=409, detail={"code": "instruction_stage_not_reached"})
        if not row.get("task_protocol"):
            raise HTTPException(status_code=409, detail={"code": "instruction_is_informational"})
        tasks = await ensure_instruction_tasks(db, context["merchant_id"], row)
        own = {task["id"]: task for task in tasks if task["assignee_id"] == context["actor_id"] and task.get("current", True)}
        if not payload.task_ids or not set(payload.task_ids).issubset(own):
            raise HTTPException(status_code=403, detail={"code": "instruction_task_not_assigned"})
        if row.get("edit_flow") == 1:
            require_sent(row, await current_edit_snapshot(row, context["merchant_id"]), payload.revision)
            if any(own[task_id].get("stop_acknowledged_by") != context["actor_id"] for task_id in payload.task_ids):
                raise HTTPException(409, detail={"code": "edit_flow_stop_not_confirmed"})
        expected = "removed_from_preparation" if row.get("action_type") in {"cancel_order", "delete_product"} else "modified"
        if payload.confirmation != expected:
            raise HTTPException(status_code=422, detail={"code": "instruction_confirmation_required", "confirmation": expected})
        if row.get("resolution_intent"):
            if can_resume_edit(row, tasks, context["actor_id"]) and (row.get("resolution_intent") or {}).get("actor_id") == context["actor_id"]:
                return await complete_instruction(instruction_id, InstructionActionRequest(note=text(payload.note)), user)
            raise HTTPException(status_code=409, detail={"code": "instruction_resolution_in_progress"})
        if row.get("status") != "active":
            raise HTTPException(status_code=409, detail={"code": "instruction_not_active"})
        if row.get("required_action") in {"write_result", "upload_photos_and_result"} and not text(payload.note):
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_result_required"})
        if row.get("required_action") in {"upload_photos", "upload_photos_and_result"} and not await db[ORDER_TRACKING_EVIDENCE].count_documents({"user_id": context["merchant_id"], "instruction_id": row["id"], "created_by": context["actor_id"], "status": "submitted"}):
            raise HTTPException(status_code=409, detail={"code": "customer_service_instruction_photo_evidence_required"})
        if row.get("edit_flow") == 1:
            # This durable fence shares the same instruction document as resend.
            # Once execution submission starts, its revision cannot be replaced.
            # A crash before the task write permits retry at this same revision.
            fenced = await db[ORDER_TRACKING_INSTRUCTIONS].update_one({
                "user_id": context["merchant_id"], "id": row["id"], "status": "active",
                "edit_phase": "revision_sent", "edit_revision": payload.revision,
                "resolution_intent": None}, {"$set": {"edit_submission_started": True}})
            if not fenced.matched_count:
                raise HTTPException(409, detail={"code": "edit_flow_revision_mismatch"})
        now = _now()
        for task_id in set(payload.task_ids):
            await db[TASKS].update_one({"id": task_id, "merchant_id": context["merchant_id"], "assignee_id": context["actor_id"], "status": "pending"}, {"$set": {"status": "submitted", "submitted_at": now, "submitted_by": context["actor_id"], "confirmation": payload.confirmation, "result_note": text(payload.note), "submitted_revision": payload.revision}})
        await emit_instruction_notification(db, merchant_id=context["merchant_id"], instruction={**row, "notification_revision": f"{context['actor_id']}:{now.isoformat()}", "note": text(payload.note) or "أكد الموظف تنفيذ المطلوب للقطع المسندة إليه"}, event_type="submitted", recipient_ids={text(row.get("created_by"))} - {""}, sender_id=context["actor_id"])
        pending = await db[TASKS].count_documents({"merchant_id": context["merchant_id"], "instruction_id": row["id"], "status": "pending"})
        if not pending and row.get("edit_flow") == 1:
            return await complete_instruction(instruction_id, InstructionActionRequest(note=text(payload.note)), user)
        if not pending:
            updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update({"user_id": context["merchant_id"], "id": row["id"], "status": "active", "resolution_intent": None}, {"$set": {"status": "waiting_customer_service_approval", "submitted_at": now, "submitted_by": context["actor_id"], "submitted_by_name": text(user.get("name")), "submitted_result": text(payload.note), "updated_at": now}}, return_document=ReturnDocument.AFTER)
            if updated:
                await _record_approval_submission(db, merchant_id=context["merchant_id"], instruction=updated, actor_id=context["actor_id"], actor_name=text(user.get("name")))
                row = updated
        return {"ok": True, "waiting_customer_service_approval": not pending, "instruction": await scoped_instruction(db, context["merchant_id"], row, context["actor_id"])}

    @router.get("/search")
    async def search_orders(
        q: str = Query(min_length=2, max_length=120),
        limit: int = Query(default=20, ge=1, le=50),
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        actor, context = await tracking_manager_context(user)
        query = text(q).lstrip("#")
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        rows = await db.unified_orders.find(
            {
                "user_id": context["merchant_id"],
                "raw_by_source.salla_direct": {"$exists": True},
                "$or": [
                    {"order_number": pattern},
                    {"customer_name": pattern},
                    {"customer_mobile": pattern},
                ],
            },
            {
                "_id": 0,
                "order_number": 1,
                "order_date": 1,
                "order_status": 1,
                "customer_name": 1,
                "customer_mobile": 1,
                "shipping_city": 1,
            },
        ).sort("order_date", -1).limit(limit).to_list(limit)
        return {"items": rows, "total": len(rows), "query": query}

    @router.get("/orders/{order_number}")
    async def order_tracking(
        order_number: str,
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        actor, context = await tracking_manager_context(user)
        normalized = text(order_number).lstrip("#")
        try:
            order = await get_order(repository, user_id=context["merchant_id"], order_number=normalized)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "order_tracking_order_not_found"}) from exc
        workflow = await db[WORKFLOWS].find_one(
            {"user_id": context["merchant_id"], "order_number": normalized}, {"_id": 0},
        ) or {"order_number": normalized, "stage": "pending_review"}
        pieces = await db[PIECES].find(
            {"user_id": context["merchant_id"], "order_number": normalized}, {"_id": 0, "image_b64": 0},
        ).sort([("experiment_archived_at", 1), ("order_item_id", 1), ("unit_index", 1)]).to_list(10000)
        active_pieces = [row for row in pieces if row.get("experiment_archived_at") is None]
        piece_ids = [text(row.get("piece_id")) for row in pieces if text(row.get("piece_id"))]
        events = await _events_for_order(
            db,
            user_id=context["merchant_id"],
            order_number=normalized,
            piece_ids=piece_ids,
        )
        events.extend(_workflow_events(workflow))
        unique_events = {row["id"]: row for row in events}
        events = sorted(unique_events.values(), key=lambda row: row.get("occurred_at") or "")
        instruction_rows = await db[ORDER_TRACKING_INSTRUCTIONS].find(
            {"user_id": context["merchant_id"], "order_number": normalized}, {"_id": 0},
        ).sort("created_at", -1).to_list(500)
        instruction_ids = [text(row.get("id")) for row in instruction_rows if text(row.get("id"))]
        evidence_rows = (
            await db[ORDER_TRACKING_EVIDENCE].find(
                {
                    "user_id": context["merchant_id"],
                    "instruction_id": {"$in": instruction_ids},
                },
                {"_id": 0, "content": 0, "user_id": 0},
            ).sort("created_at", 1).to_list(1000)
            if instruction_ids
            else []
        )
        evidence_by_instruction: dict[str, list[dict[str, Any]]] = {}
        for evidence in evidence_rows:
            evidence["url"] = f"/api/order-tracking-notes/evidence/{text(evidence.get('id'))}"
            evidence_by_instruction.setdefault(text(evidence.get("instruction_id")), []).append(evidence)
        for instruction in instruction_rows:
            instruction["evidence"] = evidence_by_instruction.get(text(instruction.get("id")), [])
        instruction_by_id = {
            text(row.get("id")): row
            for row in instruction_rows
            if text(row.get("id"))
        }
        holds = await db[FULFILLMENT_HOLDS].find(
            {"user_id": context["merchant_id"], "order_number": normalized}, {"_id": 0, "before_states": 0},
        ).sort("created_at", -1).to_list(200)
        order_dict = _model_dict(order)
        item_by_id = {
            text(row.get("order_item_id") or row.get("id")): row
            for row in order_dict.get("items") or []
            if text(row.get("order_item_id") or row.get("id"))
        }
        piece_views = []
        for piece in active_pieces:
            piece_id = text(piece.get("piece_id"))
            order_item_id = text(piece.get("order_item_id"))
            piece_event_rows = [
                row for row in events
                if (
                    row.get("piece_id") == piece_id
                    or piece_id in set(row.get("piece_ids") or [])
                    or (
                        not row.get("piece_id")
                        and not row.get("piece_ids")
                        and (
                            row.get("source") != "customer_service"
                            or instruction_targets(
                                instruction_by_id.get(text(row.get("instruction_id"))) or {"scope": "order"},
                                piece_id=piece_id,
                                order_item_id=order_item_id,
                            )
                        )
                    )
                )
            ]
            piece_views.append({
                "piece_id": piece_id,
                "order_item_id": order_item_id,
                "unit_index": piece.get("unit_index"),
                "product_id": piece.get("product_id"),
                "product_name": piece.get("product_name") or (item_by_id.get(order_item_id) or {}).get("name") or "منتج",
                "sku": piece.get("sku"),
                "image_url": piece.get("selected_image_url") or piece.get("resolved_image_url") or piece.get("image_url"),
                "status": piece.get("status"),
                "stage": _piece_stage(piece, workflow),
                "stage_label": (
                    "تم التوصيل"
                    if text(workflow.get("stage")) == "delivered"
                    else "جاري التوصيل"
                    if text(workflow.get("stage")) == "delivering"
                    else STAGE_LABELS.get(
                        _piece_stage(piece, workflow),
                        _piece_stage(piece, workflow),
                    )
                ),
                "custody": _piece_custody(piece, workflow, order_dict),
                "responsible_employee_id": piece.get("responsible_employee_id"),
                "responsible_employee_name": piece.get("responsible_employee_name"),
                "supplier_id": piece.get("supplier_id"),
                "supplier_name": piece.get("supplier_name"),
                "file_number": piece.get("file_number"),
                "batch_id": piece.get("batch_id"),
                "active_hold_id": piece.get("active_hold_id"),
                "hold_note": piece.get("hold_note"),
                "timeline": piece_event_rows,
                "instructions": [
                    public_instruction(row) for row in instruction_rows
                    if (
                        text(row.get("status")) in {"active", "waiting_customer_service_approval"}
                        and instruction_targets(
                            row,
                            piece_id=piece_id,
                            order_item_id=order_item_id,
                        )
                    )
                ],
            })
        return {
            "order": order_dict,
            "workflow": {
                key: value for key, value in workflow.items()
                if key not in {"_id", "user_id"}
            },
            "current_stage": _current_stage(workflow, active_pieces),
            "current_stage_label": _current_stage_label(workflow, active_pieces),
            "timeline": events,
            "pieces": piece_views,
            "archived_piece_count": len(pieces) - len(active_pieces),
            "instructions": [await scoped_instruction(db, context["merchant_id"], row, context["actor_id"], True) for row in instruction_rows],
            "holds": holds,
            "stage_options": [{"value": key, "label": value} for key, value in STAGE_LABELS.items()],
            "action_options": [{"value": key, "label": value} for key, value in ACTION_LABELS.items()],
            "capabilities": {
                "can_manage": _can_manage_tracking_instructions(actor, context),
                "edit_flow_version": 1,
            },
        }

    @router.post("/orders/{order_number}/instructions", status_code=201)
    async def create_instruction(
        order_number: str,
        payload: TrackingInstructionCreate,
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        actor, context = await tracking_manager_context(user)
        if payload.action_type not in ACTION_TYPES:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_action_invalid"})
        if payload.priority not in NOTE_PRIORITIES:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_priority_invalid"})
        if payload.enforcement not in ENFORCEMENT_LEVELS:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_enforcement_invalid"})
        if payload.required_action not in REQUIRED_ACTIONS:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_required_action_invalid"})
        requested_target_ids = list(dict.fromkeys(
            [text(payload.target_id)] + [text(value) for value in payload.target_ids]
        ))
        requested_target_ids = [value for value in requested_target_ids if value]
        if payload.scope != "order" and not requested_target_ids:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_target_required"})
        if payload.delivery_date:
            try:
                datetime.strptime(payload.delivery_date, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(status_code=422, detail={"code": "delivery_date_invalid"}) from exc
        if payload.delivery_time:
            try:
                datetime.strptime(payload.delivery_time, "%H:%M")
            except ValueError as exc:
                raise HTTPException(status_code=422, detail={"code": "delivery_time_invalid"}) from exc
        await ensure_order_tracking_instruction_indexes(db)
        normalized = text(order_number).lstrip("#")
        workflow = await db[WORKFLOWS].find_one(
            {"user_id": context["merchant_id"], "order_number": normalized}, {"_id": 0},
        ) or {"order_number": normalized, "stage": "pending_review"}
        try:
            order = await get_order(repository, user_id=context["merchant_id"], order_number=normalized)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail={"code": "order_tracking_order_not_found"}) from exc
        pieces = await db[PIECES].find(
            {
                "user_id": context["merchant_id"],
                "order_number": normalized,
                "$or": [{"experiment_archived_at": {"$exists": False}}, {"experiment_archived_at": None}],
            },
            {"_id": 0},
        ).to_list(10000)
        target_id_set = set(requested_target_ids)
        order_item_ids = {
            text(getattr(row, "order_item_id", None))
            for row in getattr(order, "items", None) or []
            if text(getattr(row, "order_item_id", None))
        }
        if any(change.order_item_id and change.order_item_id not in order_item_ids for change in payload.proposed_changes):
            raise HTTPException(status_code=422, detail={"code": "proposed_change_item_not_in_order"})
        piece_ids = {
            text(row.get("piece_id")) for row in pieces if text(row.get("piece_id"))
        }
        if payload.scope == "item" and not target_id_set.issubset(order_item_ids):
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_target_not_found"})
        if payload.scope == "piece" and not target_id_set.issubset(piece_ids):
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_target_not_found"})
        if payload.scope == "piece":
            target_pieces = [row for row in pieces if text(row.get("piece_id")) in target_id_set]
        elif payload.scope == "item":
            target_pieces = [row for row in pieces if text(row.get("order_item_id")) in target_id_set]
        else:
            target_pieces = pieces
        if payload.scope != "order" and pieces and not target_pieces:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_target_not_found"})
        ready_confirmations = await _revision_hold_confirmations(
            db, merchant_id=context["merchant_id"], order_number=normalized,
            item_ids=requested_target_ids, order=_model_dict(order), workflow=workflow,
            payload=payload, actor_id=context["actor_id"])
        target_stages = list(payload.target_stages)
        if "current_stage" in target_stages:
            target_stages = [row for row in target_stages if row != "current_stage"]
            target_stages.insert(0, _current_stage(workflow, target_pieces or pieces))
            target_stages = list(dict.fromkeys(target_stages))
        activated_piece_stages = {text(piece.get("piece_id")): _piece_stage(piece, workflow)
            for piece in target_pieces if _piece_stage(piece, workflow) in target_stages}
        activate_now = bool(activated_piece_stages) or (not target_pieces and _current_stage(workflow, []) in target_stages)
        if set(target_stages) == {"store_courier"}:
            courier_assignment = await db["store_delivery_assignments"].find_one({"user_id": context["merchant_id"], "$or": [{"order_id": normalized}, {"order_number": normalized}], "active": True, "status": {"$in": ["assigned", "out_for_delivery"]}})
            if not courier_assignment:
                activate_now = False
                activated_piece_stages = {}
        now = _now()
        instruction_id = f"customer-instruction-{uuid.uuid4().hex}"
        effective_enforcement = "completion_required" if payload.action_type in BLOCKING_ACTION_TYPES else "notice"
        instruction = {
            "id": instruction_id,
            "user_id": context["merchant_id"],
            "order_number": normalized,
            "scope": payload.scope,
            "target_id": requested_target_ids[0] if requested_target_ids else normalized,
            "target_ids": requested_target_ids,
            "action_type": payload.action_type,
            "action_label": ACTION_LABELS[payload.action_type],
            "task_protocol": 1 if payload.action_type in BLOCKING_ACTION_TYPES else None,
            "thread_protocol": 1,
            "proposed_changes": [change.model_dump() for change in payload.proposed_changes],
            "priority": payload.priority,
            "note": text(payload.note),
            "target_stages": target_stages,
            "target_stage_labels": [STAGE_LABELS[row] for row in target_stages],
            "enforcement": effective_enforcement,
            "required_action": payload.required_action if payload.action_type in BLOCKING_ACTION_TYPES else "none",
            "approval_required": payload.action_type in BLOCKING_ACTION_TYPES,
            "delivery_date": payload.delivery_date,
            "delivery_time": payload.delivery_time,
            "status": "active",
            "operational_hold": payload.action_type in BLOCKING_ACTION_TYPES and activate_now,
            "activation_state": "active" if activate_now else "scheduled",
            "activated_piece_stages": activated_piece_stages,
            "ready_item_confirmations": ready_confirmations,
            "target_piece_ids": [text(row.get("piece_id")) for row in target_pieces if text(row.get("piece_id"))],
            "acknowledged_by_ids": [],
            "acknowledgment_history": [],
            "created_at": now,
            "created_by": context["actor_id"],
            "created_by_name": text(actor.get("name") or actor.get("email")) or "خدمة العملاء",
            "updated_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }
        if payload.edit_flow:
            if payload.action_type not in {"edit_product", "edit_order"}:
                raise HTTPException(422, detail={"code": "edit_flow_action_invalid"})
            baseline_ids = order_item_ids if payload.scope == "order" else {text(piece.get("order_item_id")) for piece in target_pieces} or target_id_set
            instruction.update(edit_flow=1, edit_phase="awaiting_stop", edit_baseline=edit_snapshot(_model_dict(order).get("items") or [], baseline_ids), approval_required=False, proposed_changes=[])
        await db[ORDER_TRACKING_INSTRUCTIONS].insert_one(dict(instruction))
        hold_id = None
        driver_instruction_id = None
        before_states: list[dict[str, Any]] = []
        try:
            if instruction["operational_hold"]:
                hold_id, before_states = await _create_operational_hold(
                    db,
                    merchant_id=context["merchant_id"],
                    order_number=normalized,
                    pieces=[piece for piece in target_pieces if text(piece.get("piece_id")) in activated_piece_stages],
                    instruction=instruction,
                    actor=actor,
                )
                if hold_id:
                    instruction["hold_id"] = hold_id
                    await db[ORDER_TRACKING_INSTRUCTIONS].update_one(
                        {"user_id": context["merchant_id"], "id": instruction_id},
                        {"$set": {"hold_id": hold_id, "updated_at": _now()}},
                    )
            snapshot = instruction_snapshot(instruction)
            workflow_update: dict[str, Any] = {
                "$addToSet": {"customer_service_instructions": snapshot},
                "$set": {"updated_at": _now()},
            }
            if instruction["operational_hold"]:
                workflow_update["$addToSet"]["customer_service_blocking_instruction_ids"] = instruction_id
                workflow_update["$set"].update({
                    "customer_service_hold_active": True,
                    "customer_service_hold_reason": instruction["note"],
                })
            await db[WORKFLOWS].update_one(
                {"user_id": context["merchant_id"], "order_number": normalized},
                workflow_update,
                upsert=True,
            )
            for target_piece in target_pieces:
                piece_id = text(target_piece.get("piece_id"))
                piece_snapshot = {**snapshot, "scope": "piece", "target_id": piece_id, "target_ids": [piece_id]}
                await db[PIECES].update_one(
                    {"user_id": context["merchant_id"], "piece_id": piece_id},
                    {"$addToSet": {"customer_service_instructions": piece_snapshot}, "$set": {"updated_at": _now()}},
                )
            driver_instruction_id = await _materialize_driver_instruction(
                db,
                merchant_id=context["merchant_id"],
                instruction=instruction,
            )
            if driver_instruction_id:
                instruction["driver_instruction_id"] = driver_instruction_id
                await db[ORDER_TRACKING_INSTRUCTIONS].update_one(
                    {"user_id": context["merchant_id"], "id": instruction_id},
                    {"$set": {"driver_instruction_id": driver_instruction_id}},
                )
            event = {
                "id": uuid.uuid4().hex,
                "user_id": context["merchant_id"],
                "order_number": normalized,
                "instruction_id": instruction_id,
                "event_type": "customer_service_instruction_created",
                "actor_id": context["actor_id"],
                "actor_name": instruction["created_by_name"],
                "note": instruction["note"],
                "target_stages": target_stages,
                "enforcement": instruction["enforcement"],
                "occurred_at": now,
            }
            await db[ORDER_TRACKING_INSTRUCTION_EVENTS].insert_one(event)
            notification_count = await _notify_current_responsibilities(
                db,
                merchant_id=context["merchant_id"],
                workflow=workflow,
                pieces=target_pieces,
                instruction=instruction,
            )
        except Exception:
            if hold_id:
                before_by_id = {text(row.get("piece_id")): row for row in before_states}
                for piece_id, before in before_by_id.items():
                    await db[PIECES].update_one(
                        {"user_id": context["merchant_id"], "piece_id": piece_id, "active_hold_id": hold_id},
                        release_piece_update(before, _now()),
                    )
                await db[FULFILLMENT_HOLDS].delete_one({"user_id": context["merchant_id"], "id": hold_id})
            await db[ORDER_TRACKING_INSTRUCTIONS].delete_one({"user_id": context["merchant_id"], "id": instruction_id})
            await db[TASKS].delete_many({"merchant_id": context["merchant_id"], "instruction_id": instruction_id})
            await db[NOTIFICATIONS].delete_many({"merchant_id": context["merchant_id"], "instruction_id": instruction_id})
            await db[WORKFLOWS].update_one(
                {"user_id": context["merchant_id"], "order_number": normalized},
                {"$pull": {
                    "customer_service_instructions": {"id": instruction_id},
                    "customer_service_blocking_instruction_ids": instruction_id,
                }},
            )
            await db[PIECES].update_many(
                {"user_id": context["merchant_id"], "order_number": normalized},
                {"$pull": {"customer_service_instructions": {"id": instruction_id}}},
            )
            if instruction["operational_hold"]:
                remaining_holds = await db[ORDER_TRACKING_INSTRUCTIONS].count_documents({
                    "user_id": context["merchant_id"],
                    "order_number": normalized,
                    "status": {"$in": ["active", "waiting_customer_service_approval"]},
                    "operational_hold": True,
                })
                if not remaining_holds:
                    await db[WORKFLOWS].update_one(
                        {"user_id": context["merchant_id"], "order_number": normalized},
                        {"$set": {"customer_service_hold_active": False}, "$unset": {"customer_service_hold_reason": ""}},
                    )
            if driver_instruction_id:
                await db[STORE_DELIVERY_INSTRUCTIONS].delete_one({
                    "user_id": context["merchant_id"],
                    "id": driver_instruction_id,
                    "source_tracking_instruction_id": instruction_id,
                })
            raise
        return {
            "ok": True,
            "instruction": public_instruction(instruction),
            "notification_count": notification_count,
            "current_stage_resolved": _current_stage(workflow, target_pieces or pieces),
        }

    @router.post("/instructions/{instruction_id}/acknowledge")
    async def acknowledge_instruction(
        instruction_id: str,
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        await authorized_instruction(instruction_id, user)
        _, target, _ = await authorized_instruction(instruction_id, user)
        if text(user.get("id")) not in await recipients(db, text(target.get("user_id")), target):
            raise HTTPException(status_code=409, detail={"code": "instruction_stage_not_reached"})
        if target.get("thread_protocol"):
            owned = await ensure_instruction_tasks(db, text(target.get("user_id")), target)
            if not any(task.get("assignee_id") == text(user.get("id")) and task.get("current", True) for task in owned):
                raise HTTPException(status_code=403, detail={"code": "instruction_task_not_assigned"})
        context = await _actor_context(db, user)
        instruction = await db[ORDER_TRACKING_INSTRUCTIONS].find_one(
            {"user_id": context["merchant_id"], "id": text(instruction_id), "status": "active"},
            {"_id": 0},
        )
        if not instruction:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_not_found"})
        now = _now()
        history = {
            "actor_id": context["actor_id"],
            "actor_name": text(user.get("name") or user.get("email")),
            "acknowledged_at": now,
        }
        updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": instruction["id"],
                "status": {"$in": ["active", "waiting_customer_service_approval"]},
            },
            {
                "$addToSet": {"acknowledged_by_ids": context["actor_id"]},
                "$push": {"acknowledgment_history": history},
                "$set": {"last_acknowledged_at": now, "updated_at": now},
            },
            return_document=ReturnDocument.AFTER,
            projection={"_id": 0, "user_id": 0},
        )
        if instruction.get("thread_protocol"):
            tasks = await ensure_instruction_tasks(db, context["merchant_id"], instruction)
            for task in tasks:
                if task.get("assignee_id") == context["actor_id"] and task.get("current", True):
                    await db[TASKS].update_one({"id": task["id"], "assignee_id": context["actor_id"]}, {"$set": {"acknowledged_at": now, "acknowledged_by": context["actor_id"]}})
            await emit_instruction_notification(db, merchant_id=context["merchant_id"], instruction={**instruction, "notification_revision": f"ack:{context['actor_id']}:{now.isoformat()}", "notification_metadata": {"actor_id": context["actor_id"], "actor_name": history["actor_name"], "piece_ids": [task["piece_id"] for task in tasks if task.get("assignee_id") == context["actor_id"]]}}, event_type="acknowledged", recipient_ids={text(instruction.get("created_by"))} - {""}, sender_id=context["actor_id"])
        await _sync_instruction_snapshot(
            db,
            merchant_id=context["merchant_id"],
            instruction=updated,
        )
        await db[ORDER_TRACKING_INSTRUCTION_EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "order_number": instruction["order_number"],
            "instruction_id": instruction["id"],
            "event_type": "customer_service_instruction_acknowledged",
            "actor_id": context["actor_id"],
            "actor_name": history["actor_name"],
            "occurred_at": now,
        })
        return {"ok": True, "instruction": await scoped_instruction(db, context["merchant_id"], updated, context["actor_id"], _can_manage_tracking_instructions(user, context))}

    @router.post("/instructions/{instruction_id}/evidence")
    async def upload_instruction_evidence(
        instruction_id: str,
        files: list[UploadFile] = File(default=[]),
        result_note: str = Form(default=""),
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        await authorized_instruction(instruction_id, user)
        _, target, _ = await authorized_instruction(instruction_id, user)
        if text(user.get("id")) not in await recipients(db, text(target.get("user_id")), target):
            raise HTTPException(status_code=409, detail={"code": "instruction_stage_not_reached"})
        if target.get("thread_protocol"):
            owned = await ensure_instruction_tasks(db, text(target.get("user_id")), target)
            if not any(task.get("assignee_id") == text(user.get("id")) and task.get("current", True) for task in owned):
                raise HTTPException(status_code=403, detail={"code": "instruction_task_not_assigned"})
        context = await _actor_context(db, user)
        instruction = await db[ORDER_TRACKING_INSTRUCTIONS].find_one(
            {
                "user_id": context["merchant_id"],
                "id": text(instruction_id),
                "status": {"$in": ["active", "waiting_customer_service_approval"]},
            },
            {"_id": 0},
        )
        if not instruction:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_not_found"})
        required_action = text(instruction.get("required_action")) or "none"
        if required_action not in {"upload_photos", "upload_photos_and_result"}:
            raise HTTPException(status_code=409, detail={"code": "customer_service_instruction_photo_evidence_not_requested"})
        if not files or len(files) > MAX_EVIDENCE_IMAGES:
            raise HTTPException(status_code=422, detail={
                "code": "customer_service_instruction_photo_count_invalid",
                "max_images": MAX_EVIDENCE_IMAGES,
            })
        if required_action == "upload_photos_and_result" and not text(result_note):
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_result_required"})
        await ensure_order_tracking_instruction_indexes(db)
        now = _now()
        saved = []
        try:
            for upload in files:
                declared = text(upload.content_type).casefold()
                if declared not in ALLOWED_EVIDENCE_TYPES:
                    raise HTTPException(status_code=415, detail={"code": "customer_service_instruction_evidence_image_required"})
                data = await upload.read(MAX_EVIDENCE_IMAGE_BYTES + 1)
                if not data or len(data) > MAX_EVIDENCE_IMAGE_BYTES:
                    raise HTTPException(status_code=413, detail={"code": "customer_service_instruction_evidence_size_invalid"})
                detected = _detected_image_type(data)
                if detected != declared:
                    raise HTTPException(status_code=415, detail={"code": "customer_service_instruction_evidence_signature_invalid"})
                evidence_id = f"customer-evidence-{uuid.uuid4().hex}"
                row = {
                    "id": evidence_id,
                    "user_id": context["merchant_id"],
                    "instruction_id": instruction["id"],
                    "order_number": instruction["order_number"],
                    "piece_ids": list(instruction.get("target_piece_ids") or []),
                    "filename": text(upload.filename)[:180],
                    "content_type": detected,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "content": Binary(data),
                    "status": "submitted",
                    "created_at": now,
                    "created_by": context["actor_id"],
                    "created_by_name": text(user.get("name") or user.get("email")),
                }
                await db[ORDER_TRACKING_EVIDENCE].insert_one(row)
                saved.append({
                    "id": evidence_id,
                    "url": f"/api/order-tracking-notes/evidence/{evidence_id}",
                    "content_type": detected,
                    "size": len(data),
                })
        except Exception:
            if saved:
                await db[ORDER_TRACKING_EVIDENCE].delete_many({
                    "user_id": context["merchant_id"],
                    "id": {"$in": [row["id"] for row in saved]},
                })
            raise
        if instruction.get("task_protocol"):
            await db[ORDER_TRACKING_INSTRUCTIONS].update_one({"user_id": context["merchant_id"], "id": instruction["id"]}, {"$push": {"evidence_ids": {"$each": [row["id"] for row in saved]}}})
            return {"ok": True, "waiting_customer_service_approval": False, "instruction": await scoped_instruction(db, context["merchant_id"], instruction, context["actor_id"]), "evidence": saved}
        status_value = (
            "waiting_customer_service_approval"
            if instruction.get("approval_required")
            else "active"
        )
        updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update(
            {"user_id": context["merchant_id"], "id": instruction["id"]},
            {
                "$set": {
                    "status": status_value,
                    "submitted_at": now,
                    "submitted_by": context["actor_id"],
                    "submitted_by_name": text(user.get("name") or user.get("email")),
                    "submitted_result": text(result_note) or None,
                    "updated_at": now,
                },
                "$push": {"evidence_ids": {"$each": [row["id"] for row in saved]}},
            },
            return_document=ReturnDocument.AFTER,
            projection={"_id": 0, "user_id": 0},
        )
        if not instruction.get("approval_required"):
            return await complete_instruction(
                instruction["id"],
                InstructionActionRequest(note=text(result_note) or "تم رفع الصور المطلوبة"),
                user,
            )
        await _record_approval_submission(
            db,
            merchant_id=context["merchant_id"],
            instruction=updated,
            actor_id=context["actor_id"],
            actor_name=text(user.get("name") or user.get("email")),
        )
        return {
            "ok": True,
            "waiting_customer_service_approval": True,
            "instruction": updated,
            "evidence": saved,
        }

    @router.get("/evidence/{evidence_id}")
    async def get_instruction_evidence(
        evidence_id: str,
        user: dict = Depends(instruction_user),
    ) -> Response:
        context = await _actor_context(db, user)
        row = await db[ORDER_TRACKING_EVIDENCE].find_one({
            "user_id": context["merchant_id"],
            "id": text(evidence_id),
        })
        if not row:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_evidence_not_found"})
        _, parent, can_manage = await authorized_instruction(row["instruction_id"], user, history=True)
        if text(parent.get("created_by")) != context["actor_id"] and row.get("created_by") != context["actor_id"]:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_evidence_not_found"})
        return Response(
            content=bytes(row["content"]),
            media_type=text(row.get("content_type")) or "image/jpeg",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.post("/instructions/{instruction_id}/approve")
    async def approve_instruction(
        instruction_id: str,
        payload: InstructionApprovalRequest,
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        actor, context = await tracking_manager_context(user)
        instruction = await db[ORDER_TRACKING_INSTRUCTIONS].find_one(
            {
                "user_id": context["merchant_id"],
                "id": text(instruction_id),
                "status": "waiting_customer_service_approval",
            },
            {"_id": 0},
        )
        if not instruction:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_waiting_approval_not_found"})
        if instruction.get("action_type") in BLOCKING_ACTION_TYPES and text(instruction.get("created_by")) != context["actor_id"]:
            raise HTTPException(status_code=403, detail={"code": "instruction_creator_resume_required"})
        return await complete_instruction(
            instruction["id"],
            InstructionActionRequest(note=text(payload.note) or "وافقت خدمة العملاء على التنفيذ"),
            actor,
        )

    @router.post("/instructions/{instruction_id}/reject")
    async def reject_instruction(
        instruction_id: str,
        payload: InstructionApprovalRequest,
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        actor, context = await tracking_manager_context(user)
        reason = text(payload.note)
        if not reason:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_rejection_reason_required"})
        existing = await db[ORDER_TRACKING_INSTRUCTIONS].find_one({"user_id": context["merchant_id"], "id": text(instruction_id), "status": "waiting_customer_service_approval"})
        if existing and existing.get("action_type") in BLOCKING_ACTION_TYPES and text(existing.get("created_by")) != context["actor_id"]:
            raise HTTPException(status_code=403, detail={"code": "instruction_creator_resume_required"})
        if existing and existing.get("task_protocol"):
            tasks = await ensure_instruction_tasks(db, context["merchant_id"], existing)
            retry_ids = set((existing.get("resolution_intent") or {}).get("task_ids") or []) if (existing.get("resolution_intent") or {}).get("kind") == "reject" else set()
            allowed_ids = {task["id"] for task in tasks if task["status"] == "submitted" or task["id"] in retry_ids}
            if not payload.task_ids or not set(payload.task_ids).issubset(allowed_ids):
                raise HTTPException(status_code=422, detail={"code": "instruction_rejection_tasks_required"})
        if not existing:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_waiting_approval_not_found"})
        resolution = await _claim_instruction_resolution(db, merchant_id=context["merchant_id"], instruction=existing, actor_id=context["actor_id"], kind="reject", task_ids=payload.task_ids)
        if existing.get("task_protocol"):
            await db[TASKS].update_many({"merchant_id": context["merchant_id"], "instruction_id": existing["id"], "id": {"$in": payload.task_ids}}, {"$set": {"status": "pending", "rejection_note": reason}, "$unset": {"submitted_at": "", "confirmation": ""}})
        now = _now()
        updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": text(instruction_id),
                "status": "waiting_customer_service_approval",
                "resolution_intent.id": resolution["id"],
            },
            {"$unset": {"resolution_intent": ""}, "$set": {
                "status": "active",
                "rejected_at": now,
                "rejected_by": context["actor_id"],
                "rejected_by_name": text(actor.get("name") or actor.get("email")),
                "rejection_note": reason,
                "updated_at": now,
            }},
            return_document=ReturnDocument.AFTER,
            projection={"_id": 0, "user_id": 0},
        )
        if not updated:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_waiting_approval_not_found"})
        await _sync_instruction_snapshot(
            db,
            merchant_id=context["merchant_id"],
            instruction=updated,
        )
        await db[ORDER_TRACKING_INSTRUCTION_EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "order_number": updated["order_number"],
            "instruction_id": updated["id"],
            "event_type": "customer_service_instruction_rejected",
            "actor_id": context["actor_id"],
            "actor_name": text(actor.get("name") or actor.get("email")),
            "note": reason,
            "occurred_at": now,
        })
        await _resolve_instruction_alerts(
            db,
            instruction_id=updated["id"],
            approval_only=True,
        )
        rejected_recipients = None
        if updated.get("task_protocol"):
            rejected_recipients = {task["assignee_id"] for task in tasks if task["id"] in payload.task_ids and task.get("assignee_id")}
        await emit_instruction_notification(db, merchant_id=context["merchant_id"], instruction=updated,
            event_type="rejected", recipient_ids=rejected_recipients, sender_id=context["actor_id"])
        return {"ok": True, "instruction": await scoped_instruction(db, context["merchant_id"], updated, context["actor_id"], _can_manage_tracking_instructions(user, context))}

    @router.post("/instructions/{instruction_id}/complete")
    async def complete_instruction(
        instruction_id: str,
        payload: InstructionActionRequest,
        user: dict = Depends(instruction_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        instruction = await db[ORDER_TRACKING_INSTRUCTIONS].find_one(
            {"user_id": context["merchant_id"], "id": text(instruction_id)}, {"_id": 0},
        )
        if not instruction:
            raise HTTPException(status_code=404, detail={"code": "customer_service_instruction_not_found"})
        if instruction.get("edit_flow") == 1 and instruction.get("status") == "completed":
            if text(instruction.get("completed_by")) != context["actor_id"] or not await db[TASKS].find_one({
                "merchant_id": context["merchant_id"], "instruction_id": instruction["id"],
                "status": "submitted", "submitted_by": context["actor_id"],
                "submitted_revision": instruction.get("edit_revision")}):
                raise HTTPException(403, detail={"code": "instruction_task_not_assigned"})
            return {"ok": True, "already_completed": True,
                    "instruction": {"id": instruction["id"], "status": "completed"}}
        employee_edit_resume = False
        if instruction.get("edit_flow") == 1 and instruction.get("status") != "completed":
            edit_tasks = await ensure_instruction_tasks(db, context["merchant_id"], instruction)
            employee_edit_resume = can_resume_edit(instruction, edit_tasks, context["actor_id"])
            if not employee_edit_resume:
                raise HTTPException(409, detail={"code": "edit_flow_execution_pending"})
            require_sent(instruction, await current_edit_snapshot(instruction, context["merchant_id"]), instruction.get("edit_revision"))
        if instruction.get("action_type") not in BLOCKING_ACTION_TYPES:
            projected = await scoped_instruction(db, context["merchant_id"], instruction, context["actor_id"], True)
            if text(instruction.get("created_by")) != context["actor_id"]:
                raise HTTPException(status_code=403, detail={"code": "instruction_creator_close_required"})
            if instruction.get("status") in {"active", "waiting_customer_service_approval"} and not projected["can_close_instruction"]:
                raise HTTPException(status_code=409, detail={"code": "instruction_acknowledgments_pending"})
        if instruction.get("action_type") in BLOCKING_ACTION_TYPES and not employee_edit_resume and _can_manage_tracking_instructions(user, context) and text(instruction.get("created_by")) != context["actor_id"]:
            raise HTTPException(status_code=403, detail={"code": "instruction_creator_resume_required"})
        await authorized_instruction(instruction_id, user)
        if instruction.get("task_protocol"):
            tasks = await ensure_instruction_tasks(db, context["merchant_id"], instruction)
            if not tasks or any(task["status"] != "submitted" for task in tasks):
                raise HTTPException(status_code=409, detail={"code": "instruction_tasks_pending"})
            if not employee_edit_resume and not _can_manage_tracking_instructions(user, context):
                raise HTTPException(status_code=403, detail={"code": "customer_service_approval_required"})
        can_manage_instruction = employee_edit_resume or _can_manage_tracking_instructions(user, context)
        if text(instruction.get("status")) not in {"active", "waiting_customer_service_approval"}:
            if text(instruction.get("status")) == "completed":
                repaired_at = _now()
                await db[WORKFLOWS].update_one(
                    {"user_id": context["merchant_id"], "order_number": instruction["order_number"]},
                    {
                        "$pull": {
                            "customer_service_instructions": {"id": instruction["id"]},
                            "customer_service_blocking_instruction_ids": instruction["id"],
                        },
                        "$set": {"updated_at": repaired_at},
                    },
                )
                await db[PIECES].update_many(
                    {"user_id": context["merchant_id"], "order_number": instruction["order_number"]},
                    {"$pull": {"customer_service_instructions": {"id": instruction["id"]}}, "$set": {"updated_at": repaired_at}},
                )
                remaining_holds = await db[ORDER_TRACKING_INSTRUCTIONS].count_documents({
                    "user_id": context["merchant_id"],
                    "order_number": instruction["order_number"],
                    "status": {"$in": ["active", "waiting_customer_service_approval"]},
                    "operational_hold": True,
                })
                if not remaining_holds:
                    await db[WORKFLOWS].update_one(
                        {"user_id": context["merchant_id"], "order_number": instruction["order_number"]},
                        {"$set": {"customer_service_hold_active": False}, "$unset": {"customer_service_hold_reason": ""}},
                    )
                if text(instruction.get("driver_instruction_id")):
                    await db[STORE_DELIVERY_INSTRUCTIONS].update_one(
                        {"user_id": context["merchant_id"], "id": instruction["driver_instruction_id"]},
                        {"$set": {"status": "completed", "updated_at": _iso(repaired_at)}},
                    )
                await _resolve_instruction_alerts(db, instruction_id=instruction["id"])
            return {"ok": True, "instruction": public_instruction(instruction), "idempotent_replay": True}
        required_action = text(instruction.get("required_action")) or "none"
        completion_note = text(payload.note)
        if required_action in {"write_result", "upload_photos_and_result"} and not completion_note:
            raise HTTPException(status_code=422, detail={"code": "customer_service_instruction_result_required"})
        if required_action in {"upload_photos", "upload_photos_and_result"}:
            evidence_count = await db[ORDER_TRACKING_EVIDENCE].count_documents({
                "user_id": context["merchant_id"],
                "instruction_id": instruction["id"],
                "status": "submitted",
            })
            if not evidence_count:
                raise HTTPException(status_code=409, detail={"code": "customer_service_instruction_photo_evidence_required"})
        if instruction.get("approval_required") and not can_manage_instruction:
            now = _now()
            updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update(
                {"user_id": context["merchant_id"], "id": instruction["id"], "status": "active"},
                {"$set": {
                    "status": "waiting_customer_service_approval",
                    "submitted_at": now,
                    "submitted_by": context["actor_id"],
                    "submitted_by_name": text(user.get("name") or user.get("email")),
                    "submitted_result": completion_note or None,
                    "updated_at": now,
                }},
                return_document=ReturnDocument.AFTER,
                projection={"_id": 0, "user_id": 0},
            )
            if updated:
                await _record_approval_submission(
                    db,
                    merchant_id=context["merchant_id"],
                    instruction=updated,
                    actor_id=context["actor_id"],
                    actor_name=text(user.get("name") or user.get("email")),
                )
            return {"ok": True, "waiting_customer_service_approval": True, "instruction": updated}
        if instruction.get("operational_hold") and not can_manage_instruction:
            raise HTTPException(status_code=403, detail={"code": "fulfillment_hold_release_permission_required"})
        resolution = await _claim_instruction_resolution(db, merchant_id=context["merchant_id"], instruction=instruction, actor_id=context["actor_id"], kind="resume")
        await _release_linked_hold(
            db,
            merchant_id=context["merchant_id"],
            instruction=instruction,
            actor=user,
            note=completion_note,
            employee_edit_resume=employee_edit_resume,
        )
        now = _now()
        updated = await db[ORDER_TRACKING_INSTRUCTIONS].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": instruction["id"],
                "status": {"$in": ["active", "waiting_customer_service_approval"]},
                "resolution_intent.id": resolution["id"],
            },
            {"$unset": {"resolution_intent": ""}, "$set": {
                "status": "completed",
                "completed_at": now,
                "completed_by": context["actor_id"],
                "completed_by_name": text(user.get("name") or user.get("email")),
                "completion_note": completion_note or None,
                "updated_at": now,
            }},
            return_document=ReturnDocument.AFTER,
            projection={"_id": 0, "user_id": 0},
        )
        if not updated:
            current = await db[ORDER_TRACKING_INSTRUCTIONS].find_one({"user_id": context["merchant_id"], "id": instruction["id"]}, {"_id": 0})
            if current and current.get("status") == "completed":
                return {"ok": True, "idempotent_replay": True, "instruction": await scoped_instruction(db, context["merchant_id"], current, context["actor_id"], True)}
            raise HTTPException(status_code=409, detail={"code": "instruction_resolution_in_progress"})
        await db[WORKFLOWS].update_one(
            {"user_id": context["merchant_id"], "order_number": instruction["order_number"]},
            {
                "$pull": {
                    "customer_service_instructions": {"id": instruction["id"]},
                    "customer_service_blocking_instruction_ids": instruction["id"],
                },
                "$set": {"updated_at": now},
            },
        )
        remaining_blocks = await db[ORDER_TRACKING_INSTRUCTIONS].count_documents({
            "user_id": context["merchant_id"],
            "order_number": instruction["order_number"],
            "status": {"$in": ["active", "waiting_customer_service_approval"]},
            "operational_hold": True,
        })
        if not remaining_blocks:
            await db[WORKFLOWS].update_one(
                {"user_id": context["merchant_id"], "order_number": instruction["order_number"]},
                {"$set": {"customer_service_hold_active": False}, "$unset": {"customer_service_hold_reason": ""}},
            )
        await db[PIECES].update_many(
            {"user_id": context["merchant_id"], "order_number": instruction["order_number"]},
            {"$pull": {"customer_service_instructions": {"id": instruction["id"]}}, "$set": {"updated_at": now}},
        )
        if text(instruction.get("driver_instruction_id")):
            await db[STORE_DELIVERY_INSTRUCTIONS].update_one(
                {"user_id": context["merchant_id"], "id": instruction["driver_instruction_id"]},
                {"$set": {"status": "completed", "updated_at": _iso(now)}},
            )
        await db[ORDER_TRACKING_INSTRUCTION_EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "order_number": instruction["order_number"],
            "instruction_id": instruction["id"],
            "event_type": "customer_service_instruction_completed",
            "actor_id": context["actor_id"],
            "actor_name": text(user.get("name") or user.get("email")),
            "note": completion_note or None,
            "occurred_at": now,
        })
        await _resolve_instruction_alerts(
            db,
            instruction_id=instruction["id"],
        )
        await emit_instruction_notification(db, merchant_id=context["merchant_id"],
            instruction={**updated, "note": completion_note or ""},
            event_type=("closed" if instruction.get("action_type") not in BLOCKING_ACTION_TYPES else "approved" if instruction.get("status") == "waiting_customer_service_approval" else "completed"),
            sender_id=context["actor_id"])
        return {"ok": True, "instruction": await scoped_instruction(db, context["merchant_id"], updated, context["actor_id"], _can_manage_tracking_instructions(user, context))}

    return router


__all__ = [
    "TrackingInstructionCreate",
    "ensure_order_tracking_instruction_indexes",
    "make_order_tracking_notes_router",
]
