"""Supplier receiving sessions for customer-order preparation pieces.

An authorised receiver opens a temporary supplier-scoped session and scans
physical preparation pieces. Scanning only reserves the piece in the draft;
the supplier link, completed services, accounting invoice and payable are
committed together when the employee approves the invoice. Salla and Qoyod
writes remain deliberately disabled.
"""

from __future__ import annotations

import uuid
import asyncio
import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel, ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError

from supplier_scan_attempts import (
    ATTEMPTS, ScanDatabase, cancel_session_attempts, expire_session_attempts,
    install_reconciler, read_outcome, run_scan, transaction,
)
from supplier_receiving_direct_assignment import direct_assignment_offer, direct_assignment_patch
from mobile_operational_flow_policy import FIELD_SUPPLIER, is_optional

from supplier_invoice_recovery import register_recovery, require_close_generation, REQUEST_PATTERN
from supplier_native_invoice_v2 import PurchaseTax, close_payload_hash, post_native_invoice
from accounting_atomic import atomic_owner
from accounting_writer_transition import transition_state
from component_edit_policy import component_cost_metadata
from fulfillment_v2_routes import _actor_context as _base_actor_context, _require_permission
from mezan_supplier_management_routes import MEZAN_SUPPLIERS_V2
from mobile_app_permissions import MOBILE_APP_CLIENT, mobile_app_access_for_user
from order_option_cost_snapshot_routes import (
    MEZAN_V2_COST_SOURCES,
    binding_matches,
    resolve_base_unit_cost,
    selected_option_tokens,
)
from order_tracking_notes import enforce_stage_instructions
from preparation_piece_barcode import BARCODE_PREFIX, parse_preparation_piece_barcode
from preparation_piece_operations import (
    PIECES,
    PIECE_EVENTS,
    PIECE_STATUS_ASSIGNED,
    PIECE_STATUS_BLOCKED,
    PIECE_STATUS_CANCELLED,
    PIECE_STATUS_IN_PROGRESS,
    PIECE_STATUS_READY_FOR_RECEIPT,
    PIECE_STATUS_RECEIVED,
    _selected_spec_pairs,
    _normalized as _preparation_normalized,
    inherit_required_services,
)
from preparation_supplier_dispatch import (
    DISPATCH_STATUS_PARTIAL,
    DISPATCH_STATUS_RECEIVED,
    supplier_receiving_dispatch_blocker,
)
from product_cost_revision import bump_product_cost_revision
from product_fulfillment_rules import PRODUCT_RESOURCE_BINDINGS
from product_option_cost_routes import (
    AUDIT,
    BINDINGS,
    OPTION_LEVEL_VALUE_ID,
    RESOURCES,
)
from product_v2_details_routes import COST_PROFILES
from product_v2_routes import PRODUCTS
from supplier_invoice_pdf import generate_supplier_invoice_pdf
from supplier_invoice_images import prepare_invoice_images, measured, profiled
from starlette.concurrency import run_in_threadpool
from supplier_invoice_display_routes import register_display_routes, load_invoice_display, public_display_error
from supplier_invoice_history import register_invoice_history_routes
from supplier_invoice_history import register_invoice_history_routes
from supplier_invoice_integrity import CONTRACT as INVOICE_INTEGRITY_CONTRACT, require as require_invoice_integrity, verify_persisted_supplier_invoice
from tz_utils import riyadh_now_aware

def _log_supplier_close_failure(exc: Exception, session_id: str, supplier_id: Any) -> None:
    """Bounded diagnostic only; never log invoice contents, credentials or raw DB errors."""
    detail = exc.detail if isinstance(exc, HTTPException) else None
    code = detail.get("code") if isinstance(detail, dict) else None
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,128}", code):
        code = "supplier_receiving_accounting_transaction_failed"
    status = exc.status_code if isinstance(exc, HTTPException) else 503
    session_tag = hashlib.sha256(str(session_id).encode()).hexdigest()[:12]
    supplier_tag = hashlib.sha256(str(supplier_id or "").encode()).hexdigest()[:12]
    db_code = getattr(exc, "code", None)
    db_code = db_code if type(db_code) is int else None
    logging.getLogger(__name__).warning(
        "supplier_invoice_close_failure status=%s code=%s session_tag=%s supplier_tag=%s exception=%s db_code=%s",
        status, code, session_tag, supplier_tag, type(exc).__name__, db_code,
    )


SUPPLIERS = MEZAN_SUPPLIERS_V2
SESSIONS = "mezan_supplier_receiving_sessions_v1"
RECEIVING_EVENTS = "mezan_supplier_receiving_events_v1"
SUPPLIER_INVOICES = "mezan_supplier_invoices_v2"
SUPPLIER_INVOICE_SHARE_EVIDENCE = "mezan_supplier_invoice_share_evidence_v1"
RECEIVE_PERMISSION = "inventory.preparation.receive"
EDIT_PRODUCT_PRICE_PERMISSION = "supplier_receiving.product_price.edit"
EDIT_SERVICE_PRICE_PERMISSION = "supplier_receiving.service_price.edit"
ADD_PRODUCT_SERVICE_PERMISSION = "supplier_receiving.service.add"
MOBILE_MY_PRODUCTS_PAGE_PERMISSION = "app.page.my_products"
MOBILE_EDIT_PRODUCT_PRICE_PERMISSION = "app.action.my_products.invoice_product_price.edit"
MOBILE_EDIT_SERVICE_PRICE_PERMISSION = "app.action.my_products.service_price.edit"
MOBILE_ADD_PRODUCT_SERVICE_PERMISSION = "app.action.my_products.service.add"
PERMANENT_SUPPLIER_SERVICE_SOURCE = "supplier_receiving_permanent"
MAX_SESSION_SCANS = 5000
SCAN_LOCK_SECONDS = 120
MAX_SHARE_EVIDENCE_BYTES = 5 * 1024 * 1024
ALLOWED_SHARE_EVIDENCE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
}
ELIGIBLE_PIECE_STATUSES = {
    PIECE_STATUS_IN_PROGRESS,
    PIECE_STATUS_READY_FOR_RECEIPT,
}
RECEIPT_PIECE_FIELDS = (
    "status",
    "execution_status",
    "received_at",
    "received_by_id",
    "received_by_name",
    "supplier_receiving_session_id",
    "supplier_receiving_reference",
    "supplier_id",
    "supplier_name",
    "supplier_service_ids",
    "supplier_service_link_status",
    "supplier_reassigned_from_id",
    "supplier_reassigned_from_name",
    "supplier_reassigned_at",
    "supplier_reassigned_by_id",
    "supplier_reassigned_by_name",
    "supplier_reassignment_session_id",
    "supplier_assignment_mode",
    "supplier_assigned_at_receipt",
    "supplier_assigned_from_id",
    "supplier_assigned_from_name",
    "supplier_assigned_at",
    "supplier_assigned_by_id",
    "supplier_assigned_by_name",
    "supplier_assignment_session_id",
    "supplier_receiving_scanned_barcode",
    # Direct supplier/employee assignments happen inside scan admission and
    # must be completely reversible on draft-piece removal or session cancel.
    "supplier_dispatch_status",
    "sent_to_supplier_at",
    "sent_to_supplier_by_id",
    "sent_to_supplier_by_name",
    "receipt_event_id",
    "updated_at",
    "mezan_only",
    "salla_updated",
    "qoyod_updated",
)


@profiled("actor")
async def _actor_context(db: Any, user: dict[str, Any]) -> dict[str, Any]:
    """Resolve the real receiving employee behind a native merchant principal.

    mobile_app_request_user scopes native employee requests to the merchant owner
    for tenant-safe reads while preserving the authenticated employee in the
    server-owned _mobile_actor_* fields. Supplier receiving is employee-owned
    state: an open draft, invoice attribution and custody transfer must use the
    real employee id, never the temporary merchant principal. Browser and genuine
    owner sessions keep their normal identity.
    """
    context = await _base_actor_context(db, user)
    if user.get("_session_client") != MOBILE_APP_CLIENT:
        return context

    mobile_actor_id = _text(user.get("_mobile_actor_id"))
    if mobile_actor_id:
        # Permissions were resolved from the authenticated employee before the
        # request was rewritten to the merchant principal. Re-resolving from the
        # owner here would silently grant every employee owner permissions.
        granted = {
            _text(value)
            for value in (user.get("_mobile_app_permissions") or [])
            if _text(value)
        }
    else:
        # A genuine owner mobile session is not rewritten and has no mobile actor.
        mobile_access = await mobile_app_access_for_user(db, user)
        granted = set(mobile_access.get("permissions") or [])

    translated: set[str] = set()
    if MOBILE_MY_PRODUCTS_PAGE_PERMISSION in granted:
        translated.add(RECEIVE_PERMISSION)
    if MOBILE_EDIT_PRODUCT_PRICE_PERMISSION in granted:
        translated.add(EDIT_PRODUCT_PRICE_PERMISSION)
    if MOBILE_EDIT_SERVICE_PRICE_PERMISSION in granted:
        translated.add(EDIT_SERVICE_PRICE_PERMISSION)
    if MOBILE_ADD_PRODUCT_SERVICE_PERMISSION in granted:
        translated.add(ADD_PRODUCT_SERVICE_PERMISSION)

    if not mobile_actor_id:
        return {
            **context,
            "permissions": sorted(set(context.get("permissions") or []) | translated),
            "mobile_app_permission_translation": sorted(translated),
        }

    merchant_id = _text(user.get("_mobile_owner_id")) or _text(context.get("merchant_id"))
    if not merchant_id:
        raise HTTPException(
            status_code=409,
            detail={"code": "employee_store_not_linked"},
        )
    return {
        **context,
        "actor_id": mobile_actor_id,
        "merchant_id": merchant_id,
        "is_owner": False,
        # Native supplier-receiving actions use only the authenticated employee
        # app grants. Do not inherit the rewritten owner full permission set.
        "permissions": sorted(translated),
        "mobile_app_permission_translation": sorted(translated),
        "mobile_actor_identity_restored": True,
    }

class SupplierReceivingSessionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=8, max_length=160)
    supplier_id: str = Field(min_length=1, max_length=160)
    note: str | None = Field(default=None, max_length=1000)


class SupplierPieceScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Optional for Build19 compatibility. Build20 always sends a stable ID for
    # one physical mutation attempt so a lost HTTP response can be recovered
    # without re-posting the scan.
    client_request_id: str | None = Field(default=None, min_length=8, max_length=160)
    client_expires_at: datetime | None = None
    barcode: str = Field(min_length=1, max_length=500)
    quantity: int | None = Field(default=None, ge=1, le=5000)
    confirm_supplier_reassignment: bool = False
    confirm_direct_receiving_assignment: bool = False


class SupplierReceivingInvoiceServiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(min_length=1, max_length=160)
    unit_price_halalas: int = Field(gt=0, le=100_000_000_000)
    add_to_product: bool = False


class SupplierReceivingInvoiceLineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    piece_ids: list[str] = Field(min_length=1, max_length=5000)
    product_unit_price_halalas: int = Field(ge=0, le=100_000_000_000)
    services: list[SupplierReceivingInvoiceServiceRequest] = Field(
        max_length=200,
    )


class SupplierReceivingSessionCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str | None = Field(default=None, pattern=REQUEST_PATTERN)
    close_fence: int | None = Field(default=None, ge=0, strict=True)

    accounting_date: date | None = None
    purchase_tax: PurchaseTax | None = None

    confirmed_total_halalas: int | None = Field(default=None, gt=0, le=9_007_199_254_740_991, strict=True)
    expected_supplier_id: str | None = Field(default=None, min_length=1, max_length=160)

    note: str | None = Field(default=None, max_length=1000)
    invoice_lines: list[SupplierReceivingInvoiceLineRequest] = Field(
        default_factory=list,
        max_length=5000,
    )


class SupplierReceivingSessionCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=1000)


class SupplierReceivingPieceRemoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    barcode: str = Field(min_length=1, max_length=500)
    expected_event_id: str = Field(min_length=1, max_length=160)


class SupplierInvoiceShareConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _actor_name(user: dict[str, Any]) -> str:
    return _text(
        user.get("_mobile_actor_name")
        or user.get("_mobile_actor_email")
        or user.get("name")
        or user.get("email")
    )

def _share_evidence_signature_matches(content_type: str, content: bytes) -> bool:
    if content_type == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff")
    if content_type == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/webp":
        return (
            len(content) >= 12
            and content.startswith(b"RIFF")
            and content[8:12] == b"WEBP"
        )
    return False


def _supplier_invoice_filename(invoice: dict[str, Any]) -> str:
    supplier = _text(
        (invoice.get("supplier_snapshot") or {}).get("company_name")
    ) or "مورد"
    number = _text(invoice.get("invoice_number") or invoice.get("id")) or "فاتورة"
    raw = f"فاتورة-{supplier}-{number}.pdf"
    return "".join(
        "-" if character in {'/', '\\', ':', '*', '?', '"', '<', '>', '|', '\r', '\n'} else character
        for character in raw
    )


def supplier_piece_product_charge_eligible(piece: dict[str, Any]) -> bool:
    """Charge the physical product once, even when services span suppliers."""
    if piece.get("stock_service_only") or piece.get("supplier_receiving_history"):
        return False
    return not any(
        _service_is_complete(row) and _text(row.get("supplier_invoice_id"))
        for row in (piece.get("services") or [])
    )


def _halalas(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _positive_quantity(value: Any) -> Decimal:
    try:
        quantity = Decimal(str(value or 1))
    except (InvalidOperation, TypeError, ValueError):
        quantity = Decimal("1")
    if not quantity.is_finite() or quantity <= 0:
        return Decimal("1")
    return quantity


def _service_is_complete(service: dict[str, Any]) -> bool:
    if _text(service.get("status")).casefold() == "completed":
        return True
    required = _positive_quantity(service.get("required_quantity"))
    try:
        completed = Decimal(str(service.get("completed_quantity") or 0))
    except (InvalidOperation, TypeError, ValueError):
        completed = Decimal("0")
    return completed.is_finite() and completed >= required


def _service_is_invoice_eligible(service: dict[str, Any]) -> bool:
    """Expose only customer-selected or explicitly permanent invoice services."""
    source = _text(service.get("source")).casefold()
    return bool(
        service.get("customer_selected") is True
        or service.get("supplier_invoice_required") is True
        or source == "option"
        or source in {
            PERMANENT_SUPPLIER_SERVICE_SOURCE,
            "supplier_receiving_addition",
        }
    )


def supplier_piece_invoice_services(
    piece: dict[str, Any],
    session: dict[str, Any],
    service_catalog: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return pending product services that the selected supplier can perform.

    Product groups are already expanded into individual services on the piece,
    so the invoice never stores a group as one opaque charge.
    """
    service_catalog = service_catalog or {}
    supplier_links = {
        _text(row.get("service_id")): row
        for row in (
            (session.get("supplier_snapshot") or {}).get("service_links") or []
        )
        if _text(row.get("service_id"))
    }
    result: list[dict[str, Any]] = []
    for raw in piece.get("services") or []:
        service_id = _text(raw.get("service_id"))
        if not service_id:
            continue
        if not _service_is_invoice_eligible(raw):
            continue
        if _service_is_complete(raw):
            continue
        catalog = service_catalog.get(service_id) or {}
        supplier_link = supplier_links.get(service_id) or {}
        reference_halalas = _halalas(
            catalog.get("unit_cost")
            if catalog.get("unit_cost") not in (None, "")
            else (
                raw.get("reference_unit_cost")
                if raw.get("reference_unit_cost") not in (None, "")
                else supplier_link.get("unit_cost")
            )
        )
        result.append({
            "service_id": service_id,
            "service_name": _text(
                catalog.get("name")
                or raw.get("service_name")
                or supplier_link.get("service_name")
            ) or service_id,
            "service_code": _text(
                catalog.get("code")
                or raw.get("service_code")
                or supplier_link.get("service_code")
            ) or None,
            "unit": _text(
                catalog.get("unit")
                or raw.get("unit")
                or supplier_link.get("unit")
            ) or "job",
            "required_quantity": float(_positive_quantity(
                raw.get("required_quantity")
            )),
            "reference_unit_price_halalas": reference_halalas,
            "reference_price_complete": reference_halalas is not None,
            "linked_to_product": True,
            "eligibility_source": _text(raw.get("source")) or "product",
            "eligibility_condition": dict(raw.get("condition") or {}) or None,
            "customer_selected": bool(
                raw.get("customer_selected") is True
                or _text(raw.get("source")).casefold() == "option"
            ),
            "supplier_invoice_required": bool(
                raw.get("supplier_invoice_required") is True
            ),
            "add_to_product": False,
        })
    return result


def supplier_piece_reference_price(piece: dict[str, Any]) -> dict[str, Any]:
    """Calculate one piece's suggested supplier price from its service plan."""
    total_halalas = 0
    missing_service_ids: list[str] = []
    services = list(piece.get("services") or [])
    for service in services:
        unit_cost_halalas = _halalas(service.get("reference_unit_cost"))
        service_id = _text(service.get("service_id"))
        try:
            quantity = Decimal(str(service.get("required_quantity") or 1))
        except (InvalidOperation, TypeError, ValueError):
            quantity = Decimal("1")
        if not quantity.is_finite() or quantity <= 0:
            quantity = Decimal("1")
        if unit_cost_halalas is None:
            missing_service_ids.append(service_id)
            continue
        total_halalas += int(
            (Decimal(unit_cost_halalas) * quantity).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP,
            )
        )
    return {
        "reference_unit_price_halalas": total_halalas,
        "reference_price_complete": bool(services) and not missing_service_ids,
        "missing_price_service_ids": missing_service_ids,
    }


def _invoice_group_key(scan: dict[str, Any]) -> tuple[Any, ...]:
    invoice_services = scan.get("invoice_services")
    scan_services = (
        invoice_services
        if isinstance(invoice_services, list)
        else scan.get("services")
    ) or []
    services = tuple(sorted(
        (
            _text(service.get("service_id")),
            str(_positive_quantity(service.get("required_quantity"))),
            int(
                service.get("reference_unit_price_halalas")
                if service.get("reference_unit_price_halalas") is not None
                else _halalas(service.get("unit_cost")) or 0
            ),
        )
        for service in scan_services
        if _text(service.get("service_id"))
    ))
    return (
        _text(scan.get("product_id")),
        _text(scan.get("sku")),
        _text(scan.get("product_name")).casefold(),
        bool(scan.get("product_charge_eligible", True)),
        int(scan.get("reference_product_unit_price_halalas") or 0),
        int(scan.get("reference_product_option_cost_halalas") or 0),
        tuple(_text(c.get("id")) for c in scan.get("product_choice_targets") or []),
        services,
    )


def _supplier_invoice_display_service_key(
    service: dict[str, Any],
) -> tuple[Any, ...]:
    return (
        _text(service.get("service_id")),
        _text(service.get("service_name")).casefold(),
        _text(service.get("service_code")).casefold(),
        _text(service.get("unit")).casefold(),
        str(_positive_quantity(service.get("quantity_per_piece"))),
        int(service.get("reference_unit_price_halalas") or 0),
        int(service.get("unit_price_halalas") or 0),
        bool(service.get("added_to_product")),
    )


def _supplier_invoice_display_line_key(
    line: dict[str, Any],
) -> tuple[Any, ...]:
    services = tuple(sorted(
        _supplier_invoice_display_service_key(service)
        for service in (line.get("services") or [])
    ))
    return (
        _text(line.get("product_id")),
        _text(line.get("sku")).casefold(),
        _text(line.get("variant_id")),
        bool(line.get("product_charge_eligible", True)),
        int(line.get("reference_product_unit_price_halalas") or 0),
        int(line.get("product_unit_price_halalas") or 0),
        services,
    )


def group_supplier_invoice_lines_for_display(
    lines: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group cost-identical invoice lines while preserving physical piece ids."""
    grouped: list[dict[str, Any]] = []
    by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    before_total = sum(int(line.get("total_halalas") or 0) for line in lines)
    before_piece_ids = [
        _text(piece_id)
        for line in lines
        for piece_id in (line.get("piece_ids") or [])
        if _text(piece_id)
    ]
    for source in lines:
        key = _supplier_invoice_display_line_key(source)
        target = by_key.get(key)
        if target is None:
            target = {
                **source,
                "piece_ids": [
                    _text(piece_id)
                    for piece_id in (source.get("piece_ids") or [])
                    if _text(piece_id)
                ],
                "services": [
                    dict(service)
                    for service in (source.get("services") or [])
                ],
            }
            by_key[key] = target
            grouped.append(target)
            continue
        target["quantity"] = int(target.get("quantity") or 0) + int(source.get("quantity") or 0)
        target["product_total_halalas"] = int(target.get("product_total_halalas") or 0) + int(source.get("product_total_halalas") or 0)
        target["services_total_halalas"] = int(target.get("services_total_halalas") or 0) + int(source.get("services_total_halalas") or 0)
        target["total_halalas"] = int(target.get("total_halalas") or 0) + int(source.get("total_halalas") or 0)
        target["piece_ids"].extend(
            _text(piece_id)
            for piece_id in (source.get("piece_ids") or [])
            if _text(piece_id)
        )
        if not _text(target.get("selected_image_url")) and _text(source.get("selected_image_url")):
            target["selected_image_url"] = source.get("selected_image_url")
        service_targets = {
            _supplier_invoice_display_service_key(service): service
            for service in target.get("services") or []
        }
        for incoming in source.get("services") or []:
            service_key = _supplier_invoice_display_service_key(incoming)
            current = service_targets.get(service_key)
            if current is None:
                raise RuntimeError("supplier_invoice_display_group_service_mismatch")
            current["total_quantity"] = float(
                Decimal(str(current.get("total_quantity") or 0))
                + Decimal(str(incoming.get("total_quantity") or 0))
            )
            current["total_halalas"] = int(current.get("total_halalas") or 0) + int(incoming.get("total_halalas") or 0)
    for index, line in enumerate(grouped, start=1):
        line["line_number"] = index
    after_total = sum(int(line.get("total_halalas") or 0) for line in grouped)
    after_piece_ids = [
        _text(piece_id)
        for line in grouped
        for piece_id in (line.get("piece_ids") or [])
        if _text(piece_id)
    ]
    if before_total != after_total:
        raise RuntimeError("supplier_invoice_display_group_total_changed")
    if sorted(before_piece_ids) != sorted(after_piece_ids):
        raise RuntimeError("supplier_invoice_display_group_piece_identity_changed")
    return grouped


def build_supplier_receiving_invoice(
    *,
    session: dict[str, Any],
    scans: list[dict[str, Any]],
    requested_lines: list[SupplierReceivingInvoiceLineRequest],
    saved_at: datetime,
    permissions: set[str] | None = None,
    service_catalog: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate the scanned set and build the one Mezan 2 supplier invoice."""
    permissions = permissions or set()
    service_catalog = service_catalog or {}
    scans_by_piece = {
        _text(scan.get("piece_id")): scan
        for scan in scans
        if _text(scan.get("piece_id"))
    }
    requested_piece_ids: list[str] = []
    public_lines: list[dict[str, Any]] = []
    price_changes: list[dict[str, Any]] = []
    added_product_services: list[dict[str, Any]] = []
    supplier_service_ids = {
        _text(row.get("service_id"))
        for row in (
            (session.get("supplier_snapshot") or {}).get("service_links") or []
        )
        if _text(row.get("service_id"))
    }
    for line_number, line in enumerate(requested_lines, start=1):
        piece_ids = [_text(piece_id) for piece_id in line.piece_ids if _text(piece_id)]
        if len(piece_ids) != len(line.piece_ids) or len(set(piece_ids)) != len(piece_ids):
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_invoice_duplicate_piece"},
            )
        line_scans = [scans_by_piece.get(piece_id) for piece_id in piece_ids]
        if any(scan is None for scan in line_scans):
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_invoice_piece_mismatch"},
            )
        group_keys = {_invoice_group_key(scan or {}) for scan in line_scans}
        if len(group_keys) != 1:
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_invoice_group_mismatch"},
            )
        first = line_scans[0] or {}
        quantity = len(piece_ids)
        product_charge_eligible = bool(
            first.get("product_charge_eligible", True)
        )
        reference_product_price_source = _text(
            first.get("reference_product_price_source")
        ) or "missing"
        reference_product_price_complete = bool(
            first.get("reference_product_price_complete")
        )
        reference_product_is_mezan = bool(
            reference_product_price_complete
            and (reference_product_price_source in MEZAN_V2_COST_SOURCES or (reference_product_price_source == "mezan_v2_choice" and first.get("product_choice_targets")))
        )
        # Supplier invoices are a Mezan cost-authority boundary. Historical
        # scans that still carry a Salla fallback are treated as missing, not
        # as an accepted product price.
        reference_product_halalas = (
            int(first.get("reference_product_unit_price_halalas") or 0)
            if reference_product_is_mezan
            else 0
        )
        reference_option_halalas = (
            int(first.get("reference_product_option_cost_halalas") or 0)
            if reference_product_is_mezan
            else 0
        )
        requested_product_halalas = int(line.product_unit_price_halalas)
        if (
            product_charge_eligible
            and not reference_product_is_mezan
            and requested_product_halalas == 0
        ):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "supplier_receiving_mezan_product_price_required",
                    "line_number": line_number,
                    "product_id": _text(first.get("product_id")) or None,
                    "product_name": _text(first.get("product_name")) or "منتج",
                    "price_authority": "mezan_v2",
                },
            )
        if not product_charge_eligible and requested_product_halalas != 0:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "supplier_receiving_product_already_charged",
                    "line_number": line_number,
                },
            )
        choice_change = {}
        if product_charge_eligible and requested_product_halalas != reference_product_halalas:
            choice_change = _choice_price_change(first, requested_product_halalas, reference_product_halalas)
        if not choice_change and requested_product_halalas < reference_option_halalas:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "supplier_receiving_product_price_below_option_cost",
                    "line_number": line_number,
                    "option_cost_halalas": reference_option_halalas,
                },
            )
        if (
            requested_product_halalas != reference_product_halalas
            and EDIT_PRODUCT_PRICE_PERMISSION not in permissions
        ):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "supplier_receiving_price_permission_required",
                    "permission": EDIT_PRODUCT_PRICE_PERMISSION,
                    "line_number": line_number,
                },
            )
        if requested_product_halalas != reference_product_halalas:
            price_changes.append({
                "change_type": "product_price",
                **choice_change,
                "line_number": line_number,
                "product_id": _text(first.get("product_id")) or None,
                "product_name": _text(first.get("product_name")) or "منتج",
                "variant_id": _text(first.get("variant_id")) or None,
                "sku": _text(first.get("sku")) or None,
                "before_halalas": reference_product_halalas,
                "after_halalas": requested_product_halalas,
                "reference_option_cost_halalas": reference_option_halalas,
                "before_base_halalas": max(
                    0, reference_product_halalas - reference_option_halalas
                ),
                "after_base_halalas": max(
                    0, (reference_product_halalas if choice_change else requested_product_halalas) - reference_option_halalas
                ),
            })

        eligible_maps: list[dict[str, dict[str, Any]]] = []
        for scan in line_scans:
            rows = list((scan or {}).get("invoice_services") or [])
            if not rows:
                rows = supplier_piece_invoice_services(
                    scan or {},
                    session,
                    service_catalog,
                )
            eligible_maps.append({
                _text(row.get("service_id")): row
                for row in rows
                if _text(row.get("service_id"))
            })
        common_service_ids = (
            set.intersection(*(set(row) for row in eligible_maps))
            if eligible_maps
            else set()
        )
        requested_service_ids = [_text(row.service_id) for row in line.services]
        if (
            any(not service_id for service_id in requested_service_ids)
            or len(requested_service_ids) != len(set(requested_service_ids))
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "supplier_receiving_invoice_duplicate_service",
                    "line_number": line_number,
                },
            )

        service_lines: list[dict[str, Any]] = []
        services_total_halalas = 0
        for requested_service in line.services:
            service_id = _text(requested_service.service_id)
            existing = service_id in common_service_ids
            is_addition = not existing
            if is_addition:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "supplier_receiving_service_add_via_product_required",
                        "service_id": service_id,
                        "line_number": line_number,
                    },
                )
            else:
                reference_row = eligible_maps[0][service_id]
                required_quantity = _positive_quantity(
                    reference_row.get("required_quantity")
                )

            reference_service_halalas = reference_row.get(
                "reference_unit_price_halalas"
            )
            if reference_service_halalas is None:
                reference_service_halalas = _halalas(reference_row.get("unit_cost"))
            reference_service_halalas = int(reference_service_halalas or 0)
            requested_service_halalas = int(requested_service.unit_price_halalas)
            if (
                requested_service_halalas != reference_service_halalas
                and EDIT_SERVICE_PRICE_PERMISSION not in permissions
            ):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "supplier_receiving_price_permission_required",
                        "permission": EDIT_SERVICE_PRICE_PERMISSION,
                        "service_id": service_id,
                        "line_number": line_number,
                    },
                )
            if requested_service_halalas != reference_service_halalas:
                price_changes.append({
                    "change_type": "service_price",
                    "line_number": line_number,
                    "product_id": _text(first.get("product_id")) or None,
                    "service_id": service_id,
                    "service_name": _text(
                        reference_row.get("service_name")
                        or reference_row.get("name")
                    ) or service_id,
                    "before_halalas": reference_service_halalas,
                    "after_halalas": requested_service_halalas,
                })
            service_total = int(
                (
                    Decimal(requested_service_halalas)
                    * required_quantity
                    * Decimal(quantity)
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
            services_total_halalas += service_total
            service_lines.append({
                "service_id": service_id,
                "service_name": _text(
                    reference_row.get("service_name")
                    or reference_row.get("name")
                ) or service_id,
                "service_code": _text(
                    reference_row.get("service_code")
                    or reference_row.get("code")
                ) or None,
                "unit": _text(reference_row.get("unit")) or "job",
                "quantity_per_piece": float(required_quantity),
                "total_quantity": float(required_quantity * Decimal(quantity)),
                "reference_unit_price_halalas": reference_service_halalas,
                "unit_price_halalas": requested_service_halalas,
                "total_halalas": service_total,
                "added_to_product": is_addition,
            })

        product_total_halalas = quantity * requested_product_halalas
        total_halalas = product_total_halalas + services_total_halalas
        public_lines.append({
            "line_number": line_number,
            "product_id": _text(first.get("product_id")) or None,
            "product_name": _text(first.get("product_name")) or "منتج",
            "selected_image_url": _text(first.get("selected_image_url")) or None,
            "sku": _text(first.get("sku")) or None,
            "variant_id": _text(first.get("variant_id")) or None,
            "product_charge_eligible": product_charge_eligible,
            "product_price_authority": "mezan_v2",
            "reference_product_price_complete": (
                reference_product_is_mezan
                if product_charge_eligible
                else True
            ),
            "reference_product_price_source": (
                reference_product_price_source
                if product_charge_eligible
                else "previous_supplier_invoice"
            ),
            "quantity": quantity,
            "reference_product_unit_price_halalas": reference_product_halalas,
            "product_unit_price_halalas": requested_product_halalas,
            "product_total_halalas": product_total_halalas,
            "services_total_halalas": services_total_halalas,
            "total_halalas": total_halalas,
            "piece_ids": piece_ids,
            "services": service_lines,
        })
        requested_piece_ids.extend(piece_ids)

    expected_piece_ids = set(scans_by_piece)
    if (
        len(requested_piece_ids) != len(set(requested_piece_ids))
        or set(requested_piece_ids) != expected_piece_ids
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_invoice_piece_mismatch"},
        )

    public_lines = group_supplier_invoice_lines_for_display(public_lines)
    subtotal_halalas = sum(line["total_halalas"] for line in public_lines)
    if subtotal_halalas <= 0:
        raise HTTPException(
            status_code=422,
            detail={"code": "supplier_receiving_invoice_total_required"},
        )
    unique_additions: list[dict[str, Any]] = []
    seen_additions: set[tuple[str, str]] = set()
    for addition in added_product_services:
        key = (
            _text(addition.get("product_id")),
            _text(addition.get("service_id")),
        )
        if key in seen_additions:
            continue
        seen_additions.add(key)
        unique_additions.append(addition)
    return {
        "reference": _text(session.get("reference")),
        "status": "draft",
        "currency": "SAR",
        "line_count": len(public_lines),
        "piece_count": len(expected_piece_ids),
        "subtotal_halalas": subtotal_halalas,
        "total_halalas": subtotal_halalas,
        "lines": public_lines,
        "saved_at": saved_at,
        "price_changes": price_changes,
        "added_product_services": unique_additions,
        "financial_invoice_created": False,
        "liability_created": False,
        "mezan_only": True,
    }


def _session_reference(now: datetime, session_id: str) -> str:
    local_date = now.astimezone(riyadh_now_aware().tzinfo).strftime("%Y%m%d")
    return f"SR-{local_date}-{session_id[-6:].upper()}"


def _public_piece(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        key: value
        for key, value in row.items()
        if key not in {"_id", "user_id", "image_b64"}
    }


def _public_session(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "id": _text(row.get("id")),
        "reference": _text(row.get("reference")),
        "status": _text(row.get("status")),
        "supplier": dict(row.get("supplier_snapshot") or {}),
        "supplier_id": row.get("supplier_id"),
        "financial_integrity_verified": row.get("financial_integrity_verified"),
        "supplier_context_only": False,
        "supplier_operational_linked": True,
        "supplier_service_link_status": _text(row.get("supplier_service_link_status"))
        or "catalog_linked",
        "opened_by": _text(row.get("opened_by")),
        "opened_by_name": _text(row.get("opened_by_name")),
        "opened_at": row.get("opened_at"),
        "closed_by": _text(row.get("closed_by")) or None,
        "closed_by_name": _text(row.get("closed_by_name")) or None,
        "closed_at": row.get("closed_at"),
        "note": _text(row.get("note")) or None,
        "close_note": _text(row.get("close_note")) or None,
        "cancelled_by": _text(row.get("cancelled_by")) or None,
        "cancelled_by_name": _text(row.get("cancelled_by_name")) or None,
        "cancelled_at": row.get("cancelled_at"),
        "cancel_note": _text(row.get("cancel_note")) or None,
        "cancelled_piece_count": int(row.get("cancelled_piece_count") or 0),
        "scan_count": int(row.get("scan_count") or 0),
        "order_numbers": list(row.get("order_numbers") or []),
        "file_numbers": list(row.get("file_numbers") or []),
        "preparation_employee_ids": list(row.get("preparation_employee_ids") or []),
        "last_scanned_at": row.get("last_scanned_at"),
        "operational_invoice": dict(row.get("operational_invoice") or {}) or None,
        "supplier_invoice": dict(row.get("supplier_invoice") or {}) or None,
        "financial_invoice_created": bool(row.get("financial_invoice_created")),
        "liability_created": bool(row.get("liability_created")),
        "experiment_mode": bool(row.get("experiment_mode")),
        "experiment_run_id": _text(row.get("experiment_run_id")) or None,
        "experiment_generation": int(row.get("experiment_generation") or 0) or None,
        "financial_writes_allowed": row.get("financial_writes_allowed") is not False,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }


def _catalog_session_view(
    row: dict[str, Any],
    *,
    context: dict[str, Any],
) -> dict[str, Any] | None:
    """Personal history must not expose another employee's invoice."""
    if _text(row.get("opened_by")) != _text(context.get("actor_id")):
        return None
    public = _public_session(row)
    if not public:
        return None
    invoice = public.get("supplier_invoice")
    if isinstance(invoice, dict):
        invoice["can_manage_share"] = bool(
            context.get("is_owner")
            or _text(row.get("opened_by")) == _text(context.get("actor_id"))
        )
        invoice["created_by_name"] = (
            _text(row.get("opened_by_name"))
            or _text(row.get("closed_by_name"))
            or None
        )
    return public


def _catalog_session_view(
    row: dict[str, Any],
    *,
    context: dict[str, Any],
) -> dict[str, Any] | None:
    """Personal history must not expose another employee's invoice."""
    if _text(row.get("opened_by")) != _text(context.get("actor_id")):
        return None
    public = _public_session(row)
    if not public:
        return None
    invoice = public.get("supplier_invoice")
    if isinstance(invoice, dict):
        invoice["can_manage_share"] = bool(
            context.get("is_owner")
            or _text(row.get("opened_by")) == _text(context.get("actor_id"))
        )
        invoice["created_by_name"] = (
            _text(row.get("opened_by_name"))
            or _text(row.get("closed_by_name"))
            or None
        )
    return public


def _public_supplier_invoice(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    public = {
        key: value
        for key, value in row.items()
        if key not in {"_id", "user_id"}
    }
    evidence_id = _text(public.get("share_evidence_id"))
    public["share_evidence_url"] = (
        f"/api/supplier-receiving-v1/invoices/{_text(row.get('id'))}/share-evidence"
        if evidence_id
        else None
    )
    return public


@profiled("invoice_read")
async def _supplier_invoice_for_viewer(
    db: Any,
    *,
    context: dict[str, Any],
    invoice_id: str,
    projection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Employees read only their own invoices, including PDF and evidence.

    Genuine owner administration remains available. Native employee identity
    is restored by _actor_context before this query is constructed.
    """
    query: dict[str, Any] = {"user_id": context["merchant_id"], "id": _text(invoice_id)}
    if not context["is_owner"]:
        if not _text(context.get("actor_id")):
            raise HTTPException(status_code=403, detail={"code": "supplier_invoice_actor_required"})
        if not _text(context.get("actor_id")):
            raise HTTPException(status_code=403, detail={"code": "supplier_invoice_actor_required"})
        query["supplier_approved_by"] = context["actor_id"]
    fields = dict(projection or {"_id": 0})
    if any(value == 1 for value in fields.values()):
        fields["supplier_approved_by"] = 1
    row = await db[SUPPLIER_INVOICES].find_one(query, fields)
    if not row or (not context["is_owner"] and _text(row.get("supplier_approved_by")) != context["actor_id"]):
        raise HTTPException(status_code=404, detail={"code": "supplier_invoice_not_found"})
    return row


async def _supplier_invoice_for_actor(
    db: Any,
    *,
    context: dict[str, Any],
    invoice_id: str,
    projection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return an invoice only when this actor may mutate its share workflow."""
    row = await _supplier_invoice_for_viewer(
        db,
        context=context,
        invoice_id=invoice_id,
        projection=projection,
    )
    if (
        not context["is_owner"]
        and _text(row.get("supplier_approved_by")) != context["actor_id"]
    ):
        raise HTTPException(
            status_code=403,
            detail={"code": "supplier_invoice_owner_required"},
        )
    return row


def piece_scan_blocker(piece: dict[str, Any]) -> dict[str, Any] | None:
    if piece.get("bundle_supplier_retired"):
        return {"code": "bundle_supplier_parent_retired", "message": "استُبدلت هذه القطعة بقطع البكج؛ استخدم باركود كل قطعة."}
    """Return an explicit fail-closed reason for a non-receivable piece."""
    status = _text(piece.get("status")) or PIECE_STATUS_ASSIGNED
    if status == PIECE_STATUS_RECEIVED or piece.get("received_at"):
        history = list(piece.get("supplier_receiving_history") or [])
        last_receipt = history[-1] if history and isinstance(history[-1], dict) else {}
        received_at = last_receipt.get("received_at") or piece.get("received_at")
        if hasattr(received_at, "isoformat"):
            received_at = received_at.isoformat()
        return {
            "code": "supplier_piece_already_received",
            "message": "تم استلام هذه القطعة سابقًا؛ لم تُسجّل مرة ثانية.",
            "received_at": received_at,
            "received_by_name": _text(last_receipt.get("received_by_name"))
            or _text(piece.get("received_by_name")) or None,
            "supplier_name": _text(last_receipt.get("supplier_name"))
            or _text(piece.get("supplier_name")) or None,
            "invoice_id": _text(last_receipt.get("invoice_id")) or None,
            "session_reference": _text(last_receipt.get("session_reference"))
            or _text(piece.get("supplier_receiving_reference")) or None,
            "receipt_scope": "previous_invoice" if last_receipt else "previous_receipt",
        }
    if status in ELIGIBLE_PIECE_STATUSES:
        return None
    if status == PIECE_STATUS_BLOCKED:
        return {
            "code": "supplier_piece_blocked",
            "message": _text(piece.get("block_reason"))
            or "القطعة متوقفة ولا يمكن استلامها حتى معالجة سبب التوقف.",
            "reason": _text(piece.get("block_reason")) or None,
        }
    if status == PIECE_STATUS_CANCELLED:
        return {
            "code": "supplier_piece_cancelled",
            "message": _text(piece.get("cancellation_reason"))
            or "القطعة ملغاة ولا يمكن استلامها.",
            "reason": _text(piece.get("cancellation_reason")) or None,
        }
    if status == PIECE_STATUS_ASSIGNED:
        return {
            "code": "supplier_piece_not_started",
            "message": "ابدأ ملف التجهيز أولًا قبل استلام القطعة من المورد.",
        }
    return {
        "code": "supplier_piece_status_not_receivable",
        "message": "حالة القطعة الحالية لا تسمح بالاستلام.",
        "status": status,
    }


def _receiving_piece_scan_blocker(
    piece: dict[str, Any], *, allow_direct_assignment: bool = False,
) -> dict[str, Any] | None:
    """Only optional, supplier-unassigned draft offers may start an assigned piece."""
    blocker = piece_scan_blocker(piece)
    if (
        allow_direct_assignment
        and blocker
        and blocker.get("code") == "supplier_piece_not_started"
        and _text(piece.get("status")) == PIECE_STATUS_ASSIGNED
        and not _text(piece.get("active_hold_id"))
    ):
        return None
    return blocker


def supplier_invoice_experiment_run_id(
    scans: list[dict[str, Any]],
) -> str | None:
    """Return one experiment run id, rejecting mixed real/test invoices."""
    run_ids = {
        _text(row.get("experiment_run_id"))
        for row in scans
        if _text(row.get("experiment_run_id"))
    }
    experiment_markers = {
        bool(row.get("experiment_mode") or _text(row.get("experiment_run_id")))
        for row in scans
    }
    if len(run_ids) > 1 or len(experiment_markers) > 1:
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_experiment_mode_mismatch"},
        )
    if experiment_markers == {True} and not run_ids:
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_experiment_run_missing"},
        )
    return next(iter(run_ids), None)


def supplier_piece_service_blocker(
    piece: dict[str, Any],
    session: dict[str, Any],
    *,
    allow_service_addition: bool = False,
) -> dict[str, Any] | None:
    """Supplier services are optional; product receipt can be invoiced alone.

    Service eligibility is enforced only for a service the employee explicitly
    selects. A product-linked service that the customer did not choose must not
    block scanning or force itself into the supplier invoice.
    """
    del piece, session, allow_service_addition
    return None


def supplier_receipt_piece_patch(
    *,
    session: dict[str, Any],
    actor: dict[str, Any],
    piece_id: str,
    barcode: str,
    received_at: datetime,
) -> dict[str, Any]:
    """Reserve a piece in the draft without recording supplier completion."""
    return {
        "execution_status": "supplier_receiving_draft",
        "supplier_receiving_session_id": _text(session.get("id")),
        "supplier_receiving_reference": _text(session.get("reference")),
        "supplier_receiving_scanned_barcode": _text(barcode),
        # An open draft can release and re-scan the same physical piece. Each
        # attempt needs its own event identity while the cancelled event remains
        # in the audit log. Lost-response retries resolve by client_request_id.
        "receipt_event_id": uuid.uuid4().hex,
        "updated_at": received_at,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }


def supplier_partial_receipt_assignment_patch(
    *,
    piece: dict[str, Any],
    session: dict[str, Any],
    actor: dict[str, Any],
    assigned_at: datetime,
) -> dict[str, Any]:
    """Assign a partially received piece to the current supplier at scan time.

    A previous supplier invoice already owns the one-time product cost. The next
    supplier is only completing a remaining service, so opening its receiving
    session and scanning the same piece is the assignment action. No second
    supplier dispatch file and no reassignment confirmation are required.
    """
    if _text(piece.get("supplier_dispatch_status")) != DISPATCH_STATUS_PARTIAL:
        return {}
    if not list(piece.get("supplier_receiving_history") or []):
        return {}
    supplier = dict(session.get("supplier_snapshot") or {})
    supplier_id = _text(supplier.get("id")) or _text(session.get("supplier_id"))
    previous_supplier_id = _text(piece.get("supplier_id"))
    if not supplier_id or supplier_id == previous_supplier_id:
        return {}
    return {
        "supplier_id": supplier_id,
        "supplier_name": _text(supplier.get("company_name")) or "المورد الحالي",
        "supplier_assignment_mode": "direct_at_partial_receipt",
        "supplier_assigned_at_receipt": True,
        "supplier_assigned_from_id": previous_supplier_id or None,
        "supplier_assigned_from_name": _text(piece.get("supplier_name")) or None,
        "supplier_assigned_at": assigned_at,
        "supplier_assigned_by_id": _text(actor.get("id")) or None,
        "supplier_assigned_by_name": _actor_name(actor) or None,
        "supplier_assignment_session_id": _text(session.get("id")) or None,
    }


def supplier_receipt_previous_piece_state(piece: dict[str, Any]) -> dict[str, Any]:
    """Capture only fields changed by a supplier scan so cancel can restore them."""
    present_fields = [field for field in RECEIPT_PIECE_FIELDS if field in piece]
    return {
        "previous_piece_state": {
            field: piece.get(field)
            for field in present_fields
        },
        "previous_piece_present_fields": present_fields,
    }


def supplier_receipt_piece_rollback_update(
    scan_event: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Build an exact inverse of the fields changed by one supplier scan."""
    state = scan_event.get("previous_piece_state")
    present_fields = scan_event.get("previous_piece_present_fields")
    if not isinstance(state, dict) or not isinstance(present_fields, list):
        raise ValueError("supplier_receiving_cancel_rollback_unavailable")
    allowed = set(RECEIPT_PIECE_FIELDS)
    present = {
        _text(field)
        for field in present_fields
        if _text(field) in allowed
    }
    update: dict[str, dict[str, Any]] = {
        "$set": {
            field: state.get(field)
            for field in present
        },
        "$unset": {
            field: ""
            for field in RECEIPT_PIECE_FIELDS
            if field not in present
        },
    }
    if not update["$set"]:
        update.pop("$set")
    if not update["$unset"]:
        update.pop("$unset")
    return update


@profiled("service_catalog")
async def _supplier_service_catalog(
    db: Any,
    *,
    user_id: str,
    session: dict[str, Any],
    mongo_session: Any = None,
) -> dict[str, dict[str, Any]]:
    """Return the active merchant service catalogue.

    Supplier-to-service assignment is operational context only. It must not
    hide a customer-selected service or prevent an authorised employee from
    adding a new permanent service to the product.
    """
    del session
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    rows = await db[RESOURCES].find(
        {
            "user_id": user_id,
            "kind": "service",
            "track_inventory": {"$ne": True},
            "status": {"$ne": "inactive"},
        },
        {
            "_id": 0,
            "id": 1,
            "name": 1,
            "code": 1,
            "unit": 1,
            "unit_cost": 1,
        },
        **kwargs,
    ).sort("name", 1).to_list(5000)
    return {
        _text(row.get("id")): dict(row)
        for row in rows
        if _text(row.get("id"))
    }


def supplier_mezan_product_reference_price(
    *,
    piece: dict[str, Any],
    profile: dict[str, Any] | None,
) -> dict[str, Any]:
    """Resolve a supplier-invoice product price from Mezan V2 only.

    Salla cost remains available to profitability calculations elsewhere, but
    it is never an authority for a supplier payable. An absent Mezan base or
    variant cost is returned as missing so an authorised employee must record
    the real supplier price in Mezan before approval.
    """
    amount, source = resolve_base_unit_cost(
        {
            "variant_id": piece.get("variant_id") or piece.get("salla_variant_id"),
            "sku": piece.get("sku"),
        },
        profile or {},
        {},  # Deliberately disable every Salla product/variant fallback.
    )
    if source not in MEZAN_V2_COST_SOURCES:
        amount = None
        source = "missing"
    amount_halalas = _halalas(amount)
    return {
        "reference_product_unit_price_halalas": int(amount_halalas or 0),
        "reference_product_price_complete": amount_halalas is not None,
        "reference_product_price_source": source,
        "product_price_authority": "mezan_v2",
        "salla_price_fallback_allowed": False,
    }


def _supplier_piece_options(piece: dict[str, Any]) -> dict[str, Any]:
    options = piece.get("product_options_snapshot")
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise HTTPException(422, detail={"code": "supplier_receiving_options_invalid"})
    return options


def _supplier_piece_option_tokens(piece: dict[str, Any]) -> set[tuple[str, str]]:
    normalized: dict[str, Any] = {}
    for row in (
        piece.get("service_specifications_snapshot")
        or piece.get("specifications_snapshot")
        or []
    ):
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name") or row.get("label") or row.get("title"))
        value = _text(row.get("value") or row.get("answer") or row.get("text"))
        if name and value:
            normalized[name] = value
    for name, value in _supplier_piece_options(piece).items():
        label = _text(name)
        if label and value not in (None, ""):
            normalized[label] = value
    return selected_option_tokens({"options_normalized": normalized})


def _supplier_option_binding_matches(
    binding: dict[str, Any],
    tokens: set[tuple[str, str]],
) -> bool:
    if _text(binding.get("value_id")) != OPTION_LEVEL_VALUE_ID:
        return binding_matches(binding, tokens)
    option_id = _text(binding.get("option_id"))
    option_name = _text(binding.get("option_name")).casefold()
    return any(
        (option_id and left == f"id:{option_id}")
        or (option_name and left == f"name:{option_name}")
        for left, _right in tokens
    )


def _supplier_piece_option_signature(
    piece: dict[str, Any],
) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(_supplier_piece_option_tokens(piece)))


async def _supplier_live_piece_services(
    db: Any,
    *,
    user_id: str,
    piece: dict[str, Any],
    mongo_session: Any = None,
) -> list[dict[str, Any]]:
    if piece.get("bundle_supplier_reference") is not None:
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        await validate_supplier_leaf_piece(db, user_id, piece, session=mongo_session)
        return []  # This channel freezes finished supplier pieces, without services.
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    product_id = _text(piece.get("product_id"))
    if not product_id:
        return [dict(row) for row in (piece.get("services") or [])]
    product = await db[PRODUCTS].find_one(
        {
            "user_id": user_id,
            "$or": [
                {"id": product_id},
                {"mezan_product_id": product_id},
                {"salla_product_id": product_id},
            ],
        },
        {"_id": 0, "id": 1, "mezan_product_id": 1, "salla_product_id": 1},
        **kwargs,
    )
    if not product:
        return [dict(row) for row in (piece.get("services") or [])]
    salla_id = _text(product.get("salla_product_id")) or _text(
        product.get("mezan_product_id") or product.get("id")
    )
    product_links = await db[PRODUCT_RESOURCE_BINDINGS].find(
        {"user_id": user_id, "salla_product_id": salla_id},
        {"_id": 0},
        **kwargs,
    ).to_list(5000)
    option_bindings = await db[BINDINGS].find(
        {
            "user_id": user_id,
            "salla_product_id": salla_id,
            "mode": "resource",
        },
        {"_id": 0},
        **kwargs,
    ).to_list(5000)
    resource_ids = sorted({
        _text(row.get("resource_id"))
        for row in [*product_links, *option_bindings]
        if _text(row.get("resource_id"))
    })
    resources = (
        await db[RESOURCES].find(
            {"user_id": user_id, "id": {"$in": resource_ids}},
            {"_id": 0},
            **kwargs,
        ).to_list(max(1, len(resource_ids)))
        if resource_ids
        else []
    )
    resources_by_id = {
        _text(row.get("id")): row
        for row in resources
        if _text(row.get("id"))
    }
    line = {
        "file_spec_fields": list(
            piece.get("service_specifications_snapshot")
            or piece.get("specifications_snapshot")
            or []
        ),
        "product_options": dict(_supplier_piece_options(piece)),
        "size": piece.get("size"),
        "color": piece.get("color"),
        "customer_name": piece.get("customer_name"),
    }
    selected_pairs = _selected_spec_pairs(line)
    required_links = [*product_links, *(
        binding for binding in option_bindings
        if (_preparation_normalized(binding.get("option_name")),
            _preparation_normalized(binding.get("value_name"))) in selected_pairs
    )]
    if any(_text(link.get("resource_id")) not in resources_by_id for link in required_links):
        raise HTTPException(409, detail={"code": "supplier_receiving_resource_missing"})
    live = inherit_required_services(
        line=line,
        product_links=product_links,
        option_bindings=option_bindings,
        resources_by_id=resources_by_id,
    )
    existing = {
        _text(row.get("service_id")): dict(row)
        for row in (piece.get("services") or [])
        if _text(row.get("service_id"))
    }
    merged: list[dict[str, Any]] = []
    live_ids: set[str] = set()
    for current in live:
        service_id = _text(current.get("service_id"))
        if not service_id:
            continue
        live_ids.add(service_id)
        prior = existing.get(service_id)
        if prior and _service_is_complete(prior):
            merged.append(prior)
            continue
        if prior:
            current = dict(current)
            for key in (
                "status",
                "completed_quantity",
                "completed_at",
                "completed_by_supplier_id",
                "completed_by_supplier_name",
                "supplier_invoice_id",
                "supplier_unit_price_halalas",
            ):
                if key in prior:
                    current[key] = prior[key]
        merged.append(current)
    for service_id, prior in existing.items():
        if service_id in live_ids:
            continue
        if (
            _service_is_complete(prior)
            or _text(prior.get("supplier_invoice_id"))
            or prior.get("customer_selected") is True
            or _text(prior.get("source")).casefold() == "option"
        ):
            merged.append(prior)
    merged.sort(key=lambda row: (
        _text(row.get("service_name")).casefold(),
        _text(row.get("service_id")),
    ))
    return merged


async def _supplier_product_reference_price(
    db: Any,
    *,
    user_id: str,
    piece: dict[str, Any],
    mongo_session: Any = None,
) -> dict[str, Any]:
    if piece.get("bundle_supplier_reference") is not None:
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        _unit, leaf = await validate_supplier_leaf_piece(db, user_id, piece, session=mongo_session)
        amount = _halalas(leaf["unit_cost"])
        return {"reference_product_unit_price_halalas": amount,
            "reference_product_base_unit_price_halalas": amount,
            "reference_product_option_cost_halalas": 0,
            "reference_product_price_complete": True,
            "reference_product_price_source": leaf["cost_source"],
            "reference_product_evidence": "frozen_bundle_supplier_leaf",
            "product_price_authority": "mezan_v2", "salla_price_fallback_allowed": False}
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    product_id = _text(piece.get("product_id"))
    product = await db[PRODUCTS].find_one(
        {
            "user_id": user_id,
            "$or": [
                {"id": product_id},
                {"mezan_product_id": product_id},
                {"salla_product_id": product_id},
            ],
        },
        {
            "_id": 0,
            "id": 1,
            "mezan_product_id": 1,
            "salla_product_id": 1,
        },
        **kwargs,
    )
    if not product:
        result = supplier_mezan_product_reference_price(piece=piece, profile={})
        result["reference_product_base_unit_price_halalas"] = int(
            result.get("reference_product_unit_price_halalas") or 0
        )
        result["reference_product_option_cost_halalas"] = 0
        return result
    salla_id = _text(product.get("salla_product_id")) or _text(
        product.get("mezan_product_id") or product.get("id")
    )
    profile = await db[COST_PROFILES].find_one(
        {"user_id": user_id, "salla_product_id": salla_id},
        {"_id": 0},
        **kwargs,
    ) or {}
    result = supplier_mezan_product_reference_price(piece=piece, profile=profile)
    base_halalas = int(result.get("reference_product_unit_price_halalas") or 0)
    option_halalas = 0
    tokens = _supplier_piece_option_tokens(piece)
    from customer_choice_price import is_product_choice
    choices = []
    if tokens:
        bindings = await db[BINDINGS].find(
            {
                "user_id": user_id,
                "salla_product_id": salla_id,
                "mode": "direct",
            },
            {"_id": 0},
            **kwargs,
        ).to_list(5000)
        for binding in bindings:
            if not _supplier_option_binding_matches(binding, tokens):
                continue
            direct_halalas = _halalas(binding.get("direct_amount"))
            if direct_halalas is None:
                raise HTTPException(409, detail={"code": "supplier_receiving_option_cost_missing"})
            quantity = _positive_quantity(binding.get("quantity"))
            if is_product_choice(binding):
                choices.append({"id": binding.get("id"), "option_id": binding.get("option_id"),
                                "value_id": binding.get("value_id"), "quantity": str(quantity),
                                "currency": binding.get("cost_currency") or "SAR",
                                "amount": binding.get("direct_amount"), "halalas": direct_halalas})
            option_halalas += int(
                (Decimal(direct_halalas) * quantity).quantize(
                    Decimal("1"),
                    rounding=ROUND_HALF_UP,
                )
            )
    result["product_choice_targets"] = sorted(choices, key=lambda c: str(c["id"]))
    if not result.get("reference_product_price_complete"):
        if any(c["halalas"] > 0 for c in choices):
            result.update(reference_product_price_complete=True, reference_product_price_source="mezan_v2_choice")
        else:
            option_halalas = 0
    result.update({
        "reference_product_base_unit_price_halalas": base_halalas,
        "reference_product_option_cost_halalas": option_halalas,
        "reference_product_unit_price_halalas": (
            base_halalas + option_halalas
            if result.get("reference_product_price_complete")
            else 0
        ),
    })
    return result


def supplier_service_completion_update(
    *,
    piece: dict[str, Any],
    invoice_line: dict[str, Any],
    session: dict[str, Any],
    actor: dict[str, Any],
    invoice_id: str,
    completed_at: datetime,
) -> dict[str, dict[str, Any]]:
    """Complete only the invoiced services and release partial work safely."""
    supplier = dict(session.get("supplier_snapshot") or {})
    selected = {
        _text(row.get("service_id")): row
        for row in invoice_line.get("services") or []
        if _text(row.get("service_id"))
    }
    services: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in piece.get("services") or []:
        row = dict(raw)
        service_id = _text(row.get("service_id"))
        selected_row = selected.get(service_id)
        if selected_row:
            required = _positive_quantity(row.get("required_quantity"))
            row.update({
                "status": "completed",
                "completed_quantity": float(required),
                "completed_at": completed_at,
                "completed_by_supplier_id": _text(supplier.get("id")),
                "completed_by_supplier_name": _text(supplier.get("company_name")),
                "supplier_invoice_id": invoice_id,
                "supplier_unit_price_halalas": int(
                    selected_row.get("unit_price_halalas") or 0
                ),
            })
            seen.add(service_id)
        services.append(row)
    for service_id, selected_row in selected.items():
        if service_id in seen:
            continue
        services.append({
            "service_id": service_id,
            "service_name": _text(selected_row.get("service_name")) or service_id,
            "service_code": _text(selected_row.get("service_code")) or None,
            "unit": _text(selected_row.get("unit")) or "job",
            "required_quantity": float(
                _positive_quantity(selected_row.get("quantity_per_piece"))
            ),
            "reference_unit_cost": (
                int(selected_row.get("reference_unit_price_halalas") or 0) / 100
            ),
            "source": "supplier_receiving_addition",
            "status": "completed",
            "completed_quantity": float(
                _positive_quantity(selected_row.get("quantity_per_piece"))
            ),
            "completed_at": completed_at,
            "completed_by_supplier_id": _text(supplier.get("id")),
            "completed_by_supplier_name": _text(supplier.get("company_name")),
            "supplier_invoice_id": invoice_id,
            "supplier_unit_price_halalas": int(
                selected_row.get("unit_price_halalas") or 0
            ),
        })
    remaining = sum(1 for row in services if not _service_is_complete(row))
    history_row = {
        "invoice_id": invoice_id,
        "session_id": _text(session.get("id")),
        "session_reference": _text(session.get("reference")),
        "supplier_id": _text(supplier.get("id")),
        "supplier_name": _text(supplier.get("company_name")),
        "service_ids": sorted(selected),
        "services": [dict(row) for row in selected.values()],
        "received_by_id": _text(actor.get("id")),
        "received_by_name": _actor_name(actor),
        "received_at": completed_at,
    }
    set_values: dict[str, Any] = {
        "services": services,
        "remaining_service_count": remaining,
        "service_plan_status": "completed" if remaining == 0 else "in_progress",
        "supplier_id": _text(supplier.get("id")),
        "supplier_name": _text(supplier.get("company_name")),
        "supplier_service_ids": sorted(selected),
        "supplier_service_link_status": "service_recorded",
        "received_by_id": _text(actor.get("id")),
        "received_by_name": _actor_name(actor),
        "updated_at": completed_at,
        "mezan_only": True,
        "salla_updated": False,
        "qoyod_updated": False,
    }
    update: dict[str, dict[str, Any]] = {
        "$set": set_values,
        "$push": {"supplier_receiving_history": history_row},
        "$unset": {
            "supplier_receiving_session_id": "",
            "supplier_receiving_reference": "",
            "supplier_receiving_scanned_barcode": "",
            "receipt_event_id": "",
        },
    }
    if remaining == 0:
        set_values.update({
            "status": PIECE_STATUS_RECEIVED,
            "execution_status": "received_from_supplier",
            "supplier_dispatch_status": DISPATCH_STATUS_RECEIVED,
            "received_at": completed_at,
        })
    else:
        set_values.update({
            "status": PIECE_STATUS_IN_PROGRESS,
            "execution_status": "awaiting_remaining_services",
            "supplier_dispatch_status": DISPATCH_STATUS_PARTIAL,
        })
        update["$unset"]["received_at"] = ""
    return update


def _invoice_charge_components(line: dict[str, Any]) -> set[str]:
    product = line.get("product_unit_price_halalas")
    services = line.get("services")
    if (not isinstance(product, int) or isinstance(product, bool) or product < 0
            or not isinstance(services, list)
            or any(not isinstance(row, dict) or not _text(row.get("service_id")) for row in services)):
        raise HTTPException(409, detail={"code": "supplier_receiving_prior_invoice_incomplete",
            "message": "تعذر التحقق من تفاصيل استلام سابق لهذه القطعة. راجع الفاتورة قبل الاعتماد."})
    components = {"service:" + _text(row["service_id"]) for row in services}
    if product > 0:
        components.add("product")
    return components


def _receipt_unit(piece: dict[str, Any]) -> tuple[str, str, int] | None:
    order, item, index = (piece.get(k) for k in ("order_number", "order_item_id", "unit_index"))
    if isinstance(index, str) and len(index) <= 9 and index.isascii() and index.isdecimal():
        index = int(index)
    if (isinstance(order, str) and order and order == order.strip()
            and isinstance(item, str) and item and item == item.strip()
            and isinstance(index, int) and not isinstance(index, bool) and 0 < index <= 999_999_999):
        ref = piece.get("bundle_supplier_reference")
        if ref is not None:
            if not isinstance(ref, dict) or not ref.get("leaf_id") or not ref.get("leaf_unit_index"):
                raise HTTPException(409, detail={"code": "bundle_supplier_identity_invalid"})
            return order, item, index, ref.get("unit_id"), ref["leaf_id"], ref["leaf_unit_index"]
        return order, item, index
    return None


async def _include_receipt_aliases(db, merchant_id, session_id, scans, pieces, requested, mongo_session):
    # Normal materialization stores the same order/line/unit on the reserved
    # piece and its scan. A legacy or incomplete tuple cannot identify an alias.
    by_unit = {}
    groups = {}
    evidence = set()
    for scan in scans:
        pid = scan["piece_id"]
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        authority = await validate_supplier_leaf_piece(db, merchant_id, pieces[pid], session=mongo_session)
        if authority and scan.get("bundle_supplier_reference") != pieces[pid].get("bundle_supplier_reference"):
            raise HTTPException(409, detail={"code": "bundle_supplier_identity_changed"})
        unit = _receipt_unit(scan)
        current = _receipt_unit(pieces[pid])
        if not unit or not current:
            continue
        if current != unit:
            raise HTTPException(409, detail={"code": "supplier_receiving_unit_identity_changed",
                "message": "تغير مرجع وحدة الطلب بعد المسح. راجع القطعة قبل الاعتماد."})
        charges = by_unit.setdefault(unit, set())
        if charges & requested[pid]:
            raise HTTPException(409, detail={"code": "supplier_receiving_duplicate_unit_component",
                "message": "تحتوي الجلسة تكلفة مكررة لوحدة واحدة من سطر الطلب."})
        charges.update(requested[pid])
        order, item, index = unit[:3]
        # Native scans use integers. Older finalizations can store decimal
        # strings with leading zeroes. Keep every lookup exact and indexable.
        indices = groups.setdefault((order, item), set())
        indices.add(index)
        digits = str(index)
        indices.update(digits.zfill(width) for width in range(len(digits), 10))

    clauses = [{"order_number": order, "order_item_id": item, "unit_index": {"$in": list(indices)}}
               for (order, item), indices in groups.items()]
    for offset in range(0, len(clauses), 100):
        events = db[RECEIVING_EVENTS].find(
            {"user_id": merchant_id, "$or": clauses[offset:offset + 100],
             "event_type": {"$in": ["supplier_piece_scanned", "supplier_piece_service_recorded"]},
             "experiment_mode": {"$ne": True}, "experiment_run_id": {"$in": [None, ""]}},
            {"_id": 0, "piece_id": 1, "event_type": 1, "session_id": 1, "order_number": 1,
             "order_item_id": 1, "unit_index": 1, "supplier_invoice_id": 1,
             "bundle_supplier_reference": 1}, session=mongo_session,
        )
        async for event in events:
            pid = event.get("piece_id")
            unit = _receipt_unit(event)
            if event.get("session_id") == session_id or unit not in by_unit:
                continue
            if event["event_type"] == "supplier_piece_scanned":
                # Serialize aliased reservations before either session posts.
                # A later, independent service can still be invoiced afterwards.
                raise HTTPException(409, detail={"code": "supplier_receiving_unit_reserved_elsewhere",
                    "message": "وحدة الطلب محجوزة في جلسة استلام أخرى. راجع الحجز قبل الاعتماد."})
            if not isinstance(pid, str) or not pid or not _text(event.get("supplier_invoice_id")):
                raise HTTPException(409, detail={"code": "supplier_receiving_prior_invoice_incomplete",
                    "message": "تعذر تحديد القطعة أو الفاتورة لاستلام سابق لوحدة الطلب."})
            evidence.add((event["supplier_invoice_id"], pid))
            requested.setdefault(pid, set()).update(by_unit[unit])
    return evidence


async def _check_prior_invoice_components(
    db: Any, merchant_id: str, session_id: str, lines: list[dict[str, Any]], scans, pieces, mongo_session: Any
) -> None:
    # A mutable scan or piece snapshot cannot override a posted receipt. Separate
    # services on one physical unit may legitimately be invoiced independently.
    requested = {}
    for line in lines:
        components = _invoice_charge_components(line)
        for pid in line["piece_ids"]:
            if pieces[pid].get("bundle_supplier_reference") is not None and line.get("services"):
                raise HTTPException(409, detail={"code": "bundle_supplier_unsupported_invoice_line"})
            requested[pid] = set(components)
    evidence = await _include_receipt_aliases(db, merchant_id, session_id, scans, pieces, requested, mongo_session)
    invoices = db[SUPPLIER_INVOICES].find(
        {"user_id": merchant_id, "lines.piece_ids": {"$in": list(requested)},
         "experiment_mode": {"$ne": True}, "experiment_run_id": {"$in": [None, ""]},
         "status": {"$ne": "experiment_completed"},
         "$or": [{"approved_at": {"$ne": None}}, {"status": "payable_posted"}]},
        {"_id": 0, "id": 1, "lines.piece_ids": 1, "lines.product_unit_price_halalas": 1,
         "lines.services.service_id": 1, "status": 1}, session=mongo_session,
    )
    async for invoice in invoices:
        for line in invoice["lines"]:
            matched = requested.keys() & line.get("piece_ids", [])
            if not matched:
                continue
            if invoice.get("status") not in (None, "payable_posted"):
                # Archiving a document is not evidence that its liability was
                # reversed. An unusual approved state needs reconciliation.
                raise HTTPException(409, detail={"code": "supplier_receiving_prior_invoice_incomplete",
                    "message": "راجع حالة فاتورة الاستلام السابقة لهذه القطعة قبل الاعتماد."})
            previous = _invoice_charge_components(line)
            for pid in matched:
                evidence.discard((invoice.get("id"), pid))
                overlap = requested[pid] & previous
                if overlap:
                    raise HTTPException(409, detail={"code": "supplier_receiving_component_already_invoiced",
                        "piece_id": pid, "components": sorted(overlap),
                        "message": "سبق اعتماد تكلفة هذه القطعة أو الخدمة في فاتورة استلام."})
    if evidence:
        raise HTTPException(409, detail={"code": "supplier_receiving_prior_invoice_incomplete",
            "message": "تعذر ربط استلام سابق لوحدة الطلب بفاتورته المعتمدة. راجع الاستلام قبل الاعتماد."})


async def _post_supplier_invoice_ledger(
    db: Any,
    *,
    user_id: str,
    actor: dict[str, Any],
    invoice: dict[str, Any],
    mongo_session: Any,
) -> dict[str, Any]:
    """Post the balanced payable legs inside the caller's Mongo transaction."""
    from accounting_writer_transition import assert_writer_allowed

    await assert_writer_allowed(
        db,
        user_id,
        "legacy",
        mongo_session=mongo_session,
    )
    amount = float(Decimal(int(invoice["total_halalas"])) / Decimal(100))
    if amount <= 0:
        raise HTTPException(
            status_code=422,
            detail={"code": "supplier_receiving_invoice_total_required"},
        )
    user_max = await db.general_ledger.aggregate(
        [
            {"$match": {"user_id": user_id}},
            {"$group": {"_id": None, "mx": {"$max": "$entry_no"}}},
        ],
        session=mongo_session,
    ).to_list(1)
    first_entry_no = (
        int(user_max[0].get("mx") or 0) + 1 if user_max else 1
    )
    invoice_id = _text(invoice.get("id"))
    txn_group_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{invoice_id}:ledger"))
    now = completed_iso = invoice["approved_at"].isoformat()
    common = {
        "user_id": user_id,
        "txn_group_id": txn_group_id,
        "entry_type": "supplier_invoice",
        "amount": amount,
        "currency": "SAR",
        "status": "posted",
        "reverses_entry_id": None,
        "reversed_by_entry_id": None,
        "reason_code": None,
        "notes": f"فاتورة مورد ميزان 2 — {invoice.get('invoice_number')}",
        "posted_at": now,
        "posted_by": _text(actor.get("id")),
        "created_at": now,
        "updated_at": now,
        "metadata": {
            "txn_type": "supplier_invoice",
            "source": "supplier_receiving_v2",
            "supplier_invoice_v2_id": invoice_id,
            "supplier_receiving_session_id": invoice.get("session_id"),
            "supplier_id": invoice.get("supplier_id"),
            "mezan_supplier_v2": True,
            "qoyod_updated": False,
        },
    }
    entries = [
        {
            **common,
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{invoice_id}:expense")),
            "entry_no": first_entry_no,
            "entity_type": "expense",
            "entity_id": "inventory",
            "sub_account": None,
            "side": "debit",
        },
        {
            **common,
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{invoice_id}:payable")),
            "entry_no": first_entry_no + 1,
            "entity_type": "supplier",
            "entity_id": invoice.get("supplier_id"),
            "sub_account": "payable",
            "side": "credit",
        },
    ]
    await db.general_ledger.insert_many(entries, session=mongo_session)
    audits = []
    for entry in entries:
        audits.append({
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{entry['id']}:audit")),
            "user_id": user_id,
            "actor_id": _text(actor.get("id")),
            "actor_name": _actor_name(actor),
            "timestamp": completed_iso,
            "entity_type": entry["entity_type"],
            "entity_id": entry["entity_id"],
            "action": "create_supplier_invoice",
            "reason_code": None,
            "notes": common["notes"],
            "before_state": None,
            "after_state": {
                "entry_no": entry["entry_no"],
                "amount": amount,
                "side": entry["side"],
                "status": "posted",
                "sub_account": entry["sub_account"],
                "txn_group_id": txn_group_id,
                "supplier_invoice_v2_id": invoice_id,
            },
            "ledger_entry_id": entry["id"],
        })
    await db.accounting_audit_log.insert_many(
        audits,
        session=mongo_session,
    )
    return {
        "txn_group_id": txn_group_id,
        "entry_ids": [row["id"] for row in entries],
        "amount": amount,
    }


def _choice_price_change(scan, requested, reference):
    choices = scan.get("product_choice_targets") or []
    if not choices:
        return {}
    choice = choices[0]
    if (len(choices) != 1 or not choice.get("id") or choice["currency"] != "SAR"
            or Decimal(choice["quantity"]) != 1):
        raise HTTPException(409, detail={"code": "supplier_receiving_ambiguous_choice_cost"})
    updated = choice["halalas"] + requested - reference
    if updated < 0:
        raise HTTPException(422, detail={"code": "supplier_receiving_negative_choice_cost"})
    return {"choice_target": choice, "after_choice_halalas": updated}


async def apply_supplier_invoice_price_changes(
    db: Any,
    *,
    user_id: str,
    actor: dict[str, Any],
    invoice_id: str,
    changes: list[dict[str, Any]],
    changed_at: datetime,
    mongo_session: Any,
) -> list[dict[str, Any]]:
    """Apply authorised invoice prices to Mezan defaults with impact evidence."""
    if not changes:
        return []
    service_targets: dict[str, int] = {}
    product_targets: dict[tuple[str, str], int] = {}
    for change in changes:
        change_type = _text(change.get("change_type"))
        target = int(change.get("after_halalas") or 0)
        if change_type == "service_price":
            service_id = _text(change.get("service_id"))
            previous = service_targets.get(service_id)
            if previous is not None and previous != target:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "supplier_receiving_conflicting_service_prices",
                        "service_id": service_id,
                    },
                )
            service_targets[service_id] = target
        elif change_type == "product_price":
            product_key = (
                _text(change.get("product_id")),
                _text(change.get("variant_id")),
            )
            if change.get("choice_target"):
                product_key = (product_key[0], "choice:" + str(change["choice_target"]["id"]))
                target = int(change["after_choice_halalas"])
            previous = product_targets.get(product_key)
            if previous is not None and previous != target:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "supplier_receiving_conflicting_product_prices",
                        "product_id": product_key[0],
                        "variant_id": product_key[1] or None,
                    },
                )
            product_targets[product_key] = target

    enriched: list[dict[str, Any]] = []
    price_audit_rows: list[dict[str, Any]] = []
    product_cache: dict[tuple[str, str], dict[str, Any]] = {}
    service_cache: dict[str, dict[str, Any]] = {}
    for index, raw_change in enumerate(changes):
        change = dict(raw_change)
        change_type = _text(change.get("change_type"))
        if change_type == "product_price":
            product_id = _text(change.get("product_id"))
            variant_id = _text(change.get("variant_id"))
            choice = change.get("choice_target")
            cache_key = (product_id, "choice:" + str(choice["id"]) if choice else variant_id)
            applied = product_cache.get(cache_key)
            if applied is None:
                product = await db[PRODUCTS].find_one(
                    {
                        "user_id": user_id,
                        "$or": [
                            {"id": product_id},
                            {"mezan_product_id": product_id},
                            {"salla_product_id": product_id},
                        ],
                    },
                    {"_id": 0},
                    session=mongo_session,
                )
                if not product:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_price_product_not_found",
                            "product_id": product_id,
                        },
                    )
                salla_product_id = _text(product.get("salla_product_id")) or _text(
                    product.get("mezan_product_id") or product.get("id")
                )
                if choice:
                    selector = {"user_id": user_id, "salla_product_id": salla_product_id,
                                "id": choice["id"], "mode": "direct", "option_id": choice["option_id"],
                                "value_id": choice["value_id"], "direct_amount": choice["amount"]}
                    updated = await db[BINDINGS].update_one(
                        selector, {"$set": {"direct_amount": change["after_choice_halalas"] / 100,
                                             "updated_at": changed_at, "updated_by": _text(actor.get("id")),
                                             "last_supplier_invoice_id": invoice_id}}, session=mongo_session)
                    if updated.matched_count != 1:
                        raise HTTPException(409, detail={"code": "supplier_receiving_choice_changed"})
                else:
                    profile = await db[COST_PROFILES].find_one(
                        {"user_id": user_id, "salla_product_id": salla_product_id},
                        {"_id": 0},
                        session=mongo_session,
                    ) or {}
                    target_amount = int(
                        change.get("after_base_halalas")
                        if change.get("after_base_halalas") is not None
                        else change.get("after_halalas") or 0
                    ) / 100
                    patch: dict[str, Any] = {
                        "user_id": user_id,
                        "salla_product_id": salla_product_id,
                        "updated_at": changed_at,
                        "updated_by": _text(actor.get("id")),
                        "last_supplier_invoice_id": invoice_id,
                    }
                    if variant_id:
                        variant_costs = dict(profile.get("variant_costs") or {})
                        variant_costs[variant_id] = target_amount
                        patch["variant_costs"] = variant_costs
                    else:
                        patch["base_cost"] = target_amount
                    await db[COST_PROFILES].update_one(
                        {"user_id": user_id, "salla_product_id": salla_product_id},
                        {
                            "$set": patch,
                            "$setOnInsert": {
                                "id": uuid.uuid4().hex,
                                "created_at": changed_at,
                            },
                        },
                        upsert=True,
                        session=mongo_session,
                    )
                impacted_piece_count = await db[PIECES].count_documents(
                    {
                        "user_id": user_id,
                        "product_id": product_id,
                        "status": {"$ne": PIECE_STATUS_CANCELLED},
                    },
                    session=mongo_session,
                )
                applied = {
                    "salla_product_id": salla_product_id,
                    "impacted_product_count": 1,
                    "impacted_piece_count": int(impacted_piece_count or 0),
                    "applied_to": "choice_cost" if choice else "variant_cost" if variant_id else "base_cost",
                }
                product_cache[cache_key] = applied
            change.update(applied)
        elif change_type == "service_price":
            service_id = _text(change.get("service_id"))
            applied = service_cache.get(service_id)
            if applied is None:
                resource = await db[RESOURCES].find_one(
                    {
                        "user_id": user_id,
                        "id": service_id,
                        "kind": "service",
                        "track_inventory": {"$ne": True},
                    },
                    {"_id": 0},
                    session=mongo_session,
                )
                if not resource:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_price_service_not_found",
                            "service_id": service_id,
                        },
                    )
                amount = int(change.get("after_halalas") or 0) / 100
                metadata = component_cost_metadata(
                    track_inventory=False,
                    amount=amount,
                )
                await db[RESOURCES].update_one(
                    {"user_id": user_id, "id": service_id},
                    {"$set": {
                        **metadata,
                        "updated_at": changed_at,
                        "updated_by": _text(actor.get("id")),
                        "last_supplier_invoice_id": invoice_id,
                    }},
                    session=mongo_session,
                )
                option_rows = await db[BINDINGS].find(
                    {
                        "user_id": user_id,
                        "resource_id": service_id,
                        "mode": "resource",
                    },
                    {"_id": 0, "salla_product_id": 1},
                    session=mongo_session,
                ).to_list(20000)
                product_rows = await db[PRODUCT_RESOURCE_BINDINGS].find(
                    {"user_id": user_id, "resource_id": service_id},
                    {"_id": 0, "salla_product_id": 1},
                    session=mongo_session,
                ).to_list(20000)
                impacted_products = {
                    _text(row.get("salla_product_id"))
                    for row in [*option_rows, *product_rows]
                    if _text(row.get("salla_product_id"))
                }
                applied = {
                    "impacted_product_count": len(impacted_products),
                    "impacted_option_binding_count": len(option_rows),
                    "impacted_product_binding_count": len(product_rows),
                    "applied_to": "shared_service_cost",
                }
                service_cache[service_id] = applied
            change.update(applied)
        change.update({
            "applied": True,
            "applied_at": changed_at,
            "changed_by": _text(actor.get("id")),
            "changed_by_name": _actor_name(actor),
        })
        enriched.append(change)
        price_audit_rows.append(
            {
                "id": str(uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"{invoice_id}:supplier-price:{index}",
                )),
                "user_id": user_id,
                "event_type": "supplier_invoice_price_applied",
                "supplier_invoice_id": invoice_id,
                "change": change,
                "actor_id": _text(actor.get("id")),
                "actor_name": _actor_name(actor),
                "created_at": changed_at,
            },
        )
    for offset in range(0, len(price_audit_rows), 100):
        await db[AUDIT].insert_many(
            price_audit_rows[offset:offset + 100], ordered=True, session=mongo_session,
        )
    return enriched



async def _supplier_receiving_product(
    db: Any,
    *,
    user_id: str,
    product_id: str,
    mongo_session: Any = None,
) -> dict[str, Any]:
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    normalized = _text(product_id)
    product = await db[PRODUCTS].find_one(
        {
            "user_id": user_id,
            "$or": [
                {"id": normalized},
                {"mezan_product_id": normalized},
                {"salla_product_id": normalized},
            ],
        },
        {
            "_id": 0,
            "id": 1,
            "mezan_product_id": 1,
            "salla_product_id": 1,
            "name": 1,
            "sku": 1,
        },
        **kwargs,
    )
    if not product:
        raise HTTPException(
            status_code=404,
            detail={"code": "supplier_receiving_product_not_found"},
        )
    return product


def _supplier_receiving_product_identifiers(
    product: dict[str, Any],
    requested_id: str = "",
) -> list[str]:
    return sorted({
        value
        for value in (
            _text(requested_id),
            _text(product.get("id")),
            _text(product.get("mezan_product_id")),
            _text(product.get("salla_product_id")),
        )
        if value
    })


def supplier_uninvoiced_piece_selector(
    *,
    merchant_id: str,
    product_identifiers: list[str],
    service_id: str,
) -> dict[str, Any]:
    """Target only mutable pieces; issued supplier invoices remain immutable."""
    return {
        "user_id": merchant_id,
        "product_id": {"$in": product_identifiers},
        "status": {"$nin": [PIECE_STATUS_CANCELLED, PIECE_STATUS_RECEIVED]},
        "$and": [
            {
                "$or": [
                    {"supplier_receiving_history": {"$exists": False}},
                    {"supplier_receiving_history": None},
                    {"supplier_receiving_history": []},
                ]
            },
            {
                "services": {
                    "$not": {"$elemMatch": {"service_id": service_id}}
                }
            },
        ],
    }


def _permanent_supplier_service_snapshot(
    resource: dict[str, Any],
    *,
    actor: dict[str, Any] | None = None,
    added_at: datetime | None = None,
) -> dict[str, Any]:
    timestamp = added_at or _now()
    return {
        "service_id": _text(resource.get("id")),
        "service_name": _text(resource.get("name"))
        or _text(resource.get("id")),
        "service_code": _text(resource.get("code")) or None,
        "required_quantity": 1.0,
        "unit": _text(resource.get("unit")) or "job",
        "reference_unit_cost": resource.get("unit_cost"),
        "source": PERMANENT_SUPPLIER_SERVICE_SOURCE,
        "condition": None,
        "customer_selected": False,
        "supplier_invoice_required": True,
        "supplier_invoice_added_at": timestamp,
        "supplier_invoice_added_by": _text((actor or {}).get("id")) or None,
        "status": "pending",
        "completed_quantity": 0.0,
    }


def _permanent_supplier_invoice_service_row(
    resource: dict[str, Any],
) -> dict[str, Any]:
    reference_halalas = _halalas(resource.get("unit_cost"))
    return {
        "service_id": _text(resource.get("id")),
        "service_name": _text(resource.get("name"))
        or _text(resource.get("id")),
        "service_code": _text(resource.get("code")) or None,
        "unit": _text(resource.get("unit")) or "job",
        "required_quantity": 1.0,
        "reference_unit_price_halalas": reference_halalas,
        "reference_price_complete": reference_halalas is not None,
        "linked_to_product": True,
        "eligibility_source": PERMANENT_SUPPLIER_SERVICE_SOURCE,
        "eligibility_condition": None,
        "customer_selected": False,
        "supplier_invoice_required": True,
        "add_to_product": False,
    }


async def _supplier_invoice_service_candidate_context(
    db: Any,
    *,
    user_id: str,
    session: dict[str, Any],
    product_id: str,
    mongo_session: Any = None,
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    set[str],
    set[str],
]:
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    product = await _supplier_receiving_product(
        db,
        user_id=user_id,
        product_id=product_id,
        mongo_session=mongo_session,
    )
    salla_product_id = _text(product.get("salla_product_id")) or _text(
        product.get("mezan_product_id") or product.get("id")
    )
    product_links = await db[PRODUCT_RESOURCE_BINDINGS].find(
        {"user_id": user_id, "salla_product_id": salla_product_id},
        {"_id": 0, "resource_id": 1},
        **kwargs,
    ).to_list(5000)
    option_links = await db[BINDINGS].find(
        {
            "user_id": user_id,
            "salla_product_id": salla_product_id,
            "mode": "resource",
            "resource_id": {"$nin": [None, ""]},
        },
        {"_id": 0, "resource_id": 1},
        **kwargs,
    ).to_list(5000)
    product_link_ids = {
        _text(row.get("resource_id"))
        for row in product_links
        if _text(row.get("resource_id"))
    }
    option_link_ids = {
        _text(row.get("resource_id"))
        for row in option_links
        if _text(row.get("resource_id"))
    }
    blocked = product_link_ids | option_link_ids
    catalog = await _supplier_service_catalog(
        db,
        user_id=user_id,
        session=session,
        mongo_session=mongo_session,
    )
    candidates = [
        dict(row)
        for candidate_service_id, row in catalog.items()
        if candidate_service_id not in blocked
    ]
    candidates.sort(key=lambda row: (
        _text(row.get("name")).casefold(),
        _text(row.get("id")),
    ))
    return product, candidates, product_link_ids, option_link_ids


async def _apply_permanent_supplier_invoice_service(
    db: Any,
    *,
    context: dict[str, Any],
    actor: dict[str, Any],
    session: dict[str, Any],
    product_id: str,
    service_id: str,
    mongo_session: Any,
) -> dict[str, Any]:
    merchant_id = context["merchant_id"]
    product, candidates, product_link_ids, option_link_ids = (
        await _supplier_invoice_service_candidate_context(
            db,
            user_id=merchant_id,
            session=session,
            product_id=product_id,
            mongo_session=mongo_session,
        )
    )
    normalized_service_id = _text(service_id)
    if normalized_service_id in product_link_ids:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "supplier_receiving_service_already_linked_to_product",
                "service_id": normalized_service_id,
            },
        )
    if normalized_service_id in option_link_ids:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "supplier_receiving_service_already_linked_to_option",
                "service_id": normalized_service_id,
            },
        )
    resource = next(
        (
            row for row in candidates
            if _text(row.get("id")) == normalized_service_id
        ),
        None,
    )
    if not resource:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "supplier_receiving_service_not_available",
                "service_id": normalized_service_id,
            },
        )

    now = _now()
    salla_product_id = _text(product.get("salla_product_id")) or _text(
        product.get("mezan_product_id") or product.get("id")
    )
    selector = {
        "user_id": merchant_id,
        "salla_product_id": salla_product_id,
        "resource_id": normalized_service_id,
    }
    await db[PRODUCT_RESOURCE_BINDINGS].update_one(
        selector,
        {
            "$set": {
                **selector,
                "mezan_product_id": (
                    product.get("mezan_product_id") or product.get("id")
                ),
                "product_name": product.get("name"),
                "resource_name": resource.get("name"),
                "quantity": 1.0,
                "supplier_invoice_required": True,
                "supplier_invoice_source": "supplier_receiving",
                "supplier_invoice_added_at": now,
                "supplier_invoice_added_by": context["actor_id"],
                "supplier_invoice_added_by_name": _actor_name(actor),
                "updated_at": now,
            },
            "$setOnInsert": {
                "id": uuid.uuid4().hex,
                "created_at": now,
            },
        },
        upsert=True,
        session=mongo_session,
    )

    identifiers = _supplier_receiving_product_identifiers(product, product_id)
    snapshot = _permanent_supplier_service_snapshot(
        resource,
        actor=actor,
        added_at=now,
    )
    uninvoiced_piece_query = supplier_uninvoiced_piece_selector(
        merchant_id=merchant_id,
        product_identifiers=identifiers,
        service_id=normalized_service_id,
    )
    piece_result = await db[PIECES].update_many(
        uninvoiced_piece_query,
        {
            "$push": {"services": snapshot},
            "$inc": {
                "service_count": 1,
                "remaining_service_count": 1,
            },
            "$set": {
                "service_plan_status": "pending",
                "service_plan_updated_at": now,
                "updated_at": now,
            },
        },
        session=mongo_session,
    )

    invoice_row = _permanent_supplier_invoice_service_row(resource)
    event_query = {
        "user_id": merchant_id,
        "session_id": _text(session.get("id")),
        "event_type": "supplier_piece_scanned",
        "product_id": {"$in": identifiers},
    }
    event_service_updates = 0
    event_invoice_updates = 0
    for collection_name in (RECEIVING_EVENTS, PIECE_EVENTS):
        service_result = await db[collection_name].update_many(
            {
                **event_query,
                "services": {
                    "$not": {
                        "$elemMatch": {"service_id": normalized_service_id}
                    }
                },
            },
            {
                "$push": {"services": snapshot},
                "$inc": {"remaining_service_count": 1},
                "$set": {"updated_at": now},
            },
            session=mongo_session,
        )
        invoice_result = await db[collection_name].update_many(
            {
                **event_query,
                "invoice_services": {
                    "$not": {
                        "$elemMatch": {"service_id": normalized_service_id}
                    }
                },
            },
            {
                "$push": {"invoice_services": invoice_row},
                "$set": {"updated_at": now},
            },
            session=mongo_session,
        )
        if collection_name == RECEIVING_EVENTS:
            event_service_updates = int(service_result.modified_count or 0)
            event_invoice_updates = int(invoice_result.modified_count or 0)

    audit = {
        "id": uuid.uuid4().hex,
        "user_id": merchant_id,
        "event_type": "supplier_receiving_permanent_service_added",
        "session_id": _text(session.get("id")),
        "session_reference": _text(session.get("reference")),
        "product_id": _text(product.get("mezan_product_id") or product.get("id")),
        "salla_product_id": salla_product_id,
        "product_name": _text(product.get("name")),
        "service_id": normalized_service_id,
        "service_name": _text(resource.get("name")),
        "impacted_uninvoiced_piece_count": int(
            piece_result.modified_count or 0
        ),
        "impacted_active_scan_count": event_invoice_updates,
        "historical_invoices_changed": False,
        "actor_id": context["actor_id"],
        "actor_name": _actor_name(actor),
        "created_at": now,
    }
    await db[AUDIT].insert_one(audit, session=mongo_session)
    return {
        "product": product,
        "service": resource,
        "service_snapshot": snapshot,
        "invoice_service": invoice_row,
        "impacted_uninvoiced_piece_count": int(
            piece_result.modified_count or 0
        ),
        "impacted_active_scan_count": max(
            event_service_updates,
            event_invoice_updates,
        ),
        "historical_invoices_changed": False,
    }


@profiled("indexes")
async def ensure_supplier_receiving_indexes(db: Any) -> None:
    # Both open/cancelling lookup and closed history are personal. The legacy
    # tenant/date index scans colleagues' drafts as the shared tenant grows;
    # the unique open-only index cannot answer an open-or-cancelling read.
    # Build all session definitions in one Mongo command/collection pass. Keep
    # the existing names, keys and unique/partial predicates exactly intact.
    await db[SESSIONS].create_indexes([
        IndexModel([("user_id", ASCENDING), ("client_request_id", ASCENDING)],
            unique=True, name="uq_supplier_receiving_request_v1"),
        IndexModel([("user_id", ASCENDING), ("opened_by", ASCENDING), ("status", ASCENDING)],
            unique=True, partialFilterExpression={"status": "open"}, name="uq_supplier_receiving_open_actor_v1"),
        IndexModel([("user_id", ASCENDING), ("opened_at", DESCENDING)], name="ix_supplier_receiving_history_v1"),
        IndexModel([("user_id", ASCENDING), ("opened_by", ASCENDING), ("status", ASCENDING), ("opened_at", DESCENDING)],
            name="ix_supplier_receiving_actor_active_v1"),
        IndexModel([("user_id", ASCENDING), ("opened_by", ASCENDING), ("status", ASCENDING), ("closed_at", DESCENDING), ("id", DESCENDING)],
            name="ix_supplier_receiving_actor_history_v1"),
    ])
    await db[RECEIVING_EVENTS].create_index(
        [
            ("user_id", ASCENDING),
            ("session_id", ASCENDING),
            ("occurred_at", DESCENDING),
        ],
        name="ix_supplier_receiving_session_events_v1",
    )
    await db[RECEIVING_EVENTS].create_index(
        [
            ("user_id", ASCENDING),
            ("session_id", ASCENDING),
            ("client_request_id", ASCENDING),
            ("event_type", ASCENDING),
            ("scan_request_index", ASCENDING),
        ],
        name="ix_supplier_receiving_scan_request_v1",
    )
    await db[RECEIVING_EVENTS].create_index(
        [("user_id", ASCENDING), ("piece_id", ASCENDING), ("event_type", ASCENDING)],
        unique=True,
        partialFilterExpression={"event_type": "supplier_piece_scanned"},
        name="uq_supplier_receiving_piece_scan_v1",
    )
    await db[RECEIVING_EVENTS].create_index(
        [("user_id", ASCENDING), ("order_number", ASCENDING), ("order_item_id", ASCENDING),
         ("unit_index", ASCENDING), ("event_type", ASCENDING)],
        name="ix_supplier_receiving_order_unit_v1",
    )
    await db[SUPPLIER_INVOICES].create_index(
        [("user_id", ASCENDING), ("session_id", ASCENDING)],
        unique=True,
        name="uq_supplier_invoice_receiving_session_v2",
    )
    await db[SUPPLIER_INVOICES].create_index(
        [("user_id", ASCENDING), ("invoice_number", ASCENDING)],
        unique=True,
        name="uq_supplier_invoice_number_v2",
    )
    await db[SUPPLIER_INVOICES].create_index(
        [("user_id", ASCENDING), ("lines.piece_ids", ASCENDING)],
        name="ix_supplier_invoice_piece_v2",
    )
    await db[SUPPLIER_INVOICES].create_index(
        [("user_id", ASCENDING), ("supplier_id", ASCENDING), ("approved_at", DESCENDING)],
        name="ix_supplier_invoice_supplier_v2",
    )
    await db[SUPPLIER_INVOICES].create_index(
        [("user_id", ASCENDING), ("supplier_approved_by", ASCENDING), ("approved_at", DESCENDING)],
        name="ix_supplier_invoice_employee_v2",
    )
    await db[SUPPLIER_INVOICES].create_index(
        [("user_id", ASCENDING), ("share_status", ASCENDING), ("approved_at", DESCENDING)],
        name="ix_supplier_invoice_share_status_v2",
    )
    await db[SUPPLIER_INVOICE_SHARE_EVIDENCE].create_index(
        [("user_id", ASCENDING), ("invoice_id", ASCENDING)],
        unique=True,
        name="uq_supplier_invoice_share_evidence_v1",
    )


@profiled("session_read")
async def _session_for_actor(
    db: Any,
    *,
    context: dict[str, Any],
    session_id: str,
) -> dict[str, Any]:
    session = await db[SESSIONS].find_one(
        {"user_id": context["merchant_id"], "id": session_id},
        {"_id": 0},
    )
    if not session:
        raise HTTPException(
            status_code=404,
            detail={"code": "supplier_receiving_session_not_found"},
        )
    if (
        not context["is_owner"]
        and _text(session.get("opened_by")) != context["actor_id"]
    ):
        raise HTTPException(
            status_code=403,
            detail={"code": "supplier_receiving_session_owner_required"},
        )
    return session


def _supplier_receiving_search_specs(piece: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(name: Any, value: Any) -> None:
        label = _text(name)
        display = _text(value)
        key = (label.casefold(), display.casefold())
        if not label or not display or key in seen:
            return
        seen.add(key)
        rows.append({"name": label, "value": display})

    for row in piece.get("specifications_snapshot") or []:
        if isinstance(row, dict):
            add(
                row.get("name") or row.get("label") or row.get("title"),
                row.get("value") or row.get("answer") or row.get("text"),
            )
    for name, value in (piece.get("product_options_snapshot") or {}).items():
        add(name, value)
    return rows


def _supplier_receiving_search_piece_view(
    piece: dict[str, Any],
    *,
    session: dict[str, Any],
    allow_direct_assignment: bool = False,
) -> dict[str, Any]:
    piece_id = _text(piece.get("piece_id") or piece.get("id")).lower()
    session_id = _text(session.get("id"))
    reserved_session_id = _text(piece.get("supplier_receiving_session_id"))
    supplier_id = _text(
        (session.get("supplier_snapshot") or {}).get("id")
        or session.get("supplier_id")
    )

    blocker: dict[str, Any] | None = None
    requires_reassignment = False
    direct_offer = direct_assignment_offer(
        piece, session, actor_id=_text(session.get("opened_by")),
        actor_name=_text(session.get("opened_by_name")),
    ) if allow_direct_assignment else None
    if reserved_session_id:
        blocker = {
            "code": "supplier_piece_already_in_receiving_session",
            "message": (
                "مضاف إلى مسودة الفاتورة الحالية."
                if reserved_session_id == session_id
                else "مضاف إلى مسودة فاتورة مورد أخرى."
            ),
        }
    else:
        blocker = _receiving_piece_scan_blocker(
            piece, allow_direct_assignment=direct_offer is not None,
        )
        if blocker is None:
            dispatch_blocker = (
                None if direct_offer else supplier_receiving_dispatch_blocker(piece, supplier_id)
            )
            if (
                dispatch_blocker
                and _text(dispatch_blocker.get("code"))
                == "supplier_piece_dispatched_to_different_supplier"
            ):
                requires_reassignment = True
            elif dispatch_blocker:
                blocker = dispatch_blocker

    image_url = (
        _text(piece.get("selected_image_url"))
        or _text(piece.get("resolved_image_url"))
        or _text(piece.get("image_url"))
        or None
    )
    return {
        "piece_id": piece_id,
        "barcode": f"{BARCODE_PREFIX}{piece_id}" if piece_id else None,
        "order_number": _text(piece.get("order_number")),
        "unit_index": piece.get("unit_index"),
        "product_id": _text(piece.get("product_id")) or None,
        "product_name": _text(piece.get("product_name")) or "منتج",
        "sku": _text(piece.get("sku")) or None,
        "image_url": image_url,
        "specifications": _supplier_receiving_search_specs(piece),
        "can_add_to_current_invoice": bool(piece_id and blocker is None),
        "frozen": blocker is not None,
        "blocker_code": _text((blocker or {}).get("code")) or None,
        "blocker_message": _text((blocker or {}).get("message")) or None,
        "in_current_draft": reserved_session_id == session_id,
        "already_received": _text((blocker or {}).get("code")) == "supplier_piece_already_received",
        "requires_supplier_reassignment_confirmation": requires_reassignment,
        "requires_direct_assignment_confirmation": bool(direct_offer and blocker is None),
        "current_supplier_id": supplier_id or None,
        "current_supplier_name": _text(
            (session.get("supplier_snapshot") or {}).get("company_name")
        ) or None,
        "previous_supplier_id": _text(piece.get("supplier_id")) or None,
        "previous_supplier_name": _text(piece.get("supplier_name")) or None,
    }


async def _supplier_receiving_search(
    db: Any,
    *,
    user_id: str,
    session: dict[str, Any],
    query: str,
) -> dict[str, Any]:
    raw = _text(query)
    matched_piece_id = parse_preparation_piece_barcode(raw) or ""
    order_number = ""
    if matched_piece_id:
        matched_piece = await db[PIECES].find_one(
            {
                "user_id": user_id,
                "piece_id": matched_piece_id,
                "$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ],
            },
            {"_id": 0},
        )
        if not matched_piece:
            raise HTTPException(
                status_code=404,
                detail={"code": "supplier_piece_barcode_not_found"},
            )
        order_number = _text(matched_piece.get("order_number"))
    else:
        order_number = raw.removeprefix("#").strip()
        if order_number.casefold().startswith("طلب"):
            order_number = order_number[3:].strip().removeprefix("#").strip()

    if not order_number:
        raise HTTPException(
            status_code=422,
            detail={"code": "supplier_receiving_search_required"},
        )

    rows = (
        await db[PIECES]
        .find(
            {
                "user_id": user_id,
                "order_number": order_number,
                "$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ],
            },
            {"_id": 0},
        )
        .sort([("order_item_id", 1), ("unit_index", 1), ("piece_id", 1)])
        .limit(1000)
        .to_list(1000)
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail={"code": "supplier_receiving_order_not_found"},
        )

    supplier_assignment_optional = await is_optional(db, user_id, FIELD_SUPPLIER)
    public_rows = [
        _supplier_receiving_search_piece_view(
            row, session=session, allow_direct_assignment=supplier_assignment_optional,
        )
        for row in rows
    ]
    public_rows.sort(key=lambda row: (
        0 if row["piece_id"] == matched_piece_id else 1,
        0 if row["can_add_to_current_invoice"] else 1,
        int(row.get("unit_index") or 0),
        _text(row.get("piece_id")),
    ))
    return {
        "ok": True,
        "order_number": order_number,
        "matched_piece_id": matched_piece_id or None,
        "pieces": public_rows,
        "summary": {
            "total": len(public_rows),
            "available_to_add": sum(
                1 for row in public_rows if row["can_add_to_current_invoice"]
            ),
            "frozen": sum(1 for row in public_rows if row["frozen"]),
        },
        "read_only_search": True,
        "financial_writes": False,
    }


def _supplier_receiving_search_specs(piece: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(name: Any, value: Any) -> None:
        label = _text(name)
        display = _text(value)
        key = (label.casefold(), display.casefold())
        if not label or not display or key in seen:
            return
        seen.add(key)
        rows.append({"name": label, "value": display})

    for row in piece.get("specifications_snapshot") or []:
        if isinstance(row, dict):
            add(
                row.get("name") or row.get("label") or row.get("title"),
                row.get("value") or row.get("answer") or row.get("text"),
            )
    for name, value in (piece.get("product_options_snapshot") or {}).items():
        add(name, value)
    return rows


def _supplier_receiving_search_piece_view(
    piece: dict[str, Any],
    *,
    session: dict[str, Any],
    allow_direct_assignment: bool = False,
) -> dict[str, Any]:
    piece_id = _text(piece.get("piece_id") or piece.get("id")).lower()
    session_id = _text(session.get("id"))
    reserved_session_id = _text(piece.get("supplier_receiving_session_id"))
    supplier_id = _text(
        (session.get("supplier_snapshot") or {}).get("id")
        or session.get("supplier_id")
    )

    blocker: dict[str, Any] | None = None
    requires_reassignment = False
    direct_offer = direct_assignment_offer(
        piece, session, actor_id=_text(session.get("opened_by")),
        actor_name=_text(session.get("opened_by_name")),
    ) if allow_direct_assignment else None
    if reserved_session_id:
        blocker = {
            "code": "supplier_piece_already_in_receiving_session",
            "message": (
                "مضاف إلى مسودة الفاتورة الحالية."
                if reserved_session_id == session_id
                else "مضاف إلى مسودة فاتورة مورد أخرى."
            ),
        }
    else:
        blocker = _receiving_piece_scan_blocker(
            piece, allow_direct_assignment=direct_offer is not None,
        )
        if blocker is None:
            dispatch_blocker = (
                None if direct_offer else supplier_receiving_dispatch_blocker(piece, supplier_id)
            )
            if (
                dispatch_blocker
                and _text(dispatch_blocker.get("code"))
                == "supplier_piece_dispatched_to_different_supplier"
            ):
                requires_reassignment = True
            elif dispatch_blocker:
                blocker = dispatch_blocker

    image_url = (
        _text(piece.get("selected_image_url"))
        or _text(piece.get("resolved_image_url"))
        or _text(piece.get("image_url"))
        or None
    )
    return {
        "piece_id": piece_id,
        "barcode": f"{BARCODE_PREFIX}{piece_id}" if piece_id else None,
        "order_number": _text(piece.get("order_number")),
        "unit_index": piece.get("unit_index"),
        "product_id": _text(piece.get("product_id")) or None,
        "product_name": _text(piece.get("product_name")) or "منتج",
        "sku": _text(piece.get("sku")) or None,
        "image_url": image_url,
        "specifications": _supplier_receiving_search_specs(piece),
        "can_add_to_current_invoice": bool(piece_id and blocker is None),
        "frozen": blocker is not None,
        "blocker_code": _text((blocker or {}).get("code")) or None,
        "blocker_message": _text((blocker or {}).get("message")) or None,
        "in_current_draft": reserved_session_id == session_id,
        "already_received": _text((blocker or {}).get("code")) == "supplier_piece_already_received",
        "requires_supplier_reassignment_confirmation": requires_reassignment,
        "requires_direct_assignment_confirmation": bool(direct_offer and blocker is None),
        "current_supplier_id": supplier_id or None,
        "current_supplier_name": _text(
            (session.get("supplier_snapshot") or {}).get("company_name")
        ) or None,
        "previous_supplier_id": _text(piece.get("supplier_id")) or None,
        "previous_supplier_name": _text(piece.get("supplier_name")) or None,
    }


async def _supplier_receiving_search(
    db: Any,
    *,
    user_id: str,
    session: dict[str, Any],
    query: str,
) -> dict[str, Any]:
    raw = _text(query)
    matched_piece_id = parse_preparation_piece_barcode(raw) or ""
    order_number = ""
    if matched_piece_id:
        matched_piece = await db[PIECES].find_one(
            {
                "user_id": user_id,
                "piece_id": matched_piece_id,
                "$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ],
            },
            {"_id": 0},
        )
        if not matched_piece:
            raise HTTPException(
                status_code=404,
                detail={"code": "supplier_piece_barcode_not_found"},
            )
        order_number = _text(matched_piece.get("order_number"))
    else:
        order_number = raw.removeprefix("#").strip()
        if order_number.casefold().startswith("طلب"):
            order_number = order_number[3:].strip().removeprefix("#").strip()

    if not order_number:
        raise HTTPException(
            status_code=422,
            detail={"code": "supplier_receiving_search_required"},
        )

    rows = (
        await db[PIECES]
        .find(
            {
                "user_id": user_id,
                "order_number": order_number,
                "$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ],
            },
            {"_id": 0},
        )
        .sort([("order_item_id", 1), ("unit_index", 1), ("piece_id", 1)])
        .limit(1000)
        .to_list(1000)
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail={"code": "supplier_receiving_order_not_found"},
        )

    supplier_assignment_optional = await is_optional(db, user_id, FIELD_SUPPLIER)
    public_rows = [
        _supplier_receiving_search_piece_view(
            row, session=session, allow_direct_assignment=supplier_assignment_optional,
        )
        for row in rows
    ]
    public_rows.sort(key=lambda row: (
        0 if row["piece_id"] == matched_piece_id else 1,
        0 if row["can_add_to_current_invoice"] else 1,
        int(row.get("unit_index") or 0),
        _text(row.get("piece_id")),
    ))
    return {
        "ok": True,
        "order_number": order_number,
        "matched_piece_id": matched_piece_id or None,
        "pieces": public_rows,
        "summary": {
            "total": len(public_rows),
            "available_to_add": sum(
                1 for row in public_rows if row["can_add_to_current_invoice"]
            ),
            "frozen": sum(1 for row in public_rows if row["frozen"]),
        },
        "read_only_search": True,
        "financial_writes": False,
    }


async def resolve_scanned_piece(
    db: Any,
    *,
    user_id: str,
    barcode: str,
) -> dict[str, Any]:
    """Resolve a unique Mezan piece QR, with a safe legacy order fallback."""
    raw = _text(barcode)
    piece_id = parse_preparation_piece_barcode(raw)
    if piece_id:
        piece = await db[PIECES].find_one(
            {
                "user_id": user_id,
                "piece_id": piece_id,
                "$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ],
            },
            {"_id": 0},
        )
        if not piece:
            raise HTTPException(
                status_code=404,
                detail={"code": "supplier_piece_barcode_not_found"},
            )
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        await validate_supplier_leaf_piece(db, user_id, piece)
        return piece

    if not raw.isdigit():
        raise HTTPException(
            status_code=422,
            detail={"code": "supplier_piece_barcode_invalid"},
        )

    rows = (
        await db[PIECES]
        .find(
            {
                "user_id": user_id,
                "order_number": raw,
                "$or": [
                    {"experiment_archived_at": {"$exists": False}},
                    {"experiment_archived_at": None},
                ],
            },
            {"_id": 0},
        )
        .sort([("file_number", 1), ("order_item_id", 1), ("unit_index", 1)])
        .limit(25)
        .to_list(25)
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail={"code": "supplier_piece_barcode_not_found"},
        )
    if len(rows) == 1:
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        await validate_supplier_leaf_piece(db, user_id, rows[0])
        return rows[0]
    eligible = [row for row in rows if piece_scan_blocker(row) is None]
    raise HTTPException(
        status_code=409,
        detail={
            "code": "legacy_order_barcode_ambiguous",
            "message": (
                "باركود رقم الطلب القديم يطابق أكثر من قطعة. "
                "أعد تنزيل ملف التجهيز لطباعته بباركود القطعة الفريد."
            ),
            "order_number": raw,
            "candidate_count": len(rows),
            "eligible_candidate_count": len(eligible),
        },
    )


def _pending_service_signature(piece: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(
        (
            _text(row.get("service_id")),
            str(_positive_quantity(row.get("required_quantity"))),
        )
        for row in (piece.get("services") or [])
        if _text(row.get("service_id")) and not _service_is_complete(row)
    ))


async def supplier_scan_group_candidates(
    db: Any,
    *,
    user_id: str,
    scanned_piece: dict[str, Any],
    session: dict[str, Any],
    allow_service_addition: bool,
    allow_supplier_reassignment: bool = False,
    allow_direct_assignment: bool = False,
) -> list[dict[str, Any]]:
    """Return interchangeable unreserved pieces for one quantity choice.

    Grouping is deliberately limited to the same materialised preparation
    group. Older rows without a group key remain single-piece scans.
    """
    if scanned_piece.get("bundle_supplier_reference") is not None:
        from bundle_supplier_pieces import validate_supplier_leaf_piece
        await validate_supplier_leaf_piece(db, user_id, scanned_piece)
        # Slot specifications and leaf positions are not interchangeable with
        # their commercial sibling even when they share product and unit 1.
        return [scanned_piece]
    group_key = _text(scanned_piece.get("group_key"))
    batch_id = _text(scanned_piece.get("batch_id"))
    order_item_id = _text(scanned_piece.get("order_item_id"))
    if not group_key or not batch_id or not order_item_id:
        return [scanned_piece]
    candidate_statuses = set(ELIGIBLE_PIECE_STATUSES)
    if allow_direct_assignment:
        candidate_statuses.add(PIECE_STATUS_ASSIGNED)
    rows = (
        await db[PIECES]
        .find(
            {
                "user_id": user_id,
                "group_key": group_key,
                "batch_id": batch_id,
                "order_item_id": order_item_id,
                "bundle_supplier_reference": None,
                "status": {"$in": sorted(candidate_statuses)},
                "$and": [{
                    "$or": [
                        {"experiment_archived_at": {"$exists": False}},
                        {"experiment_archived_at": None},
                    ],
                }],
                "$or": [
                    {"supplier_receiving_session_id": {"$exists": False}},
                    {"supplier_receiving_session_id": None},
                    {"supplier_receiving_session_id": ""},
                ],
            },
            {"_id": 0},
        )
        .sort([("unit_index", 1), ("piece_id", 1)])
        .limit(MAX_SESSION_SCANS)
        .to_list(MAX_SESSION_SCANS)
    )
    supplier_id = (
        (session.get("supplier_snapshot") or {}).get("id")
        or session.get("supplier_id")
    )
    eligible_rows = []
    for row in rows:
        direct_offer = direct_assignment_offer(
            row, session, actor_id=_text(session.get("opened_by")),
            actor_name=_text(session.get("opened_by_name")),
        ) if allow_direct_assignment else None
        if _receiving_piece_scan_blocker(
            row, allow_direct_assignment=direct_offer is not None,
        ):
            continue
        # A quantity choice on a dispatched card is not consent to assign an
        # unowned sibling, including legacy rows with an empty dispatch state.
        if not allow_direct_assignment and not (
            _text(row.get("supplier_id")) or row.get("supplier_receiving_history")
        ):
            continue
        # A one-piece approval cannot silently transfer sibling pieces that
        # belong to other employees or suppliers when quantity > 1.
        if allow_direct_assignment and (
            _text(row.get("supplier_id")) != _text(scanned_piece.get("supplier_id"))
            or _text(row.get("responsible_employee_id"))
            != _text(scanned_piece.get("responsible_employee_id"))
        ):
            continue
        dispatch_blocker = supplier_receiving_dispatch_blocker(row, supplier_id)
        if allow_direct_assignment and direct_offer is None:
            continue
        if dispatch_blocker and not (
            (allow_direct_assignment and direct_offer is not None)
            or (
                allow_supplier_reassignment
                and _text(dispatch_blocker.get("code"))
                == "supplier_piece_dispatched_to_different_supplier"
            )
        ):
            continue
        if supplier_piece_service_blocker(
            row,
            session,
            allow_service_addition=allow_service_addition,
        ):
            continue
        eligible_rows.append(row)

    scanned_id = _text(scanned_piece.get("piece_id"))
    eligible_rows.sort(key=lambda row: (
        0 if _text(row.get("piece_id")) == scanned_id else 1,
        int(row.get("unit_index") or 0),
        _text(row.get("piece_id")),
    ))
    if not eligible_rows:
        # Preserve the precise blocker from the scanned anchor (already
        # received, cancelled, wrong supplier, and so on).
        return [scanned_piece]

    seed = eligible_rows[0]
    expected_signature = _pending_service_signature(seed)
    product_charge_eligible = supplier_piece_product_charge_eligible(seed)
    candidates = [
        row for row in eligible_rows
        if _pending_service_signature(row) == expected_signature
        and supplier_piece_product_charge_eligible(row) == product_charge_eligible
    ]
    candidates.sort(key=lambda row: (
        0 if _text(row.get("piece_id")) == _text(seed.get("piece_id")) else 1,
        int(row.get("unit_index") or 0),
        _text(row.get("piece_id")),
    ))
    return candidates


@profiled("session_events")
async def _recent_session_events(
    db: Any,
    *,
    user_id: str,
    session_id: str,
    limit: int = 100,
    mongo_session: Any = None,
    refresh_product_services: bool = False,
) -> list[dict[str, Any]]:
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    if refresh_product_services:
        # Refresh/approval may only derive quantities and services from a
        # settled receipt set, checked in their existing Mongo transaction.
        await _require_settled_scans(db, user_id, session_id, **kwargs)
    service_updates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    rows = (
        await db[RECEIVING_EVENTS]
        .find(
            {
                "user_id": user_id,
                "session_id": session_id,
                "event_type": "supplier_piece_scanned",
            },
            {
                "_id": 0,
                "user_id": 0,
                "previous_piece_state": 0,
                "previous_piece_present_fields": 0,
            },
            **kwargs,
        )
        .sort("occurred_at", -1)
        .limit(limit)
        .to_list(limit)
    )
    session = await db[SESSIONS].find_one(
        {"user_id": user_id, "id": session_id},
        {"_id": 0},
        **kwargs,
    )
    if session:
        service_catalog = await _supplier_service_catalog(
            db,
            user_id=user_id,
            session=session,
            mongo_session=mongo_session,
        )
        piece_ids = [
            _text(row.get("piece_id"))
            for row in rows
            if _text(row.get("piece_id"))
        ]
        piece_rows = (
            await db[PIECES].find(
                {"user_id": user_id, "piece_id": {"$in": piece_ids}},
                {"_id": 0},
                **kwargs,
            ).to_list(max(1, len(piece_ids)))
            if piece_ids
            else []
        )
        pieces_by_id = {
            _text(row.get("piece_id")): row
            for row in piece_rows
            if _text(row.get("piece_id"))
        }
        product_price_cache: dict[
            tuple[str, str, str, tuple[tuple[str, str], ...]],
            dict[str, Any],
        ] = {}
        for row in rows:
            piece_id = _text(row.get("piece_id"))
            current_piece = pieces_by_id.get(piece_id) or row
            if refresh_product_services:
                live_services = await _supplier_live_piece_services(
                    db,
                    user_id=user_id,
                    piece=current_piece,
                    mongo_session=mongo_session,
                )
                pending_count = sum(
                    1 for service in live_services
                    if not _service_is_complete(service)
                )
                completed_count = len(live_services) - pending_count
                service_plan_status = (
                    "completed" if live_services and pending_count == 0
                    else "pending" if pending_count
                    else "no_external_services"
                )
                row.update({
                    "services": [dict(service) for service in live_services],
                    "service_count": len(live_services),
                    "completed_service_count": completed_count,
                    "remaining_service_count": pending_count,
                    "service_plan_status": service_plan_status,
                })
                if (
                    piece_id
                    and _text(current_piece.get("supplier_receiving_session_id"))
                    == session_id
                    and list(current_piece.get("services") or []) != live_services
                ):
                    now = _now()
                    service_updates.append((
                        {
                            "user_id": user_id,
                            "piece_id": piece_id,
                            "supplier_receiving_session_id": session_id,
                        },
                        {"$set": {
                            "services": [dict(service) for service in live_services],
                            "service_count": len(live_services),
                            "completed_service_count": completed_count,
                            "remaining_service_count": pending_count,
                            "service_plan_status": service_plan_status,
                            "service_plan_updated_at": now,
                            "updated_at": now,
                        }},
                    ))
                    current_piece = {
                        **current_piece,
                        "services": [dict(service) for service in live_services],
                        "service_count": len(live_services),
                        "completed_service_count": completed_count,
                        "remaining_service_count": pending_count,
                        "service_plan_status": service_plan_status,
                    }
            service_piece = {
                **current_piece,
                "services": row.get("services", current_piece.get("services") or []),
            }
            row["invoice_services"] = supplier_piece_invoice_services(
                service_piece,
                session,
                service_catalog,
            )
            if row.get("product_charge_eligible") is False:
                row.update({
                    "reference_product_unit_price_halalas": 0,
                    "reference_product_base_unit_price_halalas": 0,
                    "reference_product_option_cost_halalas": 0,
                    "reference_product_price_complete": True,
                    "reference_product_price_source": ("stock_service_only" if current_piece.get("stock_service_only") else "previous_supplier_invoice"),
                    "product_price_authority": "mezan_v2",
                    "salla_price_fallback_allowed": False,
                })
                continue
            price_piece = {
                **current_piece,
                "variant_id": row.get("variant_id") or current_piece.get("variant_id"),
                "salla_variant_id": (
                    row.get("salla_variant_id")
                    or current_piece.get("salla_variant_id")
                ),
                "sku": row.get("sku") or current_piece.get("sku"),
            }
            cache_key = (
                _text(price_piece.get("product_id")),
                _text(price_piece.get("variant_id") or price_piece.get("salla_variant_id")),
                _text(price_piece.get("sku")).casefold(),
                _supplier_piece_option_signature(price_piece),
                str(price_piece.get("bundle_supplier_reference") or ""),
            )
            if cache_key not in product_price_cache:
                product_price_cache[cache_key] = (
                    await _supplier_product_reference_price(
                        db,
                        user_id=user_id,
                        piece=price_piece,
                        mongo_session=mongo_session,
                    )
                )
            row.update(dict(product_price_cache[cache_key]))
    # Validate the complete draft before persisting any derived service state.
    # Refresh and close supply a transaction, so write errors also roll back
    # previously applied pieces rather than leaving a partially refreshed draft.
    if service_updates and mongo_session is None:
        raise HTTPException(503, detail={"code": "supplier_receiving_atomic_transaction_required"})
    for offset in range(0, len(service_updates), 100):
        batch = service_updates[offset:offset + 100]
        result = await db[PIECES].bulk_write(
            [UpdateOne(selector, update) for selector, update in batch],
            ordered=True, **kwargs,
        )
        if result.matched_count != len(batch):
            raise HTTPException(409, detail={"code": "supplier_receiving_piece_changed"})
    return rows


def _scan_request_shape(payload: SupplierPieceScanRequest) -> dict[str, Any]:
    return {
        "barcode": _text(payload.barcode),
        "quantity": payload.quantity,
        "confirm_supplier_reassignment": bool(payload.confirm_supplier_reassignment),
        "confirm_direct_receiving_assignment": bool(payload.confirm_direct_receiving_assignment),
    }


def _scan_request_event_shape(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "barcode": _text(row.get("scan_request_barcode")),
        "quantity": row.get("scan_request_quantity"),
        "confirm_supplier_reassignment": bool(
            row.get("scan_request_confirm_supplier_reassignment")
        ),
        "confirm_direct_receiving_assignment": bool(
            row.get("scan_request_confirm_direct_receiving_assignment")
        ),
    }



def _merge_supplier_selected_invoice_services(
    existing_services: Any,
    live_services: Any,
    piece_services: Any,
) -> list[dict[str, Any]]:
    """One authoritative public list for scan, recovery and session refresh.

    Live product links are admitted only when the customer's selection matched.
    Services already completed on the physical piece remain excluded. Prefer
    the current selected-service price and quantity over older saved snapshots,
    retaining other previously eligible invoice services by exact service ID.
    """
    completed_ids = {
        _text(row.get("service_id"))
        for row in (piece_services if isinstance(piece_services, list) else [])
        if isinstance(row, dict) and _service_is_complete(row)
    }
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidates, live_selected_only in (
        (live_services, True),
        (existing_services, False),
    ):
        if not isinstance(candidates, list):
            continue
        for raw in candidates:
            if not isinstance(raw, dict):
                continue
            service_id = _text(raw.get("service_id"))
            if (
                not service_id
                or service_id in seen
                or service_id in completed_ids
                or _service_is_complete(raw)
                or (live_selected_only and raw.get("customer_selected") is not True)
            ):
                continue
            merged.append(dict(raw))
            seen.add(service_id)
    return merged


def _scan_request_public_event(row: dict[str, Any]) -> dict[str, Any]:
    public = {
        key: value
        for key, value in row.items()
        if key not in {
            "_id",
            "user_id",
            "previous_piece_state",
            "previous_piece_present_fields",
        }
    }
    if row.get("event_type") == "supplier_piece_scanned":
        public["invoice_services"] = _merge_supplier_selected_invoice_services(
            row.get("invoice_services"),
            row.get("live_invoice_services"),
            row.get("services"),
        )
    return public


def _draft_receipt_provenance(event: dict[str, Any], *, scope: str) -> dict[str, Any]:
    supplier = dict(event.get("supplier_context") or {})
    return {
        "receipt_scope": scope,
        "received_at": event.get("occurred_at"),
        "received_by_name": _text(event.get("receiving_employee_name")) or None,
        "supplier_name": _text(supplier.get("company_name")) or None,
        "session_reference": _text(event.get("session_reference")) or None,
    }


async def _require_settled_scans(db, owner, session_id, **kwargs):
    if await db[ATTEMPTS].find_one({
        "user_id": owner, "session_id": session_id, "state": "in_progress",
    }, {"_id": 1}, **kwargs):
        raise HTTPException(409, detail={"code": "supplier_receiving_scans_pending"})


async def _scan_request_recovery(
    db: Any,
    *,
    user_id: str,
    session_id: str,
    client_request_id: str,
    expected_payload: SupplierPieceScanRequest | None = None,
    event_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Read-only proof for one Build20 scan attempt.

    The event set, not SKU/product matching, is the durable recovery authority.
    A request is committed only when the exact event cardinality and physical
    piece links are complete.
    """
    request_id = _text(client_request_id)
    session = await db[SESSIONS].find_one(
        {"user_id": user_id, "id": session_id},
        {"_id": 0},
    )
    rows = (
        await db[RECEIVING_EVENTS]
        .find(
            {
                "user_id": user_id,
                "session_id": session_id,
                "event_type": {"$in": ["supplier_piece_scanned", "supplier_piece_service_recorded", "supplier_piece_service_simulated"]},
                **({"id": {"$in": event_ids}} if event_ids else {"client_request_id": request_id}),
            },
            {
                "_id": 0,
                "user_id": 0,
                "previous_piece_state": 0,
                "previous_piece_present_fields": 0,
            },
        )
        .sort([("scan_request_index", 1), ("occurred_at", 1), ("piece_id", 1)])
        .limit(MAX_SESSION_SCANS)
        .to_list(MAX_SESSION_SCANS)
    )
    if not rows:
        cancelled = await db[RECEIVING_EVENTS].find_one(
            {
                "user_id": user_id,
                "session_id": session_id,
                "event_type": "supplier_piece_scan_cancelled",
                **({"id": {"$in": event_ids}} if event_ids else {"client_request_id": request_id}),
            },
            {"_id": 0},
        )
        return {
            "ok": True,
            "found": cancelled is not None,
            "committed": False,
            "cancelled": cancelled is not None,
            "client_request_id": request_id,
            "session": _public_session(session) if session else None,
            "piece": None,
            "pieces": [],
            "scan": None,
            "scans": [],
            "selected_quantity": 0,
            "idempotent": True,
            "recovered": True,
        }

    stored_shape = _scan_request_event_shape(rows[0])
    if any(_scan_request_event_shape(row) != stored_shape for row in rows):
        return {
            "ok": True,
            "found": True,
            "committed": False,
            "client_request_id": request_id,
            "session": _public_session(session) if session else None,
            "piece": None,
            "pieces": [],
            "scan": None,
            "scans": [_scan_request_public_event(row) for row in rows],
            "selected_quantity": len(rows),
            "idempotent": True,
            "recovered": True,
            "integrity_error": "scan_request_payload_inconsistent",
        }
    if expected_payload is not None and stored_shape != _scan_request_shape(expected_payload):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "supplier_receiving_scan_request_conflict",
                "client_request_id": request_id,
                "stored": stored_shape,
                "requested": _scan_request_shape(expected_payload),
            },
        )

    sizes = {int(row.get("scan_request_size") or 0) for row in rows}
    indexes = [int(row.get("scan_request_index") or 0) for row in rows]
    piece_ids = [_text(row.get("piece_id")) for row in rows]
    expected_size = next(iter(sizes)) if len(sizes) == 1 else 0
    cardinality_ok = (
        expected_size > 0
        and expected_size == len(rows)
        and indexes == list(range(1, expected_size + 1))
        and all(piece_ids)
        and len(set(piece_ids)) == len(piece_ids)
    )
    if event_ids:
        # A new attempt may recover just one physical piece from an earlier
        # multi-piece request. The committed alias binds exact event identities.
        expected_size = len(event_ids)
        cardinality_ok = (
            len(rows) == expected_size
            and {_text(row.get("id")) for row in rows} == set(event_ids)
            and all(piece_ids) and len(set(piece_ids)) == expected_size
        )
    pieces: list[dict[str, Any]] = []
    if cardinality_ok:
        piece_rows = await db[PIECES].find(
            {"user_id": user_id, "piece_id": {"$in": piece_ids}},
            {"_id": 0},
        ).to_list(expected_size)
        by_id = {_text(row.get("piece_id")): row for row in piece_rows}
        pieces = [by_id[piece_id] for piece_id in piece_ids if piece_id in by_id]
        cardinality_ok = (
            len(pieces) == expected_size
            and all(
                (
                    _text(piece.get("supplier_receiving_session_id")) == session_id
                    and _text(piece.get("receipt_event_id")) == _text(rows[index].get("id"))
                ) or (
                    rows[index].get("event_type") in {"supplier_piece_service_recorded", "supplier_piece_service_simulated"}
                    and bool(rows[index].get("supplier_invoice_id"))
                    and any(
                        _text(history.get("session_id")) == session_id
                        and _text(history.get("invoice_id")) == _text(rows[index].get("supplier_invoice_id"))
                        for history in piece.get("supplier_receiving_history", [])
                    )
                )
                for index, piece in enumerate(pieces)
            )
        )
    public_rows = [_scan_request_public_event(row) for row in rows]
    cancelled_event = None
    if not cardinality_ok:
        cancelled_event = await db[RECEIVING_EVENTS].find_one({
            "user_id": user_id, "session_id": session_id,
            "event_type": "supplier_piece_scan_cancelled",
            **({"id": {"$in": event_ids}} if event_ids else {"client_request_id": request_id}),
        }, {"_id": 1})
    return {
        "ok": True,
        "found": True,
        "committed": bool(cardinality_ok),
        "cancelled": cancelled_event is not None,
        "client_request_id": request_id,
        "session": _public_session(session) if session else None,
        "piece": _public_piece(pieces[0]) if cardinality_ok else None,
        "pieces": [_public_piece(row) for row in pieces] if cardinality_ok else [],
        "scan": public_rows[0] if cardinality_ok else None,
        "scans": public_rows,
        "selected_quantity": expected_size if cardinality_ok else len(rows),
        "requires_quantity_selection": False,
        "idempotent": True,
        "recovered": True,
    }


async def _same_session_piece_scan_recovery(
    db: Any,
    *,
    user_id: str,
    session: dict[str, Any],
    piece: dict[str, Any],
) -> dict[str, Any] | None:
    """Recover one exact physical piece already reserved by this session."""
    session_id = _text(session.get("id"))
    if _text(piece.get("supplier_receiving_session_id")) != session_id:
        return None
    event_id = _text(piece.get("receipt_event_id"))
    if not event_id:
        return None
    event = await db[RECEIVING_EVENTS].find_one(
        {
            "user_id": user_id,
            "session_id": session_id,
            "event_type": "supplier_piece_scanned",
            "id": event_id,
            "piece_id": _text(piece.get("piece_id")),
        },
        {
            "_id": 0,
            "user_id": 0,
            "previous_piece_state": 0,
            "previous_piece_present_fields": 0,
        },
    )
    if not event:
        return None
    public_event = _scan_request_public_event(event)
    return {
        "ok": True,
        "found": True,
        "committed": True,
        "same_session": True,
        "same_session_recovery": True,
        "idempotent": True,
        "recovered": True,
        "client_request_id": _text(event.get("client_request_id")) or None,
        "session": _public_session(session),
        "piece": _public_piece(piece),
        "pieces": [_public_piece(piece)],
        "scan": public_event,
        "scans": [public_event],
        "receipt_provenance": _draft_receipt_provenance(
            event, scope="current_draft"
        ),
        "selected_quantity": 1,
        "requires_quantity_selection": False,
        "draft_piece_reserved": True,
        "financial_invoice_created": False,
        "liability_created": False,
        "salla_updated": False,
        "qoyod_updated": False,
    }


async def _cancellable_session_events(
    db: Any,
    *,
    user_id: str,
    session_id: str,
) -> list[dict[str, Any]]:
    """Return internal scan snapshots, including partially rolled-back retries."""
    return (
        await db[RECEIVING_EVENTS]
        .find(
            {
                "user_id": user_id,
                "session_id": session_id,
                "event_type": {
                    "$in": [
                        "supplier_piece_scanned",
                        "supplier_piece_scan_cancelled",
                    ]
                },
            },
            {"_id": 0},
        )
        .sort("occurred_at", -1)
        .limit(MAX_SESSION_SCANS)
        .to_list(MAX_SESSION_SCANS)
    )


async def _draft_scan_for_barcode(
    db: Any,
    *,
    user_id: str,
    session_id: str,
    barcode: str,
    expected_event_id: str | None = None,
    mongo_session: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve one exact physical QR currently reserved by this open draft."""
    piece_id = parse_preparation_piece_barcode(_text(barcode))
    if not piece_id:
        raise HTTPException(
            status_code=422,
            detail={"code": "supplier_receiving_unique_piece_barcode_required"},
        )
    kwargs = {"session": mongo_session} if mongo_session is not None else {}
    piece = await db[PIECES].find_one(
        {"user_id": user_id, "piece_id": piece_id}, {"_id": 0}, **kwargs
    )
    event = await db[RECEIVING_EVENTS].find_one(
        {
            "user_id": user_id,
            "session_id": session_id,
            "piece_id": piece_id,
            "event_type": "supplier_piece_scanned",
        },
        {"_id": 0},
        **kwargs,
    )
    if not piece or not event or (
        _text(piece.get("supplier_receiving_session_id")) != session_id
        or _text(piece.get("receipt_event_id")) != _text(event.get("id"))
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_piece_not_in_current_draft"},
        )
    if expected_event_id is not None and _text(event.get("id")) != expected_event_id:
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_piece_changed_since_preview"},
        )
    if (
        _text(piece.get("status")) not in ELIGIBLE_PIECE_STATUSES
        or _text(piece.get("active_hold_id"))
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_piece_changed_since_preview"},
        )
    if not isinstance(event.get("previous_piece_state"), dict) or not isinstance(
        event.get("previous_piece_present_fields"), list
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "supplier_receiving_cancel_rollback_unavailable"},
        )
    return piece, event


def make_supplier_receiving_router(
    db: Any,
    current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(
        prefix="/supplier-receiving-v1",
        tags=["Supplier Receiving V1"],
    )

    indexes_ready = False
    indexes_lock = asyncio.Lock()

    async def ensure_indexes_once():
        # Successful definitions persist in Mongo. Only skip repeated DDL for
        # this router/database, never a failed or partially completed setup.
        nonlocal indexes_ready
        if indexes_ready:
            return
        async with indexes_lock:
            if not indexes_ready:
                await ensure_supplier_receiving_indexes(db)
                indexes_ready = True

    register_invoice_history_routes(router, db, current_user, _actor_context, _require_permission, RECEIVE_PERMISSION)

    register_invoice_history_routes(router, db, current_user, _actor_context, _require_permission, RECEIVE_PERMISSION)

    register_display_routes(router, db, current_user, _actor_context, _require_permission, RECEIVE_PERMISSION)
    import sys
    register_recovery(router, db, current_user, sys.modules[__name__])

    install_reconciler(router, db)

    @router.get("/catalog")
    async def catalog(
        limit: int = Query(default=50, ge=1, le=200),
        entry_only: bool = False,
        session_only: bool = False,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        await ensure_indexes_once()
        merchant_id = context["merchant_id"]

        # My Products is personal: both drafts and closed invoice history
        # belong to the authenticated employee, not their colleagues.
        active = await db[SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "opened_by": context["actor_id"],
                "status": {"$in": ["open", "cancelling"]},
            },
            {"_id": 0},
            sort=[("opened_at", DESCENDING)],
        )
        if entry_only:
            suppliers = await db[SUPPLIERS].find(
                {"user_id": merchant_id, "status": {"$ne": "inactive"}},
                {"_id": 0, "id": 1, "company_name": 1, "contact_person": 1, "phone": 1},
            ).sort("company_name", 1).to_list(2000)
            # Navigation only. It cannot bootstrap an invoice, scanned piece
            # list or financial authority; the selected child must read fresh.
            return {"ok": True, "entry_only": True, "read_only": True,
                    "suppliers": suppliers, "active_session": _public_session(active)}
        sessions = [] if session_only else (
            await db[SESSIONS]
            .find(
                {
                    "user_id": merchant_id,
                    "opened_by": context["actor_id"],
                    "status": "closed",
                    "supplier_invoice.id": {"$exists": True, "$ne": ""},
                },
                {"_id": 0},
            )
            .sort([("closed_at", -1), ("id", -1)])
            .limit(limit)
            .to_list(limit)
        )
        suppliers = (
            await db[SUPPLIERS]
            .find(
                {
                    "user_id": merchant_id,
                    "status": {"$ne": "inactive"},
                    **({"id": _text((active or {}).get("supplier_id"))} if session_only else {}),
                },
                {
                    "_id": 0,
                    "id": 1,
                    "company_name": 1,
                    "contact_person": 1,
                    "phone": 1,
                    "email": 1,
                    "status": 1,
                    "service_ids": 1,
                    "service_links": 1,
                },
            )
            .sort("company_name", 1)
            .to_list(2000)
        )
        supplier_service_ids = sorted({
            _text(link.get("service_id"))
            for supplier in suppliers
            for link in (supplier.get("service_links") or [])
            if _text(link.get("service_id"))
        })
        service_rows = (
            await db[RESOURCES].find(
                {
                    "user_id": merchant_id,
                    "id": {"$in": supplier_service_ids},
                    "kind": "service",
                    "track_inventory": {"$ne": True},
                },
                {
                    "_id": 0,
                    "id": 1,
                    "name": 1,
                    "code": 1,
                    "unit": 1,
                    "unit_cost": 1,
                },
            ).sort("name", 1).to_list(max(1, len(supplier_service_ids)))
            if supplier_service_ids
            else []
        )
        eligible_count = None if session_only else await db[PIECES].count_documents(
            {
                "user_id": merchant_id,
                "status": {"$in": sorted(ELIGIBLE_PIECE_STATUSES)},
                "$and": [
                    {"$or": [
                        {"experiment_archived_at": {"$exists": False}},
                        {"experiment_archived_at": None},
                    ]},
                    {"$or": [
                        {"supplier_receiving_session_id": {"$exists": False}},
                        {"supplier_receiving_session_id": None},
                        {"supplier_receiving_session_id": ""},
                    ]},
                ],
            }
        )
        return {
            "ok": True,
            "suppliers": suppliers,
            "service_catalog": service_rows,
            "active_session": _public_session(active),
            "active_session_scans": (
                await _recent_session_events(
                    db,
                    user_id=merchant_id,
                    session_id=_text(active.get("id")),
                    limit=MAX_SESSION_SCANS,
                )
                if active and not session_only
                else []
            ),
            "sessions": [
                view
                for row in sessions
                if (view := _catalog_session_view(row, context=context)) is not None
            ],
            **({"session_only": True, "session_refresh_required": True}
               if session_only else {"eligible_piece_count": eligible_count}),
            "permissions": {
                "can_open": True,
                "can_scan": True,
                "can_close": True,
                "can_cancel": True,
                "can_edit_product_price": (
                    EDIT_PRODUCT_PRICE_PERMISSION in context["permissions"]
                ),
                "can_edit_service_price": (
                    EDIT_SERVICE_PRICE_PERMISSION in context["permissions"]
                ),
                "can_add_service": (
                    ADD_PRODUCT_SERVICE_PERMISSION in context["permissions"]
                ),
            },
            "barcode_mode": "unique_piece_qr",
            "legacy_order_barcode_requires_unique_piece": True,
            "financial_invoice_created_automatically": True,
            "liability_created_automatically": True,
            "supplier_source": "mezan_suppliers_v2",
            "legacy_supplier_data_used": False,
            "mezan_only": True,
            "qoyod_write_enabled": False,
        }


    @router.get("/sessions/{session_id}/search")
    async def search_supplier_receiving_order(
        session_id: str,
        q: str = Query(min_length=1, max_length=160),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_closed"},
            )
        return await _supplier_receiving_search(
            db,
            user_id=context["merchant_id"],
            session=session,
            query=q,
        )


    @router.get("/sessions/{session_id}/search")
    async def search_supplier_receiving_order(
        session_id: str,
        q: str = Query(min_length=1, max_length=160),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_closed"},
            )
        return await _supplier_receiving_search(
            db,
            user_id=context["merchant_id"],
            session=session,
            query=q,
        )


    @router.get(
        "/sessions/{session_id}/products/{product_id}/service-candidates"
    )
    async def supplier_invoice_service_candidates(
        session_id: str,
        product_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        _require_permission(context, ADD_PRODUCT_SERVICE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_closed"},
            )
        product, candidates, _product_links, _option_links = (
            await _supplier_invoice_service_candidate_context(
                db,
                user_id=context["merchant_id"],
                session=session,
                product_id=product_id,
            )
        )
        return {
            "ok": True,
            "product": {
                "id": _text(product.get("mezan_product_id") or product.get("id")),
                "salla_product_id": _text(product.get("salla_product_id")),
                "name": _text(product.get("name")) or "منتج",
                "sku": _text(product.get("sku")),
            },
            "services": [
                {
                    "id": _text(row.get("id")),
                    "name": _text(row.get("name")) or _text(row.get("id")),
                    "code": _text(row.get("code")),
                    "unit": _text(row.get("unit")) or "job",
                    "unit_cost": row.get("unit_cost"),
                    "unit_price_halalas": int(
                        _halalas(row.get("unit_cost")) or 0
                    ),
                }
                for row in candidates
            ],
            "existing_product_services_hidden": True,
            "existing_option_services_hidden": True,
            "historical_invoices_immutable": True,
        }

    @router.post(
        "/sessions/{session_id}/products/{product_id}/services/{service_id}",
        status_code=201,
    )
    async def add_permanent_supplier_invoice_service(
        session_id: str,
        product_id: str,
        service_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        _require_permission(context, ADD_PRODUCT_SERVICE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_closed"},
            )
        mongo_client = getattr(db, "client", None)
        if mongo_client is None or not hasattr(mongo_client, "start_session"):
            raise HTTPException(
                status_code=503,
                detail={"code": "supplier_receiving_atomic_transaction_required"},
            )
        async with await mongo_client.start_session() as mongo_session:
            async with mongo_session.start_transaction():
                fresh_session = await db[SESSIONS].find_one(
                    {
                        "user_id": context["merchant_id"],
                        "id": session_id,
                        "status": "open",
                        "opened_by": context["actor_id"],
                    },
                    {"_id": 0},
                    session=mongo_session,
                )
                if not fresh_session:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "supplier_receiving_session_closed"},
                    )
                result = await _apply_permanent_supplier_invoice_service(
                    db,
                    context=context,
                    actor=user,
                    session=fresh_session,
                    product_id=product_id,
                    service_id=service_id,
                    mongo_session=mongo_session,
                )
        return {
            "ok": True,
            "product": {
                "id": _text(
                    result["product"].get("mezan_product_id")
                    or result["product"].get("id")
                ),
                "salla_product_id": _text(
                    result["product"].get("salla_product_id")
                ),
                "name": _text(result["product"].get("name")) or "منتج",
                "sku": _text(result["product"].get("sku")),
            },
            "service": {
                **result["invoice_service"],
                "unit_cost": result["service"].get("unit_cost"),
            },
            "impacted_uninvoiced_piece_count": (
                result["impacted_uninvoiced_piece_count"]
            ),
            "impacted_active_scan_count": (
                result["impacted_active_scan_count"]
            ),
            "historical_invoices_changed": False,
            "permanent_for_future_orders": True,
        }

    from supplier_warehouse import attach_supplier_warehouse
    attach_supplier_warehouse(router, db, current_user)

    @router.get("/invoices/{invoice_id}")
    async def get_supplier_invoice(
        invoice_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        invoice = await _supplier_invoice_for_viewer(
            db,
            context=context,
            invoice_id=invoice_id,
        )
        if invoice.get("financial_integrity_contract") == INVOICE_INTEGRITY_CONTRACT:
            invoice = await measured("integrity_read", verify_persisted_supplier_invoice(
                db, user_id=context["merchant_id"], invoice_id=invoice_id,
                session_id=invoice.get("session_id"), supplier_id=invoice.get("supplier_id"),
            ))
        # Presentation is additive. A missing historical snapshot must not
        # invalidate a verified financial readback or fabricate piece metadata.
        public = _public_supplier_invoice(invoice)
        try:
            public["display"] = await load_invoice_display(db, invoice, context["merchant_id"])
        except ValueError as exc:
            public["display"] = None
            public["display_error"] = public_display_error(exc)
        return {"ok": True, "supplier_invoice": public}

    @router.post("/invoices/{invoice_id}/reverse")
    async def reverse_supplier_invoice(invoice_id: str, user: dict = Depends(current_user)):
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        invoice = await _supplier_invoice_for_actor(db, context=context, invoice_id=invoice_id)
        raise HTTPException(409, detail={
            "code": "supplier_native_reversal_reconciliation_required",
            "original_txn_group_id": invoice.get("mz2_txn_group_id"),
            "message": "Invoice reversal is disabled until payment/allocation reconciliation is integrated.",
        })

    @router.get("/invoices/{invoice_id}/pdf")
    async def download_supplier_invoice_pdf(
        invoice_id: str,
        user: dict = Depends(current_user),
    ) -> Response:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        invoice = await _supplier_invoice_for_viewer(
            db,
            context=context,
            invoice_id=invoice_id,
        )
        if invoice.get("financial_integrity_contract") == INVOICE_INTEGRITY_CONTRACT:
            invoice = await measured("integrity_read", verify_persisted_supplier_invoice(
                db, user_id=context["merchant_id"], invoice_id=invoice_id,
                session_id=invoice.get("session_id"), supplier_id=invoice.get("supplier_id"),
            ))
        # Canonical finalized piece snapshots select the product/variant image.
        # Do not replace that historical selection with a current catalog image.
        invoice_for_pdf = {**invoice}
        try:
            invoice_for_pdf["display"] = await load_invoice_display(db, invoice_for_pdf, context["merchant_id"])
        except ValueError as exc:
            raise HTTPException(409, detail={"code": public_display_error(exc)}) from None
        images = await measured("pdf_images", prepare_invoice_images(db, context["merchant_id"], invoice_for_pdf))
        content = await measured("pdf_render", run_in_threadpool(generate_supplier_invoice_pdf, invoice_for_pdf, images=images))
        filename = _supplier_invoice_filename(invoice)
        fallback = f"supplier-invoice-{_text(invoice.get('invoice_number')) or invoice_id}.pdf"
        return Response(
            content=content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{fallback}"; '
                    f"filename*=UTF-8''{quote(filename)}"
                )
            },
        )

    @router.post("/invoices/{invoice_id}/share-evidence")
    async def upload_supplier_invoice_share_evidence(
        invoice_id: str,
        file: UploadFile = File(...),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        invoice = await _supplier_invoice_for_actor(
            db,
            context=context,
            invoice_id=invoice_id,
        )
        content_type = _text(file.content_type).casefold()
        if content_type not in ALLOWED_SHARE_EVIDENCE_TYPES:
            raise HTTPException(
                status_code=422,
                detail={"code": "supplier_invoice_share_evidence_image_required"},
            )
        try:
            content = await file.read(MAX_SHARE_EVIDENCE_BYTES + 1)
        finally:
            await file.close()
        if not content or len(content) > MAX_SHARE_EVIDENCE_BYTES:
            raise HTTPException(
                status_code=422,
                detail={"code": "supplier_invoice_share_evidence_size_invalid"},
            )
        if not _share_evidence_signature_matches(content_type, content):
            raise HTTPException(
                status_code=422,
                detail={"code": "supplier_invoice_share_evidence_image_invalid"},
            )
        now = _now()
        evidence_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"supplier-invoice-share:{context['merchant_id']}:{invoice_id}",
        ))
        await db[SUPPLIER_INVOICE_SHARE_EVIDENCE].update_one(
            {"user_id": context["merchant_id"], "invoice_id": invoice_id},
            {
                "$set": {
                    "id": evidence_id,
                    "content": content,
                    "content_type": content_type,
                    "filename": _text(file.filename) or "supplier-share-evidence",
                    "size": len(content),
                    "uploaded_by": context["actor_id"],
                    "uploaded_by_name": _actor_name(user),
                    "uploaded_at": now,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        updated = await db[SUPPLIER_INVOICES].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": invoice_id,
                "supplier_approved_by": invoice.get("supplier_approved_by"),
            },
            {"$set": {
                "share_status": "evidence_uploaded",
                "share_evidence_id": evidence_id,
                "share_evidence_uploaded_at": now,
                "share_evidence_uploaded_by": context["actor_id"],
                "share_confirmed": False,
                "updated_at": now,
            }},
            return_document=ReturnDocument.AFTER,
        )
        await db[SESSIONS].update_one(
            {"user_id": context["merchant_id"], "id": invoice.get("session_id")},
            {"$set": {
                "supplier_invoice.share_status": "evidence_uploaded",
                "supplier_invoice.share_confirmed": False,
                "supplier_invoice.share_evidence_uploaded_at": now,
                "updated_at": now,
            }},
        )
        await db[RECEIVING_EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "session_id": invoice.get("session_id"),
            "event_type": "supplier_invoice_share_evidence_uploaded",
            "supplier_invoice_id": invoice_id,
            "actor_id": context["actor_id"],
            "actor_name": _actor_name(user),
            "occurred_at": now,
            "mezan_only": True,
        })
        return {
            "ok": True,
            "supplier_invoice": _public_supplier_invoice(updated),
            "share_confirmation_required": True,
        }

    @router.get("/invoices/{invoice_id}/share-evidence")
    async def get_supplier_invoice_share_evidence(
        invoice_id: str,
        user: dict = Depends(current_user),
    ) -> Response:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        await _supplier_invoice_for_viewer(
            db,
            context=context,
            invoice_id=invoice_id,
            projection={"_id": 0, "id": 1, "supplier_approved_by": 1},
        )
        evidence = await db[SUPPLIER_INVOICE_SHARE_EVIDENCE].find_one(
            {"user_id": context["merchant_id"], "invoice_id": invoice_id},
            {"_id": 0},
        )
        if not evidence:
            raise HTTPException(
                status_code=404,
                detail={"code": "supplier_invoice_share_evidence_not_found"},
            )
        return Response(
            content=evidence.get("content") or b"",
            media_type=_text(evidence.get("content_type")) or "image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @router.post("/invoices/{invoice_id}/confirm-share")
    async def confirm_supplier_invoice_share(
        invoice_id: str,
        payload: SupplierInvoiceShareConfirmRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        invoice = await _supplier_invoice_for_actor(
            db,
            context=context,
            invoice_id=invoice_id,
        )
        if _text(invoice.get("share_status")) == "confirmed":
            return {"ok": True, "supplier_invoice": _public_supplier_invoice(invoice)}
        evidence = await db[SUPPLIER_INVOICE_SHARE_EVIDENCE].find_one(
            {"user_id": context["merchant_id"], "invoice_id": invoice_id},
            {"_id": 0, "id": 1},
        )
        if not evidence:
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_invoice_share_evidence_required"},
            )
        now = _now()
        updated = await db[SUPPLIER_INVOICES].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": invoice_id,
                "share_status": {"$ne": "confirmed"},
            },
            {"$set": {
                "share_status": "confirmed",
                "share_confirmed": True,
                "shared_at": now,
                "shared_by": context["actor_id"],
                "shared_by_name": _actor_name(user),
                "share_note": _text(payload.note) or None,
                "updated_at": now,
            }},
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            updated = await _supplier_invoice_for_actor(
                db,
                context=context,
                invoice_id=invoice_id,
            )
        await db[SESSIONS].update_one(
            {"user_id": context["merchant_id"], "id": invoice.get("session_id")},
            {"$set": {
                "supplier_invoice.share_status": "confirmed",
                "supplier_invoice.share_confirmed": True,
                "supplier_invoice.shared_at": now,
                "supplier_invoice.shared_by_name": _actor_name(user),
                "updated_at": now,
            }},
        )
        await db[RECEIVING_EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "session_id": invoice.get("session_id"),
            "event_type": "supplier_invoice_share_confirmed",
            "supplier_invoice_id": invoice_id,
            "supplier_id": invoice.get("supplier_id"),
            "actor_id": context["actor_id"],
            "actor_name": _actor_name(user),
            "occurred_at": now,
            "note": _text(payload.note) or None,
            "mezan_only": True,
        })
        return {"ok": True, "supplier_invoice": _public_supplier_invoice(updated)}

    @router.post("/sessions", status_code=201)
    async def open_session(
        payload: SupplierReceivingSessionCreateRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        await ensure_indexes_once()
        merchant_id = context["merchant_id"]
        existing_request = await db[SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "client_request_id": _text(payload.client_request_id),
            },
            {"_id": 0},
        )
        if existing_request:
            if (
                _text(existing_request.get("supplier_id")) != _text(payload.supplier_id)
                or _text(existing_request.get("opened_by")) != context["actor_id"]
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_request_conflict"},
                )
            return {"ok": True, "session": _public_session(existing_request)}

        open_session_row = await db[SESSIONS].find_one(
            {
                "user_id": merchant_id,
                "opened_by": context["actor_id"],
                "status": {"$in": ["open", "cancelling"]},
            },
            {"_id": 0},
        )
        if open_session_row:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "supplier_receiving_open_session_exists",
                    "session": _public_session(open_session_row),
                },
            )
        supplier = await db[SUPPLIERS].find_one(
            {
                "user_id": merchant_id,
                "id": _text(payload.supplier_id),
                "status": {"$ne": "inactive"},
            },
            {
                "_id": 0,
                "id": 1,
                "company_name": 1,
                "contact_person": 1,
                "phone": 1,
                "email": 1,
                "status": 1,
                "service_ids": 1,
                "service_links": 1,
            },
        )
        if not supplier:
            raise HTTPException(
                status_code=404,
                detail={"code": "supplier_receiving_supplier_not_found"},
            )
        now = _now()
        session_id = f"supplier-receiving-{uuid.uuid4().hex}"
        row = {
            "id": session_id,
            "reference": _session_reference(now, session_id),
            "user_id": merchant_id,
            "client_request_id": _text(payload.client_request_id),
            "status": "open",
            "supplier_id": _text(supplier.get("id")),
            "supplier_snapshot": supplier,
            "supplier_context_only": False,
            "supplier_operational_linked": True,
            "supplier_service_link_status": (
                "catalog_linked"
                if list(supplier.get("service_links") or [])
                else "not_required"
            ),
            "opened_by": context["actor_id"],
            "opened_by_name": _actor_name(user),
            "opened_at": now,
            "note": _text(payload.note) or None,
            "scan_count": 0,
            "order_numbers": [],
            "file_numbers": [],
            "preparation_employee_ids": [],
            "created_at": now,
            "updated_at": now,
            "financial_invoice_created": False,
            "liability_created": False,
            "mezan_only": True,
            "salla_updated": False,
            "qoyod_updated": False,
        }
        try:
            await db[SESSIONS].insert_one(dict(row))
        except DuplicateKeyError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_open_session_exists"},
            ) from exc
        await db[RECEIVING_EVENTS].insert_one(
            {
                "id": uuid.uuid4().hex,
                "user_id": merchant_id,
                "session_id": session_id,
                "event_type": "supplier_receiving_session_opened",
                "supplier_context": supplier,
                "actor_id": context["actor_id"],
                "actor_name": _actor_name(user),
                "occurred_at": now,
                "mezan_only": True,
                "salla_updated": False,
                "qoyod_updated": False,
            }
        )
        return {"ok": True, "session": _public_session(row)}

    @router.get("/sessions/{session_id}")
    async def get_session(
        session_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        return {
            "ok": True,
            "session": _public_session(session),
            "scans": await _recent_session_events(
                db,
                user_id=context["merchant_id"],
                session_id=session_id,
                limit=MAX_SESSION_SCANS,
            ),
        }

    @router.post("/sessions/{session_id}/refresh")
    async def refresh_session(
        session_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Rebuild the open invoice draft from current Mezan costs and services."""
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_not_open"},
            )
        mongo_client = getattr(db, "client", None)
        if mongo_client is None or not hasattr(mongo_client, "start_session"):
            raise HTTPException(503, detail={"code": "supplier_receiving_atomic_transaction_required"})

        async def refresh_draft(mongo_session):
            # Serialize against another refresh and against close/cancel. The
            # actor-scoped session must still be open inside this transaction.
            fresh_session = await db[SESSIONS].find_one_and_update(
                {"user_id": context["merchant_id"], "id": session_id,
                 "opened_by": session.get("opened_by"), "status": "open"},
                {"$set": {"updated_at": _now()}},
                return_document=ReturnDocument.AFTER,
                session=mongo_session,
            )
            if not fresh_session:
                raise HTTPException(409, detail={"code": "supplier_receiving_session_not_open"})
            await expire_session_attempts(ScanDatabase(db, mongo_session), context["merchant_id"], session_id)
            scans = await _recent_session_events(
                db,
                user_id=context["merchant_id"],
                session_id=session_id,
                limit=MAX_SESSION_SCANS,
                mongo_session=mongo_session,
                refresh_product_services=True,
            )
            return {"ok": True, "session": _public_session(fresh_session),
                    "scans": scans, "refreshed": True}

        async with await mongo_client.start_session() as mongo_session:
            return await mongo_session.with_transaction(refresh_draft)


    @router.get("/sessions/{session_id}/scan-requests/{client_request_id}")
    async def get_scan_request(
        session_id: str,
        client_request_id: str,
        user: dict = Depends(current_user),
        client_expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        return await read_outcome(
            db, owner=context["merchant_id"], session_id=session_id,
            request_id=client_request_id,
            client_expires_at=client_expires_at,
            proof=lambda proof_db, **kw: _scan_request_recovery(
                proof_db, user_id=context["merchant_id"], session_id=session_id,
                client_request_id=client_request_id, **kw),
        )

    @router.post("/sessions/{session_id}/scan")
    async def scan_piece(session_id: str, payload: SupplierPieceScanRequest, user: dict = Depends(current_user)):
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        await _session_for_actor(db, context=context, session_id=session_id)
        async def recover():
            return await read_outcome(
                db, owner=context["merchant_id"], session_id=session_id,
                request_id=_text(payload.client_request_id),
                client_expires_at=payload.client_expires_at,
                proof=lambda proof_db, **kw: _scan_request_recovery(
                    proof_db, user_id=context["merchant_id"], session_id=session_id,
                    client_request_id=_text(payload.client_request_id), **kw),
            )
        return await run_scan(
            db, owner=context["merchant_id"], actor=context["actor_id"],
            session_id=session_id, request_id=_text(payload.client_request_id),
            shape=_scan_request_shape(payload), recover=recover,
            client_expires_at=payload.client_expires_at,
            callback=lambda scoped, token: _scan_piece_in_transaction(scoped, token, session_id, payload, user),
        )

    async def _scan_piece_in_transaction(
        db: Any,
        lock_token: str,
        session_id: str,
        payload: SupplierPieceScanRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_closed"},
            )
        barcode = _text(payload.barcode)
        client_request_id = _text(payload.client_request_id)
        if client_request_id:
            existing_request = await _scan_request_recovery(
                db,
                user_id=context["merchant_id"],
                session_id=session_id,
                client_request_id=client_request_id,
                expected_payload=payload,
            )
            if existing_request["found"]:
                if existing_request["committed"]:
                    await db[SESSIONS].update_one(
                        {"user_id": context["merchant_id"], "id": session_id, "scan_lock_token": lock_token},
                        {"$unset": {"scan_lock_token": "", "scan_lock_started_at": "", "scan_lock_expires_at": ""}},
                    )
                    return existing_request
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": (
                            "supplier_receiving_scan_request_cancelled"
                            if existing_request.get("cancelled")
                            else "supplier_receiving_scan_request_incomplete"
                        ),
                        "client_request_id": client_request_id,
                    },
                )
        if int(session.get("scan_count") or 0) >= MAX_SESSION_SCANS:
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_scan_limit"},
            )
        session = await db[SESSIONS].find_one({
            "user_id": context["merchant_id"], "id": session_id,
            "status": "open", "opened_by": context["actor_id"],
            "scan_lock_token": lock_token, "$expr": {"$gt": ["$scan_lock_expires_at", "$$NOW"]},
        })
        if not session:
            raise HTTPException(409, detail={"code": "supplier_receiving_scan_lease_lost"})
        reserved_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        try:
            scanned_piece = await resolve_scanned_piece(
                db,
                user_id=context["merchant_id"],
                barcode=barcode,
            )
            # Read CURRENT merchant policy before interpreting an unstarted
            # piece. Explicit consent below still precedes every reservation.
            supplier_assignment_optional = await is_optional(
                db, context["merchant_id"], FIELD_SUPPLIER,
            )
            offered = direct_assignment_offer(
                scanned_piece, session,
                actor_id=context["actor_id"], actor_name=_actor_name(user),
            )
            direct_offer = offered if supplier_assignment_optional else None
            scanned_blocker = _receiving_piece_scan_blocker(
                scanned_piece, allow_direct_assignment=direct_offer is not None,
            )
            if scanned_blocker:
                raise HTTPException(status_code=409, detail=scanned_blocker)
            scanned_reserved_session_id = _text(
                scanned_piece.get("supplier_receiving_session_id")
            )
            if scanned_reserved_session_id:
                if scanned_reserved_session_id == session_id:
                    same_session_result = await _same_session_piece_scan_recovery(
                        db,
                        user_id=context["merchant_id"],
                        session=session,
                        piece=scanned_piece,
                    )
                    if same_session_result is not None:
                        return same_session_result
                reserved_event = await db[RECEIVING_EVENTS].find_one(
                    {
                        "user_id": context["merchant_id"],
                        "session_id": scanned_reserved_session_id,
                        "piece_id": _text(scanned_piece.get("piece_id")),
                        "id": _text(scanned_piece.get("receipt_event_id")),
                        "event_type": "supplier_piece_scanned",
                    },
                    {"_id": 0},
                )
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "supplier_piece_already_in_receiving_session",
                        "session_id": scanned_reserved_session_id,
                        "same_session": scanned_reserved_session_id == session_id,
                        "piece_id": _text(scanned_piece.get("piece_id")),
                        "receipt_event_id": _text(scanned_piece.get("receipt_event_id"))
                        or None,
                        **(
                            _draft_receipt_provenance(
                                reserved_event, scope="current_draft"
                                if scanned_reserved_session_id == session_id
                                else "other_draft",
                            )
                            if reserved_event else {}
                        ),
                    },
                )
            if offered and not supplier_assignment_optional:
                raise HTTPException(status_code=409, detail={
                    "code": "supplier_piece_not_dispatched",
                    "message": "إسناد المورد إجباري: يجب أن يرسلها الموظف المسند إليه أولًا.",
                    "dispatch_status": _text(
                        scanned_piece.get("supplier_dispatch_status")
                    ),
                })
            if direct_offer and not payload.confirm_direct_receiving_assignment:
                raise HTTPException(status_code=409, detail=direct_offer)
            if (
                not _text(scanned_piece.get("supplier_id"))
                and not direct_offer
                and not list(scanned_piece.get("supplier_receiving_history") or [])
            ):
                raise HTTPException(status_code=409, detail={
                    "code": "supplier_receiving_unassigned_dispatch_inconsistent",
                    "message": "سجل إرسال القطعة بلا هوية مورد؛ أوقف الاستلام وراجع إسنادها.",
                })
            candidates = await supplier_scan_group_candidates(
                db,
                user_id=context["merchant_id"],
                scanned_piece=scanned_piece,
                session=session,
                allow_service_addition=(
                    ADD_PRODUCT_SERVICE_PERMISSION in context["permissions"]
                ),
                allow_supplier_reassignment=payload.confirm_supplier_reassignment,
                allow_direct_assignment=bool(direct_offer),
            )
            # The card QR anchors to its first physical piece. If that piece
            # was already completed, the first still-eligible piece on the
            # same exact card becomes the scan target.
            piece = candidates[0]
            piece_experiment_run_id = _text(piece.get("experiment_run_id"))
            session_experiment_run_id = _text(session.get("experiment_run_id"))
            if (
                session_experiment_run_id
                and piece_experiment_run_id != session_experiment_run_id
            ) or (
                not session_experiment_run_id
                and session.get("experiment_mode") is True
                and not piece_experiment_run_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_experiment_mode_mismatch"},
                )
            if not piece_experiment_run_id and session_experiment_run_id:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_experiment_mode_mismatch"},
                )
            await enforce_stage_instructions(
                db,
                user_id=context["merchant_id"],
                order_number=_text(piece.get("order_number")),
                order_item_id=_text(piece.get("order_item_id")),
                piece_id=_text(piece.get("piece_id")),
                stage="supplier_receiving",
                actor_id=context["actor_id"],
            )
            blocker = _receiving_piece_scan_blocker(
                piece, allow_direct_assignment=direct_offer is not None,
            )
            if blocker:
                raise HTTPException(status_code=409, detail=blocker)
            dispatch_blocker = supplier_receiving_dispatch_blocker(
                piece,
                (session.get("supplier_snapshot") or {}).get("id")
                or session.get("supplier_id"),
            )
            if dispatch_blocker and not (
                direct_offer and payload.confirm_direct_receiving_assignment
            ):
                is_supplier_mismatch = (
                    _text(dispatch_blocker.get("code"))
                    == "supplier_piece_dispatched_to_different_supplier"
                )
                if not (
                    is_supplier_mismatch
                    and payload.confirm_supplier_reassignment
                ):
                    supplier = dict(session.get("supplier_snapshot") or {})
                    detail = dict(dispatch_blocker)
                    if is_supplier_mismatch:
                        detail.update({
                            "requires_supplier_reassignment_confirmation": True,
                            "new_supplier_id": _text(supplier.get("id"))
                            or _text(session.get("supplier_id")),
                            "new_supplier_name": _text(supplier.get("company_name"))
                            or "المورد الجديد",
                        })
                    raise HTTPException(status_code=409, detail=detail)
            reserved_session_id = _text(piece.get("supplier_receiving_session_id"))
            if reserved_session_id:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "supplier_piece_already_in_receiving_session",
                        "session_id": reserved_session_id,
                        "same_session": reserved_session_id == session_id,
                    },
                )
            service_catalog = await _supplier_service_catalog(
                db,
                user_id=context["merchant_id"],
                session=session,
            )
            service_blocker = supplier_piece_service_blocker(
                piece,
                session,
                allow_service_addition=(
                    ADD_PRODUCT_SERVICE_PERMISSION in context["permissions"]
                ),
            )
            if service_blocker:
                raise HTTPException(status_code=409, detail=service_blocker)
            if payload.quantity is None and len(candidates) > 1:
                await db[SESSIONS].update_one(
                    {
                        "user_id": context["merchant_id"],
                        "id": session_id,
                        "scan_lock_token": lock_token,
                    },
                    {
                        "$set": {"updated_at": _now()},
                        "$unset": {
                            "scan_lock_token": "",
                            "scan_lock_started_at": "",
                            "scan_lock_expires_at": "",
                        },
                    },
                )
                return {
                    "ok": True,
                    "requires_quantity_selection": True,
                    "barcode": barcode,
                    "available_quantity": len(candidates),
                    "quantity_options": list(range(1, len(candidates) + 1)),
                    "supplier_reassignment_confirmed": (
                        payload.confirm_supplier_reassignment
                    ),
                    "direct_receiving_assignment_confirmed": bool(
                        payload.confirm_direct_receiving_assignment
                    ),
                    "piece": _public_piece(piece),
                    "product": {
                        "product_id": piece.get("product_id"),
                        "product_name": piece.get("product_name") or "منتج",
                        "sku": piece.get("sku"),
                        "selected_image_url": piece.get("selected_image_url"),
                    },
                }
            selected_quantity = int(payload.quantity or 1)
            if selected_quantity > len(candidates):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "supplier_receiving_quantity_exceeds_available",
                        "available_quantity": len(candidates),
                    },
                )
            if int(session.get("scan_count") or 0) + selected_quantity > MAX_SESSION_SCANS:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_session_scan_limit"},
                )

            selected_candidates = candidates[:selected_quantity]
            selected_run_ids = {
                _text(row.get("experiment_run_id")) for row in selected_candidates
            }
            if selected_run_ids != {piece_experiment_run_id}:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_experiment_mode_mismatch"},
                )
            if piece_experiment_run_id and not session_experiment_run_id:
                experiment_session_result = await db[SESSIONS].update_one(
                    {
                        "user_id": context["merchant_id"],
                        "id": session_id,
                        "status": "open",
                        "opened_by": context["actor_id"],
                        "scan_lock_token": lock_token,
                        "scan_count": 0,
                    },
                    {"$set": {
                        "experiment_mode": True,
                        "experiment_run_id": piece_experiment_run_id,
                        "experiment_generation": int(piece.get("experiment_generation") or 1),
                        "financial_writes_allowed": False,
                        "liability_created": False,
                        "updated_at": _now(),
                    }},
                )
                if not experiment_session_result.modified_count:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "supplier_receiving_experiment_mode_mismatch"},
                    )
                session.update({
                    "experiment_mode": True,
                    "experiment_run_id": piece_experiment_run_id,
                    "experiment_generation": int(piece.get("experiment_generation") or 1),
                    "financial_writes_allowed": False,
                })

            now = _now()
            receiving_supplier = dict(session.get("supplier_snapshot") or {})
            receiving_supplier_id = (
                _text(receiving_supplier.get("id"))
                or _text(session.get("supplier_id"))
            )
            receiving_supplier_name = (
                _text(receiving_supplier.get("company_name"))
                or "المورد الجديد"
            )
            for original_piece in selected_candidates:
                piece_id = _text(original_piece.get("piece_id"))
                candidate_dispatch_blocker = supplier_receiving_dispatch_blocker(
                    original_piece,
                    receiving_supplier_id,
                )
                supplier_reassigned = bool(
                    candidate_dispatch_blocker
                    and _text(candidate_dispatch_blocker.get("code"))
                    == "supplier_piece_dispatched_to_different_supplier"
                    and payload.confirm_supplier_reassignment
                )
                candidate_direct_offer = (
                    direct_assignment_offer(
                        original_piece,
                        session,
                        actor_id=context["actor_id"],
                        actor_name=_actor_name(user),
                    )
                    if supplier_assignment_optional else None
                )
                if candidate_direct_offer and not payload.confirm_direct_receiving_assignment:
                    raise HTTPException(status_code=409, detail=candidate_direct_offer)
                partial_assignment_patch = supplier_partial_receipt_assignment_patch(
                    piece=original_piece,
                    session=session,
                    actor=user,
                    assigned_at=now,
                )
                patch = supplier_receipt_piece_patch(
                    session=session,
                    actor=user,
                    piece_id=piece_id,
                    barcode=barcode,
                    received_at=now,
                )
                if candidate_direct_offer:
                    patch.update(direct_assignment_patch(
                        piece=original_piece,
                        offer=candidate_direct_offer,
                        session_id=session_id,
                        actor_id=context["actor_id"],
                        actor_name=_actor_name(user),
                        at=now,
                    ))
                elif partial_assignment_patch:
                    patch.update(partial_assignment_patch)
                elif supplier_reassigned:
                    patch.update({
                        "supplier_id": receiving_supplier_id,
                        "supplier_name": receiving_supplier_name,
                        "supplier_reassigned_from_id": _text(
                            original_piece.get("supplier_id")
                        ) or None,
                        "supplier_reassigned_from_name": _text(
                            original_piece.get("supplier_name")
                        ) or None,
                        "supplier_reassigned_at": now,
                        "supplier_reassigned_by_id": context["actor_id"],
                        "supplier_reassigned_by_name": _actor_name(user),
                        "supplier_reassignment_session_id": session_id,
                    })
                reservation_statuses = set(ELIGIBLE_PIECE_STATUSES)
                if candidate_direct_offer and payload.confirm_direct_receiving_assignment:
                    reservation_statuses.add(PIECE_STATUS_ASSIGNED)
                updated_piece = await db[PIECES].find_one_and_update(
                    {
                        "user_id": context["merchant_id"],
                        "piece_id": piece_id,
                        "status": {"$in": sorted(reservation_statuses)},
                        "supplier_id": original_piece.get("supplier_id"),
                        "supplier_dispatch_status": original_piece.get("supplier_dispatch_status"),
                        "responsible_employee_id": original_piece.get("responsible_employee_id"),
                        **({"active_hold_id": {"$in": [None, ""]}}
                           if candidate_direct_offer else {}),
                        "$or": [
                            {"supplier_receiving_session_id": {"$exists": False}},
                            {"supplier_receiving_session_id": None},
                            {"supplier_receiving_session_id": ""},
                        ],
                    },
                    {"$set": patch},
                    return_document=ReturnDocument.AFTER,
                )
                if not updated_piece:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_piece_scan_conflict",
                            "message": "تغيّرت إحدى قطع الكمية أثناء المسح؛ حاول مرة أخرى.",
                            "piece_id": piece_id,
                        },
                    )
                reserved_rows.append((original_piece, updated_piece))

            updated_pieces = [row for _before, row in reserved_rows]
            updated_session = await db[SESSIONS].find_one_and_update(
                {
                    "user_id": context["merchant_id"],
                    "id": session_id,
                    "status": "open",
                    "opened_by": context["actor_id"],
                    "scan_lock_token": lock_token,
                },
                {
                    "$inc": {"scan_count": selected_quantity},
                    "$addToSet": {
                        "order_numbers": {"$each": sorted({
                            _text(row.get("order_number")) for row in updated_pieces
                            if _text(row.get("order_number"))
                        })},
                        "file_numbers": {"$each": sorted({
                            _text(row.get("file_number")) for row in updated_pieces
                            if _text(row.get("file_number"))
                        })},
                        "preparation_employee_ids": {"$each": sorted({
                            _text(row.get("responsible_employee_id")) for row in updated_pieces
                            if _text(row.get("responsible_employee_id"))
                        })},
                    },
                    "$set": {"last_scanned_at": now, "updated_at": now},
                },
                return_document=ReturnDocument.AFTER,
            )
            if updated_session:
                session = updated_session
            else:
                raise HTTPException(409, detail={"code": "supplier_receiving_scan_lease_lost"})

            events: list[dict[str, Any]] = []
            for original_piece, updated_piece in reserved_rows:
                history = list(original_piece.get("supplier_receiving_history") or [])
                previous_receipt = (
                    history[-1] if history and isinstance(history[-1], dict) else {}
                )
                event = {
                    "id": _text(updated_piece.get("receipt_event_id")),
                    "user_id": context["merchant_id"],
                    "session_id": session_id,
                    "session_reference": _text(session.get("reference")),
                    "event_type": "supplier_piece_scanned",
                    "piece_id": _text(updated_piece.get("piece_id")),
                    "batch_id": _text(updated_piece.get("batch_id")),
                    "file_number": _text(updated_piece.get("file_number")),
                    "order_number": _text(updated_piece.get("order_number")),
                    "order_item_id": _text(updated_piece.get("order_item_id")),
                    "unit_index": updated_piece.get("unit_index"),
                    **({"bundle_supplier_reference": dict(updated_piece["bundle_supplier_reference"]),
                        "bundle_supplier_specifications": dict(updated_piece["bundle_supplier_specifications"])}
                       if updated_piece.get("bundle_supplier_reference") is not None else {}),
                    "product_id": updated_piece.get("product_id"),
                    "product_name": updated_piece.get("product_name"),
                    "sku": updated_piece.get("sku"),
                    "variant_id": updated_piece.get("variant_id")
                    or updated_piece.get("salla_variant_id"),
                    "selected_image_url": updated_piece.get("selected_image_url"),
                    "preparation_employee_id": _text(
                        updated_piece.get("responsible_employee_id")
                    ),
                    "preparation_employee_name": _text(
                        updated_piece.get("responsible_employee_name")
                    ),
                    "receiving_employee_id": context["actor_id"],
                    "receiving_employee_name": _actor_name(user),
                    "services": list(updated_piece.get("services") or []),
                    "customer_service_instructions": list(
                        updated_piece.get("customer_service_instructions") or []
                    ),
                    "invoice_services": supplier_piece_invoice_services(
                        updated_piece,
                        session,
                        service_catalog,
                    ),
                    "remaining_service_count": int(
                        updated_piece.get("remaining_service_count") or 0
                    ),
                    "supplier_context": dict(session.get("supplier_snapshot") or {}),
                    "prior_receipt": {
                        "invoice_id": _text(previous_receipt.get("invoice_id")) or None,
                        "session_reference": _text(previous_receipt.get("session_reference")) or None,
                        "supplier_name": _text(previous_receipt.get("supplier_name")) or None,
                        "received_by_name": _text(previous_receipt.get("received_by_name")) or None,
                        "received_at": previous_receipt.get("received_at"),
                    } if previous_receipt else None,
                    "supplier_service_link_status": "draft_not_recorded",
                    "direct_receiving_assignment_confirmed": bool(
                        candidate_direct_offer
                        and payload.confirm_direct_receiving_assignment
                    ),
                    "previous_responsible_employee_id": (
                        _text(original_piece.get("responsible_employee_id")) or None
                    ),
                    "previous_responsible_employee_name": (
                        _text(original_piece.get("responsible_employee_name")) or None
                    ),
                    # Employee custody stays unchanged until supplier invoice approval.
                    "responsibility_transferred_in_draft": False,
                    "supplier_assigned_at_receipt": bool(
                        updated_piece.get("supplier_assigned_at_receipt") is True
                        and _text(original_piece.get("supplier_id"))
                        != _text(updated_piece.get("supplier_id"))
                    ),
                    "supplier_assignment_mode": _text(
                        updated_piece.get("supplier_assignment_mode")
                    ) or None,
                    "supplier_reassigned": bool(
                        _text(original_piece.get("supplier_id"))
                        != _text(updated_piece.get("supplier_id"))
                        and updated_piece.get("supplier_assigned_at_receipt") is not True
                    ),
                    "supplier_reassigned_from_id": (
                        _text(original_piece.get("supplier_id")) or None
                    ),
                    "supplier_reassigned_from_name": (
                        _text(original_piece.get("supplier_name")) or None
                    ),
                    "scanned_barcode": barcode,
                    "scanned_group_quantity": selected_quantity,
                    "occurred_at": now,
                    "financial_invoice_created": False,
                    "liability_created": False,
                    "mezan_only": True,
                    "salla_updated": False,
                    "qoyod_updated": False,
                }
                if client_request_id:
                    event.update({
                        "client_request_id": client_request_id,
                        "scan_request_barcode": barcode,
                        "scan_request_quantity": payload.quantity,
                        "scan_request_confirm_supplier_reassignment": bool(
                            payload.confirm_supplier_reassignment
                        ),
                        "scan_request_confirm_direct_receiving_assignment": bool(
                            payload.confirm_direct_receiving_assignment
                        ),
                        "scan_request_index": len(events) + 1,
                        "scan_request_size": selected_quantity,
                    })
                if _text(updated_piece.get("experiment_run_id")):
                    event.update({
                        "experiment_mode": True,
                        "experiment_run_id": _text(updated_piece.get("experiment_run_id")),
                        "experiment_generation": int(updated_piece.get("experiment_generation") or 1),
                        "financial_writes_allowed": False,
                    })
                product_charge_eligible = supplier_piece_product_charge_eligible(
                    original_piece
                )
                event["product_charge_eligible"] = product_charge_eligible
                event.update(supplier_piece_reference_price(updated_piece))
                product_reference = await _supplier_product_reference_price(
                    db,
                    user_id=context["merchant_id"],
                    piece=updated_piece,
                )
                if not product_charge_eligible:
                    product_reference.update({
                        "reference_product_unit_price_halalas": 0,
                        "reference_product_price_complete": True,
                        "reference_product_price_source": ("stock_service_only" if original_piece.get("stock_service_only") else "previous_supplier_invoice"),
                    })
                event.update(product_reference)
                event.update(supplier_receipt_previous_piece_state(original_piece))
                await db[RECEIVING_EVENTS].update_one(
                    {"id": event["id"]},
                    {"$setOnInsert": event},
                    upsert=True,
                )
                await db[PIECE_EVENTS].update_one(
                    {"id": event["id"]},
                    {"$setOnInsert": event},
                    upsert=True,
                )
                events.append(event)
        finally:
            # Every exit, including early recovery and cancellation, is token scoped.
            # On exceptions Mongo aborts the entire receipt; outer settlement
            # fences the durable attempt before releasing its admission lease.
            await db[SESSIONS].update_one(
                {"user_id": context["merchant_id"], "id": session_id, "scan_lock_token": lock_token},
                {"$unset": {"scan_lock_token": "", "scan_lock_started_at": "", "scan_lock_expires_at": ""}},
            )
        public_events = [_scan_request_public_event(event) for event in events]
        return {
            "ok": True,
            "client_request_id": client_request_id or None,
            "idempotent": False,
            "recovered": False,
            "piece": _public_piece(reserved_rows[0][1]),
            "pieces": [_public_piece(row) for _before, row in reserved_rows],
            "session": _public_session(session),
            "scan": public_events[0],
            "scans": public_events,
            "selected_quantity": len(public_events),
            "requires_quantity_selection": False,
            "supplier_assigned_at_receipt": any(
                event.get("supplier_assigned_at_receipt") is True
                for event in public_events
            ),
            "supplier_service_link_applied": False,
            "draft_piece_reserved": True,
            "financial_invoice_created": False,
            "liability_created": False,
            "salla_updated": False,
            "qoyod_updated": False,
        }

    @router.get("/sessions/{session_id}/scans/lookup")
    async def lookup_draft_scan(
        session_id: str,
        barcode: str = Query(min_length=1, max_length=500),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Preview one exact draft reservation before the employee confirms removal."""
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db, context=context, session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_not_open"},
            )
        piece, event = await _draft_scan_for_barcode(
            db,
            user_id=context["merchant_id"],
            session_id=session_id,
            barcode=barcode,
        )
        return {
            "ok": True,
            "piece_id": _text(piece.get("piece_id")),
            "event_id": _text(event.get("id")),
            "product_name": _text(event.get("product_name")) or "منتج",
            "sku": _text(event.get("sku")) or None,
            "order_number": _text(event.get("order_number")) or None,
            "receipt_provenance": _draft_receipt_provenance(
                event, scope="current_draft",
            ),
        }

    @router.post("/sessions/{session_id}/scans/remove")
    async def remove_draft_scan(
        session_id: str,
        payload: SupplierReceivingPieceRemoveRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Atomically release one scanned piece, leaving the open draft intact."""
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db, context=context, session_id=session_id,
        )
        if _text(session.get("status")) != "open":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_not_open"},
            )
        piece_id = parse_preparation_piece_barcode(_text(payload.barcode))
        if not piece_id:
            raise HTTPException(
                status_code=422,
                detail={"code": "supplier_receiving_unique_piece_barcode_required"},
            )
        mongo_client = getattr(db, "client", None)
        if mongo_client is None or not hasattr(mongo_client, "start_session"):
            raise HTTPException(
                status_code=503,
                detail={"code": "supplier_receiving_atomic_transaction_required"},
            )

        async def remove_one(tx: Any) -> dict[str, Any]:
            merchant_id = context["merchant_id"]
            now = _now()
            lock_token = uuid.uuid4().hex
            locked = await db[SESSIONS].find_one_and_update(
                {
                    "user_id": merchant_id,
                    "id": session_id,
                    "status": "open",
                    "opened_by": context["actor_id"],
                    "$or": [
                        {"scan_lock_token": {"$exists": False}},
                        {"scan_lock_token": None},
                        {"scan_lock_expires_at": {"$lte": now}},
                    ],
                },
                {
                    "$set": {
                        "scan_lock_token": lock_token,
                        "scan_lock_expires_at": now + timedelta(seconds=SCAN_LOCK_SECONDS),
                        "updated_at": now,
                    },
                },
                return_document=ReturnDocument.AFTER,
                session=tx,
            )
            if not locked:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_scan_busy"},
                )
            piece = await db[PIECES].find_one(
                {"user_id": merchant_id, "piece_id": piece_id},
                {"_id": 0}, session=tx,
            )
            # A lost response can safely return the result of the same
            # cancellation, provided the piece has not been re-scanned here.
            if piece and _text(piece.get("supplier_receiving_session_id")) != session_id:
                cancelled_event = await db[RECEIVING_EVENTS].find_one(
                    {
                        "user_id": merchant_id,
                        "session_id": session_id,
                        "piece_id": piece_id,
                        "id": payload.expected_event_id,
                        "event_type": "supplier_piece_scan_cancelled",
                    },
                    {"_id": 0}, session=tx,
                )
                if cancelled_event:
                    await db[SESSIONS].update_one(
                        {
                            "user_id": merchant_id, "id": session_id,
                            "status": "open", "scan_lock_token": lock_token,
                        },
                        {"$unset": {
                            "scan_lock_token": "", "scan_lock_expires_at": "",
                        }},
                        session=tx,
                    )
                    return {
                        "ok": True, "removed": True, "idempotent": True,
                        "piece_id": piece_id, "session": _public_session(locked),
                        "financial_invoice_created": False,
                        "liability_created": False,
                        "salla_updated": False, "qoyod_updated": False,
                    }
            piece, event = await _draft_scan_for_barcode(
                db,
                user_id=merchant_id,
                session_id=session_id,
                barcode=payload.barcode,
                expected_event_id=payload.expected_event_id,
                mongo_session=tx,
            )
            result = await db[PIECES].update_one(
                {
                    "user_id": merchant_id,
                    "piece_id": piece_id,
                    "supplier_receiving_session_id": session_id,
                    "receipt_event_id": payload.expected_event_id,
                    "status": {"$in": sorted(ELIGIBLE_PIECE_STATUSES)},
                    "active_hold_id": {"$in": [None, ""]},
                },
                supplier_receipt_piece_rollback_update(event),
                session=tx,
            )
            if result.modified_count != 1:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_piece_changed_since_preview"},
                )
            cancelled = {
                "event_type": "supplier_piece_scan_cancelled",
                "original_event_type": "supplier_piece_scanned",
                "rolled_back": True,
                "rolled_back_at": now,
                "rolled_back_by": context["actor_id"],
                "rolled_back_by_name": _actor_name(user),
                "financial_invoice_created": False,
                "liability_created": False,
                "salla_updated": False,
                "qoyod_updated": False,
            }
            for collection in (RECEIVING_EVENTS, PIECE_EVENTS):
                event_update = await db[collection].update_one(
                    {
                        "user_id": merchant_id,
                        "session_id": session_id,
                        "piece_id": piece_id,
                        "id": payload.expected_event_id,
                        "event_type": "supplier_piece_scanned",
                    },
                    {"$set": cancelled},
                    session=tx,
                )
                if event_update.modified_count != 1:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "supplier_receiving_piece_changed_since_preview"},
                    )
            remaining = await db[RECEIVING_EVENTS].find(
                {
                    "user_id": merchant_id,
                    "session_id": session_id,
                    "event_type": "supplier_piece_scanned",
                },
                {
                    "_id": 0,
                    "order_number": 1,
                    "file_number": 1,
                    "preparation_employee_id": 1,
                    "occurred_at": 1,
                },
                session=tx,
            ).to_list(MAX_SESSION_SCANS)
            summary = {
                "scan_count": len(remaining),
                "order_numbers": sorted({
                    _text(row.get("order_number")) for row in remaining
                    if _text(row.get("order_number"))
                }),
                "file_numbers": sorted({
                    _text(row.get("file_number")) for row in remaining
                    if _text(row.get("file_number"))
                }),
                "preparation_employee_ids": sorted({
                    _text(row.get("preparation_employee_id")) for row in remaining
                    if _text(row.get("preparation_employee_id"))
                }),
                "last_scanned_at": max(
                    (row["occurred_at"] for row in remaining if row.get("occurred_at")),
                    default=None,
                ),
                "updated_at": now,
            }
            updated = await db[SESSIONS].find_one_and_update(
                {
                    "user_id": merchant_id, "id": session_id,
                    "status": "open", "opened_by": context["actor_id"],
                    "scan_lock_token": lock_token,
                },
                {
                    "$set": summary,
                    "$unset": {"scan_lock_token": "", "scan_lock_expires_at": ""},
                },
                return_document=ReturnDocument.AFTER,
                session=tx,
            )
            if not updated:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_piece_changed_since_preview"},
                )
            return {
                "ok": True, "removed": True, "idempotent": False,
                "piece_id": piece_id, "session": _public_session(updated),
                "financial_invoice_created": False,
                "liability_created": False,
                "salla_updated": False, "qoyod_updated": False,
            }

        async with await mongo_client.start_session() as tx:
            return await tx.with_transaction(remove_one)

    @router.post("/sessions/{session_id}/cancel")
    async def cancel_session(session_id: str, payload: SupplierReceivingSessionCancelRequest, user: dict = Depends(current_user)):
        return await transaction(
            db, lambda scoped: _cancel_session_atomic(scoped, session_id, payload, user)
        )

    async def _cancel_session_atomic(
        db: Any,
        session_id: str,
        payload: SupplierReceivingSessionCancelRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        status = _text(session.get("status"))
        if status == "cancelled":
            return {
                "ok": True,
                "session": _public_session(session),
                "cancelled": True,
            }
        if status == "closed":
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_closed"},
            )
        if status not in {"open", "cancelling"}:
            raise HTTPException(
                status_code=409,
                detail={"code": "supplier_receiving_session_not_open"},
            )

        scans = await _cancellable_session_events(
            db,
            user_id=context["merchant_id"],
            session_id=session_id,
        )
        unavailable = [
            scan
            for scan in scans
            if not scan.get("rolled_back")
            and (
                not isinstance(scan.get("previous_piece_state"), dict)
                or not isinstance(scan.get("previous_piece_present_fields"), list)
            )
        ]
        if unavailable:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "supplier_receiving_cancel_rollback_unavailable",
                    "piece_count": len(unavailable),
                },
            )

        now = _now()
        if status == "open":
            session = await db[SESSIONS].find_one_and_update(
                {
                    "user_id": context["merchant_id"],
                    "id": session_id,
                    "status": "open",
                    "opened_by": context["actor_id"],
                },
                {
                    "$set": {
                        "status": "cancelling",
                        "cancellation_started_at": now,
                        "cancelled_by": context["actor_id"],
                        "cancelled_by_name": _actor_name(user),
                        "cancel_note": _text(payload.note) or None,
                        "updated_at": now,
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if not session:
                latest = await db[SESSIONS].find_one(
                    {"user_id": context["merchant_id"], "id": session_id},
                    {"_id": 0, "status": 1},
                )
                if _text((latest or {}).get("status")) == "open":
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "supplier_receiving_scan_busy"},
                    )
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_session_cancel_conflict"},
                )

        # Claim the session before fencing its attempts. Concurrent scans either
        # commit before this transaction's snapshot or lose their write fence.
        await cancel_session_attempts(
            db, context["merchant_id"], session_id, finished_at=now,
        )
        rolled_back_count = 0
        for scan in scans:
            if scan.get("rolled_back") is True:
                rolled_back_count += 1
                continue
            try:
                rollback_update = supplier_receipt_piece_rollback_update(scan)
            except ValueError as exc:
                raise HTTPException(
                    status_code=409,
                    detail={"code": str(exc)},
                ) from exc
            result = await db[PIECES].update_one(
                {
                    "user_id": context["merchant_id"],
                    "piece_id": _text(scan.get("piece_id")),
                    "supplier_receiving_session_id": session_id,
                    "receipt_event_id": _text(scan.get("id")),
                },
                rollback_update,
            )
            if not result.modified_count:
                latest_piece = await db[PIECES].find_one(
                    {
                        "user_id": context["merchant_id"],
                        "piece_id": _text(scan.get("piece_id")),
                    },
                    {
                        "_id": 0,
                        "supplier_receiving_session_id": 1,
                        "receipt_event_id": 1,
                    },
                )
                if (
                    _text((latest_piece or {}).get("supplier_receiving_session_id"))
                    == session_id
                    or _text((latest_piece or {}).get("receipt_event_id"))
                    == _text(scan.get("id"))
                ):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_cancel_piece_conflict",
                            "piece_id": _text(scan.get("piece_id")),
                        },
                    )
            rollback_event_patch = {
                "event_type": "supplier_piece_scan_cancelled",
                "original_event_type": "supplier_piece_scanned",
                "rolled_back": True,
                "rolled_back_at": now,
                "rolled_back_by": context["actor_id"],
                "rolled_back_by_name": _actor_name(user),
                "cancel_note": _text(payload.note) or None,
                "financial_invoice_created": False,
                "liability_created": False,
                "salla_updated": False,
                "qoyod_updated": False,
            }
            await db[RECEIVING_EVENTS].update_one(
                {
                    "user_id": context["merchant_id"],
                    "session_id": session_id,
                    "id": _text(scan.get("id")),
                },
                {"$set": rollback_event_patch},
            )
            await db[PIECE_EVENTS].update_one(
                {
                    "user_id": context["merchant_id"],
                    "id": _text(scan.get("id")),
                },
                {"$set": rollback_event_patch},
            )
            rolled_back_count += 1

        cancelled_at = _now()
        updated = await db[SESSIONS].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": session_id,
                "status": "cancelling",
                "opened_by": context["actor_id"],
            },
            {
                "$set": {
                    "status": "cancelled",
                    "cancelled_at": cancelled_at,
                    "cancelled_by": context["actor_id"],
                    "cancelled_by_name": _actor_name(user),
                    "cancel_note": _text(payload.note) or None,
                    "cancelled_piece_count": rolled_back_count,
                    "updated_at": cancelled_at,
                    "financial_invoice_created": False,
                    "liability_created": False,
                    "salla_updated": False,
                    "qoyod_updated": False,
                },
                "$unset": {
                    "scan_lock_token": "",
                    "scan_lock_started_at": "",
                    "scan_lock_expires_at": "",
                    "operational_invoice": "",
                },
            },
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            latest = await db[SESSIONS].find_one(
                {"user_id": context["merchant_id"], "id": session_id},
                {"_id": 0},
            )
            if _text((latest or {}).get("status")) == "cancelled":
                updated = latest
            else:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_session_cancel_conflict"},
                )

        event_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"supplier-receiving-cancel:{context['merchant_id']}:{session_id}",
        ).hex
        await db[RECEIVING_EVENTS].update_one(
            {"id": event_id},
            {
                "$setOnInsert": {
                    "id": event_id,
                    "user_id": context["merchant_id"],
                    "session_id": session_id,
                    "session_reference": _text(updated.get("reference")),
                    "event_type": "supplier_receiving_session_cancelled",
                    "rolled_back_piece_count": rolled_back_count,
                    "actor_id": context["actor_id"],
                    "actor_name": _actor_name(user),
                    "note": _text(payload.note) or None,
                    "occurred_at": cancelled_at,
                    "financial_invoice_created": False,
                    "liability_created": False,
                    "mezan_only": True,
                    "salla_updated": False,
                    "qoyod_updated": False,
                }
            },
            upsert=True,
        )
        return {
            "ok": True,
            "session": _public_session(updated),
            "cancelled": True,
            "rolled_back_piece_count": rolled_back_count,
            "operational_invoice_created": False,
            "financial_invoice_created": False,
            "liability_created": False,
            "salla_updated": False,
            "qoyod_updated": False,
        }

    @router.post("/sessions/{session_id}/close")
    async def close_session(
        session_id: str,
        payload: SupplierReceivingSessionCloseRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, RECEIVE_PERMISSION)
        await ensure_indexes_once()
        session = await _session_for_actor(
            db,
            context=context,
            session_id=session_id,
        )
        effective_actor = {**user, "id": context["actor_id"], "name": _actor_name(user)}
        native_mode = (await transition_state(db, context["merchant_id"]))["state"] == "v2_active"
        request_hash = close_payload_hash(payload)
        admitted_fence = session.get("close_fence", 0)
        if (payload.client_request_id is None) != (payload.close_fence is None):
            raise HTTPException(422, detail={"code": "supplier_invoice_attempt_identity_required"})

        async def closed_result(closed: dict[str, Any], tx: Any = None) -> dict[str, Any]:
            kw = {"session": tx} if tx is not None else {}
            operation = closed.get("close_operation") or {}
            if payload.client_request_id and operation.get("client_request_id") != payload.client_request_id:
                raise HTTPException(409, detail={"code": "supplier_invoice_other_close_attempt"})
            saved = await db[SUPPLIER_INVOICES].find_one(
                {"user_id": context["merchant_id"], "session_id": session_id}, {"_id": 0}, **kw,
            )
            require_invoice_integrity(isinstance(saved, dict), "closed_session_without_invoice")
            if saved.get("mz2_financial_contract") == "mz2_supplier_invoice_v1" and saved.get("mz2_close_payload_hash") != request_hash:
                raise HTTPException(409, detail={"code": "supplier_native_close_payload_conflict"})
            if operation.get("request_hash") and operation["request_hash"] != request_hash:
                raise HTTPException(409, detail={"code": "supplier_invoice_close_payload_conflict"})
            if saved.get("experiment_mode") is not True:
                saved = await verify_persisted_supplier_invoice(
                    db, user_id=context["merchant_id"], invoice_id=saved.get("id"),
                    session_id=session_id, supplier_id=closed.get("supplier_id"),
                    expected_total=payload.confirmed_total_halalas, actor_id=context["actor_id"], mongo_session=tx,
                )
            if payload.expected_supplier_id is not None:
                require_invoice_integrity(saved.get("supplier_id") == payload.expected_supplier_id, "selected_supplier_mismatch")
            return {
                "ok": True, "session": _public_session(closed),
                "supplier_invoice": _public_supplier_invoice(saved),
                "financial_invoice_created": saved.get("financial_invoice_created"),
                "liability_created": saved.get("liability_created"),
                "financial_integrity_verified": saved.get("financial_integrity_verified") is True,
                "experiment_mode": saved.get("experiment_mode"),
                "experiment_run_id": saved.get("experiment_run_id"),
                "idempotent": True, "qoyod_updated": False, "salla_updated": False,
            }

        if _text(session.get("status")) == "closed" and not native_mode:
            return await closed_result(session)
        if _text(session.get("status")) not in ({"open", "closed"} if native_mode else {"open"}):
            raise HTTPException(409, detail={"code": "supplier_receiving_session_not_open"})
        mongo_client = getattr(db, "client", None)
        if mongo_client is None or not hasattr(mongo_client, "start_session"):
            raise HTTPException(
                status_code=503,
                detail={"code": "supplier_receiving_atomic_transaction_required"},
            )

        async def finalize(mongo_session: Any) -> dict[str, Any]:
            merchant_id = context["merchant_id"]
            if native_mode:
                fresh_context = await _actor_context(db, user)
                _require_permission(fresh_context, RECEIVE_PERMISSION)
                if fresh_context["actor_id"] != context["actor_id"] or fresh_context["merchant_id"] != merchant_id:
                    raise HTTPException(403, detail={"code": "supplier_native_actor_scope_changed"})
            fresh_session = await db[SESSIONS].find_one(
                {
                    "user_id": merchant_id,
                    "id": session_id,
                    "opened_by": context["actor_id"],
                },
                {"_id": 0},
                session=mongo_session,
            )
            if fresh_session and _text(fresh_session.get("status")) == "closed":
                return await closed_result(fresh_session, mongo_session)
            if not fresh_session or _text(fresh_session.get("status")) != "open":
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_session_close_conflict"},
                )
            require_close_generation(fresh_session, payload, admitted_fence)
            # Write the same row used by reconciliation before financial work.
            await db[SESSIONS].update_one({"user_id": merchant_id, "id": session_id},
                {"$inc": {"close_transaction_fence": 1}}, session=mongo_session)
            now = _now()
            lock_expires_at = fresh_session.get("scan_lock_expires_at")
            # Motor's default codec returns Mongo UTC dates without tzinfo.
            # Normalize the instant; an unproven lock must still block close.
            if isinstance(lock_expires_at, datetime) and lock_expires_at.tzinfo is None:
                lock_expires_at = lock_expires_at.replace(tzinfo=timezone.utc)
            if (
                fresh_session.get("scan_lock_token")
                and (not isinstance(lock_expires_at, datetime) or lock_expires_at > now)
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_scan_busy"},
                )
            scans = await _recent_session_events(
                db,
                user_id=merchant_id,
                session_id=session_id,
                limit=MAX_SESSION_SCANS,
                mongo_session=mongo_session,
                refresh_product_services=True,
            )
            actual_count = len(scans)
            scanned_piece_ids = [
                _text(row.get("piece_id"))
                for row in scans
                if _text(row.get("piece_id"))
            ]
            current_pieces = await db[PIECES].find(
                {
                    "user_id": merchant_id,
                    "piece_id": {"$in": scanned_piece_ids},
                    "supplier_receiving_session_id": session_id,
                },
                {"_id": 0},
                session=mongo_session,
            ).to_list(MAX_SESSION_SCANS)
            current_by_id = {
                _text(row.get("piece_id")): row for row in current_pieces
            }
            if (
                len(scanned_piece_ids) != len(set(scanned_piece_ids))
                or set(current_by_id) != set(scanned_piece_ids)
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_invoice_piece_mismatch"},
                )
            for piece_id in scanned_piece_ids:
                piece = current_by_id[piece_id]
                blocker = piece_scan_blocker(piece)
                if blocker or _text(piece.get("active_hold_id")):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_piece_stopped_before_invoice",
                            "piece_id": piece_id,
                            "hold_id": _text(piece.get("active_hold_id")) or None,
                            "stop_type": _text(piece.get("hold_stop_type")) or None,
                            "message": (
                                _text(piece.get("hold_note"))
                                or _text((blocker or {}).get("message"))
                                or "توقفت القطعة بعد المسح؛ لم تُنشأ الفاتورة."
                            ),
                        },
                    )
            experiment_run_id = supplier_invoice_experiment_run_id(scans)
            current_run_ids = {
                _text(row.get("experiment_run_id"))
                for row in current_pieces
                if _text(row.get("experiment_run_id"))
            }
            if (
                (experiment_run_id and current_run_ids != {experiment_run_id})
                or (not experiment_run_id and current_run_ids)
                or _text(fresh_session.get("experiment_run_id"))
                not in {"", experiment_run_id or ""}
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_experiment_mode_mismatch"},
                )
            is_experiment = bool(experiment_run_id)
            service_catalog = await _supplier_service_catalog(
                db,
                user_id=merchant_id,
                session=fresh_session,
                mongo_session=mongo_session,
            )
            draft = build_supplier_receiving_invoice(
                session=fresh_session,
                scans=scans,
                requested_lines=payload.invoice_lines,
                saved_at=now,
                permissions=set((fresh_context if native_mode else context)["permissions"]),
                service_catalog=service_catalog,
            )
            if payload.purchase_tax:
                if not native_mode or is_experiment:
                    raise HTTPException(409, detail={"code": "MZ2_SUPPLIER_TAX_IDENTITY_REQUIRED"})
                draft["purchase_tax"] = payload.purchase_tax.model_dump()
                draft["total_halalas"] += payload.purchase_tax.amount_halalas
            require_invoice_integrity(
                bool(fresh_session.get("supplier_id")) and fresh_session.get("supplier_id")
                == (fresh_session.get("supplier_snapshot") or {}).get("id"), "session_supplier_snapshot_mismatch",
            )
            if payload.expected_supplier_id is not None:
                require_invoice_integrity(fresh_session["supplier_id"] == payload.expected_supplier_id, "selected_supplier_mismatch")
            if payload.confirmed_total_halalas is not None:
                require_invoice_integrity(draft["total_halalas"] == payload.confirmed_total_halalas, "confirmed_amount_mismatch")
            if not is_experiment:
                await _check_prior_invoice_components(
                    db, merchant_id, session_id, draft["lines"], scans, current_by_id, mongo_session
                )
            invoice_id = f"msiv2_{uuid.uuid5(uuid.NAMESPACE_URL, f'{merchant_id}:{session_id}').hex}"
            invoice_number = _text(fresh_session.get("reference")).replace(
                "SR-", "SI-TEST-" if is_experiment else "SI-", 1
            )
            supplier = dict(fresh_session.get("supplier_snapshot") or {})
            invoice = {
                **draft,
                "id": invoice_id,
                "mz2_close_payload_hash": request_hash if native_mode else None,
                "accounting_date": payload.accounting_date.isoformat() if payload.accounting_date else None,
                "invoice_number": invoice_number,
                "reference": invoice_number,
                "user_id": merchant_id,
                "session_id": session_id,
                "session_reference": _text(fresh_session.get("reference")),
                "supplier_id": _text(supplier.get("id")),
                "supplier_snapshot": supplier,
                "status": "experiment_completed" if is_experiment else "payable_posted",
                "payment_status": "not_applicable" if is_experiment else "unpaid",
                "paid_halalas": 0,
                "outstanding_halalas": 0 if is_experiment else int(draft["total_halalas"]),
                "supplier_approved_at": now,
                "supplier_approved_by": context["actor_id"],
                "approved_by": context["actor_id"],
                "financial_integrity_contract": INVOICE_INTEGRITY_CONTRACT if not is_experiment else None,
                "financial_integrity_verified": not is_experiment,
                "supplier_approved_by_name": _actor_name(user),
                "payable_posted_at": None if is_experiment else now,
                "approved_at": now,
                "created_at": now,
                "updated_at": now,
                "financial_invoice_created": not is_experiment,
                "liability_created": not is_experiment,
                "share_required": not is_experiment,
                "share_status": "not_required" if is_experiment else "pending",
                "share_confirmed": bool(is_experiment),
                "legacy_supplier_data_used": False,
                "qoyod_updated": False,
                "salla_updated": False,
                "experiment_mode": is_experiment,
                "experiment_run_id": experiment_run_id,
                "financial_writes_allowed": not is_experiment,
            }
            if is_experiment:
                invoice["price_changes"] = [
                    {
                        **change,
                        "applied": False,
                        "simulation_only": True,
                        "experiment_run_id": experiment_run_id,
                    }
                    for change in (invoice.get("price_changes") or [])
                ]
                invoice["price_updates_applied"] = False
                invoice["ledger_txn_group_id"] = None
                invoice["ledger_entry_ids"] = []
                ledger = None
            else:
                invoice["price_changes"] = await apply_supplier_invoice_price_changes(
                    db,
                    user_id=merchant_id,
                    actor=user,
                    invoice_id=invoice_id,
                    changes=list(invoice.get("price_changes") or []),
                    changed_at=now,
                    mongo_session=mongo_session,
                )
                invoice["price_updates_applied"] = True
                writer = post_native_invoice if native_mode else _post_supplier_invoice_ledger
                ledger = await writer(
                    db,
                    user_id=merchant_id,
                    actor=effective_actor,
                    invoice=invoice,
                    mongo_session=mongo_session,
                )
                invoice["ledger_txn_group_id"] = ledger["txn_group_id"]
                invoice["ledger_entry_ids"] = ledger["entry_ids"]
            if is_experiment:
                invoice["added_product_services"] = [
                    {
                        **addition,
                        "applied": False,
                        "simulation_only": True,
                        "experiment_run_id": experiment_run_id,
                    }
                    for addition in (invoice.get("added_product_services") or [])
                ]
            await db[SUPPLIER_INVOICES].insert_one(
                dict(invoice),
                session=mongo_session,
            )

            added_pairs: set[tuple[str, str]] = set()
            for addition in (
                [] if is_experiment else invoice.get("added_product_services") or []
            ):
                product_id = _text(addition.get("product_id"))
                service_id = _text(addition.get("service_id"))
                if not product_id or not service_id or (product_id, service_id) in added_pairs:
                    continue
                added_pairs.add((product_id, service_id))
                product = await db[PRODUCTS].find_one(
                    {
                        "user_id": merchant_id,
                        "$or": [
                            {"id": product_id},
                            {"mezan_product_id": product_id},
                            {"salla_product_id": product_id},
                        ],
                    },
                    {"_id": 0},
                    session=mongo_session,
                )
                resource = service_catalog.get(service_id)
                if not product or not resource:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_service_add_conflict",
                            "product_id": product_id,
                            "service_id": service_id,
                        },
                    )
                salla_product_id = _text(product.get("salla_product_id")) or _text(
                    product.get("mezan_product_id") or product.get("id")
                )
                option_conflict = await db[BINDINGS].find_one(
                    {
                        "user_id": merchant_id,
                        "salla_product_id": salla_product_id,
                        "mode": "resource",
                        "resource_id": service_id,
                    },
                    {
                        "_id": 0,
                        "option_id": 1,
                        "option_name": 1,
                        "value_id": 1,
                        "value_name": 1,
                    },
                    session=mongo_session,
                )
                if option_conflict:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_service_option_conflict",
                            "product_id": product_id,
                            "service_id": service_id,
                            "option": option_conflict,
                        },
                    )
                selector = {
                    "user_id": merchant_id,
                    "salla_product_id": salla_product_id,
                    "resource_id": service_id,
                }
                await db[PRODUCT_RESOURCE_BINDINGS].update_one(
                    selector,
                    {
                        "$set": {
                            "mezan_product_id": (
                                product.get("mezan_product_id") or product.get("id")
                            ),
                            "product_name": product.get("name"),
                            "resource_name": resource.get("name"),
                            "manual_link": True,
                            "updated_at": now,
                        },
                        "$setOnInsert": {
                            "id": uuid.uuid4().hex,
                            "quantity": 1.0,
                            "group_ids": [],
                            "created_at": now,
                        },
                    },
                    upsert=True,
                    session=mongo_session,
                )
                await db[AUDIT].insert_one(
                    {
                        "id": uuid.uuid4().hex,
                        "user_id": merchant_id,
                        "event_type": "supplier_receiving_service_added_to_product",
                        "supplier_invoice_id": invoice_id,
                        "session_id": session_id,
                        "salla_product_id": salla_product_id,
                        "resource_id": service_id,
                        "actor_id": context["actor_id"],
                        "actor_name": _actor_name(user),
                        "created_at": now,
                    },
                    session=mongo_session,
                )

            line_by_piece = {
                piece_id: line
                for line in invoice["lines"]
                for piece_id in line.get("piece_ids") or []
            }
            piece_writes, receiving_event_writes, piece_event_writes = [], [], []
            for scan in scans:
                piece_id = _text(scan.get("piece_id"))
                line = line_by_piece.get(piece_id)
                if not line:
                    raise HTTPException(
                        status_code=409,
                        detail={"code": "supplier_receiving_invoice_piece_mismatch"},
                    )
                # Already fetched and validated in this same transaction.
                piece = current_by_id.get(piece_id)
                if piece and _text(piece.get("receipt_event_id")) != _text(scan.get("id")):
                    piece = None
                if not piece:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "supplier_receiving_invoice_piece_mismatch",
                            "piece_id": piece_id,
                        },
                    )
                piece_writes.append(UpdateOne(
                    {
                        "user_id": merchant_id,
                        "piece_id": piece_id,
                        "supplier_receiving_session_id": session_id,
                        "receipt_event_id": _text(scan.get("id")),
                    },
                    supplier_service_completion_update(
                        piece=piece,
                        invoice_line=line,
                        session=fresh_session,
                        actor=effective_actor,
                        invoice_id=invoice_id,
                        completed_at=now,
                    ),
                ))
                event_patch = {
                    "event_type": (
                        "supplier_piece_service_simulated"
                        if is_experiment
                        else "supplier_piece_service_recorded"
                    ),
                    "supplier_invoice_id": invoice_id,
                    "supplier_invoice_number": invoice_number,
                    "recorded_services": list(line.get("services") or []),
                    "supplier_service_link_status": "service_recorded",
                    "financial_invoice_created": not is_experiment,
                    "liability_created": not is_experiment,
                    "experiment_mode": is_experiment,
                    "experiment_run_id": experiment_run_id,
                    "finalized_at": now,
                }
                receiving_event_writes.append(UpdateOne(
                    {
                        "id": _text(scan.get("id")),
                        "user_id": merchant_id,
                        "session_id": session_id,
                        "piece_id": piece_id,
                        "event_type": "supplier_piece_scanned",
                    },
                    {"$set": event_patch},
                ))
                piece_event_writes.append(UpdateOne(
                    {
                        "id": _text(scan.get("id")),
                        "user_id": merchant_id,
                        "piece_id": piece_id,
                    },
                    {"$set": event_patch},
                ))
            # Bound Mongo round trips, not document validation. Each update
            # retains its owner/session/event CAS selector. Any missed match
            # aborts the entire existing transaction, including native posting.
            for collection, writes in (
                (PIECES, piece_writes),
                (RECEIVING_EVENTS, receiving_event_writes),
                (PIECE_EVENTS, piece_event_writes),
            ):
                for offset in range(0, len(writes), 100):
                    batch = writes[offset:offset + 100]
                    result = await db[collection].bulk_write(
                        batch, ordered=True, session=mongo_session,
                    )
                    if result.modified_count != len(batch):
                        raise HTTPException(
                            status_code=409,
                            detail={"code": (
                                "supplier_receiving_invoice_piece_mismatch"
                                if collection == PIECES else
                                "supplier_receiving_invoice_event_conflict"
                            )},
                        )

            invoice_summary = {
                "id": invoice_id,
                "supplier_id": invoice["supplier_id"],
                "session_id": session_id,
                "ledger_entry_ids": invoice["ledger_entry_ids"],
                "financial_invoice_created": not is_experiment,
                "liability_created": not is_experiment,
                "financial_integrity_verified": not is_experiment,
                "invoice_number": invoice_number,
                "status": "experiment_completed" if is_experiment else "payable_posted",
                "currency": "SAR",
                "piece_count": invoice["piece_count"],
                "line_count": invoice["line_count"],
                "total_halalas": invoice["total_halalas"],
                "outstanding_halalas": invoice["outstanding_halalas"],
                "price_change_count": len(invoice.get("price_changes") or []),
                "approved_at": now,
                "ledger_txn_group_id": ledger["txn_group_id"] if ledger else None,
                "share_required": not is_experiment,
                "share_status": "not_required" if is_experiment else "pending",
                "share_confirmed": bool(is_experiment),
                "experiment_mode": is_experiment,
                "experiment_run_id": experiment_run_id,
            }
            updated = await db[SESSIONS].find_one_and_update(
                {
                    "user_id": merchant_id,
                    "id": session_id,
                    "status": "open",
                    "opened_by": context["actor_id"],
                },
                {
                    "$set": {
                        "status": "closed",
                        "scan_count": actual_count,
                        "closed_at": now,
                        "closed_by": context["actor_id"],
                        "closed_by_name": _actor_name(user),
                        "close_note": _text(payload.note) or None,
                        "close_operation": {"client_request_id": payload.client_request_id,
                            "request_hash": request_hash, "close_fence": payload.close_fence},
                        "supplier_service_link_status": (
                            "service_simulated" if is_experiment else "service_recorded"
                        ),
                        "supplier_invoice_id": invoice_id,
                        "supplier_invoice": invoice_summary,
                        "financial_integrity_contract": INVOICE_INTEGRITY_CONTRACT if not is_experiment else None,
                        "financial_integrity_verified": not is_experiment,
                        "financial_invoice_created": not is_experiment,
                        "liability_created": not is_experiment,
                        "experiment_mode": is_experiment,
                        "experiment_run_id": experiment_run_id,
                        "updated_at": now,
                    },
                    "$unset": {
                        "operational_invoice": "",
                        "scan_lock_token": "",
                        "scan_lock_started_at": "",
                        "scan_lock_expires_at": "",
                    },
                },
                return_document=ReturnDocument.AFTER,
                session=mongo_session,
            )
            if not updated:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "supplier_receiving_session_close_conflict"},
                )

            close_event = {
                "id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"supplier-receiving-close:{merchant_id}:{session_id}",
                ).hex,
                "user_id": merchant_id,
                "session_id": session_id,
                "session_reference": _text(updated.get("reference")),
                "event_type": "supplier_receiving_session_closed",
                "scan_count": actual_count,
                "actor_id": context["actor_id"],
                "actor_name": _actor_name(user),
                "note": _text(payload.note) or None,
                "occurred_at": now,
                "supplier_service_link_status": (
                    "service_simulated" if is_experiment else "service_recorded"
                ),
                "supplier_invoice_id": invoice_id,
                "supplier_invoice": invoice_summary,
                "financial_invoice_created": not is_experiment,
                "liability_created": not is_experiment,
                "experiment_mode": is_experiment,
                "experiment_run_id": experiment_run_id,
                "mezan_only": True,
                "salla_updated": False,
                "qoyod_updated": False,
            }
            await db[RECEIVING_EVENTS].insert_one(
                close_event,
                session=mongo_session,
            )
            audit_events = []
            for index, change in enumerate(invoice.get("price_changes") or []):
                audit_events.append({
                    "id": str(uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"{invoice_id}:price:{index}",
                    )),
                    "user_id": merchant_id,
                    "session_id": session_id,
                    "event_type": (
                        "supplier_receiving_price_change_simulated"
                        if is_experiment
                        else "supplier_receiving_price_changed"
                    ),
                    "supplier_invoice_id": invoice_id,
                    "actor_id": context["actor_id"],
                    "actor_name": _actor_name(user),
                    "before_halalas": change.get("before_halalas"),
                    "after_halalas": change.get("after_halalas"),
                    "change": change,
                    "occurred_at": now,
                    "mezan_only": True,
                    "experiment_mode": is_experiment,
                    "experiment_run_id": experiment_run_id,
                })
            for index, addition in enumerate(invoice.get("added_product_services") or []):
                audit_events.append({
                    "id": str(uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"{invoice_id}:service-add:{index}",
                    )),
                    "user_id": merchant_id,
                    "session_id": session_id,
                    "event_type": (
                        "supplier_receiving_service_addition_simulated"
                        if is_experiment
                        else "supplier_receiving_service_added_to_product"
                    ),
                    "supplier_invoice_id": invoice_id,
                    "actor_id": context["actor_id"],
                    "actor_name": _actor_name(user),
                    "addition": addition,
                    "occurred_at": now,
                    "mezan_only": True,
                    "experiment_mode": is_experiment,
                    "experiment_run_id": experiment_run_id,
                })
            if audit_events:
                await db[RECEIVING_EVENTS].insert_many(
                    audit_events,
                    session=mongo_session,
                )
            if not is_experiment and (
                invoice.get("price_changes") or added_pairs
            ):
                await bump_product_cost_revision(
                    db,
                    merchant_id,
                    session=mongo_session,
                )
            if not is_experiment:
                invoice = await verify_persisted_supplier_invoice(
                    db, user_id=merchant_id, invoice_id=invoice_id, session_id=session_id,
                    supplier_id=fresh_session["supplier_id"], expected_total=draft["total_halalas"],
                    actor_id=context["actor_id"], mongo_session=mongo_session,
                )
                if any(piece.get("bundle_supplier_reference") is not None for piece in current_pieces):
                    from bundle_supplier_pieces import finalize_supplier_leaf_receipts
                    await finalize_supplier_leaf_receipts(db, merchant_id, current_pieces, session=mongo_session)
                # New invoices only. Reopening an already closed session never
                # invokes this hook, and native accounting mode is not duplicated.
                if not native_mode:
                    from operational_new_supplier_posting import post_new_invoice, MARKER
                    operational_posting = await post_new_invoice(
                        db, owner=merchant_id, invoice=invoice, pieces=current_pieces,
                        session=mongo_session,
                    )
                    if operational_posting is not None:
                        invoice[MARKER] = operational_posting
            return {
                "ok": True,
                "financial_integrity_verified": not is_experiment,
                "session": _public_session(updated),
                "supplier_invoice": _public_supplier_invoice(invoice),
                "next_step": (
                    "experiment_completed_without_financial_writes"
                    if is_experiment
                    else "supplier_invoice_payable_posted"
                ),
                "share_next_step": (
                    None
                    if is_experiment
                    else "share_invoice_with_supplier_and_upload_evidence"
                ),
                "supplier_service_link_applied": not is_experiment,
                "financial_invoice_created": not is_experiment,
                "liability_created": not is_experiment,
                "experiment_mode": is_experiment,
                "experiment_run_id": experiment_run_id,
                "salla_updated": False,
                "qoyod_updated": False,
            }

        try:
            if native_mode and session.get("experiment_mode") is not True:
                async def native_close(scoped):
                    return await finalize(scoped._session)
                result = await atomic_owner(db, context["merchant_id"], native_close)
            else:
                async with await mongo_client.start_session() as mongo_session:
                    result = await mongo_session.with_transaction(finalize)
        except HTTPException as exc:
            _log_supplier_close_failure(exc, session_id, session.get("supplier_id"))
            raise
        except Exception as exc:
            _log_supplier_close_failure(exc, session_id, session.get("supplier_id"))
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "supplier_receiving_accounting_transaction_failed",
                    "message": (
                        "تعذّر تأكيد نتيجة الإغلاق. تحقق من سجل الجلسة والفاتورة "
                        "قبل إعادة المحاولة؛ قد يكون الخادم أكمل الحفظ."
                    ),
                },
            ) from exc
        return result

    return router


__all__ = [
    "ADD_PRODUCT_SERVICE_PERMISSION",
    "EDIT_PRODUCT_PRICE_PERMISSION",
    "EDIT_SERVICE_PRICE_PERMISSION",
    "ELIGIBLE_PIECE_STATUSES",
    "RECEIVING_EVENTS",
    "SESSIONS",
    "SupplierPieceScanRequest",
    "SupplierReceivingInvoiceLineRequest",
    "SupplierReceivingInvoiceServiceRequest",
    "SupplierReceivingSessionCancelRequest",
    "SupplierReceivingSessionCloseRequest",
    "SupplierReceivingSessionCreateRequest",
    "ensure_supplier_receiving_indexes",
    "make_supplier_receiving_router",
    "piece_scan_blocker",
    "build_supplier_receiving_invoice",
    "resolve_scanned_piece",
    "supplier_receipt_piece_patch",
    "supplier_partial_receipt_assignment_patch",
    "supplier_receipt_piece_rollback_update",
    "supplier_receipt_previous_piece_state",
    "supplier_piece_reference_price",
    "supplier_mezan_product_reference_price",
    "supplier_invoice_experiment_run_id",
    "supplier_service_completion_update",
]
