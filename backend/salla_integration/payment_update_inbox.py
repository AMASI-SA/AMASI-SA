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
from salla_binding_authority import BINDING_FIELDS, select_merchant_binding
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
    from operational_payment_salla_event_capture import stage_verified_payment_update
    return "done" if await stage_verified_payment_update(db, item) else "pending"


async def _resolve_user_id(db, merchant):
    rows = await db.salla_integrations.find(
        {"store_id": {"$in": _merchant_values(merchant)}},
        BINDING_FIELDS, max_time_ms=1500,
    ).limit(3).to_list(3)
    binding = await select_merchant_binding(db, rows, owner=None)
    return enforce_verified_webhook_owner(binding["user_id"] if binding else None)


async def enqueue_verified_payment(db, event):
    if event.get("event") not in {"order.created", "order.payment.updated"}:
        return None
    merchant = str(event.get("merchant") or "").strip()
    if not merchant or is_attribution_pilot_store(merchant):
        return None
    owner = await _resolve_user_id(db, merchant)
    payload = _order_payload(event)
    if not owner or not payload.get("reference_id") or not payload.get("id"):
        return None
    # Only the verified order payload needed for replay, no headers or secrets.
    safe_event = {"event": event["event"], "merchant": merchant, "data": deepcopy(payload)}
    key = hashlib.sha256(json.dumps(safe_event, sort_keys=True, default=str).encode()).hexdigest()
    now = datetime.now(timezone.utc)
    await db[COLLECTION].update_one({"_id": key}, {"$setOnInsert": {
        "user_id": owner, "merchant_id": merchant, "order_number": str(payload["reference_id"]),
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
    if item["event"].get("event") == "order.created":
        return await _stage_or_post(db, item)
    result = await sync_order_from_verified_webhook(db, item["event"])
    if result.get("synced") or result.get("reason") == "stale_salla_snapshot":
        # A signed payment event can supply native proof after the canonical
        # order sync. The independent writer rechecks that source; unrelated
        # or legacy events retain their existing staging and posting rules.
        return await _stage_or_post(db, item)
    return "pending"


async def run_once(db, *, now=None, limit=10):
    for _ in range(limit):
        claim_time = now or datetime.now(timezone.utc)
        claim = uuid.uuid4().hex
        item = await db[COLLECTION].find_one_and_update({"state": "pending",
            PROSPECTIVE_MARKER: {"$exists": False},
            "next_attempt_at": {"$lte": claim_time}, "lease_until": {"$lte": claim_time}},
            {"$set": {"claim": claim, "lease_until": claim_time + timedelta(seconds=60)},
             "$inc": {"attempts": 1}}, sort=[("next_attempt_at", 1)], return_document=ReturnDocument.AFTER)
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
        values = {"state": state, "lease_until": finished_at, "last_attempt_at": finished_at,
                  "next_attempt_at": finished_at + timedelta(seconds=min(300, 5 * 2 ** min(item["attempts"], 6)))}
        if state == "done":
            values["completed_at"] = finished_at
        await db[COLLECTION].update_one(_claim_filter(item, claim), {"$set": values})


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
