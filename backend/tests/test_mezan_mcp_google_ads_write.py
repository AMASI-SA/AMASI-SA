"""MCP writes use the native gateway; only the provider boundary is simulated."""
from datetime import timedelta
import asyncio
import uuid
import json
from fastapi import FastAPI
import pytest
import pytest_asyncio

from tests.test_mezan_mcp_google_ads import h, payload, ACCOUNT, OTHER, ISSUER
from motor.motor_asyncio import AsyncIOMotorClient
from tests.test_google_ads_management import Provider, draft, mongo_uri
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.security import Principal

WRITE_SCOPE = "mezan:google_ads:write"
OWNER_BINDING_ENV = "MEZAN_MCP_GOOGLE_ADS_OWNER_BINDING"


def operator_binding():
    return {"schema_version": 1, "issuer": ISSUER, "subject": "oauth-user",
            "tenant_id": "owner-1", "actor_id": "owner-1", "enabled": True,
            "google_ads_write_enabled": True}


@pytest.mark.asyncio
async def test_operator_owner_binding_authorizes_without_database_provisioning(w, monkeypatch):
    await w.db[BINDINGS].delete_many({})
    monkeypatch.setenv(OWNER_BINDING_ENV, json.dumps(operator_binding()))
    assert payload(await w.call("accounts"))["accounts"][0]["account_id"] == ACCOUNT
    saved = payload(await w.call("save_draft", {"draft": draft().model_dump(mode="json"), "idempotency_key": "operator-draft"}))
    assert saved["draft_id"] and w.provider.writes == 0
    assert await w.db[BINDINGS].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disabled_record", "mismatched_record", "write_revoked", "wrong_subject", "wrong_issuer", "wrong_tenant", "other_actor", "disabled_owner", "staff_actor", "missing_scope", "invalid_json", "extra_field", "string_boolean"])
async def test_operator_binding_cannot_override_revocation_or_identity(w, monkeypatch, failure):
    configured = operator_binding()
    if failure in {"disabled_record", "mismatched_record", "write_revoked"}:
        changes = {"disabled_record": {"enabled": False}, "mismatched_record": {"subject": "different-user"}, "write_revoked": {"google_ads_write_enabled": False}}
        await w.db[BINDINGS].update_many({}, {"$set": changes[failure]})
    else:
        await w.db[BINDINGS].delete_many({})
    if failure.startswith("wrong_"):
        configured[failure.removeprefix("wrong_").replace("tenant", "tenant_id")] = "different"
    elif failure == "other_actor":
        configured["actor_id"] = "owner-2"
    elif failure == "disabled_owner":
        await w.db.users.update_one({"id": "owner-1"}, {"$set": {"disabled": True}})
    elif failure == "staff_actor":
        await w.db.users.update_one({"id": "owner-1"}, {"$set": {"role": "staff", "created_by": "owner-1", "extra_permissions": ["ads.manage"]}})
    elif failure == "missing_scope":
        w.identity = Principal(w.identity.subject, w.identity.tenant_id, w.identity.scopes - {WRITE_SCOPE})
    elif failure == "extra_field":
        configured["arbitrary_role"] = "owner"
    elif failure == "string_boolean":
        configured["google_ads_write_enabled"] = "true"
    monkeypatch.setenv(OWNER_BINDING_ENV, "{" if failure == "invalid_json" else json.dumps(configured))
    result = await w.call("save_draft", {"draft": draft().model_dump(mode="json"), "idempotency_key": "blocked"})
    assert result["result"]["isError"]
    assert w.provider.writes == w.provider.preflights == 0


@pytest_asyncio.fixture
async def w(h, monkeypatch, mongo_uri):
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "true")
    h.identity = Principal(h.identity.subject, h.identity.tenant_id, h.identity.scopes | {WRITE_SCOPE})
    await h.db[BINDINGS].update_many({}, {"$set": {"google_ads_write_enabled": True}})
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    db_name = "google_mcp_write_test_" + uuid.uuid4().hex
    real_db = client[db_name]
    for name in await h.db.list_collection_names():
        rows = await h.db[name].find().to_list(None)
        if rows:
            await real_db[name].insert_many(rows)
    h.db = real_db
    h.provider = Provider()
    async def auth(_request):
        return h.identity
    h.app = FastAPI()
    h.app.include_router(make_mezan_mcp_router(h.db, auth_dependency=auth,
        google_client_factory=lambda token, account: h.provider))
    try:
        yield h
    finally:
        await client.drop_database(db_name)
        client.close()


async def preview(w, **changes):
    return payload(await w.call("preview", {"action": "rename", "account_id": ACCOUNT,
        "campaign_id": "100", "changes": {"name": "Winter revised"}, "idempotency_key": "preview-1", **changes}))


@pytest.mark.asyncio
async def test_write_catalog_opt_in_scopes_annotations(w, monkeypatch):
    tools = (await w.rpc("tools/list")).json()["result"]["tools"]
    assert len(tools) == 17
    by_name = {t["name"].removeprefix("mezan_google_ads_"): t for t in tools}
    for name in ("save_draft", "preview", "execute", "reconcile", "proposal"):
        tool = by_name[name]
        assert WRITE_SCOPE in tool["securitySchemes"][0]["scopes"]
        assert tool["annotations"]["readOnlyHint"] is (name == "proposal")
    assert by_name["execute"]["annotations"]["destructiveHint"] is True
    monkeypatch.delenv("MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED")
    assert len((await w.rpc("tools/list")).json()["result"]["tools"]) == 12
    assert "error" in await w.call("preview", {})
    assert w.provider.writes == w.provider.preflights == 0
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "false")
    assert len((await w.rpc("tools/list")).json()["result"]["tools"]) == 8


@pytest.mark.asyncio
async def test_create_draft_preview_execute_once(w):
    body = {"draft": draft().model_dump(mode="json"), "idempotency_key": "draft-1"}
    saved = payload(await w.call("save_draft", body))
    assert payload(await w.call("save_draft", body))["draft_id"] == saved["draft_id"]
    proposal = await preview(w, action="create_campaign", campaign_id=None, changes={},
        draft_id=saved["draft_id"], draft_revision=saved["revision"])
    assert proposal["planned"]["initial_status"] == "PAUSED"
    assert proposal["financial_bound"]["budget_native"] == "20.123456"
    assert w.provider.preflights == 1 and w.provider.writes == 0
    approval = {"proposal_id": proposal["proposal_id"], "confirmation_digest": proposal["confirmation_digest"]}
    done = payload(await w.call("execute", approval))
    assert done["verified"] and done["status"] == "completed"
    assert any(op.get("campaignOperation", {}).get("create", {}).get("status") == "PAUSED" for op in w.provider.operations)
    assert payload(await w.call("execute", approval))["verified"]
    assert w.provider.writes == 1
    stored = payload(await w.call("proposal", {"proposal_id": done["proposal_id"]}))
    assert stored["verified"] and not {"operations", "auth_epoch", "before_snapshot"} & stored.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["scope", "binding", "disabled", "staff_read_only", "other_tenant", "other_account", "raw_operations", "no_idempotency"])
async def test_write_denied_before_provider(w, failure):
    args = {"action": "rename", "account_id": ACCOUNT, "campaign_id": "100", "changes": {"name": "Changed"}, "idempotency_key": "p1"}
    if failure == "scope":
        w.identity = Principal(w.identity.subject, w.identity.tenant_id, w.identity.scopes - {WRITE_SCOPE})
    elif failure == "binding":
        await w.db[BINDINGS].update_many({}, {"$unset": {"google_ads_write_enabled": ""}})
    elif failure == "disabled":
        await w.db.users.update_one({"id": "owner-1"}, {"$set": {"disabled": True}})
    elif failure == "staff_read_only":
        await w.db.users.insert_one({"id": "staff", "role": "viewer", "created_by": "owner-1"})
        await w.db[BINDINGS].update_many({}, {"$set": {"actor_id": "staff"}})
    elif failure == "other_tenant":
        w.identity = Principal(w.identity.subject, "owner-2", w.identity.scopes)
    elif failure == "other_account":
        args["account_id"] = OTHER
    elif failure == "raw_operations":
        args["changes"] = {"operations": [{"remove": "anything"}]}
    else:
        args.pop("idempotency_key")
    result = await w.call("preview", args)
    assert "error" in result or result["result"]["isError"]
    assert w.provider.writes == w.provider.preflights == 0


@pytest.mark.asyncio
async def test_digest_revocation_and_stale_preview_block_execution(w):
    proposal = await preview(w)
    args = {"proposal_id": proposal["proposal_id"], "confirmation_digest": "0" * 64}
    assert (await w.call("execute", args))["result"]["isError"]
    args["confirmation_digest"] = proposal["confirmation_digest"]
    await w.db[BINDINGS].update_many({}, {"$set": {"google_ads_write_enabled": False}})
    assert (await w.call("execute", args))["result"]["isError"]
    await w.db[BINDINGS].update_many({}, {"$set": {"google_ads_write_enabled": True}})
    w.provider.snapshot["campaign"]["name"] = "Externally changed"
    assert (await w.call("execute", args))["result"]["isError"]
    assert w.provider.writes == 0


@pytest.mark.asyncio
async def test_unknown_outcome_reconciles_without_resubmission(w, monkeypatch):
    proposal = await preview(w)
    args = {"proposal_id": proposal["proposal_id"], "confirmation_digest": proposal["confirmation_digest"]}
    w.provider.timeout = True
    uncertain = payload(await w.call("execute", args))
    assert uncertain["status"] == "uncertain" and w.provider.writes == 1
    assert (await w.call("execute", args))["result"]["isError"]
    assert (await w.call("reconcile", {"proposal_id": proposal["proposal_id"]}))["result"]["structuredContent"]["error"] == "google_ads_reconcile_wait"
    from integrations_control_center import google_ads_management
    later = google_ads_management.now() + timedelta(minutes=10)
    monkeypatch.setattr(google_ads_management, "now", lambda: later)
    done = payload(await w.call("reconcile", {"proposal_id": proposal["proposal_id"]}))
    assert done["verified"] and w.provider.writes == 1


@pytest.mark.asyncio
async def test_cross_tenant_proposal_is_inaccessible(w):
    proposal = await preview(w)
    w.identity = Principal("other-user", "owner-2", w.identity.scopes)
    await w.db[BINDINGS].insert_one({"_id": binding_id(ISSUER, "other-user", "owner-2"),
        "issuer": ISSUER, "subject": "other-user", "tenant_id": "owner-2", "actor_id": "owner-2",
        "enabled": True, "google_ads_write_enabled": True})
    result = await w.call("proposal", {"proposal_id": proposal["proposal_id"]})
    assert result["result"]["isError"] and w.provider.writes == 0


@pytest.mark.asyncio
async def test_delegated_budget_limit_is_enforced(w):
    await w.db.users.insert_one({"id": "staff", "role": "admin", "created_by": "owner-1"})
    await w.db[BINDINGS].update_many({}, {"$set": {"actor_id": "staff"}})
    proposal = await preview(w, action="set_budget", changes={"budget_native": "30"})
    args = {"proposal_id": proposal["proposal_id"], "confirmation_digest": proposal["confirmation_digest"]}
    await w.db.mezan_google_ads_execution_policies_v1.insert_one({"user_id": "owner-1", "account_id": ACCOUNT,
        "subject_id": "staff", "enabled": True, "allowed_actions": ["set_budget"], "max_daily_budget_native": "25"})
    assert (await w.call("execute", args))["result"]["isError"] and w.provider.writes == 0


@pytest.mark.asyncio
async def test_concurrent_mcp_execution_only_submits_once(w):
    proposal = await preview(w)
    w.provider.delay = .03
    args = {"proposal_id": proposal["proposal_id"], "confirmation_digest": proposal["confirmation_digest"]}
    results = await asyncio.gather(*(w.call("execute", args) for _ in range(4)))
    assert w.provider.writes == 1
    assert any(r["result"].get("structuredContent", {}).get("verified") for r in results)


def test_opaque_approval_ids_survive_sanitization():
    from mezan_mcp.google_ads import safe_output
    digest = "a" * 20 + "512345678" + "b" * 35
    proposal_id = "a" * 10 + "512345678" + "b" * 13
    result = safe_output({"confirmation_digest": digest, "proposal_id": proposal_id,
        "created_campaign_id": "512345678", "name": "Call 512345678", "access_token": "private"})
    assert result["confirmation_digest"] == digest and result["proposal_id"] == proposal_id
    assert "512345678" not in result["name"] and "access_token" not in result
    assert result["created_campaign_id"] == "512345678"


@pytest.mark.parametrize("unsafe_annotations", [False, True])
def test_deployment_verifier_write_mode_does_not_mutate(monkeypatch, unsafe_annotations):
    from scripts import verify_mezan_mcp_gateway as verifier
    from mezan_mcp.gateway import tool_descriptors, _authentication_tool_result
    from mezan_mcp.security import protected_resource_metadata
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", ISSUER)
    monkeypatch.setenv("MEZAN_MCP_PUBLIC_BASE_URL", "https://mezan.test")
    monkeypatch.setenv("MEZAN_MCP_RESOURCE_URL", "https://mezan.test/api/ai/mcp")
    monkeypatch.setenv("MEZAN_MCP_METADATA_URL", "https://mezan.test/.well-known/oauth-protected-resource")
    called = []
    def rpc(endpoint, token, request_id, method, params=None):
        if method == "initialize":
            return {"serverInfo": {"name": "Mezan MCP Gateway"}}
        if method == "tools/list":
            tools = tool_descriptors()
            if unsafe_annotations:
                next(t for t in tools if t["name"] == "mezan_google_ads_execute")["annotations"]["readOnlyHint"] = True
            return {"tools": tools}
        assert method == "tools/call"
        if not token:
            return _authentication_tool_result()
        name = params["name"]
        called.append(name)
        assert name in {"mezan_health", "mezan_google_ads_accounts"}
        data = {"access": "read-only", "qoyod_network_access": False} if name == "mezan_health" else {"source": "mezan_google_ads_connections", "accounts": []}
        return {"isError": False, "structuredContent": data}
    monkeypatch.setattr(verifier, "_rpc", rpc)
    monkeypatch.setattr(verifier, "_request_json", lambda *a, **kw: (200, {"content-type": "application/json"}, protected_resource_metadata()))
    monkeypatch.setattr(verifier, "_verify_authorization_server_contract", lambda issuer: None)
    if unsafe_annotations:
        with pytest.raises(verifier.VerificationError, match="unsafe effect annotations"):
            verifier.verify("https://mezan.test/api/ai/mcp", "test-token", google_write=True)
        assert called == []
    else:
        verifier.verify("https://mezan.test/api/ai/mcp", "test-token", google_write=True)
        assert called == ["mezan_health", "mezan_google_ads_accounts"]
