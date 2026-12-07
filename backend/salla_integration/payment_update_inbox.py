"""Durable retry for verified payment-update snapshots through the source fence."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import re
import uuid
from pymongo import ReturnDocument
from salla_binding_authority import verified_merchant_owner
from .webhook_order_sync import (
    _merchant_values, _order_payload, enforce_verified_webhook_owner,
    sync_order_from_verified_webhook,
)
from .store_scope import is_attribution_pilot_store

COLLECTION = "salla_payment_update_inbox"
PROSPECTIVE_FLAG = "OPERATIONAL_PAYMENT_PROSPECTIVE_DIRECT_ENABLED"
PROSPECTIVE_MARKER = "operational_prospective_payment"
PROSPECTIVE_HOLD = "operational_prospective_hold"
log = logging.getLogger(__name__)


def _prospective_enabled():
    # Keep the existing worker's dependencies and behavior unchanged when off.
    return all(os.environ.get(flag) == "1" for flag in (
        PROSPECTIVE_FLAG, "OPERATIONAL_PAYMENT_DIRECT_POST_ENABLED",
        "OPERATIONAL_PAYMENT_EVIDENCE_CAPTURE_ENABLED",
    ))


def _claim_filter(item, claim):
    # The financial transaction may already have marked this job done, even
    # when the outer worker receives a timeout or a lost acknowledgement.
    # No normal retry or finalization may reopen that committed job.
    return {"_id": item["_id"], "user_id": item["user_id"], "claim": claim,
            "state": "pending", PROSPECTIVE_MARKER: {"$exists": False}}


async def _stage_or_post(db, item):
    status = "disabled"
    if _prospective_enabled():
        from operational_payment_prospective_capture_writer import post_claimed_full_capture
        outcome = await post_claimed_full_capture(db, item)
        if not isinstance(outcome, dict):
            raise ValueError("prospective_worker_outcome_invalid")
        status = outcome.get("status")
        if status in {"posted", "already_posted"}:
            # The writer owns the money and done receipt in one transaction.
            # Do not call the legacy evidence path for this same event.
            return "done"
        if status == "held":
            reason = outcome.get("reason")
            if (not isinstance(reason, str)
                    or re.fullmatch(r"[a-z][a-z0-9_]{0,95}", reason) is None):
                reason = "prospective_evidence_unavailable"
            await db[COLLECTION].update_one(_claim_filter(item, item["claim"]),
                {"$set": {PROSPECTIVE_HOLD: {"reason": reason}}})
            # A blocked full payment remains a durable retry, not an
            # acknowledged success. Never bypass its independent gate.
            return "pending"
        if status not in {"disabled", "not_applicable"}:
            raise ValueError("prospective_worker_outcome_invalid")
    if item["event"].get("event") == "order.updated":
        # This discovery route never enters the legacy evidence/financial path.
        return "done" if status == "not_applicable" else "pending"
    from operational_payment_salla_event_capture import stage_verified_payment_update
    return "done" if await stage_verified_payment_update(db, item) else "pending"


async def _resolve_user_id(db, merchant):
    owner = await verified_merchant_owner(db, _merchant_values(merchant))
    return enforce_verified_webhook_owner(owner)


def _changed_payment_fields(raw):
    """Keep only the signed inputs used by the first-capture verifier.

    Unrelated address/item edits, update clocks and attachments are excluded
    from the durable identity. A changed financial observation gets a new key.
    The full canonical source will be re-read before any monetary write.
    """
    money = {"amount": None, "currency": None}
    method = {"slug": None, "code": None}
    stamp = {"date": None, "timezone": None}
    shape = {"id": None, "reference_id": None, "order_number": None, "created_at": stamp,
             "date": stamp, "order_date": stamp, "is_pending_payment": None,
             "status": {"slug": None, "name": None}, "payment_method": method,
             "amounts": {"total": money}, "total": money, "refunded_amount": money,
             "payment": {"method": method, "status": None, "paid_amount": money,
                         "paid_at": stamp, "reference": None, "transaction_reference": None,
                         "refunded_amount": money, "plan_id": None},
             "payment_methods": [{"payment_method": method, "currency": None, "amount": money,
                                  "transaction_reference": None, "plan_id": None}],
             "payment_actions": {
                 "remaining_action": {"paid_amount": money, "remaining_amount": money,
                                      "has_remaining_amount": None},
                 "refund_action": {"paid_amount": money, "refund_amount": money,
                                   "refunded_transactions": []}}}

    def narrow(value, spec):
        if isinstance(value, dict):
            if not isinstance(spec, dict):
                raise ValueError("operational_updated_payment_shape_invalid")
            return {k: narrow(value[k], allowed) for k, allowed in spec.items() if k in value}
        if isinstance(value, list):
            if not isinstance(spec, list) or (value and not spec):
                raise ValueError("operational_updated_payment_shape_invalid")
            return [narrow(v, spec[0]) for v in value]
        return value

    return narrow(raw, shape)


async def enqueue_verified_payment(db, event):
    if event.get("event") not in {"order.created", "order.payment.updated", "order.updated"}:
        return None
    merchant = str(event.get("merchant") or "").strip()
    if not merchant or is_attribution_pilot_store(merchant):
        return None
    payload = _order_payload(event)
    if event["event"] == "order.updated":
        from operational_payment_prospective_capture_writer import eligible_order_update_notice
        if not eligible_order_update_notice(payload, datetime.now(timezone.utc)):
            return None
        payload = _changed_payment_fields(payload)
    owner = await _resolve_user_id(db, merchant)
    number = payload.get("reference_id") or payload.get("order_number")
    if (not owner or not number or not payload.get("id")
            or any(str(payload[k]) != str(number) for k in ("reference_id", "order_number")
                   if payload.get(k) is not None)):
        return None
    # Only the verified order payload needed for replay, no headers or secrets.
    safe_event = {"event": event["event"], "merchant": merchant, "data": deepcopy(payload)}
    key = hashlib.sha256(json.dumps(safe_event, sort_keys=True, default=str).encode()).hexdigest()
    now = datetime.now(timezone.utc)
    await db[COLLECTION].update_one({"_id": key}, {"$setOnInsert": {
        "user_id": owner, "merchant_id": merchant, "order_number": str(number),
        "event": safe_event, "state": "pending", "attempts": 0,
        "next_attempt_at": now, "created_at": now, "lease_until": now,
    }}, upsert=True)
    return key


async def _apply(db, item):
    if await _resolve_user_id(db, item["merchant_id"]) != item["user_id"]:
        return "paused"
    # order.created enters this inbox ONLY after the signed canonical order
    # handler has persisted (or classified stale) its snapshot. Do not replay
    # that full sync from the evidence worker: it may re-run fulfillment and
    # create unnecessary work. The proof stage itself is idempotent.
    if item["event"].get("event") in {"order.created", "order.updated"}:
        return await _stage_or_post(db, item)
    result = await sync_order_from_verified_webhook(db, item["event"])
    if result.get("synced") or result.get("reason") == "stale_salla_snapshot":
        # A signed payment event can supply native proof after the canonical
        # order sync. The independent writer rechecks that source; unrelated
        # or legacy events retain their existing staging and posting rules.
        return await _stage_or_post(db, item)
    return "pending"


async def claim_due_payment(db, claim_time, *, scope=None, request_id=None):
    """Both worker and owner must acquire the same due, unleased real inbox job."""
    claim = uuid.uuid4().hex
    query = {"state": "pending", PROSPECTIVE_MARKER: {"$exists": False},
             "next_attempt_at": {"$lte": claim_time}, "lease_until": {"$lte": claim_time}}
    fields = {"claim": claim, "lease_until": claim_time + timedelta(seconds=60)}
    if scope is not None:
        query = {"$and": [query, scope, {"manual_payment_check.request_id": {"$ne": request_id}}]}
        fields["manual_payment_check"] = {"request_id": request_id, "claim": claim, "checked_at": claim_time}
    return await db[COLLECTION].find_one_and_update(query,
        {"$set": fields, "$inc": {"attempts": 1}}, sort=[("next_attempt_at", 1)],
        return_document=ReturnDocument.AFTER)


def retry_fields(item, finished_at, state):
    values = {"state": state, "lease_until": finished_at, "last_attempt_at": finished_at,
              "next_attempt_at": finished_at + timedelta(seconds=min(300, 5 * 2 ** min(item["attempts"], 6)))}
    if state == "done":
        values["completed_at"] = finished_at
    return values


async def run_once(db, *, now=None, limit=10):
    for _ in range(limit):
        claim_time = now or datetime.now(timezone.utc)
        item = await claim_due_payment(db, claim_time)
        if not item:
            return
        try:
            # Allow a bounded single-order provider read plus its atomic
            # publication, while remaining inside the existing 60s lease.
            timeout = 50 if _prospective_enabled() else 30
            state = await asyncio.wait_for(_apply(db, item), timeout=timeout)
        except Exception:
            # Keep retry evidence, but never log URLs, order identities or payloads.
            log.warning("payment_update_inbox.retry_required")
            state = "pending"
        finished_at = now or datetime.now(timezone.utc)
        await db[COLLECTION].update_one(_claim_filter(item, item["claim"]),
            {"$set": retry_fields(item, finished_at, state)})
        # Optional commercial observation after the native payment job has
        # completed. Never change the result, retry or reopen a financial job.
        if state == "done" and os.environ.get("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED") == "1":
            try:
                from order_engine.whatsapp_payment_observation_refresh import after_completed_payment
                await after_completed_payment(db, item, now=datetime.now(timezone.utc))
            except Exception:
                pass


async def start_worker(db):
    await db[COLLECTION].create_index([("state", 1), ("next_attempt_at", 1), ("lease_until", 1)])
    await db[COLLECTION].create_index("completed_at", expireAfterSeconds=30 * 86400)
    await db[COLLECTION].create_index([("user_id", 1), ("state", 1), ("order_number", 1)])

    async def run():
        while True:
            try:
                await run_once(db)
            except Exception:
                log.warning("payment_update_inbox.worker_retry_required")
            await asyncio.sleep(5)
    return asyncio.create_task(run())
