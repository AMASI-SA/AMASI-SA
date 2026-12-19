"""Employee-to-supplier handoff for preparation pieces.

The reviewed PDF remains an immutable planning snapshot.  Employees work on
the materialised physical pieces: they can send selected product quantities to
one Mezan 2 supplier, reject unsent pieces outside their responsibility, and a
manager can reassign rejected pieces without deleting the original file.

This module is Mezan-only.  It performs no Salla, Qoyod, WhatsApp, email, or
external supplier-account writes.
"""
from __future__ import annotations

import re

import asyncio
import hashlib
import json
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from ai_store_access_contract import (
    effective_permissions,
    find_role_assignment,
    role_assignment_owner_user_id,
)
from mezan_supplier_management_routes import MEZAN_SUPPLIERS_V2
from supplier_category_service_policy import require_supplier_product_categories
from order_review_export_controls import user_can_manage_preparation
from order_review_routes import (
    WORKFLOWS,
    _merchant_user_id,
    _normalized,
    _require_reviewer,
    _text,
)
from order_tracking_notes import enforce_stage_instructions
from preparation_file_registry import REGISTRY, _assignable_employees
from preparation_progress_dates import employee_assignment_at, file_creation_at, progress_timestamp
from preparation_piece_operations import (
    PIECES,
    PIECE_EVENTS,
    PIECE_STATUS_ASSIGNED,
    PIECE_STATUS_BLOCKED,
    PIECE_STATUS_CANCELLED,
    PIECE_STATUS_IN_PROGRESS,
    PIECE_STATUS_READY_FOR_ASSEMBLY,
    PIECE_STATUS_READY_FOR_RECEIPT,
    PIECE_STATUS_RECEIVED,
)
from reviewed_preparation_batches import BATCHES
from supplier_dispatch_waiting_policy import annotate_waiting_pieces, require_current_under_review


DISPATCHES = "mezan_supplier_dispatches_v1"
DISPATCH_EVENTS = "mezan_supplier_dispatch_events_v1"
DISPATCH_STATUS_SENT = "sent"
DISPATCH_STATUS_READY = "ready"
DISPATCH_STATUS_PARTIAL = "partial_received"
DISPATCH_STATUS_RECEIVED = "received"
FILE_DISPATCH_COMPLETE_STATUSES = {
    DISPATCH_STATUS_SENT,
    DISPATCH_STATUS_READY,
    DISPATCH_STATUS_RECEIVED,
}
ASSIGNMENT_STATUS_UNASSIGNED = "unassigned_after_rejection"
MAX_SELECTIONS = 200
MAX_SELECTED_PIECES = 1500


class PreparationPieceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_key: str = Field(min_length=1, max_length=500)
    quantity: int = Field(ge=1, le=MAX_SELECTED_PIECES)


def _validate_selection_rows(
    values: list[PreparationPieceSelection],
) -> list[PreparationPieceSelection]:
    keys = [_text(row.group_key) for row in values]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate_piece_group")
    if sum(row.quantity for row in values) > MAX_SELECTED_PIECES:
        raise ValueError("piece_selection_limit_exceeded")
    return values


class _SelectionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=8, max_length=160)
    file_number: str = Field(min_length=1, max_length=120)
    selections: list[PreparationPieceSelection] = Field(
        min_length=1,
        max_length=MAX_SELECTIONS,
    )

    @field_validator("selections")
    @classmethod
    def validate_selections(
        cls,
        values: list[PreparationPieceSelection],
    ) -> list[PreparationPieceSelection]:
        return _validate_selection_rows(values)


class SupplierDispatchFileSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_number: str = Field(min_length=1, max_length=120)
    selections: list[PreparationPieceSelection] = Field(
        min_length=1,
        max_length=MAX_SELECTIONS,
    )

    @field_validator("selections")
    @classmethod
    def validate_selections(
        cls,
        values: list[PreparationPieceSelection],
    ) -> list[PreparationPieceSelection]:
        return _validate_selection_rows(values)


class CreateSupplierDispatchRequest(BaseModel):
    """Create one supplier file from one or more preparation files.

    ``file_number`` + ``selections`` remains accepted for deployed clients.
    New clients send ``files`` so one supplier file can preserve several source
    preparation-file blocks without merging their assignment history.
    """

    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=8, max_length=160)
    supplier_id: str = Field(min_length=1, max_length=160)
    note: str | None = Field(default=None, max_length=1000)
    file_number: str | None = Field(default=None, max_length=120)
    selections: list[PreparationPieceSelection] | None = Field(
        default=None,
        max_length=MAX_SELECTIONS,
    )
    files: list[SupplierDispatchFileSelection] = Field(
        default_factory=list,
        max_length=MAX_SELECTIONS,
    )

    @model_validator(mode="after")
    def validate_file_selections(self) -> "CreateSupplierDispatchRequest":
        legacy_used = bool(_text(self.file_number) or self.selections)
        if self.files and legacy_used:
            raise ValueError("mixed_supplier_dispatch_selection_modes")
        if not self.files:
            if not _text(self.file_number) or not self.selections:
                raise ValueError("supplier_dispatch_files_required")
            _validate_selection_rows(self.selections)
        rows = self.file_requests()
        file_numbers = [_text(row.file_number) for row in rows]
        if len(file_numbers) != len(set(file_numbers)):
            raise ValueError("duplicate_supplier_dispatch_file")
        if sum(len(row.selections) for row in rows) > MAX_SELECTIONS:
            raise ValueError("piece_selection_limit_exceeded")
        if sum(
            selection.quantity
            for row in rows
            for selection in row.selections
        ) > MAX_SELECTED_PIECES:
            raise ValueError("piece_selection_limit_exceeded")
        return self

    def file_requests(self) -> list[SupplierDispatchFileSelection]:
        if self.files:
            return list(self.files)
        return [SupplierDispatchFileSelection(
            file_number=_text(self.file_number),
            selections=list(self.selections or []),
        )]


class RejectPreparationPiecesRequest(_SelectionsRequest):
    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        reason = _text(value)
        if len(reason) < 3:
            raise ValueError("preparation_rejection_reason_required")
        return reason


class ReassignPreparationPiecesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=8, max_length=160)
    piece_ids: list[str] = Field(min_length=1, max_length=MAX_SELECTED_PIECES)
    responsible_employee_id: str = Field(min_length=1, max_length=120)
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("piece_ids")
    @classmethod
    def unique_piece_ids(cls, values: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            piece_id = _text(value)
            if not piece_id or piece_id in seen:
                raise ValueError("invalid_or_duplicate_piece_id")
            seen.add(piece_id)
            result.append(piece_id)
        return result


class MarkSupplierDispatchReadyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=1000)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _actor_id(user: dict[str, Any]) -> str:
    """Return the real employee id behind a merchant-scoped mobile principal."""
    return _text(user.get("_mobile_actor_id") or user.get("id"))


def _actor_name(user: dict[str, Any]) -> str:
    return _text(
        user.get("_mobile_actor_name")
        or user.get("_mobile_actor_email")
        or user.get("name")
        or user.get("email")
    ) or "موظف"


def _supplier_custody_employee(piece: dict[str, Any]) -> str:
    # Combined assignment records a different real operator in the audit field.
    # Current custody remains the responsible employee, including later moves.
    if _text(piece.get("assignment_request_id")) and _text(piece.get("assignment_responsible_employee_id")):
        return _text(piece.get("responsible_employee_id"))
    return _text(piece.get("sent_to_supplier_by_id"))


def _is_manager(user: dict[str, Any]) -> bool:
    role = _normalized(user.get("role"))
    return bool(
        role in {"owner", "admin", "operations"}
        or user.get("is_owner") is True
        or "orders.manage" in set(user.get("extra_permissions") or [])
    )


async def _require_preparation_worker(
    db: Any,
    user: Any,
    *,
    permission: str,
) -> dict[str, Any]:
    if not isinstance(user, dict):
        raise HTTPException(
            status_code=403,
            detail={"code": "preparation_manage_permission_required"},
        )
    if user_can_manage_preparation(user):
        return user
    assignment = await find_role_assignment(
        db,
        owner_user_id=role_assignment_owner_user_id(user),
        user_id=_text(user.get("id")),
    )
    if permission not in set(effective_permissions(assignment)):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "preparation_manage_permission_required",
                "permission": permission,
            },
        )
    return user


def _piece_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    try:
        unit_index = int(row.get("unit_index") or 0)
    except (TypeError, ValueError, OverflowError):
        unit_index = 0
    return (
        _text(row.get("order_number")),
        _text(row.get("order_item_id")),
        unit_index,
        _text(row.get("piece_id")),
    )


def _piece_dispatch_group_key(piece: dict[str, Any]) -> str:
    """Keep product cards separate when their required services differ.

    The reviewed-products catalog intentionally uses a product-level key, but
    supplier work happens at the physical-piece grain.  Reusing only that base
    key merged a personalised piece with a service-free piece and exposed the
    first piece's service list for both.  The derived key is deterministic and
    is used only by this supplier-dispatch API; the immutable stored group key
    remains unchanged for historical traceability.
    """
    base_key = _text(piece.get("group_key")) or _text(piece.get("piece_id"))
    services = sorted({
        (
            _text(
                service.get("service_id")
                or service.get("service_code")
                or service.get("service_name")
            ),
            _text(service.get("status")) or "pending",
        )
        for service in piece.get("services") or []
        if isinstance(service, dict)
        and _text(
            service.get("service_id")
            or service.get("service_code")
            or service.get("service_name")
        )
    })
    specifications = sorted({
        (
            _text(specification.get("spec_key") or specification.get("key")),
            _text(specification.get("name")),
            _text(specification.get("value")),
        )
        for specification in piece.get("service_specifications_snapshot") or []
        if isinstance(specification, dict)
        and (
            _text(specification.get("spec_key") or specification.get("key"))
            or _text(specification.get("name"))
            or _text(specification.get("value"))
        )
    })
    if not services:
        suffix = "none"
    else:
        encoded = json.dumps(
            {"services": services, "specifications": specifications},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        suffix = hashlib.sha256(encoded).hexdigest()[:20]
    # PreparationPieceSelection caps the public key at 500 characters.
    return f"{base_key[:470]}::service:{suffix}"


def _piece_selector_group_key(piece: dict[str, Any]) -> str:
    """Address one physical piece without depending on product-card grouping."""
    piece_id = _text(piece.get("piece_id") or piece.get("id"))
    return f"piece:{piece_id}" if piece_id else _piece_dispatch_group_key(piece)


def _supplier_receipt_awaiting_handoff(piece: dict[str, Any]) -> bool:
    """Live custody only: current eligibility is supplied by the shared read policy."""
    from preparation_received_stage import received_stage_eligible
    return received_stage_eligible(piece)


def plan_piece_selections(
    pieces: list[dict[str, Any]],
    selections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Choose deterministic physical pieces for product/quantity selections."""
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_piece_selector: dict[str, dict[str, Any]] = {}
    effective_keys_by_stored_key: dict[str, set[str]] = defaultdict(set)
    for piece in pieces:
        group_key = _piece_dispatch_group_key(piece)
        if group_key:
            by_group[group_key].append(piece)
        piece_selector = _piece_selector_group_key(piece)
        if piece_selector:
            by_piece_selector[piece_selector] = piece
        stored_key = _text(piece.get("group_key"))
        if stored_key and group_key:
            effective_keys_by_stored_key[stored_key].add(group_key)
    for rows in by_group.values():
        rows.sort(key=_piece_sort_key)

    planned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for selection in selections:
        group_key = _text(selection.get("group_key"))
        try:
            quantity = int(selection.get("quantity") or 0)
        except (TypeError, ValueError, OverflowError):
            quantity = 0
        if not group_key or quantity <= 0:
            raise ValueError("invalid_piece_selection")
        if group_key in seen:
            raise ValueError("duplicate_piece_group")
        seen.add(group_key)
        available = by_group.get(group_key) or []
        if not available and group_key in by_piece_selector:
            available = [by_piece_selector[group_key]]
        if not available:
            # Accept the pre-fix product key only when it resolves to exactly
            # one service-aware group.  Ambiguous stale clients must refresh.
            effective_keys = effective_keys_by_stored_key.get(group_key) or set()
            if len(effective_keys) == 1:
                available = by_group[next(iter(effective_keys))]
            elif len(effective_keys) > 1:
                raise ValueError("ambiguous_piece_group")
        if len(available) < quantity:
            raise ValueError("piece_quantity_exceeds_available")
        planned.extend(available[:quantity])
    return planned


def piece_is_available_for_supplier_dispatch(piece: dict[str, Any]) -> bool:
    """Return only pieces that still require their first supplier dispatch.

    A ``partial_received`` piece already completed at least one supplier invoice.
    It must not return to the employee's «send to supplier» queue: the employee
    opens the next supplier's receiving session and scans the same piece there,
    where the supplier is assigned directly for the remaining service.
    """
    if piece.get("experiment_archived_at") is not None:
        return False
    if _text(piece.get("assignment_status")) == ASSIGNMENT_STATUS_UNASSIGNED:
        return False
    if _text(piece.get("status")) in {
        PIECE_STATUS_BLOCKED,
        PIECE_STATUS_CANCELLED,
        PIECE_STATUS_RECEIVED,
        PIECE_STATUS_READY_FOR_ASSEMBLY,
    }:
        return False
    if _text(piece.get("supplier_receiving_session_id")):
        return False
    return _text(piece.get("supplier_dispatch_status")) == ""


def file_is_fully_dispatched(pieces: list[dict[str, Any]]) -> bool:
    """Return true only when every active physical piece was raised to a supplier."""
    active = [
        piece for piece in pieces
        if (
            _text(piece.get("status")) != PIECE_STATUS_CANCELLED
            and piece.get("experiment_archived_at") is None
        )
    ]
    return bool(active) and all(
        _text(piece.get("supplier_dispatch_status"))
        in FILE_DISPATCH_COMPLETE_STATUSES
        for piece in active
    )


def supplier_dispatch_blocker(
    piece: dict[str, Any],
    supplier: dict[str, Any],
) -> dict[str, Any] | None:
    """Require at least one unfinished service offered by the supplier."""
    supplier_service_ids = {
        _text(row.get("service_id"))
        for row in supplier.get("service_links") or []
        if _text(row.get("service_id"))
    }
    pending = [
        row
        for row in piece.get("services") or []
        if _text(row.get("service_id"))
        and _text(row.get("status")) != "completed"
    ]
    matching = [
        row for row in pending
        if _text(row.get("service_id")) in supplier_service_ids
    ]
    if matching:
        return None
    return {
        "code": "supplier_dispatch_service_mismatch",
        "message": "المورد المحدد لا يقدم خدمة متبقية مرتبطة بهذا المنتج.",
        "product_name": _text(piece.get("product_name")) or "منتج",
        "required_services": [
            {
                "service_id": _text(row.get("service_id")),
                "service_name": _text(row.get("service_name"))
                or _text(row.get("service_code"))
                or _text(row.get("service_id")),
            }
            for row in pending
        ],
    }


def supplier_dispatch_lines(
    pieces: list[dict[str, Any]],
    supplier: dict[str, Any],
) -> list[dict[str, Any]]:
    """Print only the unfinished services offered by this supplier."""
    supplier_service_ids = {
        _text(row.get("service_id"))
        for row in supplier.get("service_links") or []
        if _text(row.get("service_id"))
    }
    lines = _group_piece_products(pieces)
    for line in lines:
        line["services"] = [
            service
            for service in line.get("services") or []
            if (
                _text(service.get("service_id")) in supplier_service_ids
                and _text(service.get("status")) != "completed"
            )
        ]
    return lines


def supplier_dispatch_cards(
    pieces: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return one printable card per physical piece.

    Supplier receiving resolves a raw piece UUID, so the printed barcode must
    keep the physical-piece grain instead of reusing a grouped product/order
    barcode.  Product names remain in the operational snapshot for internal
    traceability, while the print template intentionally does not display
    them.
    """
    cards: list[dict[str, Any]] = []
    for piece in sorted(pieces, key=_piece_sort_key):
        piece_id = _text(piece.get("piece_id") or piece.get("id"))
        try:
            order_piece_count = max(
                1,
                int(piece.get("total_products_in_order") or 1),
            )
        except (TypeError, ValueError, OverflowError):
            order_piece_count = 1
        cards.append({
            "piece_id": piece_id or None,
            # The receiving parser accepts the raw deterministic UUID.  Its
            # hex alphabet is also safe for the compact Code 39 renderer.
            "barcode_value": piece_id or None,
            "order_number": _text(piece.get("order_number")) or None,
            "quantity": 1,
            "order_piece_count": order_piece_count,
            "shipping_company": _text(piece.get("shipping_company")) or None,
            "product_name": _text(piece.get("product_name")) or None,
            "sku": _text(piece.get("sku")) or None,
            "selected_image_url": _text(piece.get("selected_image_url")) or None,
            "resolved_image_url": _text(piece.get("resolved_image_url")) or None,
            "image_url": _text(piece.get("image_url")) or None,
            "specifications": list(piece.get("specifications_snapshot") or []),
            "product_options": dict(piece.get("product_options_snapshot") or {}),
            "service_specifications": list(
                piece.get("service_specifications_snapshot") or []
            ),
            "preparation_note": _text(piece.get("preparation_note")) or None,
        })
    return cards


def supplier_receiving_dispatch_blocker(
    piece: dict[str, Any],
    supplier_id: Any,
) -> dict[str, Any] | None:
    """Validate first-dispatch ownership while allowing direct partial receipt.

    ``partial_received`` proves that the physical piece already passed through a
    supplier invoice and still has unfinished services. A later supplier is
    therefore assigned by the receiving session itself; no second dispatch file
    or reassignment confirmation is required. ``sent`` and ``ready`` pieces keep
    the strict original-supplier check below.
    """
    dispatch_status = _text(piece.get("supplier_dispatch_status"))
    if not dispatch_status:
        return None  # Backward compatibility for historical files.
    if dispatch_status == DISPATCH_STATUS_PARTIAL:
        if list(piece.get("supplier_receiving_history") or []):
            return None
        return {
            "code": "supplier_piece_partial_history_missing",
            "message": (
                "حالة القطعة جزئية لكن سجل فاتورة المورد السابقة غير موجود؛ "
                "أوقف الاستلام وراجع سجل القطعة."
            ),
        }
    expected_supplier_id = _text(piece.get("supplier_id"))
    actual_supplier_id = _text(supplier_id)
    if expected_supplier_id and expected_supplier_id != actual_supplier_id:
        return {
            "code": "supplier_piece_dispatched_to_different_supplier",
            "message": "هذه القطعة مرسلة إلى مورد مختلف عن جلسة الاستلام الحالية.",
            "expected_supplier_id": expected_supplier_id,
            "expected_supplier_name": _text(piece.get("supplier_name")) or None,
        }
    if dispatch_status not in {DISPATCH_STATUS_SENT, DISPATCH_STATUS_READY}:
        return {
            "code": "supplier_piece_not_dispatched",
            "message": "حالة إرسال القطعة لا تسمح باستلامها من المورد.",
            "dispatch_status": dispatch_status,
        }
    return None


def _group_piece_products(
    pieces: list[dict[str, Any]], *, waiting_only: bool = False,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for piece in pieces:
        group_key = _piece_dispatch_group_key(piece)
        row = grouped.setdefault(group_key, {
            "group_key": group_key,
            "product_id": _text(piece.get("product_id")) or None,
            "product_name": _text(piece.get("product_name")) or "منتج",
            "sku": _text(piece.get("sku")) or None,
            "selected_image_url": _text(piece.get("selected_image_url")) or None,
            "resolved_image_url": _text(piece.get("resolved_image_url")) or None,
            "image_url": _text(piece.get("image_url")) or None,
            "services": [
                {
                    "service_id": _text(service.get("service_id")),
                    "service_name": _text(service.get("service_name"))
                    or _text(service.get("service_code")),
                    "status": _text(service.get("status")) or "pending",
                }
                for service in piece.get("services") or []
                if _text(service.get("service_id"))
            ],
            "order_status": piece.get("order_status"),
            "order_status_native": piece.get("order_status_native"),
            "waiting_review_eligible": piece.get("waiting_review_eligible") is True,
            "preparation_terminal": piece.get("preparation_terminal") is True,
            "quantity": 0,
            "available_quantity": 0,
            "sent_quantity": 0,
            "ready_quantity": 0,
            "received_quantity": 0,
            "supplier_received_quantity": 0,
            "order_numbers": [],
        })
        for field in ("selected_image_url", "resolved_image_url", "image_url"):
            if not _text(row.get(field)) and _text(piece.get(field)):
                row[field] = _text(piece.get(field))
        order_number = _text(piece.get("order_number"))
        if order_number and order_number not in row["order_numbers"]:
            row["order_numbers"].append(order_number)
        row["quantity"] += 1
        # Mixed operational rows are not an eligible waiting card. The separate
        # waiting_products projection below contains only eligible pieces.
        row["waiting_review_eligible"] = (
            row["waiting_review_eligible"] and piece.get("waiting_review_eligible") is True
        )
        # Product-grain consumers may hide a row only when all its pieces have
        # left preparation; mixed groups retain their active/history quantities.
        row["preparation_terminal"] = (
            row["preparation_terminal"] and piece.get("preparation_terminal") is True
        )
        for field in ("order_status", "order_status_native"):
            if row.get(field) != piece.get(field):
                row[field] = None
        dispatch_status = _text(piece.get("supplier_dispatch_status"))
        status = _text(piece.get("status"))
        if piece_is_available_for_supplier_dispatch(piece) and (
            not waiting_only or piece.get("waiting_review_eligible") is True
        ):
            row["available_quantity"] += 1
        if dispatch_status == DISPATCH_STATUS_SENT:
            row["sent_quantity"] += 1
        if dispatch_status == DISPATCH_STATUS_READY or status == PIECE_STATUS_READY_FOR_RECEIPT:
            row["ready_quantity"] += 1
        if (
            dispatch_status == DISPATCH_STATUS_RECEIVED
            or status == PIECE_STATUS_RECEIVED
        ) and not _text(piece.get("branch_handoff_at")):
            row["received_quantity"] += 1
        if _supplier_receipt_awaiting_handoff(piece):
            row["supplier_received_quantity"] += 1
    for row in grouped.values():
        row["order_numbers"].sort()
    return sorted(
        grouped.values(),
        key=lambda row: (_normalized(row.get("product_name")), row["group_key"]),
    )


def _hydrate_piece_images_from_batches(
    pieces: list[dict[str, Any]],
    batches: list[dict[str, Any]],
) -> None:
    """Restore image fields omitted by older materialised piece snapshots.

    Reviewed batches keep both the manual choice and the URL that successfully
    resolved while the supplier PDF was built.  Older physical piece records
    copied only the manual field, so a product using Salla's default image
    appeared blank in the employee workspace.  Hydration is response-local and
    performs no external or accounting writes.
    """
    lines_by_item: dict[tuple[str, str], dict[str, Any]] = {}
    lines_by_group: dict[tuple[str, str], dict[str, Any]] = {}
    for batch in batches:
        batch_id = _text(batch.get("id"))
        if not batch_id:
            continue
        for line in batch.get("lines") or []:
            if not isinstance(line, dict):
                continue
            order_item_id = _text(line.get("order_item_id"))
            group_key = _text(line.get("group_key"))
            if order_item_id:
                lines_by_item[(batch_id, order_item_id)] = line
            if group_key:
                lines_by_group[(batch_id, group_key)] = line

    for piece in pieces:
        batch_id = _text(piece.get("batch_id"))
        line = (
            lines_by_item.get((batch_id, _text(piece.get("order_item_id"))))
            or lines_by_group.get((batch_id, _text(piece.get("group_key"))))
        )
        if not line:
            continue
        candidates = [
            _text(value)
            for value in line.get("image_candidates") or []
            if _text(value)
        ]
        selected = (
            _text(piece.get("selected_image_url"))
            or _text(line.get("selected_image_url"))
        )
        resolved = (
            _text(piece.get("resolved_image_url"))
            or _text(line.get("resolved_image_url"))
        )
        source = (
            _text(piece.get("image_url"))
            or _text(line.get("image_url"))
            or resolved
            or (candidates[0] if candidates else "")
        )
        piece["selected_image_url"] = selected or None
        piece["resolved_image_url"] = resolved or None
        piece["image_url"] = source or None


def _hydrate_legacy_piece_identity(pieces: list[dict[str, Any]]) -> None:
    """Join an old SKU-less snapshot to its single canonical sibling.

    Preparation files created before product-identity reconciliation may hold
    two physical-piece groups for the same product: one complete group and one
    group whose Salla item snapshot omitted SKU/product identity.  Reconcile
    only inside the same batch and exact normalized product name, and only when
    every identified sibling agrees on one canonical identity.  The operation
    is response-local: piece IDs, order facts, customer options, services and
    the immutable database snapshot are not changed.
    """
    pieces_by_product: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for piece in pieces:
        batch_id = _text(piece.get("batch_id"))
        product_name = _normalized(piece.get("product_name"))
        if batch_id and product_name:
            pieces_by_product[(batch_id, product_name)].append(piece)

    for siblings in pieces_by_product.values():
        canonical_identities = {
            (
                _text(piece.get("group_key")),
                _text(piece.get("product_id")),
                _text(piece.get("sku")),
            )
            for piece in siblings
            if (
                _text(piece.get("group_key"))
                and _text(piece.get("sku"))
            )
        }
        if len(canonical_identities) != 1:
            continue
        group_key, product_id, sku = next(iter(canonical_identities))
        for piece in siblings:
            if _text(piece.get("sku")):
                continue
            piece["group_key"] = group_key
            piece["product_id"] = product_id or None
            piece["sku"] = sku


def _hydrate_piece_print_facts_from_batches(
    pieces: list[dict[str, Any]],
    batches: list[dict[str, Any]],
) -> None:
    """Restore printable customer/order facts for old and new piece records."""
    _hydrate_piece_images_from_batches(pieces, batches)
    lines_by_item: dict[tuple[str, str], dict[str, Any]] = {}
    lines_by_group: dict[tuple[str, str], dict[str, Any]] = {}
    for batch in batches:
        batch_id = _text(batch.get("id"))
        if not batch_id:
            continue
        for line in batch.get("lines") or []:
            if not isinstance(line, dict):
                continue
            order_item_id = _text(line.get("order_item_id"))
            group_key = _text(line.get("group_key"))
            if order_item_id:
                lines_by_item[(batch_id, order_item_id)] = line
            if group_key:
                lines_by_group[(batch_id, group_key)] = line

    for piece in pieces:
        batch_id = _text(piece.get("batch_id"))
        line = (
            lines_by_item.get((batch_id, _text(piece.get("order_item_id"))))
            or lines_by_group.get((batch_id, _text(piece.get("group_key"))))
        )
        if not line:
            continue
        if not _text(piece.get("shipping_company")):
            piece["shipping_company"] = _text(line.get("shipping_company")) or None
        if not piece.get("total_products_in_order"):
            try:
                piece["total_products_in_order"] = max(
                    1,
                    int(line.get("total_products_in_order") or 1),
                )
            except (TypeError, ValueError, OverflowError):
                piece["total_products_in_order"] = 1
        if piece.get("bundle_supplier_reference") is not None:
            # Parent file options can describe both garments; frozen leaf
            # specifications remain the printing authority for this piece.
            continue
        if not piece.get("specifications_snapshot"):
            piece["specifications_snapshot"] = list(
                line.get("file_spec_fields") or []
            )
        if not piece.get("product_options_snapshot"):
            piece["product_options_snapshot"] = dict(
                line.get("product_options") or {}
            )
        if not _text(piece.get("preparation_note")):
            piece["preparation_note"] = _text(
                line.get("preparation_note")
            ) or None
        if not piece.get("service_specifications_snapshot"):
            piece["service_specifications_snapshot"] = list(
                line.get("service_spec_fields") or []
            )


def _piece_products(
    pieces: list[dict[str, Any]], *, waiting_only: bool = False,
    registry_by_batch: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Expose one database-backed row per physical piece for native clients."""
    rows: list[dict[str, Any]] = []
    for piece in sorted(pieces, key=_piece_sort_key):
        dispatch_status = _text(piece.get("supplier_dispatch_status"))
        status = _text(piece.get("status"))
        rows.append({
            "group_key": _piece_selector_group_key(piece),
            "piece_id": _text(piece.get("piece_id") or piece.get("id")) or None,
            "order_item_id": _text(piece.get("order_item_id")) or None,
            "unit_index": int(piece.get("unit_index") or 0),
            "assigned_at": piece.get("assigned_at"),
            "employee_assigned_at": progress_timestamp(employee_assignment_at(
                piece, (registry_by_batch or {}).get(_text(piece.get("batch_id")), {}),
            )),
            "product_id": _text(piece.get("product_id")) or None,
            "product_name": _text(piece.get("product_name")) or "منتج",
            "sku": _text(piece.get("sku")) or None,
            "selected_image_url": _text(piece.get("selected_image_url")) or None,
            "resolved_image_url": _text(piece.get("resolved_image_url")) or None,
            "image_url": _text(piece.get("image_url")) or None,
            "services": [
                {
                    "service_id": _text(service.get("service_id")),
                    "service_name": _text(service.get("service_name"))
                    or _text(service.get("service_code")),
                    "status": _text(service.get("status")) or "pending",
                }
                for service in piece.get("services") or []
                if isinstance(service, dict) and _text(service.get("service_id"))
            ],
            "specifications": list(piece.get("specifications_snapshot") or []),
            "service_specifications": list(
                piece.get("service_specifications_snapshot") or []
            ),
            "product_options": dict(piece.get("product_options_snapshot") or {}),
            "order_status": piece.get("order_status"),
            "order_status_native": piece.get("order_status_native"),
            "waiting_review_eligible": piece.get("waiting_review_eligible") is True,
            "preparation_terminal": piece.get("preparation_terminal") is True,
            "quantity": 1,
            "available_quantity": int(piece_is_available_for_supplier_dispatch(piece) and (
                not waiting_only or piece.get("waiting_review_eligible") is True
            )),
            "sent_quantity": 1 if dispatch_status == DISPATCH_STATUS_SENT else 0,
            "ready_quantity": 1 if (
                dispatch_status == DISPATCH_STATUS_READY
                or status == PIECE_STATUS_READY_FOR_RECEIPT
            ) else 0,
            "received_quantity": 1 if (
                (
                    dispatch_status == DISPATCH_STATUS_RECEIVED
                    or status == PIECE_STATUS_RECEIVED
                )
                and not _text(piece.get("branch_handoff_at"))
            ) else 0,
            "supplier_received_quantity": int(_supplier_receipt_awaiting_handoff(piece)),
            # Build27 read-only custody projection. These facts already exist on
            # the physical piece; exposing them does not mutate workflow state.
            "assigned_at": piece.get("assigned_at"),
            "branch_handoff_at": piece.get("branch_handoff_at"),
            "branch_handoff_status": _text(piece.get("branch_handoff_status")) or None,
            "preparation_received_at": piece.get("preparation_received_at"),
            "preparation_received_by_name": _text(
                piece.get("preparation_received_by_name")
            ) or None,
            "assembly_status": _text(piece.get("assembly_status")) or None,
            "assembly_ready_at": piece.get("assembly_ready_at"),
            "handoff_awaiting_assembly": bool(
                _text(piece.get("branch_handoff_at"))
                and _text(piece.get("assembly_status")) != "ready"
            ),
            "order_numbers": (
                [_text(piece.get("order_number"))]
                if _text(piece.get("order_number"))
                else []
            ),
            "customer_service_instructions": list(
                piece.get("customer_service_instructions") or []
            ),
        })
    return rows


def _file_view(
    registry: dict[str, Any],
    pieces: list[dict[str, Any]],
    *,
    piece_grain: bool = False,
    waiting_only: bool = False,
) -> dict[str, Any]:
    project = _piece_products if piece_grain else _group_piece_products
    batch_id = _text(registry.get("batch_id")) or _text((pieces[0] if pieces else {}).get("batch_id"))
    date_options = {"registry_by_batch": {batch_id: registry}} if piece_grain else {}
    products = project(pieces, waiting_only=waiting_only, **date_options)
    live_products = project([piece for piece in pieces
                             if piece.get("preparation_terminal") is not True],
                            waiting_only=waiting_only, **date_options)
    waiting_products = project([piece for piece in pieces
                                if piece.get("waiting_review_eligible") is True
                                and piece_is_available_for_supplier_dispatch(piece)],
                               waiting_only=True, **date_options)
    return {
        "file_number": _text(registry.get("file_number"))
        or _text((pieces[0] if pieces else {}).get("file_number")),
        "batch_id": _text(registry.get("batch_id"))
        or _text((pieces[0] if pieces else {}).get("batch_id")),
        "file_title": _text(registry.get("file_title"))
        or _text((pieces[0] if pieces else {}).get("file_title")),
        "execution_status": _text(registry.get("execution_status")) or "assigned",
        "registered_at": registry.get("registered_at"),
        "file_created_at": progress_timestamp(file_creation_at(registry)),
        "piece_count": len(pieces),
        # Live queue counts are separate from immutable supplier history below.
        "in_progress_pieces": sum(row["sent_quantity"] + row["ready_quantity"] for row in live_products),
        "in_progress_products": sum(1 for row in live_products
                                    if row["sent_quantity"] + row["ready_quantity"] > 0),
        "available_quantity": sum(row["available_quantity"] for row in products),
        "sent_quantity": sum(row["sent_quantity"] for row in products),
        "ready_quantity": sum(row["ready_quantity"] for row in products),
        "received_quantity": sum(row["received_quantity"] for row in products),
        "supplier_received_quantity": sum(
            row["supplier_received_quantity"] for row in products
        ),
        "is_new": any(row["available_quantity"] > 0 for row in products),
        "products": products,
        "waiting_products": waiting_products,
    }


def employee_workspace_summary(
    files: list[dict[str, Any]],
    pieces: list[dict[str, Any]],
) -> dict[str, int]:
    waiting_review_pieces = sum(
        int(file_row.get("available_quantity") or 0)
        for file_row in files
    )
    in_progress_pieces = sum(
        int(file_row.get("in_progress_pieces", int(file_row.get("sent_quantity") or 0)
                         + int(file_row.get("ready_quantity") or 0)))
        for file_row in files
    )
    waiting_review_products = sum(
        1
        for file_row in files
        for product in file_row.get("products") or []
        if int(product.get("available_quantity") or 0) > 0
    )
    in_progress_products = sum(
        int(file_row.get("in_progress_products", sum(
            1 for product in file_row.get("products") or []
            if int(product.get("sent_quantity") or 0) + int(product.get("ready_quantity") or 0) > 0
        )))
        for file_row in files
    )
    received_awaiting_handoff = [
        row
        for row in pieces
        if (
            (
                _text(row.get("supplier_dispatch_status")) == DISPATCH_STATUS_RECEIVED
                or _text(row.get("status")) == PIECE_STATUS_RECEIVED
            )
            and not _text(row.get("branch_handoff_at"))
        )
    ]
    supplier_received = [
        row for row in pieces if _supplier_receipt_awaiting_handoff(row)
    ]
    received_order_numbers = {
        _text(row.get("order_number"))
        for row in received_awaiting_handoff
        if _text(row.get("order_number"))
    }
    handed_to_receiving_employee = [
        row
        for row in pieces
        if (
            _text(row.get("branch_handoff_at"))
            and _text(row.get("assembly_status")) != "ready"
        )
    ]
    return {
        "new_files": sum(1 for row in files if row["is_new"]),
        "available_to_send": sum(row["available_quantity"] for row in files),
        "sent": sum(row["sent_quantity"] for row in files),
        "ready": sum(row["ready_quantity"] for row in files),
        "received": sum(row["received_quantity"] for row in files),
        # The overview cards must use one physical-piece grain.  Keep the
        # product/order counters below for backwards compatibility only.
        "waiting_review_pieces": waiting_review_pieces,
        "in_progress_pieces": in_progress_pieces,
        "waiting_review_products": waiting_review_products,
        "in_progress_products": in_progress_products,
        "received_orders_awaiting_branch_handoff": len(received_order_numbers),
        "received_pieces_awaiting_branch_handoff": len(received_awaiting_handoff),
        "supplier_received_pieces_awaiting_handoff": len(supplier_received),
        "supplier_received_orders_awaiting_handoff": len({
            _text(row.get("order_number")) for row in supplier_received
            if _text(row.get("order_number"))
        }),
        "handoff_pieces_awaiting_assembly": len(handed_to_receiving_employee),
        "handoff_orders_awaiting_assembly": len({
            _text(row.get("order_number")) for row in handed_to_receiving_employee
            if _text(row.get("order_number"))
        }),
        "total_assigned_pieces": sum(
            1 for row in pieces if not _text(row.get("branch_handoff_at"))
        ),
    }


def employee_workspace_stage_summary(pieces: list[dict[str, Any]]) -> dict[str, int]:
    """Project the same current physical-piece counts as the employee workspace.

    Callers must pass the employee's active pieces after
    ``annotate_waiting_pieces``. No registry or image reads are needed for stage
    counts; grouping by batch keeps the employee workspace's exact projection.
    """
    pieces_by_batch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for piece in pieces:
        pieces_by_batch[_text(piece.get("batch_id"))].append(piece)
    files = [
        _file_view({}, rows, piece_grain=True, waiting_only=True)
        for rows in pieces_by_batch.values()
    ]
    return employee_workspace_summary(files, pieces)


async def ensure_supplier_dispatch_indexes(db: Any) -> None:
    await db[PIECES].create_index(
        [("user_id", ASCENDING), ("responsible_employee_id", ASCENDING), ("_id", DESCENDING)],
        name="ix_supplier_waiting_employee_cursor",
    )
    await db[DISPATCHES].create_index(
        [("user_id", ASCENDING), ("client_request_id", ASCENDING)],
        unique=True,
        name="uq_supplier_dispatch_request_v1",
    )
    await db[DISPATCHES].create_index(
        [("user_id", ASCENDING), ("sent_by_id", ASCENDING), ("sent_at", DESCENDING)],
        name="ix_supplier_dispatch_employee_v1",
    )
    await db[DISPATCHES].create_index(
        [("user_id", ASCENDING), ("supplier_id", ASCENDING), ("sent_at", DESCENDING)],
        name="ix_supplier_dispatch_supplier_v1",
    )
    await db[DISPATCH_EVENTS].create_index(
        [("user_id", ASCENDING), ("client_request_id", ASCENDING)],
        unique=True,
        sparse=True,
        name="uq_supplier_dispatch_event_request_v1",
    )
    await db[PIECES].create_index(
        [("user_id", ASCENDING), ("supplier_id", ASCENDING), ("supplier_dispatch_status", ASCENDING)],
        name="ix_preparation_piece_supplier_dispatch_v1",
    )
    await db[PIECES].create_index(
        [("user_id", ASCENDING), ("assignment_status", ASCENDING), ("updated_at", DESCENDING)],
        name="ix_preparation_piece_unassigned_v1",
    )


async def _active_suppliers(db: Any, *, user_id: str) -> list[dict[str, Any]]:
    return await db[MEZAN_SUPPLIERS_V2].find(
        {
            "user_id": user_id,
            "status": {"$ne": "inactive"},
            "$or": [{"category_ids.0": {"$exists": True}}, {"service_ids.0": {"$exists": True}}],
        },
        {
            "_id": 0,
            "id": 1,
            "company_name": 1,
            "contact_person": 1,
            "service_ids": 1,
            "category_ids": 1,
            "category_links": 1,
            "service_links": 1,
        },
    ).sort("company_name", 1).to_list(2000)


def _waiting_query(user_id: str, employee_id: str) -> dict[str, Any]:
    # Reject already-dispatched history in Mongo before current-order hydration.
    # Missing legacy fields remain eligible and the Python policy is authoritative.
    return {"user_id": user_id, "responsible_employee_id": employee_id,
            "experiment_archived_at": None,
            "assignment_status": {"$ne": ASSIGNMENT_STATUS_UNASSIGNED},
            "status": {"$nin": [PIECE_STATUS_BLOCKED, PIECE_STATUS_CANCELLED,
                                 PIECE_STATUS_RECEIVED, PIECE_STATUS_READY_FOR_ASSEMBLY]},
            "supplier_dispatch_status": {"$in": [None, re.compile(r"^\s*$")]},
            "supplier_receiving_session_id": {"$in": [None, re.compile(r"^\s*$")]}}


def _waiting_group_expression() -> dict[str, Any]:
    # Same identity expression for summaries and detail pages, including legacy rows.
    def value(field):
        return {"$trim": {"input": {"$convert": {"input": "$" + field,
                    "to": "string", "onError": "", "onNull": ""}}}}
    return {"$cond": [{"$ne": [value("product_id"), ""]},
                     {"$concat": ["product:", value("product_id")]},
                     {"$cond": [{"$ne": [value("sku"), ""]},
                                {"$concat": ["sku:", value("sku")]},
                                {"$concat": ["name:", value("product_name")]}]}]}


async def _waiting_groups(db: Any, user_id: str, employee_id: str) -> dict[str, Any]:
    # Only pending identities/counts cross the wire. No files, dispatch history,
    # customer options. Missing photos use one representative piece per group.
    projection = {field: 1 for field in (
        "product_id", "product_name", "sku", "order_number", "image_url",
        "resolved_image_url", "selected_image_url", "assignment_status", "status",
        "supplier_dispatch_status", "supplier_receiving_session_id", "batch_id",
        "order_item_id", "group_key")}
    groups = {}
    samples = {}
    cursor = db[PIECES].find(_waiting_query(user_id, employee_id), projection).batch_size(256)
    try:
        while True:
            rows = await cursor.to_list(length=256)
            if not rows:
                break
            candidates = [row for row in rows if piece_is_available_for_supplier_dispatch(row)]
            for row in await annotate_waiting_pieces(db, user_id=user_id, pieces=candidates):
                if row.get("waiting_review_eligible") is not True:
                    continue
                key = next((prefix + _text(row.get(field)) for prefix, field in
                            (("product:", "product_id"), ("sku:", "sku"), ("name:", "product_name"))
                            if _text(row.get(field))), "name:")
                image = _text(row.get("selected_image_url") or row.get("resolved_image_url") or row.get("image_url"))
                group = groups.setdefault(key, {"key": key, "product_id": _text(row.get("product_id")),
                    "product_name": _text(row.get("product_name")), "sku": _text(row.get("sku")),
                    "image_url": image, "piece_count": 0})
                group["piece_count"] += 1
                samples.setdefault(key, row)
                if not group["image_url"]:
                    group["image_url"] = image
    finally:
        await cursor.close()
    missing = {key: samples[key] for key, group in groups.items() if not group["image_url"]}
    batch_ids = list({_text(row.get("batch_id")) for row in missing.values()} - {""})
    if batch_ids:
        projection = {"_id": 0, "id": 1, "lines.order_item_id": 1, "lines.group_key": 1,
                      "lines.image_url": 1, "lines.resolved_image_url": 1,
                      "lines.selected_image_url": 1, "lines.image_candidates": 1}
        batches = await db[BATCHES].find({"user_id": user_id, "id": {"$in": batch_ids}}, projection).to_list(len(batch_ids))
        _hydrate_piece_images_from_batches(list(missing.values()), batches)
        for key, row in missing.items():
            groups[key]["image_url"] = _text(row.get("selected_image_url") or row.get("resolved_image_url") or row.get("image_url"))
    return {"ok": True, "employee_id": employee_id,
            "groups": sorted(groups.values(), key=lambda row: (-row["piece_count"], row["key"])),
            "suppliers": await _active_suppliers(db, user_id=user_id)}


async def _waiting_page(db: Any, user_id: str, employee_id: str, after: str, group: str = "", page_size: int = 10) -> dict[str, Any]:
    from bson import ObjectId

    query = _waiting_query(user_id, employee_id)
    expressions = []
    if group:
        expressions.append({"$eq": [_waiting_group_expression(), {"$literal": group}]})
    if after:
        if after.startswith("o:") and ObjectId.is_valid(after[2:]):
            boundary = ObjectId(after[2:])
        elif after.startswith("s:") and len(after) > 2:
            boundary = after[2:]
        else:
            raise HTTPException(status_code=400, detail="invalid_waiting_cursor")
        expressions.append({"$lt": ["$_id", {"$literal": boundary}]})
    if expressions:
        query["$expr"] = {"$and": expressions}

    chosen = []
    cursor = db[PIECES].find(query, {"image_b64": 0}).sort("_id", -1).batch_size(page_size)
    try:
        while len(chosen) < page_size + 1:
            batch = await cursor.to_list(length=page_size)
            if not batch:
                break
            candidates = [row for row in batch if piece_is_available_for_supplier_dispatch(row)]
            if candidates:
                annotated = await annotate_waiting_pieces(db, user_id=user_id, pieces=candidates)
                chosen.extend(row for row in annotated if row.get("waiting_review_eligible") is True)
    finally:
        await cursor.close()

    next_cursor = None
    if len(chosen) > page_size:
        key = chosen[page_size - 1]["_id"]
        next_cursor = ("o:" if isinstance(key, ObjectId) else "s:") + str(key)
    chosen = chosen[:page_size]
    by_batch = defaultdict(list)
    for row in chosen:
        by_batch[_text(row.get("batch_id"))].append(row)
    ids = list(by_batch)
    registry = {}
    if ids:
        scope = {"user_id": user_id, "id": {"$in": ids}}
        projection = {"_id": 0, "id": 1, "lines.order_item_id": 1, "lines.group_key": 1,
                      "lines.image_url": 1, "lines.resolved_image_url": 1,
                      "lines.selected_image_url": 1, "lines.image_candidates": 1}
        batches = await db[BATCHES].find(scope, projection).to_list(len(ids))
        missing = {_text(row.get("batch_id")) for row in chosen if not _text(row.get("sku"))}
        if missing:
            siblings = db[PIECES].find(
                {"user_id": user_id, "responsible_employee_id": employee_id,
                 "experiment_archived_at": None, "status": {"$ne": PIECE_STATUS_CANCELLED},
                 "batch_id": {"$in": list(missing)}, "sku": {"$nin": [None, ""]}},
                {"_id": 0, "batch_id": 1, "product_name": 1, "sku": 1, "product_id": 1, "group_key": 1},
            )
            _hydrate_legacy_piece_identity(chosen + [row async for row in siblings])
        _hydrate_piece_images_from_batches(chosen, batches)
        registries = await db[REGISTRY].find({"user_id": user_id, "batch_id": {"$in": ids}},
                                            {"_id": 0}).to_list(len(ids))
        registry = {_text(row.get("batch_id")): row for row in registries}
    files = [_file_view(registry.get(key, {}), rows, piece_grain=True, waiting_only=True)
             for key, rows in by_batch.items()]
    return {"ok": True, "employee_id": employee_id, "files": files, "next_cursor": next_cursor,
            "suppliers": await _active_suppliers(db, user_id=user_id)}


async def _employee_workspace(
    db: Any,
    *,
    user_id: str,
    employee_id: str,
    limit: int,
    piece_grain: bool = False,
    batch_ids: list[str] | None = None,
    piece_ids: list[str] | None = None,
    dispatch_rows: list[dict[str, Any]] | None = None,
    received_only: bool = False,
) -> dict[str, Any]:
    from preparation_received_stage import annotate_received_stage, received_ids, MAX_RECEIVED_DETAIL
    if received_only:
        # Select live receipt identities before loading product DTOs; do not
        # silently truncate by the latest 100 historical files.
        selected = await received_ids(db, user_id, employee_id)
        if len(selected) > MAX_RECEIVED_DETAIL:
            raise HTTPException(503, detail={"code": "supplier_received_detail_scope_too_large",
                "message": "عدد القطع المؤهلة كبير جدًا؛ يلزم تحميل القائمة على صفحات."})
        piece_ids = sorted(selected)
    scoped_read = batch_ids is not None or received_only
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "responsible_employee_id": employee_id,
            # Read parity with count-only progress: blank is not an archive date.
            "experiment_archived_at": {"$in": [None, ""]},
            "status": {"$ne": PIECE_STATUS_CANCELLED},
            **({"batch_id": {"$in": batch_ids}} if batch_ids is not None else {}),
            **({"piece_id": {"$in": piece_ids}} if piece_ids is not None else {}),
        },
        {"_id": 0, "user_id": 0, "image_b64": 0},
    ).sort("updated_at", -1).limit(50000).to_list(50000)
    pieces = await annotate_waiting_pieces(db, user_id=user_id, pieces=pieces)
    pieces = await annotate_received_stage(db, user_id, pieces)
    if received_only:
        pieces = [piece for piece in pieces if _supplier_receipt_awaiting_handoff(piece)]
        # The count is per physical piece ID, never product quantity.
        unique = {}
        for piece in pieces:
            unique.setdefault(piece["piece_id"], piece)
        pieces = list(unique.values())
    batch_ids = sorted({
        _text(row.get("batch_id")) for row in pieces if _text(row.get("batch_id"))
    })
    image_batch_ids = sorted({
        _text(row.get("batch_id"))
        for row in pieces
        if (
            _text(row.get("batch_id"))
            and not (
                _text(row.get("selected_image_url"))
                or _text(row.get("resolved_image_url"))
                or _text(row.get("image_url"))
            )
        )
    })
    image_batches = (
        await db[BATCHES].find(
            {"user_id": user_id, "id": {"$in": image_batch_ids}},
            {
                "_id": 0,
                "id": 1,
                "lines.order_item_id": 1,
                "lines.group_key": 1,
                "lines.selected_image_url": 1,
                "lines.resolved_image_url": 1,
                "lines.image_url": 1,
                "lines.image_candidates": 1,
            },
        ).to_list(max(1, len(image_batch_ids)))
        if image_batch_ids
        else []
    )
    _hydrate_piece_images_from_batches(pieces, image_batches)
    _hydrate_legacy_piece_identity(pieces)
    registries = (
        await db[REGISTRY].find(
            {"user_id": user_id, "batch_id": {"$in": batch_ids}},
            {"_id": 0},
        ).to_list(max(1, len(batch_ids)))
        if batch_ids
        else []
    )
    registry_by_batch = {
        _text(row.get("batch_id")): row for row in registries
        if _text(row.get("batch_id"))
    }
    pieces_by_batch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for piece in pieces:
        pieces_by_batch[_text(piece.get("batch_id"))].append(piece)
    files = [
        _file_view(
            registry_by_batch.get(batch_id, {}),
            rows,
            piece_grain=piece_grain,
            waiting_only=True,
        )
        for batch_id, rows in pieces_by_batch.items()
    ]
    files.sort(
        key=lambda row: (
            bool(row["is_new"]),
            str(row.get("registered_at") or ""),
        ),
        reverse=True,
    )
    summary = employee_workspace_summary(files, pieces)
    if received_only:
        # No history file cap on an already bounded live-only read.
        return {"employee_id": employee_id, "summary": summary, "files": files,
                "supplier_accounts": [], "suppliers": [],
                "received_stage_contract_version": 1}
    files = files[:limit]

    supplier_rows: dict[str, dict[str, Any]] = {}
    for piece in pieces:
        supplier_id = _text(piece.get("supplier_id"))
        if not supplier_id or _supplier_custody_employee(piece) != employee_id:
            continue
        account = supplier_rows.setdefault(supplier_id, {
            "supplier_id": supplier_id,
            "supplier_name": _text(piece.get("supplier_name")) or "مورد",
            "sent_quantity": 0,
            "ready_quantity": 0,
            "received_quantity": 0,
            "supplier_received_quantity": 0,
            "products": [],
        })
        dispatch_status = _text(piece.get("supplier_dispatch_status"))
        status = _text(piece.get("status"))
        if dispatch_status == DISPATCH_STATUS_SENT:
            account["sent_quantity"] += 1
        if dispatch_status == DISPATCH_STATUS_READY or status == PIECE_STATUS_READY_FOR_RECEIPT:
            account["ready_quantity"] += 1
        if (
            dispatch_status == DISPATCH_STATUS_RECEIVED
            or status == PIECE_STATUS_RECEIVED
        ) and not _text(piece.get("branch_handoff_at")):
            account["received_quantity"] += 1
        if _supplier_receipt_awaiting_handoff(piece):
            account["supplier_received_quantity"] += 1
    for supplier_id, account in supplier_rows.items():
        account_pieces = [
            row for row in pieces
            if _text(row.get("supplier_id")) == supplier_id
            and _supplier_custody_employee(row) == employee_id
        ]
        account["products"] = (
            _piece_products(account_pieces, registry_by_batch=registry_by_batch)
            if piece_grain
            else _group_piece_products(account_pieces)
        )

    dispatches = dispatch_rows if dispatch_rows is not None else await db[DISPATCHES].find(
        {"user_id": user_id, "sent_by_id": employee_id, "status": {"$ne": "building"},
         **({"source_files.cards.piece_id": {"$in": [_text(row.get("piece_id")) for row in pieces]}}
            if scoped_read else {})},
        {"_id": 0, "user_id": 0},
    ).sort("sent_at", -1).limit(500).to_list(500)
    pieces_by_dispatch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for piece in pieces:
        dispatch_id = _text(piece.get("supplier_dispatch_id"))
        if dispatch_id:
            pieces_by_dispatch[dispatch_id].append(piece)
    for dispatch in dispatches:
        if dispatch_rows is not None:
            continue  # Metadata already reflects all current pieces, not just this page.
        current = pieces_by_dispatch.get(_text(dispatch.get("id"))) or []
        statuses = {
            _text(piece.get("supplier_dispatch_status")) for piece in current
        }
        if current and statuses == {DISPATCH_STATUS_RECEIVED}:
            dispatch["status"] = DISPATCH_STATUS_RECEIVED
        elif DISPATCH_STATUS_READY in statuses:
            dispatch["status"] = DISPATCH_STATUS_READY
        elif DISPATCH_STATUS_SENT in statuses:
            dispatch["status"] = DISPATCH_STATUS_SENT
        elif DISPATCH_STATUS_PARTIAL in statuses:
            dispatch["status"] = DISPATCH_STATUS_PARTIAL
    dispatch_by_id = {_text(row.get("id")): row for row in dispatches}
    for account in supplier_rows.values():
        supplier_id = account["supplier_id"]
        account["dispatches"] = [
            row for row in dispatch_by_id.values()
            if _text(row.get("supplier_id")) == supplier_id
        ]

    return {
        "employee_id": employee_id,
        "summary": summary,
        "files": files,
        "supplier_accounts": sorted(
            supplier_rows.values(),
            key=lambda row: (_normalized(row.get("supplier_name")), row["supplier_id"]),
        ),
        "suppliers": await _active_suppliers(db, user_id=user_id) if not scoped_read else [],
    }


async def _unassigned_workspace(
    db: Any,
    *,
    user_id: str,
    reviewer: dict[str, Any],
) -> dict[str, Any]:
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "assignment_status": ASSIGNMENT_STATUS_UNASSIGNED,
            "experiment_archived_at": None,
        },
        {"_id": 0, "user_id": 0, "image_b64": 0},
    ).sort("rejected_at", 1).limit(5000).to_list(5000)
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for piece in pieces:
        key = (
            _text(piece.get("file_number")),
            _text(piece.get("group_key")),
            _text(piece.get("rejection_id")) or _text(piece.get("piece_id")),
        )
        row = grouped.setdefault(key, {
            "file_number": key[0],
            "batch_id": _text(piece.get("batch_id")),
            "file_title": _text(piece.get("file_title")),
            "group_key": key[1],
            "rejection_id": key[2],
            "product_name": _text(piece.get("product_name")) or "منتج",
            "sku": _text(piece.get("sku")) or None,
            "selected_image_url": _text(piece.get("selected_image_url")) or None,
            "quantity": 0,
            "piece_ids": [],
            "rejected_by_employee_id": _text(piece.get("rejected_by_employee_id")),
            "rejected_by_employee_name": _text(piece.get("rejected_by_employee_name")),
            "rejection_reason": _text(piece.get("rejection_reason")) or "ليس من اختصاص الموظف",
            "rejected_at": piece.get("rejected_at"),
        })
        row["quantity"] += 1
        row["piece_ids"].append(_text(piece.get("piece_id")))
    employees = await _assignable_employees(
        db,
        user_id=user_id,
        reviewer=reviewer,
    )
    return {
        "summary": {
            "unassigned_products": len(grouped),
            "unassigned_pieces": len(pieces),
        },
        "items": list(grouped.values()),
        "employees": employees,
    }


async def _mark_orders_started(
    db: Any,
    *,
    user_id: str,
    registry: dict[str, Any],
    pieces: list[dict[str, Any]],
    actor: dict[str, Any],
) -> bool:
    now = _now()
    actor_id = _text(actor.get("id"))
    actor_name = _actor_name(actor)
    batch_id = _text(registry.get("batch_id"))
    file_number = _text(registry.get("file_number"))
    order_numbers = sorted({
        _text(row.get("order_number")) for row in pieces
        if _text(row.get("order_number"))
    })
    registry_result = await db[REGISTRY].update_one(
        {
            "user_id": user_id,
            "file_number": file_number,
            "status": "ready",
            "execution_status": {"$in": ["assigned", "not_started", "", None]},
        },
        {"$set": {
            "execution_status": "in_progress",
            "started_at": registry.get("started_at") or now,
            "started_by": registry.get("started_by") or actor_id,
            "started_by_name": registry.get("started_by_name") or actor_name,
            "updated_at": now,
        }},
    )
    if not int(registry_result.modified_count or 0):
        return False
    if batch_id:
        await db[BATCHES].update_one(
            {"user_id": user_id, "id": batch_id},
            {"$set": {
                "execution_status": "in_progress",
                "started_at": registry.get("started_at") or now,
                "started_by": registry.get("started_by") or actor_id,
                "updated_at": now,
            }},
        )
    if order_numbers:
        await db[WORKFLOWS].update_many(
            {
                "user_id": user_id,
                "order_number": {"$in": order_numbers},
                "stage": "reviewed",
            },
            {"$set": {
                "stage": "in_progress",
                "in_progress_at": now,
                "in_progress_by": actor_id,
                "in_progress_by_name": actor_name,
                "preparation_assignment_status": "supplier_dispatched",
                "updated_at": now,
            }, "$inc": {"revision": 1}},
        )
    await db[PIECE_EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "batch_id": batch_id or None,
        "file_number": file_number,
        "event_type": "preparation_file_fully_dispatched",
        "piece_count": len(pieces),
        "order_numbers": order_numbers,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "occurred_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    })
    return True


async def _mark_orders_started_if_fully_dispatched(
    db: Any,
    *,
    user_id: str,
    registry: dict[str, Any],
    actor: dict[str, Any],
) -> bool:
    file_number = _text(registry.get("file_number"))
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "file_number": file_number,
            "status": {"$ne": PIECE_STATUS_CANCELLED},
        },
        {"_id": 0},
    ).to_list(50000)
    if not file_is_fully_dispatched(pieces):
        return False
    return await _mark_orders_started(
        db,
        user_id=user_id,
        registry=registry,
        pieces=pieces,
        actor=actor,
    )


async def publish_supplier_dispatch(
    db: Any, *, user_id: str, client_request_id: str,
    registry_by_file: dict[str, dict[str, Any]],
    selected_by_file: dict[str, list[dict[str, Any]]],
    supplier: dict[str, Any], employee_id: str, employee_name: str,
    actor: dict[str, Any], note: str | None = None,
    atomic: bool = False, assignment_request_id: str | None = None,
    dispatch_id: str | None = None,
) -> dict[str, Any]:
    """Publish the canonical dispatch/cards/events after caller validation.

    Ordinary self-dispatch retains its compensation/stage semantics. The v2
    caller supplies a restricted owner transaction, a separately authorized
    assignee and exact new-file units; an error aborts all assignment writes.
    """
    source_file_numbers = list(registry_by_file)
    selected = [piece for number in source_file_numbers for piece in selected_by_file[number]]
    for piece in selected:
        if piece.get("bundle_supplier_reference") is not None:
            from bundle_supplier_pieces import validate_supplier_leaf_piece
            _, leaf = await validate_supplier_leaf_piece(db, user_id, piece)
            if _text(supplier.get("id")) != leaf["supplier_id"]:
                raise HTTPException(409, detail={"code": "bundle_supplier_supplier_reconciliation_required"})
    selected_batch_ids = sorted({
        _text(piece.get("batch_id"))
        for piece in selected
        if _text(piece.get("batch_id"))
    })
    print_batches = (
        await db[BATCHES].find(
            {"user_id": user_id, "id": {"$in": selected_batch_ids}},
            {
                "_id": 0,
                "id": 1,
                "lines.order_item_id": 1,
                "lines.group_key": 1,
                "lines.selected_image_url": 1,
                "lines.resolved_image_url": 1,
                "lines.image_url": 1,
                "lines.image_candidates": 1,
                "lines.shipping_company": 1,
                "lines.total_products_in_order": 1,
                "lines.file_spec_fields": 1,
                "lines.product_options": 1,
                "lines.service_spec_fields": 1,
                "lines.preparation_note": 1,
            },
        ).to_list(max(1, len(selected_batch_ids)))
        if selected_batch_ids
        else []
    )
    _hydrate_piece_print_facts_from_batches(selected, print_batches)

    dispatch_id = dispatch_id or f"sdv1_{uuid.uuid4().hex}"
    now = _now()
    piece_ids = [_text(row.get("piece_id")) for row in selected]
    supplier_file_number = (
        source_file_numbers[0]
        if len(source_file_numbers) == 1
        else f"SF-{now.astimezone(ZoneInfo('Asia/Riyadh')).strftime('%Y%m%d')}-{dispatch_id[-6:].upper()}"
    )
    source_files = []
    lines = []
    for file_number in source_file_numbers:
        registry = registry_by_file[file_number]
        file_lines = supplier_dispatch_lines(
            selected_by_file[file_number],
            supplier,
        )
        source_file = {
            "file_number": file_number,
            "batch_id": _text(registry.get("batch_id")),
            "file_title": _text(registry.get("file_title")) or file_number,
            "registered_at": registry.get("registered_at"),
            "piece_count": len(selected_by_file[file_number]),
            "lines": file_lines,
            "cards": supplier_dispatch_cards(selected_by_file[file_number]),
        }
        source_files.append(source_file)
        lines.extend([
            {**line, "source_file_number": file_number}
            for line in file_lines
        ])
    shell = {
        "id": dispatch_id,
        "user_id": user_id,
        "client_request_id": client_request_id,
        "status": "building",
        "file_number": supplier_file_number,
        "supplier_file_number": supplier_file_number,
        "source_file_numbers": source_file_numbers,
        "source_files": source_files,
        "batch_id": (
            _text(registry_by_file[source_file_numbers[0]].get("batch_id"))
            if len(source_file_numbers) == 1
            else None
        ),
        "supplier_id": _text(supplier.get("id")),
        "supplier_name": _text(supplier.get("company_name")),
        "sent_by_id": employee_id,
        "sent_by_name": employee_name,
        "piece_ids": piece_ids,
        "piece_count": len(piece_ids),
        "lines": lines,
        "note": _text(note) or None,
        "created_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }
    if assignment_request_id:
        # Legacy readers use sent_by_id as custody ownership. Preserve that key,
        # while explicit audit fields identify the different assigning operator.
        shell.update({"responsible_employee_id": employee_id,
            "responsible_employee_name": employee_name,
            "performed_by_id": _actor_id(actor), "performed_by_name": _actor_name(actor),
            "assignment_request_id": assignment_request_id})
    try:
        await db[DISPATCHES].insert_one(dict(shell))
    except DuplicateKeyError:
        if atomic:
            raise HTTPException(409, detail={"code": "supplier_dispatch_request_conflict"})
        duplicate = await db[DISPATCHES].find_one(
            {"user_id": user_id, "client_request_id": client_request_id},
            {"_id": 0, "user_id": 0},
        )
        return {"ok": bool(duplicate), "dispatch": duplicate}

    result = await db[PIECES].update_many(
        {
            "user_id": user_id,
            "piece_id": {"$in": piece_ids},
            "responsible_employee_id": employee_id,
            "experiment_archived_at": None,
            "status": {"$in": [PIECE_STATUS_ASSIGNED, PIECE_STATUS_IN_PROGRESS]},
            "$or": [
                {"supplier_dispatch_status": {"$exists": False}},
                {"supplier_dispatch_status": None},
                {"supplier_dispatch_status": ""},
                {"supplier_dispatch_status": DISPATCH_STATUS_PARTIAL},
            ],
        },
        {"$set": {
            "status": PIECE_STATUS_IN_PROGRESS,
            "execution_status": "sent_to_supplier",
            "supplier_dispatch_id": dispatch_id,
            "supplier_dispatch_status": DISPATCH_STATUS_SENT,
            "supplier_id": _text(supplier.get("id")),
            "supplier_name": _text(supplier.get("company_name")),
            "sent_to_supplier_at": now,
            "sent_to_supplier_by_id": _actor_id(actor),
            "sent_to_supplier_by_name": _actor_name(actor),
            "updated_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }},
    )
    if int(result.modified_count or 0) != len(piece_ids):
        if atomic:
            raise HTTPException(409, detail={"code": "supplier_dispatch_piece_conflict"})
        await db[PIECES].update_many(
            {"user_id": user_id, "supplier_dispatch_id": dispatch_id},
            {"$set": {
                "status": PIECE_STATUS_ASSIGNED,
                "execution_status": "not_started",
                "updated_at": _now(),
            }, "$unset": {
                "supplier_dispatch_id": "",
                "supplier_dispatch_status": "",
                "supplier_id": "",
                "supplier_name": "",
                "sent_to_supplier_at": "",
                "sent_to_supplier_by_id": "",
                "sent_to_supplier_by_name": "",
            }},
        )
        await db[DISPATCHES].update_one(
            {"user_id": user_id, "id": dispatch_id, "status": "building"},
            {"$set": {
                "status": "failed_piece_conflict",
                "failed_at": _now(),
                "updated_at": _now(),
            }},
        )
        raise HTTPException(status_code=409, detail={"code": "supplier_dispatch_piece_conflict"})

    # Atomic assignment publishes every piece of its new file together. It
    # starts the file, not the entire order: the canonical all-unit reconciliation
    # runs outside the transaction and alone controls order/Salla advancement.
    completed_source_file_numbers = list(source_file_numbers) if atomic else []
    if not atomic:
        for file_number in source_file_numbers:
            completed = await _mark_orders_started_if_fully_dispatched(
                db, user_id=user_id, registry=registry_by_file[file_number], actor=actor,
            )
            if completed:
                completed_source_file_numbers.append(file_number)
    ready_patch = {
        "status": DISPATCH_STATUS_SENT,
        "sent_at": now,
        "updated_at": now,
        "completed_source_file_numbers": completed_source_file_numbers,
    }
    await db[DISPATCHES].update_one(
        {"user_id": user_id, "id": dispatch_id, "status": "building"},
        {"$set": ready_patch},
    )
    shell.update(ready_patch)
    event = {
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "client_request_id": client_request_id,
        "event_type": "preparation_pieces_sent_to_supplier",
        "dispatch_id": dispatch_id,
        "file_number": supplier_file_number,
        "supplier_file_number": supplier_file_number,
        "source_file_numbers": source_file_numbers,
        "supplier_id": _text(supplier.get("id")),
        "supplier_name": _text(supplier.get("company_name")),
        "piece_ids": piece_ids,
        "piece_count": len(piece_ids),
        "actor_id": _actor_id(actor),
        "actor_name": _actor_name(actor),
        "occurred_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }
    await db[DISPATCH_EVENTS].insert_one(dict(event))
    await db[PIECE_EVENTS].insert_one(dict(event))
    return {
        "ok": True,
        "dispatch": {key: value for key, value in shell.items() if key != "user_id"},
        "moved_to_supplier_account": True,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }


def make_preparation_supplier_dispatch_router(
    db: Any,
    current_user: Callable,
) -> APIRouter:
    router = APIRouter(
        prefix="/supplier-dispatch-v1",
        tags=["Preparation Supplier Dispatch"],
    )

    indexes_ready = False
    indexes_lock = asyncio.Lock()

    async def ensure_indexes_once() -> None:
        # Mongo persists successful definitions. Share initialization only for
        # this router/database; failed or cancelled setup must remain retryable.
        nonlocal indexes_ready
        if indexes_ready:
            return
        async with indexes_lock:
            if not indexes_ready:
                await ensure_supplier_dispatch_indexes(db)
                indexes_ready = True

    @router.get("/waiting-page")
    async def waiting_page(after: str = Query("", max_length=256), group: str = Query("", max_length=1024), page_size: int = Query(10, ge=1, le=10), user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        return await _waiting_page(db, _merchant_user_id(worker), _actor_id(worker), after, group, page_size)

    @router.get("/waiting-count")
    async def waiting_count(group: str = Query(min_length=1, max_length=1024), user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        from preparation_section_reads import waiting_count
        return await waiting_count(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker), group=group)

    @router.get("/waiting-groups")
    async def waiting_groups(cards_only: bool = False, after: str = Query("", max_length=2048), user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        if cards_only:
            from preparation_section_reads import waiting_cards
            return await waiting_cards(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker), after=after)
        return await _waiting_groups(db, _merchant_user_id(worker), _actor_id(worker))

    @router.get("/progress-count")
    async def current_progress_count(user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        from preparation_progress_counts import progress_count
        return await progress_count(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker))

    @router.get("/progress-card-counts")
    async def current_progress_card_counts(user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        from preparation_stage_card_counts import progress_stage_card_counts
        return await progress_stage_card_counts(db, user_id=_merchant_user_id(worker),
                                                employee_id=_actor_id(worker))

    @router.get("/progress-day-counts")
    async def current_progress_day_counts(
        after: str = Query("", pattern=r"^$|^\d{4}-\d{2}-\d{2}$|^__unknown__$"),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        from preparation_progress_counts import progress_day_counts
        return await progress_day_counts(db, user_id=_merchant_user_id(worker),
                                         employee_id=_actor_id(worker), after=after)

    @router.get("/progress-days")
    async def progress_dates(supplier_dates: bool = False, user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        if not supplier_dates:
            from preparation_section_reads import progress_days
            return await progress_days(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker), date_basis="employee_assigned_at")
        from preparation_supplier_progress import supplier_progress_days
        return await supplier_progress_days(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker))

    @router.get("/progress-workspace")
    async def progress_day_workspace(supplier_dates: bool = False, day: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$|^__unknown__$"), after: str = Query("", max_length=512), confirmed_counts: bool = False, user: dict = Depends(current_user)) -> dict[str, Any]:
        worker = await _require_preparation_worker(db, user, permission="preparation.assigned.read")
        await ensure_indexes_once()
        if not supplier_dates:
            from preparation_section_reads import progress_workspace
            return await progress_workspace(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker), day=day, after=after, date_basis="employee_assigned_at")
        from preparation_supplier_progress import supplier_progress_workspace
        return await supplier_progress_workspace(db, user_id=_merchant_user_id(worker), employee_id=_actor_id(worker),
                                                  day=day, after=after, confirmed_counts=confirmed_counts)

    @router.get("/workspace")
    async def workspace(
        limit: int = Query(100, ge=1, le=200),
        grain: str = Query("product", pattern="^(product|piece)$"),
        received_only: bool = False,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        worker = await _require_preparation_worker(
            db,
            user,
            permission="preparation.assigned.read",
        )
        await ensure_indexes_once()
        result = await _employee_workspace(
            db,
            user_id=_merchant_user_id(worker),
            employee_id=_actor_id(worker),
            limit=limit,
            piece_grain=grain == "piece" or received_only,
            received_only=received_only,
        )
        return {
            "ok": True,
            **result,
            "mezan_only": True,
            "external_supplier_login_enabled": False,
            "salla_updated": False,
            "qoyod_updated": False,
        }

    @router.get("/manager/unassigned")
    async def manager_unassigned(
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        manager = _require_reviewer(user)
        await ensure_indexes_once()
        return {
            "ok": True,
            **await _unassigned_workspace(
                db,
                user_id=_merchant_user_id(manager),
                reviewer=manager,
            ),
            "mezan_only": True,
        }

    @router.post("/dispatches", status_code=201)
    async def create_dispatch(
        payload: CreateSupplierDispatchRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        worker = await _require_preparation_worker(
            db,
            user,
            permission="preparation.assigned.work",
        )
        user_id = _merchant_user_id(worker)
        employee_id = _actor_id(worker)
        existing = await db[DISPATCHES].find_one(
            {"user_id": user_id, "client_request_id": payload.client_request_id},
            {"_id": 0, "user_id": 0},
        )
        if existing:
            return {"ok": _text(existing.get("status")) != "building", "dispatch": existing}

        file_requests = payload.file_requests()
        source_file_numbers = [_text(row.file_number) for row in file_requests]
        registries = await db[REGISTRY].find(
            {
                "user_id": user_id,
                "file_number": {"$in": source_file_numbers},
                "status": "ready",
            },
            {"_id": 0},
        ).to_list(len(source_file_numbers))
        registry_by_file = {
            _text(row.get("file_number")): row
            for row in registries
            if _text(row.get("file_number"))
        }
        missing_files = [
            file_number
            for file_number in source_file_numbers
            if file_number not in registry_by_file
        ]
        if missing_files:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "preparation_file_not_found",
                    "file_numbers": missing_files,
                },
            )

        selected: list[dict[str, Any]] = []
        selected_by_file: dict[str, list[dict[str, Any]]] = {}
        all_candidates = await db[PIECES].find(
            {
                "user_id": user_id,
                "file_number": {"$in": source_file_numbers},
                "responsible_employee_id": employee_id,
                "experiment_archived_at": None,
                "status": {"$in": [PIECE_STATUS_ASSIGNED, PIECE_STATUS_IN_PROGRESS]},
                "$or": [
                    {"supplier_dispatch_status": {"$exists": False}},
                    {"supplier_dispatch_status": None},
                    {"supplier_dispatch_status": ""},
                    {"supplier_dispatch_status": DISPATCH_STATUS_PARTIAL},
                ],
            },
            {"_id": 0},
        ).to_list(50000)
        _hydrate_legacy_piece_identity(all_candidates)
        candidates_by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in all_candidates:
            if piece_is_available_for_supplier_dispatch(candidate):
                candidates_by_file[_text(candidate.get("file_number"))].append(candidate)
        for file_request in file_requests:
            file_number = _text(file_request.file_number)
            try:
                file_selected = plan_piece_selections(
                    candidates_by_file[file_number],
                    [row.model_dump() for row in file_request.selections],
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": str(exc),
                        "file_number": file_number,
                        "message": "الكمية المختارة لم تعد متاحة؛ حدّث الملف وأعد المحاولة.",
                    },
                ) from exc
            selected_by_file[file_number] = file_selected
            selected.extend(file_selected)
        await require_current_under_review(db, user_id=user_id, pieces=selected)
        await ensure_indexes_once()
        for piece in selected:
            await enforce_stage_instructions(
                db,
                user_id=user_id,
                order_number=_text(piece.get("order_number")),
                order_item_id=_text(piece.get("order_item_id")),
                piece_id=_text(piece.get("piece_id")),
                stage="supplier_dispatch",
                actor_id=employee_id,
            )
        supplier = await db[MEZAN_SUPPLIERS_V2].find_one(
            {
                "user_id": user_id,
                "id": _text(payload.supplier_id),
                "status": {"$ne": "inactive"},
                "$or": [{"category_ids.0": {"$exists": True}}, {"service_ids.0": {"$exists": True}}],
            },
            {"_id": 0},
        )
        if not supplier:
            raise HTTPException(
                status_code=404,
                detail={"code": "supplier_dispatch_supplier_not_found"},
            )
        await require_supplier_product_categories(
            db, user_id=user_id, supplier=supplier, pieces=selected,
        )
        # TEMPORARILY DISABLED until the preparation application is complete:
        # allow dispatching a product to a supplier outside its linked services.
        # Re-enable this exact block to restore the supplier-specialty guard.
        # for piece in selected:
        #     blocker = supplier_dispatch_blocker(piece, supplier)
        #     if blocker:
        #         raise HTTPException(status_code=409, detail=blocker)

        return await publish_supplier_dispatch(
            db, user_id=user_id, client_request_id=payload.client_request_id,
            registry_by_file=registry_by_file, selected_by_file=selected_by_file,
            supplier=supplier, employee_id=employee_id, employee_name=_actor_name(worker),
            actor=worker, note=payload.note,
        )

    @router.post("/rejections", status_code=201)
    async def reject_pieces(
        payload: RejectPreparationPiecesRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        worker = await _require_preparation_worker(
            db,
            user,
            permission="preparation.assigned.work",
        )
        user_id = _merchant_user_id(worker)
        employee_id = _actor_id(worker)
        await ensure_indexes_once()
        previous = await db[DISPATCH_EVENTS].find_one(
            {"user_id": user_id, "client_request_id": payload.client_request_id},
            {"_id": 0, "user_id": 0},
        )
        if previous:
            return {"ok": True, "rejection": previous}
        candidates = await db[PIECES].find(
            {
                "user_id": user_id,
                "file_number": _text(payload.file_number),
                "responsible_employee_id": employee_id,
                "experiment_archived_at": None,
                "status": {"$in": [PIECE_STATUS_ASSIGNED, PIECE_STATUS_IN_PROGRESS]},
                "$or": [
                    {"supplier_dispatch_status": {"$exists": False}},
                    {"supplier_dispatch_status": None},
                    {"supplier_dispatch_status": ""},
                    {"supplier_dispatch_status": DISPATCH_STATUS_PARTIAL},
                ],
            },
            {"_id": 0},
        ).to_list(50000)
        candidates = [row for row in candidates if piece_is_available_for_supplier_dispatch(row)]
        try:
            selected = plan_piece_selections(
                candidates,
                [row.model_dump() for row in payload.selections],
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": str(exc), "message": "الكمية المختارة لم تعد متاحة للرفض."},
            ) from exc
        piece_ids = [_text(row.get("piece_id")) for row in selected]
        now = _now()
        rejection_id = f"reject_{uuid.uuid4().hex}"
        reason = _text(payload.reason)
        result = await db[PIECES].update_many(
            {
                "user_id": user_id,
                "piece_id": {"$in": piece_ids},
                "responsible_employee_id": employee_id,
                "experiment_archived_at": None,
                "$or": [
                    {"supplier_dispatch_status": {"$exists": False}},
                    {"supplier_dispatch_status": None},
                    {"supplier_dispatch_status": ""},
                    {"supplier_dispatch_status": DISPATCH_STATUS_PARTIAL},
                ],
            },
            {"$set": {
                "status": PIECE_STATUS_ASSIGNED,
                "execution_status": ASSIGNMENT_STATUS_UNASSIGNED,
                "assignment_status": ASSIGNMENT_STATUS_UNASSIGNED,
                "previous_responsible_employee_id": employee_id,
                "previous_responsible_employee_name": _actor_name(worker),
                "rejection_id": rejection_id,
                "rejection_reason": reason,
                "rejected_at": now,
                "rejected_by_employee_id": employee_id,
                "rejected_by_employee_name": _actor_name(worker),
                "updated_at": now,
                "mezan_only": True,
                "salla_updated": False,
                "qoyod_updated": False,
            }, "$unset": {
                "responsible_employee_id": "",
                "responsible_employee_name": "",
                "supplier_dispatch_id": "",
                "supplier_dispatch_status": "",
                "supplier_id": "",
                "supplier_name": "",
            }},
        )
        if int(result.modified_count or 0) != len(piece_ids):
            await db[PIECES].update_many(
                {"user_id": user_id, "rejection_id": rejection_id},
                {"$set": {
                    "responsible_employee_id": employee_id,
                    "responsible_employee_name": _actor_name(worker),
                    "assignment_status": "assigned",
                    "execution_status": "not_started",
                    "updated_at": _now(),
                }, "$unset": {
                    "rejection_id": "",
                    "rejection_reason": "",
                    "rejected_at": "",
                    "rejected_by_employee_id": "",
                    "rejected_by_employee_name": "",
                }},
            )
            raise HTTPException(status_code=409, detail={"code": "preparation_rejection_piece_conflict"})
        event = {
            "id": rejection_id,
            "user_id": user_id,
            "client_request_id": payload.client_request_id,
            "event_type": "preparation_pieces_rejected_unassigned",
            "file_number": _text(payload.file_number),
            "piece_ids": piece_ids,
            "piece_count": len(piece_ids),
            "reason": reason,
            "actor_id": employee_id,
            "actor_name": _actor_name(worker),
            "occurred_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }
        await db[DISPATCH_EVENTS].insert_one(dict(event))
        await db[PIECE_EVENTS].insert_one(dict(event))
        return {
            "ok": True,
            "rejection": {key: value for key, value in event.items() if key != "user_id"},
            "moved_to_unassigned_queue": True,
        }

    @router.post("/manager/reassign")
    async def reassign_pieces(
        payload: ReassignPreparationPiecesRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        manager = _require_reviewer(user)
        user_id = _merchant_user_id(manager)
        await ensure_indexes_once()
        previous = await db[DISPATCH_EVENTS].find_one(
            {"user_id": user_id, "client_request_id": payload.client_request_id},
            {"_id": 0, "user_id": 0},
        )
        if previous:
            return {"ok": True, "assignment": previous}
        employees = await _assignable_employees(db, user_id=user_id, reviewer=manager)
        employee = next(
            (row for row in employees if row["id"] == payload.responsible_employee_id),
            None,
        )
        if not employee:
            raise HTTPException(
                status_code=422,
                detail={"code": "responsible_employee_unavailable"},
            )
        rows = await db[PIECES].find(
            {
                "user_id": user_id,
                "piece_id": {"$in": payload.piece_ids},
                "assignment_status": ASSIGNMENT_STATUS_UNASSIGNED,
                "experiment_archived_at": None,
            },
            {"_id": 0},
        ).to_list(len(payload.piece_ids))
        if len(rows) != len(payload.piece_ids):
            raise HTTPException(
                status_code=409,
                detail={"code": "preparation_reassignment_piece_conflict"},
            )
        now = _now()
        assignment_id = f"assign_{uuid.uuid4().hex}"
        history = {
            "assignment_id": assignment_id,
            "responsible_employee_id": employee["id"],
            "responsible_employee_name": employee["name"],
            "assigned_by": _text(manager.get("id")),
            "assigned_by_name": _actor_name(manager),
            "assigned_at": now,
            "note": _text(payload.note) or None,
        }
        result = await db[PIECES].update_many(
            {
                "user_id": user_id,
                "piece_id": {"$in": payload.piece_ids},
                "assignment_status": ASSIGNMENT_STATUS_UNASSIGNED,
                "experiment_archived_at": None,
            },
            {"$set": {
                "status": PIECE_STATUS_ASSIGNED,
                "execution_status": "not_started",
                "assignment_status": "assigned",
                "responsible_employee_id": employee["id"],
                "responsible_employee_name": employee["name"],
                "reassignment_id": assignment_id,
                "reassigned_at": now,
                "reassigned_by": _text(manager.get("id")),
                "reassigned_by_name": _actor_name(manager),
                "rejection_resolved_at": now,
                "updated_at": now,
                "mezan_only": True,
                "salla_updated": False,
                "qoyod_updated": False,
            }, "$push": {"assignment_history": history}},
        )
        if int(result.modified_count or 0) != len(payload.piece_ids):
            await db[PIECES].update_many(
                {"user_id": user_id, "reassignment_id": assignment_id},
                {"$set": {
                    "status": PIECE_STATUS_ASSIGNED,
                    "execution_status": ASSIGNMENT_STATUS_UNASSIGNED,
                    "assignment_status": ASSIGNMENT_STATUS_UNASSIGNED,
                    "updated_at": _now(),
                }, "$unset": {
                    "responsible_employee_id": "",
                    "responsible_employee_name": "",
                    "reassignment_id": "",
                    "reassigned_at": "",
                    "reassigned_by": "",
                    "reassigned_by_name": "",
                    "rejection_resolved_at": "",
                }, "$pull": {
                    "assignment_history": {"assignment_id": assignment_id},
                }},
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "preparation_reassignment_piece_conflict"},
            )
        event = {
            "id": assignment_id,
            "user_id": user_id,
            "client_request_id": payload.client_request_id,
            "event_type": "preparation_pieces_reassigned",
            "piece_ids": payload.piece_ids,
            "piece_count": len(payload.piece_ids),
            "responsible_employee_id": employee["id"],
            "responsible_employee_name": employee["name"],
            "actor_id": _text(manager.get("id")),
            "actor_name": _actor_name(manager),
            "note": _text(payload.note) or None,
            "occurred_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }
        await db[DISPATCH_EVENTS].insert_one(dict(event))
        await db[PIECE_EVENTS].insert_one(dict(event))
        return {
            "ok": True,
            "assignment": {key: value for key, value in event.items() if key != "user_id"},
        }

    @router.post("/dispatches/{dispatch_id}/ready")
    async def mark_dispatch_ready(
        dispatch_id: str,
        payload: MarkSupplierDispatchReadyRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        worker = await _require_preparation_worker(
            db,
            user,
            permission="preparation.assigned.work",
        )
        user_id = _merchant_user_id(worker)
        dispatch = await db[DISPATCHES].find_one(
            {"user_id": user_id, "id": _text(dispatch_id), "status": DISPATCH_STATUS_SENT},
            {"_id": 0},
        )
        if not dispatch:
            existing = await db[DISPATCHES].find_one(
                {"user_id": user_id, "id": _text(dispatch_id)},
                {"_id": 0, "status": 1},
            )
            if _text((existing or {}).get("status")) == DISPATCH_STATUS_READY:
                return {"ok": True, "dispatch_id": dispatch_id, "status": DISPATCH_STATUS_READY}
            raise HTTPException(status_code=404, detail={"code": "supplier_dispatch_not_found"})
        if (
            _text(dispatch.get("sent_by_id")) != _actor_id(worker)
            and not _is_manager(worker)
        ):
            raise HTTPException(status_code=403, detail={"code": "supplier_dispatch_owner_required"})
        now = _now()
        piece_ids = [_text(value) for value in dispatch.get("piece_ids") or [] if _text(value)]
        await db[PIECES].update_many(
            {
                "user_id": user_id,
                "piece_id": {"$in": piece_ids},
                "supplier_dispatch_id": _text(dispatch_id),
                "supplier_dispatch_status": DISPATCH_STATUS_SENT,
            },
            {"$set": {
                "status": PIECE_STATUS_READY_FOR_RECEIPT,
                "execution_status": "supplier_ready_for_receipt",
                "supplier_dispatch_status": DISPATCH_STATUS_READY,
                "supplier_ready_at": now,
                "supplier_ready_confirmed_by": _actor_id(worker),
                "supplier_ready_confirmed_by_name": _actor_name(worker),
                "updated_at": now,
            }},
        )
        await db[DISPATCHES].update_one(
            {"user_id": user_id, "id": _text(dispatch_id), "status": DISPATCH_STATUS_SENT},
            {"$set": {
                "status": DISPATCH_STATUS_READY,
                "ready_at": now,
                "ready_confirmed_by": _actor_id(worker),
                "ready_confirmed_by_name": _actor_name(worker),
                "ready_note": _text(payload.note) or None,
                "updated_at": now,
            }},
        )
        event = {
            "id": uuid.uuid4().hex,
            "user_id": user_id,
            "event_type": "supplier_dispatch_marked_ready",
            "dispatch_id": _text(dispatch_id),
            "supplier_id": _text(dispatch.get("supplier_id")),
            "piece_ids": piece_ids,
            "piece_count": len(piece_ids),
            "actor_id": _actor_id(worker),
            "actor_name": _actor_name(worker),
            "note": _text(payload.note) or None,
            "occurred_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }
        await db[DISPATCH_EVENTS].insert_one(dict(event))
        await db[PIECE_EVENTS].insert_one(dict(event))
        return {
            "ok": True,
            "dispatch_id": _text(dispatch_id),
            "status": DISPATCH_STATUS_READY,
            "ready_piece_count": len(piece_ids),
        }

    return router


__all__ = [
    "ASSIGNMENT_STATUS_UNASSIGNED",
    "CreateSupplierDispatchRequest",
    "DISPATCHES",
    "DISPATCH_EVENTS",
    "DISPATCH_STATUS_PARTIAL",
    "DISPATCH_STATUS_READY",
    "DISPATCH_STATUS_RECEIVED",
    "DISPATCH_STATUS_SENT",
    "PreparationPieceSelection",
    "RejectPreparationPiecesRequest",
    "ReassignPreparationPiecesRequest",
    "SupplierDispatchFileSelection",
    "ensure_supplier_dispatch_indexes",
    "employee_workspace_summary",
    "make_preparation_supplier_dispatch_router",
    "piece_is_available_for_supplier_dispatch",
    "plan_piece_selections",
    "supplier_dispatch_blocker",
    "supplier_dispatch_cards",
    "supplier_dispatch_lines",
    "supplier_receiving_dispatch_blocker",
]
