"""Acquire one paid NEW Salla order's complete native transaction evidence.

Internal to the authenticated payment-inbox worker; no HTTP endpoint or
financial write. The durable signed-event claim is re-read, the exact owner
and merchant binding are checked, and the canonical order is pinned across
the bounded authenticated provider read. Never consult global refresh health
or substitute a capture date from an order timestamp. Its result is transient,
not a permission to post: the atomic writer must recheck claim, owner,
source and fee authority in its commit transaction.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json

from operational_payment_direct_provider import InitialCaptureHold, _cash, _instant as utc_stamp
from operational_payment_evidence import _instant as source_stamp, normalize_payment
from operational_payment_prospective_capture_plan import require, plan_prospective_full_capture, confirmed_principal
from operational_provider_capture_batches import PENDING_FIELD, build_batch
from operational_provider_transaction_evidence import native_transaction_evidence, VERSION
from salla_binding_authority import BINDING_FIELDS, select_merchant_binding
from salla_payment_collection import provider_order_page_current

INBOX = "salla_payment_update_inbox"
ORDER_FIELDS = {
    "_id": 1, "user_id": 1, "order_number": 1, "order_id": 1, "salla_order_id": 1,
    "raw_by_source.salla_direct": 1, "g47_salla_snapshot": 1,
    "order_status_slug": 1, "last_salla_direct_status_source_updated_at": 1,
    PENDING_FIELD: 1,
}
CLAIM_FIELDS = {
    "_id": 1, "user_id": 1, "merchant_id": 1, "order_number": 1,
    "state": 1, "claim": 1, "lease_until": 1, "created_at": 1, "event": 1,
}


def _db_stamp(value):
    # Motor stores datetimes in UTC; naive DB datetimes are UTC, unlike a
    # provider's native payment clock which must include its original zone.
    require(isinstance(value, datetime), "prospective_claim_clock_invalid")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _identity(value):
    require(isinstance(value, str) and 0 < len(value) <= 32
            and value.isascii() and value.isdecimal(),
            "prospective_event_identity_invalid")
    return value


def _variants(value):
    numeric = int(value)
    return [value, numeric] if str(numeric) == value and numeric <= 2**63 - 1 else [value]


def _stamp_now(clock):
    value = clock()
    require(isinstance(value, datetime) and value.utcoffset() is not None,
            "prospective_observation_clock_invalid")
    return value.astimezone(timezone.utc)


def event_scope(item, *, cutoff, at):
    """Verify the persisted signed-event identity and activation period, independent of its lease."""
    require(type(item) is dict, "prospective_claim_invalid")
    event = item.get("event")
    require(type(event) is dict and set(event) == {"event", "merchant", "data"}
            and event["event"] in {"order.created", "order.payment.updated", "order.updated"}
            and type(event["data"]) is dict,
            "prospective_event_invalid")
    raw = event["data"]
    owner = item.get("user_id")
    require(type(owner) is str and 0 < len(owner) <= 200,
            "prospective_claim_invalid")
    merchant = _identity(item.get("merchant_id"))
    number = _identity(item.get("order_number"))
    oid = _identity(str(raw.get("id") or ""))
    require(event["merchant"] == merchant
            and str(raw.get("reference_id") or raw.get("order_number") or "") == number
            and all(str(raw[k]) == number for k in ("reference_id", "order_number")
                    if raw.get(k) is not None),
            "prospective_event_identity_invalid")
    key = sha256(json.dumps(event, sort_keys=True, default=str).encode()).hexdigest()
    require(item.get("_id") == key, "prospective_event_digest_invalid")
    require(utc_stamp(cutoff) <= _db_stamp(item.get("created_at")) <= at,
            "prospective_event_outside_live_claim")
    return {"owner": owner, "merchant": merchant, "order_id": oid,
            "order_number": number, "event_ref": key}


def claim_scope(item, *, cutoff, at):
    """Require the ordinary worker's actual pending and unexpired claim."""
    scope = event_scope(item, cutoff=cutoff, at=at)
    require(item.get("state") == "pending" and type(item.get("claim")) is str
            and 0 < len(item["claim"]) <= 128, "prospective_claim_invalid")
    require(at < _db_stamp(item.get("lease_until")), "prospective_event_outside_live_claim")
    return {**scope, "claim": item["claim"]}


async def _one(db, collection, query, projection, code, *, session=None):
    kwargs = {"session": session} if session is not None else {}
    rows = await db[collection].find(query, projection, max_time_ms=1500,
                                      **kwargs).limit(2).to_list(2)
    require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict, code)
    return rows[0]


async def read_claim(db, item, *, cutoff, at, session=None):
    scope = claim_scope(item, cutoff=cutoff, at=at)
    kwargs = {"session": session} if session is not None else {}
    saved = await db[INBOX].find_one({
        "_id": scope["event_ref"], "user_id": scope["owner"],
        "merchant_id": scope["merchant"], "order_number": scope["order_number"],
        "state": "pending", "claim": scope["claim"],
    }, CLAIM_FIELDS, max_time_ms=1500, **kwargs)
    require(type(saved) is dict and claim_scope(saved, cutoff=cutoff, at=at) == scope
            and saved["event"] == item["event"]
            and _db_stamp(saved["created_at"]) == _db_stamp(item["created_at"]),
            "prospective_claim_lost")
    return scope


async def read_binding(db, scope, *, session=None):
    # The authenticated API chooses an integration by owner. Require a UNIQUE
    # matching owner AND merchant record; a latest-row guess is unsafe.
    fields = {"_id": 1, "user_id": 1, "store_id": 1, "status": 1}
    by_owner = await _one(db, "salla_integrations", {"user_id": scope["owner"]},
                          {**fields, "token_revision": 1}, "prospective_owner_binding_missing_or_ambiguous", session=session)
    kwargs = {"session": session} if session is not None else {}
    rows = await db["salla_integrations"].find({
        "store_id": {"$in": _variants(scope["merchant"])}
    }, BINDING_FIELDS, max_time_ms=1500, **kwargs).limit(3).to_list(3)
    by_store = await select_merchant_binding(db, rows, scope["owner"], session=session)
    require(by_store is not None, "prospective_store_binding_missing_or_ambiguous")
    require(all(by_store.get(field) == by_owner.get(field) for field in fields)
            and str(by_owner.get("store_id")) == scope["merchant"]
            and by_owner.get("_id") is not None,
            "prospective_merchant_binding_invalid")
    require(by_owner.get("status") == "connected", "prospective_merchant_not_connected")
    return by_owner


async def read_source(db, scope, *, session=None):
    # Both indexes are independently checked. A compound query alone could
    # hide another row sharing the order number or native ID.
    owner = scope["owner"]
    number, oid = scope["order_number"], scope["order_id"]
    by_number = await _one(db, "unified_orders", {
        "user_id": owner, "order_number": {"$in": _variants(number)}
    }, ORDER_FIELDS, "prospective_order_number_missing_or_ambiguous", session=session)
    by_id = await _one(db, "unified_orders", {
        "user_id": owner, "raw_by_source.salla_direct.id": {"$in": _variants(oid)}
    }, ORDER_FIELDS, "prospective_order_native_id_missing_or_ambiguous", session=session)
    require(by_number == by_id and by_number.get("_id") is not None
            and by_number.get("user_id") == owner,
            "prospective_canonical_identity_conflict")
    return by_number


def paid_basis(source, scope, *, cutoff, at, allow_native_partial=False):
    raw = (source.get("raw_by_source") or {}).get("salla_direct")
    water = source.get("g47_salla_snapshot") or {}
    require(type(raw) is dict and provider_order_page_current(
        source, raw, owner=scope["owner"], order_number=scope["order_number"],
        provider_order_id=scope["order_id"])
        and not source.get(PENDING_FIELD)
        and type(water.get("revision")) is int and water["revision"] > 0
        and not water.get("cancelled") and not water.get("requires_authoritative_refresh"),
        "prospective_order_version_invalid")
    version = source_stamp(raw.get("updated_at") or raw.get("date_updated"))
    created = source_stamp(raw.get("created_at") or raw.get("date") or raw.get("order_date"))
    require(utc_stamp(cutoff) <= created <= version <= at
            and version == source_stamp(water.get("source_updated_at"))
            and (not source.get("last_salla_direct_status_source_updated_at")
                 or version >= source_stamp(source["last_salla_direct_status_source_updated_at"])),
            "prospective_order_clock_or_cutoff_invalid")
    total = (raw.get("amounts") or {}).get("total", raw.get("total"))
    require(type(total) is dict and total.get("currency") == "SAR",
            "prospective_currency_unsupported")
    normalized, issues = normalize_payment(raw, "SAR", total, created.isoformat(), at.isoformat())
    require(type(normalized) is dict
            and all(row.get("code") == "provider_capture_evidence_incomplete" for row in issues)
            and not raw.get("is_pending_payment")
            and not normalized.get("refunds") and not normalized.get("split"),
            "prospective_payment_basis_unverified")
    confirmed_principal(raw, normalized, allow_native_partial=allow_native_partial)
    return normalized, created


def expected_signed_capture(item, created, *, at):
    """A complete dated signed capture is corroboration, never a shortcut.

    An incomplete signed order-created notice may legitimately precede payment.
    Current independent native proof must still identify the same new order.
    A complete but conflicting signed capture must not be silently discarded.
    """
    raw = item["event"]["data"]
    created_raw = raw.get("created_at") or raw.get("date") or raw.get("order_date")
    if created_raw is not None:
        require(source_stamp(created_raw) == created, "prospective_signed_order_clock_conflict")
    total = (raw.get("amounts") or {}).get("total", raw.get("total"))
    if not isinstance(total, dict) or total.get("currency") != "SAR":
        return None
    normalized, issues = normalize_payment(raw, "SAR", total, created.isoformat(), at.isoformat())
    if issues or not isinstance(normalized, dict) or not normalized.get("captures"):
        return None
    return {**normalized, "order_created_at": created.isoformat()}


async def read_native_payment_rows(db, scope):
    from salla_integration.courier_delivery_sync import _complete_pages
    try:
        return await _complete_pages(db, scope["owner"], "/transactions",
                                     {"order_id": scope["order_id"]}, max_pages=3)
    except Exception as exc:
        from salla_integration.service import SallaError
        if not isinstance(exc, SallaError):
            raise
        # Do not persist provider response bodies, credentials, or URLs.
        reason = {401: "prospective_native_authentication_required",
                  403: "prospective_native_read_forbidden",
                  429: "prospective_native_rate_limited"}.get(
                      exc.status_code, "prospective_native_read_unavailable")
        raise InitialCaptureHold(reason) from None


async def acquire_claimed_capture(db, item, *, cutoff, clock=None, allow_native_partial=False,
                                  completed_recovery=False):
    """Transient exact proof; zero scans, no aggregate/financial writes.

    Uses the authenticated Salla transport (which retains its existing token
    refresh behavior). Only the single order's complete /transactions read
    is requested, at most three pages, within the existing worker budget.
    """
    clock = clock or (lambda: datetime.now(timezone.utc))
    claim_reader = read_claim
    if completed_recovery:
        from operational_completed_payment_recovery import read_completed_claim
        claim_reader = read_completed_claim
    try:
        async with asyncio.timeout(22):
            at = _stamp_now(clock)
            scope = await claim_reader(db, item, cutoff=cutoff, at=at)
            binding = await read_binding(db, scope)
            source = await read_source(db, scope)
            basis, created = paid_basis(source, scope, cutoff=cutoff, at=at,
                                        allow_native_partial=allow_native_partial)
            # Lazy import keeps default-off/unrelated ingestion unchanged.
            rows = await read_native_payment_rows(db, scope)
            require(type(rows) is list and len(rows) == 1,
                    "prospective_native_single_capture_required")
            ev = native_transaction_evidence(rows[0], scope["order_id"])
            require(type(ev) is dict and ev.get("schema") == VERSION
                    and ev.get("provider_order_id") == scope["order_id"]
                    and not ev.get("unbound_order") and ev.get("status") in {"paid", "captured"}
                    and ev.get("provider") == basis["provider"] and ev.get("currency") == "SAR"
                    and _cash(ev.get("amount")) == _cash(basis["paid_observation"]["amount"])
                    and ev.get("paid_at"),
                    "prospective_native_capture_unverified")
            observed = _stamp_now(clock)
            require(created <= utc_stamp(ev["paid_at"]) <= observed,
                    "prospective_native_capture_clock_invalid")
            fingerprint = sha256(json.dumps(ev, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            batch = build_batch([{"transaction_id": ev["transaction_id"],
                                  "fingerprint": "prospective:" + fingerprint,
                                  "native_transaction_evidence": ev}],
                                owner=scope["owner"], order_number=scope["order_number"],
                                provider_order_id=scope["order_id"])
            # Created by THIS completed provider read, never from a cached DB
            # row's last_seen_at, the queue creation time, or the order date.
            batch["last_seen_at"] = observed.isoformat()
            scope_after = await claim_reader(db, item, cutoff=cutoff, at=_stamp_now(clock))
            require(scope_after == scope and await read_binding(db, scope) == binding
                    and await read_source(db, scope) == source,
                    "prospective_source_changed_during_acquisition")
            stamp = _stamp_now(clock)
            # Also compare full signed evidence where the notification contains
            # it; the actual native candidate revalidates its amount and clock.
            expected = expected_signed_capture(item, created, at=stamp)
            return {"scope": scope, "binding": binding, "source": deepcopy(source),
                    "transaction_batch": batch, "expected_capture": expected,
                    "cutoff": cutoff, "as_of": stamp.isoformat(),
                    "allow_native_partial": allow_native_partial is True}
    except InitialCaptureHold:
        raise
    except TimeoutError:
        raise InitialCaptureHold("prospective_acquisition_timeout") from None
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, OverflowError):
        raise InitialCaptureHold("prospective_acquisition_evidence_invalid") from None


async def preview_acquired_capture(db, item, proof, state, *, clock=None):
    """No-write end-to-end adapter; caller-supplied state is a preview only.

    The future atomic writer must independently re-read the same source/fee
    data within its transaction. Do not persist the returned candidate here.
    """
    clock = clock or (lambda: datetime.now(timezone.utc))
    at = _stamp_now(clock)
    scope = await read_claim(db, item, cutoff=proof["cutoff"], at=at)
    require(scope == proof["scope"] and await read_binding(db, scope) == proof["binding"]
            and await read_source(db, scope) == proof["source"],
            "prospective_source_changed_before_plan")
    fee_docs = await db["mz2_provider_fee_policies_v2"].find(
        {"user_id": scope["owner"]}, {"_id": 0, "user_id": 1, "policies": 1},
        max_time_ms=1500).limit(17).to_list(17)
    return plan_prospective_full_capture(state, owner=scope["owner"],
        order_id=scope["order_id"], order_number=scope["order_number"],
        source=proof["source"], transaction_batch=proof["transaction_batch"],
        expected_capture=proof["expected_capture"], fee_documents=fee_docs,
        cutoff=proof["cutoff"], as_of=at.isoformat(),
        allow_native_partial=proof.get("allow_native_partial") is True)
