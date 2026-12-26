"""Disposable Mongo proofs for durable, free deterministic team jobs."""
import asyncio
from datetime import datetime, timedelta, timezone
import uuid

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from tests.test_google_ads_management import mongo_uri
import mezan_ai_team_runtime as runtime


@pytest_asyncio.fixture
async def db(mongo_uri):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "ai_team_runtime_test_" + uuid.uuid4().hex
    result = client[name]
    await runtime.ensure_indexes(result)
    await result.users.insert_many([{"id": "owner-a", "role": "owner"}, {"id": "owner-b", "role": "owner"}])
    yield result
    await client.drop_database(name)
    client.close()


@pytest.mark.asyncio
async def test_enqueue_is_idempotent_and_does_not_dispatch_provider_work(db):
    a, b = await asyncio.gather(*[runtime.enqueue(db, "owner-a", "saved_budget_review", "same-request", {"days": 1}) for _ in range(2)])
    assert a["task_id"] == b["task_id"]
    assert await db[runtime.TASKS].count_documents({"user_id": "owner-a"}) == 1
    with pytest.raises(ValueError, match="idempotency_conflict"):
        await runtime.enqueue(db, "owner-a", "saved_budget_review", "same-request", {"days": 2})
    with pytest.raises(ValueError, match="kind_not_allowed"):
        await runtime.enqueue(db, "owner-a", "launch_campaign", "other-request", {})
    assert a["status"] == "queued"


@pytest.mark.asyncio
async def test_one_claim_and_expired_attempt_resumes_saved_checkpoint(db):
    queued = await runtime.enqueue(db, "owner-a", "team_digest", "resume-test", {})
    claims = await asyncio.gather(runtime.claim_next(db, "owner-a"), runtime.claim_next(db, "owner-a"))
    assert sum(row is not None for row in claims) == 1
    first = next(row for row in claims if row)
    await runtime.checkpoint(db, first, {"phase": "read_complete", "result": {"source": "native_saved", "complete": False}})
    await db[runtime.TASKS].update_one({"task_id": queued["task_id"]}, {"$set": {"lease_until": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    second = await runtime.claim_next(db, "owner-a")
    assert second["lease_token"] != first["lease_token"]
    assert second["attempts"] == 2
    assert second["checkpoint"]["result"]["source"] == "native_saved"
    assert await runtime.complete(db, first, {"source": "wrong"}) is False
    assert await runtime.process_claim(db, second, handler=lambda *_: pytest.fail("saved checkpoint must be reused")) is True
    stored = await db[runtime.TASKS].find_one({"task_id": queued["task_id"]})
    assert stored["status"] == "completed"
    assert await db[runtime.MEMORY].count_documents({"user_id": "owner-a", "record_type": "system_observation"}) == 1


@pytest.mark.asyncio
async def test_retry_backoff_and_owner_revocation_prevent_work(db):
    await runtime.enqueue(db, "owner-a", "team_digest", "retry-test", {})
    row = await runtime.claim_next(db, "owner-a")
    async def transient(_db, _row):
        raise TimeoutError("private text must not be saved")
    assert await runtime.process_claim(db, row, handler=transient) is False
    stored = await db[runtime.TASKS].find_one({"_id": row["_id"]})
    assert stored["status"] == "retry_wait"
    assert stored["error_code"] == "source_temporarily_unavailable"
    assert "private" not in repr(stored)
    assert await runtime.claim_next(db, "owner-a") is None
    await db.users.update_one({"id": "owner-a"}, {"$set": {"disabled": True}})
    await db[runtime.TASKS].update_one({"_id": row["_id"]}, {"$set": {"next_attempt_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert await runtime.claim_next(db, "owner-a") is None


@pytest.mark.asyncio
async def test_schedules_require_owner_activation_and_do_not_queue_duplicate_slots(db):
    schedule = await runtime.save_schedule(db, "owner-a", "budget-quarter-hour", "saved_budget_review", {"cadence": "interval", "interval_minutes": 15}, {"days": 1})
    now = datetime.now(timezone.utc)
    assert schedule["state"] == "pending_owner_activation"
    assert await runtime.enqueue_due(db, "owner-a", now=now) == 0
    with pytest.raises(ValueError, match="owner_required"):
        await runtime.activate_schedule(db, {"id": "staff", "role": "employee"}, "owner-a", schedule["schedule_id"], 1, True)
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", schedule["schedule_id"], 1, True)
    await runtime.enqueue_due(db, "owner-a", now=now + timedelta(minutes=16))
    await runtime.enqueue_due(db, "owner-a", now=now + timedelta(minutes=16))
    assert await db[runtime.TASKS].count_documents({"user_id": "owner-a"}) == 1
    stored = await db[runtime.SCHEDULES].find_one({"schedule_id": schedule["schedule_id"]})
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", schedule["schedule_id"], stored["revision"], False)
    assert await runtime.enqueue_due(db, "owner-a", now=now + timedelta(hours=1)) == 0


@pytest.mark.asyncio
async def test_owner_and_other_jobs_are_isolated(db):
    await runtime.enqueue(db, "owner-b", "team_digest", "foreign-job", {})
    assert await runtime.claim_next(db, "owner-a") is None
    row = await runtime.claim_next(db, "owner-b")
    assert row["user_id"] == "owner-b"
    assert (await runtime.task_get(db, "owner-a", row["task_id"])) is None


@pytest.mark.asyncio
async def test_paused_schedule_fences_inflight_observation_commit(db):
    plan = await runtime.save_schedule(db, "owner-a", "inflight-digest", "team_digest", {"cadence": "interval", "interval_minutes": 15}, {})
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", plan["schedule_id"], 1, True)
    await runtime.enqueue_due(db, "owner-a", now=datetime.now(timezone.utc) + timedelta(minutes=16))
    row = await runtime.claim_next(db, "owner-a")
    assert row is not None
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", plan["schedule_id"], 2, False)
    assert await runtime.complete(db, row, {"source": "saved", "complete": True}) is False
    assert await db[runtime.MEMORY].count_documents({"user_id": "owner-a"}) == 0


@pytest.mark.asyncio
async def test_default_digest_has_no_provider_calls_and_public_result_is_json_safe(db):
    task = await runtime.enqueue(db, "owner-a", "team_digest", "native-digest-test", {})
    row = await runtime.claim_next(db, "owner-a")
    assert await runtime.process_claim(db, row) is True
    result = await runtime.task_get(db, "owner-a", task["task_id"])
    assert result["result"]["source"] == runtime.TASKS
    assert result["result"]["paid_model_calls"] is False
    import json
    json.dumps(result, allow_nan=False)
    assert result["attempt_history"][0]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_emergency_stop_fences_enqueues_claims_and_running_commits(db):
    await runtime.enqueue(db, "owner-a", "team_digest", "stop-inflight-test", {})
    row = await runtime.claim_next(db, "owner-a")
    await runtime.set_emergency_stop(db, {"id": "owner-a", "role": "owner"}, "owner-a", True)
    with pytest.raises(ValueError, match="emergency_stop"):
        await runtime.enqueue(db, "owner-a", "team_digest", "stopped-new-task", {})
    assert await runtime.claim_next(db, "owner-a") is None
    assert await runtime.complete(db, row, {"source": "saved"}) is False
    assert await db[runtime.MEMORY].count_documents({"user_id": "owner-a"}) == 0
    await runtime.set_emergency_stop(db, {"id": "owner-a", "role": "owner"}, "owner-a", False)
    assert (await runtime.enqueue(db, "owner-a", "team_digest", "resumed-new-task", {}))["status"] == "queued"


def test_daily_schedule_runs_at_riyadh_clock():
    schedule = {"cadence": "daily", "hour": 7, "minute": 0}
    stamp = runtime.latest_slot(schedule, datetime(2026, 12, 26, 4, 1, tzinfo=timezone.utc))
    assert stamp.isoformat() == "2026-12-26T04:00:00+00:00"
