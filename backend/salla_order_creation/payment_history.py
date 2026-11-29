"""Payment codes observed in owned native orders and explicitly confirmed active.

History proves prior use, not current provider enablement. An authenticated
owner may confirm a fixed subset for the current store. New history never
expands that approval. No order, amount, paid state, bank detail or URL escapes
this module; no Salla request or financial mutation is performed here.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from uuid import uuid4

from .capabilities import scope_claims

METHODS = frozenset({"credit_card", "mada", "bank", "cod"})
SOURCE = "owner_confirmed_salla_order_history"
SAMPLE_LIMIT = 500
HISTORY_READ_TIMEOUT_SECONDS = 5
APPROVAL_FIELD = "assisted_payment_history_approval"


class PaymentHistoryDenied(ValueError):
    pass


def _store(record, owner):
    if (not owner or not isinstance(record, dict) or record.get("user_id") != owner
            or record.get("status") != "connected"
            or not ({"orders.read", "orders.read_write"} & scope_claims(record.get("scope")))):
        raise PaymentHistoryDenied("owned_salla_connection_required")
    value = record.get("store_id")
    if type(value) not in (str, int) or not str(value).isdigit() or not 0 < int(value) < 2**63:
        raise PaymentHistoryDenied("salla_store_identity_required")
    return str(int(value))


def _method(value):
    if type(value) is str:
        value = value.strip().lower()
        return value if value in METHODS else None
    if isinstance(value, dict):
        codes = {value[key].strip().lower() for key in ("code", "slug")
                 if type(value.get(key)) is str and value[key].strip().lower() in METHODS}
        return next(iter(codes)) if len(codes) == 1 else None
    return None


def _native_methods(raw):
    if not isinstance(raw, dict) or type(raw.get("id")) is not int or not 0 < raw["id"] < 2**63:
        return set()
    payment = raw.get("payment") if isinstance(raw.get("payment"), dict) else {}
    codes = {_method(raw.get("payment_method")), _method(payment.get("method"))}
    parts = raw.get("payment_methods")
    if isinstance(parts, list) and len(parts) <= 20:
        codes.update(_method(part.get("payment_method")) for part in parts if isinstance(part, dict))
    codes.discard(None)
    return codes


async def _snapshot(db, owner):
    from salla_integration.service import get_integration

    try:
        async with asyncio.timeout(HISTORY_READ_TIMEOUT_SECONDS):
            integration = await get_integration(db, owner)
            store = _store(integration, owner)
            rows = await db.unified_orders.find(
                {"user_id": owner, "raw_by_source.salla_direct": {"$type": "object"}},
                {"_id": 0, "raw_by_source.salla_direct.id": 1,
                 "raw_by_source.salla_direct.payment_method": 1,
                 "raw_by_source.salla_direct.payment.method": 1,
                 "raw_by_source.salla_direct.payment_methods.payment_method": 1},
            ).sort("order_date", -1).limit(SAMPLE_LIMIT + 1).to_list(SAMPLE_LIMIT + 1)
    except PaymentHistoryDenied:
        raise
    except Exception:
        raise PaymentHistoryDenied("payment_history_unavailable") from None
    counts = {}
    for row in rows[:SAMPLE_LIMIT]:
        raw = (row.get("raw_by_source") or {}).get("salla_direct")
        for method in _native_methods(raw):
            counts[method] = counts.get(method, 0) + 1
    candidates = [{"method": method, "orders_seen": counts[method]} for method in sorted(counts)]
    identity = {"owner": owner, "store": store, "methods": candidates,
                "sampled_orders": min(len(rows), SAMPLE_LIMIT), "truncated": len(rows) > SAMPLE_LIMIT}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    approved = read_approved_payment_history(integration, owner)
    return integration, {
        "source": "salla_order_history", "read_only": True, "can_create_order": False,
        "currently_active_verified_by_salla": False, "complete_catalog": False,
        "method_candidates": candidates, "sampled_orders": identity["sampled_orders"],
        "sample_limit": SAMPLE_LIMIT, "sample_truncated": identity["truncated"],
        "history_digest": digest,
        "approved_methods": approved["eligible_create_order_method_candidates"] if approved else [],
    }


async def payment_history_preview(db, owner):
    return (await _snapshot(db, owner))[1]


def read_approved_payment_history(integration, owner):
    try:
        store = _store(integration, owner)
    except PaymentHistoryDenied:
        return None
    approval = integration.get(APPROVAL_FIELD)
    if not isinstance(approval, dict):
        return None
    methods = approval.get("methods")
    if (type(approval.get("version")) is not int or approval["version"] != 1
            or approval.get("source") != SOURCE or approval.get("approved_by") != owner
            or approval.get("store_id") != store or approval.get("confirmed_active") is not True
            or not isinstance(approval.get("approved_at"), datetime)
            or type(approval.get("approval_id")) is not str
            or re.fullmatch(r"[a-f0-9]{32}", approval["approval_id"]) is None
            or type(approval.get("history_digest")) is not str
            or re.fullmatch(r"[a-f0-9]{64}", approval["history_digest"]) is None
            or type(methods) is not list or not 1 <= len(methods) <= len(METHODS)
            or not all(type(method) is str and method in METHODS for method in methods)
            or methods != sorted(set(methods))):
        return None
    return {"source": SOURCE, "owner_confirmed_active": True,
            "owner_approval_id": approval["approval_id"],
            "eligible_create_order_method_candidates": list(methods),
            "additional_store_gateway_methods_not_in_create_order_enum": [],
            "currently_active_verified_by_salla": False,
            "verified_carrier_eligibility": False, "can_create_order": False}


async def approve_payment_history(db, owner, *, methods, history_digest, confirm_active):
    if (confirm_active is not True or type(confirm_active) is not bool
            or type(methods) is not list or not 1 <= len(methods) <= len(METHODS)
            or not all(type(method) is str and method in METHODS for method in methods)
            or len(set(methods)) != len(methods)):
        raise PaymentHistoryDenied("explicit_active_method_confirmation_required")
    integration, snapshot = await _snapshot(db, owner)
    observed = {row["method"] for row in snapshot["method_candidates"]}
    if (type(history_digest) is not str or history_digest != snapshot["history_digest"]
            or not set(methods).issubset(observed)):
        raise PaymentHistoryDenied("payment_history_preview_changed")
    approval = {"version": 1, "source": SOURCE, "approved_by": owner,
                "store_id": _store(integration, owner), "confirmed_active": True,
                "methods": sorted(methods), "history_digest": history_digest,
                "approval_id": uuid4().hex, "approved_at": datetime.now(timezone.utc)}
    try:
        result = await db.salla_integrations.update_one(
            {"user_id": owner, "store_id": integration["store_id"], "status": "connected"},
            {"$set": {APPROVAL_FIELD: approval}},
        )
    except Exception:
        raise PaymentHistoryDenied("payment_history_approval_unavailable") from None
    if result.matched_count != 1:
        raise PaymentHistoryDenied("salla_connection_changed")
    return {"source": SOURCE, "configuration_only": True, "can_create_order": False,
            "approved_methods": approval["methods"]}


async def revoke_payment_history(db, owner):
    try:
        result = await db.salla_integrations.update_one({"user_id": owner}, {"$unset": {APPROVAL_FIELD: ""}})
    except Exception:
        raise PaymentHistoryDenied("payment_history_approval_unavailable") from None
    return {"revoked": result.matched_count == 1, "configuration_only": True, "can_create_order": False}


async def require_current_history_approval(db, owner, facts):
    from salla_integration.service import get_integration

    try:
        async with asyncio.timeout(HISTORY_READ_TIMEOUT_SECONDS):
            integration = await get_integration(db, owner)
    except Exception:
        raise PaymentHistoryDenied("payment_history_approval_unavailable") from None
    current = read_approved_payment_history(integration, owner)
    if (current is None or not isinstance(facts, dict)
            or any(type(facts.get(key)) is not type(value) or facts[key] != value
                   for key, value in current.items())):
        raise PaymentHistoryDenied("current_owner_payment_approval_required")
    return current
