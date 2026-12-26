"""Durable deterministic team work; no model, provider or accounting executor.

Existing Campaign AI shadow jobs remain the only owner of explicit paid analysis.
This queue handles saved-evidence reviews and digests, under opt-in owner schedules.
"""
from __future__ import annotations

import asyncio
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import uuid
from zoneinfo import ZoneInfo

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

TASKS = "mezan_ai_team_tasks_v1"
MEMORY = "mezan_ai_team_memory_v1"
SCHEDULES = "mezan_ai_team_schedules_v1"
CONTROL = "mezan_ai_team_control_v1"
KINDS = frozenset({"team_digest", "saved_budget_review", "saved_finance_review", "saved_inventory_review", "saved_campaign_review"})
MAX_ATTEMPTS = 3
LEASE_SECONDS = 60
RIYADH = ZoneInfo("Asia/Riyadh")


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
    if not isinstance(value, dict) or set(value) - {"days"}:
        raise ValueError("task_parameters_invalid")
    days = value.get("days", 1)
    if type(days) is not int or not 1 <= days <= 31:
        raise ValueError("task_parameters_invalid")
    return {"days": days}


def safe_result(value):
    from mezan_mcp.security import sanitize_output
    if not isinstance(value, dict):
        raise ValueError("task_result_invalid")
    result = sanitize_output(json_value(value))
    if len(canonical(result).encode()) > 32768:
        raise ValueError("task_result_capacity")
    return result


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
        "finished_at", "next_attempt_at", "error_code", "schedule_id", "source_observation_id", "attempt_history")}
    result.update({"provider_writes": False, "paid_model_calls": False})
    if isinstance(row.get("result"), dict):
        result["result"] = safe_result(row["result"])
    return safe_result(result)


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
        await db[TASKS].insert_one(row, session=session)
        return public_task(row)
    async with await db.client.start_session() as session:
        return await session.with_transaction(save, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority", j=True))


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
    async with await db.client.start_session() as session:
        return await session.with_transaction(finish, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority", j=True))


async def fail_claim(db, row, retryable):
    retry = retryable and row["attempts"] < MAX_ATTEMPTS
    await db[TASKS].update_one(live(row), {"$set": {"status": "retry_wait" if retry else "failed",
        "error_code": "source_temporarily_unavailable" if retryable else "source_review_required",
        "next_attempt_at": now() + timedelta(seconds=min(900, 60 * 2 ** (row["attempts"] - 1))),
        "finished_at": None if retry else now()}, "$push": {"attempt_history": {"attempt": row["attempts"],
            "outcome": "retry_wait" if retry else "failed", "at": now()}}, "$unset": {"lease_token": "", "lease_until": ""}})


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


async def activate_schedule(db, actor, owner, schedule_id, expected_revision, active):
    # Called only from the owner's authenticated application route, never MCP.
    if actor.get("id") != owner or actor.get("role") != "owner" or not await owner_available(db, owner):
        raise ValueError("owner_required")
    if type(active) is not bool or type(expected_revision) is not int:
        raise ValueError("schedule_request_invalid")
    if active and await emergency_stopped(db, owner):
        raise ValueError("team_emergency_stop")
    row = await db[SCHEDULES].find_one_and_update({"_id": schedule_id, "user_id": owner, "revision": expected_revision},
        {"$set": {"state": "active" if active else "paused", "updated_at": now(), "activated_at": now() if active else None,
                  "activation_source": "owner_application"}, "$inc": {"revision": 1}}, return_document=ReturnDocument.AFTER)
    if not row:
        raise ValueError("schedule_revision_changed")
    return {k: row[k] for k in ("schedule_id", "state", "revision")}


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
    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority", j=True))


async def default_handler(db, row):
    owner = row["user_id"]
    if row["kind"] == "saved_budget_review":
        from operational_finance_read_model import configured_identity
        from mezan_mcp.ads_decision_read import invoke
        identity = configured_identity()
        if identity.tenant_id != owner:
            raise ValueError("task_owner_binding_mismatch")
        result = await invoke(db, "mezan_ads_budget_monitor", identity, {})
        return {"source": "mezan_ads_budget_monitor", "observed_at": result.get("generated_at"),
            **{k: result.get(k) for k in ("total_spend_sar", "known_subtotal_sar", "daily_cap_sar", "remaining_sar", "alerts", "complete")}}
    if row["kind"] == "saved_campaign_review":
        from campaign_ai_shadow_jobs import read_status
        status = await read_status(db, owner)
        return {"source": "campaign_ai_shadow_jobs", "observed_at": now().isoformat(), "job": status.get("job"),
            "stale": status.get("stale"), "complete": False, "paid_analysis_started": False}
    if row["kind"] == "saved_finance_review":
        state = await db["operational_balance_states_v1"].find_one({"_id": owner, "owner_id": owner},
            {"revision": 1, "status": 1, "engine.as_of": 1}, max_time_ms=1000) or {}
        return {"source": "operational_balance_states_v1:header", "source_revision": state.get("revision"),
            "source_as_of": (state.get("engine") or {}).get("as_of"), "source_status": state.get("status"),
            "complete": False, "balance_recalculated": False}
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
    owner = configured_identity().tenant_id
    while worker_enabled():
        try:
            if await owner_available(db, owner):
                await enqueue_due(db, owner)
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
