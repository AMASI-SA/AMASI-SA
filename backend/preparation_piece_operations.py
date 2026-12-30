"""Durable piece operations for preparation files.

Every physical unit committed to a preparation file becomes one work record.
The file is assigned to one preparation employee, required services are
inherited from Product V2 product/option service links, and execution does not
start until the assigned employee (or an authorised manager) starts the file.

Piece execution stays in Mezan. Legacy review contracts synchronize full
allocation to Salla; local review contracts reserve one durable dispatch first.
An order whose pieces are all ready later moves to ``تم التنفيذ`` in Salla so
its configured courier can issue the official AWB. No Qoyod, supplier,
WhatsApp, or accounting writes are made here.
"""
from __future__ import annotations

import asyncio
import hashlib
import statistics
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING
from pymongo.write_concern import WriteConcern
from operational_atomic import operational_owner
import read_path_diagnostics as read_diagnostics
from mobile_operational_flow_policy import FIELD_PREPARATION, is_optional
from assembly_status_policy import canonical_status
from assembly_board_groups import assembly_queue_group
from assembly_board_read import read_active_assembly_board
from supplier_receipt_ready_policy import (
    POLICY as SUPPLIER_RECEIPT_READY_POLICY, supplier_ready_eligible,
    supplier_completion_covered_current, completed_supplier_policy, supplier_status,
    supplier_receipt_blocker, supplier_current_units, supplier_current_piece_blocker,
)

from fulfillment_v2_routes import (
    BATCHES as SHIPPING_BATCHES,
    _actor_context,
    _require_permission,
    _workflow_orders,
    build_order_fulfillment_decision,
    effective_operation_actor,
)
from fulfillment_carrier_label import sync_completed_carrier_label
from order_engine.repository import MongoAssemblyBoardRepository, MongoOrderRepository
from order_engine.service import OrderNotFoundError, get_order
from order_engine.shipping_label_service import ShippingLabelError
from order_review_export_controls import user_can_manage_preparation
from order_review_spec_replacements import extract_item_specs
from order_review_routes import (
    EVENTS,
    WORKFLOWS,
    _merchant_user_id,
    _normalized,
    _require_reviewer,
    _salla_admin_url,
    _text,
)
from order_tracking_notes import active_stage_instructions, enforce_instruction_rows, enforce_stage_instructions, instruction_banner
from product_fulfillment_rules import PRODUCT_RESOURCE_BINDINGS, shipping_address_is_complete
from product_option_cost_routes import BINDINGS, RESOURCES
from reviewed_products_catalog import (
    MAX_REVIEWED_ORDERS,
    PREPARATION_UNIT_ALLOCATIONS,
    load_reviewed_product_context,
)
from reviewed_preparation_batches import BATCHES
from review_local_policy import (
    LOCAL_COMPLETION_MODE, is_known_review_mode, load_local_review_workflows,
    local_review_stage_eligible, load_local_assignment_workflows, assembly_execution_allowed,
    historical_assembly_evidence, historical_assembly_allowed,
)
from salla_integration.service import SallaError, call_salla
from preparation_file_registry import REGISTRY
from preparation_piece_barcode import (
    parse_preparation_piece_barcode,
    preparation_piece_id,
)
from tz_utils import riyadh_now_aware


PIECES = "mezan_preparation_pieces_v1"
PIECE_EVENTS = "mezan_preparation_piece_events_v1"
DEFAULT_ESTIMATED_DURATION_MINUTES = 2 * 24 * 60
MAX_HISTORY_ROWS = 5000
ASSEMBLY_BOARD_READ_TIMEOUT_SECONDS = 10

PIECE_STATUS_ASSIGNED = "assigned"
PIECE_STATUS_IN_PROGRESS = "in_progress"
PIECE_STATUS_READY_FOR_RECEIPT = "ready_for_employee_receipt"
PIECE_STATUS_RECEIVED = "received"
PIECE_STATUS_READY_FOR_ASSEMBLY = "ready_for_assembly"
PIECE_STATUS_BLOCKED = "blocked"
PIECE_STATUS_CANCELLED = "cancelled"
PREPARATION_RECEIPT_PERMISSION = "inventory.preparation.receive"

_INSTALLED = False
_ORIGINAL_FINALIZE = None
_ORIGINAL_RECONCILE_ORDER_STAGE = None


class FileSchedulePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["automatic", "required"]
    required_due_at: datetime | None = None


class StartPreparationFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=1000)


class ReceivePreparationPieceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=8, max_length=160)


class MarkAssemblyPieceReadyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=8, max_length=160)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _piece_id(
    *,
    user_id: str,
    batch_id: str,
    order_number: str,
    order_item_id: str,
    unit_index: int,
) -> str:
    return preparation_piece_id(
        user_id=user_id,
        batch_id=batch_id,
        order_number=order_number,
        order_item_id=order_item_id,
        unit_index=unit_index,
    )


def _positive_unit_indices(line: dict[str, Any]) -> list[int]:
    raw_values = (
        [line.get("unit_index")]
        if line.get("unit_index") not in (None, "")
        else line.get("unit_indices") or []
    )
    values: list[int] = []
    for value in raw_values:
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if number > 0 and number not in values:
            values.append(number)
    if values:
        return values
    try:
        quantity = max(1, int(line.get("quantity") or 1))
    except (TypeError, ValueError, OverflowError):
        quantity = 1
    return list(range(1, quantity + 1))


def _service_context_key(line: dict[str, Any]) -> str:
    """Identify one order line so option-linked services cannot cross-contaminate.

    A Salla product can appear more than once in the same order with different
    customer options.  Product id alone is therefore not a safe service-plan
    key: the later line would overwrite the earlier line's services.
    """
    order_number = _text(line.get("order_number"))
    order_item_id = _text(line.get("order_item_id"))
    if order_number and order_item_id:
        return f"order:{order_number}:item:{order_item_id}"
    return (
        _text(line.get("group_key"))
        or _text(line.get("product_id"))
    )


def validate_materialized_piece_count(
    *,
    batch: dict[str, Any],
    registry: dict[str, Any],
    pieces: list[dict[str, Any]],
) -> int:
    """Fail closed when a ready file did not produce every physical piece."""
    expected_piece_count = int(
        batch.get("physical_quantity")
        or registry.get("physical_quantity")
        or batch.get("allocated_quantity")
        or registry.get("allocated_quantity")
        or 0
    )
    if expected_piece_count <= 0 or len(pieces) != expected_piece_count:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "preparation_piece_count_mismatch",
                "expected_piece_count": expected_piece_count,
                "actual_piece_count": len(pieces),
            },
        )
    return expected_piece_count


def _selected_spec_pairs(line: dict[str, Any]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for row in line.get("file_spec_fields") or []:
        if not isinstance(row, dict):
            continue
        name = _normalized(row.get("name"))
        value = _normalized(row.get("value"))
        if name and value:
            pairs.add((name, value))
    for name, value in (line.get("product_options") or {}).items():
        normalized_name = _normalized(name)
        normalized_value = _normalized(value)
        if normalized_name and normalized_value:
            pairs.add((normalized_name, normalized_value))
    for name, value in (
        ("المقاس", line.get("size")),
        ("اللون", line.get("color")),
        ("الاسم", line.get("customer_name")),
    ):
        normalized_value = _normalized(value)
        if normalized_value:
            pairs.add((_normalized(name), normalized_value))
    return pairs


def _resource_is_service(resource: dict[str, Any]) -> bool:
    return _normalized(resource.get("kind")) == "service"


def inherit_required_services(
    *,
    line: dict[str, Any],
    product_links: Iterable[dict[str, Any]],
    option_bindings: Iterable[dict[str, Any]],
    resources_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Inherit services while preserving why each service is invoice-eligible."""
    selected_pairs = _selected_spec_pairs(line)
    filled_option_names = {name for name, _value in selected_pairs}
    inherited: dict[str, dict[str, Any]] = {}

    def add(
        resource_id: Any,
        quantity: Any,
        source: str,
        condition=None,
        *,
        customer_selected: bool = False,
        supplier_invoice_required: bool = False,
    ) -> None:
        key = _text(resource_id)
        resource = resources_by_id.get(key)
        if not key or not resource or not _resource_is_service(resource):
            return
        try:
            required_quantity = float(quantity or 1)
        except (TypeError, ValueError, OverflowError):
            required_quantity = 1.0
        if required_quantity <= 0:
            required_quantity = 1.0
        inherited[key] = {
            "service_id": key,
            "service_name": _text(resource.get("name")) or key,
            "service_code": _text(resource.get("code")) or None,
            "required_quantity": required_quantity,
            "unit": _text(resource.get("unit")) or "job",
            "reference_unit_cost": resource.get("unit_cost"),
            "source": source,
            "condition": condition,
            "customer_selected": customer_selected,
            "supplier_invoice_required": supplier_invoice_required,
            "status": "pending",
            "completed_quantity": 0.0,
        }

    for link in product_links:
        permanent_invoice_service = (
            link.get("supplier_invoice_required") is True
        )
        add(
            link.get("resource_id"),
            link.get("quantity"),
            (
                "supplier_receiving_permanent"
                if permanent_invoice_service
                else "product"
            ),
            customer_selected=False,
            supplier_invoice_required=permanent_invoice_service,
        )

    for binding in option_bindings:
        if _text(binding.get("mode")) != "resource":
            continue
        option_name = _normalized(binding.get("option_name"))
        value_name = _normalized(binding.get("value_name"))
        if not option_name:
            continue
        # Free-form bindings describe presence, not a literal customer answer.
        # Legacy __option__ and current filled labels cannot equal every name.
        if _text(binding.get("value_id")) in {"__option__", "filled"}:
            selected = option_name in filled_option_names
        else:
            selected = bool(value_name) and (option_name, value_name) in selected_pairs
        if not selected:
            continue
        add(
            binding.get("resource_id"),
            binding.get("quantity"),
            "option",
            {
                "option_id": binding.get("option_id"),
                "option_name": binding.get("option_name"),
                "value_id": binding.get("value_id"),
                "value_name": binding.get("value_name"),
            },
            customer_selected=True,
            supplier_invoice_required=False,
        )

    return sorted(
        inherited.values(),
        key=lambda row: (
            _normalized(row.get("service_name")),
            _text(row.get("service_id")),
        ),
    )


def _duration_minutes(started_at: Any, completed_at: Any) -> int | None:
    if not isinstance(started_at, datetime) or not isinstance(completed_at, datetime):
        return None
    seconds = (completed_at - started_at).total_seconds()
    if seconds <= 0:
        return None
    return max(1, int(round(seconds / 60)))


def build_duration_history(
    rows: Iterable[dict[str, Any]],
) -> dict[tuple[str, str, str], int]:
    """Build median previous preparation time by employee/product/services."""
    exact: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    product: dict[tuple[str, str], list[int]] = defaultdict(list)
    global_values: list[int] = []
    for row in rows:
        duration = _duration_minutes(row.get("started_at"), row.get("completed_at"))
        if duration is None:
            continue
        employee_id = _text(row.get("responsible_employee_id"))
        product_id = _text(row.get("product_id"))
        signature = "|".join(sorted(
            _text(service.get("service_id"))
            for service in (row.get("services") or [])
            if _text(service.get("service_id"))
        ))
        exact[(employee_id, product_id, signature)].append(duration)
        product[(product_id, signature)].append(duration)
        global_values.append(duration)
    result: dict[tuple[str, str, str], int] = {}
    for key, values in exact.items():
        result[key] = int(statistics.median(values))
    for (product_id, signature), values in product.items():
        result[("", product_id, signature)] = int(statistics.median(values))
    result[("", "", "")] = (
        int(statistics.median(global_values))
        if global_values
        else DEFAULT_ESTIMATED_DURATION_MINUTES
    )
    return result


def build_piece_documents(
    *,
    user_id: str,
    registry: dict[str, Any],
    batch: dict[str, Any],
    services_by_product: dict[str, dict[str, Any]],
    assigned_at: datetime,
    duration_by_signature: dict[tuple[str, str, str], int] | None = None,
) -> list[dict[str, Any]]:
    """Expand batch lines to one durable record per physical piece."""
    duration_by_signature = duration_by_signature or {}
    batch_id = _text(batch.get("id"))
    employee_id = _text(registry.get("responsible_employee_id"))
    employee_name = _text(registry.get("responsible_employee_name"))
    file_number = _text(registry.get("file_number"))
    documents: list[dict[str, Any]] = []
    riyadh_tz = riyadh_now_aware().tzinfo

    for line in batch.get("lines") or []:
        if not isinstance(line, dict):
            continue
        product_id = _text(line.get("product_id"))
        line_service_context = (
            services_by_product.get(_service_context_key(line))
            or services_by_product.get(product_id)
            or {}
        )
        services = list(line_service_context.get("services") or [])
        if line.get("stock_service_only") and not services:
            raise HTTPException(409, detail={
                "code": "stock_service_link_required",
                "message": "لا توجد خدمة تجهيز مرتبطة بخيارات هذه القطعة المخزنية؛ راجع ربط الخدمات في إعدادات المنتج.",
            })
        signature = "|".join(sorted(_text(row.get("service_id")) for row in services))
        duration_minutes = int(duration_by_signature.get(
            (employee_id, product_id, signature),
            duration_by_signature.get(
                ("", product_id, signature),
                duration_by_signature.get(
                    ("", "", ""),
                    DEFAULT_ESTIMATED_DURATION_MINUTES,
                ),
            ),
        ))
        due_at = assigned_at + timedelta(minutes=max(1, duration_minutes))
        for unit_index in _positive_unit_indices(line):
            piece_id = _piece_id(
                user_id=user_id,
                batch_id=batch_id,
                order_number=_text(line.get("order_number")),
                order_item_id=_text(line.get("order_item_id")),
                unit_index=unit_index,
            )
            documents.append({
                "id": piece_id,
                **({"stock_service_only": True, "cabinet_number": line["cabinet_number"]}
                   if line.get("stock_service_only") else {}),
                "piece_id": piece_id,
                "user_id": user_id,
                "batch_id": batch_id,
                "file_number": file_number,
                "file_title": _text(registry.get("file_title")),
                "order_number": _text(line.get("order_number")),
                "order_item_id": _text(line.get("order_item_id")),
                "unit_index": unit_index,
                "group_key": _text(line.get("group_key")),
                "product_id": product_id or None,
                "product_name": _text(line.get("product_name")) or None,
                "sku": _text(line.get("sku")) or None,
                "selected_image_url": _text(line.get("selected_image_url")) or None,
                "resolved_image_url": _text(line.get("resolved_image_url")) or None,
                "image_url": (
                    _text(line.get("image_url"))
                    or _text(line.get("resolved_image_url"))
                    or next(
                        (
                            _text(candidate)
                            for candidate in line.get("image_candidates") or []
                            if _text(candidate)
                        ),
                        "",
                    )
                    or None
                ),
                "specifications_snapshot": list(line.get("file_spec_fields") or []),
                "product_options_snapshot": dict(line.get("product_options") or {}),
                "preparation_note": _text(line.get("preparation_note")) or None,
                "responsible_employee_id": employee_id,
                "responsible_employee_name": employee_name,
                "status": PIECE_STATUS_ASSIGNED,
                "execution_status": "not_started",
                "services": [dict(row) for row in services],
                "service_count": len(services),
                "completed_service_count": 0,
                "remaining_service_count": len(services),
                "service_plan_status": "pending" if services else "no_external_services",
                "schedule_mode": "automatic",
                "estimated_duration_minutes": duration_minutes,
                "estimated_due_at": due_at,
                "required_due_at": None,
                "assigned_at": assigned_at,
                "assignment_date": assigned_at.astimezone(riyadh_tz).strftime("%Y-%m-%d"),
                "created_at": assigned_at,
                "updated_at": assigned_at,
                "mezan_only": True,
                "salla_updated": False,
                "qoyod_updated": False,
            })
    return documents


def _piece_upsert_update(
    piece: dict[str, Any],
    *,
    updated_at: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Build a MongoDB upsert without conflicting update paths.

    MongoDB rejects an update when the same field appears in both ``$set`` and
    ``$setOnInsert``.  These mutable assignment fields must therefore be
    removed from the insert-only snapshot before an existing piece is
    reconciled with its current file and employee.
    """
    mutable_values = {
        "file_number": piece["file_number"],
        "file_title": piece["file_title"],
        "responsible_employee_id": piece["responsible_employee_id"],
        "responsible_employee_name": piece["responsible_employee_name"],
        "selected_image_url": piece.get("selected_image_url"),
        "resolved_image_url": piece.get("resolved_image_url"),
        "image_url": piece.get("image_url"),
        "updated_at": updated_at or _now(),
    }
    insert_values = {
        key: value
        for key, value in piece.items()
        if key not in mutable_values
    }
    return {
        "$setOnInsert": insert_values,
        "$set": mutable_values,
    }


async def ensure_piece_operation_indexes(db: Any) -> None:
    from bundle_supplier_pieces import ensure_supplier_piece_identity_index
    await ensure_supplier_piece_identity_index(db)
    # This key is shared with supplier-report startup; Mongo requires the same
    # canonical name when an identical index already exists.
    await db[PIECES].create_index(
        [("user_id", ASCENDING), ("order_number", ASCENDING)],
        name="ix_preparation_piece_order_cost_v1",
    )
    await db[PIECES].create_index(
        [
            ("user_id", ASCENDING),
            ("responsible_employee_id", ASCENDING),
            ("status", ASCENDING),
            ("updated_at", DESCENDING),
        ],
        name="ix_preparation_piece_employee_status_v1",
    )
    await db[PIECES].create_index(
        [
            ("user_id", ASCENDING),
            ("preparation_received_by", ASCENDING),
            ("preparation_receipt_status", ASCENDING),
            ("assembly_status", ASCENDING),
            ("preparation_received_at", DESCENDING),
        ],
        name="ix_preparation_piece_receiving_custody_v1",
    )
    await db[PIECES].create_index(
        [("user_id", ASCENDING), ("file_number", ASCENDING), ("unit_index", ASCENDING)],
        name="ix_preparation_piece_file_v1",
    )
    await db[PIECE_EVENTS].create_index(
        [("user_id", ASCENDING), ("piece_id", ASCENDING), ("occurred_at", DESCENDING)],
        name="ix_preparation_piece_events_v1",
    )


async def _service_context_for_batch(
    db: Any,
    *,
    user_id: str,
    batch: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    product_ids = sorted({
        _text(line.get("product_id"))
        for line in batch.get("lines") or []
        if isinstance(line, dict) and _text(line.get("product_id"))
    })
    if not product_ids:
        return {}
    product_links = await db[PRODUCT_RESOURCE_BINDINGS].find(
        {"user_id": user_id, "salla_product_id": {"$in": product_ids}},
        {"_id": 0},
    ).to_list(length=10000)
    option_bindings = await db[BINDINGS].find(
        {"user_id": user_id, "salla_product_id": {"$in": product_ids}, "mode": "resource"},
        {"_id": 0},
    ).to_list(length=20000)
    resource_ids = {
        _text(row.get("resource_id"))
        for row in [*product_links, *option_bindings]
        if _text(row.get("resource_id"))
    }
    resources = (
        await db[RESOURCES].find(
            {"user_id": user_id, "id": {"$in": sorted(resource_ids)}},
            {"_id": 0},
        ).to_list(length=max(1, len(resource_ids)))
        if resource_ids
        else []
    )
    resources_by_id = {_text(row.get("id")): row for row in resources if _text(row.get("id"))}
    from supplier_option_service_policy import supplier_service_option_bindings
    option_bindings = await supplier_service_option_bindings(
        db, user_id=user_id, bindings=option_bindings, resources_by_id=resources_by_id,
    )
    links_by_product: dict[str, list[dict[str, Any]]] = defaultdict(list)
    bindings_by_product: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in product_links:
        links_by_product[_text(row.get("salla_product_id"))].append(row)
    for row in option_bindings:
        bindings_by_product[_text(row.get("salla_product_id"))].append(row)
    context: dict[str, dict[str, Any]] = {}
    for line in batch.get("lines") or []:
        if not isinstance(line, dict):
            continue
        product_id = _text(line.get("product_id"))
        if product_id:
            context[_service_context_key(line)] = {"services": inherit_required_services(
                line=line,
                product_links=links_by_product.get(product_id, []),
                option_bindings=bindings_by_product.get(product_id, []),
                resources_by_id=resources_by_id,
            )}
    return context


async def prepare_preparation_piece_documents(
    db: Any,
    *,
    user_id: str,
    registry: dict[str, Any],
    batch: dict[str, Any],
) -> list[dict[str, Any]]:
    """Prepare the canonical physical/service snapshots without publishing them.

    The ordinary materializer and atomic employee/supplier assignment share the
    same bundle exclusions, line service plans, options, holds and durations.
    """
    from reviewed_products_catalog import bundle_parent_line_ids
    bundle_lines = await bundle_parent_line_ids(db, user_id,
        [_text(line.get("order_number")) for line in batch.get("lines", []) if isinstance(line, dict)])
    has_bundle = any(_text(line.get("order_item_id")) in bundle_lines[_text(line.get("order_number"))]
           for line in batch.get("lines", []) if isinstance(line, dict))
    if has_bundle and not registry.get("assignment_request_id"):
        raise HTTPException(409, detail={"code": "bundle_parent_preparation_export_forbidden",
            "requirements_route": "/fulfillment-v2/bundles/report"})
    if has_bundle:
        from operational_atomic import _ACTIVE
        active = _ACTIVE.get()
        if not active or active["db"] is not db or active["owner"] != user_id or active["profile"] != "preparation_assignment":
            raise HTTPException(409, detail={"code": "bundle_supplier_assignment_transaction_required"})
        from paid_bundle_stock import approved_supplier_base, SUPPLIER_SPEC
        groups = defaultdict(list)
        for row in batch["lines"]:
            number, key = _text(row.get("order_number")), _text(row.get("order_item_id"))
            if key in bundle_lines[number]:
                groups[number, key].append(row)
        for (number, key), rows in groups.items():
            if any(SUPPLIER_SPEC in (r.get("file_spec_fields") or []) for r in rows):
                # Exempt a signed supplier base only after checking every selected unit.
                if not await approved_supplier_base(db, user_id, number, key, selections=rows):
                    raise HTTPException(409, detail={"code": "stock_split_changed"})
                bundle_lines[number].remove(key)
        has_bundle = any(key in bundle_lines[number] for number, key in groups)
    history = await db[PIECES].find(
        {
            "user_id": user_id,
            "completed_at": {"$ne": None},
            "started_at": {"$ne": None},
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {
            "_id": 0,
            "responsible_employee_id": 1,
            "product_id": 1,
            "services": 1,
            "started_at": 1,
            "completed_at": 1,
        },
    ).sort("completed_at", -1).limit(MAX_HISTORY_ROWS).to_list(MAX_HISTORY_ROWS)
    duration_history = build_duration_history(history)
    service_context = await _service_context_for_batch(db, user_id=user_id, batch=batch)
    assigned_at = registry.get("registered_at")
    if not isinstance(assigned_at, datetime):
        assigned_at = _now()
    pieces = build_piece_documents(
        user_id=user_id,
        registry=registry,
        batch=batch,
        services_by_product=service_context,
        assigned_at=assigned_at,
        duration_by_signature=duration_history,
    )
    if has_bundle:
        from bundle_supplier_pieces import (
            supplier_leaf_intake_unit, supplier_materialization_query, build_supplier_leaf_pieces,
        )
        expanded = []
        for piece in pieces:
            number, line_id = _text(piece.get("order_number")), _text(piece.get("order_item_id"))
            if line_id not in bundle_lines[number]:
                expanded.append(piece)
                continue
            original, unit = await supplier_leaf_intake_unit(db, user_id, number, line_id, piece["unit_index"])
            leaf_pieces = build_supplier_leaf_pieces(owner=user_id, unit=unit, template=piece)
            changed = await db["mezan_component_consumption_units_v1"].update_one(
                supplier_materialization_query(original), {"$set": {
                    "bundle_leaves": unit["bundle_leaves"], "bundle_supplier_bridge_version": 1}})
            if changed.matched_count != 1:
                raise HTTPException(409, detail={"code": "bundle_supplier_unit_changed"})
            expanded.extend(leaf_pieces)
        pieces = expanded
        if batch.get("physical_quantity") != len(pieces) or registry.get("physical_quantity") != len(pieces):
            raise HTTPException(409, detail={"code": "bundle_supplier_physical_quantity_changed"})
    order_numbers = sorted({
        _text(piece.get("order_number"))
        for piece in pieces
        if _text(piece.get("order_number"))
    })
    runtime_workflows = await db[WORKFLOWS].find(
        {
            "user_id": user_id,
            "order_number": {"$in": order_numbers},
        },
        {
            "_id": 0,
            "order_number": 1,
            "customer_service_instructions": 1,
            "customer_service_hold_active": 1,
            "customer_service_hold_reason": 1,
            "experiment_run_id": 1,
            "experiment_generation": 1,
            "experiment_mode": 1,
        },
    ).to_list(max(len(order_numbers), 1)) if order_numbers else []
    runtime_by_order = {
        _text(row.get("order_number")): row
        for row in runtime_workflows
        if _text(row.get("order_number"))
    }
    for piece in pieces:
        runtime = runtime_by_order.get(_text(piece.get("order_number"))) or {}
        matching_instructions = []
        for instruction in runtime.get("customer_service_instructions") or []:
            scope = _text(instruction.get("scope")) or "order"
            target_ids = {
                _text(value)
                for value in (
                    list(instruction.get("target_ids") or [])
                    + [instruction.get("target_id")]
                )
                if _text(value)
            }
            if (
                scope == "order"
                or (
                    scope == "item"
                    and _text(piece.get("order_item_id")) in target_ids
                )
                or (
                    scope == "piece"
                    and _text(piece.get("piece_id")) in target_ids
                )
            ):
                matching_instructions.append(instruction)
        if matching_instructions:
            piece["customer_service_instructions"] = [instruction_banner(row, piece_id=_text(piece.get("piece_id")), order_item_id=_text(piece.get("order_item_id"))) for row in matching_instructions]
        matching_hold = next((
            instruction
            for instruction in matching_instructions
            if _text(instruction.get("action_type"))
            in {"edit_product", "edit_order", "delete_product", "cancel_order"}
            and _text(instruction.get("status"))
            in {"active", "waiting_customer_service_approval"}
        ), None)
        if runtime.get("customer_service_hold_active") and matching_hold:
            piece.update({
                "customer_service_hold_active": True,
                "customer_service_hold_reason": _text(
                    matching_hold.get("note")
                ) or None,
            })
        if runtime.get("experiment_mode") and _text(runtime.get("experiment_run_id")):
            piece.update({
                "experiment_mode": True,
                "experiment_run_id": _text(runtime.get("experiment_run_id")),
                "experiment_generation": int(runtime.get("experiment_generation") or 1),
                "financial_writes_allowed": False,
                "supplier_payable_allowed": False,
            })
    validate_materialized_piece_count(
        batch=batch,
        registry=registry,
        pieces=pieces,
    )
    return pieces


async def materialize_preparation_pieces(
    db: Any,
    *,
    user_id: str,
    registry: dict[str, Any],
) -> list[dict[str, Any]]:
    """Idempotently create physical pieces after file registration."""
    batch_id = _text(registry.get("batch_id"))
    if not batch_id:
        raise HTTPException(409, detail={"code": "preparation_file_batch_missing"})
    await ensure_piece_operation_indexes(db)
    batch = await db[BATCHES].find_one(
        {"user_id": user_id, "id": batch_id, "status": "ready"}, {"_id": 0},
    )
    if not batch:
        raise HTTPException(409, detail={"code": "preparation_batch_missing_for_piece_materialization"})
    if registry.get("assignment_request_id") and batch.get("physical_print_lines"):
        existing = await db[PIECES].find({"user_id": user_id, "batch_id": batch_id,
            "assignment_request_id": registry["assignment_request_id"]}, {"_id": 0}).to_list(
                int(registry.get("physical_quantity") or 0) + 1)
        validate_materialized_piece_count(batch=batch, registry=registry, pieces=existing)
        return existing
    pieces = await prepare_preparation_piece_documents(
        db, user_id=user_id, registry=registry, batch=batch,
    )
    for piece in pieces:
        await db[PIECES].update_one(
            {
                "user_id": user_id,
                "batch_id": piece["batch_id"],
                "order_number": piece["order_number"],
                "order_item_id": piece["order_item_id"],
                "unit_index": piece["unit_index"],
            },
            _piece_upsert_update(piece),
            upsert=True,
        )
    now = _now()
    experiment_run_ids = sorted({
        _text(piece.get("experiment_run_id"))
        for piece in pieces if _text(piece.get("experiment_run_id"))
    })
    runtime_patch = {
        "execution_status": "assigned",
        "piece_count": len(pieces),
        "piece_registry_status": "ready",
        "piece_registry_materialized_at": now,
        "updated_at": now,
    }
    if len(experiment_run_ids) == 1:
        runtime_patch.update({
            "experiment_mode": True,
            "experiment_run_id": experiment_run_ids[0],
            "financial_writes_allowed": False,
        })
    runtime_unset = {
        "piece_registry_last_error": "",
        "piece_registry_last_error_code": "",
        "piece_registry_last_error_message": "",
        "piece_registry_last_error_at": "",
    }
    await db[REGISTRY].update_one(
        {"user_id": user_id, "batch_id": batch_id},
        {"$set": runtime_patch, "$unset": runtime_unset},
    )
    await db[BATCHES].update_one(
        {"user_id": user_id, "id": batch_id},
        {"$set": runtime_patch, "$unset": runtime_unset},
    )
    return pieces


_IN_PROGRESS_STATUS_NAME = "قيد التنفيذ"
_IN_PROGRESS_STATUS_SLUG = "in_progress"


def _walk_salla_status_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_salla_status_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_salla_status_dicts(child)


def _salla_in_progress_status_id(response: Any) -> Any:
    """Resolve the store's exact custom ``قيد التنفيذ`` status id."""
    for row in _walk_salla_status_dicts(response):
        if _text(row.get("name")) != _IN_PROGRESS_STATUS_NAME:
            continue
        status_id = row.get("id") or row.get("status_id")
        if status_id not in (None, ""):
            return int(status_id) if _text(status_id).isdigit() else status_id
    return None


def _salla_order_is_in_progress(order: Any) -> bool:
    status = order.get("status") if isinstance(order, dict) else None
    for row in _walk_salla_status_dicts(status):
        if _text(row.get("name")) == _IN_PROGRESS_STATUS_NAME:
            return True
        slug = _normalized(row.get("slug")).replace(" ", "_")
        if slug == _IN_PROGRESS_STATUS_SLUG:
            return True
    return False


async def _sync_salla_in_progress(
    db: Any,
    *,
    user_id: str,
    order: Any,
    reserve_dispatch: Callable | None = None,
    validate_current: Callable | None = None,
    confirmed_order: dict | None = None,
) -> tuple[str, str | None]:
    """Set and verify the order's exact custom in-progress status in Salla."""
    source = getattr(order, "source", None)
    internal_order_id = (
        _text(getattr(source, "source_order_id", None))
        or _text(getattr(order, "order_id", None))
    )
    if not internal_order_id:
        return "pending", "missing_salla_order_id"

    try:
        current_response = await call_salla(
            db,
            user_id,
            "GET",
            f"/orders/{internal_order_id}",
        )
        current = (
            current_response.get("data")
            if isinstance(current_response, dict)
            else None
        )
        if validate_current is not None and not validate_current(current):
            return "pending", "salla_current_status_not_eligible"
        if _salla_order_is_in_progress(current):
            if confirmed_order is not None:
                confirmed_order.update(current)
            return "sent", None
    except SallaError:
        if reserve_dispatch is not None:
            return "pending", "salla_in_progress_read_failed"
        # Continue to the authoritative status discovery/write attempt.
        pass

    try:
        statuses = await call_salla(db, user_id, "GET", "/orders/statuses")
        status_id = _salla_in_progress_status_id(statuses)
        if status_id is None:
            return "pending", "in_progress_status_not_found"
        if reserve_dispatch is not None and not await reserve_dispatch():
            return "pending", "salla_in_progress_confirmation_required"
        if validate_current is not None:
            # The local reservation can wait on an owner transaction. Recheck
            # the provider immediately after it so a terminal observation is
            # never overwritten by a stale pre-reservation read.
            response = await call_salla(db, user_id, "GET", f"/orders/{internal_order_id}")
            current = response.get("data") if isinstance(response, dict) else None
            if not validate_current(current):
                return "pending", "salla_current_status_not_eligible"
            if _salla_order_is_in_progress(current):
                if confirmed_order is not None:
                    confirmed_order.update(current)
                return "sent", None
        await call_salla(
            db,
            user_id,
            "POST",
            f"/orders/{internal_order_id}/status",
            json={"status_id": status_id},
            **({"single_post_attempt": True} if reserve_dispatch is not None else {}),
        )
    except SallaError as exc:
        return "pending", f"salla_{exc.status_code}"

    try:
        for attempt in range(6):
            if attempt:
                await asyncio.sleep(0.5)
            response = await call_salla(
                db,
                user_id,
                "GET",
                f"/orders/{internal_order_id}",
            )
            latest = response.get("data") if isinstance(response, dict) else None
            if validate_current is not None and not validate_current(latest):
                return "pending", "salla_current_status_not_eligible"
            if _salla_order_is_in_progress(latest):
                if confirmed_order is not None:
                    confirmed_order.update(latest)
                return "sent", None
    except SallaError as exc:
        return "pending", f"salla_verify_{exc.status_code}"
    return "pending", "salla_in_progress_not_confirmed"


async def _assigned_reconcile_order_stage(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    batch_id: str,
    actor: dict[str, Any],
) -> tuple[bool, int]:
    """Advance full allocation using the workflow's original review contract."""
    workflow = await db[WORKFLOWS].find_one(
        {"user_id": user_id, "order_number": order_number},
        {"_id": 0},
    )
    if not workflow:
        return False, 0
    if not is_known_review_mode(workflow.get("completion_mode")):
        raise HTTPException(409, detail={"code": "review_completion_mode_unknown"})
    stage = _text(workflow.get("stage"))
    if stage not in {"reviewed", "in_progress"}:
        return stage == "in_progress", 0
    local_contract = workflow.get("completion_mode") == LOCAL_COMPLETION_MODE
    if stage == "in_progress" and not local_contract:
        return True, 0
    context = await load_reviewed_product_context(
        db,
        user_id=user_id,
        limit=MAX_REVIEWED_ORDERS,
        order_number=order_number,
    )
    order = next(
        (
            candidate
            for candidate, _row in context.get("pairs") or []
            if _text(candidate.order_number) == order_number
        ),
        None,
    )
    if order is None:
        return False, 0
    if local_contract:
        local_workflows = await load_local_review_workflows(
            db, user_id=user_id, order_numbers=[order_number], workflows=[workflow],
        )
        if not local_review_stage_eligible(order, local_workflows.get(order_number), {"reviewed", "in_progress"}):
            raise HTTPException(409, detail={"code": "local_review_preparation_not_eligible"})
    direct_coverage = None
    if local_contract:
        from review_direct_preparation_sync import (
            has_direct_route, preparation_routing_coverage, reconcile_direct_preparation_after_review,
        )
        if has_direct_route(workflow):
            direct_coverage = await preparation_routing_coverage(db, user_id=user_id, order=order, workflow=workflow)
            if direct_coverage is None:
                raise HTTPException(409, detail={"code": "direct_preparation_routing_not_proven"})
            if workflow.get("stock_route") and not workflow.get("stock_file"):
                return False, direct_coverage["remaining_quantity"]
            if direct_coverage["fully_routed"]:
                confirmed = await reconcile_direct_preparation_after_review(db, user_id=user_id,
                    order_number=order_number, actor=actor, result={}, batch_id=batch_id)
                state = confirmed.get("preparation_status_sync") or {}
                if state.get("state") != "sent":
                    raise RuntimeError("salla_in_progress_status_sync_failed:" + _text(state.get("reason")))
                return True, 0
    states = {
        _text(row.get("order_item_id")): dict(row)
        for row in workflow.get("items") or []
        if isinstance(row, dict) and _text(row.get("order_item_id"))
    }
    allocations = await db[PREPARATION_UNIT_ALLOCATIONS].find(
        {"user_id": user_id, "order_number": order_number, "status": "committed"},
        {"_id": 0, "order_item_id": 1, "unit_index": 1},
    ).to_list(10000)
    allocated_by_item: dict[str, set[int]] = defaultdict(set)
    for row in allocations:
        item_id = _text(row.get("order_item_id"))
        try:
            unit_index = int(row.get("unit_index"))
        except (TypeError, ValueError, OverflowError):
            continue
        if item_id and unit_index > 0:
            allocated_by_item[item_id].add(unit_index)
    required = allocated = 0
    for item in getattr(order, "items", None) or []:
        item_id = _text(getattr(item, "order_item_id", None))
        if direct_coverage is not None and states.get(item_id, {}).get("preparation_route") == "direct_assembly":
            continue
        if states.get(item_id, {}).get("supplier_export") is False:
            continue
        try:
            quantity = max(0, int(round(float(getattr(item, "quantity", 0)))))
        except (TypeError, ValueError, OverflowError):
            quantity = 0
        prefix = (states.get(item_id, {}).get("option_plan") or {}).get("direct_prefix", 0)
        if prefix and not 0 < prefix < quantity:
            raise HTTPException(409, detail={"code": "supplier_stock_quantity_changed"})
        required += quantity - prefix
        allocated += min(quantity - prefix, len({
            index for index in allocated_by_item.get(item_id, set())
            if not local_contract or prefix < index <= quantity
        }))
    remaining = max(0, required - allocated)
    now = _now()
    fully_allocated = remaining == 0 and (required > 0 or not local_contract)
    salla_status_allowed = (
        workflow.get("experiment_mode") is not True
        or workflow.get("salla_status_writes_allowed") is True
    )
    salla_updated = False

    async def reserve_dispatch():
        # A permanent at-most-once marker, not an expiring lease. Never re-arm
        # after a timeout/crash: subsequent requests may only read/confirm.
        selector = {
            "user_id": user_id, "order_number": order_number,
            "completion_mode": LOCAL_COMPLETION_MODE,
            "review_completion_operation_id": workflow.get("review_completion_operation_id"),
            "stage": {"$in": ["reviewed", "in_progress"]},
            "revision": workflow.get("revision", 0),
            "salla_status_sync_state": {"$exists": False},
        }
        result = await db[WORKFLOWS].with_options(
            write_concern=WriteConcern(w="majority", j=True),
        ).update_one(selector, {"$set": {"salla_status_sync_state": "dispatch_started"}})
        return result.modified_count == 1

    if fully_allocated and salla_status_allowed:
        sync_status, sync_error = await _sync_salla_in_progress(
            db,
            user_id=user_id,
            order=order,
            **({"reserve_dispatch": reserve_dispatch} if local_contract else {}),
        )
        if sync_status != "sent":
            await db[EVENTS].insert_one({
                "user_id": user_id,
                "order_number": order_number,
                "batch_id": batch_id,
                "event_type": "order_in_progress_salla_sync_failed",
                "error_code": sync_error,
                "occurred_at": now,
                "actor_id": _text(actor.get("id")),
                "mezan_only": True,
                "salla_updated": False,
                "qoyod_updated": False,
            })
            raise RuntimeError(
                f"salla_in_progress_status_sync_failed:{sync_error or 'unknown'}"
            )
        salla_updated = True

    update = {
        "$set": {
            "preparation_progress": {
                "required_quantity": required,
                "allocated_quantity": allocated,
                "remaining_quantity": remaining,
                "updated_at": now,
                "last_batch_id": batch_id,
            },
            "preparation_assignment_status": (
                "assigned" if fully_allocated else "partially_assigned"
            ),
            "updated_at": now,
            "updated_by": _text(actor.get("id")),
        },
        "$addToSet": {"preparation_batch_ids": batch_id},
        "$inc": {"revision": 1},
    }
    if fully_allocated:
        update["$set"]["preparation_fully_allocated_at"] = now
    moved = fully_allocated and salla_updated
    if moved:
        update["$set"].update({
            "stage": "in_progress",
            **({"in_progress_at": now, "in_progress_by": _text(actor.get("id")),
                "in_progress_by_name": _text(actor.get("name") or actor.get("email"))}
               if stage == "reviewed" else {}),
        })
        if salla_updated:
            update["$set"].update({
                "salla_status_sync_state": "sent",
                "salla_status_name": _IN_PROGRESS_STATUS_NAME,
                "salla_status_slug": _IN_PROGRESS_STATUS_SLUG,
                "salla_status_synced_at": now,
            })
    result = await db[WORKFLOWS].update_one(
        {"user_id": user_id, "order_number": order_number, "stage": stage,
         **({"revision": workflow.get("revision", 0)} if local_contract else {})},
        update,
    )
    if local_contract and moved and not result.modified_count:
        latest = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order_number}, {"_id": 0},
        ) or {}
        if latest.get("stage") != "in_progress" or latest.get("salla_status_sync_state") != "sent":
            raise RuntimeError("salla_in_progress_local_confirmation_conflict")
    if fully_allocated and (not local_contract or (result.modified_count and stage == "reviewed")):
        await db[EVENTS].insert_one({
            "user_id": user_id,
            "order_number": order_number,
            "batch_id": batch_id,
            "event_type": (
                "order_moved_to_in_progress"
                if moved
                else "order_preparation_fully_assigned"
            ),
            "occurred_at": now,
            "actor_id": _text(actor.get("id")),
            "mezan_only": not salla_updated,
            "salla_updated": salla_updated,
            "qoyod_updated": False,
        })
        return moved, remaining
    return moved, remaining


def _can_start_assigned_file(
    user: dict[str, Any],
    registry: dict[str, Any],
    permissions: set[str] | None = None,
) -> bool:
    permissions = permissions or set()
    if not (
        user_can_manage_preparation(user)
        or "preparation.assigned.work" in permissions
    ):
        return False
    actor_id = _text(user.get("id"))
    if actor_id == _text(registry.get("responsible_employee_id")):
        return True
    role = _normalized(user.get("role"))
    return role in {"owner", "admin", "operations"} or user.get("is_owner") is True


async def _start_file_execution(
    db: Any,
    *,
    user_id: str,
    registry: dict[str, Any],
    actor: dict[str, Any],
    note: str | None,
    permissions: set[str] | None = None,
) -> dict[str, Any]:
    batch_id = _text(registry.get("batch_id"))
    file_number = _text(registry.get("file_number"))
    if not batch_id:
        raise HTTPException(status_code=409, detail={"code": "file_batch_missing"})
    if not _can_start_assigned_file(actor, registry, permissions):
        raise HTTPException(
            status_code=403,
            detail={"code": "assigned_file_start_permission_required"},
        )
    current_status = _text(registry.get("execution_status")) or "assigned"
    if current_status == "in_progress":
        return registry
    if current_status not in {"assigned", "not_started"}:
        raise HTTPException(
            status_code=409,
            detail={"code": "preparation_file_cannot_start", "status": current_status},
        )
    gate_pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "batch_id": batch_id,
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0, "piece_id": 1, "order_number": 1, "order_item_id": 1},
    ).to_list(10000)
    for piece in gate_pieces:
        await enforce_stage_instructions(
            db,
            user_id=user_id,
            order_number=_text(piece.get("order_number")),
            order_item_id=_text(piece.get("order_item_id")),
            piece_id=_text(piece.get("piece_id")),
            stage="preparation",
            actor_id=_text(actor.get("id")),
        )
    now = _now()
    actor_id = _text(actor.get("id"))
    actor_name = _text(actor.get("name") or actor.get("email"))
    result = await db[REGISTRY].update_one(
        {
            "user_id": user_id,
            "file_number": file_number,
            "status": "ready",
            "execution_status": {"$in": ["assigned", "not_started", None]},
        },
        {"$set": {
            "execution_status": "in_progress",
            "started_at": now,
            "started_by": actor_id,
            "started_by_name": actor_name,
            "start_note": _text(note) or None,
            "updated_at": now,
        }},
    )
    if not result.modified_count:
        latest = await db[REGISTRY].find_one(
            {"user_id": user_id, "file_number": file_number},
            {"_id": 0},
        )
        if _text((latest or {}).get("execution_status")) == "in_progress":
            return latest or registry
        raise HTTPException(status_code=409, detail={"code": "preparation_file_start_conflict"})
    await db[BATCHES].update_one(
        {"user_id": user_id, "id": batch_id},
        {"$set": {
            "execution_status": "in_progress",
            "started_at": now,
            "started_by": actor_id,
            "updated_at": now,
        }},
    )
    await db[PIECES].update_many(
        {
            "user_id": user_id,
            "batch_id": batch_id,
            "status": PIECE_STATUS_ASSIGNED,
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"$set": {
            "status": PIECE_STATUS_IN_PROGRESS,
            "execution_status": "in_progress",
            "started_at": now,
            "started_by": actor_id,
            "started_by_name": actor_name,
            "updated_at": now,
        }},
    )
    order_rows = await db[PIECES].find(
        {
            "user_id": user_id,
            "batch_id": batch_id,
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0, "order_number": 1},
    ).to_list(10000)
    order_numbers = sorted({_text(row.get("order_number")) for row in order_rows if _text(row.get("order_number"))})
    if order_numbers:
        await db[WORKFLOWS].update_many(
            {"user_id": user_id, "order_number": {"$in": order_numbers}, "stage": "reviewed"},
            {"$set": {
                "stage": "in_progress",
                "in_progress_at": now,
                "in_progress_by": actor_id,
                "in_progress_by_name": actor_name,
                "preparation_assignment_status": "started",
                "updated_at": now,
            }, "$inc": {"revision": 1}},
        )
    await db[PIECE_EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "batch_id": batch_id,
        "file_number": file_number,
        "event_type": "preparation_file_started",
        "order_numbers": order_numbers,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "note": _text(note) or None,
        "occurred_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    })
    return await db[REGISTRY].find_one(
        {"user_id": user_id, "file_number": file_number},
        {"_id": 0},
    ) or registry


def _piece_public(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key not in {"_id", "user_id", "image_b64"}}


def _can_receive_from_preparation(
    user: dict[str, Any],
    context: dict[str, Any],
) -> bool:
    return bool(
        context.get("is_owner")
        or PREPARATION_RECEIPT_PERMISSION in set(context.get("permissions") or [])
        or user_can_manage_preparation(user)
    )


def preparation_receipt_blocker(piece: dict[str, Any]) -> str | None:
    """Return why a piece cannot be handed from preparation to assembly."""
    status = _text(piece.get("status"))
    receipt_status = _text(piece.get("preparation_receipt_status"))
    supplier_dispatch_status = _text(piece.get("supplier_dispatch_status"))
    if (
        receipt_status == "received"
        or status == PIECE_STATUS_READY_FOR_ASSEMBLY
    ):
        return "preparation_piece_already_received"
    if status == PIECE_STATUS_CANCELLED:
        return "preparation_piece_cancelled"
    if _preparation_incomplete_services(piece):
        return "preparation_piece_services_incomplete"
    # These fields are written together by supplier_service_completion_update
    # after the supplier receipt commits. A generic UI/status="received" is
    # not proof that the physical product came back from the supplier.
    if not (supplier_dispatch_status == "received"
            and _text(piece.get("execution_status")) == "received_from_supplier"
            and piece.get("received_at")):
        return "preparation_piece_supplier_receipt_required"
    return None


def _preparation_service_is_complete(service: dict[str, Any]) -> bool:
    """Use the same completion contract as supplier receiving without imports.

    Keeping this check local avoids a circular import while still accepting
    both the durable ``completed`` status and older quantity-complete records.
    """
    if _text(service.get("status")).casefold() == "completed":
        return True
    try:
        required = float(service.get("required_quantity") or 1)
    except (TypeError, ValueError, OverflowError):
        required = 1.0
    if required <= 0:
        required = 1.0
    try:
        completed = float(service.get("completed_quantity") or 0)
    except (TypeError, ValueError, OverflowError):
        completed = 0.0
    return completed >= required


def _preparation_incomplete_services(
    piece: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return unfinished required services from the authoritative snapshot."""
    return [
        dict(service)
        for service in piece.get("services") or []
        if isinstance(service, dict)
        and not _preparation_service_is_complete(service)
    ]


def _preparation_receipt_specs(piece: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(name: Any, value: Any) -> None:
        label = _text(name)
        display_value = _text(value)
        key = (_normalized(label), _normalized(display_value))
        if not label or not display_value or key in seen:
            return
        seen.add(key)
        rows.append({"name": label, "value": display_value})

    for row in piece.get("specifications_snapshot") or []:
        if isinstance(row, dict):
            add(
                row.get("name") or row.get("label") or row.get("title"),
                row.get("value") or row.get("answer") or row.get("text"),
            )
    for name, value in (piece.get("product_options_snapshot") or {}).items():
        add(name, value)
    return rows


def _preparation_receipt_piece_public(
    piece: dict[str, Any],
    *,
    matched_piece_id: str = "",
) -> dict[str, Any]:
    blocker = preparation_receipt_blocker(piece)
    status = _text(piece.get("status"))
    status_labels = {
        PIECE_STATUS_ASSIGNED: "لم يبدأ التجهيز",
        PIECE_STATUS_IN_PROGRESS: "قيد التجهيز",
        PIECE_STATUS_READY_FOR_RECEIPT: "بانتظار استلام المورد",
        PIECE_STATUS_RECEIVED: "تم استلام المورد",
        PIECE_STATUS_READY_FOR_ASSEMBLY: "جاهز للتجميع والعنونة",
        PIECE_STATUS_BLOCKED: "متوقف",
        PIECE_STATUS_CANCELLED: "ملغى",
    }
    image_url = (
        _text(piece.get("selected_image_url"))
        or _text(piece.get("resolved_image_url"))
        or _text(piece.get("image_url"))
        or None
    )
    piece_id = _text(piece.get("piece_id") or piece.get("id"))
    incomplete_services = _preparation_incomplete_services(piece)
    return {
        "piece_id": piece_id,
        "order_number": _text(piece.get("order_number")),
        "order_item_id": _text(piece.get("order_item_id")) or None,
        "unit_index": piece.get("unit_index"),
        "product_id": _text(piece.get("product_id")) or None,
        "product_name": _text(piece.get("product_name")) or "منتج",
        "sku": _text(piece.get("sku")) or None,
        "image_url": image_url,
        "specifications": _preparation_receipt_specs(piece),
        "responsible_employee_id": _text(piece.get("responsible_employee_id")) or None,
        "responsible_employee_name": _text(piece.get("responsible_employee_name")) or "—",
        "status": status,
        "status_label": status_labels.get(status, status or "غير معروف"),
        "can_receive": blocker is None,
        "blocker_code": blocker,
        "remaining_service_count": len(incomplete_services),
        "pending_service_names": [
            _text(service.get("service_name") or service.get("service_code"))
            for service in incomplete_services
            if _text(service.get("service_name") or service.get("service_code"))
        ],
        "search_match": bool(matched_piece_id and piece_id == matched_piece_id),
        "preparation_received_at": piece.get("preparation_received_at"),
        "preparation_received_by": _text(
            piece.get("preparation_received_by")
        ) or None,
        "preparation_received_by_name": _text(
            piece.get("preparation_received_by_name")
        ) or None,
        "preparation_received_from_employee_id": _text(
            piece.get("preparation_received_from_employee_id")
            or piece.get("responsible_employee_id")
        ) or None,
        "preparation_received_from_employee_name": _text(
            piece.get("preparation_received_from_employee_name")
            or piece.get("responsible_employee_name")
        ) or "—",
        "assembly_status": _text(piece.get("assembly_status")) or "pending",
        "customer_service_instructions": list(
            piece.get("customer_service_instructions") or []
        ),
    }


def _preparation_receipt_order_number(value: Any) -> str:
    raw = _text(value).removeprefix("#").strip()
    if raw.casefold().startswith("طلب"):
        raw = raw[3:].strip().removeprefix("#").strip()
    return raw


async def _preparation_receiving_active_order_pieces(
    db: Any, *, user_id: str, pieces: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Read visibility follows synced Salla status, not stale local piece state."""
    numbers = sorted({_text(piece.get("order_number")) for piece in pieces} - {""})
    if not numbers:
        return []
    sources = await db["unified_orders"].find(
        {"user_id": user_id, "order_number": {"$in": numbers}},
        {
            "_id": 0, "order_number": 1, "order_status": 1, "order_status_slug": 1,
            "raw_by_source.salla_direct.status": 1,
            "raw_by_source.salla_direct.status_slug": 1,
            "g47_salla_snapshot.requires_authoritative_refresh": 1,
        },
    ).to_list(None)
    # Component reconciliation does not change the order's status. Project only
    # its status freshness flag so an unrelated component_pending phase does
    # not temporarily hide valid receipts. This is a read filter, not authority
    # for changing piece, workflow, shipping or receipt state.
    active = {_text(source.get("order_number")) for source in sources
              if canonical_status(source) == "in_progress"}
    return [piece for piece in pieces if _text(piece.get("order_number")) in active]


async def _preparation_receipt_search(
    db: Any,
    *,
    user_id: str,
    query: str,
) -> dict[str, Any]:
    matched_piece_id = parse_preparation_piece_barcode(query) or ""
    order_number = ""
    if matched_piece_id:
        matched_piece = await db[PIECES].find_one(
            {"user_id": user_id, "piece_id": matched_piece_id},
            {"_id": 0, "image_b64": 0},
        )
        if not matched_piece:
            raise HTTPException(
                status_code=404,
                detail={"code": "preparation_piece_not_found"},
            )
        order_number = _text(matched_piece.get("order_number"))
    else:
        order_number = _preparation_receipt_order_number(query)
    if not order_number:
        raise HTTPException(
            status_code=422,
            detail={"code": "preparation_receipt_search_required"},
        )

    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "order_number": order_number,
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0, "image_b64": 0},
    ).to_list(1000)
    if not pieces:
        raise HTTPException(
            status_code=404,
            detail={"code": "preparation_receipt_order_not_found"},
        )
    await _assert_preparation_receipt_salla_status(db, user_id=user_id, order_number=order_number)

    rows = [
        _preparation_receipt_piece_public(
            piece,
            matched_piece_id=matched_piece_id,
        )
        for piece in pieces
        if _text(piece.get("status")) != PIECE_STATUS_CANCELLED
    ]
    rows.sort(key=lambda row: (
        0 if row["search_match"] else 1,
        0 if row["can_receive"] else 1,
        int(row.get("unit_index") or 0),
        _text(row.get("piece_id")),
    ))
    return {
        "order_number": order_number,
        "matched_piece_id": matched_piece_id or None,
        "pieces": rows,
        "summary": {
            "total": len(rows),
            "ready_to_receive": sum(1 for row in rows if row["can_receive"]),
            "received": sum(
                1
                for row in rows
                if row["status"] == PIECE_STATUS_READY_FOR_ASSEMBLY
            ),
        },
    }


def _piece_has_completed_preparation_receipt(piece: dict[str, Any]) -> bool:
    return bool(
        _text(piece.get("preparation_receipt_status")) == "received"
        or _text(piece.get("status")) == PIECE_STATUS_READY_FOR_ASSEMBLY
    )


async def _refresh_preparation_receipt_progress(
    db: Any,
    *,
    user_id: str,
    piece: dict[str, Any],
    actor_id: str,
    actor_name: str,
    now: datetime,
    update_file: bool = True,
) -> dict[str, Any]:
    order_number = _text(piece.get("order_number"))
    order_pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "order_number": order_number,
            "status": {"$ne": PIECE_STATUS_CANCELLED},
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0},
    ).to_list(10000)
    received_count = sum(
        1 for row in order_pieces if _piece_has_completed_preparation_receipt(row)
    )
    total_count = len(order_pieces)
    completed = bool(total_count and received_count == total_count)
    workflow = await db[WORKFLOWS].find_one({"user_id": user_id, "order_number": order_number}) or {}
    # Physical custody is independent of review, payment and components. This
    # function records counts only; assembly/Ready owns guarded promotion.
    workflow_patch: dict[str, Any] = {
        "preparation_receipt_status": "completed" if completed else "partial",
        "preparation_received_piece_count": received_count,
        "preparation_piece_count": total_count,
        "preparation_receipt_updated_at": now,
        "updated_at": now,
        "updated_by": actor_id,
    }
    # Custody alone cannot promote or demote an otherwise ineligible workflow.
    await db[WORKFLOWS].update_one(
        {
            "user_id": user_id,
            "order_number": order_number,
            "stage": {"$nin": ["completed", "delivering", "delivered"]},
        },
        {"$set": workflow_patch, "$inc": {"revision": 1}},
    )

    file_completed = await _refresh_preparation_file_receipt_progress(
        db, user_id=user_id, piece=piece, actor_id=actor_id, actor_name=actor_name, now=now,
    ) if update_file else False
    return {
        "order_number": order_number, "received_count": received_count,
        "total_count": total_count, "order_ready_for_assembly": workflow.get("stage") == "ready_to_ship",
        "file_completed": file_completed,
    }


async def _refresh_preparation_file_receipt_progress(
    db: Any, *, user_id: str, piece: dict[str, Any], actor_id: str, actor_name: str, now: datetime,
) -> bool:
    """Derived file/custody progress; never changes order readiness."""
    batch_id = _text(piece.get("batch_id"))
    file_number = _text(piece.get("file_number"))
    file_identity: dict[str, Any] = {"user_id": user_id}
    if batch_id:
        file_identity["batch_id"] = batch_id
    elif file_number:
        file_identity["file_number"] = file_number
    else:
        return False
    file_pieces = await db[PIECES].find(
        {
            **file_identity,
            "status": {"$ne": PIECE_STATUS_CANCELLED},
        },
        {"_id": 0, "status": 1, "preparation_receipt_status": 1},
    ).to_list(10000)
    file_received_count = sum(
        1 for row in file_pieces if _piece_has_completed_preparation_receipt(row)
    )
    file_completed = bool(
        file_pieces and file_received_count == len(file_pieces)
    )
    file_patch: dict[str, Any] = {
        "preparation_received_count": file_received_count,
        "preparation_receipt_updated_at": now,
        "updated_at": now,
    }
    if file_completed:
        file_patch.update({
            "execution_status": "completed",
            "completed_at": now,
            "completed_by": actor_id,
            "completed_by_name": actor_name,
        })
    registry_identity: dict[str, Any] = {"user_id": user_id}
    if batch_id:
        registry_identity["batch_id"] = batch_id
    else:
        registry_identity["file_number"] = file_number
    await db[REGISTRY].update_one(registry_identity, {"$set": file_patch})
    return file_completed


def _preparation_receiving_custody_groups(
    pieces: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group the current receiver's unassembled custody by preparation employee."""
    grouped: dict[str, dict[str, Any]] = {}

    def receipt_time(row: dict[str, Any]) -> datetime:
        value = row.get("preparation_received_at")
        return value if isinstance(value, datetime) else datetime.min.replace(tzinfo=timezone.utc)

    for piece in pieces:
        source_id = _text(
            piece.get("preparation_received_from_employee_id")
            or piece.get("responsible_employee_id")
        )
        source_name = _text(
            piece.get("preparation_received_from_employee_name")
            or piece.get("responsible_employee_name")
        ) or "غير محدد"
        key = source_id or f"name:{_normalized(source_name)}"
        group = grouped.setdefault(key, {
            "source_employee_id": source_id or None,
            "source_employee_name": source_name,
            "pieces": [],
        })
        group["pieces"].append(piece)

    rows: list[dict[str, Any]] = []
    for group in grouped.values():
        ordered = sorted(group["pieces"], key=receipt_time, reverse=True)
        timestamps = [
            row.get("preparation_received_at")
            for row in ordered
            if isinstance(row.get("preparation_received_at"), datetime)
        ]
        rows.append({
            "source_employee_id": group["source_employee_id"],
            "source_employee_name": group["source_employee_name"],
            "piece_count": len(ordered),
            "oldest_received_at": min(timestamps) if timestamps else None,
            "newest_received_at": max(timestamps) if timestamps else None,
            "pieces": [
                _preparation_receipt_piece_public(row)
                for row in ordered
            ],
        })

    rows.sort(
        key=lambda row: (
            row.get("newest_received_at")
            if isinstance(row.get("newest_received_at"), datetime)
            else datetime.min.replace(tzinfo=timezone.utc),
            _normalized(row.get("source_employee_name")),
        ),
        reverse=True,
    )
    return rows


async def _preparation_receiving_custody_view(
    db: Any,
    *,
    user_id: str,
    receiver_id: str,
) -> dict[str, Any]:
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "preparation_received_by": receiver_id,
            "preparation_receipt_status": "received",
            "status": PIECE_STATUS_READY_FOR_ASSEMBLY,
            "assembly_status": {"$ne": "ready"},
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0, "user_id": 0, "image_b64": 0},
    ).sort("preparation_received_at", -1).limit(10000).to_list(10000)
    pieces = await _preparation_receiving_active_order_pieces(db, user_id=user_id, pieces=pieces)
    groups = _preparation_receiving_custody_groups(pieces)
    return {
        "receiver_employee_id": receiver_id,
        "total_pieces": sum(int(row.get("piece_count") or 0) for row in groups),
        "groups": groups,
    }


# Bound the whole provider resolution, including token refresh, below Mongo's
# transaction lifetime. No receipt retry loop waits on a slow provider.
PREPARATION_RECEIPT_STATUS_TIMEOUT_SECONDS = 10.0


async def _assert_preparation_receipt_salla_status(db: Any, *, user_id: str, order_number: str) -> None:
    """Read Salla directly; never synchronize an order or issue a shipment."""
    from order_engine.shipping_label_service import _resolve_order
    from preparation_receipt_status_message import _values, LABELS
    import httpx
    try:
        internal_id, current = await asyncio.wait_for(
            _resolve_order(db, user_id, order_number), PREPARATION_RECEIPT_STATUS_TIMEOUT_SECONDS)
    except (ShippingLabelError, SallaError, TimeoutError, httpx.RequestError) as exc:
        raise HTTPException(409, detail={"code": "preparation_receipt_status_unverified",
            "message": "تعذّر التحقق من حالة الطلب الحالية في سلة؛ أعد المحاولة."}) from exc
    if _text(current.get("id")) != internal_id or _text(current.get("reference_id")) != order_number:
        raise HTTPException(409, detail={"code": "preparation_receipt_status_unverified"})
    statuses = _values(current.get("status")) | _values(current.get("status_slug"))
    if statuses != {"in_progress"}:
        status = next(iter(statuses)) if len(statuses) == 1 else None
        raise HTTPException(409, detail={"code": "preparation_receipt_order_not_in_progress",
            "order_status": status, "order_status_label": LABELS.get(status),
            "message": (f"حالة الطلب في سلة: «{LABELS[status]}». " if status in LABELS else "")
                + "يلزم أن تكون حالة الطلب الحالية في سلة «قيد التنفيذ» لاستلام القطعة."})


async def _receive_preparation_piece(
    db: Any, *, user_id: str, piece_id: str, client_request_id: str,
    actor_id: str, actor_name: str,
    authorize: Callable | None = None, from_assembly: bool = False,
) -> dict[str, Any]:
    args = dict(user_id=user_id, piece_id=piece_id, client_request_id=client_request_id,
                actor_id=actor_id, actor_name=actor_name)
    piece = await db[PIECES].find_one({"user_id": user_id, "$or": [
        {"piece_id": _text(piece_id).lower()}, {"id": _text(piece_id).lower()},
    ]}) or {}
    number = _text(piece.get("order_number"))
    if not piece or piece.get("experiment_archived_at"):
        raise HTTPException(404, detail={"code": "preparation_piece_not_found"})
    await _assert_preparation_receipt_salla_status(db, user_id=user_id, order_number=number)

    async def receive(scoped):
        if authorize:
            await authorize()
        current_piece = await scoped[PIECES].find_one({"user_id": user_id, "piece_id": _text(piece_id).lower()})
        if not current_piece or _text(current_piece.get("order_number")) != number:
            raise HTTPException(409, detail={"code": "preparation_piece_identity_changed"})
        if from_assembly and not _piece_has_completed_preparation_receipt(current_piece):
            if not assembly_direct_preparation_receipt_eligible(current_piece):
                raise HTTPException(409, detail={"code": "assembly_direct_receipt_piece_ineligible"})
            scope = {"user_id": user_id, "order_number": number}
            workflow = await scoped[WORKFLOWS].find_one(scope)
            order = await _current_assembly_order(scoped, **scope)
            await _ensure_assembly_order_eligible(
                scoped, user_id=user_id, workflow=workflow or {}, current_order=order,
                piece=current_piece,
            )
            # Custody can be blocked by an assembly instruction. Its activation
            # and component consumption belong to the separate Ready operation.
            target = {"stage": "assembly_labeling", "piece_id": current_piece["piece_id"],
                      "order_item_id": _text(current_piece.get("order_item_id"))}
            instructions = await active_stage_instructions(scoped, **scope, **target)
            enforce_instruction_rows(instructions, actor_id=actor_id, **target)
        result = await _receive_preparation_piece_impl(scoped, **args, update_file=False)
        # Recheck after work, before commit. A provider status change or access
        # revocation aborts the receipt and its progress/event writes together.
        await _assert_preparation_receipt_salla_status(db, user_id=user_id, order_number=number)
        if authorize:
            await authorize()
        return result

    result = await operational_owner(db, user_id, receive)
    # Registry is a derived file view outside the restricted owner capability.
    # Recompute it from committed receipts; never rerun order promotion here.
    result["progress"]["file_completed"] = await _refresh_preparation_file_receipt_progress(
        db, user_id=user_id, piece=piece, actor_id=actor_id, actor_name=actor_name, now=_now(),
    )
    return result


async def _receive_preparation_piece_impl(
    db: Any,
    *,
    user_id: str,
    piece_id: str,
    client_request_id: str,
    actor_id: str,
    actor_name: str,
    update_file: bool = True,
) -> dict[str, Any]:
    normalized_piece_id = _text(piece_id).lower()
    piece = await db[PIECES].find_one(
        {
            "user_id": user_id,
            "$or": [
                {"piece_id": normalized_piece_id},
                {"id": normalized_piece_id},
            ],
        },
        {"_id": 0},
    )
    if not piece or piece.get("experiment_archived_at"):
        raise HTTPException(
            status_code=404,
            detail={"code": "preparation_piece_not_found"},
        )

    if _piece_has_completed_preparation_receipt(piece):
        progress = await _refresh_preparation_receipt_progress(
            db,
            user_id=user_id,
            piece=piece,
            actor_id=actor_id,
            actor_name=actor_name,
            now=_now(),
            update_file=update_file,
        )
        return {
            "ok": True,
            "idempotent": True,
            "piece": _preparation_receipt_piece_public(piece),
            "progress": progress,
        }

    if piece.get("supplier_receiving_history"):
        from supplier_custody_evidence import require_handoff
        await require_handoff(db, user_id, piece)
    blocker = preparation_receipt_blocker(piece)
    if blocker:
        detail: dict[str, Any] = {"code": blocker}
        if blocker == "preparation_piece_services_incomplete":
            incomplete_services = _preparation_incomplete_services(piece)
            detail.update({
                "remaining_service_count": len(incomplete_services),
                "pending_service_names": [
                    _text(
                        service.get("service_name")
                        or service.get("service_code")
                    )
                    for service in incomplete_services
                    if _text(
                        service.get("service_name")
                        or service.get("service_code")
                    )
                ],
            })
        raise HTTPException(status_code=409, detail=detail)
    now = _now()
    update_result = await db[PIECES].update_one(
        {
            "user_id": user_id,
            "piece_id": normalized_piece_id,
            "status": _text(piece.get("status")),
            "preparation_receipt_status": {"$ne": "received"},
        },
        {"$set": {
            "status": PIECE_STATUS_READY_FOR_ASSEMBLY,
            "execution_status": PIECE_STATUS_READY_FOR_ASSEMBLY,
            "preparation_receipt_status": "received",
            "preparation_receipt_client_request_id": client_request_id,
            "preparation_received_at": now,
            "preparation_received_by": actor_id,
            "preparation_received_by_name": actor_name,
            "preparation_received_from_employee_id": (
                _text(piece.get("responsible_employee_id")) or None
            ),
            "preparation_received_from_employee_name": (
                _text(piece.get("responsible_employee_name")) or "—"
            ),
            "branch_handoff_at": now,
            "branch_handoff_by": actor_id,
            "branch_handoff_by_name": actor_name,
            "branch_handoff_status": "received_by_branch",
            "preparation_employee_custody_status": "handed_to_branch",
            "completed_at": now,
            "updated_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }},
    )
    if not update_result.modified_count:
        latest = await db[PIECES].find_one(
            {"user_id": user_id, "piece_id": normalized_piece_id},
            {"_id": 0},
        )
        if latest and _piece_has_completed_preparation_receipt(latest):
            progress = await _refresh_preparation_receipt_progress(
                db,
                user_id=user_id,
                piece=latest,
                actor_id=actor_id,
                actor_name=actor_name,
                now=now,
                update_file=update_file,
            )
            return {
                "ok": True,
                "idempotent": True,
                "piece": _preparation_receipt_piece_public(latest),
                "progress": progress,
            }
        raise HTTPException(
            status_code=409,
            detail={"code": "preparation_piece_receipt_conflict"},
        )

    updated = await db[PIECES].find_one(
        {"user_id": user_id, "piece_id": normalized_piece_id},
        {"_id": 0},
    ) or {**piece, "status": PIECE_STATUS_READY_FOR_ASSEMBLY}
    await db[PIECE_EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "piece_id": normalized_piece_id,
        "batch_id": _text(piece.get("batch_id")) or None,
        "file_number": _text(piece.get("file_number")) or None,
        "order_number": _text(piece.get("order_number")),
        "event_type": "preparation_piece_received_for_assembly",
        "client_request_id": client_request_id,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "occurred_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    })
    progress = await _refresh_preparation_receipt_progress(
        db,
        user_id=user_id,
        piece=updated,
        actor_id=actor_id,
        actor_name=actor_name,
        now=now,
        update_file=update_file,
    )
    return {
        "ok": True,
        "idempotent": False,
        "piece": _preparation_receipt_piece_public(updated),
        "progress": progress,
    }


def _direct_assembly_piece_id(
    order_number: str,
    order_item_id: str,
    unit_index: int,
) -> str:
    return "direct_" + hashlib.sha256(
        f"{order_number}:{order_item_id}:{unit_index}".encode("utf-8")
    ).hexdigest()[:32]


def _workflow_assembly_pieces(
    workflow: dict[str, Any],
    *,
    order_number: str,
) -> list[dict[str, Any]]:
    """Expose non-supplier assembly work as virtual pieces.

    These rows are deliberately not inserted into the physical preparation
    piece registry, so they never enter a supplier file, employee custody or
    preparation receipt.
    """
    pieces: list[dict[str, Any]] = []
    for row in workflow.get("operational_items") or []:
        if row.get("blocks_order_completion") is False:
            continue
        piece_id = _text(row.get("operational_item_id")).lower()
        if not piece_id:
            continue
        pieces.append({
            "piece_id": piece_id,
            "order_number": order_number,
            "order_item_id": _text(row.get("source_order_item_id")) or None,
            "unit_index": 1,
            "product_id": None,
            "product_name": _text(row.get("name")) or "منتج تشغيلي",
            "sku": None,
            "image_url": _text(row.get("image_url")) or None,
            "specifications_snapshot": list(row.get("linked_specs") or []),
            "responsible_employee_name": "التجميع والعنونة",
            "status": PIECE_STATUS_READY_FOR_ASSEMBLY,
            "assembly_status": (
                "ready"
                if _text(row.get("assembly_status")) == "ready"
                or _text(row.get("preparation_status")) == "ready"
                else "pending"
            ),
            "assembly_ready_at": row.get("assembly_ready_at"),
            "assembly_ready_by_name": row.get("assembly_ready_by_name"),
            "item_type": "internal_operational",
            "virtual_kind": "operational",
            "source_product_name": _text(
                row.get("source_product_name")
            ) or None,
            "supplier_export": False,
            "inventory_item": False,
            "financial_item": False,
            "mezan_only": True,
            "services": [],
        })

    for row in workflow.get("items") or []:
        prefix = (row.get("option_plan") or {}).get("direct_prefix", 0)
        internal = (row.get("option_plan") or {}).get("route") == "internal_preparation"
        if not internal and not prefix and _text(row.get("preparation_route")) != "direct_assembly":
            continue
        order_item_id = _text(row.get("order_item_id"))
        quantity = prefix or max(1, int(row.get("quantity") or 1))
        stored_piece_ids = [
            _text(value).lower()
            for value in (row.get("direct_assembly_piece_ids") or [])
            if _text(value)
        ]
        ready_piece_ids = {
            _text(value).lower()
            for value in (row.get("assembly_ready_piece_ids") or [])
            if _text(value)
        }
        for unit_index in range(1, quantity + 1):
            piece_id = (
                stored_piece_ids[unit_index - 1]
                if unit_index <= len(stored_piece_ids)
                else _direct_assembly_piece_id(
                    order_number,
                    order_item_id,
                    unit_index,
                )
            )
            pieces.append({
                "piece_id": piece_id,
                "order_number": order_number,
                "order_item_id": order_item_id or None,
                "unit_index": unit_index,
                "product_id": (
                    _text(
                        row.get("product_id")
                        or row.get("parent_product_id")
                    )
                    or None
                ),
                "product_name": _text(row.get("product_name")) or "منتج",
                "sku": _text(row.get("sku")) or None,
                "selected_image_url": (
                    _text(row.get("selected_image_url")) or None
                ),
                "specifications_snapshot": list(
                    row.get("specifications_snapshot") or []
                ),
                "responsible_employee_name": "تجهيز داخلي" if internal else "مخزون المستودع",
                "status": PIECE_STATUS_READY_FOR_ASSEMBLY,
                "assembly_status": (
                    "ready" if piece_id in ready_piece_ids else "pending"
                ),
                "assembly_ready_at": (
                    (row.get("assembly_ready_metadata") or {})
                    .get(piece_id, {})
                    .get("ready_at")
                ),
                "assembly_ready_by_name": (
                    (row.get("assembly_ready_metadata") or {})
                    .get(piece_id, {})
                    .get("ready_by_name")
                ),
                "item_type": "direct_assembly_product",
                "virtual_kind": "direct_assembly",
                "source_product_name": None,
                "supplier_export": False,
                "inventory_item": True,
                "financial_item": True,
                "mezan_only": True,
                "services": [],
            })
    return pieces


def assembly_piece_blocker(piece: dict[str, Any]) -> str | None:
    """Return why a received piece cannot be completed in assembly."""
    if _text(piece.get("assembly_status")) == "ready":
        return "assembly_piece_already_ready"
    supplier_status = _text(piece.get("supplier_dispatch_status"))
    if supplier_status and supplier_status != "received":
        return "assembly_piece_supplier_receipt_required"
    if _text(piece.get("status")) != PIECE_STATUS_READY_FOR_ASSEMBLY:
        return "assembly_piece_preparation_receipt_required"
    if piece.get("active_hold_id"):
        return "assembly_piece_stopped"
    return None


def _verified_supplier_employee_custody(piece: dict[str, Any] | None) -> bool:
    """Require actual supplier and employee receipt events, not UI stage alone."""
    if (not piece or piece.get("virtual_kind") or piece.get("experiment_archived_at")
            or piece.get("active_hold_id")):
        return False
    return bool(
        _text(piece.get("status")) == PIECE_STATUS_READY_FOR_ASSEMBLY
        and _text(piece.get("supplier_dispatch_status")) == "received"
        and piece.get("received_at")
        and _text(piece.get("preparation_receipt_status")) == "received"
        and piece.get("preparation_received_at")
        and _text(piece.get("preparation_received_by"))
        and not _preparation_incomplete_services(piece)
    )


def _reviewed_received_physical_piece(piece: dict[str, Any] | None) -> bool:
    """Shared search/write exception; completed pieces are handled as retries."""
    return bool(
        _verified_supplier_employee_custody(piece)
        and assembly_piece_blocker(piece) is None
    )


async def _assert_reviewed_physical_snapshot_current(
    db: Any, *, user_id: str, order_number: str,
) -> None:
    """Fence the exceptional reviewed Ready against a newer Salla source.

    Generation/plan acceptance alone is insufficient: the source watermark may
    have advanced without the stock lifecycle being reconciled. Both the
    approved component snapshot revision and the current canonical revision
    must be identical; neither may fall back to caller-provided DTO values.
    """
    from fulfillment_v2_routes import COMPONENT_LIFECYCLES
    lifecycle = await db[COMPONENT_LIFECYCLES].find_one({
        "user_id": user_id, "order_number": order_number,
    }) or {}
    source = await db["unified_orders"].find_one({
        "user_id": user_id, "order_number": order_number,
    }) or {}
    approved_revision = lifecycle.get("snapshot_revision")
    current_revision = (source.get("g47_salla_snapshot") or {}).get("revision")
    if (type(approved_revision) is not int or type(current_revision) is not int
            or approved_revision != current_revision):
        raise HTTPException(409, detail={"code": "component_source_snapshot_stale"})


def assembly_direct_preparation_receipt_eligible(piece: dict[str, Any]) -> bool:
    """Permit direct, confirmed custody handoff only for supplier-completed pieces.

    This is a preview for the assembly screen, not a receipt or a Ready action.
    The write endpoint revalidates tenant, actor, live Salla status, piece
    identity and supplier/service completion using the canonical receipt flow.
    """
    if piece.get("virtual_kind") or piece.get("experiment_archived_at"):
        return False
    if piece.get("active_hold_id") or _text(piece.get("status")) == PIECE_STATUS_BLOCKED:
        return False
    return bool(
        assembly_piece_blocker(piece) == "assembly_piece_preparation_receipt_required"
        and preparation_receipt_blocker(piece) is None
    )


def provable_piece_actor_attribution_repair(
    piece: dict[str, Any],
    events: Iterable[dict[str, Any]],
    *,
    merchant_owner_id: str,
) -> dict[str, Any]:
    """Return only actor-field repairs proven by the exact durable piece event.

    This helper is intentionally not called by normal reads or writes. It is a
    conservative repair primitive for historical cleanup: an event must match
    the exact client request id, event type and timestamp, and its actor must be
    a non-owner employee. Ambiguous or owner-attributed events produce no patch.
    """
    owner_id = _text(merchant_owner_id)
    event_rows = [row for row in events if isinstance(row, dict)]
    patch: dict[str, Any] = {}
    specs = (
        {
            "event_type": "preparation_piece_received_for_assembly",
            "client_request_field": "preparation_receipt_client_request_id",
            "timestamp_field": "preparation_received_at",
            "actor_id_field": "preparation_received_by",
            "actor_name_field": "preparation_received_by_name",
        },
        {
            "event_type": "assembly_piece_marked_ready",
            "client_request_field": "assembly_client_request_id",
            "timestamp_field": "assembly_ready_at",
            "actor_id_field": "assembly_ready_by",
            "actor_name_field": "assembly_ready_by_name",
        },
    )
    for spec in specs:
        request_id = _text(piece.get(spec["client_request_field"]))
        piece_at = piece.get(spec["timestamp_field"])
        current_actor_id = _text(piece.get(spec["actor_id_field"]))
        if not request_id or not piece_at:
            continue
        if current_actor_id and current_actor_id != owner_id:
            continue
        candidates = [
            row for row in event_rows
            if _text(row.get("event_type")) == spec["event_type"]
            and _text(row.get("client_request_id")) == request_id
            and row.get("occurred_at") == piece_at
            and _text(row.get("actor_id"))
            and _text(row.get("actor_id")) != owner_id
            and _text(row.get("actor_name"))
        ]
        if len(candidates) != 1:
            continue
        event = candidates[0]
        patch[spec["actor_id_field"]] = _text(event.get("actor_id"))
        patch[spec["actor_name_field"]] = _text(event.get("actor_name"))
    return patch


def _assembly_piece_route(piece: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Build the full required route, newest/future at top and oldest at bottom.

    Recorded milestones remain factual. Future required milestones are returned
    as pending/frozen rows so the employee can see the path still required to
    complete the piece without inventing timestamps or actors.
    """
    if piece.get("virtual_kind"):
        ready = _text(piece.get("assembly_status")) == "ready"
        label = "جاهز من التجميع والعنونة" if ready else "في التجميع والعنونة"
        return label, [{
            "label": "جاهز من التجميع والعنونة",
            "actor_name": (
                _text(piece.get("assembly_ready_by_name")) or None
                if ready else None
            ),
            "at": piece.get("assembly_ready_at") if ready else None,
            "state": "completed" if ready else "pending",
        }]

    supplier_status = _text(piece.get("supplier_dispatch_status"))
    supplier_name = _text(piece.get("supplier_name"))
    employee_name = _text(piece.get("responsible_employee_name"))
    supplier_route_started = bool(
        supplier_status
        or piece.get("sent_to_supplier_at")
        or _text(piece.get("supplier_id"))
        or supplier_name
    )
    supplier_sent = bool(
        piece.get("sent_to_supplier_at")
        or supplier_status in {"sent", "ready", "partial_received", "received"}
    )
    supplier_received = bool(
        piece.get("received_at")
        or supplier_status == "received"
    )
    preparation_received = bool(
        piece.get("preparation_received_at")
        or _piece_has_completed_preparation_receipt(piece)
    )
    assembly_ready = _text(piece.get("assembly_status")) == "ready"

    chronological: list[dict[str, Any]] = []

    # The initial employee assignment is always the bottom/oldest route row.
    if employee_name and employee_name != "—":
        chronological.append({
            "label": "تم إسناد المنتج لموظف التجهيز",
            "actor_name": employee_name,
            "at": (
                piece.get("reassigned_at")
                or piece.get("assigned_at")
                or piece.get("started_at")
            ),
            "state": "completed",
        })

    # Once a supplier route exists, expose both dispatch and receipt milestones.
    if supplier_route_started:
        chronological.append({
            "label": "تم إسناد المنتج إلى المورد",
            "actor_name": supplier_name or None,
            "at": piece.get("sent_to_supplier_at") if supplier_sent else None,
            "state": "completed" if supplier_sent else "pending",
        })
        chronological.append({
            "label": "تم الاستلام من المورد",
            "actor_name": supplier_name or None if supplier_received else None,
            "at": piece.get("received_at") if supplier_received else None,
            "state": "completed" if supplier_received else "pending",
        })

    # Every physical preparation piece must pass these final two milestones.
    chronological.append({
        "label": "تم الاستلام من موظف التجهيز",
        "actor_name": (
            _text(piece.get("preparation_received_by_name")) or None
            if preparation_received else None
        ),
        "at": piece.get("preparation_received_at") if preparation_received else None,
        "state": "completed" if preparation_received else "pending",
    })
    chronological.append({
        "label": "جاهز من التجميع والعنونة",
        "actor_name": (
            _text(piece.get("assembly_ready_by_name")) or None
            if assembly_ready else None
        ),
        "at": piece.get("assembly_ready_at") if assembly_ready else None,
        "state": "completed" if assembly_ready else "pending",
    })

    completed = [
        step for step in chronological
        if step.get("state") == "completed"
    ]
    current_label = completed[-1]["label"] if completed else "بانتظار التجهيز"
    if piece.get("active_hold_id") or _text(piece.get("status")) == PIECE_STATUS_BLOCKED:
        current_label = "المنتج متوقف"

    # UI renders top-to-bottom. Reverse so progression starts from the bottom:
    # employee assignment → supplier → receipt → final assembly.
    return current_label, list(reversed(chronological))


def _assembly_piece_public(
    piece: dict[str, Any],
    *,
    matched_piece_id: str = "",
) -> dict[str, Any]:
    piece_id = _text(piece.get("piece_id") or piece.get("id"))
    assembly_ready = _text(piece.get("assembly_status")) == "ready"
    blocker = assembly_piece_blocker(piece)
    stage_label, route_steps = _assembly_piece_route(piece)
    services = []
    for service in piece.get("services") or []:
        if not isinstance(service, dict):
            continue
        name = _text(service.get("service_name") or service.get("name"))
        if not name:
            continue
        services.append({
            "name": name,
            "status": _text(service.get("status")) or None,
        })
    return {
        **_preparation_receipt_piece_public(
            piece,
            matched_piece_id=matched_piece_id,
        ),
        "piece_id": piece_id,
        "item_type": _text(piece.get("item_type")) or "physical_product",
        "is_operational_item": (
            _text(piece.get("item_type")) == "internal_operational"
        ),
        "is_direct_assembly": (
            _text(piece.get("item_type")) == "direct_assembly_product"
        ),
        "source_product_name": (
            _text(piece.get("source_product_name")) or None
        ),
        "supplier_export": piece.get("supplier_export") is not False,
        "inventory_item": piece.get("inventory_item") is not False,
        "financial_item": piece.get("financial_item") is not False,
        "services": services,
        "assembly_ready": assembly_ready,
        "assembly_status": "ready" if assembly_ready else "pending",
        "assembly_ready_at": piece.get("assembly_ready_at"),
        "assembly_ready_by_name": (
            _text(piece.get("assembly_ready_by_name")) or None
        ),
        "can_mark_ready": blocker is None,
        "assembly_blocker_code": blocker,
        "current_stage_label": stage_label,
        "route_steps": route_steps,
        "search_match": bool(
            matched_piece_id and piece_id == matched_piece_id
        ),
    }


def _assembly_source_specs_by_item(order: Any | None) -> dict[str, list[dict[str, str]]]:
    """Return the complete customer option set for physical product cards.

    Preparation/supplier files may intentionally omit options moved to an
    operational item. Assembly is the final customer-facing checkpoint, so
    physical product cards must still show the complete original order option
    set while the operational card keeps its own linked copy.
    """
    if order is None:
        return {}
    items = (
        order.get("items")
        if isinstance(order, dict)
        else getattr(order, "items", None)
    ) or []
    rows: dict[str, list[dict[str, str]]] = {}
    for item in items:
        order_item_id = _text(
            item.get("order_item_id")
            if isinstance(item, dict)
            else getattr(item, "order_item_id", None)
        )
        if not order_item_id:
            continue
        rows[order_item_id] = [
            {"name": _text(spec.get("name")), "value": _text(spec.get("value"))}
            for spec in extract_item_specs(item)
            if _text(spec.get("name")) and _text(spec.get("value"))
        ]
    return rows


def _merge_assembly_piece_customer_specs(
    piece: dict[str, Any],
    source_specs: list[dict[str, str]],
) -> dict[str, Any]:
    if not source_specs or _text(piece.get("item_type")) == "internal_operational":
        return piece
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(row: Any) -> None:
        if not isinstance(row, dict):
            return
        name = _text(row.get("name") or row.get("label") or row.get("title"))
        value = _text(row.get("value") or row.get("answer") or row.get("text"))
        key = (_normalized(name), _normalized(value))
        if not name or not value or key in seen:
            return
        seen.add(key)
        merged.append({"name": name, "value": value})

    for row in source_specs:
        add(row)
    for row in piece.get("specifications_snapshot") or []:
        add(row)
    for name, value in (piece.get("product_options_snapshot") or {}).items():
        add({"name": name, "value": value})

    return {**piece, "specifications_snapshot": merged}


def _assembly_batch_id(user_id: str, order_number: str) -> str:
    digest = hashlib.sha256(
        f"{user_id}:{order_number}".encode("utf-8")
    ).hexdigest()[:24]
    return f"ship_assembly_{digest}"


async def _historical_assembly_context(db: Any, *, user_id: str, workflow: dict):
    """Read-only, explicit historical-plan contract; never selected by DTO failure."""
    if workflow.get("completion_mode") is not None or not workflow or isinstance(db, dict):
        return None, None, set()
    from stock_component_consumption_service import PLANS, UNITS
    number = _text(workflow.get("order_number"))
    plan = await db[PLANS].find_one({"user_id": user_id, "order_id": number})
    if not plan:
        return None, None, set()
    canonical = await db.unified_orders.find_one({"user_id": user_id, "order_number": number}) or {}
    evidence = historical_assembly_evidence(
        user_id=user_id, workflow=workflow, canonical=canonical, plan=plan,
    )
    units = await db[UNITS].find({"user_id": user_id, "plan_id": plan["_id"]},
                               {"order_line_id": 1, "unit_index": 1}).to_list(None)
    return plan, evidence, {(row.get("order_line_id"), row.get("unit_index")) for row in units}


def _historical_piece_matches(piece: dict, *, user_id: str, number: str, units: set) -> bool:
    if piece.get("order_number") != number or not _text(piece.get("piece_id")):
        return False
    if piece.get("virtual_kind") not in {"direct_assembly", "operational"} and piece.get("user_id") != user_id:
        return False
    if piece.get("virtual_kind") == "operational":
        return True  # Constructed only from the tenant-scoped workflow.
    return (piece.get("order_item_id"), piece.get("unit_index")) in units


def _assembly_in_progress(order: Any) -> bool:
    values = {str(getattr(order, key, None) or "").strip().lower().replace("_", " ")
              for key in ("status", "status_native")} - {""}
    return bool(values) and values.issubset({"in progress", "قيد التنفيذ"})


def _status_only_assembly_in_progress(source: dict | None, order: Any) -> bool:
    # Reconciliation flags and a missing/unmappable creation date are not an
    # order status. Keep coherent provider/root status evidence and reject a
    # contradictory mapped current order when one is available.
    source = source or {}
    status = canonical_status({**source, "g47_salla_snapshot": {}})
    return status == "in_progress" and (order is None or _assembly_in_progress(order))


async def _ensure_assembly_order_eligible(
    db: Any, *, user_id: str, workflow: dict[str, Any], current_order: Any,
    allow_reviewed_virtual: bool = False, piece: dict | None = None,
) -> bool:
    """Enforce the shared execution policy before existing component guards."""
    mode = workflow.get("completion_mode")
    if not is_known_review_mode(mode):
        raise HTTPException(409, detail={"code": "review_completion_mode_unknown"})
    number = _text(workflow.get("order_number"))
    reviewed_physical = (
        workflow.get("stage") == "reviewed"
        and not allow_reviewed_virtual
        and _reviewed_received_physical_piece(piece)
    )
    plan, evidence, units = await _historical_assembly_context(db, user_id=user_id, workflow=workflow)
    status_allowed = (
        evidence is not None and evidence.ready_in_progress is True
        and (current_order is None or _assembly_in_progress(current_order))
    ) if plan else _assembly_in_progress(current_order)
    from assembly_status_policy import source_status
    async def require_canonical_status():
        if await source_status(db, user_id, number) != "in_progress":
            raise HTTPException(409, detail={"code": "assembly_salla_in_progress_required"})
    if not status_allowed:
        raise HTTPException(409, detail={"code": "assembly_salla_in_progress_required"})
    if plan:
        if not historical_assembly_allowed(
            evidence, workflow, virtual=allow_reviewed_virtual, current_order=current_order,
            received_physical=(not allow_reviewed_virtual
                               and _reviewed_received_physical_piece(piece)),
        ):
            raise HTTPException(409, detail={"code": "assembly_order_not_ready"})
        from fulfillment_v2_routes import assert_component_execution
        await assert_component_execution(db, user_id=user_id, order_number=number, plan=plan)
        if not (piece and _historical_piece_matches(piece, user_id=user_id, number=number, units=units)):
            raise HTTPException(409, detail={"code": "assembly_order_not_ready"})
        if reviewed_physical:
            await _assert_reviewed_physical_snapshot_current(
                db, user_id=user_id, order_number=number,
            )
        await require_canonical_status()
        return False
    proven = await load_local_review_workflows(
        db, user_id=user_id, order_numbers=[number], workflows=[workflow],
    ) if mode == LOCAL_COMPLETION_MODE else {}
    if not assembly_execution_allowed(
        current_order, workflow, approved_workflow=proven.get(number),
        virtual=allow_reviewed_virtual,
        received_physical=(not allow_reviewed_virtual
                           and _reviewed_received_physical_piece(piece)),
    ):
        code = "local_review_assembly_not_eligible" if mode == LOCAL_COMPLETION_MODE else "assembly_order_not_ready"
        raise HTTPException(409, detail={"code": code})
    if mode != LOCAL_COMPLETION_MODE:
        await require_canonical_status()
        return False
    # Operational annotations can be the last virtual piece, so their lack of
    # material demand must not bypass a newer blocked component/source snapshot.
    from stock_component_consumption_service import PLANS
    from fulfillment_v2_routes import assert_component_execution, allow_legacy_component_execution
    plan = await db[PLANS].find_one({"user_id": user_id, "order_id": number})
    if plan:
        await assert_component_execution(db, user_id=user_id, order_number=number, plan=plan)
    elif reviewed_physical:
        # Newly allowing a reviewed physical Ready requires an actual current
        # stock reservation. Never mint a legacy audit exemption for this
        # exceptional transition.
        raise HTTPException(409, detail={"code": "component_reservation_missing"})
    elif not await allow_legacy_component_execution(db, user_id=user_id, order_number=number):
        raise HTTPException(409, detail={"code": "component_reservation_missing"})
    if reviewed_physical:
        await _assert_reviewed_physical_snapshot_current(
            db, user_id=user_id, order_number=number,
        )
    await require_canonical_status()
    return True


def _local_preparation_coverage_complete(order: Any, workflow: dict[str, Any], physical: list[dict[str, Any]]) -> bool:
    """Current source quantities, approved routes, and actual unit completion.

    Do not rebuild fulfillment here: that would rewrite inventory reservations
    during receipt. Source/component fences protect the approved classification.
    """
    lines = (workflow.get("fulfillment_decision") or {}).get("lines") or []
    current = {_text(item.order_item_id): item.quantity for item in (getattr(order, "items", None) or [])}
    if not current or len(current) != len(order.items) or len(lines) != len(current):
        return False
    if {_text(line.get("order_item_id")) for line in lines} != set(current):
        return False
    for line in lines:
        try:
            quantity = float(current[_text(line.get("order_item_id"))])
            if quantity <= 0 or not quantity.is_integer() or quantity != float(line.get("quantity") or 0):
                return False
        except (ValueError, TypeError, OverflowError):
            return False
        if line.get("configured") is not True:
            return False
        if not line.get("direct_assembly") and line.get("requires_preparation") is not True:
            if (line.get("resolved_type") != "instant" or line.get("requires_preparation") is not False
                    or (line.get("requires_branch_inventory") is True and
                        (line.get("inventory_available") is not True or not line.get("warehouse_ids")))):
                return False
    virtual = _workflow_assembly_pieces(workflow, order_number=_text(workflow.get("order_number")))
    if any(row.get("virtual_kind") == "operational" and row.get("assembly_status") != "ready" for row in virtual):
        return False
    return _local_assembly_coverage_complete({"lines": lines}, physical + virtual, preparation_only=True)


def _local_assembly_coverage_complete(
    decision: dict[str, Any], pieces: list[dict[str, Any]], *, preparation_only: bool = False,
) -> bool:
    """Required source units cannot disappear merely because no file exists yet."""
    lines = decision.get("lines") or []
    if not lines:
        return False
    for line in lines:
        direct = line.get("direct_assembly") is True
        if not direct and line.get("requires_preparation") is not True:
            continue
        line_id = _text(line.get("order_item_id"))
        try:
            quantity = float(line.get("quantity") or 0)
        except (TypeError, ValueError):
            return False
        if not line_id or quantity <= 0 or not quantity.is_integer():
            return False
        units = set()
        for piece in pieces:
            if _text(piece.get("order_item_id")) != line_id:
                continue
            is_direct = direct or bool(line.get("internal_units"))
            if line.get("direct_prefix"):
                idx = piece.get("unit_index")
                if type(idx) is not int or not 1 <= idx <= quantity:
                    return False
                is_direct = idx <= line["direct_prefix"]
                if is_direct != (piece.get("virtual_kind") == "direct_assembly"):
                    return False
            if (is_direct or not preparation_only) and _text(piece.get("assembly_status")) != "ready":
                continue
            covered = (
                piece.get("virtual_kind") == "direct_assembly" if is_direct else
                not piece.get("virtual_kind")
                and (_piece_has_completed_preparation_receipt(piece)
                     or (piece.get("assembly_preparation_receipt_optional") is True
                         and piece.get("assembly_status") == "ready"
                         and preparation_receipt_blocker(piece) is None))
                and not piece.get("active_hold_id")
                and _text(piece.get("supplier_dispatch_status")) in {"", "received"}
            )
            if covered:
                try:
                    unit_index = int(piece.get("unit_index") or 0)
                except (TypeError, ValueError, OverflowError):
                    raise HTTPException(409, detail={"code": "assembly_piece_identity_invalid"}) from None
                units.add(unit_index)
        if not set(range(1, int(quantity) + 1)).issubset(units):
            return False
    return True


def _source_addition_assembly_coverage_complete(
    order: Any, workflow: dict[str, Any], pieces: list[dict[str, Any]],
) -> bool:
    """Explicitly reviewed Salla additions always require physical queue work."""
    snapshots = workflow.get("items") or []
    if not snapshots or any(not row.get("order_item_id") for row in snapshots):
        return not workflow.get("source_additions_reviewed")
    states = {_text(row["order_item_id"]): row for row in snapshots}
    prefix = f"salla:{_text(workflow.get('order_number'))}:"
    required = []
    for item in getattr(order, "items", None) or []:
        identity = _text(item.order_item_id)
        state = states.get(identity)
        if identity.startswith(prefix) and state is None:
            return False
        if state and state.get("source_addition") is True:
            if state.get("review_status") != "reviewed":
                return False
            required.append({"order_item_id": identity, "quantity": item.quantity,
                             "requires_preparation": True})
    return not required or _local_assembly_coverage_complete({"lines": required}, pieces)


def _historical_reviewed_source_units_covered(
    order: Any, pieces: list[dict[str, Any]], reserved_units: set,
) -> bool:
    """Only all current order units can complete the historical reviewed path.

    A missing supplier file, direct unit, extra/stale plan unit, duplicate card,
    or incomplete custody must never produce the shipment when the first
    supplier Ready promoted a historical reviewed workflow to in_progress.
    """
    items = list(getattr(order, "items", None) or [])
    if not items or not pieces:
        return False
    expected: set[tuple[str, int]] = set()
    for item in items:
        line_id = _text(getattr(item, "order_item_id", None))
        try:
            quantity = float(getattr(item, "quantity", 0) or 0)
        except (ValueError, TypeError, OverflowError):
            return False
        if (not line_id or not quantity.is_integer()
                or quantity <= 0 or quantity > 10000):
            return False
        for unit_index in range(1, int(quantity) + 1):
            identity = (line_id, unit_index)
            if identity in expected:
                return False
            expected.add(identity)
    if expected != reserved_units:
        return False

    fulfilled: set[tuple[str, int]] = set()
    for piece in pieces:
        if _text(piece.get("assembly_status")) != "ready":
            return False
        if piece.get("virtual_kind") == "operational":
            continue  # Still required above, but has no source-unit identity.
        if piece.get("virtual_kind") == "direct_assembly":
            pass
        elif not piece.get("virtual_kind"):
            if not _verified_supplier_employee_custody(piece):
                return False
        else:
            return False
        try:
            unit_index = int(piece.get("unit_index") or 0)
        except (ValueError, TypeError, OverflowError):
            return False
        identity = (_text(piece.get("order_item_id")), unit_index)
        if unit_index <= 0 or identity in fulfilled:
            return False
        fulfilled.add(identity)
    return bool(expected) and fulfilled == expected


async def _assembly_progress(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    actor_id: str,
    actor_name: str,
    now: datetime,
    eligible_order: Any = None,
    status_only_piece: dict[str, Any] | None = None,
) -> dict[str, Any]:
    workflow = await db[WORKFLOWS].find_one(
        {"user_id": user_id, "order_number": order_number},
        {"_id": 0},
    ) or {}
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "order_number": order_number,
            "status": {"$ne": PIECE_STATUS_CANCELLED},
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0, "image_b64": 0},
    ).to_list(10001)
    pieces.extend(
        _workflow_assembly_pieces(
            workflow,
            order_number=order_number,
        )
    )
    total_count = len(pieces)
    ready_count = sum(
        1 for piece in pieces if _text(piece.get("assembly_status")) == "ready"
    )
    supplier_receipt_policy = any(
        piece.get("assembly_ready_basis") == SUPPLIER_RECEIPT_READY_POLICY for piece in pieces
    )
    current_order = eligible_order
    if status_only_piece is not None:
        # Saving a direct/operational Ready fact has only the current Salla status
        # gate. Whole-order completion retains its independent requirements;
        # an unfinished/blocked order must not roll back that Ready fact.
        defer_completion = not total_count
        if not defer_completion:
            try:
                if ready_count == total_count:
                    await enforce_stage_instructions(
                        db, user_id=user_id, order_number=order_number,
                        stage="assembly_labeling", actor_id=actor_id, order_wide=True,
                    )
                source = await db["unified_orders"].find_one({
                    "user_id": user_id, "order_number": order_number,
                }) or {}
                if supplier_receipt_policy:
                    current_units = supplier_current_units(source, workflow)
                    defer_completion = not any(
                        row.get("assembly_ready_basis") == SUPPLIER_RECEIPT_READY_POLICY
                        and supplier_ready_eligible(
                            source, workflow, row, current_order=current_order,
                            preparation_optional=row.get("assembly_preparation_receipt_optional") is True,
                            current_units=current_units,
                        ) for row in pieces
                    )
                else:
                    if canonical_status(source) != "in_progress":
                        defer_completion = True
                    else:
                        await _ensure_assembly_order_eligible(
                            db, user_id=user_id, workflow=workflow,
                            current_order=current_order, allow_reviewed_virtual=True,
                            piece=status_only_piece,
                        )
                        if workflow.get("assembly_reviewed_physical_started") is True:
                            await _assert_reviewed_physical_snapshot_current(
                                db, user_id=user_id, order_number=order_number,
                            )
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                defer_completion = True
        if defer_completion:
            changed = await db[WORKFLOWS].update_one(
                {"user_id": user_id, "order_number": order_number,
                 "revision": int(workflow.get("revision") or 0)},
                {"$set": {
                    "assembly_status": "in_progress",
                    "assembly_ready_piece_count": ready_count,
                    "assembly_piece_count": total_count,
                    "assembly_updated_at": now, "updated_at": now,
                }, "$inc": {"revision": 1}},
            )
            if not changed.matched_count:
                raise HTTPException(409, detail={"code": "assembly_piece_ready_conflict"})
            return {
                "order_number": order_number, "ready_count": ready_count,
                "total_count": total_count, "order_completed": False,
                "order_completion_status": "pending", "label_status": "pending",
                "stage": _text(workflow.get("stage")),
                "print_batch_id": _text(workflow.get("shipping_print_batch_id")) or None,
            }
    # A partially received order may assemble individual pieces, but it must
    # not create a shipment until the complete order leaves preparation.
    completed = bool(
        total_count and total_count == ready_count
        and _text(workflow.get("stage")) in {"ready_to_ship", "completed"}
    )
    if supplier_receipt_policy:
        # Received supplier work is independent of component reservations and
        # approval snapshots. Complete only the exact current product units,
        # including unfinished direct/operational work in a mixed order.
        source = await db["unified_orders"].find_one({"user_id": user_id, "order_number": order_number})
        current_order = eligible_order or await _current_assembly_order(
            db, user_id=user_id, order_number=order_number,
        )
        completed = bool(
            supplier_status(source) == "in_progress"
            and current_order is not None and _assembly_in_progress(current_order)
            and shipping_address_is_complete(getattr(current_order, "shipping", None))
            and await supplier_completion_covered_current(
                db, source, workflow, pieces, owner=user_id, number=order_number,
            )
        )
        if completed:
            await enforce_stage_instructions(
                db, user_id=user_id, order_number=order_number,
                stage="assembly_labeling", actor_id=actor_id, order_wide=True,
            )
    if (workflow.get("paid_stock_intake") and workflow.get("stage") == "in_progress"
            and not supplier_receipt_policy and total_count and ready_count == total_count):
        # Upload starts work. Only full, current assembly coverage can finish it.
        from stock_order_files import verify, units
        current_order = current_order or await _current_assembly_order(
            db, user_id=user_id, order_number=order_number)
        if (current_order and workflow.get("salla_status_sync_state") == "sent"
                and (workflow.get("stock_file") or {}).get("units") == units(workflow)
                and _local_preparation_coverage_complete(current_order, workflow, [])
                and set(workflow["fulfillment_decision"]["operational_assembly_item_ids"]) == {
                    row["operational_item_id"] for row in workflow.get("operational_items") or []}):
            await verify(db, workflow, current_order, assembled=True)
            await _ensure_assembly_order_eligible(db, user_id=user_id, workflow=workflow,
                current_order=current_order, allow_reviewed_virtual=True, piece=status_only_piece)
            await enforce_stage_instructions(db, user_id=user_id, order_number=order_number,
                stage="assembly_labeling", actor_id=actor_id, order_wide=True)
            completed = True
    historical_reviewed_completion = False
    if (not supplier_receipt_policy and not completed and total_count and total_count == ready_count
            and workflow.get("completion_mode") is None
            and workflow.get("assembly_reviewed_physical_started") is True
            and _text(workflow.get("stage")) == "in_progress"):
        # The initial physical Ready moved this historical workflow out of
        # reviewed. Require complete current-source coverage before shipping;
        # a partial assignment must not look like a complete order.
        plan, evidence, reserved_units = await _historical_assembly_context(
            db, user_id=user_id, workflow=workflow,
        )
        if plan and plan.get("state") == "accepted" and evidence and evidence.ready_in_progress:
            from stock_component_consumption_service import UNITS
            material_units = await db[UNITS].find({
                "user_id": user_id, "plan_id": plan["_id"],
            }, {"_id": 0, "state": 1}).to_list(None)
            # A released or unconsumed current unit cannot be shipped, even if
            # an older Ready event already exists on the piece card.
            fully_consumed = bool(material_units) and all(
                unit.get("state") == "consumed" for unit in material_units
            )
            current_source = eligible_order or await _current_assembly_order(
                db, user_id=user_id, order_number=order_number,
            )
            if (fully_consumed and current_source is not None
                    and _assembly_in_progress(current_source)
                    and shipping_address_is_complete(getattr(current_source, "shipping", None))
                    and _historical_reviewed_source_units_covered(current_source, pieces, reserved_units)
                    and _source_addition_assembly_coverage_complete(current_source, workflow, pieces)):
                from fulfillment_v2_routes import assert_component_execution
                await assert_component_execution(
                    db, user_id=user_id, order_number=order_number, plan=plan,
                )
                await _assert_reviewed_physical_snapshot_current(
                    db, user_id=user_id, order_number=order_number,
                )
                await enforce_stage_instructions(
                    db, user_id=user_id, order_number=order_number,
                    stage="assembly_labeling", actor_id=actor_id, order_wide=True,
                )
                completed = True
                historical_reviewed_completion = True
    local_decision = None
    expanded_review = workflow.get("source_additions_reviewed") is True
    if not supplier_receipt_policy and (workflow.get("completion_mode") is not None or expanded_review):
        # Reuse the eligible order read in this same owner transaction. Piece
        # writes do not change its source; component consumption remains guarded.
        if current_order is None:
            current_order = await _current_assembly_order(
                db, user_id=user_id, order_number=order_number,
            )
            await _ensure_assembly_order_eligible(
                db, user_id=user_id, workflow=workflow, current_order=current_order,
            )
        # Direct/operational work may finish after supplier receipt. Promote
        # preparation only after the same full-unit coverage succeeds.
        physical = [row for row in pieces if not row.get("virtual_kind")]
        if (physical and workflow.get("stage") == "in_progress"
                and shipping_address_is_complete(getattr(current_order, "shipping", None))
                and _local_preparation_coverage_complete(current_order, workflow, physical)
                and _source_addition_assembly_coverage_complete(current_order, workflow, pieces)):
            await db[WORKFLOWS].update_one({"user_id": user_id, "order_number": order_number,
                                          "stage": "in_progress"}, {"$set": {
                "stage": "ready_to_ship", "ready_to_ship_at": now,
                "ready_to_ship_source": "local_preparation",
            }})
            workflow["stage"] = "ready_to_ship"
            completed = bool(total_count and total_count == ready_count)
        if total_count and total_count == ready_count and workflow.get("stage") != "completed":
            # An unallocated supplier line must not disappear from the work
            # required merely because only direct assembly pieces exist yet.
            frozen = workflow.get("fulfillment_decision") or {}
            if workflow.get("stock_route") and any(l.get("bundle_picks") for l in frozen.get("lines", [])):
                from stock_order_files import verify, units
                if (workflow.get("stock_file") or {}).get("units") != units(workflow):
                    raise HTTPException(409, detail={"code":"stock_file_not_confirmed"})
                await verify(db, workflow, current_order, assembled=True)
                # Rebuilding the parent here would release its approved child holds.
                local_decision = frozen
            else:
                local_decision = await build_order_fulfillment_decision(
                    db, user_id=user_id, order=current_order,
                    review_items=list(workflow.get("items") or []),
                    operational_items=list(workflow.get("operational_items") or []),
                )
            expanded_preparation_complete = expanded_review and _local_preparation_coverage_complete(
                current_order, {**workflow, "fulfillment_decision": local_decision}, physical,
            )
            completed = bool(
                shipping_address_is_complete(getattr(current_order, "shipping", None))
                and _local_assembly_coverage_complete(local_decision, pieces)
                and _source_addition_assembly_coverage_complete(current_order, workflow, pieces)
                and (not expanded_review or expanded_preparation_complete)
                and (completed or local_decision.get("ready_to_ship") is True
                     or expanded_preparation_complete)
            )
            if completed:
                # A ready-piece retry can now finish local preparation after
                # address correction. Recheck instructions for the whole
                # order, including instructions added to other ready pieces.
                await enforce_stage_instructions(
                    db, user_id=user_id, order_number=order_number,
                    stage="assembly_labeling", actor_id=actor_id, order_wide=True,
                )
    if completed and not supplier_receipt_policy:
        if current_order is None:
            current_order = await _current_assembly_order(db, user_id=user_id, order_number=order_number)
        if current_order is not None:
            completed = _source_addition_assembly_coverage_complete(current_order, workflow, pieces)
    batch_id = _text(
        workflow.get("shipping_print_batch_id")
    )
    workflow_patch: dict[str, Any] = {
        "assembly_status": "completed" if completed else "in_progress",
        "assembly_ready_piece_count": ready_count,
        "assembly_piece_count": total_count,
        "assembly_updated_at": now,
        "updated_at": now,
    }
    if historical_reviewed_completion:
        workflow_patch.update({
            "ready_to_ship_at": now,
            "ready_to_ship_source": "historical_reviewed_assembly",
        })
    if supplier_receipt_policy and completed:
        workflow_patch.update({
            "assembly_completion_basis": SUPPLIER_RECEIPT_READY_POLICY,
            "ready_to_ship_at": now,
            "ready_to_ship_source": "supplier_receipt_assembly",
        })
    if local_decision is not None:
        workflow_patch["fulfillment_decision"] = local_decision
        if completed and workflow.get("stage") == "in_progress":
            workflow_patch.update({"ready_to_ship_at": now, "ready_to_ship_source": "local_assembly"})
    if completed:
        # One completed order gets one deterministic shipment file. Never
        # reuse a legacy multi-order claim batch because the button says
        # "طباعة الشحنة" for this exact order.
        batch_id = batch_id or _assembly_batch_id(user_id, order_number)
        warehouse_ids = sorted({
            _text(value)
            for value in (
                (local_decision or workflow.get("fulfillment_decision") or {}).get(
                    "warehouse_ids"
                )
                or []
            )
            if _text(value)
        })
        await db[SHIPPING_BATCHES].update_one(
            {"id": batch_id, "user_id": user_id},
            {"$setOnInsert": {
                "id": batch_id,
                "user_id": user_id,
                "status": "claimed",
                "source": "assembly_completion",
                "order_numbers": [order_number],
                "warehouse_ids": warehouse_ids,
                "warehouse_resolution_sources": [
                    "inventory_location" if warehouse_ids
                    else "preparation_receipt"
                ],
                "claimed_by": actor_id,
                "claimed_by_name": actor_name,
                "claimed_at": now,
                "print_count": 0,
                "created_at": now,
                "updated_at": now,
            }},
            upsert=True,
        )
        workflow_patch.update({
            "stage": "completed",
            "completed_at": now,
            "completed_by": actor_id,
            "completed_by_name": actor_name,
            "assembly_completed_at": now,
            "assembly_completed_by": actor_id,
            "assembly_completed_by_name": actor_name,
            "shipping_print_batch_id": batch_id,
            "claim_batch_id": batch_id,
            "claimed_by": actor_id,
            "claimed_by_name": actor_name,
            "claimed_at": workflow.get("claimed_at") or now,
        })
    if completed and "assembly_delivery" not in workflow:
        from assembly_completion_delivery import pending_operation, source_fingerprint, workflow_fingerprint
        workflow_patch["assembly_delivery"] = pending_operation(actor_id, actor_name)
        source = await db["unified_orders"].find_one({"user_id": user_id, "order_number": order_number})
        if supplier_receipt_policy:
            workflow_patch["assembly_delivery"]["ready_basis"] = SUPPLIER_RECEIPT_READY_POLICY
        workflow_patch["assembly_delivery"].update(
            workflow_revision=int(workflow.get("revision") or 0) + 1,
            source_fingerprint=source_fingerprint(source, supplier_receipt=supplier_receipt_policy),
            workflow_fingerprint=workflow_fingerprint({**workflow, **workflow_patch}))
        if workflow.get("assembly_status") == "completed":
            workflow_patch["assembly_delivery"].update(
                status_attempted=True, awb_attempted=True, legacy_readback_only=True)
    elif completed and workflow.get("assembly_delivery"):
        # A local idempotent read/reconciliation must not reset effect markers.
        workflow_patch["assembly_delivery"] = {
            **workflow["assembly_delivery"],
            "workflow_revision": int(workflow.get("revision") or 0) + 1,
        }
        if supplier_receipt_policy:
            # Explicit Ready retry revalidates all current work. Preserve every
            # provider-attempt marker while binding its current receipt basis.
            from assembly_completion_delivery import source_fingerprint, workflow_fingerprint
            source = await db["unified_orders"].find_one({"user_id": user_id, "order_number": order_number})
            workflow_patch["assembly_delivery"].update(
                ready_basis=SUPPLIER_RECEIPT_READY_POLICY,
                source_fingerprint=source_fingerprint(source, supplier_receipt=True),
                workflow_fingerprint=workflow_fingerprint({**workflow, **workflow_patch}),
            )
    await db[WORKFLOWS].update_one(
        {
            "user_id": user_id,
            "order_number": order_number,
            "$or": [
                {"stage": {"$in": ["ready_to_ship", "completed"]}},
                {"stage": "in_progress"},
            ],
        },
        {"$set": workflow_patch, "$inc": {"revision": 1}},
    )
    from assembly_completion_delivery import public_status
    delivery_status = public_status({**workflow, **workflow_patch})
    return {
        "order_number": order_number,
        "ready_count": ready_count,
        "total_count": total_count,
        "order_completed": completed,
        "order_completion_status": delivery_status["order_completion_status"],
        "label_status": delivery_status["label_status"],
        "stage": "completed" if completed else _text(workflow.get("stage")),
        "print_batch_id": batch_id or None,
    }


async def _current_assembly_order(
    db: Any,
    *,
    user_id: str,
    order_number: str,
) -> Any | None:
    # Legacy focused unit tests use a tiny dict-backed fake DB that predates
    # Order Engine. Keep those contracts observational instead of requiring a
    # second unrelated collection. Real Motor databases expose unified_orders.
    if isinstance(db, dict) or not hasattr(db, "unified_orders"):
        return None
    repository = MongoOrderRepository(db)
    try:
        return await get_order(
            repository,
            user_id=user_id,
            order_number=order_number,
        )
    except OrderNotFoundError:
        return None


async def _assembly_search(
    db: Any,
    *,
    user_id: str,
    query: str,
    actor_id: str = "",
) -> dict[str, Any]:
    matched_piece_id = parse_preparation_piece_barcode(query) or ""
    order_number = ""
    if matched_piece_id:
        matched_piece = await db[PIECES].find_one(
            {"user_id": user_id, "piece_id": matched_piece_id},
            {"_id": 0, "order_number": 1},
        )
        if not matched_piece:
            stock = await db[WORKFLOWS].find_one({"user_id": user_id,
                "stock_file.units.piece_id": matched_piece_id}, {"order_number": 1, "stock_file.units": 1})
            if stock:
                matched_piece = stock
                matched_piece_id = next(u["direct_piece_id"] for u in stock["stock_file"]["units"]
                                        if u["piece_id"] == matched_piece_id)
        if not matched_piece:
            raise HTTPException(
                status_code=404,
                detail={"code": "assembly_piece_not_found"},
            )
        order_number = _text(matched_piece.get("order_number"))
    else:
        order_number = _preparation_receipt_order_number(query)
    if not order_number:
        raise HTTPException(
            status_code=422,
            detail={"code": "assembly_search_required"},
        )
    workflow = await db[WORKFLOWS].find_one(
        {"user_id": user_id, "order_number": order_number},
        {"_id": 0},
    )
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "order_number": order_number,
            "status": {"$ne": PIECE_STATUS_CANCELLED},
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {"_id": 0, "image_b64": 0},
    ).to_list(1000)
    # Searching is observational: piece custody, even at the supplier, must
    # remain visible. The write endpoint still enforces each piece's receipt.
    workflow = workflow or {}
    pieces.extend(
        _workflow_assembly_pieces(
            workflow,
            order_number=order_number,
        )
    )
    if not pieces:
        raise HTTPException(
            status_code=404,
            detail={"code": "assembly_order_products_not_found"},
        )
    current_order = await _current_assembly_order(
        db,
        user_id=user_id,
        order_number=order_number,
    )
    source_specs_by_item = _assembly_source_specs_by_item(current_order)
    rows = [
        _assembly_piece_public(
            _merge_assembly_piece_customer_specs(
                piece,
                source_specs_by_item.get(_text(piece.get("order_item_id")), []),
            ),
            matched_piece_id=matched_piece_id,
        )
        for piece in pieces
    ]
    local_contract = workflow.get("completion_mode") == LOCAL_COMPLETION_MODE
    proven = await load_local_review_workflows(
        db, user_id=user_id, order_numbers=[order_number], workflows=[workflow],
    ) if local_contract else {}
    from assembly_option_change_notice import assembly_option_notices
    rows = await assembly_option_notices(
        db, user_id=user_id, workflow=workflow, order=current_order, rows=rows,
        current_specs_by_item=source_specs_by_item)
    plan, evidence, units = await _historical_assembly_context(db, user_id=user_id, workflow=workflow)
    component_blocker = None
    reviewed_physical_component_blocker = None
    if plan:
        from fulfillment_v2_routes import assert_component_execution
        try:
            await assert_component_execution(db, user_id=user_id, order_number=order_number, plan=plan)
        except HTTPException as exc:
            component_blocker = (exc.detail or {}).get("code", "component_execution_blocked")
        if (not component_blocker and workflow.get("stage") == "reviewed"
                and any(_reviewed_received_physical_piece(row) for row in pieces)):
            try:
                await _assert_reviewed_physical_snapshot_current(
                    db, user_id=user_id, order_number=order_number,
                )
            except HTTPException as exc:
                # This extra fence applies only to the new physical exception;
                # retain the existing direct/operational search and write gates.
                reviewed_physical_component_blocker = (exc.detail or {}).get(
                    "code", "component_execution_blocked",
                )
    status_allowed = (
        evidence is not None and evidence.ready_in_progress is True
        and (current_order is None or _assembly_in_progress(current_order))
    ) if plan else _assembly_in_progress(current_order)
    source = await db["unified_orders"].find_one({
        "user_id": user_id, "order_number": order_number,
    }) or {}
    supplier_units = supplier_current_units(source, workflow)
    canonical = canonical_status(source)
    snapshot = source.get("g47_salla_snapshot") or {}
    # Explain a source hold only when the remaining canonical status evidence
    # is independently in progress. Received supplier work uses its own receipt
    # policy below; other paths retain the canonical component/source fences.
    source_reconciliation_pending = bool(
        status_allowed
        and (snapshot.get("component_pending") or snapshot.get("requires_authoritative_refresh"))
        and canonical_status({**source, "g47_salla_snapshot": {
            **snapshot, "component_pending": False, "requires_authoritative_refresh": False,
        }}) == "in_progress"
    )
    status_allowed = status_allowed and canonical == "in_progress"
    preparation_shortcut_enabled = await is_optional(db, user_id, FIELD_PREPARATION)
    # A reviewed physical piece is exceptional: it may start only if the
    # current component/source reservation is still executable. Search must
    # agree with the Ready transaction, without modifying any state.
    if (local_contract and workflow.get("stage") == "reviewed"
            and any(_reviewed_received_physical_piece(piece) for piece in pieces)):
        from stock_component_consumption_service import PLANS
        from fulfillment_v2_routes import assert_component_execution
        try:
            current_plan = await db[PLANS].find_one({
                "user_id": user_id, "order_id": order_number,
            })
            if current_plan:
                if current_plan.get("state") == "cancelled":
                    raise HTTPException(409, detail={"code": "component_execution_blocked"})
                await assert_component_execution(
                    db, user_id=user_id, order_number=order_number, plan=current_plan,
                )
            else:
                # Search is observational. Execution's legacy cohort check
                # would write a marker; refuse absent reservations instead.
                reviewed_physical_component_blocker = "component_reservation_missing"
            if not reviewed_physical_component_blocker:
                await _assert_reviewed_physical_snapshot_current(
                    db, user_id=user_id, order_number=order_number,
                )
        except HTTPException as exc:
            detail = exc.detail
            reviewed_physical_component_blocker = (
                detail.get("code", "component_execution_blocked")
                if isinstance(detail, dict) else "component_execution_blocked"
            )
    for row, piece in zip(rows, pieces):
        virtual = bool(row["is_direct_assembly"] or row["is_operational_item"])
        if virtual:
            row["can_mark_ready"] = _status_only_assembly_in_progress(source, current_order)
            row["assembly_blocker_code"] = (
                None if row["can_mark_ready"] else "assembly_salla_in_progress_required"
            )
            if workflow.get("stock_route") and (not workflow.get("stock_file")
                    or workflow.get("salla_status_sync_state") != "sent"):
                row.update(can_mark_ready=False, assembly_blocker_code="stock_file_not_confirmed")
            row["can_receive_from_preparation"] = False
            row["preparation_employee_name_for_receipt"] = None
            continue
        supplier_receipt_eligible = not virtual and supplier_ready_eligible(
            source, workflow, piece, preparation_optional=preparation_shortcut_enabled,
            current_order=current_order, current_units=supplier_units,
        )
        received_physical = (
            workflow.get("stage") == "reviewed"
            and not virtual and _reviewed_received_physical_piece(piece)
        )
        row_eligible = (
            historical_assembly_allowed(
                evidence, workflow, virtual=virtual, current_order=current_order,
                received_physical=received_physical,
            )
            and _historical_piece_matches(piece, user_id=user_id, number=order_number, units=units)
            and not component_blocker
        ) if plan else assembly_execution_allowed(
            current_order, workflow, approved_workflow=proven.get(order_number),
            virtual=virtual, received_physical=received_physical,
        )
        source_hold_for_row = row_eligible and source_reconciliation_pending
        row_eligible = (
            row_eligible and status_allowed
            and not (received_physical and reviewed_physical_component_blocker)
        )
        if supplier_receipt_eligible:
            row_eligible = True
            source_hold_for_row = False
        receipt_evidence_blocker = supplier_receipt_blocker(
            piece, preparation_optional=preparation_shortcut_enabled,
        ) or supplier_current_piece_blocker(source, workflow, piece, current_units=supplier_units)
        if receipt_evidence_blocker:
            row_eligible = False
            source_hold_for_row = False
        # Optional receipt removes only the employee custody prerequisite. It
        # does not manufacture a receipt or bypass supplier/service/hold checks.
        row["preparation_receipt_optional"] = preparation_shortcut_enabled
        optional_piece_ready = (preparation_shortcut_enabled and not virtual
                                and assembly_direct_preparation_receipt_eligible(piece))
        optional_ready = row_eligible and optional_piece_ready
        row["can_receive_from_preparation"] = False
        row["preparation_employee_name_for_receipt"] = None
        if optional_ready:
            row["can_mark_ready"] = True
            row["assembly_blocker_code"] = None
        if not row_eligible:
            row["can_mark_ready"] = False
            source_hold_blocker = None
            if source_hold_for_row:
                # Keep outstanding supplier/employee custody or a stopped piece
                # visible. Optional employee receipt alone is not an obstacle.
                source_hold_blocker = row["assembly_blocker_code"]
                if (not source_hold_blocker or optional_piece_ready
                        or source_hold_blocker == "assembly_piece_already_ready"):
                    source_hold_blocker = "assembly_source_reconciliation_pending"
            row["assembly_blocker_code"] = (
                receipt_evidence_blocker
                or component_blocker
                or (reviewed_physical_component_blocker if received_physical else None)
                or source_hold_blocker
                or "assembly_order_not_ready"
            )
            if row["assembly_blocker_code"] == "assembly_source_reconciliation_pending":
                row["assembly_blocker_message"] = (
                    "بانتظار تحديث بيانات الطلب من سلة ومطابقتها مع النسخة المعتمدة"
                    if snapshot.get("requires_authoritative_refresh")
                    else "بانتظار مطابقة بيانات الطلب مع النسخة المعتمدة"
                )
        elif row["assembly_ready"] and (
            ((local_contract or workflow.get("source_additions_reviewed") is True)
             and workflow.get("stage") in {"in_progress", "ready_to_ship"})
            or (supplier_receipt_eligible
                and workflow.get("stage") in {"reviewed", "in_progress", "ready_to_ship"})
        ):
            # An interrupted stage or address correction may need an explicit
            # retry. Save revalidates the applicable receipt/component policy.
            row["can_mark_ready"] = True
            row["assembly_blocker_code"] = None
    actionable = [row for row in rows if not (row["is_operational_item"] or row["is_direct_assembly"])
                  and (row["can_mark_ready"] or row["can_receive_from_preparation"])]
    if actor_id and actionable:
        # Each eligible piece previously repeated this identical order-stage read.
        # Scope/actor filtering remains per piece; save performs its own fresh read.
        instructions = await active_stage_instructions(
            db, user_id=user_id, order_number=order_number,
            stage="assembly_labeling", order_wide=True,
        )
        for row in actionable:
            try:
                row["instructions"] = enforce_instruction_rows(
                    instructions,
                    piece_id=_text(row.get("piece_id")), order_item_id=_text(row.get("order_item_id")),
                    stage="assembly_labeling", actor_id=actor_id,
                )
            except HTTPException as exc:
                row["can_mark_ready"] = False
                row["can_receive_from_preparation"] = False
                row["preparation_employee_name_for_receipt"] = None
                row["assembly_blocker_code"] = (exc.detail or {}).get("code")
                row["instructions"] = (exc.detail or {}).get("instructions") or []
    from assembly_pending_stage import assembly_pending_stage
    display_salla_in_progress = _status_only_assembly_in_progress(source, current_order)
    for row, piece in zip(rows, pieces):
        row["assembly_pending_stage"] = assembly_pending_stage(
            piece, row=row, source=source, workflow=workflow, current_units=supplier_units,
            preparation_optional=preparation_shortcut_enabled,
            salla_in_progress=display_salla_in_progress,
        )
    rows.sort(key=lambda row: (
        0 if row["search_match"] else 1,
        0 if not row["assembly_ready"] else 1,
        int(row.get("unit_index") or 0),
        _text(row.get("piece_id")),
    ))
    ready_count = sum(1 for row in rows if row["assembly_ready"])
    completed = bool(
        rows and ready_count == len(rows)
        and _text(workflow.get("stage")) in {
            "ready_to_ship", "completed", "delivering", "delivered",
        }
    )
    carrier_label = {
        "ready": bool(workflow.get("carrier_label_ready")),
        "label_url": workflow.get("carrier_label_url"),
        "label_type": workflow.get("carrier_label_type"),
        "courier_name": workflow.get("carrier_name"),
        "tracking_number": workflow.get("carrier_tracking_number"),
        "message": workflow.get("carrier_label_message"),
        "print_confirmed": bool(
            workflow.get("carrier_label_print_confirmed")
        ),
        "print_confirmed_at": workflow.get(
            "carrier_label_print_confirmed_at"
        ),
        "print_confirmed_by_name": workflow.get(
            "carrier_label_print_confirmed_by_name"
        ),
        "shipment_state": (
            workflow.get("store_courier_assignment_state")
            or workflow.get("carrier_handoff_state")
        ),
        "handoff_employee_name": workflow.get(
            "carrier_handoff_employee_name"
        ),
        "store_courier_assignee_name": workflow.get(
            "store_courier_assignee_name"
        ),
        "print_data": workflow.get("carrier_label_print_data"),
    }
    from assembly_completion_delivery import public_status
    if (canonical is None and workflow.get("assembly_completion_basis") == SUPPLIER_RECEIPT_READY_POLICY
            and await completed_supplier_policy(db, user_id, order_number, workflow=workflow, source=source)):
        canonical = supplier_status(source)
    delivery_status = public_status(workflow, canonical=canonical)
    carrier_label["ready"] = carrier_label["ready"] and delivery_status["ready"]
    carrier_label["order_status_completed"] = delivery_status["order_status_completed"]
    history_only = bool(
        workflow.get("carrier_label_print_confirmed")
        or _text(workflow.get("stage")) in {"delivering", "delivered"}
    )
    order = current_order
    admin_url = await _salla_admin_url(db, user_id, order_number)
    return {
        "salla_admin_url": admin_url,
        "order_number": order_number,
        "order_created_at": order.created_at if order else None,
        "shipping_company": (
            order.shipping.company if order else None
        ) or _text(workflow.get("carrier_name")) or None,
        "order_status": order.status if order else None,
        "order_status_native": order.status_native if order else None,
        "stage": _text(workflow.get("stage")),
        "history_only": history_only,
        "assembly_completion_confirmed": workflow.get("assembly_status") == "completed",
        "order_completion_status": delivery_status["order_completion_status"],
        "label_status": delivery_status["label_status"],
        "matched_piece_id": matched_piece_id or None,
        "print_batch_id": _text(
            workflow.get("shipping_print_batch_id")
            or workflow.get("claim_batch_id")
        ) or None,
        "carrier_label": carrier_label,
        "pieces": rows,
        "summary": {
            "total": len(rows),
            "ready": ready_count,
            "remaining": len(rows) - ready_count,
            "all_ready": completed,
        },
    }


@read_diagnostics.sampled("assembly_board")
async def _assembly_order_board(
    db: Any,
    *,
    user_id: str,
    state: Literal["in_progress", "completed", "direct_preparation", "supplier_received"],
    limit: int,
    offset: int,
    query: str = "",
    initialize: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Return only orders that actually entered Mezan/Amasi preparation.

    Legacy board membership follows the current canonical Salla status.
    Completed local review contracts follow their Mezan stage while current
    order safety constraints still apply.
    """
    if state not in {"in_progress", "completed", "direct_preparation", "supplier_received"}:
        raise HTTPException(
            status_code=422,
            detail={"code": "assembly_board_state_invalid"},
        )
    read_diagnostics.set_mode(state)
    board_state = "completed" if state == "completed" else "in_progress"
    normalized_query = _text(query).removeprefix("#").strip()

    with read_diagnostics.phase("piece_distinct"):
        physical_order_numbers = {
            _text(value)
            for value in await db[PIECES].distinct(
                "order_number",
                {
                    "user_id": user_id,
                    "$or": [
                        {"experiment_archived_at": {"$exists": False}},
                        {"experiment_archived_at": None},
                    ],
                },
            )
            if _text(value)
        }

    evidence_or: list[dict[str, Any]] = [
        {"preparation_batch_ids.0": {"$exists": True}},
        {"preparation_assignments.0": {"$exists": True}},
        {"preparation_piece_count": {"$gt": 0}},
        {"ready_to_ship_source": "preparation_receipt"},
        {"items.preparation_route": "direct_assembly"},
        {"items.option_plan.direct_prefix": {"$gt": 0}},
        {"items.option_plan.route": "internal_preparation"},
        {"operational_items.0": {"$exists": True}},
    ]
    if physical_order_numbers:
        evidence_or.insert(
            0,
            {"order_number": {"$in": sorted(physical_order_numbers)}},
        )

    with read_diagnostics.phase("workflow_read"):
        workflows = await db[WORKFLOWS].find(
            {"user_id": user_id, "$or": evidence_or},
            {"_id": 0},
        ).sort("updated_at", 1).limit(5000).to_list(5000)
    read_diagnostics.count("workflows_acquired", len(workflows))
    workflows = [row for row in workflows
                 if is_known_review_mode(row.get("completion_mode"))
                 and _text(row.get("order_number"))
                 and (not normalized_query or normalized_query in _text(row.get("order_number")))]
    read_diagnostics.count("workflows_filtered", len(workflows))

    order_numbers = sorted({
        _text(row.get("order_number"))
        for row in workflows
        if _text(row.get("order_number"))
    })
    with read_diagnostics.phase("local_proofs"):
        local_workflows = await load_local_review_workflows(
            db, user_id=user_id, order_numbers=order_numbers, workflows=workflows,
        )
    with read_diagnostics.phase("piece_read"):
        physical_rows = (
            await db[PIECES].find(
                {
                    "user_id": user_id,
                    "order_number": {"$in": order_numbers},
                    "status": {"$ne": PIECE_STATUS_CANCELLED},
                    "$or": [
                        {"experiment_archived_at": {"$exists": False}},
                        {"experiment_archived_at": None},
                    ],
                },
                {
                    "_id": 0,
                    "order_number": 1,
                    "piece_id": 1,
                    "assembly_status": 1,
                    "order_item_id": 1,
                    "supplier_dispatch_status": 1,
                    "received_at": 1,
                },
            ).to_list(50000)
            if order_numbers
            else []
        )
    read_diagnostics.count("physical_rows", len(physical_rows))
    physical_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for piece in physical_rows:
        physical_by_order[_text(piece.get("order_number"))].append(piece)

    repository = MongoAssemblyBoardRepository(db)
    rows: list[dict[str, Any]] = []
    virtual_pieces_for = _workflow_assembly_pieces
    if read_diagnostics.current() is not None:
        def virtual_pieces_for(workflow, *, order_number):
            with read_diagnostics.phase("virtual_pieces", cpu=True):
                result = _workflow_assembly_pieces(workflow, order_number=order_number)
            # Counts actual expansions, including the existing local precheck.
            read_diagnostics.count("virtual_pieces", len(result))
            return result
    # Keep only one bounded DTO batch in memory and yield between batches.
    async for workflow, order in _workflow_orders(
        repository, user_id=user_id, workflows=workflows,
    ):
        order_number = _text(workflow.get("order_number"))

        if workflow.get("completion_mode") == LOCAL_COMPLETION_MODE:
            local_stages = {"in_progress", "ready_to_ship"} if board_state == "in_progress" else {"completed"}
            if board_state == "in_progress" and virtual_pieces_for(workflow, order_number=order_number):
                local_stages.add("reviewed")
            received_supplier_work = any(
                piece.get("supplier_dispatch_status") == "received" and piece.get("received_at")
                for piece in physical_by_order.get(order_number, [])
            )
            if board_state == "in_progress" and received_supplier_work and _assembly_in_progress(order):
                local_stages.add("reviewed")
            receipt_board = (
                (received_supplier_work and _assembly_in_progress(order))
                or workflow.get("assembly_completion_basis") == SUPPLIER_RECEIPT_READY_POLICY
            )
            if not local_review_stage_eligible(
                order, workflow if receipt_board else local_workflows.get(order_number), local_stages,
            ):
                continue
        elif _text(order.status).casefold() != board_state:
            continue

        pieces = list(physical_by_order.get(order_number) or [])
        pieces.extend(
            virtual_pieces_for(
                workflow,
                order_number=order_number,
            )
        )
        if not pieces:
            # Salla-only orders never enter this board.
            continue

        total_count = len(pieces)
        ready_count = sum(
            1
            for piece in pieces
            if _text(piece.get("assembly_status")) == "ready"
        )
        rows.append({
            "queue_group": assembly_queue_group(workflow, physical_by_order.get(order_number) or []),
            "order_number": order.order_number,
            "order_created_at": order.created_at,
            "status_at": (
                order.completed_at
                if board_state == "completed"
                else order.engine_updated_at
            ) or order.created_at,
            "shipping_company": (
                order.shipping.company
                or _text(workflow.get("carrier_name"))
                or None
            ),
            "total_count": total_count,
            "ready_count": ready_count,
            "remaining_count": max(0, total_count - ready_count),
            "order_status": order.status,
            "order_status_native": order.status_native,
            "workflow_stage": _text(workflow.get("stage")) or None,
            "assembly_status": _text(workflow.get("assembly_status")) or None,
            "mezan_preparation": True,
        })

    with read_diagnostics.phase("sort_group", cpu=True):
        if board_state == "in_progress":
            rows.sort(
                key=lambda row: (
                    row["order_created_at"],
                    _text(row.get("order_number")),
                )
            )
        else:
            rows.sort(
                key=lambda row: (
                    row["status_at"],
                    _text(row.get("order_number")),
                ),
                reverse=True,
            )

        group_counts = {key: sum(row["queue_group"] == key for row in rows)
                        for key in ("direct_preparation", "supplier_received")}
        if state in group_counts:
            rows = [row for row in rows if row["queue_group"] == state]
        total = len(rows)
        items = rows[offset:offset + limit]
    read_diagnostics.count("result_rows", len(items))
    return {
        "state": state,
        "group_counts": group_counts,
        "items": items,
        "total": total,
        "offset": offset,
        "limit": limit,
        "poll_seconds": 15,
        "source": "mezan_preparation_current_salla_status",
    }


async def _mark_virtual_assembly_piece_ready(
    db: Any,
    *,
    user_id: str,
    piece_id: str,
    client_request_id: str,
    actor_id: str,
    actor_name: str,
) -> dict[str, Any] | None:
    workflow = await db[WORKFLOWS].find_one(
        {
            "user_id": user_id,
            "$or": [
                {"operational_items.operational_item_id": piece_id},
                {"items.direct_assembly_piece_ids": piece_id},
            ],
        },
        {"_id": 0},
    )
    if not workflow:
        return None
    order_number = _text(workflow.get("order_number"))
    current_order = await _current_assembly_order(
        db,
        user_id=user_id,
        order_number=order_number,
    )
    if workflow.get("stock_route") and (not workflow.get("stock_file")
            or workflow.get("salla_status_sync_state") != "sent"):
        raise HTTPException(409, detail={"code": "stock_file_not_confirmed"})
    virtual_pieces = _workflow_assembly_pieces(
        workflow,
        order_number=order_number,
    )
    piece = next(
        (
            row for row in virtual_pieces
            if _text(row.get("piece_id")).lower() == piece_id
        ),
        None,
    )
    if piece is None:
        return None
    operational = _text(piece.get("virtual_kind")) == "operational"
    source = await db["unified_orders"].find_one({"user_id": user_id, "order_number": order_number})
    if not _status_only_assembly_in_progress(source, current_order):
        raise HTTPException(409, detail={"code": "assembly_salla_in_progress_required"})
    local_contract = workflow.get("completion_mode") == LOCAL_COMPLETION_MODE
    now = _now()
    if _text(piece.get("assembly_status")) == "ready":
        if not operational:
            await _consume_direct_assembly_components(
                db, user_id=user_id, piece=piece, actor_id=actor_id,
            )
        if local_contract and workflow.get("stage") == "reviewed":
            changed = await db[WORKFLOWS].update_one(
                {"user_id": user_id, "order_number": order_number,
                 "revision": int(workflow.get("revision") or 0), "stage": "reviewed"},
                {"$set": {"stage": "in_progress", "in_progress_at": now,
                          "updated_at": now, "updated_by": actor_id}, "$inc": {"revision": 1}},
            )
            if not changed.matched_count:
                raise HTTPException(409, detail={"code": "assembly_piece_ready_conflict"})
        progress = await _assembly_progress(
            db,
            user_id=user_id,
            order_number=order_number,
            actor_id=actor_id,
            actor_name=actor_name,
            now=now,
            eligible_order=current_order,
            status_only_piece=piece,
        )
        return {
            "ok": True,
            "idempotent": True,
            "piece": _assembly_piece_public(piece),
            "progress": progress,
        }

    operational_items = [
        dict(row) for row in (workflow.get("operational_items") or [])
    ]
    items = [dict(row) for row in (workflow.get("items") or [])]
    if _text(piece.get("virtual_kind")) == "operational":
        target = next(
            (
                row for row in operational_items
                if _text(row.get("operational_item_id")).lower() == piece_id
            ),
            None,
        )
        if target is None:
            return None
        target.update({
            "preparation_status": "ready",
            "assembly_status": "ready",
            "assembly_ready_at": now,
            "assembly_ready_by": actor_id,
            "assembly_ready_by_name": actor_name,
            "assembly_client_request_id": client_request_id,
            "updated_at": now,
            "updated_by": actor_id,
        })
    else:
        target = next(
            (
                row for row in items
                if piece_id in {
                    _text(value).lower()
                    for value in (
                        row.get("direct_assembly_piece_ids") or []
                    )
                }
            ),
            None,
        )
        if target is None:
            return None
        ready_piece_ids = list(dict.fromkeys([
            *[
                _text(value).lower()
                for value in (target.get("assembly_ready_piece_ids") or [])
                if _text(value)
            ],
            piece_id,
        ]))
        metadata = dict(target.get("assembly_ready_metadata") or {})
        metadata[piece_id] = {
            "ready_at": now,
            "ready_by": actor_id,
            "ready_by_name": actor_name,
            "client_request_id": client_request_id,
        }
        target.update({
            "assembly_ready_piece_ids": ready_piece_ids,
            "assembly_ready_metadata": metadata,
            "assembly_status": (
                "ready"
                if len(ready_piece_ids)
                >= max(1, int(target.get("quantity") or 1))
                else "partial"
            ),
            "updated_at": now,
            "updated_by": actor_id,
        })

    component_consumption = None
    if not operational:
        component_consumption = await _consume_direct_assembly_components(
            db, user_id=user_id, piece=piece, actor_id=actor_id,
        )
    revision = int(workflow.get("revision") or 0)
    assembly_patch = {
        "operational_items": operational_items, "items": items,
        "updated_at": now, "updated_by": actor_id,
    }
    if local_contract and workflow.get("stage") == "reviewed":
        assembly_patch.update({"stage": "in_progress", "in_progress_at": now})
    result = await db[WORKFLOWS].update_one(
        {
            "user_id": user_id,
            "order_number": order_number,
            "revision": revision,
            "stage": workflow.get("stage"),
        },
        {
            "$set": assembly_patch,
            "$inc": {"revision": 1},
        },
    )
    if not result.matched_count:
        raise HTTPException(
            status_code=409,
            detail={"code": "assembly_piece_ready_conflict"},
        )
    updated_workflow = {
        **workflow,
        "operational_items": operational_items,
        "items": items,
        "revision": revision + 1,
    }
    updated_piece = next(
        row
        for row in _workflow_assembly_pieces(
            updated_workflow,
            order_number=order_number,
        )
        if _text(row.get("piece_id")).lower() == piece_id
    )
    await db[PIECE_EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "piece_id": piece_id,
        "order_number": order_number,
        "order_item_id": _text(piece.get("order_item_id")) or None,
        "event_type": (
            "operational_assembly_item_marked_ready"
            if _text(piece.get("virtual_kind")) == "operational"
            else "direct_assembly_product_marked_ready"
        ),
        "client_request_id": client_request_id,
        **({"component_consumption": component_consumption} if component_consumption else {}),
        "actor_id": actor_id,
        "actor_name": actor_name,
        "occurred_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    })
    progress = await _assembly_progress(
        db,
        user_id=user_id,
        order_number=order_number,
        actor_id=actor_id,
        actor_name=actor_name,
        now=now,
        eligible_order=current_order,
        status_only_piece=piece,
    )
    return {
        "ok": True,
        "idempotent": False,
        "piece": _assembly_piece_public(updated_piece),
        "progress": progress,
    }


async def _consume_direct_assembly_components(
    db: Any, *, user_id: str, piece: dict[str, Any], actor_id: str,
) -> dict[str, Any]:
    """Apply available direct stock once; missing stock proof cannot block Ready.

    The existing consumption service defers unavailable business prerequisites
    before its first write. A database/mutation failure still rolls back Ready
    in the owner transaction. Supplier-piece rules are not used or changed.
    """
    from stock_component_consumption_service import consume_component_stock
    line_id = _text(piece.get("order_item_id"))
    unit_index = int(piece.get("unit_index") or 0)
    if not line_id or unit_index < 1:
        return {"state": "deferred", "reason": "component_piece_identity_required"}
    result = await consume_component_stock(
        db, merchant_id=user_id, order_id=_text(piece.get("order_number")),
        units={line_id: [unit_index]}, actor_id=actor_id, defer_unavailable=True,
        require_reviewed_snapshot=False,
    )
    if result.get("deferred") is True:
        return {"state": "deferred", "reason": result.get("reason")}
    return {"state": "consumed"}


async def _consume_piece_components(db: Any, *, user_id: str, piece: dict[str, Any], actor_id: str) -> None:
    # Internal operational annotations have no product or material demand.
    if piece.get("virtual_kind") == "operational":
        return
    from stock_component_consumption_service import PLANS, consume_component_stock
    from fulfillment_v2_routes import assert_component_execution, allow_legacy_component_execution
    plan = await db[PLANS].find_one({"user_id": user_id, "order_id": _text(piece.get("order_number"))})
    if not plan and await allow_legacy_component_execution(db, user_id=user_id, order_number=_text(piece.get("order_number"))):
        return
    if plan:
        await assert_component_execution(db, user_id=user_id, order_number=_text(piece.get("order_number")), plan=plan)
    line_id = _text(piece.get("order_item_id"))
    unit_index = int(piece.get("unit_index") or 0)
    if not line_id or unit_index < 1:
        raise HTTPException(409, detail={"code": "component_piece_identity_required"})
    await consume_component_stock(
        db, merchant_id=user_id, order_id=_text(piece.get("order_number")),
        units={line_id: [unit_index]}, actor_id=actor_id,
    )


async def _consume_received_supplier_components(
    db: Any, *, user_id: str, piece: dict[str, Any], actor_id: str,
) -> dict[str, Any]:
    """Keep valid stock consumption without making it a supplier Ready gate.

    The inventory service can defer a business validation only before its first
    write. A failed mutation still aborts the whole owner transaction; no partial
    inventory operation is hidden behind a successful Ready response.
    """
    from stock_component_consumption_service import consume_component_stock
    if piece.get("bundle_supplier_reference") is not None:
        from bundle_supplier_pieces import validate_supplier_leaf_piece, supplier_leaf_receipts
        unit, _leaf = await validate_supplier_leaf_piece(db, user_id, piece)
        for leaf in unit["bundle_leaves"]:
            proofs, _amount = await supplier_leaf_receipts(db, user_id, unit, leaf)
            if len(proofs) != Decimal(str(leaf["quantity"])):
                return {"state": "deferred", "reason": "bundle_supplier_receipts_incomplete"}
    line_id = _text(piece.get("order_item_id"))
    try:
        unit_index = int(piece.get("unit_index") or 0)
    except (ValueError, TypeError, OverflowError):
        unit_index = 0
    if not line_id or unit_index < 1:
        return {"state": "deferred", "reason": "component_piece_identity_required"}
    result = await consume_component_stock(
        db, merchant_id=user_id, order_id=_text(piece.get("order_number")),
        units={line_id: [unit_index]}, actor_id=actor_id, defer_unavailable=True,
    )
    if result.get("deferred") is True:
        return {"state": "deferred", "reason": result.get("reason")}
    return {"state": "consumed"}


async def _assert_ready_piece_components(db: Any, *, user_id: str, piece: dict[str, Any]) -> None:
    if piece.get("virtual_kind") == "operational":
        return
    from stock_component_consumption_service import PLANS, UNITS
    plan = await db[PLANS].find_one({"user_id": user_id, "order_id": _text(piece.get("order_number"))})
    if not plan:
        from fulfillment_v2_routes import allow_legacy_component_execution
        if await allow_legacy_component_execution(db, user_id=user_id, order_number=_text(piece.get("order_number"))):
            return
        raise HTTPException(409, detail={"code": "component_reservation_missing"})
    if plan:
        from fulfillment_v2_routes import assert_component_execution
        await assert_component_execution(db, user_id=user_id, order_number=_text(piece.get("order_number")), plan=plan)
        unit = await db[UNITS].find_one({"user_id": user_id, "plan_id": plan["_id"],
            "order_line_id": _text(piece.get("order_item_id")), "unit_index": int(piece.get("unit_index") or 0)})
        if plan.get("state") == "cancelled" or not unit or unit.get("state") != "consumed":
            raise HTTPException(409, detail={"code": "component_ready_state_requires_reconciliation"})


async def _mark_assembly_piece_ready(
    db: Any, *, user_id: str, piece_id: str, client_request_id: str,
    actor_id: str, actor_name: str, authorize=None,
) -> dict[str, Any]:
    async def complete(scoped):
        if authorize:
            await authorize(scoped)
        return await _mark_assembly_piece_ready_in_transaction(
            scoped, user_id=user_id, piece_id=piece_id,
            client_request_id=client_request_id, actor_id=actor_id, actor_name=actor_name,
        )
    return await operational_owner(db, user_id, complete)


async def _promote_reviewed_assembly(db, *, user_id, order_number, workflow, actor_id, now):
    changed = await db[WORKFLOWS].update_one(
        {"user_id": user_id, "order_number": order_number,
         "revision": int(workflow.get("revision") or 0), "stage": "reviewed"},
        {"$set": {"stage": "in_progress", "in_progress_at": now,
                  "assembly_reviewed_physical_started": True,
                  "updated_at": now, "updated_by": actor_id},
         "$inc": {"revision": 1}},
    )
    if not changed.matched_count:
        raise HTTPException(409, detail={"code": "assembly_piece_ready_conflict"})


async def _mark_assembly_piece_ready_in_transaction(
    db: Any,
    *,
    user_id: str,
    piece_id: str,
    client_request_id: str,
    actor_id: str,
    actor_name: str,
) -> dict[str, Any]:
    normalized_piece_id = _text(piece_id).lower()
    piece = await db[PIECES].find_one(
        {
            "user_id": user_id,
            "$or": [
                {"piece_id": normalized_piece_id},
                {"id": normalized_piece_id},
            ],
        },
        {"_id": 0},
    )
    if not piece:
        virtual_response = await _mark_virtual_assembly_piece_ready(
            db,
            user_id=user_id,
            piece_id=normalized_piece_id,
            client_request_id=client_request_id,
            actor_id=actor_id,
            actor_name=actor_name,
        )
        if virtual_response is not None:
            return virtual_response
        raise HTTPException(
            status_code=404,
            detail={"code": "assembly_piece_not_found"},
        )
    order_number = _text(piece.get("order_number"))
    workflow = await db[WORKFLOWS].find_one(
        {
            "user_id": user_id,
            "order_number": order_number,
            "$or": [
                {"stage": {"$in": ["reviewed", "ready_to_ship", "completed"]}},
                {"stage": "in_progress"},
            ],
        },
        {"_id": 0},
    )
    current_order = await _current_assembly_order(
        db,
        user_id=user_id,
        order_number=order_number,
    )
    preparation_optional = await is_optional(db, user_id, FIELD_PREPARATION)
    receipt_evidence_blocker = supplier_receipt_blocker(piece, preparation_optional=preparation_optional)
    if receipt_evidence_blocker:
        raise HTTPException(409, detail={"code": receipt_evidence_blocker})
    source = await db["unified_orders"].find_one({"user_id": user_id, "order_number": order_number})
    if piece.get("bundle_supplier_reference") is not None:
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        await validate_supplier_leaf_piece(db, user_id, piece)
    supplier_units = supplier_current_units(source, workflow)
    current_piece_blocker = supplier_current_piece_blocker(source, workflow, piece, current_units=supplier_units)
    if current_piece_blocker:
        raise HTTPException(409, detail={"code": current_piece_blocker})
    supplier_receipt_policy = supplier_ready_eligible(
        source, workflow, piece, preparation_optional=preparation_optional,
        current_order=current_order, current_units=supplier_units,
    )
    if not supplier_receipt_policy:
        await _ensure_assembly_order_eligible(
            db, user_id=user_id, workflow=workflow or {}, current_order=current_order, piece=piece,
        )
    now = _now()
    if _text(piece.get("assembly_status")) == "ready":
        if supplier_receipt_policy:
            if workflow.get("stage") == "reviewed":
                await _promote_reviewed_assembly(
                    db, user_id=user_id, order_number=order_number,
                    workflow=workflow, actor_id=actor_id, now=now,
                )
            # An explicit retry may adopt the new policy for an existing Ready
            # fact. It never repeats the Ready event or consumes stock.
            if piece.get("assembly_ready_basis") != SUPPLIER_RECEIPT_READY_POLICY:
                await db[PIECES].update_one(
                    {"user_id": user_id, "piece_id": normalized_piece_id, "assembly_status": "ready"},
                    {"$set": {"assembly_ready_basis": SUPPLIER_RECEIPT_READY_POLICY}},
                )
                piece = {**piece, "assembly_ready_basis": SUPPLIER_RECEIPT_READY_POLICY}
        else:
            await _assert_ready_piece_components(db, user_id=user_id, piece=piece)
        progress = await _assembly_progress(
            db,
            user_id=user_id,
            order_number=order_number,
            actor_id=actor_id,
            actor_name=actor_name,
            now=now,
            eligible_order=current_order,
        )
        return {
            "ok": True,
            "idempotent": True,
            "piece": _assembly_piece_public(piece),
            "progress": progress,
        }
    if piece.get("supplier_receiving_history"):
        from supplier_custody_evidence import require_handoff
        await require_handoff(db, user_id, piece)
    blocker = assembly_piece_blocker(piece)
    optional_receipt = (preparation_optional
                        and assembly_direct_preparation_receipt_eligible(piece))
    if blocker and not optional_receipt:
        raise HTTPException(status_code=409, detail={"code": blocker})
    await enforce_stage_instructions(
        db,
        user_id=user_id,
        order_number=order_number,
        order_item_id=_text(piece.get("order_item_id")),
        piece_id=normalized_piece_id,
        stage="assembly_labeling",
        actor_id=actor_id,
    )
    component_consumption = None
    if supplier_receipt_policy:
        component_consumption = await _consume_received_supplier_components(
            db, user_id=user_id, piece=piece, actor_id=actor_id,
        )
    else:
        await _consume_piece_components(db, user_id=user_id, piece=piece, actor_id=actor_id)
    if workflow.get("stage") == "reviewed" and (
            supplier_receipt_policy or _reviewed_received_physical_piece(piece)):
        # The same owner transaction records actual Ready and promotes the
        # interrupted local stage, independently of component plan approval.
        await _promote_reviewed_assembly(
            db, user_id=user_id, order_number=order_number,
            workflow=workflow, actor_id=actor_id, now=now,
        )
    result = await db[PIECES].update_one(
        {
            "user_id": user_id,
            "piece_id": normalized_piece_id,
            "status": piece.get("status") if optional_receipt else PIECE_STATUS_READY_FOR_ASSEMBLY,
            "assembly_status": {"$ne": "ready"},
        },
        {"$set": {
            "assembly_status": "ready",
            **({"assembly_ready_basis": SUPPLIER_RECEIPT_READY_POLICY} if supplier_receipt_policy else {}),
            **({"assembly_component_consumption": component_consumption} if component_consumption else {}),
            "assembly_preparation_receipt_optional": bool(optional_receipt),
            "assembly_ready_at": now,
            "assembly_ready_by": actor_id,
            "assembly_ready_by_name": actor_name,
            "assembly_client_request_id": client_request_id,
            "updated_at": now,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }},
    )
    if not result.modified_count:
        latest = await db[PIECES].find_one(
            {"user_id": user_id, "piece_id": normalized_piece_id},
            {"_id": 0},
        )
        if latest and _text(latest.get("assembly_status")) == "ready":
            progress = await _assembly_progress(
                db,
                user_id=user_id,
                order_number=order_number,
                actor_id=actor_id,
                actor_name=actor_name,
                now=now,
            )
            return {
                "ok": True,
                "idempotent": True,
                "piece": _assembly_piece_public(latest),
                "progress": progress,
            }
        raise HTTPException(
            status_code=409,
            detail={"code": "assembly_piece_ready_conflict"},
        )
    updated = await db[PIECES].find_one(
        {"user_id": user_id, "piece_id": normalized_piece_id},
        {"_id": 0},
    ) or {**piece, "assembly_status": "ready", "assembly_ready_at": now}
    await db[PIECE_EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "piece_id": normalized_piece_id,
        "batch_id": _text(piece.get("batch_id")) or None,
        "file_number": _text(piece.get("file_number")) or None,
        "order_number": order_number,
        "event_type": "assembly_piece_marked_ready",
        **({"ready_basis": SUPPLIER_RECEIPT_READY_POLICY} if supplier_receipt_policy else {}),
        **({"component_consumption": component_consumption} if component_consumption else {}),
        "client_request_id": client_request_id,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "occurred_at": now,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    })
    progress = await _assembly_progress(
        db,
        user_id=user_id,
        order_number=order_number,
        actor_id=actor_id,
        actor_name=actor_name,
        now=now,
        eligible_order=current_order,
    )
    return {
        "ok": True,
        "idempotent": False,
        "piece": _assembly_piece_public(updated),
        "progress": progress,
    }


def _file_public(row: dict[str, Any], counts: dict[str, int]) -> dict[str, Any]:
    return {
        "file_number": _text(row.get("file_number")),
        "batch_id": _text(row.get("batch_id")),
        "file_title": _text(row.get("file_title")),
        "file_name": _text(row.get("file_name")),
        "responsible_employee_id": _text(row.get("responsible_employee_id")),
        "responsible_employee_name": _text(row.get("responsible_employee_name")),
        "execution_status": _text(row.get("execution_status")) or "assigned",
        "registered_at": row.get("registered_at"),
        "started_at": row.get("started_at"),
        "schedule_mode": _text(row.get("schedule_mode")) or "automatic",
        "required_due_at": row.get("required_due_at"),
        "expected_piece_count": int(row.get("allocated_quantity") or 0),
        "piece_registry_status": _text(row.get("piece_registry_status")) or None,
        "piece_registry_last_error": _text(row.get("piece_registry_last_error")) or None,
        "piece_registry_last_error_code": _text(row.get("piece_registry_last_error_code")) or None,
        "piece_registry_last_error_message": _text(row.get("piece_registry_last_error_message")) or None,
        "piece_count": counts.get("total", 0),
        "assigned_count": counts.get(PIECE_STATUS_ASSIGNED, 0),
        "in_progress_count": counts.get(PIECE_STATUS_IN_PROGRESS, 0),
        "ready_count": counts.get(PIECE_STATUS_READY_FOR_RECEIPT, 0),
        "received_count": counts.get(PIECE_STATUS_RECEIVED, 0),
        "assembly_ready_count": counts.get(PIECE_STATUS_READY_FOR_ASSEMBLY, 0),
        "blocked_count": counts.get(PIECE_STATUS_BLOCKED, 0),
        "remaining_count": (
            counts.get(PIECE_STATUS_ASSIGNED, 0)
            + counts.get(PIECE_STATUS_IN_PROGRESS, 0)
            + counts.get(PIECE_STATUS_BLOCKED, 0)
        ),
    }


async def _my_work_view(db: Any, *, user_id: str, employee_id: str, limit: int) -> dict[str, Any]:
    # Piece responsibility is authoritative after a manager reassigns a
    # rejected product.  The original PDF registry remains immutable and may
    # still name the first employee, so discover work from pieces first.
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "responsible_employee_id": employee_id,
            "preparation_receipt_status": {"$ne": "received"},
            "$and": [
                {"$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ]},
                {"$or": [
                    {"status": {"$nin": [
                        PIECE_STATUS_CANCELLED,
                        PIECE_STATUS_READY_FOR_ASSEMBLY,
                    ]}},
                    {
                        "active_hold_id": {"$exists": True, "$nin": [None, ""]},
                        "status": PIECE_STATUS_CANCELLED,
                    },
                ]},
            ],
        },
        {"_id": 0},
    ).sort("updated_at", -1).limit(20000).to_list(20000)
    batch_ids = sorted({
        _text(row.get("batch_id"))
        for row in pieces
        if _text(row.get("batch_id"))
    })
    files = (
        await db[REGISTRY].find(
            {"user_id": user_id, "status": "ready", "batch_id": {"$in": batch_ids}},
            {"_id": 0},
        ).sort("registered_at", -1).limit(limit).to_list(limit)
        if batch_ids
        else []
    )
    visible_batch_ids = {
        _text(row.get("batch_id")) for row in files if _text(row.get("batch_id"))
    }
    pieces = [
        row for row in pieces if _text(row.get("batch_id")) in visible_batch_ids
    ]
    counts_by_batch: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for piece in pieces:
        batch_id = _text(piece.get("batch_id"))
        status = _text(piece.get("status")) or PIECE_STATUS_ASSIGNED
        counts_by_batch[batch_id]["total"] += 1
        counts_by_batch[batch_id][status] += 1
    return {
        "employee_id": employee_id,
        "summary": {
            "files": len(files),
            "pieces": len(pieces),
            "assigned": sum(1 for row in pieces if row.get("status") == PIECE_STATUS_ASSIGNED),
            "in_progress": sum(1 for row in pieces if row.get("status") == PIECE_STATUS_IN_PROGRESS),
            "ready": sum(1 for row in pieces if row.get("status") == PIECE_STATUS_READY_FOR_RECEIPT),
            "remaining": sum(
                1
                for row in pieces
                if row.get("status") in {PIECE_STATUS_ASSIGNED, PIECE_STATUS_IN_PROGRESS, PIECE_STATUS_BLOCKED}
            ),
        },
        "files": [_file_public(row, counts_by_batch[_text(row.get("batch_id"))]) for row in files],
        "pieces": [_piece_public(row) for row in pieces],
    }


async def _manager_summary(db: Any, *, user_id: str, date: str) -> dict[str, Any]:
    pieces = await db[PIECES].find(
        {
            "user_id": user_id,
            "$or": [
                {"experiment_archived_at": {"$exists": False}},
                {"experiment_archived_at": None},
            ],
        },
        {
            "_id": 0,
            "responsible_employee_id": 1,
            "responsible_employee_name": 1,
            "assignment_date": 1,
            "status": 1,
            "started_at": 1,
            "completed_at": 1,
        },
    ).to_list(50000)
    by_employee: dict[str, dict[str, Any]] = {}
    riyadh_tz = riyadh_now_aware().tzinfo

    def local_date(value: Any) -> str:
        if isinstance(value, datetime):
            return value.astimezone(riyadh_tz).strftime("%Y-%m-%d")
        return ""

    for row in pieces:
        employee_id = _text(row.get("responsible_employee_id"))
        if not employee_id:
            continue
        summary = by_employee.setdefault(employee_id, {
            "employee_id": employee_id,
            "employee_name": _text(row.get("responsible_employee_name")),
            "assigned_on_date": 0,
            "started_on_date": 0,
            "completed_on_date": 0,
            "remaining_current": 0,
            "ready_current": 0,
            "total_current": 0,
        })
        summary["total_current"] += 1
        if _text(row.get("assignment_date")) == date:
            summary["assigned_on_date"] += 1
        if local_date(row.get("started_at")) == date:
            summary["started_on_date"] += 1
        if local_date(row.get("completed_at")) == date:
            summary["completed_on_date"] += 1
        status = _text(row.get("status"))
        if status in {PIECE_STATUS_ASSIGNED, PIECE_STATUS_IN_PROGRESS, PIECE_STATUS_BLOCKED}:
            summary["remaining_current"] += 1
        if status == PIECE_STATUS_READY_FOR_RECEIPT:
            summary["ready_current"] += 1
    return {
        "date": date,
        "items": sorted(
            by_employee.values(),
            key=lambda row: (_normalized(row.get("employee_name")), row["employee_id"]),
        ),
    }


def make_preparation_piece_operations_router(db: Any, current_user: Callable) -> APIRouter:
    router = APIRouter(prefix="/preparation-work-v1", tags=["Preparation Piece Operations"])
    indexes_ready = False
    indexes_lock = asyncio.Lock()

    async def ensure_indexes_once() -> None:
        # Mongo persists these definitions. Polling must not resubmit five
        # createIndexes commands per read. Failed/cancelled setup is retryable.
        nonlocal indexes_ready
        if indexes_ready:
            return
        async with indexes_lock:
            if not indexes_ready:
                await ensure_piece_operation_indexes(db)
                indexes_ready = True
    from assembly_mobile_settings import make_assembly_mobile_settings_router
    make_assembly_mobile_settings_router(db, current_user, router=router)
    from stock_order_files import mount
    mount(router, db, current_user)

    @router.get("/my-work")
    async def my_work(
        limit: int = Query(50, ge=1, le=200),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        if not (
            context["is_owner"]
            or "preparation.assigned.read" in context["permissions"]
            or user_can_manage_preparation(user)
        ):
            raise HTTPException(
                status_code=403,
                detail={"code": "preparation_manage_permission_required"},
            )
        return await _my_work_view(
            db,
            user_id=context["merchant_id"],
            employee_id=context["actor_id"],
            limit=limit,
        )

    @router.get("/receiving/custody")
    async def preparation_receiving_custody(
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        if not _can_receive_from_preparation(user, context):
            raise HTTPException(
                status_code=403,
                detail={"code": "preparation_receipt_permission_required"},
            )
        await ensure_indexes_once()
        return {
            "ok": True,
            **await _preparation_receiving_custody_view(
                db,
                user_id=context["merchant_id"],
                # Native employees use a merchant-shaped principal. Match the
                # receiver persisted by the receipt route, not that principal.
                receiver_id=effective_operation_actor(user, context)["id"],
            ),
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }

    @router.get("/receiving/search")
    async def search_preparation_receipt(
        q: str = Query(min_length=1, max_length=160),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        if not _can_receive_from_preparation(user, context):
            raise HTTPException(
                status_code=403,
                detail={"code": "preparation_receipt_permission_required"},
            )
        await ensure_indexes_once()
        return await _preparation_receipt_search(
            db,
            user_id=context["merchant_id"],
            query=q,
        )

    @router.post("/receiving/pieces/{piece_id}/receive")
    async def receive_preparation_piece(
        piece_id: str,
        payload: ReceivePreparationPieceRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        if not _can_receive_from_preparation(user, context):
            raise HTTPException(
                status_code=403,
                detail={"code": "preparation_receipt_permission_required"},
            )
        operation_actor = effective_operation_actor(user, context)
        async def authorize():
            # The native bridge lends an employee the tenant principal. Reload
            # the actual actor before rebuilding that bridge; rechecking the
            # owner-shaped principal would silently bypass revoked page access.
            native = user.get("_session_client") == "amasi_mobile"
            actor_id = operation_actor["id"]
            live_user = await db["users"].find_one({"id": actor_id})
            if not live_user or live_user.get("disabled") is True or live_user.get("is_active") is False or live_user.get("deleted_at"):
                raise HTTPException(403, detail={"code": "preparation_receipt_permission_required"})
            if native:
                from mobile_app_request_context import mobile_app_request_user
                live_user = await mobile_app_request_user(db, {**live_user, "_session_client": "amasi_mobile"},
                    path="/api/preparation-work-v1/receiving/pieces/receive", method="POST")
            fresh = await _actor_context(db, live_user)
            if fresh["merchant_id"] != context["merchant_id"] or not _can_receive_from_preparation(live_user, fresh):
                raise HTTPException(403, detail={"code": "preparation_receipt_permission_required"})
        return await _receive_preparation_piece(
            db,
            user_id=context["merchant_id"],
            piece_id=piece_id,
            client_request_id=payload.client_request_id,
            actor_id=operation_actor["id"],
            actor_name=operation_actor["name"],
            authorize=authorize,
        )

    @router.post("/assembly/pieces/{piece_id}/receive-from-preparation")
    async def receive_preparation_in_assembly(
        piece_id: str,
        payload: ReceivePreparationPieceRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Operator-confirmed physical custody handoff; NOT marking Ready.

        The assembly worker uses the existing canonical receipt and audit
        transaction, without visiting the separate employee-receipt page.
        Merely calling this route never grants completion/Ready permission.
        """
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.pack.confirm",
            responsibility="packing",
        )
        actor = effective_operation_actor(user, context)

        async def authorize() -> None:
            # Re-read the actual employee (not a previously bridged merchant
            # principal) inside both canonical receipt validation passes.
            # Permission or tenant revocation aborts the custody transaction.
            current_actor = await db["users"].find_one({"id": actor["id"]})
            if (
                not current_actor
                or current_actor.get("disabled") is True
                or current_actor.get("is_active") is False
                or current_actor.get("deleted_at")
            ):
                raise HTTPException(403, detail={
                    "code": "assembly_preparation_receipt_actor_changed",
                })
            if user.get("_session_client") == "amasi_mobile":
                from mobile_app_request_context import mobile_app_request_user
                current_actor = await mobile_app_request_user(
                    db,
                    {**current_actor, "_session_client": "amasi_mobile"},
                    path="/api/preparation-work-v1/assembly/pieces/receive-from-preparation",
                    method="POST",
                )
            fresh = await _actor_context(db, current_actor)
            _require_permission(
                fresh, "fulfillment.pack.confirm", responsibility="packing",
            )
            if fresh["merchant_id"] != context["merchant_id"] or (
                effective_operation_actor(current_actor, fresh)["id"] != actor["id"]
            ):
                raise HTTPException(403, detail={
                    "code": "assembly_preparation_receipt_actor_changed",
                })
            if not await is_optional(db, context["merchant_id"], FIELD_PREPARATION):
                raise HTTPException(409, detail={
                    "code": "assembly_direct_preparation_receipt_required",
                    "message": "استلام موظف التجهيز إجباري من مرحلة الاستلام المخصصة.",
                })

        # This canonical flow proves full supplier invoice/receiving state,
        # validates in-progress Salla status before and after the transaction,
        # prevents duplicate custody, and preserves preparation actor history.
        result = await _receive_preparation_piece(
            db,
            user_id=context["merchant_id"],
            piece_id=piece_id,
            client_request_id=payload.client_request_id,
            actor_id=actor["id"],
            actor_name=actor["name"],
            authorize=authorize,
            from_assembly=True,
        )
        result["assembly_direct_preparation_receipt_confirmed"] = True
        result["next_action"] = "assembly_search_then_explicit_ready"
        return result

    @router.get("/assembly/search")
    async def search_assembly_order(
        q: str = Query(min_length=1, max_length=160),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.ready.read",
            responsibility="instant_ready",
        )
        await ensure_indexes_once()
        result = await _assembly_search(
            db,
            user_id=context["merchant_id"],
            query=q,
            actor_id=effective_operation_actor(user, context)["id"],
        )
        # Older clients use this inline label instead of the completion endpoint.
        # Recover only a blocked projection; no provider IO for ordinary search.
        if (result.get("summary", {}).get("all_ready")
                and not result.get("carrier_label", {}).get("ready")
                and result.get("order_status") == "completed"):
            from assembly_print_completion import read_print_completion
            try:
                proof = await read_print_completion(db, context["merchant_id"], result["order_number"])
            except ShippingLabelError:
                proof = None  # Keep search usable; explicit refresh reports the failure.
            if proof:
                result["carrier_label"].update(proof)
                result.update({key: proof[key] for key in (
                    "assembly_completion_confirmed", "order_completion_status", "label_status")})
            current_context = await _actor_context(db, user)
            _require_permission(current_context, "fulfillment.ready.read", responsibility="instant_ready")
            if current_context["merchant_id"] != context["merchant_id"]:
                raise HTTPException(403, detail={"code": "completion_owner_changed"})
        return result

    @router.post("/assembly/orders/{order_number}/refresh-from-salla")
    async def refresh_assembly_order_source(order_number: str, user: dict = Depends(current_user)):
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.ready.read", responsibility="instant_ready")
        from mobile_order_refresh import refresh_mobile_order
        return await refresh_mobile_order(db, user, order_number, page="app.page.assembly_shipping")

    @router.get("/assembly/orders")
    async def list_assembly_orders(
        request: Request,
        state: Literal["in_progress", "completed", "direct_preparation", "supplier_received"] = Query(...),
        limit: int = Query(10, ge=1, le=300),
        offset: int = Query(0, ge=0, le=10000),
        q: str = Query(default="", max_length=64),
        demand: bool = False,
        refresh: bool = False,
        snapshot: str | None = Query(default=None, max_length=128),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.ready.read",
            responsibility="instant_ready",
        )
        from mobile_app_permissions import MOBILE_APP_CLIENT
        if user.get("_session_client") == MOBILE_APP_CLIENT:
            native_limit = 10 if "limit" not in request.query_params else limit
            try:
                async with asyncio.timeout(ASSEMBLY_BOARD_READ_TIMEOUT_SECONDS):
                    await ensure_indexes_once()
                    if state == "completed":
                        return await _assembly_order_board(
                            db, user_id=context["merchant_id"],
                            state=state, limit=native_limit, offset=offset, query=q,
                        )
                    return await read_active_assembly_board(
                        db, user_id=context["merchant_id"],
                        state=state, limit=native_limit, offset=offset, query=q,
                        workflow_pieces=_workflow_assembly_pieces,
                        order_in_progress=_assembly_in_progress,
                        source_in_progress=_status_only_assembly_in_progress,
                    )
            except TimeoutError as exc:
                raise HTTPException(
                    status_code=503,
                    detail={"code": "assembly_board_read_timeout"},
                ) from exc
        from assembly_board_read_models import demand_response
        return await demand_response(
            db, user=user, state=state, query=q, limit=limit, offset=offset,
            consumer_id=request.headers.get("X-Mezan-Read-Consumer"),
            refresh=refresh and request.headers.get("X-Mezan-Read-Poll") != "1",
            retry_failed=request.headers.get("X-Mezan-Read-Poll") != "1",
            snapshot=snapshot, request=request, compatible=not demand,
        )

    @router.delete("/assembly/read-demand/{key}")
    async def release_assembly_demand(key: str, consumer_id: str, user: dict = Depends(current_user)):
        from read_demand_actor import release_current
        return await release_current(db, user, key, consumer_id)

    @router.get("/assembly/order-counts")
    async def assembly_order_counts(
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        from mobile_app_permissions import MOBILE_APP_CLIENT
        if user.get("_session_client") != MOBILE_APP_CLIENT:
            raise HTTPException(
                status_code=403,
                detail={"code": "mobile_app_native_required"},
            )
        context = await _actor_context(db, user)
        _require_permission(
            context, "fulfillment.ready.read",
            responsibility="instant_ready",
        )
        try:
            async with asyncio.timeout(ASSEMBLY_BOARD_READ_TIMEOUT_SECONDS):
                await ensure_indexes_once()
                result = await read_active_assembly_board(
                    db, user_id=context["merchant_id"],
                    state="in_progress", limit=0, offset=0, query="",
                    workflow_pieces=_workflow_assembly_pieces,
                    order_in_progress=_assembly_in_progress,
                    source_in_progress=_status_only_assembly_in_progress,
                )
        except TimeoutError as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "assembly_board_read_timeout"},
            ) from exc
        return {
            key: result[key]
            for key in (
                "queue_counts", "group_counts", "poll_seconds", "source"
            )
        }


    @router.post("/assembly/pieces/{piece_id}/ready")
    async def mark_assembly_piece_ready(
        piece_id: str,
        payload: MarkAssemblyPieceReadyRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.pack.confirm",
            responsibility="packing",
        )
        operation_actor = effective_operation_actor(user, context)
        async def authorize(scoped):
            fresh = await _actor_context(scoped, user)
            _require_permission(fresh, "fulfillment.pack.confirm", responsibility="packing")
            if fresh["merchant_id"] != context["merchant_id"]:
                raise HTTPException(403, detail={"code": "employee_store_changed"})
        response = await _mark_assembly_piece_ready(
            db,
            user_id=context["merchant_id"],
            piece_id=piece_id,
            client_request_id=payload.client_request_id,
            actor_id=operation_actor["id"],
            actor_name=operation_actor["name"],
            authorize=authorize,
        )
        progress = response.get("progress") or {}
        if progress.get("order_completed"):
            # The owner transaction has committed. Wake only assembly delivery;
            # provider and label IO remain outside the fast Ready request.
            from background_worker_process import wake_background_process
            await wake_background_process(assembly=True)
        response.update(piece_ready_confirmed=True,
                        order_completion_status=progress.get("order_completion_status", "pending"),
                        label_status=progress.get("label_status", "pending"))
        return response

    @router.get("/assembly/orders/{order_number}/completion")
    async def assembly_completion_status(order_number: str, user: dict = Depends(current_user)):
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.ready.read", responsibility="instant_ready")
        from assembly_completion_delivery import read_status
        async def authorize_repair(scoped):
            current_context = await _actor_context(scoped, user)
            _require_permission(current_context, "fulfillment.ready.read", responsibility="instant_ready")
            if current_context["merchant_id"] != context["merchant_id"]:
                raise HTTPException(403, detail={"code": "completion_owner_changed"})
        try:
            response = await read_status(db, context["merchant_id"], _text(order_number), authorize_repair=authorize_repair)
            # A provider read may take time or be shared by simultaneous readers.
            # The result never shares permission authority with another caller.
            current_context = await _actor_context(db, user)
            _require_permission(current_context, "fulfillment.ready.read", responsibility="instant_ready")
            if current_context["merchant_id"] != context["merchant_id"]:
                raise HTTPException(403, detail={"code": "completion_owner_changed"})
            return response
        except ShippingLabelError as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code}) from exc

    @router.post("/assembly/orders/{order_number}/completion/resume")
    async def resume_assembly_completion(order_number: str, user: dict = Depends(current_user)):
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.labels.print", responsibility="shipping_labeling")
        from fulfillment_carrier_label import prepare_completed_carrier_label
        async def authorize():
            current_context = await _actor_context(db, user)
            _require_permission(current_context, "fulfillment.labels.print", responsibility="shipping_labeling")
            if current_context["merchant_id"] != context["merchant_id"]:
                raise HTTPException(403, detail={"code": "completion_owner_changed"})
        try:
            return await prepare_completed_carrier_label(
                db, user_id=context["merchant_id"], order_number=_text(order_number),
                actor_id=context["actor_id"], actor_name=_text(user.get("name")), authorize=authorize)
        except ShippingLabelError as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code}) from exc

    @router.get("/manager/summary")
    async def manager_summary(
        date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        manager = _require_reviewer(user)
        return await _manager_summary(
            db,
            user_id=_merchant_user_id(manager),
            date=date or riyadh_now_aware().strftime("%Y-%m-%d"),
        )

    @router.post("/files/{file_number}/start")
    async def start_file(
        file_number: str,
        payload: StartPreparationFileRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        user_id = context["merchant_id"]
        registry = await db[REGISTRY].find_one(
            {"user_id": user_id, "file_number": file_number, "status": "ready"},
            {"_id": 0},
        )
        if not registry:
            raise HTTPException(status_code=404, detail={"code": "preparation_file_not_found"})
        operation_actor = effective_operation_actor(user, context)
        audit_actor = {
            **user,
            "id": operation_actor["id"],
            "name": operation_actor["name"],
            "email": operation_actor["email"] or user.get("email"),
        }
        updated = await _start_file_execution(
            db,
            user_id=user_id,
            registry=registry,
            actor=audit_actor,
            note=payload.note,
            permissions=set(context["permissions"]),
        )
        return {
            "ok": True,
            "file": _file_public(updated, {}),
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }

    @router.put("/files/{file_number}/schedule")
    async def update_schedule(
        file_number: str,
        payload: FileSchedulePatchRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        manager = _require_reviewer(user)
        user_id = _merchant_user_id(manager)
        if payload.mode == "required" and payload.required_due_at is None:
            raise HTTPException(status_code=422, detail={"code": "required_due_at_required"})
        now = _now()
        required_due_at = (
            payload.required_due_at.astimezone(timezone.utc)
            if payload.required_due_at
            else None
        )
        result = await db[REGISTRY].update_one(
            {"user_id": user_id, "file_number": file_number, "status": "ready"},
            {"$set": {
                "schedule_mode": payload.mode,
                "required_due_at": required_due_at,
                "schedule_updated_at": now,
                "schedule_updated_by": _text(manager.get("id")),
                "updated_at": now,
            }},
        )
        if not result.modified_count:
            exists = await db[REGISTRY].find_one(
                {"user_id": user_id, "file_number": file_number},
                {"_id": 0, "file_number": 1},
            )
            if not exists:
                raise HTTPException(status_code=404, detail={"code": "preparation_file_not_found"})
        await db[PIECES].update_many(
            {"user_id": user_id, "file_number": file_number},
            {"$set": {
                "schedule_mode": payload.mode,
                "required_due_at": required_due_at,
                "updated_at": now,
            }},
        )
        return {
            "ok": True,
            "file_number": file_number,
            "schedule_mode": payload.mode,
            "required_due_at": required_due_at,
        }

    return router


def install_preparation_piece_operations() -> None:
    """Install piece materialisation and corrected stage semantics once."""
    global _INSTALLED, _ORIGINAL_FINALIZE, _ORIGINAL_RECONCILE_ORDER_STAGE
    if _INSTALLED:
        return
    import preparation_file_registry as registry_module
    import reviewed_preparation_batches as batch_module

    _ORIGINAL_FINALIZE = registry_module._finalize_registry_row
    _ORIGINAL_RECONCILE_ORDER_STAGE = batch_module._reconcile_order_stage

    async def finalize_with_pieces(
        db: Any,
        *,
        user_id: str,
        client_request_id: str,
        actor: dict[str, Any],
    ) -> dict[str, Any]:
        assert _ORIGINAL_FINALIZE is not None
        row = await _ORIGINAL_FINALIZE(
            db,
            user_id=user_id,
            client_request_id=client_request_id,
            actor=actor,
        )
        await materialize_preparation_pieces(db, user_id=user_id, registry=row)
        refreshed = await db[REGISTRY].find_one(
            {"user_id": user_id, "client_request_id": client_request_id},
            {"_id": 0},
        )
        return refreshed or row

    registry_module._finalize_registry_row = finalize_with_pieces
    batch_module._reconcile_order_stage = _assigned_reconcile_order_stage
    _INSTALLED = True


__all__ = [
    "PIECES",
    "PIECE_EVENTS",
    "FileSchedulePatchRequest",
    "ReceivePreparationPieceRequest",
    "StartPreparationFileRequest",
    "build_duration_history",
    "build_piece_documents",
    "ensure_piece_operation_indexes",
    "inherit_required_services",
    "validate_materialized_piece_count",
    "install_preparation_piece_operations",
    "make_preparation_piece_operations_router",
    "materialize_preparation_pieces",
]
