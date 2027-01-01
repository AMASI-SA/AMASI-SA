"""Ready-to-ship routing, employee claiming and print batches for Mezan V2."""
from __future__ import annotations
from order_tracking_notes import instruction_banner

import io
import asyncio
from copy import deepcopy
import hashlib
import json
import math
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any, AsyncIterator, Callable

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING

from ai_store_access_contract import effective_permissions, find_role_assignment
from ai_store_operations_foundation import PERMISSIONS
from carrier_handoff import (
    CarrierHandoffError,
    carrier_handoff_custody_is_visible,
    confirm_carrier_label_print,
    receive_carrier_shipment,
)
from fulfillment_batch_pdf import generate_shipping_batch_pdf
from fulfillment_carrier_label import sync_completed_carrier_label, _require_print_completed_workflow
from order_engine.repository import MongoOrderRepository
from order_engine.service import OrderNotFoundError, get_order, get_orders
from order_engine.shipping_label_service import ShippingLabelError
from order_option_cost_snapshot_routes import binding_matches, selected_option_tokens
from product_fulfillment_rules import (
    FULFILLMENT_DECISIONS,
    FULFILLMENT_TYPE_INSTANT,
    PRODUCT_OPERATION_PROFILES,
    PRODUCT_RESOURCE_BINDINGS,
    classify_line_fulfillment,
    evaluate_order_fulfillment,
)
from product_inventory_rules import (
    build_inventory_configuration_key,
    canonical_specifications,
    PREPARATION_STATES,
    choose_inventory_rows,
    plan_partial_ready_stock,
    order_item_specifications,
)
from product_option_cost_routes import BINDINGS, RESOURCES
from product_v2_routes import PRODUCTS
from warehouse_location_routes import LOCATIONS
from accounting_atomic import SessionDatabase
from operational_atomic import OperationalDatabase, operational_owner
from product_fulfillment_rules import order_is_active, payment_is_eligible


WORKFLOWS = "order_review_workflows"
BATCHES = "mezan_fulfillment_batches_v2"
EVENTS = "mezan_fulfillment_events_v2"
INVENTORY_RESERVATIONS = "mezan_inventory_reservations_v2"
COMPONENT_LIFECYCLES = "mezan_component_order_lifecycle_v1"
TERMINAL_WORKFLOW_STAGES = {
    "completed",
    "delivering",
    "delivered",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


class ClaimReadyBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_numbers: list[str] = Field(min_length=1, max_length=100)


class PrintBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reprint_reason: str | None = Field(default=None, max_length=500)


class BatchActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=500)


class CarrierBarcodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=256)


class CarrierHandoffScanRequest(CarrierBarcodeRequest):
    request_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64)
    expected_scope: str | None = Field(default=None, max_length=64)


async def ensure_fulfillment_indexes(db: Any) -> None:
    if isinstance(db, (SessionDatabase, OperationalDatabase)):
        return  # Indexes are prepared before entering the owner transaction.
    from stock_component_consumption_service import ensure_component_consumption_indexes
    await ensure_component_consumption_indexes(db)
    from order_cost_authority import ensure_order_cost_indexes
    await ensure_order_cost_indexes(db)
    await db[WORKFLOWS].create_index(
        [("user_id", ASCENDING), ("order_number", ASCENDING)],
        unique=True,
    )
    await db[WORKFLOWS].create_index(
        [("user_id", ASCENDING), ("carrier_label_barcode", ASCENDING)],
        unique=True,
        partialFilterExpression={"carrier_label_barcode": {"$type": "string"}},
        name="uq_carrier_label_barcode_v2",
    )
    await db[WORKFLOWS].create_index(
        [("user_id", ASCENDING), ("carrier_tracking_number", ASCENDING)],
        name="ix_carrier_tracking_handoff_v1",
    )
    await db[WORKFLOWS].create_index(
        [("user_id", ASCENDING), ("carrier_tracking_barcode", ASCENDING)],
        name="ix_carrier_tracking_barcode_handoff_v1",
    )
    await db[WORKFLOWS].create_index(
        [
            ("user_id", ASCENDING),
            ("carrier_handoff_employee_id", ASCENDING),
            ("carrier_handoff_state", ASCENDING),
            ("carrier_handoff_scanned_at", DESCENDING),
        ],
        name="ix_carrier_handoff_employee_v2",
    )
    await db[WORKFLOWS].create_index(
        [("user_id", ASCENDING), ("carrier_handoff_employee_id", ASCENDING),
         ("carrier_handoff_receipt.request_id", ASCENDING)], unique=True,
        partialFilterExpression={"carrier_handoff_receipt.request_id": {"$type": "string"}},
        name="uq_carrier_handoff_receipt_request_v1",
    )
    await db[WORKFLOWS].create_index(
        [("user_id", ASCENDING), ("carrier_handoff_employee_id", ASCENDING),
         ("carrier_handoff_receipt.session_scope", ASCENDING),
         ("carrier_handoff_receipt.session_id", ASCENDING),
         ("carrier_handoff_receipt.received_at", DESCENDING)],
        name="ix_carrier_handoff_session_v1",
    )
    await db[FULFILLMENT_DECISIONS].create_index(
        [("user_id", ASCENDING), ("order_number", ASCENDING)],
        unique=True,
        name="uq_fulfillment_decision_v2",
    )
    await db[BATCHES].create_index(
        [("user_id", ASCENDING), ("created_at", DESCENDING)],
        name="ix_fulfillment_batches_v2",
    )
    await db[EVENTS].create_index(
        [
            ("user_id", ASCENDING),
            ("order_number", ASCENDING),
            ("occurred_at", DESCENDING),
        ],
        name="ix_fulfillment_events_v2",
    )
    await db[INVENTORY_RESERVATIONS].create_index(
        [
            ("user_id", ASCENDING),
            ("order_number", ASCENDING),
            ("line_key", ASCENDING),
        ],
        unique=True,
        name="uq_inventory_reservation_order_line_v2",
    )
    await db[INVENTORY_RESERVATIONS].create_index(
        [
            ("user_id", ASCENDING),
            ("status", ASCENDING),
            ("updated_at", DESCENDING),
        ],
        name="ix_inventory_reservation_status_v2",
    )


def _product_id(item: Any) -> str:
    return _text(
        getattr(item, "product_id", None)
        or getattr(item, "parent_product_id", None)
    )


INVENTORY_LOCATION_ELIGIBILITY_FIELDS = {key: 1 for key in (
    "purpose", "condition", "quality_status", "inspection_status",
    "saleability_status", "valuation_status", "receipt_confirmed", "cabinet_archive",
)}


def _inventory_evidence_queries(owner: str, locations: list[dict]):
    """Current occupancy references plus every adoption witness, all statuses."""
    ordered = sorted((loc for loc in locations if loc.get("id")), key=lambda loc: _text(loc["id"]))
    for offset in range(0, len(ordered), 100):
        batch = ordered[offset:offset + 100]
        ids = [_text(loc["id"]) for loc in batch]
        refs = sorted({_text(item.get("receipt_id") or item.get("lot_id"))
                       for loc in batch for item in (loc.get("occupancy") or {}).get("items") or []
                       if isinstance(item, dict)} - {""})
        for start in range(0, len(refs), 500):
            keys = refs[start:start + 500]
            yield offset, {"user_id": owner, "location_id": {"$in": ids}, "$or": [
                {"id": {"$in": keys}},
                {"source_type": "opening_inventory", "adopted_receipt_ids": {"$in": keys}},
            ]}


async def _load_inventory_evidence(db: Any, owner: str, locations: list[dict]) -> dict:
    """Bounded owner-scoped proofs; no status filter or history fallback.

    Mutation callers retain the shared owner transaction. Repeated adoption
    witnesses across reference chunks are deduplicated by Mongo document ID.
    Limits remain per100-location batch, including across reference chunks.
    """
    result, seen, batch_id = {}, set(), None
    for offset, query in _inventory_evidence_queries(owner, locations):
        if batch_id != offset:
            seen, batch_id = set(), offset
        receipts = await db["mezan_inventory_receipts_v2"].find(query).to_list(length=20001)
        if len(receipts) > 20000:
            raise HTTPException(409, detail={"code": "inventory_evidence_limit_reconciliation_required"})
        for receipt in receipts:
            identity = receipt["_id"]
            if identity in seen:
                continue
            seen.add(identity)
            if len(seen) > 20000:
                raise HTTPException(409, detail={"code": "inventory_evidence_limit_reconciliation_required"})
            location_id = _text(receipt.get("location_id"))
            keys = {_text(receipt.get("id"))}
            if receipt.get("source_type") == "opening_inventory":
                keys.update(_text(key) for key in receipt.get("adopted_receipt_ids") or [])
            for key in keys - {""}:
                result.setdefault((location_id, key), []).append(receipt)
    from operational_salla_release import releases
    operational = await releases(db, owner, locations, result)
    if operational:
        result["verified_salla_openings"] = operational
    # Bundle product leaves share physical stock with ordinary product holds.
    # Carry their allocations alongside receipt evidence so every existing
    # inventory-row consumer sees the same available quantity.
    held = {}
    units = await db["mezan_component_consumption_units_v1"].find({
        "user_id": owner, "state": "reserved", "bundle_leaves": {"$exists": True}
    }).to_list(length=20001)
    if len(units) > 20000:
        raise HTTPException(409, detail={"code": "bundle_inventory_scan_limit"})
    for unit in units:
        for allocation in unit.get("allocations") or []:
            if (allocation.get("inventory_identity") or {}).get("item_type") == "product":
                key = (allocation["location_id"], allocation["lot_id"])
                held[key] = held.get(key, 0.0) + float(allocation["quantity"])
    result["bundle_product_holds"] = held
    return result


def _inventory_configuration_matches(item: dict, receipt: dict) -> bool:
    """Use writer-owned configuration proof, never display name/SKU alone."""
    key, proof = _text(item.get("configuration_key")), _text(receipt.get("configuration_key"))
    if key and proof and key != proof:
        return False
    variants = [{_text(row.get(k)) for k in ("salla_variant_id", "variant_id")} - {""}
                for row in (item, receipt)]
    if any(len(values) > 1 for values in variants) or variants[0] != variants[1]:
        return False
    state, proof_state = item.get("preparation_state"), receipt.get("preparation_state")
    specs, proof_specs = item.get("specifications"), receipt.get("specifications")
    if any(value is not None and not isinstance(value, (dict, list)) for value in (specs, proof_specs)):
        return False
    if item.get("item_type") == "stock_component" and proof_specs is None and canonical_specifications(specs):
        return False
    if proof_state is not None and state != proof_state:
        return False
    if proof_specs is not None and canonical_specifications(specs) != canonical_specifications(proof_specs):
        return False
    # Original purchase receipts bind product state/specs in the configuration
    # key but do not copy those two fields to the receipt document.
    if item.get("item_type") != "stock_component" and proof and (state is not None or specs is not None):
        if state not in PREPARATION_STATES:
            return False
        expected = build_inventory_configuration_key(
            sku=receipt.get("sku") or receipt.get("product_id") or receipt.get("mezan_product_id"),
            preparation_state=state, specifications=specs or {},
        )
        if expected != proof:
            return False
    if key and proof:
        return True
    # Missing keys require explicit complete matching original specifications;
    # alternatively the original purchase key above proves the product values.
    if state not in PREPARATION_STATES or not isinstance(specs, (dict, list)):
        return False
    if item.get("item_type") != "stock_component" and proof:
        return True
    return (proof_state == state and isinstance(proof_specs, (dict, list))
            and canonical_specifications(specs) == canonical_specifications(proof_specs))


def _inventory_receipt_matches(location: dict, item: dict, receipt: dict) -> bool:
    if (_text(receipt.get("location_id")) != _text(location.get("id"))
            or _text(receipt.get("warehouse_id")) != _text(location.get("warehouse_id"))):
        return False
    fields = ("resource_id",) if item.get("item_type") == "stock_component" else ("mezan_product_id", "product_id")
    ids = {_text(item.get(k)) for k in fields} - {""}
    proof_ids = {_text(receipt.get(k)) for k in (*fields, "salla_product_id")} - {""}
    if not ids or not ids <= proof_ids:
        return False
    if not _inventory_configuration_matches(item, receipt):
        return False
    try:
        quantity, received = Decimal(str(item["quantity"])), Decimal(str(receipt["quantity"]))
        return (not isinstance(item["quantity"], bool) and not isinstance(receipt["quantity"], bool)
                and quantity.is_finite() and received.is_finite() and 0 <= quantity <= received)
    except (KeyError, ValueError, TypeError, OverflowError, InvalidOperation):
        return False


def _inventory_eligibility(location: dict, item: dict, evidence: dict, *, allow_supplier_service=False) -> str | None:
    """Fail closed unless current receipt or original opening adoption proves it."""
    if location.get("state") == "disabled" or "cabinet_archive" in location:
        return "location_disabled"
    if location.get("purpose") in {"returns", "damaged"}:
        return "location_stock_held"
    lot = _text(item.get("receipt_id") or item.get("lot_id"))
    receipts = evidence.get((_text(location.get("id")), lot), [])
    direct = [r for r in receipts if _text(r.get("id")) == lot]
    adoptions = [r for r in receipts if r.get("source_type") == "opening_inventory"
                 and lot in (r.get("adopted_receipt_ids") or []) and _text(r.get("id")) != lot]
    if not receipts or len(direct) > 1 or len(adoptions) > 1 or len(receipts) != len(direct) + len(adoptions):
        return "receipt_evidence_missing_or_ambiguous"
    from operational_salla_release import matches_snapshot
    certificate = evidence.get("verified_salla_openings", {}).get((_text(location.get("id")), lot))
    operational = (len(receipts) == len(direct) == 1 and direct[0].get("source_type") == "standalone_inventory_entry"
                   and matches_snapshot(location, item, direct[0], certificate))
    if operational and certificate.get("supplier_service_ids") and not allow_supplier_service:
        return "stock_supplier_service_required"
    # A historical adoption cannot override ANY current negative evidence.
    for row in (location, item, *receipts):
        # Only the exact standalone lot reconstructed from owner-approved evidence.
        if _text(row.get("valuation_status")) and not (
            operational and row is not location and row.get("valuation_status") == "PENDING_FINANCIAL_VALUATION"
        ):
            return "inventory_valuation_reconciliation_required"
        if row.get("receipt_confirmed") is False:
            return "receipt_unconfirmed"
        for field in ("condition", "quality_status", "inspection_status", "saleability_status"):
            value = _text(row.get(field)).casefold()
            if value and value not in {"sellable", "good", "accepted", "passed"}:
                return "stock_condition_reconciliation_required"
    if any(r.get("status") != "posted" for r in receipts):
        return "receipt_not_posted"
    current = direct[0] if direct else None
    receipt = adoptions[0] if adoptions else current
    source = receipt.get("source_type")
    if operational:
        return None
    if source not in {"purchase_invoice", "stock_preparation_order", "opening_inventory", "inventory_adjustment"}:
        return "receipt_source_unproven"
    if source == "inventory_adjustment":
        if (receipt.get("schema_version") != "g47-stocktake-v1"
                or not all(receipt.get(k) for k in ("approved_by", "authorization_hash", "posting_operation_id", "source_line_id"))
                or type(receipt.get("approved_revision")) is not int or receipt["approved_revision"] < 1
                or not (receipt.get("accounting_txn_group_id") or receipt.get("zero_value_variance") is True)):
            return "inventory_adjustment_unproven"
    for proof in receipts:
        # Opening's original compiler proves occupancy independently of an old
        # sparse receipt. Fill only absent historic positive evidence; explicit
        # contradictions and all current negative states still veto adoption.
        effective = ({**receipt, **{k: v for k, v in proof.items() if v is not None}}
                     if adoptions and proof is current else proof)
        if not effective.get("source_id") or not _inventory_receipt_matches(location, item, effective):
            return "receipt_identity_or_configuration_reconciliation_required"
    if source == "purchase_invoice" and not receipt.get("source_line_id"):
        return "purchase_line_unproven"
    if current:
        for field in ("source_type", "source_id", "source_line_id"):
            if item.get(field) and (not adoptions or current.get(field) is not None) and item[field] != current.get(field):
                return "receipt_source_identity_mismatch"
    if source == "opening_inventory":
        if (receipt.get("schema_version") != "g47-opening-inventory-v1"
                or not all(receipt.get(k) for k in ("opening_txn_group_id", "evidence_sha256", "cutover_at"))):
            return "opening_adoption_unproven"
        if adoptions:
            # Original opening writer rejects manufactured provenance and adopts
            # existing lots in place, with one aggregate receipt per location.
            if any(r.get("source_type") == "stock_preparation_order" or any(r.get(k) for k in
                   ("component_provenance", "components_consumed", "manufacturing_provenance")) for r in (item, *receipts)):
                return "opening_adoption_unproven"
            adopted = receipt.get("adopted_receipt_ids") or []
            if len(adopted) != len(set(adopted)):
                return "opening_adoption_ambiguous"
            members = [r for r in (location.get("occupancy") or {}).get("items") or []
                       if _text(r.get("receipt_id") or r.get("lot_id")) in adopted]
            # After consumption, a remainder may be smaller; never larger than
            # the proven opening quantity, nor duplicated across adopted lots.
            if (len({_text(r.get("receipt_id") or r.get("lot_id")) for r in members}) != len(members)
                    or any(not _inventory_receipt_matches(location, r, receipt) for r in members)
                    or sum((Decimal(str(r["quantity"])) for r in members), Decimal(0)) > Decimal(str(receipt["quantity"]))):
                return "opening_adoption_quantity_or_identity_mismatch"
    if item.get("receipt_id") and item.get("lot_id") and item["receipt_id"] != item["lot_id"]:
        if (not current or current.get("source_type") != "stock_preparation_order"
                or not current.get("source_line_id")
                or item["lot_id"] != f"stock-preparation:{current['source_id']}:{current['source_line_id']}:{current['id']}"):
            return "stock_lot_identity_mismatch"
    return None


def _inventory_identity_snapshot(item: dict) -> dict:
    return {key: item.get(key) for key in ("item_type", "product_id", "mezan_product_id", "resource_id",
        "salla_variant_id", "variant_id", "sku", "configuration_key", "specifications", "preparation_state", "receipt_id", "lot_id")}


async def _pin_inventory_locations(db: Any, owner: str, locations: list[dict]) -> None:
    """Write-fence locations read for reservation against concurrent stock edits.

    Receipt transitions serialize separately on the existing shared owner lock.
    This changes no quantity, condition, cost, or order state.
    """
    for location in locations:
        result = await db[LOCATIONS].update_one({"user_id": owner, "id": location["id"],
            "state": location.get("state"), "occupancy": location.get("occupancy")},
            {"$set": {"updated_at": _now()}})
        if result.matched_count != 1:
            raise HTTPException(409, detail={"code": "inventory_reservation_stock_conflict"})


def _inventory_rows(locations: list[dict[str, Any]], evidence: dict | None = None, *, allow_supplier_service=False) -> list[dict[str, Any]]:
    rows = []
    for location in locations:
        if location.get("state") == "disabled" or "cabinet_archive" in location:
            continue
        warehouse_id = _text(location.get("warehouse_id"))
        if not warehouse_id:
            continue
        occupancy = location.get("occupancy") or {}
        for index, item in enumerate(occupancy.get("items") or []):
            if item.get("resource_id") or _text(item.get("item_type")).casefold() == "stock_component":
                continue
            quantity = float(item.get("quantity") or 0)
            if not math.isfinite(quantity) or quantity <= 0:
                continue
            identifiers = {
                _text(item.get("product_id")),
                _text(item.get("mezan_product_id")),
                _text(item.get("salla_variant_id")),
                _text(item.get("sku")),
            }
            identifiers.discard("")
            receipt_id = _text(item.get("receipt_id"))
            row_key = (
                f"receipt:{receipt_id}"
                if receipt_id
                else f"{location.get('id') or location.get('code')}:{index}"
            )
            reason = _inventory_eligibility(location, item, evidence or {}, allow_supplier_service=allow_supplier_service)
            certificate = (evidence or {}).get("verified_salla_openings", {}).get((_text(location.get("id")), receipt_id))
            services = (certificate or {}).get("supplier_service_ids")
            rows.append({
                "key": row_key,
                **({"supplier_service_ids": services} if services else {}),
                "item_index": index,
                "location_id": _text(location.get("id")),
                "warehouse_id": warehouse_id,
                "identifiers": identifiers,
                "partial_product_ids": {value for value in (
                    _text(item.get("product_id")), _text(item.get("mezan_product_id")),
                ) if value},
                "on_hand": quantity,
                "reserved_quantity": (evidence or {}).get("bundle_product_holds", {}).get(
                    (_text(location.get("id")), receipt_id or _text(item.get("lot_id"))), 0.0),
                "remaining": 0.0 if reason else max(0.0, quantity - (evidence or {}).get("bundle_product_holds", {}).get(
                    (_text(location.get("id")), receipt_id or _text(item.get("lot_id"))), 0.0)),
                "eligibility_reason": reason,
                "eligibility_identity": _inventory_identity_snapshot(item),
                "receipt_id": receipt_id or None,
                "source_type": item.get("source_type"),
                "salla_variant_id": (
                    _text(item.get("salla_variant_id")) or None
                ),
                "preparation_state": item.get("preparation_state"),
                "specifications": item.get("specifications") or {},
                "purchase_configuration": item.get("purchase_configuration"),
                "configuration_key": item.get("configuration_key"),
                "lot_id": item.get("lot_id"),
            })
    return rows


def _apply_inventory_reservations(
    stock_rows: list[dict[str, Any]],
    reservations: list[dict[str, Any]],
    *,
    current_order_number: str,
) -> None:
    """Subtract active order holds from current physical stock."""
    rows_by_key = {
        _text(row.get("key")): row
        for row in stock_rows
        if _text(row.get("key"))
    }
    for reservation in reservations:
        status_value = _text(reservation.get("status"))
        if status_value != "active":
            continue
        if (
            _text(reservation.get("order_number"))
            == current_order_number
        ):
            continue
        for allocation in reservation.get("allocations") or []:
            row = rows_by_key.get(
                _text(allocation.get("inventory_row_key"))
            )
            if not row:
                continue
            row["remaining"] = max(
                0.0,
                float(row.get("remaining") or 0)
                - float(allocation.get("quantity") or 0),
            )
            quantity = float(allocation.get("quantity") or 0)
            row["reserved_quantity"] = (
                float(row.get("reserved_quantity") or 0)
                + quantity
            )


async def _release_order_inventory_reservations(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    reason: str,
) -> None:
    lifecycle_hold = await db[INVENTORY_RESERVATIONS].find_one({"user_id": user_id,
        "order_number": order_number, "lifecycle_version": 1}, {"_id": 1})
    if lifecycle_hold:
        # A shipping blocker cannot release a physical commitment. Only a
        # current canonical cancellation can authorize this legacy call site.
        snapshot = await db.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
        watermark = snapshot.get("g47_salla_snapshot") or {}
        if watermark.get("cancelled") and type(watermark.get("revision")) is int:
            from inventory_reservation_lifecycle import reconcile_inventory_reservations
            await reconcile_inventory_reservations(db, user_id=user_id, order_number=order_number,
                source_revision=watermark["revision"], source_updated_at=watermark.get("source_updated_at"),
                lines=[], cancelled=True, reason=reason)
        return
    await db[INVENTORY_RESERVATIONS].update_many(
        {
            "user_id": user_id,
            "order_number": order_number,
            "status": "active",
        },
        {
            "$set": {
                "status": "released",
                "release_reason": reason,
                "released_at": _now(),
                "updated_at": _now(),
            },
        },
    )


def _inventory_reservation_blockers(blockers: list[str]) -> list[str]:
    """Preparation progress may wait while its physical stock stays held."""
    return [
        blocker for blocker in blockers
        if blocker != "operational_items_not_ready"
    ]


def _inventory_commitment_incomplete(result: dict[str, Any]) -> bool:
    return bool(result.get("shortages") or result.get("exceptions") or result.get("stale_event")
        or result.get("retry_required") or result.get("status") not in {"active", "not_reserved"})


async def _persist_order_inventory_reservations(
    db: Any,
    *,
    user_id: str,
    order_number: str,
    lines: list[dict[str, Any]],
) -> list[str]:
    from inventory_order_intake import enabled as independent_inventory_enabled
    from inventory_order_reconciliation import owns_order_inventory
    owns_inventory = await owns_order_inventory(db, user_id=user_id, order_number=order_number)
    if independent_inventory_enabled() and owns_inventory:
        from inventory_order_reconciliation import reconcile_order_inventory
        snapshot = await db.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
        watermark = snapshot.get("g47_salla_snapshot") or {}
        if type(watermark.get("revision")) is not int:
            raise HTTPException(409, detail={"code": "inventory_canonical_source_required"})
        result = await reconcile_order_inventory(db, user_id=user_id,
            order_number=order_number, source_revision=watermark["revision"],
            source_updated_at=watermark.get("source_updated_at"))
        if _inventory_commitment_incomplete(result):
            raise HTTPException(409, detail={"code": "inventory_commitment_incomplete"})
        return result["reservation_ids"]
    if owns_inventory:
        raise HTTPException(423, detail={"code": "inventory_lifecycle_requires_current_reconciliation"})
    if not isinstance(db, (OperationalDatabase, SessionDatabase)):
        async def reserve(scoped):
            return await _persist_order_inventory_reservations(
                scoped, user_id=user_id, order_number=order_number, lines=lines)
        return await operational_owner(db, user_id, reserve)
    now = _now()
    desired_keys: list[str] = []
    reservation_ids: list[str] = []
    location_ids = sorted({a.get("location_id") for line in lines for a in line.get("inventory_allocations") or []
                           if a.get("location_id")})
    locations = await db[LOCATIONS].find({"user_id": user_id, "id": {"$in": location_ids}}).to_list(20001)
    if len(locations) > 20000:
        raise HTTPException(409, detail={"code": "inventory_reservation_scope_reconciliation_required"})
    evidence = await _load_inventory_evidence(db, user_id, locations)
    for index, line in enumerate(lines):
        if line.get("requires_branch_inventory") is not True:
            continue
        allocations = list(line.get("inventory_allocations") or [])
        if line.get("inventory_available") is not True or not allocations:
            continue
        line_key = _text(
            line.get("order_item_id")
            or line.get("inventory_reservation_key")
            or f"line-{index}"
        )
        desired_keys.append(line_key)
        selector = {
            "user_id": user_id,
            "order_number": order_number,
            "line_key": line_key,
        }
        existing = await db[INVENTORY_RESERVATIONS].find_one(
            selector,
            {"_id": 0, "id": 1, "status": 1},
        )
        if existing and existing.get("status") == "consumed":
            reservation_ids.append(_text(existing.get("id")))
            continue
        stock = _inventory_rows(locations, evidence, allow_supplier_service=line.get("option_preparation_route") == "supplier_file")
        holds = await db[INVENTORY_RESERVATIONS].find({"user_id": user_id, "status": "active"}).to_list(50001)
        if len(holds) > 50000 or len(locations) > 20000:
            raise HTTPException(409, detail={"code": "inventory_reservation_scope_reconciliation_required"})
        _apply_inventory_reservations(stock, [h for h in holds if not (
            h.get("order_number") == order_number and h.get("line_key") == line_key)], current_order_number="")
        for allocation in allocations:
            matches = [r for r in stock if r["location_id"] == allocation.get("location_id")
                       and r["key"] == allocation.get("inventory_row_key")]
            amount = float(allocation.get("quantity") or 0)
            if len(matches) != 1 or not math.isfinite(amount) or amount <= 0 or matches[0]["remaining"] < amount:
                raise HTTPException(409, detail={"code": "inventory_ineligible_or_unavailable_reconciliation_required"})
            if matches[0].get("supplier_service_ids") != line.get("supplier_service_ids"):
                raise HTTPException(409, detail={"code": "stock_service_changed"})
            matches[0]["remaining"] -= amount
            if matches[0].get("supplier_service_ids"):
                allocation["supplier_service_ids"] = matches[0]["supplier_service_ids"]
            allocation["eligibility_identity"] = matches[0]["eligibility_identity"]
        await _pin_inventory_locations(db, user_id, locations)
        reservation_id = (
            _text((existing or {}).get("id")) or uuid.uuid4().hex
        )
        reservation_ids.append(reservation_id)
        await db[INVENTORY_RESERVATIONS].update_one(
            selector,
            {
                "$set": {
                    **selector,
                    "id": reservation_id,
                    "status": "active",
                    "allocations": allocations,
                    "quantity": float(line.get("stock_quantity") or line.get("quantity") or 0),
                    "product_id": line.get("salla_product_id"),
                    "mezan_product_id": line.get("mezan_product_id"),
                    "sku": line.get("sku"),
                    "warehouse_ids": line.get("warehouse_ids") or [],
                    "configuration_keys": (
                        line.get("inventory_configuration_keys") or []
                    ),
                    "updated_at": now,
                },
                "$unset": {
                    "release_reason": "",
                    "released_at": "",
                },
                "$setOnInsert": {
                    "created_at": now,
                },
            },
            upsert=True,
        )
    stale_filter: dict[str, Any] = {
        "user_id": user_id,
        "order_number": order_number,
        "status": "active",
    }
    if desired_keys:
        stale_filter["line_key"] = {"$nin": desired_keys}
    await db[INVENTORY_RESERVATIONS].update_many(
        stale_filter,
        {
            "$set": {
                "status": "released",
                "release_reason": "order_inventory_reallocated",
                "released_at": now,
                "updated_at": now,
            },
        },
    )
    return reservation_ids


async def _consume_order_inventory_reservations(
    db: Any,
    *,
    user_id: str,
    order_numbers: list[str],
    actor_id: str,
    batch_id: str,
) -> int:
    """Deduct reserved units from their physical locations once handed off."""
    if not isinstance(db, (OperationalDatabase, SessionDatabase)):
        async def consume(scoped):
            return await _consume_order_inventory_reservations(scoped, user_id=user_id,
                order_numbers=order_numbers, actor_id=actor_id, batch_id=batch_id)
        return await operational_owner(db, user_id, consume)
    # Disabling intake cannot send partial-issued rows back through the legacy
    # all-or-nothing writer. Existing lifecycle origins keep their issue path.
    lifecycle_holds = await db[INVENTORY_RESERVATIONS].find({"user_id": user_id,
        "order_number": {"$in": order_numbers}, "lifecycle_version": 1},
        {"_id": 0, "order_number": 1}).to_list(10001)
    if len(lifecycle_holds) > 10000:
        raise HTTPException(409, detail={"code": "inventory_issue_scope_reconciliation_required"})
    if lifecycle_holds:
        from inventory_reservation_lifecycle import consume_inventory_reservations
        new_orders = sorted({row["order_number"] for row in lifecycle_holds})
        count = await consume_inventory_reservations(db, user_id=user_id,
            order_numbers=new_orders, actor_id=actor_id, batch_id=batch_id)
        legacy_orders = sorted(set(order_numbers) - set(new_orders))
        if legacy_orders:
            count += await _consume_order_inventory_reservations(db, user_id=user_id,
                order_numbers=legacy_orders, actor_id=actor_id, batch_id=batch_id)
        return count
    reservations = await db[INVENTORY_RESERVATIONS].find(
        {
            "user_id": user_id,
            "order_number": {"$in": order_numbers},
            "status": "active",
        },
        {"_id": 0},
    ).to_list(length=10000)
    targets = _inventory_consumption_targets(reservations)

    location_ids = sorted({
        row["location_id"] for row in targets.values()
    })
    locations = await db[LOCATIONS].find(
        {
            "user_id": user_id,
            "id": {"$in": location_ids},
        },
        {"_id": 0, "id": 1, "warehouse_id": 1, "state": 1, "occupancy": 1, **INVENTORY_LOCATION_ELIGIBILITY_FIELDS},
    ).to_list(length=max(1, len(location_ids)))
    locations_by_id = {
        _text(row.get("id")): row for row in locations
    }
    evidence = await _load_inventory_evidence(db, user_id, locations)
    for reservation in reservations:
        for allocation in reservation.get("allocations") or []:
            location = locations_by_id.get(allocation.get("location_id")) or {}
            items = (location.get("occupancy") or {}).get("items") or []
            if allocation.get("receipt_id"):
                matches = [item for item in items if item.get("receipt_id") == allocation["receipt_id"]]
            else:
                index = allocation.get("item_index")
                matches = [items[index]] if isinstance(index, int) and 0 <= index < len(items) else []
            if len(matches) != 1:
                raise HTTPException(409, detail={"code": "reserved_inventory_identity_reconciliation_required"})
            item = matches[0]
            proof = evidence.get("verified_salla_openings", {}).get((location.get("id"), item.get("receipt_id")))
            if ((proof or {}).get("supplier_service_ids") or []) != (allocation.get("supplier_service_ids") or []):
                raise HTTPException(409, detail={"code": "stock_service_changed"})
            snapshot = allocation.get("eligibility_identity")
            # Older reservations can prove a stable receipt and product identity,
            # but an index-only hold without an identity snapshot cannot be adopted.
            historical_ids = {_text(reservation.get(k)) for k in ("product_id", "mezan_product_id", "sku")} - {""}
            current_ids = {_text(item.get(k)) for k in ("product_id", "mezan_product_id", "sku")} - {""}
            if ((snapshot is not None and snapshot != _inventory_identity_snapshot(item)) or
                    (snapshot is None and (not allocation.get("receipt_id") or not historical_ids.intersection(current_ids)))):
                raise HTTPException(409, detail={"code": "reserved_inventory_identity_reconciliation_required"})
    for target in targets.values():
        location = locations_by_id.get(target["location_id"])
        items = list(
            ((location or {}).get("occupancy") or {}).get("items") or []
        )
        if target["receipt_id"]:
            item = next(
                (
                    row for row in items
                    if _text(row.get("receipt_id"))
                    == target["receipt_id"]
                ),
                None,
            )
        else:
            index = int(target["item_index"])
            item = items[index] if 0 <= index < len(items) else None
        if (
            not item
            or _inventory_eligibility(location or {}, item, evidence, allow_supplier_service=True)
            or not math.isfinite(target["quantity"]) or target["quantity"] <= 0
            or float(item.get("quantity") or 0) < target["quantity"]
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "reserved_inventory_changed_reconciliation_required",
                    "location_id": target["location_id"],
                },
            )

    now = _now()
    for target in targets.values():
        quantity = float(target["quantity"])
        if target["receipt_id"]:
            result = await db[LOCATIONS].update_one(
                {
                    "user_id": user_id,
                    "id": target["location_id"],
                    "state": locations_by_id[target["location_id"]].get("state"),
                    "occupancy.items": {
                        "$elemMatch": {
                            "receipt_id": target["receipt_id"],
                            "quantity": {"$gte": quantity},
                        },
                    },
                },
                {
                    "$inc": {
                        "occupancy.items.$[stock].quantity": -quantity,
                        "occupancy.total_quantity": -quantity,
                    },
                    "$set": {"updated_at": now},
                },
                array_filters=[{
                    "stock.receipt_id": target["receipt_id"],
                }],
            )
        else:
            item_index = int(target["item_index"])
            quantity_path = (
                f"occupancy.items.{item_index}.quantity"
            )
            result = await db[LOCATIONS].update_one(
                {
                    "user_id": user_id,
                    "id": target["location_id"],
                    "state": locations_by_id[target["location_id"]].get("state"),
                    quantity_path: {"$gte": quantity},
                },
                {
                    "$inc": {
                        quantity_path: -quantity,
                        "occupancy.total_quantity": -quantity,
                    },
                    "$set": {"updated_at": now},
                },
            )
        if not result.modified_count:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "inventory_consumption_conflict",
                    "location_id": target["location_id"],
                },
            )
    if location_ids:
        await db[LOCATIONS].update_many(
            {
                "user_id": user_id,
                "id": {"$in": location_ids},
                "occupancy.total_quantity": {"$lte": 0},
            },
            {
                "$set": {
                    "state": "empty",
                    "occupancy.total_quantity": 0,
                    "updated_at": now,
                },
            },
        )
    await db[INVENTORY_RESERVATIONS].update_many(
        {
            "user_id": user_id,
            "order_number": {"$in": order_numbers},
            "status": "active",
        },
        {
            "$set": {
                "status": "consumed",
                "consumed_at": now,
                "consumed_by": actor_id,
                "consumed_batch_id": batch_id,
                "updated_at": now,
            },
        },
    )
    return len(reservations)


def _inventory_consumption_targets(
    reservations: list[dict[str, Any]],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    targets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for reservation in reservations:
        for allocation in reservation.get("allocations") or []:
            location_id = _text(allocation.get("location_id"))
            receipt_id = _text(allocation.get("receipt_id"))
            item_index = allocation.get("item_index")
            if not location_id or (not receipt_id and item_index is None):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "inventory_reservation_target_missing",
                        "reservation_id": reservation.get("id"),
                    },
                )
            target_type = "receipt" if receipt_id else "index"
            target_value = receipt_id or str(item_index)
            key = (location_id, target_type, target_value)
            target = targets.setdefault(key, {
                "location_id": location_id,
                "receipt_id": receipt_id or None,
                "item_index": item_index,
                "quantity": 0.0,
            })
            target["quantity"] += float(
                allocation.get("quantity") or 0
            )
    return targets


def _reserve_inventory_for_line(
    *,
    stock_rows: list[dict[str, Any]],
    identifiers: set[str],
    quantity: float,
) -> tuple[bool, float, list[str]]:
    matches = [
        row for row in stock_rows
        if row["remaining"] > 0
        and _text(row.get("warehouse_id"))
        and not identifiers.isdisjoint(row["identifiers"])
    ]
    available = sum(float(row["remaining"]) for row in matches)
    if available < quantity:
        return False, available, []
    needed = quantity
    warehouse_ids: set[str] = set()
    for row in matches:
        take = min(float(row["remaining"]), needed)
        row["remaining"] -= take
        needed -= take
        if take > 0 and row["warehouse_id"]:
            warehouse_ids.add(str(row["warehouse_id"]))
        if needed <= 0:
            break
    return True, available, sorted(warehouse_ids)


def _satisfy_preparation_with_ready_stock(
    classification: dict[str, Any],
) -> dict[str, Any]:
    """A fully prepared exact unit has already completed its services."""
    satisfied_services = list(
        classification.get("forcing_services") or []
    )
    return {
        **classification,
        "resolved_type": FULFILLMENT_TYPE_INSTANT,
        "requires_preparation": False,
        "forcing_services": [],
        "forcing_services_satisfied_by_inventory": satisfied_services,
        "supplier_export_eligible": False,
    }


async def build_order_fulfillment_decision(
    db: Any,
    *,
    user_id: str,
    order: Any,
    operational_items: list[dict[str, Any]] | None = None,
    review_items: list[dict[str, Any]] | None = None,
    paid_intake: bool = False,
    approved_bundles: bool = False,
    preview_stock: bool = False,
) -> dict[str, Any]:
    """Resolve product rules and Mezan warehouse availability for one order."""
    await ensure_fulfillment_indexes(db)
    review_state_by_item_id = {
        _text(row.get("order_item_id")): row
        for row in (review_items or [])
        if _text(row.get("order_item_id"))
    }
    product_ids = {_product_id(item) for item in order.items}
    product_ids.discard("")
    from product_fulfillment_rules import DIRECT_ASSEMBLY_CATALOG_FIELDS, nonstock_service_assembly
    from salla_stock_opening import physical_key, service_candidate
    products = await db[PRODUCTS].find(
        {
            "user_id": user_id,
            "salla_product_id": {"$in": list(product_ids)},
        },
        {
            "_id": 0,
            "salla_product_id": 1,
            "mezan_product_id": 1,
            "mezan_preparation_routes_v1": 1,
            "sku": 1,
            "name": 1,
            **dict.fromkeys(DIRECT_ASSEMBLY_CATALOG_FIELDS, 1),
        },
    ).to_list(length=max(1, len(product_ids)))
    products_by_salla = {
        _text(row.get("salla_product_id")): row for row in products
    }
    physical_keys = [physical_key(user_id, product) for product in products if service_candidate(product)]
    physical_reviews = await db["mezan_salla_opening_reviews_v1"].find(
        {"user_id": user_id, "_id": {"$in": physical_keys}},
        {"_id": 1, "product": 1, "provider_id": 1, "physical": 1, "revision": 1},
    ).to_list(length=max(1, len(physical_keys))) if physical_keys else []
    physical_by_key = {row["_id"]: row for row in physical_reviews}
    profiles = await db[PRODUCT_OPERATION_PROFILES].find(
        {
            "user_id": user_id,
            "salla_product_id": {"$in": list(product_ids)},
        },
        {"_id": 0},
    ).to_list(length=max(1, len(product_ids)))
    profiles_by_product = {
        _text(row.get("salla_product_id")): row for row in profiles
    }
    product_links = await db[PRODUCT_RESOURCE_BINDINGS].find(
        {
            "user_id": user_id,
            "salla_product_id": {"$in": list(product_ids)},
        },
        {"_id": 0},
    ).to_list(length=10000)
    option_links = await db[BINDINGS].find(
        {
            "user_id": user_id,
            "salla_product_id": {"$in": list(product_ids)},
            "mode": "resource",
        },
        {"_id": 0},
    ).to_list(length=10000)
    product_links_by_product: dict[str, list[dict[str, Any]]] = {}
    option_links_by_product: dict[str, list[dict[str, Any]]] = {}
    resource_ids = set()
    for row in product_links:
        product_links_by_product.setdefault(
            _text(row.get("salla_product_id")),
            [],
        ).append(row)
        resource_ids.add(_text(row.get("resource_id")))
    for row in option_links:
        option_links_by_product.setdefault(
            _text(row.get("salla_product_id")),
            [],
        ).append(row)
        resource_ids.add(_text(row.get("resource_id")))
    resource_ids.discard("")
    resources = await db[RESOURCES].find(
        {"user_id": user_id, "id": {"$in": list(resource_ids)}},
        {"_id": 0},
    ).to_list(length=max(1, len(resource_ids)))
    resource_map = {_text(row.get("id")): row for row in resources}

    locations = await db[LOCATIONS].find(
        {
            "user_id": user_id,
            "state": {"$ne": "disabled"},
            "occupancy": {"$ne": None},
            "cabinet_archive": {"$exists": False},
        },
        {"_id": 0, "id": 1, "code": 1, "warehouse_id": 1, "state": 1, "occupancy": 1, **INVENTORY_LOCATION_ELIGIBILITY_FIELDS},
    ).to_list(length=20000)
    stock_rows = _inventory_rows(locations, await _load_inventory_evidence(db, user_id, locations),
                                 allow_supplier_service=True)
    existing_reservations = await db[INVENTORY_RESERVATIONS].find(
        {
            "user_id": user_id,
            "status": "active",
        },
        {"_id": 0},
    ).to_list(length=50000)
    _apply_inventory_reservations(
        stock_rows,
        existing_reservations,
        current_order_number=_text(order.order_number),
    )

    from bundle_fulfillment_v2 import routing_lines
    bundle_lines = await routing_lines(db, user_id, order)
    from bundle_supplier_pieces import supplier_bundle_intake_lines
    supplier_bundles = (await supplier_bundle_intake_lines(db, user_id, [str(order.order_number)])).get(
        str(order.order_number), {}) if bundle_lines else {}
    lines = []
    for item_index, item in enumerate(order.items):
        product_id = _product_id(item)
        product = products_by_salla.get(product_id, {})
        profile = profiles_by_product.get(product_id)
        product_resources = []
        for link in product_links_by_product.get(product_id, []):
            resource = dict(resource_map.get(_text(link.get("resource_id")), {}))
            resource["_link_source"] = "product"
            product_resources.append(resource)
        tokens = selected_option_tokens(item)
        selected_option_resources = []
        for link in option_links_by_product.get(product_id, []):
            if not binding_matches(link, tokens):
                continue
            resource = dict(resource_map.get(_text(link.get("resource_id")), {}))
            resource["_link_source"] = "option"
            selected_option_resources.append(resource)
        classification = classify_line_fulfillment(
            profile=profile,
            product_resources=product_resources,
            selected_option_resources=selected_option_resources,
        )
        review_state = review_state_by_item_id.get(
            _text(getattr(item, "order_item_id", None)),
            {},
        )
        direct_assembly = (
            _text(review_state.get("preparation_route")) == "direct_assembly"
        )
        if paid_intake and (not product.get("mezan_product_id") or not review_state
                or not review_state.get("_resolve_options")
                or any(product.get(k) for k in ("deleted", "archived", "deleted_at", "is_deleted", "is_archived"))):
            raise HTTPException(409, detail={"code": "stock_review_required"})
        bundle_line = bundle_lines.get(_text(getattr(item, "order_item_id", None)))
        if bundle_line is not None:
            # The sale offer is not another physical unit. Its frozen leaves
            # own stock and supplier requirements, including current-product units.
            direct_assembly = False
            bundle_ready = bundle_line.get("ready") is True
            classification = {
                **classification, "configured": True,
                "resolved_type": FULFILLMENT_TYPE_INSTANT if bundle_ready else "requires_preparation",
                "requires_preparation": not bundle_ready,
                "requires_branch_inventory": False,
                "supplier_export_eligible": _text(getattr(item, "order_item_id", None)) in supplier_bundles,
                "bundle": True, "bundle_ready": bundle_ready,
                **({"bundle_supplier": True, **supplier_bundles[_text(getattr(item, "order_item_id", None))]}
                   if _text(getattr(item, "order_item_id", None)) in supplier_bundles else {}),
            }
        elif direct_assembly or paid_intake:
            # Assembly is a work destination, not proof of warehouse stock.
            # Unlimited services retain that destination without inventing a
            # product reservation; physical overrides/lots keep the stock gate.
            nonstock = (not classification["requires_branch_inventory"]
                and nonstock_service_assembly(product, profile,
                    physical_by_key.get(physical_key(user_id, product)) if service_candidate(product) else None)
                and len(locations) < 20000 and len(existing_reservations) < 50000)
            if nonstock:
                identifiers = {product_id, _text(product.get("mezan_product_id")),
                               _text(product.get("sku")), _text(getattr(item, "sku", None))} - {""}
                nonstock = not any(row["identifiers"] & identifiers for row in stock_rows)
            classification = {
                **classification,
                "resolved_type": FULFILLMENT_TYPE_INSTANT,
                "requires_preparation": False,
                "requires_branch_inventory": not nonstock,
                "forcing_services": [],
                "supplier_export_eligible": False,
                "direct_assembly": True,
            }
        quantity = float(getattr(item, "quantity", 1) or 1)
        identifiers = {
            product_id,
            _text(product.get("mezan_product_id")),
            _text(product.get("sku")),
            _text(getattr(item, "sku", None)),
        }
        identifiers.discard("")
        inventory_available = None
        available_quantity = None
        warehouse_ids: list[str] = []
        inventory_match_type = None
        inventory_configuration_keys: list[str] = []
        inventory_allocations: list[dict[str, Any]] = []
        preparation_satisfied_by_ready_stock = False
        specifications = order_item_specifications(item)
        from option_preparation_policy import FIELD, allocation_rows, apply_route, current_policy, resolve, resolve_review
        from option_preparation_plan import READY, SUPPLIER
        plan = review_state.get("option_plan")
        if (review_state.get("_resolve_options") and product.get(FIELD)
                and bundle_line is None and not plan):
            try:
                if (len(locations) >= 20000 or len(existing_reservations) >= 50000
                        or not specifications and (getattr(item, "options_raw", None)
                                                   or review_state.get("options"))):
                    raise ValueError("incomplete_input")
                policy = await current_policy(db, user_id, product)
                resolver = resolve if paid_intake else resolve_review
                plan = resolver(policy, specifications,
                               {"salla_product_id": product_id, "mezan_product_id": product["mezan_product_id"]},
                               quantity, stock_rows, variant_id=getattr(item, "variant_id", None),
                               **({} if paid_intake else dict(order_number=order.order_number,
                                  item=item, state=review_state, tasks=operational_items)))
                if (review_state.get("supplier_export") is False
                        and review_state.get("route_source") != "product_default"
                        and plan["route"] == SUPPLIER):
                    raise ValueError("manual_exclusion")
                if paid_intake:
                    from option_preparation_plan import INTERNAL
                    # A legacy supplier default can only yield to verified full stock coverage.
                    if review_state.get("preparation_route") == SUPPLIER and (
                            policy["default_route"] != READY or not plan["covered"]
                            or plan["stock_quantity"] != quantity or plan.get("supplier_service_ids")
                            or classification.get("forcing_services")):
                        raise ValueError("supplier_required")
                    if plan["route"] == SUPPLIER or plan["direct_prefix"]:
                        raise ValueError("supplier_required")
                    if policy["default_route"] == INTERNAL or review_state.get("preparation_route") == INTERNAL:
                        plan["route"] = INTERNAL
                    if not plan["covered"] and not nonstock:
                        raise ValueError("unproven_service")
                apply_route(review_state, plan, order.order_number, item.order_item_id, quantity)
            except ValueError as exc:
                raise HTTPException(409, detail={"code": "option_preparation_review",
                    "reason": str(exc), "order_item_id": item.order_item_id,
                    "message": "راجع خيارات التجهيز والكمية المطابقة قبل اعتماد الطلب."}) from exc
        if paid_intake and not plan and review_state.get("preparation_route") == SUPPLIER:
            raise HTTPException(409, detail={"code": "stock_service_requires_review"})
        if (paid_intake or approved_bundles) and bundle_line is not None:
            from paid_bundle_stock import prepare, split_tasks
            if (classification.get("bundle_supplier")
                    or product.get(FIELD) or len(locations) >= 20000 or len(existing_reservations) >= 50000):
                raise HTTPException(409, detail={"code": "stock_bundle_requires_review"})
            source = _component_order_lines(order, {})[item_index]
            projected = await prepare(db, user_id, order.order_number, source, stock_rows, approved=approved_bundles)
            classification.update(projected)
            if projected.get("supplier_base_leaf"):
                split_tasks(user_id, order.order_number, item.order_item_id, projected, review_state, operational_items)
                classification.update(supplier_export_eligible=True, requires_preparation=True, resolved_type="requires_preparation")
            else:
                if classification.get("forcing_services") or review_state.get("preparation_route") not in (None, READY):
                    raise HTTPException(409, detail={"code": "stock_bundle_requires_review"})
                plan = dict(route=READY, covered=False, stock_quantity=0, direct_prefix=0)
                apply_route(review_state, plan, order.order_number, item.order_item_id, quantity)
        if paid_intake and not plan:
            from option_preparation_plan import INTERNAL
            # Legacy saved assembly destinations only exempt proven unlimited services.
            if not nonstock or review_state.get("preparation_route") not in (READY, INTERNAL):
                raise HTTPException(409, detail={"code": "stock_review_required"})
            plan = dict(route=INTERNAL, covered=False, stock_quantity=0, direct_prefix=0)
            apply_route(review_state, plan, order.order_number, item.order_item_id, quantity)
        if plan:
            direct_assembly = plan["route"] == READY
            classification = {
                **classification, "configured": True,
                "resolved_type": FULFILLMENT_TYPE_INSTANT if direct_assembly else "requires_preparation",
                "requires_preparation": not direct_assembly,
                "requires_branch_inventory": plan["covered"],
                "supplier_export_eligible": plan["route"] == SUPPLIER,
                "direct_assembly": direct_assembly,
                "option_preparation_route": plan["route"],
                **({"supplier_service_ids": plan["supplier_service_ids"]} if plan.get("supplier_service_ids") else {}),
                "stock_quantity": plan["stock_quantity"],
                "direct_prefix": plan["direct_prefix"],
                "internal_units": int(quantity) if plan["route"] == "internal_preparation" else 0,
            }
        if classification["requires_branch_inventory"]:
            selection = choose_inventory_rows(
                rows=(allocation_rows(plan, stock_rows, {product_id, product.get("mezan_product_id")} - {None, ""})
                      if plan else [r for r in stock_rows if not r.get("supplier_service_ids")]),
                identifiers=identifiers,
                quantity=plan["stock_quantity"] if plan else quantity,
                order_specifications=plan["physical"] if plan else specifications,
                preparation_required=False if plan else classification["requires_preparation"],
            )
            if plan and not selection["available"]:
                raise HTTPException(409, detail={"code": "option_stock_changed"})
            if plan:
                for allocation in selection["allocations"]:
                    original = [r for r in stock_rows if r["key"] == allocation["inventory_row_key"]]
                    if len(original) != 1 or original[0]["remaining"] < allocation["quantity"]:
                        raise HTTPException(409, detail={"code": "option_stock_ambiguous"})
                    original[0]["remaining"] -= allocation["quantity"]
            inventory_available = selection["available"]
            available_quantity = selection["available_quantity"]
            warehouse_ids = selection["warehouse_ids"]
            inventory_match_type = selection["match_type"]
            inventory_configuration_keys = selection[
                "configuration_keys"
            ]
            inventory_allocations = selection["allocations"]
            source_types = {row["key"]: row.get("source_type") for row in stock_rows}
            inventory_allocations = [{**row, "source_type": source_types.get(row.get("inventory_row_key"))}
                                     for row in inventory_allocations]
            preparation_satisfied_by_ready_stock = selection[
                "preparation_satisfied_by_ready_stock"
            ]
            if preparation_satisfied_by_ready_stock:
                classification = _satisfy_preparation_with_ready_stock(
                    classification
                )
        lines.append({
            "order_item_id": getattr(item, "order_item_id", None),
            "salla_product_id": product_id or None,
            "mezan_product_id": product.get("mezan_product_id"),
            "name": getattr(item, "name", None),
            "sku": getattr(item, "sku", None) or product.get("sku"),
            "quantity": quantity,
            "direct_assembly": direct_assembly,
            **classification,
            "inventory_available": inventory_available,
            "available_quantity": available_quantity,
            "warehouse_ids": warehouse_ids,
            **({"stock_review_policy": True} if product.get(FIELD) and not plan else {}),
            "order_specifications": specifications,
            "inventory_match_type": inventory_match_type,
            "inventory_configuration_keys": inventory_configuration_keys,
            "inventory_allocations": inventory_allocations,
            "inventory_reservation_key": _text(
                getattr(item, "order_item_id", None)
            ) or f"line-{item_index}",
            "preparation_satisfied_by_ready_stock": (
                preparation_satisfied_by_ready_stock
            ),
            "warehouse_resolution_source": (
                "inventory_location"
                if warehouse_ids
                else (
                    "inventory_location_missing"
                    if classification["requires_branch_inventory"]
                    else "not_required"
                )
            ),
        })

    plan_partial_ready_stock(lines, stock_rows)
    decision = evaluate_order_fulfillment(order=order, lines=lines)
    if any(row.get("bundle") and not row.get("bundle_ready") for row in lines):
        decision["blockers"] = list(dict.fromkeys([*decision["blockers"], "bundle_components_incomplete"]))
        decision.update(ready_to_ship=False, route_stage="reviewed", preparation_stages_required=True)
    if bundle_lines or any(row.get("option_preparation_route") for row in lines):
        decision["supplier_export_order_required"] = any(
            row.get("supplier_export_eligible") for row in lines)
    assembly_operational_items = [
        row for row in (operational_items or [])
        if row.get("blocks_order_completion") is not False
    ]
    direct_assembly_lines = [
        row for row in lines if row.get("direct_assembly") is True or row.get("direct_prefix")
    ]
    # Assembly-only work must reach the assembly screen. Its readiness is
    # enforced there and may not create supplier/preparation blockers here.
    decision["operational_assembly_required"] = bool(
        assembly_operational_items
    )
    decision["operational_assembly_item_ids"] = [
        row.get("operational_item_id")
        for row in assembly_operational_items
    ]
    decision["direct_assembly_required"] = bool(direct_assembly_lines)
    decision["direct_assembly_order_item_ids"] = [
        row.get("order_item_id") for row in direct_assembly_lines
    ]
    if preview_stock and any(r.get("stock_review_policy") or r.get("bundle") for r in lines):
        # The component reservation, child holds and queue entry commit together.
        return decision
    if paid_intake and (decision["blockers"] or decision["supplier_export_order_required"]
            or not any(line.get("requires_branch_inventory") or line.get("bundle_picks") for line in lines)):
        raise HTTPException(409, detail={"code": "stock_review_required"})
    inventory_eligibility_blockers = _inventory_reservation_blockers(
        decision.get("blockers") or []
    )
    from inventory_order_intake import enabled as independent_inventory_enabled
    from inventory_order_reconciliation import owns_order_inventory
    owns_inventory = await owns_order_inventory(db, user_id=user_id, order_number=_text(order.order_number))
    if independent_inventory_enabled() and owns_inventory:
        from inventory_order_reconciliation import reconcile_order_inventory
        snapshot = await db.unified_orders.find_one({"user_id": user_id,
            "order_number": _text(order.order_number)}) or {}
        watermark = snapshot.get("g47_salla_snapshot") or {}
        if type(watermark.get("revision")) is not int:
            raise HTTPException(409, detail={"code": "inventory_canonical_source_required"})
        inventory_result = await reconcile_order_inventory(db, user_id=user_id,
            order_number=_text(order.order_number), source_revision=watermark["revision"],
            source_updated_at=watermark.get("source_updated_at"))
        reservation_ids = inventory_result.get("reservation_ids") or []
        decision["inventory_commitment"] = inventory_result
        if _inventory_commitment_incomplete(inventory_result):
            decision["blockers"] = list(dict.fromkeys([
                *(decision.get("blockers") or []), "inventory_commitment_incomplete"]))
            decision.update(ready_to_ship=False, route_stage="reviewed")
    elif owns_inventory:
        raise HTTPException(423, detail={"code": "inventory_lifecycle_requires_current_reconciliation"})
    elif inventory_eligibility_blockers:
        await _release_order_inventory_reservations(
            db,
            user_id=user_id,
            order_number=_text(order.order_number),
            reason="order_not_inventory_eligible",
        )
        reservation_ids: list[str] = []
    else:
        reservation_ids = await _persist_order_inventory_reservations(
            db,
            user_id=user_id,
            order_number=_text(order.order_number),
            lines=lines + [hold for line in lines for hold in line.get("bundle_holds", [])],
        )
    decision.update({
        "id": uuid.uuid4().hex,
        "user_id": user_id,
        "order_id": getattr(order, "order_id", None),
        "evaluated_at": _now(),
        "inventory_authority": "mezan_operational_inventory_v2",
        "external_calls_made": False,
        "inventory_reservation_ids": reservation_ids,
        "inventory_reservation_status": (
            "active" if reservation_ids else "not_reserved"
        ),
    })
    await db[FULFILLMENT_DECISIONS].update_one(
        {"user_id": user_id, "order_number": order.order_number},
        {
            "$set": decision,
            "$setOnInsert": {"created_at": _now()},
        },
        upsert=True,
    )
    return decision


def component_source_time(value: Any) -> str | None:
    """Accept comparable provider timestamps only; never invent a cutoff/version."""
    source_zone = value.get("timezone") if isinstance(value, dict) else None
    if isinstance(value, dict):
        value = value.get("date") or value.get("updated_at")
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        if not source_zone:
            return None
        try:
            parsed = parsed.replace(tzinfo=ZoneInfo(source_zone))
        except (ZoneInfoNotFoundError, TypeError, ValueError):
            return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")


def component_provider_version(payload: dict[str, Any], *, created_event: bool = False) -> str | None:
    date = payload.get("date") if isinstance(payload.get("date"), dict) else {}
    value = payload.get("updated_at") or date.get("updated")
    if value is None and created_event:
        value = payload.get("created_at") or date.get("created") or payload.get("date")
    return component_source_time(value)


LEGACY_COMPONENT_COHORT = "legacy_operational_pre_g47"


async def legacy_component_cohort(db: Any, *, user_id: str, order_number: str) -> bool:
    """Owner-approved operational exemption; never abandon an existing plan.

    Canonical order existence is mandatory. After explicit G47 configuration,
    use canonical provider creation evidence, never a caller's stale DTO.
    This helper does not create rollout settings or stock/accounting records.
    """
    from stock_component_consumption_service import PLANS
    existing_plan = await db[PLANS].find_one({"user_id": user_id, "order_id": order_number})
    settings = await db.settings.find_one({"user_id": user_id}) or {}
    configuration = settings.get("g47_inventory")
    if configuration is None:
        configuration = {}
    if not isinstance(configuration, dict):
        raise HTTPException(409, detail={"code": "component_configuration_required"})
    raw_cutoff = configuration.get("component_lifecycle_starts_at")
    snapshot = await db.unified_orders.find_one({"user_id": user_id, "order_number": order_number})
    if raw_cutoff is None:
        if existing_plan:
            return False
        if not snapshot:
            raise HTTPException(409, detail={"code": "component_canonical_order_required"})
        return True
    cutoff = component_source_time(raw_cutoff)
    if not cutoff:
        raise HTTPException(409, detail={"code": "component_configuration_required"})
    if not snapshot:
        raise HTTPException(409, detail={"code": "component_canonical_order_required"})
    raw = (snapshot.get("raw_by_source") or {}).get("salla_direct") or {}
    # Only original Salla creation evidence is authoritative. A present but
    # invalid date cannot fall through to an inferred order_date, receipt time,
    # or a DTO assembled from those historical fallback fields.
    created_value = raw.get("date") if "date" in raw else raw.get("created_at")
    if isinstance(created_value, dict):
        source_date = created_value
        # Accept the documented mapper aliases, but never its fallback for an
        # unknown timezone. Ambiguous dual creation representations fail closed.
        if "created" in source_date and any(key in source_date for key in ("date", "datetime", "value")):
            raise HTTPException(409, detail={"code": "component_source_created_at_required"})
        created_value = next((source_date[key] for key in ("created", "date", "datetime", "value")
                              if source_date.get(key) not in (None, "")), None)
        source_zone = next((source_date[key] for key in ("timezone", "timezone_name", "tz")
                            if source_date.get(key) not in (None, "")), None)
        if source_zone is not None:
            try:
                ZoneInfo(source_zone)
            except (ZoneInfoNotFoundError, TypeError, ValueError):
                raise HTTPException(409, detail={"code": "component_source_created_at_required"}) from None
            created_value = component_source_time({"date": created_value, "timezone": source_zone})
    from accounting_order_cutover import OrderCutoverError, require_order_created_on_or_after_cutover
    try:
        require_order_created_on_or_after_cutover(created_value, cutoff, source_timezone=True)
    except OrderCutoverError as exc:
        if exc.code == "pre_cutover_order":
            return not existing_plan
        raise HTTPException(409, detail={"code": "component_source_created_at_required"}) from None
    return False


async def allow_legacy_component_execution(db: Any, *, user_id: str, order_number: str) -> bool:
    """Recheck rollout/cancellation at execution, recording only an audit marker."""
    if not await legacy_component_cohort(db, user_id=user_id, order_number=order_number):
        return False
    snapshot = await db.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
    watermark = snapshot.get("g47_salla_snapshot") or {}
    identity = hashlib.sha256(f"{user_id}:{order_number}".encode()).hexdigest()
    current = await db[COMPONENT_LIFECYCLES].find_one({"_id": identity}) or {}
    raw = (snapshot.get("raw_by_source") or {}).get("salla_direct") or {}
    status = raw.get("status") or {}
    status = status.get("slug") or status.get("name") if isinstance(status, dict) else status
    cancelled = any(_text(value).lower() in {"cancel", "cancelled", "canceled", "refunded", "ملغي", "ملغى"}
                    for value in (status, snapshot.get("order_status_slug"), snapshot.get("order_status")))
    if (cancelled or current.get("cancelled") or watermark.get("component_pending")
            or watermark.get("requires_authoritative_refresh")
            or (current and current.get("state") != LEGACY_COMPONENT_COHORT)):
        raise HTTPException(409, detail={"code": "component_execution_blocked"})
    await db[COMPONENT_LIFECYCLES].update_one({"_id": identity}, {"$set": {
        "user_id": user_id, "order_number": order_number, "state": LEGACY_COMPONENT_COHORT,
        "operational_cohort": LEGACY_COMPONENT_COHORT, "updated_at": _now(),
    }}, upsert=True)
    return True


async def persist_component_source_snapshot(
    db: Any, *, user_id: str, order_number: str, payload: dict[str, Any],
    persist: Any, created_event: bool = False, authoritative_refresh: bool = False,
    allow_delivery_observation: bool = True, before_persist: Any = None,
    allow_inventory_intake: bool = False,
    inventory_received_at: Any = None,
) -> dict[str, Any]:
    """Fence the canonical write, not merely its later fulfillment callback.

    Provider I/O has already completed. The persistence callback contains only
    local writes and joins the same owner transaction as the source watermark.
    Equal-version cancellation wins; an unversioned snapshot cannot replace a
    versioned one. Replays still reach fulfillment to retry a durable intent.
    """
    version = component_provider_version(payload, created_event=created_event)
    from inventory_order_reconciliation import source_intake_status
    pending_review = source_intake_status(payload) == "pending_review"
    status = payload.get("status") or {}
    status = status.get("slug") or status.get("name") if isinstance(status, dict) else status
    cancelled = _text(status).lower() in {"cancel", "cancelled", "canceled", "refunded", "ملغي", "ملغى"}

    async def write(scoped):
        if before_persist is not None:
            await before_persist(scoped)
        query = {"user_id": user_id, "order_number": order_number}
        current = await scoped.unified_orders.find_one(query) or {}
        watermark = current.get("g47_salla_snapshot") or {}
        raw = (current.get("raw_by_source") or {}).get("salla_direct") or {}
        # Legacy resyncs could advance raw data without its watermark. Light
        # status reads have a separate clock and may contain a newer cancel.
        # No full response may regress either observation while recovering.
        observed_versions = [watermark.get("source_updated_at"),
                             component_provider_version(raw, created_event=True),
                             component_source_time(current.get("last_salla_direct_status_source_updated_at"))]
        previous_version = max((value for value in observed_versions if value), default=None)
        previous_cancelled = bool(watermark.get("cancelled")) or _text(current.get("order_status_slug")).lower() in {"canceled", "cancelled"}
        if (cancelled and not version) or (watermark.get("requires_authoritative_refresh") and not authoritative_refresh):
            # An undated cancellation is ambiguous, never proven stale. Keep
            # the last canonical snapshot and stop execution pending refresh.
            await scoped.unified_orders.update_one(query, {"$set": {"g47_salla_snapshot": {
                **watermark, "revision": int(watermark.get("revision") or 0) + 1,
                "component_pending": True, "requires_authoritative_refresh": True,
            }}}, upsert=True)
            identity = hashlib.sha256(f"{user_id}:{order_number}".encode()).hexdigest()
            await scoped[COMPONENT_LIFECYCLES].update_one({"_id": identity}, {"$set": {
                "user_id": user_id, "order_number": order_number, "state": "blocked", "accepted": False,
                "retry_required": True, "error_code": "component_cancellation_version_required", "updated_at": _now(),
            }, "$setOnInsert": {"generation": 0}}, upsert=True)
            return {"blocked": True, "retry_required": True, "error_code": "component_cancellation_version_required"}
        if previous_version and (not version or version < previous_version or (
            version == previous_version and previous_cancelled and not cancelled
        )):
            # A late, versioned pending-review event can prove eligibility
            # without replacing newer canonical lines/status. Require the same
            # source order and a coherent, non-cancelled current watermark.
            if (allow_inventory_intake and pending_review and version and version < previous_version
                    and not previous_cancelled and not watermark.get("requires_authoritative_refresh")
                    and type(watermark.get("revision")) is int and watermark["revision"] > 0
                    and component_provider_version(raw, created_event=True) == watermark.get("source_updated_at")
                    and _text(raw.get("id")) and _text(raw.get("id")) == _text(payload.get("id"))):
                from inventory_order_intake import enqueue_snapshot
                await enqueue_snapshot(scoped, user_id=user_id, order_number=order_number,
                    source_revision=watermark["revision"], source_updated_at=watermark.get("source_updated_at"),
                    allow_new=True, received_at=inventory_received_at, pending_review=True,
                    pending_review_source_updated_at=version)
            return {"stale": True, "created": False}
        from source_added_item_review import addition_observations
        review_workflow = await scoped["order_review_workflows"].find_one(query) or {}
        observations = addition_observations(current, payload, review_workflow, _now())
        result = await persist(scoped)
        revision = int(watermark.get("revision") or 0) + 1
        await scoped.unified_orders.update_one(query, {"$set": {"source_addition_observations": observations, "g47_salla_snapshot": {
            "source_updated_at": version, "cancelled": cancelled,
            "revision": revision, "component_pending": True,
        }}})
        # Commit reservation intent with the canonical version before optional
        # attribution/accounting callbacks. Source-only historical refreshes
        # can advance an existing opted-in job but cannot opt in a backlog.
        from inventory_order_intake import enqueue_snapshot
        await enqueue_snapshot(scoped, user_id=user_id, order_number=order_number,
            source_revision=revision, source_updated_at=version,
            allow_new=allow_inventory_intake and pending_review, received_at=inventory_received_at,
            pending_review=pending_review,
            force_existing=(current.get("inventory_order_intake") or {}).get("version") == 1)
        # A replay of an accepted contract must not become unavailable while
        # waiting for an optional/later fulfillment callback. Revalidate under
        # this same owner transaction; material changes remain pending.
        revalidation = await revalidate_unchanged_component_snapshot(
            scoped, user_id=user_id, order_number=order_number, source_revision=revision,
        )
        return {**result, "snapshot_revision": revision, "component_revalidation": revalidation}

    result = await operational_owner(db, user_id, write)
    if allow_delivery_observation and not result.get("blocked") and not result.get("stale"):
        # Financial work must run AFTER the restricted operational transaction.
        # P02/pause remain authoritative; failures leave a durable retry marker.
        try:
            from accounting_shipping_native_observer import observe_delivery
            await observe_delivery(db, owner=user_id, order_number=order_number)
        except Exception:
            # The canonical snapshot is already committed. Retrying its sync is
            # safe and recognition owns its immutable per-order deduplication.
            import logging
            logging.getLogger(__name__).exception("MZ2 shipping observation failed after source commit")
    return result


async def record_component_intake_failure(
    db: Any, *, user_id: str, order_number: str, source_updated_at: Any, source_revision: int | None = None,
) -> None:
    """A transport ACK must not erase a failed operational callback."""
    identity = hashlib.sha256(f"{user_id}:{order_number}".encode()).hexdigest()
    version = component_source_time(source_updated_at)
    async def record(scoped):
        snapshot = await scoped.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
        watermark = snapshot.get("g47_salla_snapshot") or {}
        if source_revision is not None and (source_revision != watermark.get("revision") or not watermark.get("component_pending")):
            return
        current = await scoped[COMPONENT_LIFECYCLES].find_one({"_id": identity}) or {}
        if current.get("cancelled") or (current.get("source_updated_at") and (not version or version < current["source_updated_at"])):
            return
        await scoped[COMPONENT_LIFECYCLES].update_one(
            {"_id": identity},
            {"$set": {"user_id": user_id, "order_number": order_number,
                      "source_updated_at": version, "state": "blocked", "accepted": False,
                      "retry_required": True, "error_code": "component_intake_retry_required", "updated_at": _now()},
             "$setOnInsert": {"generation": 0}}, upsert=True,
        )
    await operational_owner(db, user_id, record)


def _component_order_cancelled(order: Any) -> bool:
    markers = {"cancel", "cancelled", "canceled", "refunded", "ملغي", "ملغى"}
    return any(
        marker in _text(getattr(order, key, None)).casefold()
        for key in ("status", "status_native") for marker in markers
    )


def _component_order_lines(order: Any, decision: dict[str, Any]) -> list[dict[str, Any]]:
    decisions = {str(row.get("order_item_id")): row for row in decision.get("lines") or []}
    lines = []
    for item in order.items:
        row = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(vars(item))
        line_id = _text(row.get("order_item_id"))
        if not line_id:
            raise HTTPException(409, detail={"code": "component_order_line_identity_required"})
        selected = decisions.get(line_id, {})
        lines.append({
            **row, "order_line_id": line_id, "product_id": _product_id(item),
            "options_raw": row.get("options_raw") or row.get("options") or [],
            "prebuilt_receipts": [
                {"receipt_id": allocation.get("receipt_id"), "quantity": allocation.get("quantity"),
                 "source_type": allocation.get("source_type")}
                for allocation in selected.get("inventory_allocations") or []
                if allocation.get("receipt_id")
            ],
        })
    return lines


def component_order_fingerprint(order: Any) -> str:
    cancelled = _component_order_cancelled(order)
    lines = [] if cancelled else _component_order_lines(order, {})
    return hashlib.sha256(json.dumps({
        "cancelled": cancelled,
        "eligible": order_is_active(order) and payment_is_eligible(order.payment),
        "lines": [{key: row.get(key) for key in (
            "order_line_id", "product_id", "variant_id", "quantity", "options_raw", "options_normalized", "custom_fields",
        )} for row in lines],
    }, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


async def revalidate_unchanged_component_snapshot(
    db: Any, *, user_id: str, order_number: str, source_revision: int, dry_run: bool = False,
    allow_print_catalog_rename: bool = False,
) -> dict[str, Any]:
    """Advance existing acceptance only after reading the fenced canonical order.

    Lookup refreshes must not reserve stock or advance preparation. An identical
    component contract can retain its existing acceptance; changed or incomplete
    evidence stays pending for the normal lifecycle reconciliation.
    """
    from order_engine.repository import MongoOrderRepository
    from order_engine.service import get_order, OrderNotFoundError
    from stock_component_consumption_service import PLANS

    async def revalidate(scoped):
        selector = {"user_id": user_id, "order_number": order_number}
        source = await scoped.unified_orders.find_one(selector) or {}
        watermark = source.get("g47_salla_snapshot") or {}
        deferred = {"accepted": False, "retry_required": True, "reason": "component_reconciliation_required"}
        if (not isinstance(source_revision, int) or isinstance(source_revision, bool)
                or watermark.get("revision") != source_revision or watermark.get("cancelled")
                or watermark.get("requires_authoritative_refresh")):
            return deferred
        previous = await scoped[COMPONENT_LIFECYCLES].find_one(selector) or {}
        version = watermark.get("source_updated_at")
        previous_version = previous.get("source_updated_at")
        raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
        if (previous.get("accepted") is not True or previous.get("retry_required")
                or previous.get("cancelled") or not previous.get("source_fingerprint")
                or (previous_version and (not version or version < previous_version))
                or component_provider_version(raw, created_event=True) != version):
            return deferred
        try:
            order = await get_order(MongoOrderRepository(scoped), user_id=user_id, order_number=order_number)
        except OrderNotFoundError:
            return deferred
        current_fingerprint = component_order_fingerprint(order)
        legacy = await legacy_component_cohort(scoped, user_id=user_id, order_number=order_number)
        if legacy:
            if previous.get("state") != LEGACY_COMPONENT_COHORT:
                return deferred
        else:
            plan = await scoped[PLANS].find_one({"user_id": user_id, "order_id": order_number}) or {}
            if (previous.get("state") != "reserved" or plan.get("state") != "accepted"
                    or plan.get("reconciliation_required")
                    or (plan.get("source_version") or {}).get("value") != previous.get("generation")):
                return deferred
        rename = None
        zero_price_change = None
        option_price_change = None
        if current_fingerprint != previous["source_fingerprint"]:
            from component_zero_price_recovery import prove_zero_price_currency_change
            zero_price_change = await prove_zero_price_currency_change(
                scoped, user_id=user_id, order_number=order_number, raw=raw, order=order, previous=previous)
            if not zero_price_change:
                from component_option_currency_recovery import prove_option_price_currency_change
                option_price_change = await prove_option_price_currency_change(
                    scoped, user_id=user_id, order_number=order_number, raw=raw, order=order, previous=previous)
        if (current_fingerprint != previous["source_fingerprint"]
                and not zero_price_change and not option_price_change):
            if not allow_print_catalog_rename or not legacy:
                return deferred
            # Legacy orders have no component consumption plan. Never carry a
            # catalogue rename across an inventory reservation contract.
            if await scoped[PLANS].find_one({"user_id": user_id, "order_id": order_number}):
                return deferred
            from component_catalog_label_recovery import legacy_catalog_rename
            rename = await legacy_catalog_rename(
                scoped, user_id=user_id, order_number=order_number,
                raw=raw, order=order, previous=previous)
            if not rename:
                return deferred
        if dry_run:
            return {"accepted": False, "eligible_for_revalidation": True, "dry_run": True,
                    "reason": (option_price_change["reason"] if option_price_change else
                               "zero_option_price_currency_only" if zero_price_change else
                               "unchanged_component_contract")}
        await scoped[COMPONENT_LIFECYCLES].update_one(selector, {"$set": {
            "snapshot_revision": source_revision, "source_updated_at": version, "updated_at": _now(),
            **({"source_fingerprint": current_fingerprint,
                "catalog_label_revalidation": {**rename, "source_revision": source_revision,
                                              "current_fingerprint": current_fingerprint}}
               if rename else {}),
            **({"source_fingerprint": current_fingerprint,
                "zero_price_currency_revalidation": {**zero_price_change, "source_revision": source_revision,
                                                     "current_fingerprint": current_fingerprint}}
               if zero_price_change else {}),
            **({"source_fingerprint": current_fingerprint,
                "option_price_currency_revalidation": {**option_price_change, "source_revision": source_revision,
                                                       "current_fingerprint": current_fingerprint}}
               if option_price_change else {}),
        }})
        await scoped.unified_orders.update_one({**selector, "g47_salla_snapshot.revision": source_revision},
            {"$set": {"g47_salla_snapshot.component_pending": False}})
        return {"accepted": True, "retry_required": False, "reason": "unchanged_component_contract"}

    # A preview is advisory only. Applying always rereads under the owner fence.
    return await revalidate(db) if dry_run else await operational_owner(db, user_id, revalidate)


async def reconcile_component_order_lifecycle(
    db: Any, *, user_id: str, order: Any, source_updated_at: Any = None,
    actor_id: str = "system", decision: dict[str, Any] | None = None,
    strict: bool = False, source_revision: int | None = None,
) -> dict[str, Any]:
    """Persist intake before retryable work; component service owns stock/state.

    This is called on ingestion and explicit review, never by a bulk backfill.
    An acknowledged webhook may leave a visible blocked intent, never a claim
    that component acceptance succeeded. Replaying that event retries the intent.
    """
    from stock_component_consumption_service import PLANS, reserve_component_stock, release_component_stock
    order_number = _text(order.order_number)
    identity = hashlib.sha256(f"{user_id}:{order_number}".encode()).hexdigest()
    cancelled = _component_order_cancelled(order)
    eligible = order_is_active(order) and payment_is_eligible(order.payment)
    from stock_order_files import enabled
    from paid_stock_routing import candidate
    pending = None
    if enabled() and not strict and not cancelled and eligible:
        from order_review_routes import _is_pending_review_order
        pending = await db[WORKFLOWS].find_one(
            {"user_id": user_id, "order_number": order_number}, {"_id": 0}) or {}
        if _is_pending_review_order(order) and pending.get("stage", "pending_review") == "pending_review":
            from review_gift_address import gift_address_review
            source = await db.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
            raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
            eligible = bool(candidate(order, pending) and not raw.get("address_incomplete")
                            and not raw.get("notes") and not gift_address_review(source)["blocked"])
    created_at = component_source_time(getattr(order, "created_at", None))
    version = component_source_time(source_updated_at)
    lines = [] if cancelled else _component_order_lines(order, decision or {})
    fingerprint = component_order_fingerprint(order)

    async def register(scoped):
        previous = await scoped[COMPONENT_LIFECYCLES].find_one({"_id": identity}) or {}
        snapshot = await scoped.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
        watermark = snapshot.get("g47_salla_snapshot") or {}
        if watermark.get("requires_authoritative_refresh"):
            raise HTTPException(409, detail={"code": "component_authoritative_refresh_required"})
        if source_revision is not None and source_revision != int(watermark.get("revision") or 0):
            return {**previous, "stale": True}
        previous_version = previous.get("source_updated_at")
        # A stale provider response cannot supersede a newer intake or cancel.
        if version and previous_version and version < previous_version:
            return {**previous, "stale": True}
        if version and previous_version and version == previous_version and previous.get("cancelled") and not cancelled:
            return {**previous, "stale": True}
        if version and version == previous_version and previous.get("source_fingerprint") not in {None, fingerprint} and not cancelled:
            # A source-only authoritative refresh can change line/payment facts
            # without advancing the provider timestamp. Only an explicit strict
            # operation with the current canonical revision may reconcile it.
            # An event replay or a caller DTO alone is never sufficient proof.
            canonical_match = False
            if strict and source_revision is not None and version == watermark.get("source_updated_at"):
                from order_engine.repository import MongoOrderRepository
                from order_engine.service import get_order
                canonical = await get_order(MongoOrderRepository(scoped), user_id=user_id, order_number=order_number)
                canonical_match = component_order_fingerprint(canonical) == fingerprint
            if not canonical_match:
                return {**previous, "stale": True}
        if not version and previous_version and not strict and not cancelled:
            return {**previous, "stale": True}
        if (previous.get("source_fingerprint") == fingerprint and (not version or version == previous_version)
                and previous.get("eligible") == eligible):
            return {**previous, "snapshot_revision": watermark.get("revision")}
        generation = int(previous.get("generation") or 0) + 1
        from bundle_fulfillment_v2 import capture_intake
        from bundle_reporting_cost import canonical_sale_created_at
        reporting_costs = deepcopy(previous.get("reporting_cost_snapshots") or {})
        blocked_bundle_intakes = {}
        bundle_intake = await capture_intake(
            scoped, user_id, lines, previous.get("bundle_intake_snapshots"),
            reporting_costs=reporting_costs, blocked_intakes=blocked_bundle_intakes,
            order_created_at=canonical_sale_created_at(snapshot), legacy_order=order_number if enabled() else None)
        from order_cost_authority import capture_reporting_costs
        reporting_costs = await capture_reporting_costs(
            scoped, user_id, lines, reporting_costs, bundle_intake)
        new_bundle_keys = set(bundle_intake) - set(previous.get("bundle_intake_snapshots") or {})
        new_reporting_keys = set(reporting_costs) - set(previous.get("reporting_cost_snapshots") or {})
        if blocked_bundle_intakes:
            # This bundle's pre-existing supplier-service execution was never
            # authorized by a financial proof. Before the opt-in, strict intake
            # rejected it *inside registration*. Preserve that behavior for
            # pre-G47 orders: do not overwrite an existing legacy acceptance
            # marker with a new blocked lifecycle (which would break legacy
            # ready-piece/consumption and supplier export).
            try:
                legacy_blocked_bundle = await legacy_component_cohort(
                    scoped, user_id=user_id, order_number=order_number)
            except HTTPException:
                # Keep the existing source-date/configuration failure path.
                # It will be assessed again at the established lifecycle gate.
                legacy_blocked_bundle = False
            if legacy_blocked_bundle:
                raise HTTPException(409, detail={"code": "bundle_component_policy_unresolved"})
        if new_bundle_keys or new_reporting_keys:
            # A refresh/import of a legacy sale observes today's catalog, not
            # its original price. Preserve operational intake, but never create
            # historical reporting proof from that observation.
            try:
                legacy_capture = await legacy_component_cohort(scoped, user_id=user_id, order_number=order_number)
            except HTTPException:
                legacy_capture = True  # Missing creation proof is not history.
            if legacy_capture:
                for key in new_reporting_keys:
                    reporting_costs.pop(key)
                for key in new_bundle_keys:
                    if bundle_intake[key] is not None:
                        bundle_intake[key]["historical_cost_verified"] = False
        row = {
            "_id": identity, "user_id": user_id, "order_number": order_number,
            "generation": generation, "source_updated_at": version or previous_version,
            "source_created_at": created_at, "source_fingerprint": fingerprint,
            "cancelled": cancelled or bool(previous.get("cancelled")),
            "eligible": eligible, "state": "pending", "retry_required": True,
            "updated_at": _now(), "plan_id": previous.get("plan_id"),
            "bundle_intake_snapshots": bundle_intake,
            "reporting_cost_snapshots": reporting_costs,
            "bundle_financial_blocked": blocked_bundle_intakes,
        }
        await scoped[COMPONENT_LIFECYCLES].replace_one({"_id": identity}, row, upsert=True)
        return {**row, "snapshot_revision": watermark.get("revision")}

    intent = await operational_owner(db, user_id, register)
    if intent.get("stale"):
        if strict:
            raise HTTPException(409, detail={"code": "component_source_event_stale"})
        return {"state": "stale_ignored", "accepted": False, "generation": intent.get("generation")}

    async def apply(scoped):
        current = await scoped[COMPONENT_LIFECYCLES].find_one({"_id": identity})
        if current["generation"] != intent["generation"]:
            raise HTTPException(409, detail={"code": "component_lifecycle_changed"})
        snapshot = await scoped.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
        if (snapshot.get("g47_salla_snapshot") or {}).get("revision") != intent.get("snapshot_revision"):
            raise HTTPException(409, detail={"code": "component_source_event_stale"})
        legacy = await legacy_component_cohort(scoped, user_id=user_id, order_number=order_number)
        if current.get("cancelled") and legacy:
            result, state = {}, "cancelled"
        elif current.get("cancelled"):
            result = await release_component_stock(
                scoped, merchant_id=user_id, order_id=order_number,
                source_version=current["generation"], actor_id=actor_id,
            )
            state = "reconciliation_required" if result.get("reconciliation_required") else "cancelled"
        elif current.get("bundle_financial_blocked"):
            # Financial proof cannot authorize component execution or change
            # the existing supplier route. Cancellation still releases stock.
            raise HTTPException(409, detail={"code": "bundle_component_policy_unresolved"})
        elif not eligible:
            result, state = {}, "awaiting_eligibility"
        elif legacy:
            result, state = {}, LEGACY_COMPONENT_COHORT
        else:
            frozen_plan = await scoped[PLANS].find_one({"user_id": user_id, "order_id": order_number})
            settings = await scoped.settings.find_one({"user_id": user_id}) or {}
            cutoff = component_source_time((settings.get("g47_inventory") or {}).get("component_lifecycle_starts_at"))
            if not frozen_plan:
                if not cutoff:
                    raise HTTPException(409, detail={"code": "component_configuration_required"})
                if not created_at or created_at < cutoff:
                    raise HTTPException(409, detail={"code": "component_historical_order_requires_review"})
                if not version and not strict:
                    raise HTTPException(409, detail={"code": "component_source_version_required"})
            frozen_lines = {row["order_line_id"]: row for row in (frozen_plan or {}).get("lines") or []}
            if not frozen_plan:
                from product_inventory_receipt_routes import INVENTORY_RECEIPTS
                for line in lines:
                    exemptions = []
                    for candidate in line.get("prebuilt_receipts") or []:
                        receipt = await scoped[INVENTORY_RECEIPTS].find_one({"user_id": user_id, "id": candidate["receipt_id"]}) or {}
                        # Purchased finished goods carry no manufacturing
                        # consumption proof: reserve their current recipe.
                        # Unknown/malformed manufacturing proof stays fail-closed.
                        if (receipt.get("source_type") == "stock_preparation_order"
                                or candidate.get("source_type") == "stock_preparation_order"):
                            exemptions.append({"receipt_id": candidate["receipt_id"], "quantity": candidate["quantity"]})
                    line["prebuilt_receipts"] = exemptions
            acceptance_lines = [
                {**row, "prebuilt_receipts": frozen_lines[row["order_line_id"]].get("prebuilt_receipts") or []}
                if row["order_line_id"] in frozen_lines else row for row in lines
            ]
            from bundle_fulfillment_v2 import bundle_option_line
            snapshots = current.get("bundle_intake_snapshots") or {}
            acceptance_lines = [bundle_option_line(row) if snapshots.get(row["order_line_id"]) else row
                                for row in acceptance_lines]
            result = await reserve_component_stock(
                scoped, merchant_id=user_id, order_id=order_number, lines=acceptance_lines,
                source_version=current["generation"], actor_id=actor_id,
                source_created_at=created_at,
                warehouse_ids=(frozen_plan.get("warehouse_ids") if frozen_plan else (decision or {}).get("warehouse_ids")) or None,
            )
            state = "reserved"
        if state == "cancelled":
            # Only unissued, unclaimed full stock files. Printed work needs custody reconciliation.
            pending = await scoped[WORKFLOWS].find_one({
                "user_id": user_id, "order_number": order_number,
                "stage": {"$in": ["ready_to_ship", "reviewed"]}, "stock_route": "full",
                "stock_file": {"$exists": False}, "claim_batch_id": None})
            if pending:
                await _release_order_inventory_reservations(
                    scoped, user_id=user_id, order_number=order_number, reason="cancelled_before_bundle_file")
                await scoped[WORKFLOWS].update_one(
                    {"_id": pending["_id"], "revision": pending["revision"]},
                    {"$unset": {"stock_route": ""}, "$inc": {"revision": 1},
                     "$set": {"stage": "cancelled", "updated_at": _now()}})
        ticket = {
            "identity": identity, "generation": current["generation"],
            "snapshot_revision": intent.get("snapshot_revision"),
            "plan_id": result.get("plan_id"), "state": state,
            "accepted": state in {"reserved", LEGACY_COMPONENT_COHORT}, "retry_required": False,
            "operational_cohort": LEGACY_COMPONENT_COHORT if legacy else "g47",
        }
        await scoped[COMPONENT_LIFECYCLES].update_one(
            {"_id": identity, "generation": current["generation"]},
            {"$set": {**ticket, "updated_at": _now()}, "$unset": {"error_code": ""}},
        )
        if intent.get("snapshot_revision") is not None:
            await scoped.unified_orders.update_one({"user_id": user_id, "order_number": order_number,
                "g47_salla_snapshot.revision": intent["snapshot_revision"]},
                {"$set": {"g47_salla_snapshot.component_pending": False}})
        if paid_attempt and ticket["accepted"]:
            from paid_stock_routing import promote_accepted
            ticket["routing_result"] = await promote_accepted(
                scoped, user_id, order, workflow or None, ticket)
        return ticket

    paid_attempt = False
    try:
        if eligible and not intent.get("cancelled") and decision is None:
            workflow = await db[WORKFLOWS].find_one({"user_id": user_id, "order_number": order_number}, {"_id": 0}) or {}
            frozen = workflow.get("fulfillment_decision") or {}
            if workflow.get("stock_route") and frozen.get("lines"):
                # Replaying intake must not release the accepted child's reservation.
                decision = frozen
            else:
                decision = await build_order_fulfillment_decision(
                    db, user_id=user_id, order=order,
                    operational_items=workflow.get("operational_items") or [],
                    review_items=workflow.get("items") or [],
                    preview_stock=pending is not None and candidate(order, workflow),
                )
            lines = _component_order_lines(order, decision)
            paid_attempt = (pending is not None and candidate(order, workflow)
                            and any(line.get("stock_review_policy") or line.get("bundle")
                                    for line in decision.get("lines", [])))
        result = await operational_owner(db, user_id, apply)
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        if paid_attempt and isinstance(exc, HTTPException):
            from paid_stock_routing import review_reason
            reason = review_reason(exc)
            if reason:
                await db[COMPONENT_LIFECYCLES].update_one(
                    {"_id": identity, "generation": intent["generation"], "state": "pending"},
                    {"$set": {"state": "awaiting_eligibility", "accepted": False,
                              "retry_required": False, "error_code": reason, "updated_at": _now()}})
                return {"state": "awaiting_eligibility", "accepted": False, "error_code": reason}
        code = detail.get("code") if isinstance(detail, dict) else "component_lifecycle_retry_required"
        # Separate durable evidence survives rollback of every stock mutation.
        await db[COMPONENT_LIFECYCLES].update_one(
            {"_id": identity, "generation": intent["generation"], "state": {"$in": ["pending", "blocked"]}},
            {"$set": {"state": "blocked", "accepted": False, "retry_required": True,
                      "error_code": code, "updated_at": _now()}},
        )
        if strict:
            raise
        return {"state": "blocked", "accepted": False, "retry_required": True, "error_code": code}
    if strict and result.get("accepted") is not True:
        raise HTTPException(409, detail={"code": "component_order_not_eligible", "state": result["state"]})
    return {**result, "decision": decision}


async def assert_component_acceptance(db: Any, *, ticket: dict[str, Any]) -> None:
    current = await db[COMPONENT_LIFECYCLES].find_one({"_id": ticket["identity"]}) or {}
    if current.get("generation") != ticket.get("generation") or current.get("state") not in {"reserved", LEGACY_COMPONENT_COHORT} or current.get("cancelled"):
        raise HTTPException(409, detail={"code": "component_acceptance_changed"})
    legacy = await legacy_component_cohort(
        db, user_id=current["user_id"], order_number=current["order_number"],
    )
    if current.get("state") == LEGACY_COMPONENT_COHORT and not legacy:
        raise HTTPException(409, detail={"code": "component_acceptance_changed"})
    snapshot = await db.unified_orders.find_one({"user_id": current.get("user_id"), "order_number": current.get("order_number")}) or {}
    watermark = snapshot.get("g47_salla_snapshot") or {}
    if watermark.get("requires_authoritative_refresh") or watermark.get("component_pending") or watermark.get("revision") != ticket.get("snapshot_revision"):
        raise HTTPException(409, detail={"code": "component_acceptance_changed"})


async def assert_component_execution(db: Any, *, user_id: str, order_number: str, plan: dict[str, Any]) -> None:
    """An accepted old stock plan cannot authorize a blocked newer order."""
    await legacy_component_cohort(db, user_id=user_id, order_number=order_number)
    intent = await db[COMPONENT_LIFECYCLES].find_one({"user_id": user_id, "order_number": order_number}) or {}
    snapshot = await db.unified_orders.find_one({"user_id": user_id, "order_number": order_number}) or {}
    source_version = plan.get("source_version") or {}
    if (intent.get("state") != "reserved" or intent.get("accepted") is not True
            or intent.get("cancelled") or intent.get("retry_required")
            or source_version.get("value") != intent.get("generation")
            or (snapshot.get("g47_salla_snapshot") or {}).get("component_pending")
            or (snapshot.get("g47_salla_snapshot") or {}).get("requires_authoritative_refresh")):
        raise HTTPException(409, detail={"code": "component_execution_blocked"})


async def _consume_batch_components(db: Any, *, user_id: str, batch: dict[str, Any], actor_id: str) -> None:
    """Close no-assembly paths under the same transaction as packing/handoff."""
    from stock_component_consumption_service import PLANS, consume_component_stock
    for number in batch.get("order_numbers") or []:
        plan = await db[PLANS].find_one({"user_id": user_id, "order_id": str(number)})
        if not plan:
            if await allow_legacy_component_execution(db, user_id=user_id, order_number=str(number)):
                continue
            snapshot = await db.unified_orders.find_one({"user_id": user_id, "order_number": str(number)}) or {}
            watermark = snapshot.get("g47_salla_snapshot") or {}
            intent = await db[COMPONENT_LIFECYCLES].find_one({"user_id": user_id, "order_number": str(number)}) or {}
            if (watermark.get("component_pending") or watermark.get("requires_authoritative_refresh")
                    or intent.get("cancelled") or intent.get("state") in {"pending", "blocked", "cancelled", "reconciliation_required"}):
                raise HTTPException(409, detail={"code": "component_execution_blocked"})
            # Canonical creation already proved this is the new cohort. A DTO
            # or inferred historical date cannot override that decision.
            raise HTTPException(409, detail={"code": "component_reservation_missing"})
        await assert_component_execution(db, user_id=user_id, order_number=str(number), plan=plan)
        result = await consume_component_stock(db, merchant_id=user_id, order_id=str(number), actor_id=actor_id)
        if any(unit.get("state") != "consumed" for unit in result.get("units") or []):
            raise HTTPException(409, detail={"code": "component_execution_incomplete"})


async def auto_route_instant_order(
    db: Any, *, user_id: str, order: Any, source_updated_at: Any = None, source_revision: int | None = None,
) -> dict[str, Any]:
    await ensure_fulfillment_indexes(db)
    return await _auto_route_instant_order(
        db, user_id=user_id, order=order, source_updated_at=source_updated_at, source_revision=source_revision,
    )


async def _auto_route_instant_order(
    db: Any,
    *,
    user_id: str,
    order: Any,
    source_updated_at: Any = None,
    source_revision: int | None = None,
) -> dict[str, Any]:
    """Promote a newly ingested eligible order without human preparation.

    The function is local-only and fail-closed. It can be called after a
    verified webhook or an explicit Orders V2 refresh. Claimed/terminal work
    is never moved backwards by a later event.
    """
    await ensure_fulfillment_indexes(db)
    workflow = await db[WORKFLOWS].find_one(
        {"user_id": user_id, "order_number": order.order_number},
        {"_id": 0},
    )
    current_stage = _text((workflow or {}).get("stage")) or "pending_review"
    component_lifecycle = await reconcile_component_order_lifecycle(
        db, user_id=user_id, order=order, source_updated_at=source_updated_at, source_revision=source_revision,
    )
    if "routing_result" in component_lifecycle:
        return component_lifecycle["routing_result"]
    if component_lifecycle.get("accepted") is not True:
        return {"promoted": False, "reverted": False, "stage": current_stage,
                "component_lifecycle": component_lifecycle, "reason": "component_acceptance_blocked"}
    from reviewed_products_catalog import has_unreviewed_source_additions
    if workflow and (
        workflow.get("stock_route") or workflow.get("stock_file")
        or (current_stage == "in_progress" and (
            workflow.get("source_additions_reviewed") is True
            or has_unreviewed_source_additions(order.model_dump(mode="json"), workflow)
        ))
        or current_stage in TERMINAL_WORKFLOW_STAGES
        or workflow.get("claim_batch_id")
    ):
        return {
            "promoted": False,
            "reverted": False,
            "stage": current_stage,
            "decision": workflow.get("fulfillment_decision"),
            "reason": "workflow_locked",
        }
    decision = await build_order_fulfillment_decision(
        db,
        user_id=user_id,
        order=order,
        operational_items=list(
            (workflow or {}).get("operational_items") or []
        ),
        review_items=list((workflow or {}).get("items") or []),
    )
    async def apply(scoped):
        await assert_component_acceptance(scoped, ticket=component_lifecycle)
        return await _apply_auto_route_decision(
            scoped, user_id=user_id, order=order, workflow=workflow,
            current_stage=current_stage, decision=decision,
        )
    return await operational_owner(db, user_id, apply)


async def _apply_auto_route_decision(
    db: Any, *, user_id: str, order: Any, workflow: dict[str, Any] | None,
    current_stage: str, decision: dict[str, Any],
) -> dict[str, Any]:
    from stock_order_files import enabled, classify, manual_payment
    stock_fields = {}
    if enabled() and current_stage == "pending_review" and any(
            line.get("bundle") for line in decision.get("lines", [])):
        return {"promoted": False, "stage": current_stage, "decision": decision, "reverted": False}
    if enabled() and decision.get("ready_to_ship") and any(
            line.get("requires_branch_inventory") for line in decision.get("lines", [])):
        if workflow and (workflow.get("items") or workflow.get("review_completion_operation_id")):
            return {"promoted": False, "stage": current_stage, "decision": decision, "reverted": False}
        if (manual_payment(order) or current_stage != "pending_review" or (workflow or {}).get("operational_items")
                or any(line.get("stock_review_policy") for line in decision["lines"])):
            decision = {**decision, "ready_to_ship": False, "route_stage": "pending_review"}
        else:
            try:
                stock_fields = await classify(db, user_id, order, decision)
            except HTTPException as error:
                if error.status_code != 409:
                    raise
                decision = {**decision, "ready_to_ship": False, "route_stage": "pending_review",
                            "stock_hold": error.detail}
    if decision.get("ready_to_ship") is not True:
        if (
            workflow
            and current_stage == "ready_to_ship"
            and workflow.get("auto_routed_instant") is True
            and not workflow.get("claim_batch_id")
        ):
            restored_stage = (
                _text(workflow.get("auto_route_previous_stage"))
                or "pending_review"
            )
            if (
                workflow.get("completion_mode") == "mezan_local_v1"
                and _text(workflow.get("review_completion_operation_id"))
                and restored_stage not in {
                    "reviewed", "in_progress", "assembly", "ready_to_ship",
                    *TERMINAL_WORKFLOW_STAGES,
                }
            ):
                # Provider refresh may revoke readiness, but cannot undo an
                # explicit local review. Cancellation/stock checks ran above.
                restored_stage = "reviewed"
            now = _now()
            await db[WORKFLOWS].update_one(
                {
                    "user_id": user_id,
                    "order_number": order.order_number,
                    "stage": "ready_to_ship",
                    "auto_routed_instant": True,
                    "$or": [
                        {"claim_batch_id": {"$exists": False}},
                        {"claim_batch_id": None},
                        {"claim_batch_id": ""},
                    ],
                },
                {"$set": {
                    "stage": restored_stage,
                    "fulfillment_decision": decision,
                    "auto_route_reverted_at": now,
                    "updated_at": now,
                }},
            )
            return {
                "promoted": False,
                "reverted": True,
                "stage": restored_stage,
                "decision": decision,
            }
        return {
            "promoted": False,
            "reverted": False,
            "stage": current_stage,
            "decision": decision,
        }

    return await _store_auto_route(db, user_id=user_id, order=order, workflow=workflow,
        current_stage=current_stage, decision=decision, stock_fields=stock_fields)


async def _store_auto_route(db, *, user_id, order, workflow, current_stage, decision, stock_fields):
    now = _now()
    if workflow:
        result = await db[WORKFLOWS].update_one(
            {
                "user_id": user_id,
                "order_number": order.order_number,
                "stage": current_stage,
                **({"revision": workflow.get("revision")} if stock_fields else {}),
                "$or": [
                    {"claim_batch_id": {"$exists": False}},
                    {"claim_batch_id": None},
                    {"claim_batch_id": ""},
                ],
            },
            {"$set": {
                "stage": "ready_to_ship",
                "fulfillment_decision": decision,
                "ready_to_ship_at": (
                    workflow.get("ready_to_ship_at") or now
                ),
                "auto_routed_instant": True,
                **stock_fields,
                "auto_route_previous_stage": current_stage,
                "auto_routed_at": now,
                "updated_at": now,
                "revision": int(workflow.get("revision") or 0) + 1,
            }},
        )
        promoted = bool(result.modified_count)
    else:
        await db[WORKFLOWS].insert_one({
            "user_id": user_id,
            "order_number": order.order_number,
            "order_id": getattr(order, "order_id", None),
            "stage": "ready_to_ship",
            "revision": 1,
            "items": [],
            "operational_items": [],
            "fulfillment_decision": decision,
            "ready_to_ship_at": now,
            "auto_routed_instant": True,
            **stock_fields,
            "auto_route_previous_stage": "pending_review",
            "auto_routed_at": now,
            "created_at": now,
            "updated_at": now,
        })
        promoted = True
    if promoted:
        await db[EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": user_id,
            "event_type": "instant_order_auto_routed",
            "order_number": order.order_number,
            "warehouse_ids": decision.get("warehouse_ids") or [],
            "occurred_at": now,
        })
    return {
        "promoted": promoted,
        "reverted": False,
        "stage": "ready_to_ship" if promoted else current_stage,
        "decision": decision,
    }


def effective_operation_actor(
    user: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Resolve the human who actually performed a native operation.

    Native employee requests are tenant-scoped through the merchant principal,
    but mobile_app_request_user preserves the authenticated employee in
    server-owned _mobile_actor_* fields. This helper changes audit attribution
    only; it does not alter tenant scope or authorization.
    """
    mobile_actor_id = _text(user.get("_mobile_actor_id"))
    if (
        _text(user.get("_session_client")) == "amasi_mobile"
        and mobile_actor_id
    ):
        return {
            "id": mobile_actor_id,
            "name": (
                _text(user.get("_mobile_actor_name"))
                or _text(user.get("_mobile_actor_email"))
                or mobile_actor_id
            ),
            "email": _text(user.get("_mobile_actor_email")),
        }
    return {
        "id": _text((context or {}).get("actor_id")) or _text(user.get("id")),
        "name": (
            _text(user.get("name"))
            or _text(user.get("email"))
            or _text((context or {}).get("actor_id"))
            or "مستخدم ميزان"
        ),
        "email": _text(user.get("email")),
    }


async def _actor_context(
    db: Any,
    user: dict[str, Any],
) -> dict[str, Any]:
    actor_id = _text(user.get("id"))
    role = _text(user.get("role")).casefold()
    if role == "owner" or user.get("is_owner") is True:
        return {
            "actor_id": actor_id,
            "merchant_id": actor_id,
            "is_owner": True,
            "permissions": set(PERMISSIONS),
            "warehouse_ids": None,
            "workplace_warehouse_id": None,
            "responsibilities": {
                "instant_ready",
                "packing",
                "shipping_labeling",
                "carrier_handoff",
            },
        }
    merchant_id = _text(user.get("created_by"))
    if not merchant_id:
        raise HTTPException(
            status_code=409,
            detail={"code": "employee_store_not_linked"},
        )
    assignment = await find_role_assignment(
        db,
        owner_user_id=merchant_id,
        user_id=actor_id,
    )
    permissions = set(effective_permissions(assignment))
    reader = user.get("_web_workspace_read")
    if reader and reader[1] == merchant_id:
        read_permissions = {
            "fulfillment.mine": {"preparation.assigned.read", "inventory.preparation.receive"},
            "fulfillment.progress": {"preparation.assigned.read"},
            "fulfillment.supplier_receipt": {"inventory.preparation.receive"},
            "fulfillment.receiving": {"inventory.preparation.receive"},
            "fulfillment.assembly": {"fulfillment.ready.read"},
            "fulfillment.completed": {"fulfillment.ready.read"},
            "fulfillment.delivering": {"fulfillment.ready.read"},
            "fulfillment.delivered": {"fulfillment.ready.read"},
        }
        # Request-scoped GET only. The warehouse, employee and responsibility
        # constraints below remain those of the logged-in account.
        permissions |= read_permissions.get(reader[0], set())
    return {
        "actor_id": actor_id,
        "merchant_id": merchant_id,
        "is_owner": False,
        "permissions": permissions,
        "warehouse_ids": set((assignment or {}).get("warehouse_ids") or []),
        "workplace_warehouse_id": _text(
            (assignment or {}).get("workplace_warehouse_id")
        ) or None,
        "responsibilities": set(
            (assignment or {}).get("fulfillment_responsibilities") or []
        ),
    }


def _require_permission(
    context: dict[str, Any],
    permission: str,
    *,
    responsibility: str | None = None,
) -> None:
    if permission not in context["permissions"]:
        raise HTTPException(
            status_code=403,
            detail={"code": "fulfillment_permission_required", "permission": permission},
        )
    if (
        not context["is_owner"]
        and responsibility
        and responsibility not in context["responsibilities"]
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "fulfillment_responsibility_required",
                "responsibility": responsibility,
            },
        )


def _can_operate_completed_carrier_label(context: dict[str, Any]) -> bool:
    if "fulfillment.labels.print" not in context["permissions"]:
        return False
    return bool(
        context["is_owner"]
        or "shipping_labeling" in context["responsibilities"]
    )


def _can_receive_carrier_handoff(context: dict[str, Any]) -> bool:
    return bool(
        "fulfillment.carrier.handoff" in context["permissions"]
        and (
            context["is_owner"]
            or "carrier_handoff" in context["responsibilities"]
        )
    )


def _carrier_handoff_http_error(exc: CarrierHandoffError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={
            "code": exc.code,
            "message": str(exc),
            **exc.details,
        },
    )


def _warehouse_allowed(
    context: dict[str, Any],
    warehouse_ids: list[str],
) -> bool:
    required = {str(value) for value in warehouse_ids if value}
    if not required:
        return False
    if context["is_owner"]:
        return True
    return required.issubset(context["warehouse_ids"])


def _ready_order_allowed(
    context: dict[str, Any],
    workflow: dict[str, Any],
) -> bool:
    warehouses = (
        (workflow.get("fulfillment_decision") or {}).get("warehouse_ids")
        or []
    )
    if warehouses:
        return _warehouse_allowed(context, warehouses)
    # Preparation orders are physical pieces already received into Mezan's
    # assembly queue. They do not need an inventory-location assignment to be
    # assembled and labeled.
    return _text(workflow.get("ready_to_ship_source")) == "preparation_receipt"


async def _order_view(
    repository: MongoOrderRepository,
    *,
    user_id: str,
    workflow: dict[str, Any],
) -> dict[str, Any] | None:
    try:
        order = await get_order(
            repository,
            user_id=user_id,
            order_number=_text(workflow.get("order_number")),
        )
    except OrderNotFoundError:
        return None
    return _serialize_order_view(order, workflow)


def _serialize_order_view(order: Any, workflow: dict[str, Any]) -> dict[str, Any]:
    # Current provider facts are a read projection, independent of a previous
    # print attempt. They never grant permission to open/print a saved label.
    shipping = order.shipping
    cancelled = _text(shipping.status).lower() in {"cancelled", "canceled", "void", "deleted"}
    label_available = bool(shipping.label_url and shipping.tracking_number and not cancelled)
    current_shipment = {
        "source": "salla_current_shipping",
        "shipment_id": shipping.shipment_id,
        "carrier_name": shipping.company,
        "carrier_code": shipping.company_code,
        "tracking_number": shipping.tracking_number,
        "label_status": (
            "cancelled" if cancelled else "available" if label_available
            else "pending" if shipping.shipment_id or shipping.tracking_number else "none"
        ),
        "label_available": label_available,
    }
    return {
        "order_number": order.order_number,
        "order_id": order.order_id,
        "customer_name": order.customer.name,
        "customer_mobile": order.customer.mobile,
        "city": (
            order.shipping.address.city
            if order.shipping.address
            else None
        ),
        "shipping_company": order.shipping.company,
        "current_shipment": current_shipment,
        "items_count": len(order.items),
        "items": [{
            "order_item_id": item.order_item_id,
            "name": item.name,
            "sku": item.sku,
            "quantity": item.quantity,
        } for item in order.items],
        "warehouse_ids": (
            (workflow.get("fulfillment_decision") or {}).get("warehouse_ids")
            or []
        ),
        "warehouse_resolution_source": (
            (workflow.get("fulfillment_decision") or {}).get(
                "warehouse_resolution_source"
            )
            or "inventory_location_missing"
        ),
        "claimed": bool(workflow.get("claim_batch_id")),
        "claim_batch_id": workflow.get("claim_batch_id"),
        "claimed_by": workflow.get("claimed_by"),
        "claimed_by_name": workflow.get("claimed_by_name"),
        "ready_at": workflow.get("ready_to_ship_at"),
        "ready_to_ship_source": workflow.get("ready_to_ship_source"),
        "assembly_status": workflow.get("assembly_status"),
        "assembly_completion_confirmed": workflow.get("assembly_status") == "completed",
        "assembly_ready_count": int(
            workflow.get("assembly_ready_piece_count") or 0
        ),
        "assembly_piece_count": int(
            workflow.get("assembly_piece_count")
            or workflow.get("preparation_piece_count")
            or 0
        ),
        "print_batch_id": (
            workflow.get("shipping_print_batch_id")
            or workflow.get("claim_batch_id")
        ),
        "completed_at": workflow.get("completed_at"),
        "order_status": order.status,
        "order_status_native": order.status_native,
        "salla_order_status": workflow.get("salla_order_status"),
        "carrier_label_status": workflow.get("carrier_label_status"),
        "carrier_label_ready": bool(workflow.get("carrier_label_ready")),
        "carrier_label_url": workflow.get("carrier_label_url"),
        "carrier_label_type": workflow.get("carrier_label_type"),
        "carrier_label_print_data": workflow.get("carrier_label_print_data"),
        "carrier_name": workflow.get("carrier_name") or order.shipping.company,
        "carrier_tracking_number": workflow.get("carrier_tracking_number"),
        "carrier_label_message": workflow.get("carrier_label_message"),
        "carrier_label_error_code": workflow.get("carrier_label_error_code"),
        "carrier_label_error_message": workflow.get("carrier_label_error_message"),
        "carrier_label_print_confirmed": bool(
            workflow.get("carrier_label_print_confirmed")
        ),
        "carrier_label_print_confirmed_at": workflow.get(
            "carrier_label_print_confirmed_at"
        ),
        "carrier_label_print_confirmed_by_name": workflow.get(
            "carrier_label_print_confirmed_by_name"
        ),
        "carrier_handoff_state": workflow.get("carrier_handoff_state"),
        "carrier_handoff_employee_id": workflow.get(
            "carrier_handoff_employee_id"
        ),
        "carrier_handoff_employee_name": workflow.get(
            "carrier_handoff_employee_name"
        ),
        "carrier_handoff_scanned_at": workflow.get(
            "carrier_handoff_scanned_at"
        ),
        "carrier_handoff_released_at": workflow.get(
            "carrier_handoff_released_at"
        ),
        "carrier_handoff_release_source": workflow.get(
            "carrier_handoff_release_source"
        ),
        "delivering_at": workflow.get("delivering_at"),
        "delivered_at": workflow.get("delivered_at"),
        "customer_service_instructions": [instruction_banner(row) for row in workflow.get("customer_service_instructions") or []],
        "customer_service_hold_active": bool(
            workflow.get("customer_service_hold_active")
        ),
    }


async def _workflow_orders(
    repository: MongoOrderRepository,
    *,
    user_id: str,
    workflows: list[dict[str, Any]],
) -> AsyncIterator[tuple[dict[str, Any], Any]]:
    """Hydrate queue rows in bounded batches, preserving workflow order.

    No shared cache: every read uses current tenant-scoped order facts. Missing
    or invalid orders still leave room for later candidates in the same queue.
    """
    for start in range(0, len(workflows), 100):
        batch = workflows[start:start + 100]
        orders = await get_orders(
            repository,
            user_id=user_id,
            order_numbers=[_text(row.get("order_number")) for row in batch],
        )
        for workflow in batch:
            order = orders.get(_text(workflow.get("order_number")))
            if order is None:
                continue
            yield workflow, order
        await asyncio.sleep(0)


async def _order_views(
    repository: MongoOrderRepository,
    *,
    user_id: str,
    workflows: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    items = []
    async for workflow, order in _workflow_orders(
        repository, user_id=user_id, workflows=workflows,
    ):
        items.append(_serialize_order_view(order, workflow))
        if len(items) >= limit:
            break
    return items


def make_fulfillment_v2_router(
    db: Any,
    current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/fulfillment-v2", tags=["Mezan Fulfillment V2"])
    repository = MongoOrderRepository(db)

    @router.get("/ready-to-ship")
    async def list_ready_to_ship(
        limit: int = Query(default=100, ge=1, le=300),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.ready.read",
            responsibility="instant_ready",
        )
        workflows = await db[WORKFLOWS].find(
            {
                "user_id": context["merchant_id"],
                "stage": "ready_to_ship",
                "stock_route": {"$exists": False},
            },
            {"_id": 0},
        ).sort("ready_to_ship_at", 1).limit(limit * 3).to_list(limit * 3)
        eligible = [workflow for workflow in workflows
                    if _ready_order_allowed(context, workflow)
                    and (not _text(workflow.get("claimed_by"))
                         or _text(workflow.get("claimed_by")) == context["actor_id"]
                         or context["is_owner"])]
        items = await _order_views(
            repository, user_id=context["merchant_id"], workflows=eligible, limit=limit,
        )
        return {
            "items": items,
            "total": len(items),
            "permissions": {
                "can_claim": "fulfillment.batch.claim" in context["permissions"],
                "can_print": "fulfillment.labels.print" in context["permissions"],
                "can_reprint": "fulfillment.labels.reprint" in context["permissions"],
                "can_pack": "fulfillment.pack.confirm" in context["permissions"],
                "can_handoff": "fulfillment.carrier.handoff" in context["permissions"],
            },
        }

    @router.get("/completed")
    async def list_completed_assembly_orders(
        limit: int = Query(default=100, ge=1, le=300),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.ready.read")
        can_label = _can_operate_completed_carrier_label(context)
        can_handoff = _can_receive_carrier_handoff(context)
        if not can_label and not can_handoff:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "fulfillment_responsibility_required",
                    "responsibility": "shipping_labeling_or_carrier_handoff",
                },
            )
        query: dict[str, Any] = {
            "user_id": context["merchant_id"],
            "stage": "completed",
            "assembly_status": "completed",
        }
        # Labeling owns the order until the handoff employee scans the AWB.
        # Handoff employees receive their custody list from the dedicated
        # endpoint below and must not see other employees' labeling queues.
        if can_label:
            query["carrier_label_print_confirmed"] = {"$ne": True}
            query["$or"] = [
                {"carrier_handoff_employee_id": {"$exists": False}},
                {"carrier_handoff_employee_id": None},
                {"carrier_handoff_employee_id": ""},
            ]
        else:
            query["carrier_handoff_employee_id"] = "__scan_to_receive__"
        workflows = await db[WORKFLOWS].find(
            query,
            {"_id": 0},
        ).sort("completed_at", -1).limit(limit * 2).to_list(limit * 2)
        eligible = [workflow for workflow in workflows
                    if (not _text(workflow.get("claimed_by"))
                        or _text(workflow.get("claimed_by")) == context["actor_id"]
                        or context["is_owner"])]
        items = await _order_views(
            repository, user_id=context["merchant_id"], workflows=eligible, limit=limit,
        )
        batch_ids = sorted({
            _text(row.get("print_batch_id"))
            for row in items
            if _text(row.get("print_batch_id"))
        })
        batches = (
            await db[BATCHES].find(
                {
                    "user_id": context["merchant_id"],
                    "id": {"$in": batch_ids},
                },
                {"_id": 0, "id": 1, "print_count": 1, "status": 1},
            ).to_list(max(1, len(batch_ids)))
            if batch_ids
            else []
        )
        batch_by_id = {_text(row.get("id")): row for row in batches}
        for row in items:
            batch = batch_by_id.get(_text(row.get("print_batch_id"))) or {}
            row["print_count"] = int(batch.get("print_count") or 0)
            row["print_status"] = _text(batch.get("status")) or None
        return {
            "items": items,
            "total": len(items),
            "permissions": {
                "can_print": can_label,
                "can_confirm_print": can_label,
                "can_handoff_scan": can_handoff,
                "can_reprint": (
                    "fulfillment.labels.reprint" in context["permissions"]
                ),
            },
        }

    @router.post("/completed/{order_number}/carrier-label")
    @router.post("/completed/{order_number}/carrier-label/refresh")
    @router.post("/completed/{order_number}/carrier-label/refresh-saved")
    @router.post("/completed/{order_number}/carrier-label/amasi")
    @router.post("/completed/{order_number}/carrier-label/amasi/refresh")
    async def retired_carrier_label(order_number: str, user: dict = Depends(current_user)):
        if user.get("_session_client") == "amasi_mobile":
            from assembly_mobile_settings import _scope
            await _scope(db, user)
        else:
            context = await _actor_context(db, user)
            _require_permission(context, "fulfillment.labels.print")
            if not _can_operate_completed_carrier_label(context):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "fulfillment_responsibility_required",
                        "responsibility": "shipping_labeling",
                    },
                )
        raise HTTPException(410, detail={"code": "shipping_label_route_retired"})

    async def _amasi_compatible_label_action(
        *, order_number: str, user: dict[str, Any], issue: bool, mobile_v1: bool = False,
    ) -> dict[str, Any]:
        """Isolated order-first label pilot; no shipment creation or stock write.

        The old completion/refresh endpoints are deliberately left available
        for rollback until preview, device and live-carrier checks pass.
        """
        from order_engine.amasi_shipping_compat import carrier_label
        from fulfillment_carrier_label import _workflow_patch, _now
        from salla_integration.service import SallaError

        async def authorized_owner():
            if user.get("_session_client") == "amasi_mobile":
                # The completed-orders list also serves handoff staff. Its
                # merchant-shaped native principal is not a print grant.
                from assembly_mobile_settings import _scope as assembly_app_scope
                owner, _ = await assembly_app_scope(db, user)
                return owner
            context = await _actor_context(db, user)
            _require_permission(context, "fulfillment.labels.print", responsibility="shipping_labeling")
            return context["merchant_id"]

        number = _text(order_number)
        owner = await authorized_owner()

        async def authorize_current_owner():
            if await authorized_owner() != owner:
                raise HTTPException(403, detail={"code": "completion_owner_changed"})

        try:
            workflow = await _require_print_completed_workflow(db, user_id=owner, order_number=number)
            if mobile_v1 and issue and workflow.get("stage") != "completed":
                raise HTTPException(409, detail={"code": "assembly_completion_required"})
            if mobile_v1:
                from order_engine.amasi_shipping_compat import local_mezan_courier_label, mezan_courier_name, with_courier_destination
                from order_engine.shipping_label_service import _label_baseline

                try:
                    if await mezan_courier_name(db, owner, number):
                        from shipping_pending_snapshot_recovery import recover_pending_print_snapshot
                        await recover_pending_print_snapshot(db, owner, number, authorize=authorize_current_owner)

                        async def local_document(scoped, shipment_rows):
                            current = await _require_print_completed_workflow(scoped, user_id=owner, order_number=number)
                            if issue and current.get("stage") != "completed":
                                raise HTTPException(409, detail={"code": "assembly_completion_required"})
                            document = await local_mezan_courier_label(scoped, owner, number, current, shipment_rows)
                            if document is None:
                                return None
                            await authorize_current_owner()
                            patch = _workflow_patch(document, now=_now())
                            # Reading a verified local order does not refresh the Salla verification clock.
                            del patch["salla_order_status"], patch["salla_order_status_verified_at"]
                            await scoped.order_review_workflows.update_one(
                                {"user_id": owner, "order_number": number, "assembly_status": "completed"},
                                {"$set": patch},
                            )
                            return document
                        document = await with_courier_destination(db, owner, local_document)
                        if document is not None:
                            return document

                    source_before = await _label_baseline(db, owner, number)
                    result = await carrier_label(db, owner, number, issue=False, completed_only=True)
                except ShippingLabelError as exc:
                    if exc.code != "carrier_order_in_progress":
                        raise
                    if issue:
                        from assembly_completion_delivery import resume
                        journal = workflow.get("assembly_delivery") or {}
                        if journal.get("version") != 2 or journal.get("legacy_readback_only"):
                            raise HTTPException(409, detail={"code": "completion_status_unconfirmed"})
                        await authorize_current_owner()
                        state = await resume(db, user_id=owner, order_number=number,
                                             authorize_first_issue=authorize_current_owner)
                        await authorize_current_owner()
                        if state.get("requires_attention"):
                            raise HTTPException(409, detail={"code": state.get("error_code") or "completion_status_unconfirmed"})
                    # Only a new order-first GET confirming completion may
                    # expose a printable label. Never revive a saved PDF here.
                    return {"ok": True, "ready": False, "order_number": number,
                            "order_status_completed": False, "assembly_completion_confirmed": True,
                            "message": "بانتظار تأكيد تنفيذ الطلب في سلة."}
            else:
                result = await carrier_label(db, owner, number, issue=issue)
        except ShippingLabelError as exc:
            raise HTTPException(exc.status_code, detail={
                "code": exc.code, "message": str(exc), "order_number": number,
            }) from exc
        except SallaError as exc:
            raise HTTPException(502, detail={
                "code": "salla_order_unavailable",
                "message": "تعذّر جلب الطلب من سلة؛ لم تُنشأ شحنة بديلة.",
                "order_number": number,
            }) from exc

        # Keep the existing employee-permission boundary, including revocation
        # during external IO. Carrier content comes from the current Salla read.
        await authorize_current_owner()
        patch = _workflow_patch(result, now=_now())
        if result.get("observed_order_status"):
            patch["salla_order_status"] = result["observed_order_status"]
        # Web and mobile share this snapshot. A delayed provider response must
        # never replace a newer observation or cross a handoff/status change.
        fence = {"user_id": owner, "order_number": number, "assembly_status": "completed"}
        for field in ("stage", "shipping_status_epoch", "carrier_label_verified_at",
                      "carrier_shipment_id", "carrier_label_print_confirmed",
                      "carrier_handoff_employee_id", "carrier_handoff_state",
                      "store_courier_assignee_id", "store_courier_assignee_name", "store_delivery_assignment_id"):
            fence[field] = workflow.get(field)
        async def persist(scoped):
            if mobile_v1 and await _label_baseline(scoped, owner, number) != source_before:
                raise HTTPException(409, detail={"code": "shipping_snapshot_changed"})
            return await scoped.order_review_workflows.update_one(fence, {"$set": patch})

        if mobile_v1:
            from operational_atomic import operational_owner
            saved = await operational_owner(db, owner, persist)
        else:
            saved = await persist(db)
        if saved.matched_count != 1:
            raise HTTPException(409, detail={
                "code": "shipping_snapshot_changed",
                "message": "تغيّرت بيانات الشحنة أثناء التحقق. أعد قراءة البوليصة الحالية.",
            })
        return {
            **result, "order_number": number,
            "assembly_completion_confirmed": True,
        }

    async def _mobile_carrier_label_v1(order_number: str, user: dict, *, issue: bool):
        try:
            result = await _amasi_compatible_label_action(
                order_number=order_number, user=user, issue=issue, mobile_v1=True,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            raise HTTPException(exc.status_code, headers=exc.headers, detail={
                **detail, "contract_version": 1, "print_state": "failed",
            }) from exc
        return {**result, "contract_version": 1,
                "print_state": "ready" if result["ready"] else "pending"}

    @router.post("/completed/{order_number}/carrier-label/v1")
    async def issue_mobile_carrier_label_v1(order_number: str, user: dict = Depends(current_user)):
        return await _mobile_carrier_label_v1(order_number, user, issue=True)

    @router.post("/completed/{order_number}/carrier-label/v1/refresh")
    async def refresh_mobile_carrier_label_v1(order_number: str, user: dict = Depends(current_user)):
        return await _mobile_carrier_label_v1(order_number, user, issue=False)

    @router.post("/completed/{order_number}/carrier-label/v1/complete-and-refresh")
    async def complete_and_refresh_mobile_label(order_number: str, user: dict = Depends(current_user)):
        from assembly_manual_label_refresh import complete_and_refresh
        from assembly_mobile_settings import _scope as assembly_app_scope
        from order_engine.amasi_shipping_compat import mezan_courier_name
        from salla_integration.service import SallaError
        owner, _ = await assembly_app_scope(db, user)
        number = _text(order_number)
        internal_courier = await mezan_courier_name(db, owner, number)
        async def authorize():
            if (await assembly_app_scope(db, user))[0] != owner:
                raise HTTPException(403, detail={"code": "completion_owner_changed"})
        try:
            # Android fetch uses the same current-label read as ordinary printing
            # for every carrier. An already completed external order needs no
            # completion POST or the additional local evidence required for one.
            # Only an explicit unconfirmed status enters the fenced action below;
            # read failures, cancellation and changed shipping never fall back.
            current_result = await _mobile_carrier_label_v1(number, user, issue=False)
            if current_result.get("order_status_completed") is not False:
                return current_result
            if internal_courier:
                return await complete_and_refresh(db, owner, number, authorize,
                    require_completed_stage=True)
            return await complete_and_refresh(db, owner, number, authorize)
        except ShippingLabelError as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": str(exc)}) from exc
        except (SallaError, TimeoutError) as exc:
            raise HTTPException(502, detail={"code": "completion_status_unconfirmed",
                "message": "تعذّر تأكيد تحديث الحالة وجلب البوليصة؛ لم تُكرر العملية تلقائيًا."}) from exc

    @router.post("/completed/{order_number}/carrier-label/confirm-print")
    async def confirm_completed_order_carrier_label_print(
        order_number: str,
        payload: CarrierBarcodeRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.labels.print",
            responsibility="shipping_labeling",
        )
        try:
            return await confirm_carrier_label_print(
                db,
                user_id=context["merchant_id"],
                order_number=_text(order_number),
                scanned_barcode=payload.barcode,
                actor_id=context["actor_id"],
                actor_name=(
                    _text(user.get("name") or user.get("email"))
                    or "موظف العنونة والشحن"
                ),
            )
        except CarrierHandoffError as exc:
            raise _carrier_handoff_http_error(exc) from exc

    @router.get("/carrier-handoff")
    async def list_employee_carrier_handoff_shipments(
        limit: int = Query(default=100, ge=1, le=300),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.carrier.handoff",
            responsibility="carrier_handoff",
        )
        query: dict[str, Any] = {
            "user_id": context["merchant_id"],
            "stage": "completed",
            "carrier_handoff_state": "with_handoff_employee",
        }
        actor = effective_operation_actor(user, context)
        if not context["is_owner"] or actor["id"] != context["merchant_id"]:
            query["carrier_handoff_employee_id"] = actor["id"]
        workflows = await db[WORKFLOWS].find(
            query,
            {"_id": 0},
        ).sort("carrier_handoff_scanned_at", -1).limit(limit).to_list(limit)
        rows = await _order_views(
            repository, user_id=context["merchant_id"], workflows=workflows, limit=limit,
        )
        items = []
        for row in rows:
            if not carrier_handoff_custody_is_visible(
                workflow_stage="completed",
                handoff_state=row.get("carrier_handoff_state"),
                order_status_slug=row.get("order_status"),
                order_status_name=row.get("order_status_native"),
            ):
                continue
            items.append(row)
        return {
            "items": items,
            "total": len(items),
            "poll_seconds": 15,
        }

    @router.get("/carrier-handoff/mobile")
    async def mobile_carrier_handoff_page(
        bucket: str = Query(pattern="^(received|waiting)$"),
        page: int = Query(default=1, ge=1, le=1024),
        page_size: int = Query(default=8, ge=8, le=8),
        query: str = Query(default="", max_length=180),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        from mobile_carrier_handoff import queue_page
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.carrier.handoff", responsibility="carrier_handoff")
        actor = effective_operation_actor(user, context)
        return await queue_page(db, context["merchant_id"], {"id": actor["id"], "name": actor["name"]},
            bucket=bucket, page=page, query=query)

    @router.get("/carrier-handoff/mobile/counts")
    async def mobile_carrier_handoff_counts(user: dict = Depends(current_user)) -> dict[str, Any]:
        from mobile_carrier_handoff import queue_page
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.carrier.handoff", responsibility="carrier_handoff")
        actor = effective_operation_actor(user, context)
        return await queue_page(db, context["merchant_id"], {"id": actor["id"], "name": actor["name"]},
            bucket="waiting", count_only=True)

    @router.get("/carrier-handoff/mobile/sessions/{session_id}")
    async def mobile_carrier_handoff_session(
        session_id: str,
        expected_scope: str = Query(min_length=64, max_length=64),
        request_id: str | None = Query(default=None, max_length=64),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        from mobile_carrier_handoff import session_summary
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.carrier.handoff", responsibility="carrier_handoff")
        actor = effective_operation_actor(user, context)
        return await session_summary(db, context["merchant_id"], {"id": actor["id"], "name": actor["name"]},
            session_id, expected_scope, request_id)

    @router.get("/delivery-tracking")
    async def list_delivery_tracking_shipments(
        stage: str = Query(pattern="^(delivering|delivered)$"),
        limit: int = Query(default=100, ge=1, le=300),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        """Read the external-carrier delivery board from Mezan state only.

        This endpoint never calls Salla. The existing Orders V2 page sync is
        the sole process that advances carrier custody to these stages.
        Store-courier orders intentionally remain on their separate flow.
        """
        context = await _actor_context(db, user)
        _require_permission(context, "fulfillment.ready.read")
        normalized_stage = _text(stage).casefold()
        workflows = await db[WORKFLOWS].find(
            {
                "user_id": context["merchant_id"],
                "stage": normalized_stage,
                "carrier_label_type": {"$ne": "store_courier"},
            },
            {"_id": 0},
        ).sort(
            (
                "delivered_at"
                if normalized_stage == "delivered"
                else "delivering_at"
            ),
            -1,
        ).limit(limit).to_list(limit)
        items = await _order_views(
            repository, user_id=context["merchant_id"], workflows=workflows, limit=limit,
        )
        return {
            "stage": normalized_stage,
            "items": items,
            "total": len(items),
            "flow": "external_carrier",
            "sync_source": "mezan_orders_page_status_sync",
            "poll_seconds": 15,
        }

    @router.post("/carrier-handoff/scan")
    async def scan_carrier_handoff_shipment(
        payload: CarrierHandoffScanRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.carrier.handoff",
            responsibility="carrier_handoff",
        )
        actor = effective_operation_actor(user, context)
        receipt_context = None
        if any(value is not None for value in (payload.request_id, payload.session_id, payload.expected_scope)):
            from mobile_carrier_handoff import check_scope, checked_uuid
            receipt_context = {
                "request_id": checked_uuid(payload.request_id, "request_id"),
                "session_id": checked_uuid(payload.session_id, "session_id"),
                "session_scope": check_scope(context["merchant_id"], actor["id"], payload.expected_scope),
            }
        try:
            async def receive(scoped):
                # The owner fence may have waited behind a permission change.
                # Reauthorize the original login, never its borrowed merchant
                # principal, immediately before the canonical custody writer.
                current_actor = await db["users"].find_one({"id": actor["id"]}, {"_id": 0})
                if (not current_actor or current_actor.get("disabled") is True
                        or current_actor.get("is_active") is False or current_actor.get("deleted_at")):
                    raise HTTPException(403, detail={"code": "carrier_handoff_actor_changed"})
                if user.get("_session_client") == "amasi_mobile":
                    from mobile_app_request_context import mobile_app_request_user
                    current_actor = await mobile_app_request_user(db,
                        {**current_actor, "_session_client": "amasi_mobile"},
                        path="/api/fulfillment-v2/carrier-handoff/scan", method="POST")
                fresh = await _actor_context(db, current_actor)
                _require_permission(fresh, "fulfillment.carrier.handoff", responsibility="carrier_handoff")
                fresh_actor = effective_operation_actor(current_actor, fresh)
                if fresh["merchant_id"] != context["merchant_id"] or fresh_actor["id"] != actor["id"]:
                    raise HTTPException(403, detail={"code": "carrier_handoff_actor_changed"})
                return await receive_carrier_shipment(
                    scoped, user_id=context["merchant_id"], scanned_barcode=payload.barcode,
                    actor_id=actor["id"], actor_name=fresh_actor["name"],
                    receipt_context=receipt_context, require_current_status=True,
                )
            return await operational_owner(db, context["merchant_id"], receive)
        except CarrierHandoffError as exc:
            raise _carrier_handoff_http_error(exc) from exc

    @router.post("/ready-to-ship/claim")
    async def claim_ready_batch(
        payload: ClaimReadyBatchRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.batch.claim",
            responsibility="instant_ready",
        )
        await ensure_fulfillment_indexes(db)
        order_numbers = list(dict.fromkeys(
            _text(value) for value in payload.order_numbers if _text(value)
        ))
        workflows = await db[WORKFLOWS].find(
            {
                "user_id": context["merchant_id"],
                "order_number": {"$in": order_numbers},
                "stage": "ready_to_ship",
                "stock_route": {"$exists": False},
                "$or": [
                    {"claim_batch_id": {"$exists": False}},
                    {"claim_batch_id": None},
                    {"claim_batch_id": ""},
                ],
            },
            {"_id": 0},
        ).to_list(length=len(order_numbers))
        by_number = {
            _text(row.get("order_number")): row for row in workflows
        }
        if set(by_number) != set(order_numbers):
            raise HTTPException(
                status_code=409,
                detail={"code": "ready_orders_changed_refresh_required"},
            )
        inventory_by_order = {
            _text(workflow.get("order_number")): sorted({
                str(warehouse_id)
                for warehouse_id in (
                    (workflow.get("fulfillment_decision") or {}).get(
                        "warehouse_ids"
                    )
                    or []
                )
                if warehouse_id
            })
            for workflow in workflows
        }
        preparation_orders = {
            _text(workflow.get("order_number"))
            for workflow in workflows
            if _text(workflow.get("ready_to_ship_source"))
            == "preparation_receipt"
        }
        missing_inventory_orders = sorted(
            order_number
            for order_number, warehouse_ids in inventory_by_order.items()
            if not warehouse_ids and order_number not in preparation_orders
        )
        if missing_inventory_orders:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "ready_order_inventory_location_missing",
                    "order_numbers": missing_inventory_orders,
                },
            )
        unauthorized_orders = sorted(
            order_number
            for order_number, warehouse_ids in inventory_by_order.items()
            if warehouse_ids and not _warehouse_allowed(context, warehouse_ids)
        )
        if unauthorized_orders:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "ready_orders_outside_assigned_warehouses",
                    "order_numbers": unauthorized_orders,
                },
            )
        warehouse_ids = sorted({
            warehouse_id
            for inventory_ids in inventory_by_order.values()
            for warehouse_id in inventory_ids
        })
        batch_id = f"ship_{uuid.uuid4().hex}"
        now = _now()
        result = await db[WORKFLOWS].update_many(
            {
                "user_id": context["merchant_id"],
                "order_number": {"$in": order_numbers},
                "stage": "ready_to_ship",
                "stock_route": {"$exists": False},
                "$or": [
                    {"claim_batch_id": {"$exists": False}},
                    {"claim_batch_id": None},
                    {"claim_batch_id": ""},
                ],
            },
            {"$set": {
                "claim_batch_id": batch_id,
                "claimed_by": context["actor_id"],
                "claimed_by_name": _text(user.get("name") or user.get("email")),
                "claimed_at": now,
                "updated_at": now,
            }},
        )
        if result.modified_count != len(order_numbers):
            await db[WORKFLOWS].update_many(
                {
                    "user_id": context["merchant_id"],
                    "claim_batch_id": batch_id,
                },
                {"$unset": {
                    "claim_batch_id": "",
                    "claimed_by": "",
                    "claimed_by_name": "",
                    "claimed_at": "",
                }},
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "ready_orders_claim_conflict"},
            )
        batch = {
            "id": batch_id,
            "user_id": context["merchant_id"],
            "status": "claimed",
            "order_numbers": order_numbers,
            "warehouse_ids": warehouse_ids,
            "warehouse_resolution_sources": sorted({
                *(["inventory_location"] if warehouse_ids else []),
                *(["preparation_receipt"] if preparation_orders else []),
            }),
            "claimed_by": context["actor_id"],
            "claimed_by_name": _text(user.get("name") or user.get("email")),
            "claimed_at": now,
            "print_count": 0,
            "created_at": now,
            "updated_at": now,
        }
        await db[BATCHES].insert_one(batch)
        await db[EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "event_type": "shipping_batch_claimed",
            "batch_id": batch_id,
            "order_numbers": order_numbers,
            "warehouse_ids": warehouse_ids,
            "actor_id": context["actor_id"],
            "occurred_at": now,
        })
        batch.pop("_id", None)
        return {"ok": True, "batch": batch}

    @router.get("/batches")
    async def list_batches(
        limit: int = Query(default=50, ge=1, le=200),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.ready.read",
            responsibility="instant_ready",
        )
        query: dict[str, Any] = {"user_id": context["merchant_id"]}
        if not context["is_owner"]:
            query["claimed_by"] = context["actor_id"]
        rows = await db[BATCHES].find(
            query,
            {"_id": 0},
        ).sort("created_at", -1).limit(limit).to_list(limit)
        return {"items": rows, "total": len(rows)}

    @router.post("/batches/{batch_id}/print")
    async def print_batch(
        batch_id: str,
        payload: PrintBatchRequest = Body(default_factory=PrintBatchRequest),
        user: dict = Depends(current_user),
    ):
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.labels.print",
            responsibility="shipping_labeling",
        )
        query: dict[str, Any] = {
            "id": batch_id,
            "user_id": context["merchant_id"],
        }
        if not context["is_owner"]:
            query["claimed_by"] = context["actor_id"]
        batch = await db[BATCHES].find_one(query, {"_id": 0})
        if not batch:
            raise HTTPException(
                status_code=404,
                detail={"code": "shipping_batch_not_found"},
            )
        print_count = int(batch.get("print_count") or 0)
        reason = _text(payload.reprint_reason)
        reprint = print_count > 0
        if reprint:
            if not reason:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "batch_already_printed_reprint_reason_required"},
                )
            _require_permission(
                context,
                "fulfillment.labels.reprint",
                responsibility="shipping_labeling",
            )
        orders = []
        for order_number in batch.get("order_numbers") or []:
            try:
                orders.append(await get_order(
                    repository,
                    user_id=context["merchant_id"],
                    order_number=_text(order_number),
                ))
            except OrderNotFoundError:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "batch_order_not_found",
                        "order_number": order_number,
                    },
                )
        pdf_bytes = generate_shipping_batch_pdf(batch=batch, orders=orders)
        now = _now()
        event = {
            "id": uuid.uuid4().hex,
            "printed_at": now,
            "printed_by": context["actor_id"],
            "printed_by_name": _text(user.get("name") or user.get("email")),
            "reprint": reprint,
            "reprint_reason": reason or None,
        }
        guard = {**query, "print_count": print_count}
        if print_count == 0:
            guard["$or"] = [
                {"print_count": 0},
                {"print_count": {"$exists": False}},
            ]
            guard.pop("print_count", None)
        result = await db[BATCHES].update_one(
            guard,
            {
                "$set": {
                    "status": "printed",
                    "last_printed_at": now,
                    "last_printed_by": context["actor_id"],
                    "updated_at": now,
                },
                "$inc": {"print_count": 1},
                "$push": {"prints": event},
            },
        )
        if not result.modified_count:
            raise HTTPException(
                status_code=409,
                detail={"code": "batch_print_conflict_refresh_required"},
            )
        await db[EVENTS].insert_one({
            "id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "event_type": (
                "shipping_batch_reprinted"
                if reprint
                else "shipping_batch_printed"
            ),
            "batch_id": batch_id,
            "order_numbers": batch.get("order_numbers") or [],
            "reprint_reason": reason or None,
            "actor_id": context["actor_id"],
            "occurred_at": now,
        })
        filename = f"mezan_shipping_batch_{batch_id}.pdf"
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Mezan-Batch-Id": batch_id,
                "X-Mezan-Reprint": "true" if reprint else "false",
            },
        )

    @router.post("/batches/{batch_id}/pack")
    async def confirm_batch_packed(
        batch_id: str,
        payload: BatchActionRequest = Body(default_factory=BatchActionRequest),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.pack.confirm",
            responsibility="packing",
        )
        query: dict[str, Any] = {
            "id": batch_id,
            "user_id": context["merchant_id"],
            "print_count": {"$gt": 0},
        }
        if not context["is_owner"]:
            query["claimed_by"] = context["actor_id"]
        async def pack(scoped):
            batch = await scoped[BATCHES].find_one(query)
            if not batch or batch.get("status") in {"handed_off", "inventory_consuming"}:
                raise HTTPException(409, detail={"code": "batch_must_be_printed_before_packing"})
            await _consume_batch_components(scoped, user_id=context["merchant_id"], batch=batch, actor_id=context["actor_id"])
            now = _now()
            await scoped[BATCHES].update_one(query, {"$set": {
                "status": "packed", "packed_at": now, "packed_by": context["actor_id"],
                "packing_note": _text(payload.note) or None, "updated_at": now,
            }})
            return {"ok": True, "batch_id": batch_id, "status": "packed"}
        return await operational_owner(db, context["merchant_id"], pack)

    @router.post("/batches/{batch_id}/handoff")
    async def confirm_carrier_handoff(
        batch_id: str,
        payload: BatchActionRequest = Body(default_factory=BatchActionRequest),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(
            context,
            "fulfillment.carrier.handoff",
            responsibility="carrier_handoff",
        )
        query: dict[str, Any] = {
            "id": batch_id,
            "user_id": context["merchant_id"],
            "status": "packed",
        }
        if not context["is_owner"]:
            query["claimed_by"] = context["actor_id"]
        async def handoff(scoped):
            batch = await scoped[BATCHES].find_one(query)
            if not batch:
                raise HTTPException(409, detail={"code": "batch_must_be_packed_before_handoff"})
            # Revalidate cancellation and execution even when packing already
            # consumed the material. All local finalization rolls back together.
            await _consume_batch_components(scoped, user_id=context["merchant_id"], batch=batch, actor_id=context["actor_id"])
            consumed_reservations = await _consume_order_inventory_reservations(
                scoped, user_id=context["merchant_id"],
                order_numbers=list(batch.get("order_numbers") or []),
                actor_id=context["actor_id"], batch_id=batch_id,
            )
            now = _now()
            await scoped[BATCHES].update_one(query, {"$set": {
                "status": "handed_off", "handed_off_at": now,
                "handed_off_by": context["actor_id"], "handoff_note": _text(payload.note) or None,
                "inventory_reservations_consumed": consumed_reservations, "updated_at": now,
            }})
            await scoped[WORKFLOWS].update_many({
                "user_id": context["merchant_id"], "claim_batch_id": batch_id, "stage": "ready_to_ship",
            }, {"$set": {"stage": "completed", "completed_at": now, "carrier_handoff_at": now, "updated_at": now}})
            return {"ok": True, "batch_id": batch_id, "status": "handed_off"}
        return await operational_owner(db, context["merchant_id"], handoff)

    return router


__all__ = [
    "build_order_fulfillment_decision",
    "ensure_fulfillment_indexes",
    "INVENTORY_RESERVATIONS",
    "make_fulfillment_v2_router",
]
