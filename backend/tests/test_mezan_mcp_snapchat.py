"""Snapchat MCP authorization and native-service contract; no live ad writes."""
from copy import deepcopy
import json

from fastapi import FastAPI
import httpx
from mongomock_motor import AsyncMongoMockClient
import pytest
import pytest_asyncio

from mezan_mcp import snapchat
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.security import Principal

ISSUER = "https://issuer.example.test/"
OWNER = "owner-1"
ACCOUNT = "efcdd251-9a4f-4dc0-8358-6a1a91f8892a"


@pytest_asyncio.fixture
async def harness(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_SNAPCHAT_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_SNAPCHAT_WRITE_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", ISSUER)
    db = AsyncMongoMockClient().test
    identity = Principal("subject", OWNER, frozenset({"mezan:read", snapchat.READ_SCOPE, snapchat.WRITE_SCOPE}))
    await db.users.insert_one({"id": OWNER, "role": "owner"})
    await db[BINDINGS].insert_one({"_id": binding_id(ISSUER, "subject", OWNER), "issuer": ISSUER,
        "subject": "subject", "tenant_id": OWNER, "actor_id": OWNER, "enabled": True,
        "snapchat_ads_read_enabled": True, "snapchat_ads_write_enabled": True})
    app = FastAPI()
    state = {"db": db, "identity": identity}
    async def auth(_request):
        return state["identity"]
    app.include_router(make_mezan_mcp_router(db, auth_dependency=auth))
    async def rpc(name, args=None, authorization=True):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mezan.test") as client:
            response = await client.post("/api/ai/mcp", headers={"Authorization": "Bearer test"} if authorization else {},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "mezan_snapchat_" + name, "arguments": args or {}}})
        assert response.status_code == 200
        return response.json()
    state["rpc"] = rpc
    return state


def test_discovery_is_opt_in_and_file_extension_is_host_compatible(monkeypatch):
    from mezan_mcp.gateway import tool_descriptors
    monkeypatch.delenv("MEZAN_MCP_SNAPCHAT_READ_ENABLED", raising=False)
    assert not [t for t in tool_descriptors() if t["name"].startswith("mezan_snapchat_")]
    monkeypatch.setenv("MEZAN_MCP_SNAPCHAT_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_SNAPCHAT_WRITE_ENABLED", "true")
    tools = {t["name"]: t for t in tool_descriptors() if t["name"].startswith("mezan_snapchat_")}
    assert {"accounts", "profiles", "pixels", "search_products", "targeting_options", "workspace",
            "save_draft", "preview", "execute", "publication", "reconcile", "upload_file_video",
            "media_status", "change_preview", "change_execute", "change_proposal", "change_reconcile"} <= {
                t.removeprefix("mezan_snapchat_") for t in tools}
    upload = tools["mezan_snapchat_upload_file_video"]
    assert upload["_meta"]["openai/fileParams"] == ["file"]
    assert upload["annotations"]["readOnlyHint"] is False
    assert tools["mezan_snapchat_execute"]["annotations"]["destructiveHint"] is True
    assert tools["mezan_snapchat_workspace"]["annotations"]["readOnlyHint"] is True
    for tool in tools.values():
        assert snapchat.READ_SCOPE in tool["securitySchemes"][0]["scopes"]
        assert tool["securitySchemes"] == tool["_meta"]["securitySchemes"]
    schema = tools["mezan_snapchat_preview"]["inputSchema"]
    assert {"daily_budget_micro", "lifetime_budget_micro", "lifetime_spend_cap_micro", "end_time", "targeting"} <= set(schema["properties"])


@pytest.mark.asyncio
async def test_owner_binding_and_scopes_fail_before_native_access(harness, monkeypatch):
    h = harness
    async def forbidden(*args, **kwargs):
        raise AssertionError("native service accessed without permission")
    monkeypatch.setattr(snapchat, "_read_accounts", forbidden)
    h["identity"] = Principal("subject", OWNER, frozenset({"mezan:read"}))
    result = (await h["rpc"]("accounts"))["result"]
    assert result["isError"]
    assert result["structuredContent"]["error"] == "snapchat_mcp_read_scope_required"
    assert "insufficient_scope" in result["_meta"]["mcp/www_authenticate"][0]
    h["identity"] = Principal("subject", "owner-2", frozenset({"mezan:read", snapchat.READ_SCOPE}))
    result = (await h["rpc"]("accounts"))["result"]
    assert result["structuredContent"]["error"] == "snapchat_mcp_binding_required"
    h["identity"] = Principal("subject", OWNER, frozenset({"mezan:read", snapchat.READ_SCOPE}))
    result = (await h["rpc"]("execute", {"publication_id": "a" * 64,
        "confirm_token": "approved-plan-token-123", "expected_revision": 1}))["result"]
    assert result["structuredContent"]["error"] == "snapchat_mcp_write_scope_required"


@pytest.mark.asyncio
async def test_disabled_owner_cannot_read_accounts(harness):
    await harness["db"].users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
    result = (await harness["rpc"]("accounts"))["result"]
    assert result["structuredContent"]["error"] == "snapchat_mcp_active_owner_required"


@pytest.mark.asyncio
async def test_accounts_use_bound_owner_and_preserve_currency(harness, monkeypatch):
    async def accounts(db, owner):
        assert owner == OWNER
        return {"accounts": [{"account_id": ACCOUNT, "currency": "USD", "timezone": "America/Los_Angeles"},
                             {"account_id": "sa-account", "currency": "SAR", "timezone": "Asia/Riyadh"}]}
    monkeypatch.setattr(snapchat, "_read_accounts", accounts)
    result = (await harness["rpc"]("accounts"))["result"]
    assert not result["isError"]
    assert [a["currency"] for a in result["structuredContent"]["accounts"]] == ["USD", "SAR"]


def test_output_keeps_approval_identity_and_drops_credentials():
    sample = {"confirm_token": "-aB123_token_98xy", "publication_id": "ab" * 32,
              "product_id": "1632717766", "pixel_id": "5555555555", "account_id": ACCOUNT,
              "access_token": "must-never-leak", "refresh_token": "also-private", "download_url": "signed-private",
              "user_id": OWNER, "profile_properties": {"profile_id": "5111111111"}}
    output = snapchat.safe_output(deepcopy(sample))
    assert output["confirm_token"] == sample["confirm_token"]
    assert output["pixel_id"] == sample["pixel_id"]
    assert output["profile_properties"]["profile_id"] == "5111111111"
    assert output["publication_id"] == sample["publication_id"]
    assert not {"access_token", "refresh_token", "download_url", "user_id"}.intersection(output)


@pytest.mark.asyncio
async def test_profile_failure_exposes_actionable_safe_diagnostics(harness, monkeypatch):
    from fastapi import HTTPException
    async def fail(*args, **kwargs):
        raise HTTPException(403, {"code": "snapchat_media_profile_permission_required",
            "needs_reauth": True, "reason": "app_allowlist_or_profile_role_required",
            "access_token": "never-return-this"})
    monkeypatch.setattr(snapchat, "_read_profiles", fail)
    result = (await harness["rpc"]("profiles", {"account_id": ACCOUNT}))["result"]
    assert result["isError"]
    assert result["structuredContent"]["error"] == "snapchat_media_profile_permission_required"
    assert result["structuredContent"]["needs_reauth"] is True
    assert "never-return-this" not in json.dumps(result)


@pytest.mark.asyncio
async def test_anonymous_tool_execution_still_challenges(harness):
    result = (await harness["rpc"]("accounts", authorization=False))["result"]
    assert result["isError"] and result["_meta"]["mcp/www_authenticate"]


@pytest.mark.asyncio
async def test_country_options_use_official_response_shape():
    class Provider:
        async def _request(self, method, path, params):
            assert method == "GET" and path == "/targeting/v1/options" and params == {"country_code": "sa"}
            return {"request_status": "SUCCESS", "targeting_option": {"snap_ads": [
                "demographics:age_min_max", "demographics:gender", "interests:slc", "segments:pixel"]}}
    result = await snapchat._targeting(Provider(), {"account_id": ACCOUNT, "country": "SA"})
    assert result["targeting_options"]["snap_ads"][-1] == "segments:pixel" and result["complete"]


@pytest.mark.asyncio
async def test_interrupted_publication_resumes_same_native_identity(harness, monkeypatch):
    from integrations_control_center import snapchat_campaign_publication as native
    calls = []
    row = {"publication_id": "a" * 64, "status": "interrupted"}
    async def load(db, owner, publication_id):
        assert owner == OWNER and publication_id == row["publication_id"]
        return deepcopy(row)
    monkeypatch.setattr(native, "_load", load)
    monkeypatch.setattr(native, "_public", lambda value: value)
    monkeypatch.setattr(native, "_assert_grant", lambda value, leased=False: calls.append("native_grant_checked"))
    monkeypatch.setattr(native, "schedule_publication", lambda db, owner, identity: calls.append(identity))
    result = (await harness["rpc"]("execute", {"publication_id": row["publication_id"],
        "confirm_token": "original-approval-token", "expected_revision": 1}))["result"]
    assert not result["isError"]
    assert calls == ["native_grant_checked", row["publication_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("currency,timezone_name", [("USD", "America/Los_Angeles"), ("SAR", "Asia/Riyadh")])
async def test_complete_native_mcp_scenario_on_local_isolated_store(monkeypatch, currency, timezone_name):
    # The same scenario also runs on actual Mongo in the native publication CI.
    # Here only Mongo is an in-memory collaborator; native APIs and the HTTP
    # boundary remain real. Never replace native authorization or write fences.
    from .test_snapchat_campaign_publication_mongo import (
        publication_environment, test_mcp_gift_video_product_100_total_50_native_chain,
    )
    environment = await publication_environment.__wrapped__(AsyncMongoMockClient().test, monkeypatch)
    await test_mcp_gift_video_product_100_total_50_native_chain(environment, monkeypatch, currency, timezone_name)
