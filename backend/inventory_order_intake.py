"""Durable inventory-only work attached to an opted-in canonical order.

The source writer calls ``enqueue_snapshot`` inside its existing owner
transaction. This is an outbox of revision-fenced work, not another balance or
movement authority. The processor owns reservations through the existing
operational inventory transaction and never promotes or ships an order.

Only an explicitly authorized intake can opt in an order. A later source-only
refresh can wake that order's existing job, but cannot enroll historical orders.
No customer payload, provider credentials or financial instructions are copied.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import logging
import os
import re
from typing import Any, Awaitable, Callable
from uuid import uuid4

from pymongo import ReturnDocument


FIELD = "inventory_order_intake"
FLAG = "MEZAN_INVENTORY_PENDING_REVIEW_ENABLED"
VERSION = 1
POLL_SECONDS = 1.0
REVIEW_SECONDS = 300.0
LEASE_SECONDS = 90.0
PROCESSING_TIMEOUT_SECONDS = 30.0
TARGET_SECONDS = 10.0
MAX_BATCH = 50
Processor = Callable[..., Awaitable[dict[str, Any]]]
log = logging.getLogger("mezan.inventory_order_intake")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,95}\Z")
_WEBHOOK_RECEIPT = ContextVar("inventory_verified_webhook_receipt", default=None)


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip().lower() in {"1", "true"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _mongo_time(value: Any) -> datetime:
    # BSON datetimes represent UTC. Existing Motor clients can return them
    # without tzinfo; normalize only trusted values read back from Mongo.
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return _time(value)


@contextmanager
def verified_webhook_receipt(value: Any):
    token = _WEBHOOK_RECEIPT.set(_mongo_time(value) if value is not None else None)
    try:
        yield
    finally:
        _WEBHOOK_RECEIPT.reset(token)


def current_webhook_receipt() -> datetime | None:
    return _WEBHOOK_RECEIPT.get()


def _time(value: Any, *, default: datetime | None = None) -> datetime:
    if value is None and default is not None:
        return _time(default)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("inventory_intake_aware_timestamp_required")
    return value.astimezone(timezone.utc)


def _identity(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 256:
        raise ValueError("inventory_intake_identity_required")
    return value


def _pending_job(previous: dict, *, revision: int, source_time: str | None,
                 at: datetime, receipt: datetime, receipt_basis: str) -> dict:
    job = {
        "version": VERSION, "state": "pending", "priority": 0, "source_revision": revision,
        "source_updated_at": source_time,
        "first_received_at": previous.get("first_received_at", receipt),
        "first_received_basis": previous.get("first_received_basis", receipt_basis),
        "received_at": receipt, "queued_at": at, "next_attempt_at": at,
        "receipt_basis": receipt_basis,
        "attempts": 0, "total_attempts": previous.get("total_attempts", 0), "lease_until": at,
    }
    for key in ("last_success_at", "first_reserved_at", "first_reservation_latency_ms",
                "first_reservation_target_met", "first_reservation_receipt_basis", "pending_review_entry"):
        if key in previous:
            job[key] = previous[key]
    return job


async def enqueue_snapshot(
    db: Any, *, user_id: str, order_number: str, source_revision: int,
    source_updated_at: Any = None, allow_new: bool = False,
    received_at: Any = None, now: datetime | None = None,
    force_existing: bool = False, pending_review: bool = False,
    pending_review_source_updated_at: Any = None,
) -> dict[str, Any]:
    """Join the canonical write; only ``allow_new=True`` enrolls an order.

    A newer source replaces the pending work and invalidates an older worker's
    completion token. Replaying the same revision leaves its receipt time,
    attempts, lease and result intact. This function deliberately makes no
    provider request or stock mutation. ``force_existing`` lets the canonical
    source writer maintain an already opted-in job while execution is paused;
    it can never enroll an order, even when ``allow_new`` is also supplied.
    """
    active = enabled()
    if not active and not force_existing:
        return {"queued": False, "reason": "inventory_intake_disabled"}
    owner, number = _identity(user_id), _identity(order_number)
    if (type(source_revision) is not int or source_revision < 1
            or type(allow_new) is not bool or type(force_existing) is not bool or type(pending_review) is not bool):
        raise ValueError("inventory_intake_source_revision_required")
    at = _time(now, default=_utcnow())
    receipt = _time(received_at, default=at)
    source_time = _time(source_updated_at).isoformat() if source_updated_at is not None else None
    review_source_time = (_time(pending_review_source_updated_at).isoformat()
        if pending_review_source_updated_at is not None else source_time)
    selector = {"user_id": owner, "order_number": number}
    current = await db.unified_orders.find_one(selector, {FIELD: 1, "g47_salla_snapshot": 1})
    if not current:
        raise ValueError("inventory_intake_canonical_order_required")
    if (current.get("g47_salla_snapshot") or {}).get("revision") != source_revision:
        return {"queued": False, "reason": "inventory_intake_source_changed"}
    previous = current.get(FIELD) or {}
    if previous and previous.get("version") != VERSION:
        raise ValueError("inventory_intake_job_version_unsupported")
    if not previous and (not allow_new or force_existing or not active):
        return {"queued": False, "reason": "inventory_intake_not_opted_in"}
    learning_review_entry = pending_review and not previous.get("pending_review_entry")
    if (type(previous.get("source_revision")) is int and previous["source_revision"] >= source_revision
            and not (previous["source_revision"] == source_revision and learning_review_entry)):
        return {"queued": True, "duplicate": True, "source_revision": previous["source_revision"]}
    job = _pending_job(previous, revision=source_revision, source_time=source_time, at=at, receipt=receipt,
                       receipt_basis="webhook_ingress" if received_at is not None else "canonical_commit")
    if pending_review and not job.get("pending_review_entry"):
        job["pending_review_entry"] = {"source_revision": source_revision, "source_updated_at": review_source_time,
            "received_at": receipt, "receipt_basis": job["receipt_basis"]}
    changed = await db.unified_orders.update_one(
        {**selector, "g47_salla_snapshot.revision": source_revision}, {"$set": {FIELD: job}},
    )
    if getattr(changed, "matched_count", 0) != 1:
        raise ValueError("inventory_intake_source_changed")
    return {"queued": True, "duplicate": False, "source_revision": source_revision}


async def ensure_indexes(db: Any) -> None:
    if enabled():
        await db.unified_orders.create_index(
            [(f"{FIELD}.version", 1), (f"{FIELD}.priority", 1), (f"{FIELD}.next_attempt_at", 1),
             (f"{FIELD}.state", 1)],
            name="inventory_order_intake_due_v1", sparse=True,
        )


def _claim_filter(item: dict[str, Any]) -> dict[str, Any]:
    job = item[FIELD]
    return {
        "_id": item["_id"], "user_id": item["user_id"], "order_number": item["order_number"],
        f"{FIELD}.version": VERSION, f"{FIELD}.source_revision": job["source_revision"],
        f"{FIELD}.claim_token": job["claim_token"], f"{FIELD}.state": "processing",
    }


async def _claim(db: Any, at: datetime) -> dict[str, Any] | None:
    expires = at + timedelta(seconds=LEASE_SECONDS)
    return await db.unified_orders.find_one_and_update(
        {f"{FIELD}.version": VERSION, f"{FIELD}.next_attempt_at": {"$lte": at},
         f"{FIELD}.state": {"$in": ["pending", "retry", "done", "processing"]}},
        {"$set": {f"{FIELD}.state": "processing", f"{FIELD}.claim_token": uuid4().hex,
                  f"{FIELD}.lease_until": expires, f"{FIELD}.next_attempt_at": expires,
                  f"{FIELD}.last_attempt_at": at},
         "$inc": {f"{FIELD}.attempts": 1, f"{FIELD}.total_attempts": 1}},
        sort=[(f"{FIELD}.priority", 1), (f"{FIELD}.next_attempt_at", 1), ("_id", 1)],
        return_document=ReturnDocument.AFTER,
        projection={"user_id": 1, "order_number": 1, FIELD: 1, "g47_salla_snapshot": 1},
    )


def _code(value: Any, default: str = "inventory_intake_retry_required") -> str:
    return value if isinstance(value, str) and _CODE.fullmatch(value) else default


def _result_summary(result: dict[str, Any]) -> dict[str, Any]:
    summary = {"state": _code(result.get("state"), "reconciled")}
    for key in ("reservation_count", "shortage_count", "exception_count"):
        if type(result.get(key)) is int and result[key] >= 0:
            summary[key] = result[key]
    for key in ("reservation_completed", "retry_required"):
        if type(result.get(key)) is bool:
            summary[key] = result[key]
    return summary


async def _catch_up_claim(db: Any, item: dict[str, Any], at: datetime) -> bool:
    """Repair only this existing claim after a paused source writer advanced.

    The current source revision and live claim token are read and compared in
    the same owner transaction as the replacement metadata. A successor claim
    or newer source write makes this CAS fail/retry; neither authorizes an old
    worker to reserve stock. No unopted order can enter this path.
    """
    if not enabled():
        return False
    from operational_atomic import operational_owner

    async def catch_up(scoped):
        if not enabled():
            return False
        selector = {**_claim_filter(item), f"{FIELD}.lease_until": {"$gt": at}}
        current = await scoped.unified_orders.find_one(selector, {FIELD: 1, "g47_salla_snapshot": 1})
        if not current:
            return False
        watermark = current.get("g47_salla_snapshot") or {}
        revision = watermark.get("revision")
        if type(revision) is not int or revision <= item[FIELD]["source_revision"]:
            return False
        source = watermark.get("source_updated_at")
        source_time = _time(source).isoformat() if source is not None else None
        job = _pending_job(current[FIELD], revision=revision, source_time=source_time,
                           at=at, receipt=at, receipt_basis="resume_catchup")
        job.update(catchup_from_revision=item[FIELD]["source_revision"], catchup_at=at)
        changed = await scoped.unified_orders.update_one(
            {**selector, "g47_salla_snapshot.revision": revision}, {"$set": {FIELD: job}},
        )
        return getattr(changed, "matched_count", 0) == 1

    return await operational_owner(db, item["user_id"], catch_up)


async def _process(db: Any, item: dict[str, Any], processor: Processor | None, *, clock=None) -> dict[str, Any]:
    watermark = item.get("g47_salla_snapshot") or {}
    if watermark.get("revision") != item[FIELD]["source_revision"]:
        await _catch_up_claim(db, item, _time((clock or _utcnow)()))
        return {"state": "source_changed", "retry_required": True,
                "error_code": "inventory_intake_source_changed"}
    if processor is None:
        from inventory_order_reconciliation import reconcile_order_inventory
        processor = reconcile_order_inventory
    return await processor(
        db, user_id=item["user_id"], order_number=item["order_number"],
        source_revision=item[FIELD]["source_revision"],
        source_updated_at=item[FIELD].get("source_updated_at"),
    )


async def _settle(
    db: Any, item: dict[str, Any], result: dict[str, Any], at: datetime,
    *, error_code: str | None = None,
) -> bool:
    job = item[FIELD]
    retry = bool(error_code or result.get("retry_required"))
    if retry:
        delay = min(REVIEW_SECONDS, 2 ** min(job["attempts"], 9))
        values = {"state": "retry", "priority": 0,
                  "last_error_code": _code(error_code or result.get("error_code")),
                  "next_attempt_at": at + timedelta(seconds=delay)}
    else:
        terminal = (result.get("inventory_job_terminal") is True
                    or result.get("status", result.get("state")) in {"cancelled", "released"})
        terminal = terminal and not (result.get("reconciliation_required")
            or (result.get("component_intake") or {}).get("reconciliation_required"))
        values = {"state": "retired" if terminal else "done", "priority": 1, "last_success_at": at,
                  "next_attempt_at": at + timedelta(seconds=REVIEW_SECONDS)}
        if "reservation_latency_ms" not in job and result.get("reservation_completed") is True:
            latency_ms = max(0, round((at - _mongo_time(job["received_at"])).total_seconds() * 1000))
            values.update({"reservation_latency_ms": latency_ms,
                           "reservation_target_met": latency_ms <= TARGET_SECONDS * 1000})
            if not job.get("first_reserved_at"):
                values["first_reserved_at"] = at
                entry = job.get("pending_review_entry") or {}
                first_latency = max(0, round((at - _mongo_time(entry.get("received_at", job["first_received_at"]))).total_seconds() * 1000))
                values["first_reservation_latency_ms"] = first_latency
                values["first_reservation_target_met"] = first_latency <= TARGET_SECONDS * 1000
                values["first_reservation_receipt_basis"] = entry.get("receipt_basis", job.get("first_received_basis", "canonical_commit"))
    values.update({"lease_until": at, "completed_at": at, "last_result": _result_summary(result)})
    update: dict[str, Any] = {"$set": {f"{FIELD}.{key}": value for key, value in values.items()},
                              "$unset": {f"{FIELD}.claim_token": ""}}
    if not retry:
        update["$unset"][f"{FIELD}.last_error_code"] = ""
    changed = await db.unified_orders.update_one(
        {**_claim_filter(item), f"{FIELD}.lease_until": {"$gt": at}}, update,
    )
    return getattr(changed, "matched_count", 0) == 1


async def run_once(
    db: Any, *, now: datetime | None = None, limit: int = 20,
    processor: Processor | None = None, clock=None,
) -> dict[str, Any]:
    """Drain due work and five-minute checks using one indexed bounded stream."""
    counts = {"claimed": 0, "done": 0, "retry": 0, "claim_lost": 0, "disabled": not enabled()}
    if counts["disabled"]:
        return counts
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise ValueError("inventory_intake_batch_limit_invalid")
    clock = clock or ((lambda: now) if now is not None else _utcnow)
    for _ in range(limit):
        if not enabled():
            break
        item = await _claim(db, _time(clock()))
        if item is None:
            break
        counts["claimed"] += 1
        error = None
        try:
            result = await asyncio.wait_for(_process(db, item, processor, clock=clock), PROCESSING_TIMEOUT_SECONDS)
            if not isinstance(result, dict):
                raise ValueError("inventory_intake_result_invalid")
        except asyncio.CancelledError:
            # Waiting for cancellation acknowledgement precedes any retry.
            # Failure to settle leaves the durable lease for another process.
            with suppress(Exception):
                await _settle(db, item, {}, _time(clock()), error_code="inventory_intake_worker_interrupted")
            raise
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            error = _code(detail.get("code") if isinstance(detail, dict) else None)
            result = {"retry_required": True}
        at = _time(clock())
        if await _settle(db, item, result, at, error_code=error):
            counts["retry" if error or result.get("retry_required") else "done"] += 1
        else:
            counts["claim_lost"] += 1
        await asyncio.sleep(0)
    return counts


async def start_worker(db: Any) -> asyncio.Task | None:
    if not enabled():
        return None
    await ensure_indexes(db)

    async def run():
        while True:
            try:
                result = await run_once(db)
                if result["retry"]:
                    log.warning("inventory_intake.retry_required count=%d", result["retry"])
            except Exception:
                log.warning("inventory_intake.worker_retry_required")
            await asyncio.sleep(POLL_SECONDS)

    return asyncio.create_task(run(), name="inventory-order-intake")
