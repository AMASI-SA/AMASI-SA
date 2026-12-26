"""Native default plans and restart/approval fences on disposable Mongo."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import uuid

from fastapi import FastAPI
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from mezan_mcp import finance_read
import mezan_ai_team_runtime as runtime
import mezan_ai_team_plans as plans

OWNER = "plan-owner"
ACTOR = {"id": OWNER, "role": "owner"}


@pytest_asyncio.fixture
async def db(monkeypatch, mongo_uri):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "ai_team_plans_test_" + uuid.uuid4().hex
    data = client[name]
    await runtime.ensure_indexes(data)
    await data.users.insert_many([ACTOR, {"id": "other-owner", "role": "owner"}])
    monkeypatch.setenv("MEZAN_AI_TEAM_WORKER_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", "https://plan.example.test/")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1,
        "issuer": "https://plan.example.test/", "subject": "plan-subject", "tenant_id": OWNER, "actor_id": OWNER, "enabled": True}))
    monkeypatch.setattr(finance_read, "release_identity", lambda: {"release_id": "rg5-" + "a" * 64, "source_git_sha": "b" * 40})
    yield data
    await client.drop_database(name)
    client.close()


def selected(plan, *entry_ids):
    return {entry["schedule_id"]: entry["schedule_revision"] for entry in plan["entries"] if entry["entry_id"] in entry_ids}


@pytest.mark.asyncio
async def test_preparation_persists_only_seven_supported_pending_schedules_and_is_idempotent(db):
    first, second = await asyncio.gather(plans.prepare_default_plan(db, ACTOR, OWNER), plans.prepare_default_plan(db, ACTOR, OWNER))
    assert first["plan_id"] == second["plan_id"] and first["revision"] == second["revision"] == 1
    assert len(first["entries"]) == 7 and len(first["owner_review_items"]) == 7
    assert await db[runtime.SCHEDULES].count_documents({"user_id": OWNER, "state": "pending_owner_activation"}) == 7
    assert await db[runtime.TASKS].count_documents({}) == 0
    assert all(item["queueable"] is False for item in first["owner_review_items"])
    morning = next(item for item in first["entries"] if item["entry_id"] == "yesterday_07")
    assert morning["parameters"]["period_mode"] == "yesterday"
    assert runtime.latest_slot(morning["schedule"], datetime(2026, 12, 26, 4, 1, tzinfo=timezone.utc)).hour == 4
    native = await db[runtime.SCHEDULES].find_one({"schedule_id": morning["schedule_id"]})
    assert native["plan_context"]["source_spec"] == "AMASI-AI-MANAGEMENT-20261226"
    assert native["plan_context"]["timezone"] == "Asia/Riyadh"
    assert first["advertising_authority_changed"] is False


@pytest.mark.asyncio
async def test_exact_selection_activation_is_atomic_and_retries_do_not_reactivate(db):
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    choices = selected(plan, "budget_15m", "finance_13")
    activated = await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=choices)
    repeated = await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=choices)
    assert activated["revision"] == repeated["revision"] == 2
    assert repeated["idempotent_replay"] is True
    assert await db[runtime.SCHEDULES].count_documents({"user_id": OWNER, "state": "active"}) == 2
    assert all(row["revision"] == 2 for row in await db[runtime.SCHEDULES].find({"state": "active"}).to_list(10))
    assert await db[runtime.TASKS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_runtime_stop_policy_and_stale_revision_block_activation_without_partial_changes(db, monkeypatch):
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    choices = selected(plan, "budget_15m", "finance_13")
    monkeypatch.setenv("MEZAN_AI_TEAM_WORKER_ENABLED", "false")
    with pytest.raises(ValueError, match="runtime_not_ready"):
        await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=choices)
    monkeypatch.setenv("MEZAN_AI_TEAM_WORKER_ENABLED", "true")
    bad = dict(choices)
    bad[next(iter(bad))] = 99
    with pytest.raises(ValueError, match="revision_changed"):
        await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=bad)
    assert await db[runtime.SCHEDULES].count_documents({"state": "active"}) == 0
    await runtime.set_emergency_stop(db, ACTOR, OWNER, True)
    with pytest.raises(ValueError, match="emergency_stop"):
        await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=choices)


@pytest.mark.asyncio
async def test_restart_and_repeated_due_checks_preserve_existing_native_task_identity(db, mongo_uri):
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=selected(plan, "budget_15m"))
    clock = datetime.now(timezone.utc) + timedelta(minutes=16)
    await runtime.enqueue_due(db, OWNER, now=clock)
    task = await db[runtime.TASKS].find_one({"user_id": OWNER})
    await db[runtime.TASKS].update_one({"_id": task["_id"]}, {"$set": {"status": "completed"}})
    fresh = AsyncIOMotorClient(mongo_uri)
    try:
        await runtime.enqueue_due(fresh[db.name], OWNER, now=clock)
        assert await db[runtime.TASKS].count_documents({"user_id": OWNER}) == 1
        assert (await db[runtime.TASKS].find_one({"user_id": OWNER}))["task_id"] == task["task_id"]
    finally:
        fresh.close()


@pytest.mark.asyncio
async def test_operational_event_catch_up_is_coalesced_and_never_runs_for_unapproved_plans(db):
    await db["operational_balance_states_v1"].insert_one({"_id": OWNER, "owner_id": OWNER, "revision": 1, "status": "active"})
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    clock = datetime.now(timezone.utc)
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock) == 0
    await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=selected(plan, "finance_13"), enable_event_catch_up=True)
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(seconds=1)) == 1
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(seconds=2)) == 0
    await db["operational_balance_states_v1"].update_one({"_id": OWNER}, {"$set": {"revision": 2}})
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(seconds=3)) == 0
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(minutes=16)) == 1
    assert await db[runtime.TASKS].count_documents({"user_id": OWNER}) == 2
    await runtime.set_emergency_stop(db, ACTOR, OWNER, True)
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(hours=1)) == 0


@pytest.mark.asyncio
async def test_plan_routes_require_actual_owner_and_reject_arbitrary_activation_fields(db):
    actor = dict(ACTOR)
    async def auth(_request):
        return actor
    app = FastAPI()
    app.include_router(plans.make_team_plan_router(db, auth_dependency=auth))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        actor.update(id="staff", role="employee")
        assert (await client.post("/ai-management/team/default-plan/prepare", json={})).status_code == 403
        actor.update(ACTOR)
        prepared = await client.post("/ai-management/team/default-plan/prepare", json={})
        assert prepared.status_code == 200
        bad = await client.post("/ai-management/team/default-plan/activate", json={"expected_plan_revision": 1,
            "selections": [], "provider_action": "launch_campaign"})
        assert bad.status_code == 422
        assert await db[runtime.TASKS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_target_changes_require_a_new_review_and_do_not_rewrite_running_context(db):
    from ai_management_routes import DEFAULT_GOALS, SETTINGS
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    choices = selected(plan, "finance_13")
    active = await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=choices)
    sid = next(iter(choices))
    before = await db[runtime.SCHEDULES].find_one({"_id": sid})
    goals = {**DEFAULT_GOALS, "ramadan_sales_goal_sar": 3000000}
    await db[SETTINGS].insert_one({"_id": OWNER, "user_id": OWNER, "revision": 1, "goals": goals,
        "owner_email": "private@example.test", "notes": "private customer detail"})
    with pytest.raises(ValueError, match="goal_policy_changed"):
        await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=2, selections={sid: 2})
    refreshed = await plans.prepare_default_plan(db, ACTOR, OWNER)
    assert refreshed["revision"] == active["revision"] + 1
    assert refreshed["goal_policy"]["goals"]["ramadan_sales_goal_sar"] == 3000000
    after = await db[runtime.SCHEDULES].find_one({"_id": sid})
    assert after["plan_context"] == before["plan_context"] and after["revision"] == before["revision"] == 2
    assert "private" not in repr(refreshed)
    assert await db[runtime.TASKS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_event_crash_replay_uses_native_task_once_and_keeps_later_source_change(db, monkeypatch):
    await db["operational_balance_states_v1"].insert_one({"_id": OWNER, "owner_id": OWNER, "revision": 1})
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=selected(plan, "finance_13"), enable_event_catch_up=True)
    clock = datetime.now(timezone.utc)
    native_enqueue = runtime.enqueue
    async def crash_after_durable_enqueue(*args, **kwargs):
        await native_enqueue(*args, **kwargs)
        raise TimeoutError("simulated interrupted cursor completion")
    monkeypatch.setattr(runtime, "enqueue", crash_after_durable_enqueue)
    with pytest.raises(TimeoutError):
        await plans.catch_up_operational_events(db, OWNER, clock=clock)
    assert await db[runtime.TASKS].count_documents({}) == 1
    await db["operational_balance_states_v1"].update_one({"_id": OWNER}, {"$set": {"revision": 2}})
    monkeypatch.setattr(runtime, "enqueue", native_enqueue)
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(seconds=1)) == 1
    assert await db[runtime.TASKS].count_documents({}) == 1
    assert await plans.catch_up_operational_events(db, OWNER, clock=clock + timedelta(minutes=16)) == 1
    assert await db[runtime.TASKS].count_documents({}) == 2
    assert "simulated" not in repr(await db[plans.PLANS].find({}).to_list(20))


@pytest.mark.asyncio
async def test_concurrent_event_checks_and_long_restart_do_not_backfill_old_executions(db):
    await db["operational_balance_states_v1"].insert_one({"_id": OWNER, "owner_id": OWNER, "revision": 1})
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=selected(plan, "finance_13"), enable_event_catch_up=True)
    clock = datetime.now(timezone.utc)
    counts = await asyncio.gather(*(plans.catch_up_operational_events(db, OWNER, clock=clock) for _ in range(3)))
    assert sum(counts) == 1 and await db[runtime.TASKS].count_documents({}) == 1
    later = clock + timedelta(days=14)
    await runtime.enqueue_due(db, OWNER, now=later)
    assert await db[runtime.TASKS].count_documents({}) == 2
    await runtime.enqueue_due(db, OWNER, now=later)
    assert await db[runtime.TASKS].count_documents({}) == 2


@pytest.mark.asyncio
async def test_tenant_scope_and_stored_owner_revocation_block_all_plan_mutations(db):
    with pytest.raises(ValueError, match="owner_required"):
        await plans.prepare_default_plan(db, ACTOR, "other-owner")
    assert await db[plans.PLANS].count_documents({}) == 0
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
    with pytest.raises(ValueError, match="owner_required"):
        await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections=selected(plan, "finance_13"))
    assert await db[runtime.SCHEDULES].count_documents({"state": "active"}) == 0


@pytest.mark.asyncio
async def test_exact_native_parameters_are_revalidated_and_task_context_survives_later_review(db):
    from ai_management_routes import DEFAULT_GOALS, SETTINGS
    plan = await plans.prepare_default_plan(db, ACTOR, OWNER)
    budget_sid = next(iter(selected(plan, "budget_15m")))
    await db[runtime.SCHEDULES].update_one({"_id": budget_sid}, {"$set": {"parameters": {"days": 31}}})
    with pytest.raises(ValueError, match="revision_changed"):
        await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections={budget_sid: 1})
    assert await db[runtime.SCHEDULES].count_documents({"state": "active"}) == 0
    digest_sid = next(iter(selected(plan, "digest_23")))
    await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=1, selections={digest_sid: 1})
    task = await runtime.enqueue(db, OWNER, "team_digest", "native-plan-context-test", {"days": 1, "period_mode": "today"},
        schedule_id=digest_sid, schedule_revision=2)
    claim = await runtime.claim_next(db, OWNER)
    assert await runtime.process_claim(db, claim) is True
    await db[SETTINGS].insert_one({"_id": OWNER, "user_id": OWNER, "revision": 1, "goals": {**DEFAULT_GOALS, "daily_ads_cap_sar": 10000}})
    newer = await plans.prepare_default_plan(db, ACTOR, OWNER)
    await plans.activate_selected_plan(db, ACTOR, OWNER, expected_plan_revision=newer["revision"], selections={digest_sid: 2})
    saved = await runtime.task_get(db, OWNER, task["task_id"])
    assert saved["result"]["plan_context"]["goal_policy"]["revision"] == saved["plan_context"]["goal_policy"]["revision"] == 0
    observation = await db[runtime.MEMORY].find_one({"task_id": task["task_id"]})
    assert observation["result"]["plan_context"]["source_spec"] == plans.SOURCE_SPEC
    assert observation["result"]["plan_context"]["goal_policy"]["goals"]["daily_ads_cap_sar"] == 15000
