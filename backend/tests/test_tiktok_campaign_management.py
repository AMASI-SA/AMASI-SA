"""Real disposable Mongo + HTTP transport contracts; no live provider writes."""
import asyncio
from copy import deepcopy
from datetime import timedelta
import json
import os
import uuid

from cryptography.fernet import Fernet
from fastapi import HTTPException
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import ValidationError
import pytest
import pytest_asyncio

from integrations_control_center import tiktok_campaign_management as management
from integrations_control_center.tiktok_oauth_security import encrypt_tiktok_token


def payload(action="rename", **values):
    result = {"action": action, "account_id": "70001", "campaign_id": "1111",
              "campaign_name": "New name", "reason": "Explicit owner review", "idempotency_key": "owner_request_1"}
    if action not in {"rename", "create"}:
        result.pop("campaign_name")
    if action == "create":
        result.pop("campaign_id"); result["budget_native"] = 100.0
    if action in {"enable", "set_budget"}:
        result["spend_ceiling_native"] = 200.0
    if action == "set_budget":
        result["budget_native"] = 150.0
    return management.TikTokCampaignProposalInput(**{**result, **values})


class ProviderState:
    def __init__(self):
        self.row = {"advertiser_id": "70001", "campaign_id": "1111", "campaign_name": "Old name",
                    "operation_status": "ENABLE", "secondary_status": "CAMPAIGN_STATUS_ENABLE",
                    "objective_type": "WEB_CONVERSIONS", "budget": "100.00", "budget_mode": "BUDGET_MODE_DAY",
                    "budget_optimize_on": False, "budget_auto_adjust_strategy": None, "sales_destination": "WEBSITE"}
        self.rows = {"1111": self.row}; self.manual = False; self.calls = []; self.writes = []
        self.behavior = None; self.currency = "SAR"; self.waiting = asyncio.Event(); self.release = asyncio.Event()

    async def handle(self, request):
        assert request.url.host == "business-api.tiktok.com"
        assert request.headers["Access-Token"] == "disposable-fixture-token"
        self.calls.append((request.method, request.url.path, dict(request.url.params)))
        path = request.url.path
        if path.endswith("/advertiser/info/"):
            assert json.loads(request.url.params["advertiser_ids"]) == ["70001"]
            data = {"list": [{"advertiser_id": "70001", "currency": self.currency}]}
        elif request.method == "GET":
            assert request.url.params["page_size"] == "1"
            ids = json.loads(request.url.params["filtering"])["campaign_ids"]
            assert len(ids) == 1
            rows = [] if self.manual and "/smart_plus/" in path else [deepcopy(self.rows[ids[0]])] if ids[0] in self.rows else []
            data = {"list": rows, "page_info": {"total_number": len(rows), "total_page": 1}}
            if self.behavior == "oversized":
                data["unused_provider_blob"] = "x" * management.MAX_RESPONSE_BYTES
        else:
            body = json.loads(request.content); self.writes.append((path, body))
            assert body["advertiser_id"] == "70001"
            if self.behavior == "wait":
                self.waiting.set(); await self.release.wait()
            if path.endswith("/campaign/create/"):
                assert body["operation_status"] == "DISABLE"
                assert body["request_id"].isdigit() and 0 < int(body["request_id"]) < 2**63
                self.rows["2222"] = {**deepcopy(self.row), **body, "campaign_id": "2222", "secondary_status": "CAMPAIGN_STATUS_DISABLE"}
                data = {} if self.behavior == "missing_id" else {"campaign_id": "2222"}
            else:
                identifier = body.get("campaign_id") or body["campaign_ids"][0]
                self.rows[identifier].update({key: value for key, value in body.items() if key in self.row})
                data = {"campaign_id": identifier}
            if self.behavior == "timeout_after_write":
                raise httpx.ReadTimeout("fixture timeout", request=request)
            if self.behavior == "wrong_verification":
                self.rows[body.get("campaign_id") or "2222"]["campaign_name"] = "Unconfirmed name"
            if self.behavior == "unbounded_after_write":
                self.rows[body.get("campaign_id") or body["campaign_ids"][0]]["budget_mode"] = "BUDGET_MODE_INFINITE"
            if self.behavior == "auto_increase_after_write":
                self.rows[body.get("campaign_id") or body["campaign_ids"][0]]["budget_auto_adjust_strategy"] = "AUTO_BUDGET_INCREASE"
        return httpx.Response(200, json={"code": 0, "data": data})

    def factory(self, token):
        return management.TikTokCampaignProvider(token, transport=httpx.MockTransport(self.handle))


@pytest_asyncio.fixture
async def environment(monkeypatch):
    mongo_url = os.environ.get("TEST_TIKTOK_MONGO_URL")
    if not mongo_url:
        pytest.skip("Explicit disposable TEST_TIKTOK_MONGO_URL required")
    client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=2000)
    await client.admin.command("ping")
    db = client["tiktok_management_test_" + uuid.uuid4().hex]
    for name, value in {"TIKTOK_MARKETING_APP_ID": "fixture-app", "TIKTOK_MARKETING_APP_SECRET": "fixture-secret",
        "TIKTOK_TOKEN_ENC_KEY": Fernet.generate_key().decode(), "JWT_SECRET": "fixture-state-secret",
        "TIKTOK_MARKETING_REDIRECT_URI": "https://example.test/api/tiktok/callback"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(management.governor, "peek", lambda: ("normal", None))
    await db.mezan_integrations_v2.insert_one({"user_id": "owner", "provider": "tiktok_ads", "connection_status": "connected", "connection_provenance": "api_connection"})
    await db.mezan_integration_accounts_v2.insert_one({"user_id": "owner", "provider": "tiktok_ads", "ad_account_id": "70001", "connection_status": "connected", "connection_provenance": "api_connection", "display_name": "Fixture account", "currency": "SAR"})
    await db[management.TIKTOK_CREDENTIALS_COLLECTION].insert_one({"user_id": "owner", "provider": "tiktok_ads", "advertiser_ids": ["70001"], "access_token_ciphertext": encrypt_tiktok_token("disposable-fixture-token"), "updated_at": "epoch-1"})
    state = ProviderState()
    try:
        yield db, state
    finally:
        await client.drop_database(db.name); client.close()


async def prepare(db, state, data=None):
    return await management.preview_tiktok_campaign(db, "owner", data or payload(), provider_factory=state.factory)


async def execute(db, state, proposal):
    return await management.execute_tiktok_campaign(db, "owner", proposal["proposal_id"], proposal["confirmation_digest"], provider_factory=state.factory)


@pytest.mark.asyncio
async def test_native_owner_preview_is_read_only_and_same_input_is_idempotent(environment):
    db, state = environment
    one = await prepare(db, state); two = await prepare(db, state)
    assert one["proposal_id"] == two["proposal_id"] and one["status"] == "previewed"
    assert one["provider_write_reached"] is False and state.writes == []
    assert all(method == "GET" for method, _, _ in state.calls)
    assert "user_id" not in one and "auth_epoch" not in one and "access_token_ciphertext" not in json.dumps(one)


@pytest.mark.asyncio
async def test_owner_can_execute_verified_name_change_once(environment):
    db, state = environment
    proposal = await prepare(db, state); one = await execute(db, state, proposal); two = await execute(db, state, proposal)
    assert one["status"] == two["status"] == "completed" and one["verified"] is True
    assert one["after"]["campaign_name"] == "New name" and len(state.writes) == 1
    assert state.writes[0] == ("/open_api/v1.3/smart_plus/campaign/update/", {"advertiser_id": "70001", "campaign_id": "1111", "campaign_name": "New name"})
    assert (await db[management.FENCE_COLLECTION].find_one({"user_id": "owner"}))["status"] == "released"


@pytest.mark.asyncio
async def test_new_website_campaign_is_disabled_has_finite_budget_and_signed64_request_id(environment):
    db, state = environment
    proposal = await prepare(db, state, payload("create")); result = await execute(db, state, proposal)
    assert result["status"] == "completed" and result["created_campaign_id"] == "2222"
    body = state.writes[0][1]
    assert body["sales_destination"] == "WEBSITE" and body["budget_mode"] == "BUDGET_MODE_DAY"
    assert body["budget_optimize_on"] is False and body["budget"] == 100 and body["operation_status"] == "DISABLE"
    assert 0 < int(body["request_id"]) < 2**63


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["foreign_owner", "disconnected", "removed_advertiser", "revoked_connection"])
async def test_native_ownership_is_rechecked_before_every_provider_write(environment, change):
    db, state = environment
    proposal = await prepare(db, state)
    owner = "foreign" if change == "foreign_owner" else "owner"
    if change == "disconnected":
        await db.mezan_integration_accounts_v2.update_one({"user_id": "owner"}, {"$set": {"connection_status": "not_connected"}})
    if change == "removed_advertiser":
        await db[management.TIKTOK_CREDENTIALS_COLLECTION].update_one({"user_id": "owner"}, {"$set": {"advertiser_ids": []}})
    if change == "revoked_connection":
        await db.mezan_integrations_v2.update_one({"user_id": "owner"}, {"$set": {"connection_status": "not_connected"}})
    with pytest.raises(HTTPException) as error:
        await management.execute_tiktok_campaign(db, owner, proposal["proposal_id"], proposal["confirmation_digest"], provider_factory=state.factory)
    assert error.value.status_code == 404 and state.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["provider_drift", "expired", "modified_plan", "wrong_digest", "new_auth_epoch", "currency_changed"])
async def test_stale_or_modified_approval_never_reaches_provider_write(environment, change):
    db, state = environment
    proposal = await prepare(db, state)
    if change == "provider_drift": state.row["budget"] = "110.00"
    if change == "currency_changed": state.currency = "USD"
    if change == "expired":
        await db[management.COLLECTION].update_one({"proposal_id": proposal["proposal_id"]}, {"$set": {"expires_at": (management._now() - timedelta(seconds=1)).isoformat()}})
    if change == "modified_plan":
        await db[management.COLLECTION].update_one({"proposal_id": proposal["proposal_id"]}, {"$set": {"planned.campaign_name": "Injected name"}})
    if change == "new_auth_epoch":
        await db[management.TIKTOK_CREDENTIALS_COLLECTION].update_one({"user_id": "owner"}, {"$set": {"updated_at": "epoch-2"}})
    if change == "wrong_digest": proposal["confirmation_digest"] = "0" * 64
    with pytest.raises(HTTPException): await execute(db, state, proposal)
    assert state.writes == []


@pytest.mark.asyncio
async def test_idempotency_key_cannot_bind_changed_intent(environment):
    db, state = environment; await prepare(db, state)
    with pytest.raises(HTTPException) as error: await prepare(db, state, payload(campaign_name="Different name"))
    assert error.value.detail["code"] == "tiktok_management_idempotency_conflict" and state.writes == []


@pytest.mark.asyncio
async def test_legacy_campaign_pause_uses_legacy_endpoint_and_deleted_entity_is_blocked(environment):
    db, state = environment; state.manual = True; state.row["budget"] = "0"; state.row["budget_mode"] = "BUDGET_MODE_INFINITE"
    proposal = await prepare(db, state, payload("pause")); result = await execute(db, state, proposal)
    assert result["status"] == "completed" and state.writes[0][0] == "/open_api/v1.3/campaign/status/update/"
    state.row["secondary_status"] = "CAMPAIGN_STATUS_DELETE"
    with pytest.raises(HTTPException) as error: await prepare(db, state, payload("pause", idempotency_key="deleted_request"))
    assert error.value.detail["code"] == "tiktok_management_campaign_not_mutable" and len(state.writes) == 1


@pytest.mark.asyncio
async def test_dynamic_daily_budget_requires_ceiling_covering_125_percent(environment):
    db, state = environment; state.row["budget_mode"] = "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"; state.row["budget_optimize_on"] = True
    state.row["budget_auto_adjust_strategy"] = "UNSET"
    with pytest.raises(HTTPException) as error: await prepare(db, state, payload("set_budget", budget_native=100.0, spend_ceiling_native=124.99))
    assert error.value.detail["code"] == "tiktok_management_spend_ceiling_exceeded"
    proposal = await prepare(db, state, payload("set_budget", budget_native=100.0, spend_ceiling_native=125.0))
    assert proposal["financial_bound"]["maximum_native"] == "125.00"
    result = await execute(db, state, proposal); assert result["verified"] is True and len(state.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,optimize", [("BUDGET_MODE_DAY", False), ("BUDGET_MODE_TOTAL", False), ("BUDGET_MODE_TOTAL", True)])
async def test_fixed_budget_can_activate_when_conditional_strategy_field_is_absent(environment, mode, optimize):
    db, state = environment
    state.row.update(budget_mode=mode, budget_optimize_on=optimize, budget_auto_adjust_strategy=None, operation_status="DISABLE")
    proposal = await prepare(db, state, payload("enable", spend_ceiling_native=100.0))
    assert proposal["financial_bound"]["maximum_native"] == "100.00"
    assert proposal["financial_bound"]["period"] == ("lifetime" if mode == "BUDGET_MODE_TOTAL" else "day")
    result = await execute(db, state, proposal)
    assert result["verified"] is True and state.writes[0][1] == {"advertiser_id": "70001", "operation_status": "ENABLE", "campaign_ids": ["1111"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,optimize", [("BUDGET_MODE_DYNAMIC_DAILY_BUDGET", True), ("BUDGET_MODE_DYNAMIC_DAILY_BUDGET", False), ("BUDGET_MODE_DAY", True)])
async def test_missing_dynamic_strategy_or_incompatible_budget_contract_blocks_activation(environment, mode, optimize):
    db, state = environment
    state.row.update(budget_mode=mode, budget_optimize_on=optimize, budget_auto_adjust_strategy=None)
    with pytest.raises(HTTPException):
        await prepare(db, state, payload("enable"))
    assert state.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("behavior", ["unbounded_after_write", "auto_increase_after_write"])
async def test_financial_verification_cannot_complete_when_budget_contract_changes_during_write(environment, behavior):
    db, state = environment
    proposal = await prepare(db, state, payload("set_budget"))
    state.behavior = behavior
    result = await execute(db, state, proposal)
    assert result["status"] == "uncertain" and result["verified"] is False
    assert result["safe_error"] == "verification_mismatch" and len(state.writes) == 1
    assert (await db[management.FENCE_COLLECTION].find_one({"user_id": "owner"}))["status"] == "claimed"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["auto_increase", "infinite", "unclassified_budget", "legacy_finance"])
async def test_unproven_financial_basis_blocks_activation(environment, case):
    db, state = environment
    if case == "auto_increase": state.row["budget_auto_adjust_strategy"] = "AUTO_BUDGET_INCREASE"
    if case == "infinite": state.row["budget_mode"] = "BUDGET_MODE_INFINITE"
    if case == "unclassified_budget": state.row["budget_optimize_on"] = None
    if case == "legacy_finance": state.manual = True
    with pytest.raises(HTTPException): await prepare(db, state, payload("enable"))
    assert state.writes == []


@pytest.mark.asyncio
async def test_provider_currency_is_proven_and_never_assumed_to_be_sar(environment):
    db, state = environment; state.currency = "USD"
    proposal = await prepare(db, state, payload("create"))
    assert proposal["currency"] == "USD" and proposal["planned"]["budget"] == 100


@pytest.mark.asyncio
async def test_timeout_after_write_is_durable_uncertain_and_read_only_reconciliation_can_verify(environment, monkeypatch):
    db, state = environment; proposal = await prepare(db, state); state.behavior = "timeout_after_write"
    with pytest.raises(HTTPException) as error: await execute(db, state, proposal)
    assert error.value.detail["code"] == "tiktok_management_result_uncertain"
    row = await db[management.COLLECTION].find_one({"proposal_id": proposal["proposal_id"]})
    assert row["status"] == "uncertain" and row["provider_write_reached"] is True
    with pytest.raises(HTTPException): await execute(db, state, proposal)
    with pytest.raises(HTTPException) as early:
        await management.reconcile_tiktok_campaign(db, "owner", proposal["proposal_id"], provider_factory=state.factory)
    assert early.value.detail["code"] == "tiktok_management_reconciliation_wait"
    now = management._now(); monkeypatch.setattr(management, "_now", lambda: now + timedelta(minutes=6))
    result = await management.reconcile_tiktok_campaign(db, "owner", proposal["proposal_id"], provider_factory=state.factory)
    assert result["status"] == "completed" and len(state.writes) == 1


@pytest.mark.asyncio
async def test_create_missing_id_never_retries_or_duplicates_same_intent(environment):
    db, state = environment; proposal = await prepare(db, state, payload("create")); state.behavior = "missing_id"
    with pytest.raises(HTTPException): await execute(db, state, proposal)
    assert (await db[management.COLLECTION].find_one({"proposal_id": proposal["proposal_id"]}))["status"] == "uncertain"
    another = await prepare(db, state, payload("create", idempotency_key="another_create_request"))
    with pytest.raises(HTTPException) as error: await execute(db, state, another)
    assert error.value.detail["code"] == "tiktok_management_campaign_busy" and len(state.writes) == 1


@pytest.mark.asyncio
async def test_cancellation_after_submission_preserves_fence_and_blocks_duplicate(environment):
    db, state = environment; proposal = await prepare(db, state); state.behavior = "wait"
    task = asyncio.create_task(execute(db, state, proposal)); await asyncio.wait_for(state.waiting.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    row = await db[management.COLLECTION].find_one({"proposal_id": proposal["proposal_id"]})
    assert row["status"] == "uncertain" and row["provider_write_reached"] is True
    with pytest.raises(HTTPException): await execute(db, state, proposal)
    assert len(state.writes) == 1 and (await db[management.FENCE_COLLECTION].find_one({"user_id": "owner"}))["status"] == "claimed"


@pytest.mark.asyncio
async def test_bounded_json_response_and_resource_admission_refuse_before_any_write(environment):
    db, state = environment; state.behavior = "oversized"
    with pytest.raises(HTTPException) as error: await prepare(db, state)
    assert error.value.detail["code"] == "tiktok_management_response_limit" and state.writes == []
    await management._slot.acquire()
    try:
        with pytest.raises(HTTPException) as busy: await management.preview_tiktok_campaign(object(), "owner", payload())
        assert busy.value.status_code == 503
    finally:
        management._slot.release()


def test_schema_forbids_tenant_override_and_unbounded_mutation_payload():
    with pytest.raises(ValidationError): payload(user_id="foreign")
    with pytest.raises(ValidationError): payload(operation_status="DELETE")
    with pytest.raises(ValidationError): payload("set_budget", spend_ceiling_native=None)
    with pytest.raises(ValidationError): payload("create", budget_native=float("inf"))


@pytest.mark.asyncio
async def test_verified_success_is_not_reclassified_when_fence_journal_is_unavailable(environment):
    db, state = environment; proposal = await prepare(db, state)

    class UnavailableFence:
        def __getattr__(self, name): return getattr(db[management.FENCE_COLLECTION], name)
        async def update_one(self, query, update, **options):
            if update.get("$set", {}).get("status") == "released":
                raise RuntimeError("fixture finalization unavailable")
            return await db[management.FENCE_COLLECTION].update_one(query, update, **options)

    class Database:
        def __getattr__(self, name): return getattr(db, name)
        def __getitem__(self, name):
            return UnavailableFence() if name == management.FENCE_COLLECTION else db[name]

    result = await execute(Database(), state, proposal)
    stored = await db[management.COLLECTION].find_one({"proposal_id": proposal["proposal_id"]})
    assert result["status"] == stored["status"] == "completed" and result["verified"] is True
    assert len(state.writes) == 1
    assert result["local_finalization_pending"] is True
    calls = len(state.calls)
    repaired = await management.reconcile_tiktok_campaign(db, "owner", proposal["proposal_id"], provider_factory=state.factory)
    assert repaired["status"] == "completed" and repaired["local_finalization_pending"] is False
    assert len(state.calls) == calls and len(state.writes) == 1
    assert (await db[management.FENCE_COLLECTION].find_one({"user_id": "owner"}))["status"] == "released"


@pytest.mark.asyncio
async def test_verified_metadata_refreshes_one_native_catalogue_entry_without_media_or_full_array_transport(environment):
    db, state = environment
    collection = "mezan_tiktok_entities_v2"
    entries = [{"entity_id": str(i), "entity_name": "Existing", "campaign_id": str(i), "status": "ENABLE"} for i in range(5000)]
    await db[collection].insert_one({"user_id": "owner", "ad_account_id": "70001", "entity_type": "campaign", "complete": True, "entity_count": 5000, "entities": entries})
    proposal = await prepare(db, state); await execute(db, state, proposal)
    selected = await db[collection].aggregate([
        {"$match": {"user_id": "owner", "ad_account_id": "70001"}},
        {"$project": {"_id": 0, "entities": {"$filter": {"input": "$entities", "as": "item", "cond": {"$eq": ["$$item.entity_id", "1111"]}}}}},
    ]).to_list(length=1)
    assert selected[0]["entities"] == [{"entity_id": "1111", "entity_name": "New name", "campaign_id": "1111", "adgroup_id": None, "status": "ENABLE", "delivery_status": "CAMPAIGN_STATUS_ENABLE", "objective": "WEB_CONVERSIONS", "budget_native": "100.00", "budget_mode": "BUDGET_MODE_DAY"}]
    assert (await db[collection].find_one({"user_id": "owner"}, {"_id": 0, "entity_count": 1}))["entity_count"] == 5000


@pytest.mark.asyncio
@pytest.mark.parametrize("count,complete,expected", [(4999, True, 5000), (5000, True, 5000), (2, False, 2)])
async def test_verified_creation_only_appends_below_complete_catalogue_cap(environment, count, complete, expected):
    db, state = environment
    collection = "mezan_tiktok_entities_v2"
    entries = [{"entity_id": "old_" + str(i), "entity_name": "Existing"} for i in range(count)]
    await db[collection].insert_one({"user_id": "owner", "ad_account_id": "70001", "entity_type": "campaign", "complete": complete, "entity_count": count, "entities": entries})
    proposal = await prepare(db, state, payload("create")); result = await execute(db, state, proposal)
    summary = await db[collection].aggregate([
        {"$match": {"user_id": "owner"}},
        {"$project": {"_id": 0, "entity_count": 1, "size": {"$size": "$entities"}, "created": {"$filter": {"input": "$entities", "as": "e", "cond": {"$eq": ["$$e.entity_id", "2222"]}}}}},
    ]).to_list(length=1)
    assert summary[0]["entity_count"] == summary[0]["size"] == expected
    assert len(summary[0]["created"]) == (1 if count < 5000 and complete else 0)
    assert result["status"] == "completed" and result["metadata_refresh_deferred"] is not (count < 5000 and complete)
    assert len(state.writes) == 1


@pytest.mark.asyncio
async def test_unavailable_catalogue_cannot_reclassify_verified_provider_success_or_hold_fence(environment):
    db, state = environment; proposal = await prepare(db, state)
    class UnavailableCatalogue:
        async def update_one(self, *args, **options): raise RuntimeError("fixture cache unavailable")
    class Database:
        def __getattr__(self, name): return getattr(db, name)
        def __getitem__(self, name): return UnavailableCatalogue() if name == "mezan_tiktok_entities_v2" else db[name]
    result = await execute(Database(), state, proposal)
    assert result["status"] == "completed" and result["verified"] is True and result["metadata_refresh_deferred"] is True
    assert result["local_finalization_pending"] is False and len(state.writes) == 1
    assert (await db[management.FENCE_COLLECTION].find_one({"user_id": "owner"}))["status"] == "released"


class _ScalingWire:
    """Only the HTTP boundary is replaced; native account/provider stay real."""
    def __init__(self,db,state):
        self.db=db
        self.state=state
        self.requests=[]
        self.providers=[]
        self.action=None
        self.code=0
        self.status=200
        self.present=True
        self.raw={'opaque_setting':['vendor-value',0,False,None]}
        self.page={'total_number':1,'total_page':1}
        self.rows=None
        self.packet=None
        self.headers={}
        self.streams=[]
        self.block=False
        self.entered=asyncio.Event()
        self.release=asyncio.Event()
        self.block_stream=False
        self.stream_entered=asyncio.Event()

    async def handle(self,request):
        assert request.method=='GET'
        assert request.url.host=='business-api.tiktok.com'
        assert request.url.path=='/open_api/v1.3/smart_plus/campaign/get/'
        assert request.headers['Access-Token']=='disposable-fixture-token'
        self.requests.append(request)
        self.entered.set()
        if self.block:
            await self.release.wait()
        if self.action:
            await self.action(len(self.requests))
        if self.packet is not None:
            stream=_ScalingStream(self.packet,self if self.block_stream else None)
            self.streams.append(stream)
            return httpx.Response(self.status,stream=stream,headers=self.headers)
        row=deepcopy(self.state.row)
        if self.present:
            row['scale_budget_setting']=deepcopy(self.raw)
        data={'list':self.rows if self.rows is not None else [row],'page_info':deepcopy(self.page)}
        return httpx.Response(self.status,json={'code':self.code,'data':data},headers=self.headers)

    def factory(self,token):
        provider=management.TikTokCampaignProvider(token,transport=httpx.MockTransport(self.handle))
        self.providers.append(provider)
        return provider

    async def observe(self,**kwargs):
        return await management.read_tiktok_smart_scaling_raw_observation(
            self.db,'owner','70001','1111',provider_factory=self.factory,**kwargs)


class _ScalingStream(httpx.AsyncByteStream):
    def __init__(self,data,wire=None):
        self.data=data
        self.wire=wire
        self.closed=False

    async def __aiter__(self):
        for start in range(0,len(self.data),8192):
            yield self.data[start:start+8192]
            if self.wire is not None:
                self.wire.stream_entered.set()
                await self.wire.release.wait()

    async def aclose(self):
        self.closed=True


@pytest_asyncio.fixture
async def scaling_wire(environment):
    db,state=environment
    await db.users.insert_one({'id':'owner','role':'owner','is_active':True})
    await db.synthetic_financial_guard.insert_one({'unchanged':True})
    wire=_ScalingWire(db,state)
    try:
        yield wire
    finally:
        for provider in wire.providers:
            await provider.close()


async def _scaling_records(db):
    return {name:await db[name].find().sort('_id',1).to_list(None) for name in await db.list_collection_names()}


def _assert_scaling_non_authorizing(result):
    assert all(result[key] is False for key in ('authority_eligible','global_budget_evidence_complete',
        'all_account_completeness_proven','schema_qualified','semantics_qualified','source_release_binding_proven'))
    assert result['non_atomic'] is True and result['externally_mutable'] is True
    assert result['read_only'] is True and result['provider_write_reached'] is False
    assert not {'remaining','remaining_sar','cap','budget_bound','enabled','disabled','units','fx_rate',
        'budget_auto_adjust_strateg','budget_auto_adjust_strategy'}.intersection(result)


@pytest.mark.asyncio
async def test_scaling_raw_observation_uses_native_account_provider_and_one_selected_get(scaling_wire):
    wire=scaling_wire
    before=await _scaling_records(wire.db)
    started=management._now()
    result=await wire.observe()
    assert result['status']=='observed'
    assert result['raw']=={'opaque_setting':['vendor-value',0,False,None]}
    assert result['raw_type']=='object' and result['field_present'] is True
    assert result['field']=='scale_budget_setting'
    assert result['account_id']=='70001' and result['campaign_id']=='1111'
    assert result['observation_kind']=='new_native_tiktok_smart_plus_campaign_settings_read'
    from datetime import datetime
    assert started<=datetime.fromisoformat(result['observed_at'])<=management._now()
    _assert_scaling_non_authorizing(result)
    assert len(wire.requests)==1 and all(provider.client.is_closed for provider in wire.providers)
    request=wire.requests[0]
    assert request.url.params['advertiser_id']=='70001'
    assert json.loads(request.url.params['filtering'])=={'campaign_ids':['1111']}
    assert json.loads(request.url.params['fields'])==['advertiser_id','campaign_id','scale_budget_setting']
    assert request.url.params['page']=='1' and request.url.params['page_size']=='1'
    assert 'disposable-fixture-token' not in json.dumps(result)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
async def test_scaling_original_account_and_read_control_keeps_legacy_field_mask(scaling_wire):
    wire=scaling_wire
    before=await _scaling_records(wire.db)
    account,token,epoch=await management._account(wire.db,'owner','70001')
    assert token=='disposable-fixture-token' and epoch=='epoch-1' and account['currency']=='SAR'
    provider=wire.factory(token)
    try:
        result=await provider.read('70001','1111','smart_plus')
    finally:
        await provider.close()
    assert result['flow']=='smart_plus' and result['budget']=='100.00'
    assert 'scale_budget_setting' not in result and 'scale_budget_setting' not in management.SMART_FIELDS
    assert json.loads(wire.requests[0].url.params['fields'])==list(management.COMMON_FIELDS+management.SMART_FIELDS)
    assert len(wire.requests)==1 and provider.client.is_closed
    assert await _scaling_records(wire.db)==before


def _assert_scaling_unknown(result):
    _assert_scaling_non_authorizing(result)
    assert result['status']=='unknown'
    assert all(result[key] is None for key in ('raw','raw_type','raw_digest','observed_at','field_present','api_version'))
    assert not any(secret in json.dumps(result) for secret in (
        'disposable-fixture-token','access_token_ciphertext','synthetic-private-provider-data'))


@pytest.mark.asyncio
@pytest.mark.parametrize('value,kind',[
    (None,'null'),(False,'boolean'),(True,'boolean'),(0,'number'),(1.25,'number'),('0','string'),('', 'string'),
    ([], 'array'),({},'object'),({'unqualified':{'opaque':[None,False,0]}},'object'),
])
async def test_scaling_present_json_values_have_no_null_zero_or_disabled_meaning(scaling_wire,value,kind):
    wire=scaling_wire
    wire.raw=value
    wire.state.row['private_payload']='synthetic-private-provider-data'
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    assert result['status']=='observed' and result['raw']==value and result['raw_type']==kind
    assert result['field_present'] is True and len(result['raw_digest'])==64
    _assert_scaling_non_authorizing(result)
    assert 'synthetic-private-provider-data' not in json.dumps(result)
    assert len(wire.requests)==1 and await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('alias',['budget_auto_adjust_strateg','budget_auto_adjust_strategy'])
async def test_scaling_absent_field_does_not_use_legacy_or_changelog_alias(scaling_wire,alias):
    wire=scaling_wire
    wire.present=False
    wire.state.row[alias]='SCALE_BUDGET'
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert len(wire.requests)==1 and await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',[
    'owner_missing','owner_disabled','owner_inactive','owner_staff','owner_duplicate',
    'connection_missing','connection_disconnected','connection_manual','connection_reauth','connection_duplicate',
    'account_foreign','account_disconnected','account_manual','account_duplicate','account_alias_mismatch','account_numeric',
    'credential_missing','credential_duplicate','advertiser_removed','advertiser_scalar','advertiser_duplicate',
    'credential_invalid','oauth_unconfigured','unsupported_api',
])
async def test_scaling_native_source_must_bind_one_active_owner_and_account(scaling_wire,monkeypatch,case):
    wire=scaling_wire
    db=wire.db
    binding={'user_id':'owner','provider':'tiktok_ads'}
    account=db.mezan_integration_accounts_v2
    connection=db.mezan_integrations_v2
    credentials=db[management.TIKTOK_CREDENTIALS_COLLECTION]
    if case=='owner_missing':
        await db.users.delete_one({'id':'owner'})
    elif case=='owner_duplicate':
        row=await db.users.find_one({'id':'owner'})
        row.pop('_id')
        await db.users.insert_one(row)
    elif case.startswith('owner_'):
        changes={'owner_disabled':{'disabled':True},'owner_inactive':{'is_active':False},'owner_staff':{'role':'staff'}}[case]
        await db.users.update_one({'id':'owner'},{'$set':changes})
    elif case=='connection_missing':
        await connection.delete_one(binding)
    elif case=='connection_duplicate':
        row=await connection.find_one(binding)
        row.pop('_id')
        await connection.insert_one(row)
    elif case.startswith('connection_'):
        changes={'connection_disconnected':{'connection_status':'not_connected'},'connection_manual':{'connection_provenance':'manual'},
                 'connection_reauth':{'needs_reauth':True}}[case]
        await connection.update_one(binding,{'$set':changes})
    elif case=='account_foreign':
        await account.update_one(binding,{'$set':{'user_id':'foreign-owner'}})
    elif case=='account_duplicate':
        row=await account.find_one(binding)
        row.pop('_id')
        await account.insert_one(row)
    elif case.startswith('account_'):
        changes={'account_disconnected':{'connection_status':'not_connected'},'account_manual':{'connection_provenance':'manual'},
                 'account_alias_mismatch':{'external_account_id':'70002'},'account_numeric':{'ad_account_id':70001}}[case]
        await account.update_one(binding,{'$set':changes})
    elif case=='credential_missing':
        await credentials.delete_one(binding)
    elif case=='credential_duplicate':
        row=await credentials.find_one(binding)
        row.pop('_id')
        await credentials.insert_one(row)
    elif case.startswith('advertiser_'):
        values={'advertiser_removed':[],'advertiser_scalar':'70001','advertiser_duplicate':['70001','70001']}[case]
        await credentials.update_one(binding,{'$set':{'advertiser_ids':values}})
    elif case=='credential_invalid':
        await credentials.update_one(binding,{'$set':{'access_token_ciphertext':b'not-valid-encrypted-credential'}})
    elif case=='oauth_unconfigured':
        monkeypatch.delenv('TIKTOK_MARKETING_APP_SECRET')
    elif case=='unsupported_api':
        monkeypatch.setattr(management,'API_BASE','https://business-api.tiktok.com/open_api/v2.0')
    before=await _scaling_records(db)
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert wire.requests==[] and await _scaling_records(db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',[
    'owner_disabled','account_disconnected','connection_revoked','permission_epoch','account_replaced',
    'account_selection_changed','credential_rotated','credential_epoch_changed','credential_scope_changed','advertiser_removed','api_changed',
])
async def test_scaling_rechecks_actual_binding_after_read_not_only_updated_at(scaling_wire,monkeypatch,case):
    wire=scaling_wire
    db=wire.db
    binding={'user_id':'owner','provider':'tiktok_ads'}
    guard=await db.synthetic_financial_guard.find_one()
    async def change(number):
        assert number==1
        if case=='owner_disabled':
            await db.users.update_one({'id':'owner'},{'$set':{'disabled':True}})
        elif case=='account_disconnected':
            await db.mezan_integration_accounts_v2.update_one(binding,{'$set':{'connection_status':'not_connected'}})
        elif case=='connection_revoked':
            await db.mezan_integrations_v2.update_one(binding,{'$set':{'connection_status':'not_connected'}})
        elif case=='permission_epoch':
            await db.mezan_integrations_v2.update_one(binding,{'$set':{'permission_observation_id':'new-observation'}})
        elif case=='account_replaced':
            row=await db.mezan_integration_accounts_v2.find_one(binding)
            await db.mezan_integration_accounts_v2.delete_one({'_id':row.pop('_id')})
            await db.mezan_integration_accounts_v2.insert_one(row)
        elif case=='account_selection_changed':
            await db.mezan_integration_accounts_v2.update_one(binding,{'$set':{'mezan_selected':False}})
        elif case=='api_changed':
            monkeypatch.setattr(management,'API_BASE','https://business-api.tiktok.com/open_api/v2.0')
        else:
            changes={'credential_rotated':{'access_token_ciphertext':encrypt_tiktok_token('different-synthetic-token')},
                'credential_epoch_changed':{'updated_at':'epoch-2'},'credential_scope_changed':{'scope':['different-scope']},
                'advertiser_removed':{'advertiser_ids':[]}}[case]
            await db[management.TIKTOK_CREDENTIALS_COLLECTION].update_one(binding,{'$set':changes})
    wire.action=change
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert len(wire.requests)==1 and all(provider.client.is_closed for provider in wire.providers)
    assert await db.synthetic_financial_guard.find_one()==guard


@pytest.mark.asyncio
@pytest.mark.parametrize('code',[False,0.0,True,1,None,'00',[],{}])
async def test_scaling_strict_response_requires_exact_native_zero_code(scaling_wire,code):
    wire=scaling_wire
    wire.code=code
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert len(wire.requests)==1 and await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('code',[False,0.0])
async def test_scaling_default_request_preserves_original_acknowledgement_compatibility(scaling_wire,code):
    wire=scaling_wire
    wire.code=code
    before=await _scaling_records(wire.db)
    _,token,_=await management._account(wire.db,'owner','70001')
    provider=wire.factory(token)
    try:
        result=await provider._request('GET','/smart_plus/campaign/get/',params={
            'advertiser_id':'70001','filtering':json.dumps({'campaign_ids':['1111']}),'page':1,'page_size':1})
    finally:
        await provider.close()
    assert result['list'][0]['campaign_id']=='1111'
    assert len(wire.requests)==1 and provider.client.is_closed
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
async def test_scaling_string_zero_acknowledgement_is_native_success_without_coercion(scaling_wire):
    wire=scaling_wire
    wire.code='0'
    result=await wire.observe()
    assert result['status']=='observed'
    _assert_scaling_non_authorizing(result)
    assert len(wire.requests)==1


@pytest.mark.asyncio
@pytest.mark.parametrize('case',[
    'foreign_advertiser','foreign_campaign','numeric_advertiser','numeric_campaign','duplicate_rows','empty_rows',
    'page_missing','page_boolean','total_number_bool','total_number_float','total_number_missing','total_page_bool',
    'total_page_two','page_two','page_size_bool',
])
async def test_scaling_single_exact_row_and_typed_single_page_cannot_be_guessed(scaling_wire,case):
    wire=scaling_wire
    row=dict(wire.state.row,scale_budget_setting=wire.raw)
    wire.rows=[row]
    if case in ('foreign_advertiser','foreign_campaign','numeric_advertiser','numeric_campaign'):
        key='advertiser_id' if 'advertiser' in case else 'campaign_id'
        row[key]=70001 if case=='numeric_advertiser' else 1111 if case=='numeric_campaign' else '9999'
    elif case=='duplicate_rows':
        wire.rows=[row,row]
    elif case=='empty_rows':
        wire.rows=[]
        wire.page={'total_number':0,'total_page':0}
    elif case=='page_missing':
        wire.page=None
    elif case=='page_boolean':
        wire.page=False
    elif case=='total_number_missing':
        wire.page.pop('total_number')
    else:
        key,value={'total_number_bool':('total_number',True),'total_number_float':('total_number',1.0),
            'total_page_bool':('total_page',True),'total_page_two':('total_page',2),
            'page_two':('page',2),'page_size_bool':('page_size',True)}[case]
        wire.page[key]=value
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert len(wire.requests)==1 and await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('race_at',[1,2])
@pytest.mark.parametrize('changed',['ciphertext','epoch','account_currency'])
async def test_scaling_actual_native_account_result_matches_fingerprinted_source(scaling_wire,race_at,changed):
    wire=scaling_wire
    db=wire.db
    collection='mezan_integration_accounts_v2' if changed=='account_currency' else management.TIKTOK_CREDENTIALS_COLLECTION
    native=db[collection]
    binding={'user_id':'owner','provider':'tiktok_ads'}
    field={'ciphertext':'access_token_ciphertext','epoch':'updated_at','account_currency':'currency'}[changed]
    source=await native.find_one(binding)
    replacement={'ciphertext':encrypt_tiktok_token('different-synthetic-token'),'epoch':'different-epoch','account_currency':'USD'}[changed]
    calls=[]
    class ReadBoundary:
        def __getattr__(self,name):
            return getattr(native,name)
        async def find_one(self,*args,**kwargs):
            calls.append(True)
            if len(calls)!=race_at:
                return await native.find_one(*args,**kwargs)
            # Change the real source only while the original _account helper
            # reads it, then restore it before the fingerprint recheck.
            await native.update_one(binding,{'$set':{field:replacement}})
            try:
                return await native.find_one(*args,**kwargs)
            finally:
                await native.update_one(binding,{'$set':{field:source[field]}})
    class DatabaseBoundary:
        def __getitem__(self,name):
            return ReadBoundary() if name==collection else db[name]
        def __getattr__(self,name):
            return self[name]
    before=await _scaling_records(db)
    result=await management.read_tiktok_smart_scaling_raw_observation(
        DatabaseBoundary(),'owner','70001','1111',provider_factory=wire.factory)
    _assert_scaling_unknown(result)
    assert result['reason']=='credential_changed' and len(calls)==race_at
    assert len(wire.requests)==race_at-1 and all(provider.client.is_closed for provider in wire.providers)
    assert await _scaling_records(db)==before


@pytest.mark.asyncio
async def test_scaling_native_factory_cannot_change_the_authorized_token(scaling_wire):
    wire=scaling_wire
    def different_factory(token):
        return wire.factory('different-synthetic-token')
    before=await _scaling_records(wire.db)
    result=await management.read_tiktok_smart_scaling_raw_observation(
        wire.db,'owner','70001','1111',provider_factory=different_factory)
    _assert_scaling_unknown(result)
    assert wire.requests==[] and all(provider.client.is_closed for provider in wire.providers)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['oversized_lying_header','exact_byte_limit','lying_large_header','forbidden','redirect','invalid_json','nan_code'])
async def test_scaling_native_stream_keeps_actual_byte_limit_without_redirects_or_retry(scaling_wire,case):
    wire=scaling_wire
    body={'code':0,'data':{'list':[dict(wire.state.row,scale_budget_setting=wire.raw)],'page_info':wire.page},'unused':''}
    base=json.dumps(body,separators=(',',':')).encode()
    if case in ('oversized_lying_header','exact_byte_limit'):
        target=131072+(1 if case=='oversized_lying_header' else 0)
        body['unused']='x'*(target-len(base))
        wire.packet=json.dumps(body,separators=(',',':')).encode()
        assert len(wire.packet)==target
        wire.headers={'Content-Length':'1'}
    elif case=='lying_large_header':
        wire.packet=base
        wire.headers={'Content-Length':str(131072*10)}
    elif case=='forbidden':
        wire.status=403
    elif case=='redirect':
        wire.status=302
        wire.headers={'Location':'https://foreign.invalid/not-followed'}
    elif case=='invalid_json':
        wire.packet=b'{synthetic-private-provider-data'
    else:
        body['code']=float('nan')
        wire.packet=json.dumps(body,allow_nan=True).encode()
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    if case in ('exact_byte_limit','lying_large_header'):
        assert result['status']=='observed'
        _assert_scaling_non_authorizing(result)
    else:
        _assert_scaling_unknown(result)
    assert len(wire.requests)==1 and all(stream.closed for stream in wire.streams)
    assert all(provider.client.is_closed for provider in wire.providers)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['deep','nodes','array_items','object_keys','long_string','long_key','control_string','empty_key','aggregate_bytes','nonfinite'])
async def test_scaling_opaque_json_is_bounded_and_finite_without_schema_claims(scaling_wire,case):
    wire=scaling_wire
    if case=='deep':
        wire.raw=[[[[[[None]]]]]]
    elif case=='nodes':
        wire.raw=[[0]*32 for _ in range(4)]
    elif case=='array_items':
        wire.raw=[0]*33
    elif case=='object_keys':
        wire.raw={str(index):None for index in range(33)}
    elif case=='long_string':
        wire.raw='x'*1025
    elif case=='long_key':
        wire.raw={'x'*65:None}
    elif case=='control_string':
        wire.raw='x\ny'
    elif case=='empty_key':
        wire.raw={'':None}
    elif case=='aggregate_bytes':
        wire.raw={str(index):'x'*1024 for index in range(5)}
    else:
        body={'code':0,'data':{'list':[dict(wire.state.row,scale_budget_setting=float('nan'))],'page_info':wire.page}}
        wire.packet=json.dumps(body,allow_nan=True).encode()
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert len(wire.requests)==1 and await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('deadline',['expired','bool','nan','infinite','huge_int'])
async def test_scaling_invalid_or_expired_deadline_never_starts_provider_read(scaling_wire,deadline):
    wire=scaling_wire
    value={'expired':asyncio.get_running_loop().time()-1,'bool':True,'nan':float('nan'),
           'infinite':float('inf'),'huge_int':10**1000}[deadline]
    before=await _scaling_records(wire.db)
    result=await wire.observe(deadline=value)
    _assert_scaling_unknown(result)
    assert wire.requests==[] and await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('clock',['naive','future','stale'])
async def test_scaling_observed_time_cannot_be_fabricated_from_invalid_clock(scaling_wire,monkeypatch,clock):
    from datetime import datetime,timezone
    value={'naive':datetime.now(),'future':datetime.now(timezone.utc)+timedelta(hours=1),
           'stale':datetime(2020,1,1,tzinfo=timezone.utc)}[clock]
    monkeypatch.setattr(management,'_now',lambda:value)
    wire=scaling_wire
    before=await _scaling_records(wire.db)
    result=await wire.observe()
    _assert_scaling_unknown(result)
    assert result['reason']=='invalid_observation_clock' and wire.requests==[]
    assert all(provider.client.is_closed for provider in wire.providers)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
async def test_scaling_caller_deadline_includes_native_http_and_closes_provider(scaling_wire):
    wire=scaling_wire
    wire.block=True
    before=await _scaling_records(wire.db)
    task=asyncio.create_task(wire.observe(deadline=asyncio.get_running_loop().time()+0.5))
    await asyncio.wait_for(wire.entered.wait(),timeout=1)
    result=await task
    _assert_scaling_unknown(result)
    assert result['reason']=='read_timeout' and len(wire.requests)==1
    assert all(provider.client.is_closed for provider in wire.providers)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
async def test_scaling_long_caller_deadline_cannot_extend_native_fourteen_second_operation(scaling_wire):
    wire=scaling_wire
    wire.block=True
    loop=asyncio.get_running_loop()
    started=loop.time()
    result=await wire.observe(deadline=started+120)
    elapsed=loop.time()-started
    _assert_scaling_unknown(result)
    assert result['reason']=='read_timeout' and 10<elapsed<14.5
    assert len(wire.requests)==1 and all(provider.client.is_closed for provider in wire.providers)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['http','stream'])
async def test_scaling_external_cancellation_is_joined_and_closes_native_resources(scaling_wire,stage):
    wire=scaling_wire
    if stage=='http':
        wire.block=True
        entered=wire.entered
    else:
        wire.block_stream=True
        wire.packet=json.dumps({'code':0,'data':{'list':[dict(wire.state.row,scale_budget_setting=wire.raw)],
            'page_info':wire.page},'unused':'x'*9000}).encode()
        entered=wire.stream_entered
    before=await _scaling_records(wire.db)
    task=asyncio.create_task(wire.observe())
    await asyncio.wait_for(entered.wait(),timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.done() and len(wire.requests)==1
    assert all(provider.client.is_closed for provider in wire.providers)
    assert all(stream.closed for stream in wire.streams)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['deadline','cancel'])
async def test_scaling_global_budget_and_cancellation_include_native_close_join(scaling_wire,case):
    wire=scaling_wire
    entered=asyncio.Event()
    joined=asyncio.Event()
    class ClosingTransport(httpx.MockTransport):
        async def aclose(self):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                joined.set()
    def factory(token):
        provider=management.TikTokCampaignProvider(token,transport=ClosingTransport(wire.handle))
        wire.providers.append(provider)
        return provider
    before=await _scaling_records(wire.db)
    start=asyncio.get_running_loop().time()
    task=asyncio.create_task(management.read_tiktok_smart_scaling_raw_observation(
        wire.db,'owner','70001','1111',provider_factory=factory,deadline=start+0.5 if case=='deadline' else None))
    await asyncio.wait_for(entered.wait(),timeout=1)
    if case=='cancel':
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        result=await task
        _assert_scaling_unknown(result)
        assert result['reason']=='read_timeout' and asyncio.get_running_loop().time()-start<0.8
    assert task.done() and joined.is_set()
    assert len(wire.requests)==1 and all(provider.client.is_closed for provider in wire.providers)
    assert await _scaling_records(wire.db)==before


@pytest.mark.asyncio
async def test_scaling_global_budget_cancels_original_account_mongo_read(scaling_wire):
    wire=scaling_wire
    db=wire.db
    native=db[management.TIKTOK_CREDENTIALS_COLLECTION]
    entered=asyncio.Event()
    joined=asyncio.Event()
    class ReadBoundary:
        def __getattr__(self,name):
            return getattr(native,name)
        async def find_one(self,*args,**kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                joined.set()
    class DatabaseBoundary:
        def __getitem__(self,name):
            return ReadBoundary() if name==management.TIKTOK_CREDENTIALS_COLLECTION else db[name]
        def __getattr__(self,name):
            return self[name]
    before=await _scaling_records(db)
    result=await management.read_tiktok_smart_scaling_raw_observation(DatabaseBoundary(),'owner','70001','1111',
        provider_factory=wire.factory,deadline=asyncio.get_running_loop().time()+0.5)
    _assert_scaling_unknown(result)
    assert entered.is_set() and joined.is_set() and wire.requests==[]
    assert await _scaling_records(db)==before


@pytest.mark.asyncio
async def test_scaling_opaque_field_never_enters_original_create_body_or_confirmation(environment):
    db,state=environment
    state.row['scale_budget_setting']={'unknown_provider_object':True}
    proposal=await prepare(db,state,payload('create'))
    assert 'scale_budget_setting' not in json.dumps(proposal)
    result=await execute(db,state,proposal)
    assert result['status']=='completed' and result['verified'] is True
    assert len(state.writes)==1
    body=state.writes[0][1]
    assert set(body)=={'advertiser_id','campaign_name','objective_type','operation_status','budget',
                       'budget_mode','budget_optimize_on','sales_destination','request_id'}
    assert body['operation_status']=='DISABLE' and 'scale_budget_setting' not in json.dumps(body)
    with pytest.raises(ValidationError):
        payload('clone')
