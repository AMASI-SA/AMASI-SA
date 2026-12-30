"""Durable deterministic team work; no model, provider or accounting executor.

Existing Campaign AI shadow jobs remain the only owner of explicit paid analysis.
This queue handles saved-evidence reviews and digests, under opt-in owner schedules.
"""
from __future__ import annotations

import asyncio
from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import re
import time
import uuid
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

TASKS = "mezan_ai_team_tasks_v1"
MEMORY = "mezan_ai_team_memory_v1"
SCHEDULES = "mezan_ai_team_schedules_v1"
CONTROL = "mezan_ai_team_control_v1"
KINDS = frozenset({"team_digest", "saved_budget_review", "saved_finance_review", "saved_inventory_review", "saved_campaign_review"})
PERIOD_MODES = frozenset({"today", "yesterday", "rolling_completed_days", "month_to_date"})
MAX_ATTEMPTS = 3
LEASE_SECONDS = 60
RIYADH = ZoneInfo("Asia/Riyadh")
NATIVE_READ_TIMEOUT_CODES = frozenset({"finance_mcp_read_timeout", "finance_mcp_decision_read_timeout"})
SAVED_REVIEW_JOB_NAME = "mezan-ai-team-saved-evidence"


@dataclass(frozen=True, slots=True)
class _SavedReviewContext:
    principal: object
    user_id: str
    source_git_sha: str
    release_id: str


def saved_review_context(task):
    """Private observation context from the actual coroutine, never configuration alone."""
    if not isinstance(task, asyncio.Task) or task.done() or task.get_name() != SAVED_REVIEW_JOB_NAME:
        return None
    value = getattr(task, "_mezan_saved_review_context", None)
    return value if type(value) is _SavedReviewContext else None


def _capture_saved_review_context(identity, owner):
    # Optional diagnostics must not change whether the existing loop can run.
    task = asyncio.current_task()
    if task is None:
        return
    task._mezan_saved_review_context = None
    try:
        from mezan_mcp import finance_read
        release = finance_read.release_identity()
        if (type(owner) is not str or not 1 <= len(owner) <= 512
                or identity.tenant_id != owner
                or type(release.get("source_git_sha")) is not str
                or not re.fullmatch(r"[a-f0-9]{40}", release["source_git_sha"])
                or type(release.get("release_id")) is not str
                or not re.fullmatch(r"rg5-[a-f0-9]{64}", release["release_id"])):
            return
        task._mezan_saved_review_context = _SavedReviewContext(identity, owner,
            release["source_git_sha"], release["release_id"])
    except Exception:
        # No provider/configuration values or exception messages are exposed.
        return


def now():
    return datetime.now(timezone.utc)


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def key(owner, identity):
    return sha256(json.dumps([owner, identity], ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def worker_enabled():
    return os.environ.get("MEZAN_AI_TEAM_WORKER_ENABLED", "").lower() == "true"


def parameters(value):
    if not isinstance(value, dict) or set(value) - {"days", "period_mode"}:
        raise ValueError("task_parameters_invalid")
    days = value.get("days", 1)
    if type(days) is not int or not 1 <= days <= 31:
        raise ValueError("task_parameters_invalid")
    result = {"days": days}
    if "period_mode" in value:
        if not isinstance(value["period_mode"], str) or value["period_mode"] not in PERIOD_MODES:
            raise ValueError("task_parameters_invalid")
        result["period_mode"] = value["period_mode"]
    # Do not add an implicit key: saved {days} idempotency hashes stay stable.
    return result


def review_period(args, *, clock=None):
    args = parameters(args)
    today = aware(clock or now()).astimezone(RIYADH).date()
    mode = args.get("period_mode")
    last = today - timedelta(days=1) if mode in {"yesterday", "rolling_completed_days"} else today
    first = last.replace(day=1) if mode == "month_to_date" else last - timedelta(days=args["days"] - 1) if mode in {None, "rolling_completed_days"} else last
    return {"period": "custom", "from_date": first.isoformat(), "to_date": last.isoformat()}


def safe_result(value):
    from mezan_mcp.security import sanitize_output
    if not isinstance(value, dict):
        raise ValueError("task_result_invalid")
    result = sanitize_output(json_value(value))
    if len(canonical(result).encode()) > 32768:
        raise ValueError("task_result_capacity")
    return result


async def transaction(db, callback):
    """Bound full native transactions, including commit-time namespace races.

Motor 3.7 commits from its transaction context exit before with_transaction's
explicit commit retry loop. Keep commit explicit here. Unknown acknowledgements
retry only the same transaction, never the callback or a new transaction.
"""
    deadline = time.monotonic() + 5
    for attempt in range(10):
        try:
            async with await db.client.start_session() as session:
                session.start_transaction(read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority", j=True), max_commit_time_ms=2000)
                try:
                    result = await callback(session)
                    for commit_attempt in range(3):
                        try:
                            await session.commit_transaction()
                            return result
                        except PyMongoError as error:
                            if (error.has_error_label("UnknownTransactionCommitResult") and commit_attempt < 2
                                    and time.monotonic() < deadline):
                                await asyncio.sleep(0)
                                continue
                            raise
                except BaseException:
                    if session.in_transaction:
                        await session.abort_transaction()
                    raise
        except PyMongoError as error:
            if (error.has_error_label("UnknownTransactionCommitResult")
                    or not error.has_error_label("TransientTransactionError") or attempt == 9 or time.monotonic() >= deadline):
                raise
            # Yield real time to the lock holder; immediate retries can exhaust
            # admission while the first seven-schedule plan is still committing.
            await asyncio.sleep(min(0.5, 0.05 * 2 ** attempt, max(0, deadline - time.monotonic())))


def json_value(value):
    if isinstance(value, datetime):
        return aware(value).isoformat()
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return value


def public_task(row):
    result = {k: row.get(k) for k in ("task_id", "kind", "status", "attempts", "priority", "created_at", "started_at",
        "finished_at", "next_attempt_at", "error_code", "schedule_id", "schedule_revision", "parameters", "plan_context", "source_observation_id", "attempt_history")}
    result.update({"provider_writes": False, "paid_model_calls": False})
    if isinstance(row.get("result"), dict):
        result["result"] = safe_result(row["result"])
    result = safe_result(result)
    task_id = row.get("task_id")
    # Only the bound native lookup keys below are opaque; copies and text
    # in all other fields keep the ordinary redaction contract.
    if isinstance(task_id, str) and re.fullmatch(r"[a-f0-9]{64}", task_id) and task_id == row.get("_id"):
        result["task_id"] = task_id
        owner, observation_id = row.get("user_id"), row.get("source_observation_id")
        if (type(task_id) is str and type(row.get("_id")) is str and type(owner) is str and owner
                and type(row.get("status")) is str and row["status"] == "completed"
                and type(observation_id) is str and re.fullmatch(r"[a-f0-9]{64}", observation_id)
                and observation_id == key(owner, "task-observation:" + task_id)):
            result["source_observation_id"] = observation_id
    if len(canonical(result).encode()) > 32768:
        raise ValueError("task_result_capacity")
    return result


async def ensure_indexes(db):
    await db[TASKS].create_index([("user_id", 1), ("status", 1), ("next_attempt_at", 1), ("priority", -1)], name="ai_team_due")
    await db[MEMORY].create_index([("user_id", 1), ("record_type", 1), ("created_at", -1)], name="ai_team_memory_recent")
    await db[MEMORY].create_index([("user_id", 1), ("product_id", 1), ("campaign_id", 1), ("created_at", -1)], name="ai_team_memory_entity")
    await db[SCHEDULES].create_index([("user_id", 1), ("state", 1)], name="ai_team_schedule_owner")


async def owner_available(db, owner, *, session=None):
    actor = await db.users.find_one({"id": owner}, {"role": 1, "disabled": 1, "deleted_at": 1, "is_active": 1}, session=session)
    return bool(actor and actor.get("role") == "owner" and not actor.get("disabled") and not actor.get("deleted_at") and actor.get("is_active") is not False)


async def emergency_stopped(db, owner, *, session=None):
    row = await db[CONTROL].find_one({"_id": key(owner, "control"), "user_id": owner}, {"emergency_stop": 1}, session=session)
    return bool(row and row.get("emergency_stop") is True)


async def enqueue(db, owner, kind, idempotency_key, args, *, priority=5, schedule_id=None, schedule_revision=None):
    if kind not in KINDS:
        raise ValueError("task_kind_not_allowed")
    args = parameters(args)
    if not isinstance(idempotency_key, str) or not 8 <= len(idempotency_key) <= 160 or type(priority) is not int or not 1 <= priority <= 10:
        raise ValueError("task_request_invalid")
    task_id = key(owner, "task:" + idempotency_key)
    request_hash = key(owner, canonical({"kind": kind, "parameters": args, "priority": priority,
        "schedule_id": schedule_id, "schedule_revision": schedule_revision}))
    row = {"_id": task_id, "task_id": task_id, "user_id": owner, "request_hash": request_hash,
        "kind": kind, "parameters": args, "priority": priority, "status": "queued", "attempts": 0,
        "created_at": now(), "next_attempt_at": now(), "checkpoint": {},
        "schedule_id": schedule_id, "schedule_revision": schedule_revision}
    async def save(session):
        # A write to the same owner control document serializes enqueue with stop.
        # Plain snapshot reads would otherwise admit a write-skew race.
        try:
            await db[CONTROL].update_one({"_id": key(owner, "control"), "user_id": owner, "emergency_stop": {"$ne": True}},
                {"$set": {"queue_checked_at": now()}, "$setOnInsert": {"emergency_stop": False}}, upsert=True, session=session)
        except DuplicateKeyError:
            raise ValueError("team_emergency_stop") from None
        existing = await db[TASKS].find_one({"_id": task_id, "user_id": owner}, session=session)
        if existing:
            if existing.get("request_hash") != request_hash:
                raise ValueError("task_idempotency_conflict")
            return public_task(existing)
        if schedule_id:
            schedule = await db[SCHEDULES].find_one({"_id": schedule_id, "user_id": owner,
                "revision": schedule_revision, "state": "active"}, {"plan_context": 1}, session=session)
            if not schedule:
                raise ValueError("schedule_revision_changed")
            if isinstance(schedule.get("plan_context"), dict):
                row["plan_context"] = safe_result(schedule["plan_context"])
        await db[TASKS].insert_one(row, session=session)
        return public_task(row)
    return await transaction(db, save)


async def task_get(db, owner, task_id):
    row = await db[TASKS].find_one({"_id": task_id, "user_id": owner})
    return public_task(row) if row else None


def live(row):
    return {"_id": row["_id"], "user_id": row["user_id"], "status": "running", "lease_token": row["lease_token"],
        "$expr": {"$gt": ["$lease_until", "$$NOW"]}}


async def claim_next(db, owner):
    if not await owner_available(db, owner) or await emergency_stopped(db, owner):
        return None
    await db[TASKS].update_many({"user_id": owner, "status": "running", "attempts": {"$gte": MAX_ATTEMPTS},
        "$expr": {"$lte": ["$lease_until", "$$NOW"]}}, {"$set": {"status": "failed", "error_code": "attempts_exhausted", "finished_at": now()}})
    query = {"user_id": owner, "attempts": {"$lt": MAX_ATTEMPTS}, "$or": [
        {"status": {"$in": ["queued", "retry_wait"]}, "$expr": {"$lte": ["$next_attempt_at", "$$NOW"]}},
        {"status": "running", "$expr": {"$lte": ["$lease_until", "$$NOW"]}}]}
    return await db[TASKS].find_one_and_update(query, [{"$set": {"status": "running", "lease_token": uuid.uuid4().hex,
        "lease_until": {"$add": ["$$NOW", LEASE_SECONDS * 1000]}, "started_at": "$$NOW",
        "attempts": {"$add": ["$attempts", 1]}, "error_code": None}}],
        sort=[("priority", -1), ("created_at", 1)], return_document=ReturnDocument.AFTER)


async def checkpoint(db, row, value):
    value = safe_result(value)
    result = await db[TASKS].update_one(live(row), {"$set": {"checkpoint": value}})
    return result.matched_count == 1


async def complete(db, row, result):
    if isinstance(row.get("plan_context"), dict):
        result = {**result, "plan_context": row["plan_context"]}
    result = safe_result(result)
    record_id = key(row["user_id"], "task-observation:" + row["task_id"])
    async def finish(session):
        if not await owner_available(db, row["user_id"], session=session) or await emergency_stopped(db, row["user_id"], session=session):
            return False
        if row.get("schedule_id") and not await db[SCHEDULES].find_one({"_id": row["schedule_id"], "user_id": row["user_id"],
                "state": "active", "revision": row["schedule_revision"]}, {"_id": 1}, session=session):
            return False
        changed = await db[TASKS].update_one(live(row), {"$set": {"status": "completed", "result": result,
            "finished_at": now(), "source_observation_id": record_id}, "$push": {"attempt_history": {"attempt": row["attempts"],
                "outcome": "completed", "at": now()}}, "$unset": {"lease_token": "", "lease_until": "", "checkpoint": ""}}, session=session)
        if changed.matched_count != 1:
            return False
        await db[MEMORY].update_one({"_id": record_id, "user_id": row["user_id"]}, {"$setOnInsert": {
            "record_id": record_id, "record_type": "system_observation", "authority": "native_saved_observation",
            "title": row["kind"], "body": "Saved-evidence review; this record grants no permission.", "result": result,
            "source": "mezan_ai_team_runtime:" + row["kind"], "task_id": row["task_id"], "created_at": now(),
            "execution_authority": False, "approval_status": "not_applicable"}}, upsert=True, session=session)
        return True
    return await transaction(db, finish)


async def fail_claim(db, row, retryable):
    retry = retryable and row["attempts"] < MAX_ATTEMPTS
    await db[TASKS].update_one(live(row), {"$set": {"status": "retry_wait" if retry else "failed",
        "error_code": "source_temporarily_unavailable" if retryable else "source_review_required",
        "next_attempt_at": now() + timedelta(seconds=min(900, 60 * 2 ** (row["attempts"] - 1))),
        "finished_at": None if retry else now()}, "$push": {"attempt_history": {"attempt": row["attempts"],
            "outcome": "retry_wait" if retry else "failed", "at": now()}}, "$unset": {"lease_token": "", "lease_until": ""}})


def retryable_native_read_timeout(error):
    """Only the two native deadline envelopes qualify for bounded retry."""
    if type(error.status_code) is not int or error.status_code != 503:
        return False
    detail = error.detail
    if not isinstance(detail, Mapping) or set(detail) != {"code"}:
        return False
    return isinstance(detail["code"], str) and detail["code"] in NATIVE_READ_TIMEOUT_CODES


async def process_claim(db, row, *, handler=None):
    if not await owner_available(db, row["user_id"]) or await emergency_stopped(db, row["user_id"]):
        await fail_claim(db, row, False)
        return False
    if row.get("schedule_id"):
        schedule = await db[SCHEDULES].find_one({"_id": row["schedule_id"], "user_id": row["user_id"], "state": "active", "revision": row["schedule_revision"]})
        if not schedule:
            await fail_claim(db, row, False)
            return False
    try:
        saved = row.get("checkpoint") or {}
        if saved.get("phase") == "read_complete" and isinstance(saved.get("result"), dict):
            result = saved["result"]
        else:
            result = await asyncio.wait_for((handler or default_handler)(db, row), timeout=30)
            if not await checkpoint(db, row, {"phase": "read_complete", "result": result}):
                return False
        return await complete(db, row, result)
    except asyncio.CancelledError:
        # Keep the lease/checkpoint. Another worker may resume only after expiry.
        raise
    except (TimeoutError, PyMongoError):
        await fail_claim(db, row, True)
    except HTTPException as error:
        await fail_claim(db, row, retryable_native_read_timeout(error))
    except Exception:
        # No provider payload, traceback, credential or customer text is stored.
        await fail_claim(db, row, False)
    return False


def validate_schedule(value):
    if not isinstance(value, dict) or set(value) - {"cadence", "interval_minutes", "hour", "minute", "weekday", "monthday"}:
        raise ValueError("schedule_invalid")
    result = {"cadence": value.get("cadence", "daily")}
    if result["cadence"] == "interval":
        interval = value.get("interval_minutes", 15)
        if type(interval) is not int or not 15 <= interval <= 43200:
            raise ValueError("schedule_interval_invalid")
        return {**result, "interval_minutes": interval}
    if result["cadence"] not in {"daily", "weekly", "monthly"}:
        raise ValueError("schedule_cadence_invalid")
    for name, default, maximum in (("hour", 7, 23), ("minute", 0, 59), ("weekday", 0, 6), ("monthday", 1, 31)):
        field = value.get(name, default)
        if type(field) is not int or not (1 if name == "monthday" else 0) <= field <= maximum:
            raise ValueError("schedule_clock_invalid")
        result[name] = field
    return result


def latest_slot(schedule, clock):
    schedule = validate_schedule(schedule)
    stamp = aware(clock)
    if schedule["cadence"] == "interval":
        seconds = schedule["interval_minutes"] * 60
        return datetime.fromtimestamp(int(stamp.timestamp()) // seconds * seconds, timezone.utc)
    local = stamp.astimezone(RIYADH)
    candidate = local.replace(hour=schedule["hour"], minute=schedule["minute"], second=0, microsecond=0)
    if schedule["cadence"] == "weekly":
        candidate -= timedelta(days=(candidate.weekday() - schedule["weekday"]) % 7)
        if candidate > local:
            candidate -= timedelta(days=7)
    elif schedule["cadence"] == "monthly":
        candidate = candidate.replace(day=min(schedule["monthday"], monthrange(candidate.year, candidate.month)[1]))
        if candidate > local:
            month = candidate.month - 1 or 12
            year = candidate.year - (candidate.month == 1)
            candidate = candidate.replace(year=year, month=month, day=min(schedule["monthday"], monthrange(year, month)[1]))
    elif candidate > local:
        candidate -= timedelta(days=1)
    return candidate.astimezone(timezone.utc)


async def save_schedule(db, owner, name, kind, schedule, args):
    if kind not in KINDS or not isinstance(name, str) or not 1 <= len(name) <= 100:
        raise ValueError("schedule_request_invalid")
    schedule, args = validate_schedule(schedule), parameters(args)
    schedule_id = key(owner, "schedule:" + name)
    content_hash = key(owner, canonical({"kind": kind, "schedule": schedule, "parameters": args}))
    row = {"_id": schedule_id, "schedule_id": schedule_id, "user_id": owner, "name": name, "kind": kind,
        "schedule": schedule, "parameters": args, "request_hash": content_hash, "revision": 1,
        "state": "pending_owner_activation", "created_at": now(), "execution_authority": False}
    try:
        await db[SCHEDULES].insert_one(row)
    except DuplicateKeyError:
        row = await db[SCHEDULES].find_one({"_id": schedule_id, "user_id": owner})
        if not row or row.get("request_hash") != content_hash:
            raise ValueError("schedule_idempotency_conflict") from None
    return {k: row[k] for k in ("schedule_id", "name", "kind", "schedule", "parameters", "revision", "state", "execution_authority")}


async def activate_schedule(db, actor, owner, schedule_id, expected_revision, active, *, session=None):
    # Called only from the owner's authenticated application route, never MCP.
    if actor.get("id") != owner or actor.get("role") != "owner":
        raise ValueError("owner_required")
    if type(active) is not bool or type(expected_revision) is not int or expected_revision < 1 or not isinstance(schedule_id, str):
        raise ValueError("schedule_request_invalid")
    async def apply(transaction):
        if not await owner_available(db, owner, session=transaction):
            raise ValueError("owner_required")
        control = {"_id": key(owner, "control"), "user_id": owner}
        if active:
            control["emergency_stop"] = {"$ne": True}
        try:
            # Serialize with stop before the schedule CAS, in the same native
            # transaction. A stale stop read alone permits write skew.
            await db[CONTROL].update_one(control, {"$set": {"activation_checked_at": now()},
                "$setOnInsert": {"emergency_stop": False}}, upsert=True, session=transaction)
        except DuplicateKeyError:
            raise ValueError("team_emergency_stop") from None
        row = await db[SCHEDULES].find_one_and_update({"_id": schedule_id, "user_id": owner, "revision": expected_revision},
            {"$set": {"state": "active" if active else "paused", "updated_at": now(), "activated_at": now() if active else None,
                      "activation_source": "owner_application"}, "$inc": {"revision": 1}}, return_document=ReturnDocument.AFTER, session=transaction)
        if not row:
            raise ValueError("schedule_revision_changed")
        return {k: row[k] for k in ("schedule_id", "state", "revision")}
    if session is not None:
        return await apply(session)
    return await transaction(db, apply)


async def enqueue_due(db, owner, *, now=None):
    if await emergency_stopped(db, owner):
        return 0
    clock = now or globals()["now"]()
    rows = await db[SCHEDULES].find({"user_id": owner, "state": "active"}, {"_id": 1, "schedule_id": 1,
        "kind": 1, "schedule": 1, "parameters": 1, "revision": 1, "created_at": 1, "activated_at": 1}).limit(100).to_list(100)
    count = 0
    for row in rows:
        slot = latest_slot(row["schedule"], clock)
        if slot < aware(row.get("activated_at") or row["created_at"]):
            continue
        await enqueue(db, owner, row["kind"], "schedule:" + row["schedule_id"] + ":" + str(row["revision"]) + ":" + slot.isoformat(),
            row["parameters"], schedule_id=row["schedule_id"], schedule_revision=row["revision"])
        count += 1
    return count


async def set_emergency_stop(db, actor, owner, stopped):
    if actor.get("id") != owner or actor.get("role") != "owner" or type(stopped) is not bool or not await owner_available(db, owner):
        raise ValueError("owner_required")
    async def apply(session):
        await db[CONTROL].update_one({"_id": key(owner, "control"), "user_id": owner}, {"$set": {
            "emergency_stop": stopped, "updated_at": now(), "source": "owner_application"}}, upsert=True, session=session)
        if stopped:
            await db[SCHEDULES].update_many({"user_id": owner, "state": "active"}, {"$set": {
                "state": "paused", "updated_at": now()}, "$inc": {"revision": 1}}, session=session)
            await db[TASKS].update_many({"user_id": owner, "status": {"$in": ["queued", "running", "retry_wait"]}},
                {"$set": {"status": "failed", "error_code": "owner_emergency_stop", "finished_at": now()},
                 "$unset": {"lease_token": "", "lease_until": ""}}, session=session)
        return {"emergency_stop": stopped, "automatic_schedule_resume": False, "provider_changed": False}
    return await transaction(db, apply)


def _pick(value, names):
    return {name: value[name] for name in names if name in value}


# Preserve the canonical narrow margin independently of net profit, CPA and
# execution readiness. Native per-order/journal proof payloads stay excluded.
NATIVE_MARGIN_FIELDS = (
    "order_margin_before_shared_operating_expenses_sar",
    "known_order_margin_before_shared_operating_expenses_subtotal_sar",
    "order_margin_after_ads_before_unallocated_expenses_sar",
    "native_order_margin_complete", "margin_scope", "margin_source_contract",
    "margin_missing_data", "expense_coverage_gaps",
)


async def _saved_report(db, row):
    from operational_finance_read_model import configured_identity
    from mezan_mcp.ads_decision_read import invoke
    identity = configured_identity()
    if identity.tenant_id != row["user_id"]:
        raise ValueError("task_owner_binding_mismatch")
    kind = row["kind"]
    tool = {"saved_budget_review": "mezan_ads_budget_monitor", "saved_finance_review": "mezan_business_profitability",
        "saved_campaign_review": "mezan_campaign_profitability"}[kind]
    arguments = {} if kind == "saved_budget_review" else review_period(row.get("parameters") or {})
    if kind == "saved_campaign_review":
        arguments["limit"] = 5
    result = await invoke(db, tool, identity, arguments)
    compact = {"source": tool, "observed_at": result.get("generated_at"), "requested_period": {k: v for k, v in arguments.items() if k != "limit"},
        "provider_writes": False, "paid_model_calls": False, "balance_recalculated": False,
        **_pick(result, ("period", "currency", "timezone", "day", "release", "source_consistency", "complete", "unknown_is_zero", "source_gaps", "gaps", "read_budget"))}
    compact["sources"] = [_pick(source, ("source", "records_read", "last_source_update", "read_at", "freshness_basis", "consistency", "source_as_of", "observed_at", "scope"))
        for source in (result.get("sources") or [])[:64] if isinstance(source, dict)]
    if kind == "saved_budget_review":
        compact.update(_pick(result, ("total_spend_sar", "known_subtotal_sar", "daily_cap_sar", "remaining_sar", "alerts", "forecast_end_of_day_sar", "forecast_method", "as_of", "source_contract")))
    elif kind == "saved_finance_review":
        compact.update(_pick(result, ("confirmed_orders", "pending_orders", "cancelled_orders", "refunded_orders", "confirmed_sales_sar", "sales_ex_vat_sar", "sales_vat_sar",
            "cost_of_goods_sar", "gross_profit_sar", "shipping_cost_sar", "payment_fees_sar", "product_cost_includes_customization_packaging",
            "salaries_sar", "rentals_sar", "subscriptions_and_renewals_sar", "fixed_expenses_sar", "variable_order_costs_sar", "operating_expenses_sar",
            "contribution_before_ads_sar", "contribution_after_ads_sar", "advertising_spend_sar", "operating_profit_known_scope_sar", "net_profit_sar",
            "daily_break_even_sales_before_ads_sar", "monthly_break_even_sales_before_ads_sar", "break_even_basis", "average_order_value_sar",
            "average_profit_before_ads_per_order_sar", "known_confirmed_profit_subtotal_sar", "month_end_profit_forecast_sar", "available_experiment_budget_sar",
            "expense_allocation", "revenue_basis", "missing_data", *NATIVE_MARGIN_FIELDS)))
    else:
        compact.update(_pick(result, ("level", "total_entities", "next_offset", "attribution_coverage", "platform_vs_salla", "source_contract")))
        compact["items"] = []
        for campaign in (result.get("items") or [])[:5]:
            item = _pick(campaign, ("platform", "account_id", "campaign_id", "group_id", "ad_id", "level", "spend_sar", "profit_before_advertising_sar",
                "profit_after_advertising_sar", "cost_per_confirmed_order_sar", "customer_acquisition_cost_sar", "roas", "roi", "conversion_rate",
                "conversion_rate_basis", "complete", "eligible_to_scale", "scale_eligibility_basis", "profitability_status", "gaps", "as_of", *NATIVE_MARGIN_FIELDS))
            item["salla"] = _pick(campaign.get("salla") or {}, ("confirmed_orders", "pending_orders", "cancelled_orders", "refunded_orders", "revenue_sar", "revenue_ex_vat_sar", "product_cost_sar", "execution_cost_sar", "source"))
            compact["items"].append(item)
        compact["coverage"] = "bounded_campaign_page_follow_native_tool_next_offset_for_remaining_entities"
    return safe_result(compact)


async def default_handler(db, row):
    owner = row["user_id"]
    if row["kind"] in {"saved_budget_review", "saved_campaign_review", "saved_finance_review"}:
        return await _saved_report(db, row)
    if row["kind"] == "saved_inventory_review":
        from mezan_mcp import inventory_read
        native = await db[inventory_read.COLLECTION].find_one({"_id": owner, "owner_id": owner},
            {"ready": 1, "update_state": 1, "last_error_code": 1}, max_time_ms=1000) or {}
        ready = native.get("ready") or {}
        return {"source": inventory_read.COLLECTION, "observed_at": ready.get("observed_at"),
            "generation": ready.get("generation"), "update_state": native.get("update_state"),
            "last_error_code": native.get("last_error_code"), "complete": False, "stock_refresh_started": False}
    if row["kind"] != "team_digest":
        raise ValueError("task_kind_not_allowed")
    tasks = await db[TASKS].find({"user_id": owner, "status": {"$in": ["failed", "retry_wait", "queued", "running"]}},
        {"status": 1}).limit(100).to_list(100)
    return {"source": TASKS, "observed_at": now().isoformat(), "task_status_counts": {
        name: sum(task.get("status") == name for task in tasks) for name in ("queued", "running", "retry_wait", "failed")},
        "complete": len(tasks) < 100, "provider_writes": False, "paid_model_calls": False}


async def run(db):
    from operational_finance_read_model import configured_identity
    identity = configured_identity()
    owner = identity.tenant_id
    _capture_saved_review_context(identity, owner)
    while worker_enabled():
        try:
            if await owner_available(db, owner):
                await enqueue_due(db, owner)
                from mezan_ai_team_plans import catch_up_operational_events
                await catch_up_operational_events(db, owner)
                row = await claim_next(db, owner)
                if row:
                    await process_claim(db, row)
        except asyncio.CancelledError:
            raise
        except Exception:
            # No exception text from source systems enters logs or memory.
            pass
        await asyncio.sleep(30)


async def start_worker(db):
    if not worker_enabled():
        return None
    await ensure_indexes(db)
    return asyncio.create_task(run(db), name="mezan-ai-team-saved-evidence")
