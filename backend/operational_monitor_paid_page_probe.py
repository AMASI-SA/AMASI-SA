"""Disabled, owner-only check of one authenticated order detail and saved receipts.

No routes, queue, write, fallback from the transaction probe, or report hooks.
A staged source audit supplies an identity only. Payment is always read again.
"""
from datetime import datetime, timezone
import json
import os

from operational_monitor_native_paid_probe import (
    FINANCIAL_SOURCE_FIELDS, _financial_source_vector, _verified_binding,
)
from operational_monitor_native_salla_gaps import CANONICAL, _id, _source_order, _variants
from operational_monitor_paid_page import classify_paid_page
from operational_monitor_snapshot_publisher import HEX

FLAG = "MEZAN_MONITOR_PAID_ORDER_DETAIL_READ_ENABLED"
BANK_FLAG = "MEZAN_MONITOR_PROVIDER_BANK_EVIDENCE_READ_ENABLED"
LOCAL_FIELDS = {
    field: 1 for field in ("_id", "user_id", "order_id", "order_number", "salla_order_id",
        "order_status", "order_status_slug", "last_salla_direct_status_source_updated_at",
        "g47_salla_snapshot.requires_authoritative_refresh", "g47_salla_snapshot.cancelled",
        "g47_salla_snapshot.component_pending", "g47_salla_snapshot.source_updated_at")
}
LOCAL_FIELDS.update({CANONICAL + "." + field: 1 for field in FINANCIAL_SOURCE_FIELDS})


async def _saved_gap(db, owner, generation, oid, number):
    from operational_monitor_native_salla_audit_read import COLLECTION, PROJECTION, _verified
    if not isinstance(generation, str) or not HEX.fullmatch(generation):
        raise ValueError("invalid source audit identity")
    doc = await db[COLLECTION].find_one({"_id": generation, "owner_id": owner}, PROJECTION,
                                         max_time_ms=1500)
    rows, stamp, first, last = _verified(doc, owner)
    if (doc["_id"] != generation or not any(row["source_id"] == "salla-source:" + oid
            and row["reference"] == number and row["reason_code"] == "salla_order_absent_from_mezan_source"
            for row in rows)):
        raise ValueError("no authenticated absent-order finding for this order")
    return stamp, first, last


async def _local(db, owner, oid, number):
    ids, numbers = _variants({oid}), _variants({number})
    query = {"user_id": owner, "$or": [
        {CANONICAL + ".id": {"$in": ids}}, {"salla_order_id": {"$in": ids}},
        {"order_number": {"$in": numbers}}, {CANONICAL + ".reference_id": {"$in": numbers}},
        {"order_id": {"$in": ids}}, {CANONICAL + ".order_number": {"$in": numbers}},
    ]}
    rows = await db["unified_orders"].find(query, LOCAL_FIELDS, max_time_ms=1500).limit(2).to_list(2)
    return rows, json.dumps(rows, sort_keys=True, allow_nan=False, default=str)


async def read_one_paid_page(db, *, owner_id, bound_owner_id, authorize_owner, order_id,
                             order_number, audit_generation=None):
    if os.environ.get(FLAG) != "1":
        return {"enabled": False, "source_reads_performed": False, "financial_posting_performed": False}
    oid, number = _id(order_id), _id(order_number)
    if (not isinstance(owner_id, str) or not owner_id.strip() or bound_owner_id != owner_id
            or not oid or not number or not callable(authorize_owner) or await authorize_owner() != owner_id):
        raise ValueError("paid page scope or permission invalid")
    from salla_integration.service import _PAUSED_COLLECTION_READS, call_salla
    path = "/orders/" + oid
    if "/orders" in _PAUSED_COLLECTION_READS or path in _PAUSED_COLLECTION_READS:
        return {"enabled": True, "source_reads_performed": False, "financial_posting_performed": False,
                "status": "source_unavailable", "coverage": "unavailable", "count": None,
                "observed_count": None, "findings": [], "reason_code": "salla_order_detail_paused"}
    from operational_financial_position_state import read_financial_position_state, require_current_snapshot

    merchant = await _verified_binding(db, owner_id)
    if audit_generation is not None:
        audit = await _saved_gap(db, owner_id, audit_generation, oid, number)

    async def read_detail():
        response = await call_salla(db, owner_id, "GET", path)
        if not isinstance(response, dict) or response.get("success") is not True:
            raise ValueError("Salla detail unavailable")
        raw = response.get("data")
        identity = _source_order(raw)
        if (identity["order_id"] != oid or identity["order_number"] != number
                or any(_id(raw[k]) != merchant[0] for k in ("store_id", "merchant_id") if k in raw)):
            raise ValueError("Salla detail binding changed")
        return raw, _financial_source_vector(raw)

    raw, vector = await read_detail()
    documents, local_vector = await _local(db, owner_id, oid, number)
    snapshot = await read_financial_position_state(db, owner_id)
    result = classify_paid_page(
        owner_id=owner_id, order_id=oid, order_number=number, native_order=raw,
        local_orders=documents, recorded_state=snapshot, observed_at=datetime.now(timezone.utc).isoformat(),
        owner_source_verified=True, finance_snapshot_verified=True,
    )
    await require_current_snapshot(db, owner_id, snapshot)
    check_bank = (os.environ.get(BANK_FLAG) == "1" and result.get("recorded_principal_matched") is True
                  and bool(result.get("saved_provider_allocation")))
    if check_bank:
        from operational_monitor_paid_page_bank import bank_evidence, _review
        cache = {}
        verdict, tokens = await bank_evidence(db, owner_id, snapshot, oid, cache)
    if (await read_detail())[1] != vector or (await _local(db, owner_id, oid, number))[1] != local_vector:
        raise ValueError("paid order detail changed during comparison")
    if audit_generation is not None and await _saved_gap(db, owner_id, audit_generation, oid, number) != audit:
        raise ValueError("source audit changed during comparison")
    if await authorize_owner() != owner_id or await _verified_binding(db, owner_id) != merchant:
        raise ValueError("paid order owner or merchant changed")
    if check_bank:
        if tokens is not None:
            if os.environ.get(BANK_FLAG) != "1" or (await bank_evidence(db, owner_id, snapshot, oid, cache))[1] != tokens:
                verdict = _review("statement_evidence_changed")
        result["bank_evidence"] = verdict
        result["saved_provider_allocation"]["bank_statement_verified"] = verdict["status"] == "matched"
    await require_current_snapshot(db, owner_id, snapshot)
    return {**result, "enabled": True, "source_reads_performed": True,
            "origin": "authenticated_paid_order_detail", "merchant_binding_verified": True,
            "saved_absence_rechecked": audit_generation is not None}
