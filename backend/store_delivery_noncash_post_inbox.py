"""Default-off durable, indexed inbox embedded in each new noncash or zero-outstanding delivery event.

The producer writes only initial queue metadata with the local delivery source.
The consumer owns a separate financial transaction. It never scans orders or
historic deliveries, runs a global financial refresh, or changes the delivery.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.write_concern import WriteConcern

FLAG = "OPERATIONAL_NEW_DRIVER_NONCASH_POST_ENABLED"
CUTOFF = "OPERATIONAL_NEW_DRIVER_NONCASH_POST_FROM"
INBOX_FLAG = "OPERATIONAL_DRIVER_NONCASH_INBOX_ENABLED"
EVENTS = "store_delivery_events"
JOB = "operational_noncash_job"
INDEX = "driver_noncash_post_due_v1"
MAX_ATTEMPTS = 8
LEASE_SECONDS = 90
PROCESSING_TIMEOUT = 40
_STATES = ("pending", "retry", "processing")
_log = logging.getLogger(__name__)


def enabled():
    return os.environ.get(FLAG) == "1" and os.environ.get(INBOX_FLAG) == "1"


def _instant(value, *, source=False):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("driver_noncash_job_clock_invalid")
    if value.utcoffset() is None:
        if source:
            raise ValueError("driver_noncash_job_clock_invalid")
        value = value.replace(tzinfo=timezone.utc)  # BSON is UTC
    return value.astimezone(timezone.utc)


def _now():
    return datetime.now(timezone.utc)


def initial_job(occurred_at):
    """Deterministic insert-only metadata, validated by the restricted producer."""
    if not enabled():
        return None
    stamp = _instant(occurred_at, source=True)
    try:
        cutoff = _instant(os.environ.get(CUTOFF), source=True)
    except (TypeError, ValueError, OverflowError):
        # Configuration errors must be visible without blocking physical delivery.
        return {"status": "held", "attempts": 0, "due_at": stamp,
                "reason": "driver_noncash_activation_invalid"}
    if stamp < cutoff:
        return None
    return {"status": "pending", "attempts": 0, "due_at": stamp}


def _collection(db):
    return db[EVENTS].with_options(write_concern=WriteConcern(w="majority", j=True))


async def ensure_indexes(db):
    await _collection(db).create_index(
        [("event_type", 1), ("payment_method", 1), (JOB + ".status", 1),
         (JOB + ".due_at", 1), ("_id", 1)],
        name=INDEX, partialFilterExpression={JOB + ".status": {"$exists": True}})


def claim_filter(event, token, at):
    return {"_id": event["_id"], "user_id": event["user_id"], "id": event["id"],
            "event_type": "store_delivery_delivered", "payment_method": {"$in": [None, "bank_transfer", "card_terminal"]},
            JOB + ".status": "processing", JOB + ".token": token,
            JOB + ".due_at": {"$gt": at}}


async def _claim(db, at):
    return await _collection(db).find_one_and_update(
        {"event_type": "store_delivery_delivered", "payment_method": {"$in": [None, "bank_transfer", "card_terminal"]},
         JOB + ".status": {"$in": list(_STATES)}, JOB + ".due_at": {"$lte": at}},
        {"$set": {JOB + ".status": "processing", JOB + ".token": uuid4().hex,
                  JOB + ".due_at": at + timedelta(seconds=LEASE_SECONDS)},
         "$inc": {JOB + ".attempts": 1}},
        sort=[(JOB + ".due_at", 1), ("_id", 1)], hint=INDEX,
        return_document=ReturnDocument.AFTER)


async def _settle(db, row, token, at, result):
    status = result.get("status")
    attempts = row[JOB]["attempts"]
    if status in {"posted", "already_posted"}:
        # The financial writer's committed marker is the proof, not job state.
        values = {"status": "done", "reason": None, "outcome": status}
    elif status in {"held", "outside_period", "inactive"}:
        reason = result.get("reason") or "driver_noncash_" + status
        if not isinstance(reason, str) or not reason.startswith(
                ("driver_noncash_", "driver_direct_", "driver_fee_", "operational_")):
            reason = "driver_noncash_review_required"
        values = {"status": "held", "reason": reason, "outcome": status}
    elif attempts >= MAX_ATTEMPTS:
        values = {"status": "held", "reason": "driver_noncash_attempt_limit", "outcome": "retry_exhausted"}
    else:
        values = {"status": "retry", "reason": "driver_noncash_post_retry", "outcome": "retry"}
    values["due_at"] = (at + timedelta(seconds=min(900, 5 * 2 ** min(attempts, 8)))
                        if values["status"] == "retry" else at)
    values["last_attempt_at"] = at
    changed = await _collection(db).update_one(claim_filter(row, token, at),
        {"$set": {JOB + "." + k: v for k, v in values.items()},
         "$unset": {JOB + ".token": ""}})
    return values["status"] if changed.matched_count == 1 else "lease_lost"


async def run_once(db, *, clock=None, limit=3):
    """Only claim explicitly queued, due events; bounded batch, no old replay."""
    counts = {key: 0 for key in ("claimed", "done", "held", "retry", "lease_lost")}
    if not enabled():
        return counts
    current = clock or _now
    for _ in range(max(1, min(int(limit), 5))):
        row = await _claim(db, current())
        if row is None:
            break
        counts["claimed"] += 1
        token = row[JOB]["token"]
        try:
            if row[JOB]["attempts"] > MAX_ATTEMPTS and not row.get("operational_noncash_posting"):
                result = {"status": "held", "reason": "driver_noncash_attempt_limit"}
            else:
                from operational_new_driver_noncash_posting import post_noncash_delivery_event
                result = await asyncio.wait_for(post_noncash_delivery_event(
                    db, owner=row["user_id"], event_id=row["id"], job_token=token,
                    clock=current().isoformat() if clock is not None else None),
                    timeout=PROCESSING_TIMEOUT)
        except Exception:
            # Never emit customer content or financial payloads to logs.
            result = {"status": "retry"}
        state = await _settle(db, row, token, current(), result)
        counts[state] += 1
    return counts


async def start_worker(db):
    if not enabled():
        return None

    async def loop():
        indexed = False
        while True:
            try:
                if not indexed:
                    await ensure_indexes(db)
                    indexed = True
                result = await run_once(db)
                await asyncio.sleep(0.5 if result["claimed"] else 3)
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.warning("driver_noncash_post_inbox_retry")
                await asyncio.sleep(15)

    return asyncio.create_task(loop(), name="driver-noncash-post-inbox")
