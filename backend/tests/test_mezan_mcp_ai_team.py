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
@pytest.mark.parametrize("long_revision", [False, True])
async def test_public_native_id_roundtrip_schedule_activation_after_restart(h, monkeypatch, mongo_uri, long_revision):
    from bson.int64 import Int64
    from mezan_mcp.gateway import _tool_result
    from mezan_mcp.security import sanitize_output
    owner, principal = await native_identity_harness(h, monkeypatch)
    native_id = native_redaction_key_fixture()
    assert sanitize_output(native_id) != native_id
    await h.db[runtime.SCHEDULES].insert_one({"_id": native_id, "schedule_id": native_id,
        "user_id": owner, "name": "Native row-key fixture " + native_id, "kind": "team_digest",
        "schedule": {"cadence": "interval", "interval_minutes": 15}, "parameters": {"days": 1},
        "revision": Int64(1) if long_revision else 1, "state": "pending_owner_activation", "created_at": runtime.now(),
        "execution_authority": False, "plan_context": {"body": "buyer@example.test", "schedule_id": native_id}})
    listed = await ai_team.invoke(h.db, "mezan_ai_schedules", principal, {})
    wire = _tool_result(listed, finance_result=True)
    schedule = json.loads(wire["content"][0]["text"])["schedules"][0]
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



@pytest.mark.parametrize("shape", ["valid", "missing_owner", "foreign_owner", "unbound_owner", "missing_native_id",
    "mismatched_native_id", "missing_record_id", "uppercase", "non_hex", "short", "long", "non_string",
    "unknown_record_type", "secret_text", "bson_code_value", "bson_code_native_key", "bson_code_owner"])
def test_public_memory_identifier_requires_typed_native_owner_binding(shape):
    from bson.code import Code
    from mezan_mcp.security import sanitize_output
    native_id = native_redaction_key_fixture()
    text = "buyer@example.test 0551234567 access_token=privateValue " + native_id
    row = {"_id": native_id, "record_id": native_id, "user_id": "owner-a", "record_type": "lesson",
        "title": "Native fixture", "body": text, "execution_authority": False,
        "authority": "agent_suggestion", "approval_status": "unreviewed", "supersedes_id": native_id,
        "result": {"record_id": native_id, "body": text}, "access_token": "never-public"}
    owner = "owner-a"
    if shape == "missing_owner": row.pop("user_id")
    elif shape == "foreign_owner": row["user_id"] = "other-owner"
    elif shape == "unbound_owner": owner = None
    elif shape == "missing_native_id": row.pop("_id")
    elif shape == "mismatched_native_id": row["_id"] = "different-row"
    elif shape == "missing_record_id": row.pop("record_id")
    elif shape == "unknown_record_type": row["record_type"] = "untyped_external_fact"
    elif shape == "bson_code_native_key": row["_id"] = Code(native_id)
    elif shape == "bson_code_owner": row["user_id"] = Code("owner-a")
    elif shape != "valid":
        row["record_id"] = {"uppercase": native_id.upper(), "non_hex": "g" + native_id[1:],
            "short": native_id[:-1], "long": native_id + "a", "non_string": 149,
            "secret_text": "access_token=privateValue", "bson_code_value": Code(native_id)}[shape]
        row["_id"] = row["record_id"]
    before = deepcopy(row)
    result = ai_team.public_memory(row, owner=owner)
    assert row == before
    assert result.get("record_id") == (native_id if shape == "valid" else sanitize_output(row.get("record_id")))
    assert result["supersedes_id"] == result["result"]["record_id"] == sanitize_output(native_id)
    assert result["execution_authority"] is False and result["authority"] == "agent_suggestion"
    assert all(value not in repr(result) for value in ("buyer@example.test", "0551234567", "privateValue", "never-public"))
    assert "_id" not in result and "user_id" not in result and "access_token" not in result


@pytest.mark.parametrize("shape", ["valid", "missing_owner", "foreign_owner", "unbound_owner", "missing_native_id",
    "mismatched_native_id", "uppercase", "non_hex", "short", "long", "non_string", "unknown_kind",
    "unknown_state", "non_string_kind", "non_string_state", "boolean_revision", "zero_revision",
    "bson_code_value", "bson_code_native_key", "bson_code_owner"])
def test_public_schedule_identifier_requires_typed_native_owner_binding(shape):
    from bson.code import Code
    from mezan_mcp.security import sanitize_output
    native_id = native_redaction_key_fixture()
    row = {"_id": native_id, "schedule_id": native_id, "user_id": "owner-a", "name": "Copy " + native_id,
        "kind": "team_digest", "state": "pending_owner_activation", "revision": 1,
        "parameters": {"days": 1}, "schedule": {"cadence": "interval", "interval_minutes": 15},
        "execution_authority": False, "access_token": "never-public",
        "plan_context": {"schedule_id": native_id, "body": "buyer@example.test access_token=privateValue"}}
    owner = "owner-a"
    if shape == "missing_owner": row.pop("user_id")
    elif shape == "foreign_owner": row["user_id"] = "other-owner"
    elif shape == "unbound_owner": owner = None
    elif shape == "missing_native_id": row.pop("_id")
    elif shape == "mismatched_native_id": row["_id"] = "different-row"
    elif shape == "unknown_kind": row["kind"] = "provider_execute"
    elif shape == "unknown_state": row["state"] = "unknown"
    elif shape == "non_string_kind": row["kind"] = ["team_digest"]
    elif shape == "non_string_state": row["state"] = {"active": True}
    elif shape == "boolean_revision": row["revision"] = True
    elif shape == "zero_revision": row["revision"] = 0
    elif shape == "bson_code_native_key": row["_id"] = Code(native_id)
    elif shape == "bson_code_owner": row["user_id"] = Code("owner-a")
    elif shape != "valid":
        row["schedule_id"] = {"uppercase": native_id.upper(), "non_hex": "g" + native_id[1:],
            "short": native_id[:-1], "long": native_id + "a", "non_string": 149,
            "bson_code_value": Code(native_id)}[shape]
        row["_id"] = row["schedule_id"]
    before = deepcopy(row)
    result = ai_team.public_schedule(row, owner=owner)
    assert row == before
    assert result.get("schedule_id") == (native_id if shape == "valid" else sanitize_output(row["schedule_id"]))
    assert native_id not in result["name"] and result["plan_context"]["schedule_id"] == sanitize_output(native_id)
    assert all(value not in repr(result) for value in ("buyer@example.test", "privateValue", "never-public"))
    assert "_id" not in result and "user_id" not in result and result["execution_authority"] is False


@pytest.mark.asyncio
async def test_public_native_memory_foreign_lookup_stays_tenant_bound(h, monkeypatch):
    _owner, principal = await native_identity_harness(h, monkeypatch)
    native_id = native_redaction_key_fixture()
    await h.db[runtime.MEMORY].insert_one({"_id": native_id, "record_id": native_id,
        "user_id": "other-owner", "record_type": "lesson", "body": "foreign", "created_at": runtime.now()})
    found = await ai_team.invoke(h.db, "mezan_ai_memory_get", principal, {"record_id": native_id})
    listed = await ai_team.invoke(h.db, "mezan_ai_memory_search", principal, {})
    assert found["record"] is None and listed["records"] == []


@pytest.mark.asyncio
async def test_saved_memory_first_save_replay_get_search_after_restart(h, monkeypatch, mongo_uri):
    from mezan_mcp.security import sanitize_output
    owner, principal = await native_identity_harness(h, monkeypatch)
    copied_key = native_redaction_key_fixture()
    arguments = request(idempotency_key="native-memory-roundtrip-" + uuid.UUID(int=149).hex,
        body="buyer@example.test access_token=privateValue " + copied_key)
    first = await ai_team.invoke(h.db, "mezan_ai_memory_save", principal, arguments)
    replay = await ai_team.invoke(h.db, "mezan_ai_memory_save", principal, arguments)
    native = await h.db[runtime.MEMORY].find_one({"user_id": owner})
    assert first["record"]["record_id"] == replay["record"]["record_id"] == native["_id"] == native["record_id"]
    assert copied_key not in first["record"]["body"] and sanitize_output(copied_key) in first["record"]["body"]
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        found = await ai_team.invoke(client[h.db.name], "mezan_ai_memory_get", principal,
            {"record_id": first["record"]["record_id"]})
        listed = await ai_team.invoke(client[h.db.name], "mezan_ai_memory_search", principal, {})
        assert found["record"]["record_id"] == listed["records"][0]["record_id"] == native["_id"]
        assert await client[h.db.name][runtime.MEMORY].count_documents({"user_id": owner}) == 1
        assert all(value not in repr(found) for value in ("buyer@example.test", "privateValue"))
    finally:
        client.close()


@pytest.mark.asyncio
async def test_owner_overview_native_schedule_key_supports_actual_activation(h, monkeypatch):
    import auth
    owner, _principal = await native_identity_harness(h, monkeypatch)
    native_id = native_redaction_key_fixture()
    await h.db[runtime.SCHEDULES].insert_one({"_id": native_id, "schedule_id": native_id,
        "user_id": owner, "name": "Native route fixture", "kind": "team_digest", "revision": 1,
        "state": "pending_owner_activation", "schedule": {"cadence": "interval", "interval_minutes": 15},
        "parameters": {"days": 1}, "execution_authority": False, "created_at": runtime.now()})
    async def signed_owner(_request, _db):
        return {"id": owner, "role": "owner"}
    monkeypatch.setattr(auth, "get_current_user_from_db", signed_owner)
    app, router = FastAPI(), APIRouter()
    ai_team.attach_owner_routes(router, h.db)
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        overview = await client.get("/ai-management/team")
        assert overview.status_code == 200
        schedule = overview.json()["schedules"][0]
        assert schedule["schedule_id"] == native_id and "user_id" not in schedule and "_id" not in schedule
        active = await client.post("/ai-management/team/schedules/" + schedule["schedule_id"] + "/activation",
            json={"active": True, "expected_revision": schedule["revision"]})
        assert active.status_code == 200 and active.json()["schedule_id"] == native_id
    assert await h.db[runtime.TASKS].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,field", [("mezan_ai_memory_get", "record_id"), ("mezan_ai_schedules", "schedule_id")])
async def test_native_memory_and_schedule_envelope_capacity_after_restoration(h, monkeypatch, tool, field):
    from datetime import datetime, timezone
    owner, principal = await native_identity_harness(h, monkeypatch)
    native_id = native_redaction_key_fixture()
    clock = datetime(2026, 12, 27, 12, 0, 0, 123456, tzinfo=timezone.utc)
    monkeypatch.setattr(runtime, "now", lambda: clock)
    ordinary = ai_team.sanitize_output
    def compressed_identifier(value):
        sanitized = ordinary(value)
        if isinstance(value, dict) and value.get(field) == native_id:
            sanitized[field] = "[redacted]"
        return sanitized
    # A persisted oversize fixture exercises the existing outer response cap.
    # Ordinary PII redaction remains active; only this local fixture key is compressed.
    monkeypatch.setattr(ai_team, "sanitize_output", compressed_identifier)
    if field == "record_id":
        collection, payload_path = runtime.MEMORY, "result.body"
        row = {"_id": native_id, "record_id": native_id, "user_id": owner,
            "record_type": "system_observation", "title": "Native capacity fixture", "body": "buyer@example.test",
            "created_at": clock, "authority": "native_saved_observation", "execution_authority": False, "result": {"body": ""}}
        arguments = {"record_id": native_id}
    else:
        collection, payload_path = runtime.SCHEDULES, "plan_context.body"
        row = {"_id": native_id, "schedule_id": native_id, "user_id": owner, "name": "Native capacity fixture",
            "kind": "team_digest", "state": "pending_owner_activation", "revision": 1, "created_at": clock,
            "parameters": {"days": 1}, "schedule": {"cadence": "interval", "interval_minutes": 15},
            "execution_authority": False, "plan_context": {"body": ""}}
        arguments = {}
    await h.db[collection].insert_one(row)
    async def read():
        return await ai_team.invoke(h.db, tool, principal, arguments)
    empty = await read()
    overhead = len(json.dumps(empty, ensure_ascii=True, default=str, allow_nan=False).encode())
    padding = "x" * (256 * 1024 - overhead)
    await h.db[collection].update_one({"_id": native_id}, {"$set": {payload_path: padding}})
    boundary = await read()
    item = boundary["record"] if field == "record_id" else boundary["schedules"][0]
    assert item[field] == native_id and "buyer@example.test" not in repr(boundary)
    assert len(json.dumps(boundary, ensure_ascii=True, default=str, allow_nan=False).encode()) == 256 * 1024
    await h.db[collection].update_one({"_id": native_id}, {"$set": {payload_path: padding + "x"}})
    with pytest.raises(HTTPException) as error:
        await read()
    assert error.value.status_code == 503 and error.value.detail["code"] == "ai_team_mcp_response_capacity"



@pytest.mark.asyncio
async def test_owner_instruction_first_save_replay_lookup_after_restart(h, monkeypatch, mongo_uri):
    owner, principal = await native_identity_harness(h, monkeypatch)
    actor = {"id": owner, "role": "owner"}
    key = "native-owner-instruction-" + uuid.UUID(int=149).hex
    body = "buyer@example.test access_token=privateValue " + native_redaction_key_fixture()
    first = await ai_team.save_owner_instruction(h.db, actor, owner, "Native instruction", body, key)
    replay = await ai_team.save_owner_instruction(h.db, actor, owner, "Native instruction", body, key)
    stored = await h.db[runtime.MEMORY].find_one({"user_id": owner})
    assert first["record_id"] == replay["record_id"] == stored["_id"] == stored["record_id"]
    assert first["authority"] == "owner_approved" and first["execution_authority"] is False
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        found = await ai_team.invoke(client[h.db.name], "mezan_ai_memory_get", principal,
            {"record_id": first["record_id"]})
        listed = await ai_team.invoke(client[h.db.name], "mezan_ai_memory_search", principal, {})
        assert found["record"]["record_id"] == listed["records"][0]["record_id"] == stored["_id"]
        assert found["record"]["approval_status"] == "approved" and found["record"]["execution_authority"] is False
        assert all(value not in repr(found) for value in ("buyer@example.test", "privateValue"))
        assert await client[h.db.name][runtime.MEMORY].count_documents({}) == 1
    finally:
        client.close()


# Pure public-consumer coverage for the completed task -> saved observation link.
# HTTP identity/release are synthetic; original finance authorization and readers run.
from types import SimpleNamespace
from mongomock_motor import AsyncMongoMockClient
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.security import sanitize_output

_R4_LINK_OWNER = "r4-owner-a"
_R4_LINK_OTHER = "r4-owner-b"
_R4_LINK_ISSUER = "https://r4-unit.example.test/"
_R4_LINK_REQUEST_KEY = "r4-task-memory-link-6"


@pytest_asyncio.fixture
async def _r4_link_consumer(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", "false")
    monkeypatch.setenv("MEZAN_AI_TEAM_WORKER_ENABLED", "false")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", _R4_LINK_ISSUER)
    monkeypatch.setattr(finance_read, "release_identity", lambda: {
        "source_git_sha": "b" * 40, "release_id": "rg5-" + "a" * 64})
    client = AsyncMongoMockClient()
    db = client.r4_public_consumer_fixture
    state = SimpleNamespace(db=db, owner=_R4_LINK_OWNER, calls=0, public_responses=[])
    for owner in [_R4_LINK_OWNER, _R4_LINK_OTHER]:
        await db.users.insert_one({"id": owner, "role": "owner", "is_active": True})
        await db[BINDINGS].insert_one({"_id": binding_id(_R4_LINK_ISSUER, "subject-" + owner, owner),
            "issuer": _R4_LINK_ISSUER, "subject": "subject-" + owner, "tenant_id": owner,
            "actor_id": owner, "enabled": True, "finance_read_enabled": True})
    def use_owner(owner):
        state.owner = owner
        monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1,
            "issuer": _R4_LINK_ISSUER, "subject": "subject-" + owner, "tenant_id": owner,
            "actor_id": owner, "enabled": True}))
    use_owner(_R4_LINK_OWNER)
    async def authenticated(_request):
        return Principal("subject-" + state.owner, state.owner, frozenset({"mezan:read", finance_read.SCOPE}))
    app = FastAPI()
    app.include_router(make_mezan_mcp_router(db, auth_dependency=authenticated))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://r4-unit.example.test") as http:
            async def raw_call(name, arguments):
                state.calls += 1
                response = await http.post("/api/ai/mcp", json={"jsonrpc": "2.0", "id": state.calls,
                    "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                    headers={"Authorization": "Bearer synthetic-fixture"})
                envelope = response.json()
                state.public_responses.append({"http_status": response.status_code, "envelope": envelope})
                return envelope
            async def call(name, arguments):
                return (await raw_call(name, arguments))["result"]
            state.call, state.raw_call, state.use_owner = call, raw_call, use_owner
            yield state
    finally:
        client.close()


@pytest.mark.asyncio
async def test_completed_task_reference_retrieves_owner_observation_without_privacy_bypass(_r4_link_consumer, tmp_path):
    h = _r4_link_consumer
    fixture = {"request_key": _R4_LINK_REQUEST_KEY}
    task_id = runtime.key(_R4_LINK_OWNER, "task:" + fixture["request_key"])
    record_id = runtime.key(_R4_LINK_OWNER, "task-observation:" + task_id)
    fixture.update(task_id=task_id, record_id=record_id)
    assert sanitize_output(record_id) != record_id
    private_text = "buyer@example.test 0551234567 access_token=privateValue " + record_id
    task = {"_id": task_id, "task_id": task_id, "user_id": _R4_LINK_OWNER, "kind": "team_digest",
        "status": "completed", "attempts": 1, "created_at": runtime.now(),
        "source_observation_id": record_id, "result": {"complete": False, "body": private_text}}
    memory = {"_id": record_id, "record_id": record_id, "user_id": _R4_LINK_OWNER,
        "record_type": "system_observation", "authority": "native_saved_observation",
        "approval_status": "not_applicable", "execution_authority": False,
        "title": "team_digest", "body": private_text, "task_id": task_id,
        "result": {"record_id": record_id, "complete": False, "body": private_text},
        "source": "mezan_ai_team_runtime:team_digest", "created_at": runtime.now()}
    wrong_task_id = runtime.key(_R4_LINK_OWNER, "task:wrong-observation-association")
    wrong_task = {**deepcopy(task), "_id": wrong_task_id, "task_id": wrong_task_id}
    await h.db[runtime.TASKS].insert_many([task, wrong_task])
    await h.db[runtime.MEMORY].insert_one(memory)
    before_tasks = await h.db[runtime.TASKS].find({}).sort("_id", 1).to_list(10)
    before_memory = await h.db[runtime.MEMORY].find({}).to_list(10)

    listed = await h.call("mezan_ai_tasks", {"task_id": task_id})
    assert listed["isError"] is False
    public_task = listed["structuredContent"]["tasks"][0]
    assert public_task["task_id"] == task_id
    direct = await h.call("mezan_ai_memory_get", {"record_id": record_id})
    assert direct["isError"] is False
    public_record = direct["structuredContent"]["record"]
    assert public_record["record_id"] == record_id
    assert public_record["execution_authority"] is False
    assert public_record["result"]["record_id"] == sanitize_output(record_id)
    assert all(value not in repr([public_task, public_record]) for value in
               ["buyer@example.test", "0551234567", "privateValue"])

    absent_id = record_id[:-1] + ("a" if record_id[-1] != "a" else "b")
    absent = await h.call("mezan_ai_memory_get", {"record_id": absent_id})
    assert absent["isError"] is False and absent["structuredContent"]["record"] is None
    wrong = await h.call("mezan_ai_tasks", {"task_id": wrong_task_id})
    assert wrong["isError"] is False
    assert wrong["structuredContent"]["tasks"][0]["source_observation_id"] == sanitize_output(record_id)
    h.use_owner(_R4_LINK_OTHER)
    foreign = await h.call("mezan_ai_memory_get", {"record_id": record_id})
    assert foreign["isError"] is False and foreign["structuredContent"]["record"] is None
    h.use_owner(_R4_LINK_OWNER)
    follow_envelope = await h.raw_call("mezan_ai_memory_get", {"record_id": public_task["source_observation_id"]})
    follow = follow_envelope.get("result")
    after_tasks = await h.db[runtime.TASKS].find({}).sort("_id", 1).to_list(10)
    after_memory = await h.db[runtime.MEMORY].find({}).to_list(10)
    assert before_tasks == after_tasks and before_memory == after_memory
    witness = {"fixture": fixture, "public_calls": h.calls, "tasks": listed, "direct_memory": direct,
        "wrong_reference": absent, "mismatched_task_association": wrong, "foreign_owner": foreign,
        "follow_returned_reference": follow, "follow_original_envelope": follow_envelope,
        "original_public_responses": h.public_responses,
        "seeded_native_row_shapes_follow_complete_contract": True,
        "read_calls_left_stored_documents_unchanged": True,
        "release_and_HTTP_auth_are_synthetic_but_finance_authorize_is_unmodified": True,
        "PII_redaction_controls_passed": True}
    (tmp_path / "consumer-link-witness-private.json").write_text(json.dumps(witness, default=str, indent=2) + "\n", encoding="utf-8")
    assert follow is not None and follow["isError"] is False, "completed_task_returned_observation_reference_is_not_retrievable"
    assert follow["structuredContent"]["record"]["record_id"] == public_record["record_id"]


def _r4_completed_link_row():
    task_id = runtime.key(_R4_LINK_OWNER, "task:" + _R4_LINK_REQUEST_KEY)
    observation_id = runtime.key(_R4_LINK_OWNER, "task-observation:" + task_id)
    assert sanitize_output(observation_id) != observation_id
    return {"_id": task_id, "task_id": task_id, "user_id": _R4_LINK_OWNER,
        "kind": "team_digest", "status": "completed", "source_observation_id": observation_id,
        "schedule_id": observation_id, "parameters": {"source_observation_id": observation_id},
        "plan_context": {"body": "buyer@example.test 0551234567"},
        "result": {"source_observation_id": observation_id, "body": "access_token=privateValue"},
        "lease_token": "private-lease", "checkpoint": {"private": "private-checkpoint"},
        "request_hash": "private-request"}


def test_completed_observation_key_restore_is_top_level_only_and_keeps_projection():
    row = _r4_completed_link_row()
    original = deepcopy(row)
    result = runtime.public_task(row)
    observation_id = row["source_observation_id"]
    assert row == original
    assert result["source_observation_id"] == observation_id
    assert result["parameters"]["source_observation_id"] == sanitize_output(observation_id)
    assert result["result"]["source_observation_id"] == sanitize_output(observation_id)
    assert result["schedule_id"] == sanitize_output(observation_id)
    assert not {"_id", "user_id", "lease_token", "checkpoint", "request_hash"} & result.keys()
    assert all(value not in repr(result) for value in ["buyer@example.test", "0551234567", "privateValue", "private-lease", "private-checkpoint", "private-request"])
    assert result["provider_writes"] is False and result["paid_model_calls"] is False
    assert len(runtime.canonical(result).encode()) <= 32768
    row["result"]["body"] = "x" * 32769
    with pytest.raises(ValueError, match="task_result_capacity"):
        runtime.public_task(row)


@pytest.mark.parametrize("shape", ["queued", "running", "retry_wait", "failed", "missing_status",
    "missing_owner", "empty_owner", "foreign_owner", "non_string_owner", "bson_owner",
    "missing_task", "missing_id", "mismatched_task", "mismatched_id", "bson_task", "bson_id",
    "non_hex_observation", "uppercase_observation", "missing_observation", "non_string_observation", "bson_observation"])
def test_observation_key_exemption_rejects_uncompleted_unbound_or_untyped_rows(shape):
    from bson.code import Code
    row = _r4_completed_link_row()
    if shape in {"queued", "running", "retry_wait", "failed"}:
        row["status"] = shape
    elif shape == "missing_status":
        row.pop("status")
    elif shape == "missing_owner":
        row.pop("user_id")
    elif shape == "empty_owner":
        row["user_id"] = ""
    elif shape == "foreign_owner":
        row["user_id"] = _R4_LINK_OTHER
    elif shape == "non_string_owner":
        row["user_id"] = [row["user_id"]]
    elif shape == "bson_owner":
        row["user_id"] = Code(row["user_id"])
    elif shape == "missing_task":
        row.pop("task_id")
    elif shape == "missing_id":
        row.pop("_id")
    elif shape == "mismatched_task":
        row["task_id"] = row["_id"] = runtime.key(_R4_LINK_OWNER, "task:other-association")
    elif shape == "mismatched_id":
        row["_id"] = runtime.key(_R4_LINK_OWNER, "task:other-native-id")
    elif shape == "bson_task":
        row["task_id"] = Code(row["task_id"])
    elif shape == "bson_id":
        row["_id"] = Code(row["_id"])
    elif shape == "non_hex_observation":
        row["source_observation_id"] = row["source_observation_id"][:-1] + "g"
    elif shape == "uppercase_observation":
        row["source_observation_id"] = row["source_observation_id"].upper()
    elif shape == "missing_observation":
        row.pop("source_observation_id")
    elif shape == "non_string_observation":
        row["source_observation_id"] = 149
    elif shape == "bson_observation":
        row["source_observation_id"] = Code(row["source_observation_id"])
    original = deepcopy(row)
    result = runtime.public_task(row)
    assert row == original
    assert result["source_observation_id"] == sanitize_output(row.get("source_observation_id"))
    assert result["provider_writes"] is False and result["paid_model_calls"] is False
