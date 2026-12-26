"""Native callsite contracts; HTTP providers remain disposable test transports."""
from copy import deepcopy
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

from fastapi import HTTPException
import httpx
import pytest

from mezan_mcp import ai_ads_authority as authority
from tests.test_mezan_mcp_ai_ads_authority import (
    NOW, activated, budget, db, permit,
)
from tests.test_google_ads_management import (
    ACCOUNT as GOOGLE_ACCOUNT, OWNER as GOOGLE_OWNER, db as google_db, mongo_uri,
    provider as google_provider, preview as google_preview,
)
from tests.test_tiktok_campaign_management import (
    environment as tiktok_environment, prepare as tiktok_prepare,
)
from tests.test_snapchat_management_execution_hardening_v1 import (
    _DB, _Provider, _approved_row, _operation, _prepare,
)
from tests.test_meta_campaign_management import DB as MetaDB, Client as MetaClient
from tests.test_campaign_ai_meta_provider_uncertainty_p0_4 import (
    _Client as LegacyClient, _Response as LegacyResponse, _prepare_meta_test,
)
from tests.test_snapchat_campaign_publication import (
    environment as publication_environment, approved as publication_approved,
)
from integrations_control_center import snapchat_campaign_publication as publication
from integrations_control_center import (
    google_ads_management as google, meta_campaign_management as meta,
    snapchat_campaign_management as snapchat, tiktok_campaign_management as tiktok,
)
import campaign_ai_monitor_legacy as legacy


@pytest.mark.asyncio
async def test_shared_hook_requires_server_reservation_for_existing_autonomy(db):
    await activated(db)
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id="native-autonomy-proposal", operation={"status": "ACTIVE"},
            automated=True, now=NOW)
    assert error.value.detail["code"] == "ai_ads_server_execution_binding_required"


@pytest.mark.asyncio
async def test_shared_hook_preserves_manual_owner_approval_without_ai_binding(db):
    await activated(db)
    result = await authority.enforce_native_dispatch(db, "owner", platform="google",
        proposal_id="owner-reviewed-manual", operation={"status": "PAUSED"}, automated=False, now=NOW)
    assert result == {"required": False}


@pytest.mark.asyncio
async def test_shared_hook_derives_agent_only_from_saved_native_permit(db):
    await activated(db)
    operation = {"campaign": "campaign", "budget_native": "100"}
    value = replace(permit(), operation_digest=authority.native_operation_digest(operation))
    claim = await authority.reserve_native_action(db, "owner", value, budget(), now=NOW)
    preflight = await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
        proposal_id=value.proposal_id, operation=operation, automated=True, phase="preflight", now=NOW)
    assert preflight["dispatch_claimed"] is False
    assert (await authority.read_status(db, "owner", now=NOW))["today"]["dispatch_claimed"] == 0
    dispatch = await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
        proposal_id=value.proposal_id, operation=operation, automated=True, now=NOW)
    assert dispatch["reservation_id"] == claim["reservation_id"]
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id=value.proposal_id, operation=operation, automated=True, now=NOW)
    assert error.value.detail["code"] == "ai_ads_dispatch_already_claimed"


@pytest.mark.asyncio
async def test_saved_native_snapchat_binding_cannot_be_hidden_as_manual(db):
    await activated(db)
    await db.mezan_snapchat_ai_proposal_bindings_v1.insert_one({
        "user_id": "owner", "proposal_id": "bound-native", "execution_id": "native-execution"})
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id="bound-native", operation={"status": "ACTIVE"}, automated=False, now=NOW)
    assert error.value.detail["code"] == "ai_ads_server_execution_binding_required"


@pytest.mark.asyncio
async def test_saved_campaign_ai_origin_cannot_be_hidden_as_manual_snapchat_proposal(db):
    await activated(db)
    await db.mezan_snapchat_campaign_proposals_v1.insert_one({
        "user_id": "owner", "proposal_id": "server-origin",
        "ai_execution_origin": {"kind": "campaign_ai", "execution_id": "saved-native-job"}})
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id="server-origin", operation={"status": "ACTIVE"}, automated=False, now=NOW)
    assert error.value.detail["code"] == "ai_ads_server_execution_binding_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_during_token", [False, True])
async def test_shared_snapchat_actual_http_callback_after_credential_refresh(db, monkeypatch, stop_during_token):
    await activated(db)
    operation = snapchat.build_snapchat_operation(snapchat.SnapchatManagementProposalInput(
        action="campaign.update", account_id="account", target_id="campaign",
        payload={"status": "PAUSED"}, reason="synthetic global transport guard",
        idempotency_key="global-transport"))
    value = replace(permit(amount="0", action="pause"),
                    operation_digest=authority.native_operation_digest(operation))
    await authority.reserve_native_action(db, "owner", value, None, now=NOW)
    provider = snapchat.SnapchatManagementProvider(db, "owner")
    events, requests = [], []
    async def token():
        events.append("credential")
        if stop_during_token:
            await authority.emergency_stop(db, "owner", "owner", now=NOW)
        return "synthetic-token"
    provider.context.access_token = token
    async def authorize():
        events.append("global_final_claim")
        return await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id=value.proposal_id, operation=operation, automated=True, now=NOW)
    async def handler(request):
        requests.append(request)
        events.append("transport")
        return httpx.Response(200, json={"request_status": "SUCCESS", "campaigns": [{
            "sub_request_status": "SUCCESS", "campaign": {"id": "campaign", "status": "PAUSED"}}]})
    original_client = httpx.AsyncClient
    monkeypatch.setattr(snapchat.httpx, "AsyncClient",
                        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs))
    if stop_during_token:
        with pytest.raises(snapchat.SnapchatFinalAuthorizationNotSent) as error:
            await provider.execute(operation, final_authorizer=authorize)
        assert error.value.detail["code"] == "ai_ads_emergency_stopped"
        assert requests == []
        assert events == ["credential", "global_final_claim"]
    else:
        await provider.execute(operation, final_authorizer=authorize)
        assert events == ["credential", "global_final_claim", "transport"]
        assert len(requests) == 1
        assert (await authority.read_status(db, "owner", now=NOW))["today"]["dispatch_claimed"] == 1


@pytest.mark.asyncio
async def test_google_live_mutate_cannot_cross_rejected_shared_fence(google_db, google_provider, monkeypatch):
    proposal = await google_preview(google_db)
    events = []
    async def guard(*args, **kwargs):
        events.append(kwargs)
        raise HTTPException(409, {"code": "synthetic_shared_stop"})
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    result = await google.execute_google_proposal(google_db, GOOGLE_OWNER, proposal["proposal_id"],
                                                 proposal["confirmation_digest"])
    assert result["status"] == "uncertain"
    assert result["submission_started"] is True
    assert google_provider.writes == 0
    assert events and events[-1]["platform"] == "google"
    assert events[-1].get("phase", "dispatch") == "dispatch"
    assert events[-1]["proposal_id"] == proposal["proposal_id"]


@pytest.mark.asyncio
async def test_google_validate_only_does_not_claim_shared_admission(google_db, google_provider, monkeypatch):
    guard = AsyncMock(side_effect=AssertionError("validate_only must not claim admission"))
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    await google_preview(google_db)
    assert google_provider.preflights == 1
    guard.assert_not_awaited()


@pytest.mark.asyncio
async def test_tiktok_policy_callback_precedes_shared_final_claim_and_http(tiktok_environment, monkeypatch):
    database, state = tiktok_environment
    proposal = await tiktok_prepare(database, state)
    events = []
    async def native():
        events.append("native_policy")
    async def guard(*args, **kwargs):
        phase = kwargs.get("phase", "dispatch")
        events.append("shared_" + phase)
        assert kwargs["automated"] is True
        if phase == "dispatch":
            raise HTTPException(409, {"code": "synthetic_shared_stop"})
        return {"required": True}
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    with pytest.raises(HTTPException):
        await tiktok.execute_tiktok_campaign(database, "owner", proposal["proposal_id"],
            proposal["confirmation_digest"], provider_factory=state.factory, authorization_check=native)
    assert events == ["shared_preflight", "native_policy", "shared_dispatch"]
    assert state.writes == []


@pytest.mark.asyncio
async def test_snapchat_outer_preflight_does_not_consume_final_claim(monkeypatch):
    _prepare(monkeypatch)
    database = _DB()
    operation = _operation()
    row = _approved_row("snap-native", operation)
    database[snapchat.PROPOSAL_COLLECTION].rows.append(deepcopy(row))
    provider = _Provider(row["original_snapshot"])
    events = []
    async def guard(*args, **kwargs):
        phase = kwargs.get("phase", "dispatch")
        events.append(phase)
        if phase == "dispatch":
            raise HTTPException(409, {"code": "synthetic_shared_stop"})
        return {"required": True}
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    with pytest.raises(HTTPException):
        await snapchat.execute_snapchat_management_proposal(database, "owner-1", "owner-1",
            row["proposal_id"], provider=provider)
    assert events == ["preflight", "dispatch"]
    assert provider.executions == []


@pytest.mark.asyncio
async def test_meta_proposal_and_clone_fail_before_first_post_under_shared_stop(monkeypatch):
    for action in ("update_status", "clone_campaign"):
        database = MetaDB()
        await database[meta.COLLECTION].insert_one({"user_id": "owner", "proposal_id": "meta-native",
            "account_id": "act_799", "entity_id": "campaign-1", "entity_type": "campaign",
            "action": action, "status": "previewed", "planned": {"status": "PAUSED", "new_name": "clone"},
            "field": "status"})
        MetaClient.posts = []
        monkeypatch.setattr(meta, "_credential", AsyncMock(return_value="synthetic"))
        monkeypatch.setattr(meta, "inspect_meta_management_readiness",
                            AsyncMock(return_value={"accounts": [{"account_id": "act_799", "ready": True}]}))
        monkeypatch.setattr(meta.httpx, "AsyncClient", MetaClient)
        async def guard(*args, **kwargs):
            if kwargs.get("phase") == "preflight":
                return {"required": True}
            raise HTTPException(409, {"code": "synthetic_shared_stop"})
        monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
        with pytest.raises(HTTPException) as error:
            await meta.execute_meta_proposal(database, "owner", "meta-native")
        assert MetaClient.posts == []
        assert error.value.detail["code"] in {"synthetic_shared_stop", "ai_ads_multistep_native_binding_required"}


@pytest.mark.asyncio
async def test_meta_legacy_ai_direct_post_is_guarded_and_denial_is_not_network_uncertainty(monkeypatch):
    client = LegacyClient([LegacyResponse(200, {"status": "ACTIVE", "daily_budget": "10000"})],
                          LegacyResponse(200, {"success": True}))
    await _prepare_meta_test(monkeypatch, client)
    events = []
    async def guard(*args, **kwargs):
        events.append(kwargs)
        raise HTTPException(409, {"code": "synthetic_shared_stop"})
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    with pytest.raises(HTTPException) as error:
        await legacy._execute_meta_approval(object(), "owner",
            {"action": "scale", "entity_level": "campaign", "change_percent": 10}, {"entity_id": "campaign-1"},
            snapshot_id="saved-snapshot", recommendation_id="saved-advice", snapshot_digest="saved-digest")
    assert error.value.detail["code"] == "synthetic_shared_stop"
    assert client.posts == 0
    assert events[0]["automated"] is True
    assert events[0]["proposal_id"] == authority.legacy_campaign_proposal_id(
        "saved-snapshot", "saved-advice", "saved-digest")


def test_legacy_meta_native_execution_identity_binds_snapshot_and_recommendation():
    assert authority.legacy_campaign_proposal_id("one", "advice", "digest") != authority.legacy_campaign_proposal_id(
        "two", "advice", "digest")
    assert authority.legacy_campaign_proposal_id("one", "advice", "digest") != authority.legacy_campaign_proposal_id(
        "one", "another", "digest")


@pytest.mark.asyncio
async def test_mcp_server_origin_refuses_missing_binding_without_leaking_to_human_web_task(db):
    await activated(db)
    async def ai_request():
        with authority.mcp_ai_origin("owner"):
            await asyncio.sleep(0)
            with pytest.raises(HTTPException) as error:
                await authority.enforce_native_dispatch(db, "owner", platform="google",
                    proposal_id="owner-shaped-mcp-proposal", operation={"status": "ACTIVE"}, now=NOW)
            return error.value.detail["code"]
    async def human_request():
        await asyncio.sleep(0)
        return await authority.enforce_native_dispatch(db, "owner", platform="google",
            proposal_id="human-reviewed", operation={"status": "PAUSED"}, now=NOW)
    ai, human = await asyncio.gather(ai_request(), human_request())
    assert ai == "ai_ads_server_execution_binding_required"
    assert human == {"required": False}
    assert authority.request_is_ai("owner") is False


@pytest.mark.asyncio
async def test_google_preview_persists_server_origin_for_later_native_execution(google_db, google_provider, monkeypatch):
    with authority.mcp_ai_origin(GOOGLE_OWNER["user_id"]):
        proposal = await google_preview(google_db)
    stored = await google_db[google.PROPOSALS].find_one({"proposal_id": proposal["proposal_id"]})
    assert stored["server_ai_origin"] is True
    assert authority.request_is_ai(GOOGLE_OWNER["user_id"]) is False
    assert google.digest(google.immutable(stored)) == proposal["confirmation_digest"]
    calls = []
    async def guard(*args, **kwargs):
        calls.append(kwargs)
        return {"required": False}
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    await google.execute_google_proposal(google_db, GOOGLE_OWNER, proposal["proposal_id"], proposal["confirmation_digest"])
    assert calls[-1]["automated"] is True


@pytest.mark.asyncio
async def test_tiktok_preview_persists_server_origin_without_client_agent_input(tiktok_environment, monkeypatch):
    database, state = tiktok_environment
    with authority.mcp_ai_origin("owner"):
        proposal = await tiktok_prepare(database, state)
    stored = await database[tiktok.COLLECTION].find_one({"proposal_id": proposal["proposal_id"]})
    assert stored["server_ai_origin"] is True
    assert tiktok._digest(tiktok._immutable(stored)) == proposal["confirmation_digest"]
    calls = []
    async def guard(*args, **kwargs):
        calls.append(kwargs)
        return {"required": False}
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    await tiktok.execute_tiktok_campaign(database, "owner", proposal["proposal_id"],
        proposal["confirmation_digest"], provider_factory=state.factory)
    assert calls[-1]["automated"] is True


@pytest.mark.asyncio
async def test_snapchat_publication_restores_saved_mcp_origin_after_worker_restart(publication_environment, monkeypatch):
    env = publication_environment
    monkeypatch.setenv("MEZAN_ATTRIBUTION_SIGNING_SECRET", "synthetic-origin-test-only")
    with authority.mcp_ai_origin("owner"):
        job = await publication_approved(env)
    assert env.db[publication.PUBLICATION_COLLECTION].rows[0]["server_ai_origin"] is True
    assert authority.request_is_ai("owner") is False
    calls = []
    async def guard(*args, **kwargs):
        calls.append((kwargs.get("phase", "dispatch"), authority.request_is_ai("owner")))
        return {"required": False}
    monkeypatch.setattr(authority, "enforce_native_dispatch", guard)
    await publication.run_publication(env.db, "owner", job["publication_id"])
    assert env.writes == list(publication.ACTIONS)
    assert [phase for phase, _ in calls] == ["preflight", "dispatch"] * 4
    assert all(origin for _, origin in calls)
    assert authority.request_is_ai("owner") is False
