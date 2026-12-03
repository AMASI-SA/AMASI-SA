"""MCP writes use the native gateway; only the provider boundary is simulated."""
from datetime import timedelta
from fastapi import FastAPI
import pytest
import pytest_asyncio

from tests.test_mezan_mcp_google_ads import h, payload, ACCOUNT, OTHER, ISSUER
from tests.test_google_ads_management import Provider, draft
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.security import Principal

WRITE_SCOPE = "mezan:google_ads:write"


@pytest_asyncio.fixture
async def w(h, monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "true")
    h.identity = Principal(h.identity.subject, h.identity.tenant_id, h.identity.scopes | {WRITE_SCOPE})
    await h.db[BINDINGS].update_many({}, {"$set": {"google_ads_write_enabled": True}})
    h.provider = Provider()
    async def auth(_request):
        return h.identity
    h.app = FastAPI()
    h.app.include_router(make_mezan_mcp_router(h.db, auth_dependency=auth,
        google_client_factory=lambda token, account: h.provider))
    return h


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


def test_opaque_approval_ids_survive_sanitization():
    from mezan_mcp.google_ads import safe_output
    digest = "a" * 20 + "512345678" + "b" * 35
    proposal_id = "a" * 10 + "512345678" + "b" * 13
    result = safe_output({"confirmation_digest": digest, "proposal_id": proposal_id,
        "name": "Call 512345678", "access_token": "private"})
    assert result["confirmation_digest"] == digest and result["proposal_id"] == proposal_id
    assert "512345678" not in result["name"] and "access_token" not in result
