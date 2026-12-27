"""Real owner binding and append-only memory scope/provenance checks."""
from copy import deepcopy
import json
import uuid

from fastapi import HTTPException
from fastapi import FastAPI, APIRouter
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from mezan_mcp import ai_team, finance_read
from mezan_mcp.gateway import _tool
from mezan_mcp.security import Principal
import mezan_ai_team_runtime as runtime

OWNER = "memory-owner"
ISSUER = "https://memory.example.test/"


@pytest_asyncio.fixture
async def h(monkeypatch, mongo_uri):
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", ISSUER)
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1, "issuer": ISSUER,
        "subject": "memory-subject", "tenant_id": OWNER, "actor_id": OWNER, "enabled": True}))
    monkeypatch.setattr(finance_read, "release_identity", lambda: {"release_id": "rg5-" + "a" * 64, "source_git_sha": "b" * 40})
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "ai_team_mcp_test_" + uuid.uuid4().hex
    db = client[name]
    await runtime.ensure_indexes(db)
    await db.users.insert_one({"id": OWNER, "role": "owner"})
    principal = Principal("memory-subject", OWNER, frozenset({"mezan:read", finance_read.SCOPE, ai_team.WRITE_SCOPE}))
    class Harness:
        async def call(self, tool_name, **arguments):
            return await ai_team.invoke(db, tool_name, principal, arguments)
    helper = Harness()
    helper.db, helper.principal = db, principal
    yield helper
    await client.drop_database(name)
    client.close()


def request(**changes):
    return {"record_type": "lesson", "title": "Product trial", "body": "Review the actual margin before repetition.",
        "product_id": "AMS11509", "campaign_id": "campaign-1", "platform": "snapchat", "idempotency_key": "same-memory-request", **changes}


def test_write_tools_are_opt_in_and_scope_annotated(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", "false")
    tools = ai_team.descriptors(_tool)
    assert len(tools) == 7
    assert all(tool["annotations"]["readOnlyHint"] for tool in tools)
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", "true")
    tools = ai_team.descriptors(_tool)
    assert len(tools) == 10
    writes = [tool for tool in tools if tool["name"] in ai_team.WRITE_NAMES]
    assert len(writes) == 3
    assert all(tool["annotations"]["readOnlyHint"] is False and ai_team.WRITE_SCOPE in tool["securitySchemes"][0]["scopes"] for tool in writes)


@pytest.mark.asyncio
async def test_memory_save_is_idempotent_safe_and_never_approved_authority(h):
    saved = await h.call("mezan_ai_memory_save", **request(body="Email buyer@example.test, phone 0551234567, access_token=privateValue, sk-testCredential0123456789"))
    same = await h.call("mezan_ai_memory_save", **request(body="Email buyer@example.test, phone 0551234567, access_token=privateValue, sk-testCredential0123456789"))
    assert saved["record"]["record_id"] == same["record"]["record_id"]
    assert saved["record"]["authority"] == "agent_suggestion"
    assert saved["record"]["execution_authority"] is False
    assert "privateValue" not in repr(saved) and "buyer@example.test" not in repr(saved) and "0551234567" not in repr(saved)
    stored = await h.db[runtime.MEMORY].find_one({"user_id": OWNER})
    assert "buyer@example.test" not in repr(stored) and "sk-testCredential0123456789" not in repr(stored)
    assert await h.db[runtime.MEMORY].count_documents({"user_id": OWNER}) == 1
    with pytest.raises(ValueError, match="idempotency_conflict"):
        await h.call("mezan_ai_memory_save", **request(body="Changed content under the same key."))


@pytest.mark.asyncio
async def test_agents_cannot_promote_owner_instructions_or_native_facts(h):
    for kind in ("owner_instruction", "system_observation"):
        with pytest.raises(ValueError, match="record_type"):
            await h.call("mezan_ai_memory_save", **request(record_type=kind))
    with pytest.raises(ValueError, match="Unsupported"):
        await h.call("mezan_ai_memory_save", **request(approval_status="approved"))
    assert await h.db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_scope_required_before_memory_write(h, monkeypatch):
    read_only = Principal(h.principal.subject, OWNER, frozenset({"mezan:read", finance_read.SCOPE}))
    with pytest.raises(HTTPException) as error:
        await ai_team.invoke(h.db, "mezan_ai_memory_save", read_only, request())
    assert error.value.status_code == 403
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", "false")
    with pytest.raises(HTTPException):
        await h.call("mezan_ai_memory_save", **request())
    assert await h.db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_tenant_get_and_literal_search_never_show_other_owner(h):
    row = (await h.call("mezan_ai_memory_save", **request(title="Trial [gold]")))["record"]
    await h.db[runtime.MEMORY].insert_one({"_id": "foreign", "record_id": "foreign", "user_id": "other", "title": "foreign-private", "body": "foreign"})
    assert (await h.call("mezan_ai_memory_get", record_id=row["record_id"]))["record"]["record_id"] == row["record_id"]
    assert (await h.call("mezan_ai_memory_get", record_id="foreign"))["record"] is None
    result = await h.call("mezan_ai_memory_search", query="[gold]", product_id="AMS11509")
    assert len(result["records"]) == 1
    assert (await h.call("mezan_ai_memory_search", query=".*"))["records"] == []
    assert "foreign-private" not in repr(result)


@pytest.mark.asyncio
async def test_read_native_histories_without_creating_parallel_decision_or_execution_rows(h):
    await h.db[ai_team.RECOMMENDATIONS].insert_one({"user_id": OWNER, "snapshot_id": "native-snapshot", "generated_at": "2026-12-26T00:00:00+00:00",
        "execution_targets": {"secret": "never-return"}, "recommendations": [{"recommendation_id": "native-rec", "action": "pause", "reason": "Review losses",
        "provider": "google", "entity_id": "21040415473", "access_token": "never-return"}]})
    await h.db[ai_team.EXECUTIONS].insert_one({"user_id": OWNER, "execution_id": "native-exec", "status": "verification_required", "started_at": "2026-12-26T00:00:00+00:00", "provider_payload": "never-return"})
    before = await h.db.list_collection_names()
    decisions = await h.call("mezan_ai_decisions_history")
    assert decisions["records"][0]["recommendations"][0]["recommendation_id"] == "native-rec"
    assert "never-return" not in repr(decisions)
    activity = await h.call("mezan_ai_team_activity")
    assert activity["native_executions"][0]["status"] == "verification_required"
    assert "never-return" not in repr(activity)
    assert sorted(await h.db.list_collection_names()) == sorted(before)
    assert await h.db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_task_enqueue_cannot_request_paid_analysis_or_provider_execute(h):
    result = await h.call("mezan_ai_task_enqueue", kind="team_digest", idempotency_key="safe-task-request")
    assert result["task"]["status"] == "queued"
    assert result["task"]["paid_model_calls"] is False
    with pytest.raises(ValueError):
        await h.call("mezan_ai_task_enqueue", kind="monitor", idempotency_key="paid-task-request")
    assert await h.db["mezan_campaign_ai_shadow_jobs_v1"].count_documents({}) == 0


@pytest.mark.asyncio
async def test_explicit_report_window_is_persisted_without_changing_legacy_task_requests(h):
    await h.call("mezan_ai_task_enqueue", kind="saved_finance_review", idempotency_key="explicit-yesterday-task", period_mode="yesterday")
    await h.call("mezan_ai_task_enqueue", kind="saved_finance_review", idempotency_key="legacy-today-task", days=2)
    explicit = await h.db[runtime.TASKS].find_one({"_id": runtime.key(OWNER, "task:explicit-yesterday-task")})
    legacy = await h.db[runtime.TASKS].find_one({"_id": runtime.key(OWNER, "task:legacy-today-task")})
    assert explicit["parameters"] == {"days": 1, "period_mode": "yesterday"}
    assert legacy["parameters"] == {"days": 2}
    schedule = await h.call("mezan_ai_task_schedule", name="yesterday-seven", kind="saved_finance_review", cadence="daily", hour=7, period_mode="yesterday")
    assert schedule["schedule"]["parameters"]["period_mode"] == "yesterday"
    with pytest.raises(ValueError):
        await h.call("mezan_ai_task_enqueue", kind="saved_finance_review", idempotency_key="bad-period-task", period_mode="refresh_provider")


@pytest.mark.asyncio
async def test_invalid_operator_filters_and_oversized_pages_are_rejected(h):
    for arguments in ({"product_id": {"$ne": "foreign"}}, {"limit": 26}, {"offset": -1}, {"platform": "unknown"}):
        with pytest.raises(ValueError):
            await h.call("mezan_ai_memory_search", **arguments)
    assert await h.db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_owner_instructions_remain_separate_from_agent_replacement_suggestions(h):
    original = await ai_team.save_owner_instruction(h.db, {"id": OWNER, "role": "owner"}, OWNER,
        "Owner daily cap", "Keep combined spend within the approved daily policy.", "owner-cap-original")
    suggested = await h.call("mezan_ai_memory_save", **request(record_type="owner_instruction_request",
        supersedes_id=original["record_id"], body="Propose a larger cap; this remains a proposal."))
    assert suggested["record"]["authority"] == "agent_suggestion"
    original_again = (await h.call("mezan_ai_memory_get", record_id=original["record_id"]))["record"]
    assert original_again["approval_status"] == "approved"
    assert original_again["body"] == original["body"]
    assert original_again["execution_authority"] is False
    json.dumps(original_again, allow_nan=False)


@pytest.mark.asyncio
async def test_signed_owner_routes_activate_schedules_and_staff_cannot(h, monkeypatch):
    actor = {"id": OWNER, "role": "owner"}
    async def signed_user(_request, _db):
        return actor
    monkeypatch.setattr("auth.get_current_user_from_db", signed_user)
    router = APIRouter()
    ai_team.attach_owner_routes(router, h.db)
    app = FastAPI()
    app.include_router(router)
    pending = (await h.call("mezan_ai_task_schedule", name="daily-review", kind="team_digest", cadence="daily"))["schedule"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        actor.update(id="staff", role="employee")
        denied = await client.post(f"/ai-management/team/schedules/{pending['schedule_id']}/activation", json={"active": True, "expected_revision": 1})
        assert denied.status_code == 403
        actor.update(id=OWNER, role="owner")
        accepted = await client.post(f"/ai-management/team/schedules/{pending['schedule_id']}/activation", json={"active": True, "expected_revision": 1})
        assert accepted.status_code == 200
        assert accepted.json()["state"] == "active"
        assert (await client.post(f"/ai-management/team/schedules/{pending['schedule_id']}/activation", json={"active": True, "expected_revision": 1})).status_code == 409
        stopped = await client.post("/ai-management/team/emergency-stop", json={"stopped": True})
        assert stopped.status_code == 200
        assert stopped.json()["emergency_stop"] is True



def native_redaction_key_fixture():
    # Existing opaque-ID regression vector, reused as a trusted native row-key
    # fixture. No hash search, patched key function, or live identifier.
    return runtime.key("owner-a", "task:http-denial-" + uuid.UUID(int=149).hex)


async def native_identity_harness(h, monkeypatch):
    owner = "owner-a"
    await h.db.users.insert_one({"id": owner, "role": "owner"})
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1,
        "issuer": ISSUER, "subject": h.principal.subject, "tenant_id": owner,
        "actor_id": owner, "enabled": True}))
    principal = Principal(h.principal.subject, owner, h.principal.scopes)
    return owner, principal


@pytest.mark.asyncio
async def test_public_native_id_roundtrip_memory_lookup_after_restart(h, monkeypatch, mongo_uri):
    from mezan_mcp.security import sanitize_output
    owner, principal = await native_identity_harness(h, monkeypatch)
    native_id = native_redaction_key_fixture()
    assert sanitize_output(native_id) != native_id
    private_text = "buyer@example.test 0551234567 access_token=privateValue " + native_id
    await h.db[runtime.MEMORY].insert_one({"_id": native_id, "record_id": native_id,
        "user_id": owner, "record_type": "lesson", "title": "Native fixture",
        "body": private_text, "authority": "agent_suggestion", "approval_status": "unreviewed",
        "execution_authority": False, "source": "chatgpt_team_suggestion", "created_at": runtime.now(),
        "supersedes_id": native_id, "result": {"record_id": native_id, "body": private_text}})
    listed = await ai_team.invoke(h.db, "mezan_ai_memory_search", principal, {})
    record = listed["records"][0]
    assert record["record_id"] == native_id, "native memory lookup key must survive public serialization"
    assert record["supersedes_id"] == record["result"]["record_id"] == sanitize_output(native_id)
    assert all(text not in repr(record) for text in ("buyer@example.test", "0551234567", "privateValue"))
    assert "_id" not in record and "user_id" not in record and record["execution_authority"] is False
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        found = await ai_team.invoke(client[h.db.name], "mezan_ai_memory_get", principal,
            {"record_id": record["record_id"]})
        assert found["record"]["record_id"] == native_id
        assert found["record"]["authority"] == "agent_suggestion"
        assert await client[h.db.name][runtime.MEMORY].count_documents({"user_id": owner}) == 1
    finally:
        client.close()


@pytest.mark.asyncio
async def test_public_native_id_roundtrip_schedule_activation_after_restart(h, monkeypatch, mongo_uri):
    from mezan_mcp.security import sanitize_output
    owner, principal = await native_identity_harness(h, monkeypatch)
    native_id = native_redaction_key_fixture()
    assert sanitize_output(native_id) != native_id
    await h.db[runtime.SCHEDULES].insert_one({"_id": native_id, "schedule_id": native_id,
        "user_id": owner, "name": "Native row-key fixture " + native_id, "kind": "team_digest",
        "schedule": {"cadence": "interval", "interval_minutes": 15}, "parameters": {"days": 1},
        "revision": 1, "state": "pending_owner_activation", "created_at": runtime.now(),
        "execution_authority": False, "plan_context": {"body": "buyer@example.test", "schedule_id": native_id}})
    listed = await ai_team.invoke(h.db, "mezan_ai_schedules", principal, {})
    schedule = listed["schedules"][0]
    assert schedule["schedule_id"] == native_id, "native activation key must survive public serialization"
    assert native_id not in schedule["name"] and "buyer@example.test" not in repr(schedule)
    assert schedule["plan_context"]["schedule_id"] == sanitize_output(native_id)
    assert "_id" not in schedule and "user_id" not in schedule
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        activated = await runtime.activate_schedule(client[h.db.name], {"id": owner, "role": "owner"}, owner,
            schedule["schedule_id"], schedule["revision"], True)
        assert activated["schedule_id"] == native_id and activated["revision"] == 2
        stored = await client[h.db.name][runtime.SCHEDULES].find_one({"_id": native_id, "user_id": owner})
        assert stored["state"] == "active" and stored["execution_authority"] is False
        assert await client[h.db.name][runtime.TASKS].count_documents({}) == 0
    finally:
        client.close()
