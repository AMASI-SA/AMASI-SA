"""Opt-in, one-order Salla paid-proof reader for independent monitoring.

This module makes only authenticated Salla GETs and a verified OWNER financial
snapshot read. It is NOT a router, scheduler, payment worker, invoice producer
or posting path, and does not publish a monitor header.

Even after complete native transaction retrieval it NEVER attests existing
posting-writer eligibility or completeness of all alternative financial
effects; the result therefore stays review/unknown unless an exact matching
committed capture+provider claim is already present. Missing committed money
is not promoted to not_posted here.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os

from operational_monitor_verified_paid_effects import classify_verified_native_capture
from operational_monitor_native_salla_gaps import _id, _variants

FLAG = "MEZAN_MONITOR_NATIVE_PAID_EFFECT_READ_ENABLED"


def enabled():
    return os.environ.get(FLAG) == "1"


FINANCIAL_SOURCE_FIELDS = (
    "id", "reference_id", "order_number", "created_at", "date",
    "order_date", "updated_at", "date_updated", "amounts", "total",
    "status", "currency", "payment", "payment_methods", "payment_actions",
    "is_pending_payment", "payment_status", "payment_collection_status",
)


def _financial_source_vector(raw):
    if not isinstance(raw, dict):
        raise ValueError("native paid monitor order financial source invalid")
    return {key: raw.get(key) for key in FINANCIAL_SOURCE_FIELDS if key in raw}


async def _verified_binding(db, owner):
    """Re-use Mezan's canonical unique connected Salla binding decision."""
    from salla_binding_authority import BINDING_FIELDS, select_merchant_binding

    collection = db["salla_integrations"]
    owned = await collection.find(
        {"user_id": owner}, BINDING_FIELDS, max_time_ms=1500,
    ).limit(2).to_list(2)
    if len(owned) != 1 or owned[0].get("status") != "connected":
        raise ValueError("native paid monitor unique owner merchant missing")
    source = owned[0]
    merchant_id = _id(source.get("store_id"))
    if not merchant_id:
        raise ValueError("native paid monitor store identity invalid")
    candidate = await collection.find({
        "store_id": {"$in": _variants({merchant_id})}
    }, BINDING_FIELDS, max_time_ms=1500).limit(3).to_list(3)
    selected = await select_merchant_binding(db, candidate, owner)
    if not selected or selected.get("_id") != source.get("_id"):
        raise ValueError("native paid monitor merchant binding conflict")
    return merchant_id, source["_id"]


async def read_one_native_paid_effect(
        db, *, owner_id, bound_owner_id, authorize_owner,
        order_id, order_number):
    """Protected owner-only attempt; bounded and default-off.

    The caller MUST obtain bound_owner_id from its server-side owner identity
    and authorize_owner from the existing session/workspace permission context,
    never from a browser payload.
    """
    if not enabled():
        return {
            "enabled": False, "source_reads_performed": False,
            "financial_posting_performed": False,
        }
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or bound_owner_id != owner_id or not callable(authorize_owner)
            or _id(order_id) is None or _id(order_number) is None):
        raise ValueError("native paid monitor owner/order scope invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("native paid monitor owner authorization changed")

    merchant_before = await _verified_binding(db, owner_id)
    from salla_integration.service import call_salla
    from salla_integration.courier_delivery_sync import _complete_pages
    from operational_financial_position_state import (
        read_financial_position_state, require_current_snapshot,
    )

    native = await call_salla(
        db, owner_id, "GET", "/orders/" + _id(order_id),
    )
    if (not isinstance(native, dict) or native.get("success") is False
            or not isinstance(native.get("data"), dict)):
        raise ValueError("native paid monitor order response invalid")
    raw = native["data"]
    if (str(raw.get("id")) != _id(order_id)
            or str(raw.get("reference_id") or raw.get("order_number")) != _id(order_number)):
        raise ValueError("native paid monitor source identity changed")

    # Existing Salla source adapter validates complete/duplicate pagination;
    # failed, missing, unauthorized or truncated pages abort this monitor.
    rows = await _complete_pages(
        db, owner_id, "/transactions", {"order_id": _id(order_id)},
        max_pages=3,
    )
    if not isinstance(rows, list) or len(rows) > 300:
        raise ValueError("native paid monitor transactions incomplete")

    # Use the established owner/hash/paged snapshot validation. Do not touch
    # the ordinary /reports path, refresh the ledger, or create a new journal.
    snapshot = await read_financial_position_state(db, owner_id)
    now = datetime.now(timezone.utc).isoformat()
    result = classify_verified_native_capture(
        owner_id=owner_id, order_id=_id(order_id),
        order_number=_id(order_number), native_order=raw,
        native_transactions=rows, recorded_state=snapshot,
        observed_at=now, owner_source_verified=True,
        native_transactions_complete=True,
        finance_snapshot_verified=True,
        # UNKNOWN, not inferred from absence in one saved packet:
        committed_effects_complete=False,
        alternative_paths_complete=False,
        existing_writer_eligibility_verified=False,
    )
    await require_current_snapshot(db, owner_id, snapshot)

    # Verify the SAME original Salla money/status basis after all transaction
    # and saved-finance reads. A payment/refund/update racing the scan cannot
    # be converted into an apparently certain missing journal. Ignore only
    # unrelated changing display/customer fields; never persist either body.
    latest_order = await call_salla(
        db, owner_id, "GET", "/orders/" + _id(order_id),
    )
    if (not isinstance(latest_order, dict)
            or latest_order.get("success") is False
            or not isinstance(latest_order.get("data"), dict)
            or _financial_source_vector(latest_order["data"])
                 != _financial_source_vector(raw)):
        raise ValueError("native paid monitor original source changed during evidence read")
    if await authorize_owner() != owner_id:
        raise ValueError("native paid monitor owner changed after source read")
    if await _verified_binding(db, owner_id) != merchant_before:
        raise ValueError("native paid monitor merchant changed after source read")
    return {
        **result, "enabled": True, "source_reads_performed": True,
        "origin": "independent_native_paid_capture_observation",
        "committed_effect_inventory_certified": False,
        "writer_eligibility_certified": False,
        "merchant_binding_verified": True,
    }
