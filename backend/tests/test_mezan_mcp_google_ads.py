"""MCP -> real Mezan authorization/services -> mocked Google HTTP boundary.

No live account credentials, database or advertising writes are used. Mongo's
query/projection semantics come from mongomock, not an allow-all fake lookup.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import re

from cryptography.fernet import Fernet
from fastapi import FastAPI
import httpx
from mongomock_motor import AsyncMongoMockClient
import pytest
import pytest_asyncio

from integrations_control_center.google_ads_client import GoogleAdsClient
from integrations_control_center.google_oauth_security import encrypt_google_token, GOOGLE_CREDENTIALS_COLLECTION
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, GOOGLE_READ_SCOPE, binding_id
from mezan_mcp.security import Principal

ACCOUNT = "1234567890"
OTHER = "9876543210"
ISSUER = "https://issuer.example.test/"
PERIOD = {"account_id": ACCOUNT, "from_date": "2026-12-01", "to_date": "2026-12-02"}
METRICS = {"costMicros": "12500000", "impressions": "100", "clicks": "10", "conversions": "2", "conversionsValue": "150"}


class Harness:
    def __init__(self):
        self.db = AsyncMongoMockClient().test
        self.identity = Principal("oauth-user", "owner-1", frozenset({"mezan:read", GOOGLE_READ_SCOPE}))
        self.requests = []
        self.clients = []
        self.incomplete = False
        self.incomplete_roots = set()
        self.fail = False
        self.gaps = set()
        self.rows = {
            "campaign": [{"campaign": {"id": "900", "resourceName": f"customers/{ACCOUNT}/campaigns/900",
                "name": "Winter Search", "status": "ENABLED", "advertisingChannelType": "SEARCH",
                "campaignBudget": f"customers/{ACCOUNT}/campaignBudgets/100", "biddingStrategyType": "MAXIMIZE_CONVERSIONS"},
                "campaignBudget": {"resourceName": f"customers/{ACCOUNT}/campaignBudgets/100", "amountMicros": "15000000", "period": "DAILY"}, "metrics": METRICS}],
            "customer": [{"segments": {"date": "2026-12-01"}, "metrics": METRICS}],
            "customer_conversion_goal": [{"customerConversionGoal": {"category": "PURCHASE", "origin": "WEBSITE", "biddable": True}}],
        }
        self.app = FastAPI()
        async def auth(_request):
            return self.identity
        self.app.include_router(make_mezan_mcp_router(self.db, auth_dependency=auth, google_client_factory=self.factory))

    def provider(self, request):
        assert request.url.host == "googleads.googleapis.com"
        assert request.method == "POST"
        assert request.url.path.endswith(("/googleAds:search", "/googleAdsFields:search"))
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if self.fail:
            return httpx.Response(403, json={"error": {"message": "Bearer private-provider-secret customer@example.test"}})
        query = body["query"]
        if request.url.path.endswith("/googleAdsFields:search"):
            return httpx.Response(200, json={"results": [{"name": field, "selectable": field not in self.gaps} for field in re.findall(r"'([^']+)'", query)]})
        assert f"/customers/{ACCOUNT}/" in request.url.path
        if "customer.id," in query:
            rows = [{"customer": {"id": ACCOUNT, "currencyCode": "SAR", "timeZone": "Asia/Riyadh", "descriptiveName": "Amasi"}}]
        else:
            root = re.search(r" FROM ([a-z_]+)", query).group(1)
            rows = deepcopy(self.rows.get(root, []))
        response = {"results": rows}
        if self.incomplete and "metrics.cost_micros" in query and " FROM campaign " in query:
            response["nextPageToken"] = "more-results"
        if any(" FROM " + root + " " in query for root in self.incomplete_roots):
            response["nextPageToken"] = "more-results"
        return httpx.Response(200, json=response)

    def factory(self, token, account):
        assert token == "test-google-access"
        client = GoogleAdsClient(token, account, transport=httpx.MockTransport(self.provider), developer_token="test-developer-token")
        self.clients.append(client)
        return client

    async def rpc(self, method, params=None, *, authorization=True):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://mezan.test") as client:
            return await client.post("/api/ai/mcp", headers={"Authorization": "Bearer test-oauth"} if authorization else {},
                                     json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

    async def call(self, suffix, arguments=None):
        response = await self.rpc("tools/call", {"name": "mezan_google_ads_" + suffix, "arguments": arguments or {}})
        assert response.status_code == 200
        return response.json()


@pytest_asyncio.fixture
async def h(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", ISSUER)
    monkeypatch.setenv("GOOGLE_TOKEN_ENC_KEY", Fernet.generate_key().decode())
    value = Harness()
    await value.db.users.insert_many([{"id": "owner-1", "role": "owner"}, {"id": "owner-2", "role": "owner"}])
    await value.db[BINDINGS].insert_one({"_id": binding_id(ISSUER, "oauth-user", "owner-1"), "issuer": ISSUER,
        "subject": "oauth-user", "tenant_id": "owner-1", "actor_id": "owner-1", "enabled": True})
    for owner, account in (("owner-1", ACCOUNT), ("owner-2", OTHER)):
        link = {"user_id": owner, "provider": "google_ads", "connection_status": "connected", "connection_provenance": "api_connection"}
        await value.db.mezan_integrations_v2.insert_one(link)
        await value.db.mezan_integration_accounts_v2.insert_one({**link, "ad_account_id": account, "currency": "SAR", "timezone": "Asia/Riyadh", "display_name": owner})
    await value.db[GOOGLE_CREDENTIALS_COLLECTION].insert_one({"user_id": "owner-1", "scope": ["https://www.googleapis.com/auth/adwords"],
        "access_token_ciphertext": encrypt_google_token("test-google-access"), "expires_at": datetime.now(timezone.utc) + timedelta(hours=1)})
    return value


def payload(result):
    assert not result["result"].get("isError"), result
    return result["result"]["structuredContent"]


@pytest.mark.asyncio
async def test_opt_in_catalog_metadata_and_revocation(h, monkeypatch):
    result = (await h.rpc("tools/list", authorization=False)).json()["result"]["tools"]
    google = [tool for tool in result if tool["name"].startswith("mezan_google_ads_")]
    assert len(result) == 13 and len(google) == 5
    for tool in google:
        assert tool["annotations"]["readOnlyHint"] is True
        assert GOOGLE_READ_SCOPE in tool["securitySchemes"][0]["scopes"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://mezan.test") as client:
        assert GOOGLE_READ_SCOPE in (await client.get("/.well-known/oauth-protected-resource")).json()["scopes_supported"]
    unauthenticated = (await h.rpc("tools/call", {"name": "mezan_google_ads_accounts"}, authorization=False)).json()
    assert unauthenticated["result"]["isError"] and not h.requests
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "false")
    assert len((await h.rpc("tools/list")).json()["result"]["tools"]) == 8
    assert (await h.call("accounts"))["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_account_scope_then_live_performance_without_database_or_provider_writes(h):
    collections = await h.db.list_collection_names()
    before = {name: await h.db[name].find().to_list(None) for name in collections}
    assert [account["account_id"] for account in payload(await h.call("accounts"))["accounts"]] == [ACCOUNT]
    report = payload(await h.call("workspace", PERIOD))
    assert report["items"][0]["metrics"]["spend"] == "12.5"
    assert report["items"][0]["metrics"]["roas"] == "12"
    assert report["totals"]["conversions"] == "2"
    assert report["currency_code"] == "SAR" and report["time_zone"] == "Asia/Riyadh"
    assert report["range"] == {"from_date": "2026-12-01", "to_date": "2026-12-02"}
    assert report["source"] == "google_ads_api" and report["observed_at"] and report["complete"]
    assert report["daily_scope"]["entity_type"] == "account"
    assert report["totals_scope"]["entity_type"] == "campaigns"
    assert "campaigns" not in report
    assert all(client.client.is_closed for client in h.clients)
    assert set(await h.db.list_collection_names()) == set(collections)
    assert {name: await h.db[name].find().to_list(None) for name in collections} == before


@pytest.mark.asyncio
async def test_pagination_and_incomplete_results_are_not_reported_as_complete(h):
    h.rows["campaign"] += [{**deepcopy(h.rows["campaign"][0]), "campaign": {**h.rows["campaign"][0]["campaign"], "id": "901", "name": "Second campaign"}}]
    first = payload(await h.call("workspace", {**PERIOD, "limit": 1}))
    second = payload(await h.call("workspace", {**PERIOD, "limit": 1, "page": 2}))
    assert first["pagination"]["has_more"] and not second["pagination"]["has_more"]
    assert [first["items"][0]["id"], second["items"][0]["id"]] == ["900", "901"]
    h.incomplete = True
    report = payload(await h.call("workspace", PERIOD))
    assert not report["complete"] and report["pagination"]["truncated"]
    assert report["totals"]["spend_native"] is None


@pytest.mark.asyncio
async def test_configuration_and_conversion_goals_use_existing_google_transport(h):
    config = payload(await h.call("campaign", {"account_id": ACCOUNT, "campaign_id": "900"}))
    assert config["configuration"]["campaign"]["name"] == "Winter Search"
    assert config["configuration"]["campaign_budget"]["amountMicros"] == "15000000"
    goals = payload(await h.call("conversion_goals", {"account_id": ACCOUNT}))
    assert goals["items"][0]["category"] == "PURCHASE" and goals["items"][0]["biddable"] is True
    assert goals["account_id"] == ACCOUNT and goals["currency_code"] == "SAR"
    assert all(client.client.is_closed for client in h.clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["scope", "unbound", "revoked", "issuer", "tenant", "actor_tenant", "disabled", "inactive", "deleted", "missing_user", "permission"])
async def test_authentication_binding_and_live_permissions_fail_closed_before_google(h, monkeypatch, change):
    if change == "scope":
        h.identity = Principal("oauth-user", "owner-1", frozenset({"mezan:read"}))
    elif change == "unbound":
        await h.db[BINDINGS].delete_many({})
    elif change == "revoked":
        await h.db[BINDINGS].update_many({}, {"$set": {"enabled": False}})
    elif change == "issuer":
        monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", "https://other-issuer.test/")
    elif change == "tenant":
        h.identity = Principal("oauth-user", "owner-2", h.identity.scopes)
    elif change == "actor_tenant":
        await h.db[BINDINGS].update_many({}, {"$set": {"actor_id": "owner-2"}})
    elif change == "missing_user":
        await h.db.users.delete_one({"id": "owner-1"})
    elif change == "permission":
        await h.db.users.insert_one({"id": "staff", "role": "viewer", "created_by": "owner-1", "denied_permissions": ["ads.view"]})
        await h.db[BINDINGS].update_many({}, {"$set": {"actor_id": "staff"}})
    else:
        update = {"disabled": True} if change == "disabled" else {"is_active": False} if change == "inactive" else {"deleted_at": "2026-12-01"}
        await h.db.users.update_one({"id": "owner-1"}, {"$set": update})
    result = await h.call("workspace", PERIOD)
    assert result["result"]["isError"] is True
    assert not h.requests and not h.clients


@pytest.mark.asyncio
async def test_staff_reads_owner_accounts_but_cannot_read_another_store(h):
    await h.db.users.insert_one({"id": "staff", "role": "viewer", "created_by": "owner-1"})
    await h.db[BINDINGS].update_many({}, {"$set": {"actor_id": "staff"}})
    assert payload(await h.call("workspace", PERIOD))["permissions"]["can_draft"] is False
    count = len(h.requests)
    result = await h.call("workspace", {**PERIOD, "account_id": OTHER})
    assert result["result"]["isError"] and result["result"]["structuredContent"]["error"] == "google_ads_account_not_owned"
    assert len(h.requests) == count
    await h.db.users.update_one({"id": "owner-1"}, {"$set": {"disabled": True}})
    assert (await h.call("accounts"))["result"]["isError"]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [
    {**PERIOD, "account_id": "123 OR 1=1"}, {**PERIOD, "account_id": 1234567890},
    {**PERIOD, "page": True}, {**PERIOD, "page": 0}, {**PERIOD, "limit": 101},
    {**PERIOD, "from_date": "2026-12-40"}, {**PERIOD, "from_date": "2026-01-01"},
    {**PERIOD, "from_date": "2026-12-03"}, {**PERIOD, "entity_type": "mutate"},
    {**PERIOD, "entity_type": "ads"}, {**PERIOD, "group_id": "12"},
    {**PERIOD, "group_id": "12", "campaign_id": "900"},
    {**PERIOD, "user_id": "owner-2"}, {**PERIOD, "query": "DELETE"},
    {**PERIOD, "access_token": "anything"}, {"account_id": ACCOUNT},
])
async def test_invalid_scope_dates_and_arbitrary_inputs_never_reach_google(h, arguments):
    result = await h.call("workspace", arguments)
    assert "error" in result or result["result"]["isError"]
    assert not h.requests


@pytest.mark.asyncio
async def test_provider_rejection_is_safe_and_client_closes(h, caplog):
    h.fail = True
    result = await h.call("conversion_goals", {"account_id": ACCOUNT})
    assert result["result"]["isError"]
    assert result["result"]["structuredContent"]["error"] == "google_ads_provider_rejected"
    assert "private-provider-secret" not in json.dumps(result) + caplog.text
    assert "customer@example.test" not in json.dumps(result) + caplog.text
    assert all(client.client.is_closed for client in h.clients)


@pytest.mark.asyncio
async def test_missing_required_metric_fails_instead_of_inventing_zero(h):
    h.gaps = {"metrics.conversions"}
    result = await h.call("workspace", PERIOD)
    assert result["result"]["isError"]
    assert result["result"]["structuredContent"]["error"] == "google_ads_read_contract_unavailable"
    assert all(client.client.is_closed for client in h.clients)


@pytest.mark.asyncio
async def test_creatives_and_phone_shaped_entity_ids_survive_without_silent_clipping(h):
    group = f"customers/{ACCOUNT}/adGroups/9001"
    h.rows["ad_group"] = [{"adGroup": {"resourceName": group, "id": "9001", "name": "Shawls", "status": "ENABLED", "campaign": f"customers/{ACCOUNT}/campaigns/900"}}]
    h.rows["ad_group_ad"] = [{"adGroupAd": {"resourceName": f"customers/{ACCOUNT}/adGroupAds/9001~{512345678 + index}", "adGroup": group, "status": "ENABLED",
        "ad": {"id": str(512345678 + index), "type": "RESPONSIVE_SEARCH_AD", "responsiveSearchAd": {"headlines": [{"text": "Winter shawl"}],
        "descriptions": [{"text": "Contact customer@example.test or 0512345678"}]}}}} for index in range(101)]
    result = payload(await h.call("campaign", {"account_id": ACCOUNT, "campaign_id": "900"}))
    ads = result["configuration"]["ads"]
    assert len(ads) == 101
    assert ads[0]["ad"]["id"] == "512345678"
    assert ads[0]["resourceName"].endswith("/9001~512345678")
    assert ads[0]["ad"]["responsiveSearchAd"]["headlines"][0]["text"] == "Winter shawl"
    text = json.dumps(result)
    assert "customer@example.test" not in text and "0512345678" not in text and "[truncated]" not in text


@pytest.mark.asyncio
async def test_oversize_result_refuses_instead_of_silent_truncation(h):
    h.rows["campaign"][0]["campaign"]["name"] = "x" * (1024 * 1024)
    result = await h.call("workspace", PERIOD)
    assert result["result"]["isError"]
    assert result["result"]["structuredContent"]["error"] == "google_ads_mcp_response_limit"


@pytest.mark.asyncio
async def test_optional_field_gaps_are_exposed(h):
    h.gaps = {"campaign.primary_status"}
    report = payload(await h.call("workspace", PERIOD))
    assert "campaign.primary_status" in report["field_gaps"]
    assert report["items"][0]["effective_status"] is None


@pytest.mark.asyncio
async def test_decimal_metrics_are_not_mistaken_for_phone_numbers(h):
    h.rows["campaign"][0]["metrics"] = {**METRICS, "conversionsValue": "1817.512345678"}
    h.rows["customer"][0]["metrics"] = {**METRICS, "conversionsValue": "1817.512345678"}
    h.rows["campaign"][0]["campaign"]["name"] = "Contact 0512345678"
    report = payload(await h.call("workspace", PERIOD))
    assert report["items"][0]["metrics"]["conversion_value"] == "1817.512345678"
    assert report["daily"][0]["conversion_value"] == "1817.512345678"
    assert report["totals"]["conversion_value_native"] == "1817.512345678"
    assert "0512345678" not in report["items"][0]["name"]


def test_numeric_exception_is_confined_to_metric_paths():
    from mezan_mcp.google_ads import safe_output
    result = safe_output({"metrics": {"conversions": "1817.512345678", "clicks": "0512345678", "note": "0512345678"},
                          "text": "1817.512345678", "unknown": {"conversions": "1817.512345678"}})
    assert result["metrics"]["conversions"] == "1817.512345678"
    assert "0512345678" not in result["metrics"]["clicks"]
    assert "0512345678" not in result["metrics"]["note"]
    assert "512345678" not in result["text"]
    assert "512345678" not in result["unknown"]["conversions"]


@pytest.mark.asyncio
async def test_configuration_reports_child_coverage_gaps_without_changing_native_snapshot(h):
    h.gaps = {"campaign.network_settings", "ad_group_ad.ad.final_urls"}
    report = payload(await h.call("campaign", {"account_id": ACCOUNT, "campaign_id": "900"}))
    assert report["rows_complete"] is True and report["complete"] is False
    assert "ad_group_ad.ad.final_urls" in report["field_gaps"]
    assert "campaign.network_settings" in report["coverage"]["parent_fields_with_selected_children"]
    assert report["configuration"]["field_gaps"] == ["campaign.network_settings"]


@pytest.mark.asyncio
async def test_conversion_diagnostics_return_status_primary_and_daily_without_writes(h):
    collections = await h.db.list_collection_names()
    before = {name: await h.db[name].find().to_list(None) for name in collections}
    h.rows["conversion_action"] = [{"conversionAction": {"id": "777", "resourceName": f"customers/{ACCOUNT}/conversionActions/777",
        "name": "Purchase", "status": "ENABLED", "type": "WEBPAGE", "category": "PURCHASE", "primaryForGoal": True}}]
    actions = payload(await h.call("diagnostics", {**PERIOD, "report": "conversion_actions"}))
    assert actions["items"][0]["primary_for_goal"] is True
    assert actions["items"][0]["category"] == "PURCHASE"
    h.rows["campaign"] = [{"campaign": {"id": "900", "name": "Winter"}, "segments": {"date": "2026-12-01",
        "conversionAction": f"customers/{ACCOUNT}/conversionActions/777"},
        "metrics": {"conversions": "0", "allConversions": "2", "allConversionsValue": "1817.512345678", "conversionsValue": "0"}}]
    daily = payload(await h.call("diagnostics", {**PERIOD, "report": "conversion_daily", "campaign_id": "900"}))
    assert daily["items"][0]["metrics"]["all_conversions"] == "2"
    assert daily["items"][0]["metrics"]["all_conversion_value"] == "1817.512345678"
    assert daily["date_basis"] == "ad_interaction_date"
    assert daily["zero_rows_may_be_omitted"] is True
    assert all(client.client.is_closed for client in h.clients)
    assert set(await h.db.list_collection_names()) == set(collections)
    assert {name: await h.db[name].find().to_list(None) for name in collections} == before


@pytest.mark.asyncio
async def test_search_terms_omit_encoded_resource_and_redact_pii(h):
    h.rows["search_term_view"] = [{"searchTermView": {"searchTerm": "gift customer@example.test 0512345678", "resourceName": "encoded-private-term", "status": "NONE"},
        "campaign": {"id": "900"}, "adGroup": {"id": "901"}, "metrics": METRICS}]
    report = payload(await h.call("diagnostics", {**PERIOD, "report": "search_terms"}))
    assert report["items"][0]["metrics"]["spend"] == "12.5"
    assert report["coverage"]["performance_max_included"] is False
    raw = json.dumps(report)
    assert all(value not in raw for value in ("encoded-private-term", "customer@example.test", "0512345678"))


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [
    {**PERIOD, "report": "conversion_actions", "campaign_id": "900"},
    {**PERIOD, "report": "conversion_daily", "campaign_id": "900 OR 1=1"},
    {**PERIOD, "report": "conversion_daily", "query": "SELECT secret"},
    {**PERIOD, "report": "search_terms", "from_date": "2026-01-01"},
    {**PERIOD, "report": "unknown"},
])
async def test_diagnostics_invalid_requests_do_not_reach_provider(h, arguments):
    result = await h.call("diagnostics", arguments)
    assert "error" in result or result["result"]["isError"]
    assert not h.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("report", ["conversion_actions", "conversion_daily", "search_terms", "pmax_search_terms"])
@pytest.mark.parametrize("failure", ["scope", "revoked", "other_account"])
async def test_all_diagnostic_reports_enforce_scope_binding_and_account(h, report, failure):
    arguments = {**PERIOD, "report": report}
    if failure == "scope":
        h.identity = Principal(h.identity.subject, h.identity.tenant_id, frozenset({"mezan:read"}))
    elif failure == "revoked":
        await h.db[BINDINGS].update_many({}, {"$set": {"enabled": False}})
    else:
        arguments["account_id"] = OTHER
    assert (await h.call("diagnostics", arguments))["result"]["isError"]
    assert not h.requests


@pytest.mark.asyncio
async def test_pmax_report_is_separate_and_bounded_with_explicit_incompleteness(h):
    h.rows["campaign_search_term_view"] = [{"campaign": {"id": "900"}, "campaignSearchTermView": {"searchTerm": term}, "metrics": METRICS} for term in ("winter shawl", "winter gift")]
    arguments = {**PERIOD, "report": "pmax_search_terms", "campaign_id": "900", "limit": 1}
    first = payload(await h.call("diagnostics", arguments))
    second = payload(await h.call("diagnostics", {**arguments, "page": 2}))
    assert first["pagination"]["has_more"] and not second["pagination"]["has_more"]
    assert first["items"][0]["search_term"] == "winter shawl"
    assert second["items"][0]["search_term"] == "winter gift"
    queries = [body["query"] for path, body in h.requests if path.endswith("/googleAds:search") and "campaign_search_term_view" in body["query"]]
    assert queries and all("PERFORMANCE_MAX" in q and "campaign.id = 900" in q and "ad_group" not in q and "keyword" not in q for q in queries)
    h.incomplete_roots = {"campaign_search_term_view"}
    report = payload(await h.call("diagnostics", arguments))
    assert report["complete"] is False and report["pagination"]["truncated"]
    assert report["pagination"]["total"] is None
    assert report["pagination"]["narrow_period_or_campaign_required"]
    h.incomplete_roots = set()
    h.rows["campaign_search_term_view"] *= 1100
    report = payload(await h.call("diagnostics", arguments))
    assert not report["complete"] and report["pagination"]["row_cap"] == 2000


@pytest.mark.asyncio
async def test_diagnostics_missing_metrics_and_provider_error_fail_safely(h):
    arguments = {**PERIOD, "report": "conversion_daily"}
    h.gaps = {"metrics.all_conversions"}
    assert (await h.call("diagnostics", arguments))["result"]["structuredContent"]["error"] == "google_ads_read_contract_unavailable"
    h.gaps = set()
    h.fail = True
    result = await h.call("diagnostics", arguments)
    assert result["result"]["isError"] and "private-provider-secret" not in json.dumps(result)
    assert all(client.client.is_closed for client in h.clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", ["campaign", "date", "resource"])
async def test_conversion_report_rejects_wrong_provider_scope(h, mismatch):
    h.rows["campaign"] = [{"campaign": {"id": "901" if mismatch == "campaign" else "900"},
        "segments": {"date": "2026-11-01" if mismatch == "date" else "2026-12-01",
        "conversionAction": "not-a-resource" if mismatch == "resource" else f"customers/{ACCOUNT}/conversionActions/777"}, "metrics": {}}]
    result = await h.call("diagnostics", {**PERIOD, "report": "conversion_daily", "campaign_id": "900"})
    assert result["result"]["isError"]
    assert all(client.client.is_closed for client in h.clients)


@pytest.mark.asyncio
async def test_conversion_actions_optional_gaps_and_false_primary_are_distinct(h):
    h.rows["conversion_action"] = [{"conversionAction": {"id": "777", "name": "Checkout", "status": "ENABLED", "type": "WEBPAGE", "category": "BEGIN_CHECKOUT"}}]
    h.gaps = {"conversion_action.google_analytics_4_settings.event_name"}
    report = payload(await h.call("diagnostics", {**PERIOD, "report": "conversion_actions"}))
    assert report["items"][0]["primary_for_goal"] is False
    assert report["rows_complete"] and not report["complete"]
    assert report["field_gaps"] == list(h.gaps)


@pytest.mark.asyncio
@pytest.mark.parametrize("google_enabled", [False, True])
async def test_deployment_verifier_accepts_only_selected_catalog_and_checks_binding(h, monkeypatch, google_enabled):
    from scripts import verify_mezan_mcp_gateway as verifier
    from mezan_mcp.security import protected_resource_metadata
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", str(google_enabled).lower())
    monkeypatch.setenv("MEZAN_MCP_PUBLIC_BASE_URL", "https://mezan.test")
    for key in ("MEZAN_MCP_RESOURCE_URL", "MEZAN_MCP_METADATA_URL"):
        monkeypatch.delenv(key, raising=False)
    catalog = (await h.rpc("tools/list")).json()["result"]
    challenge = (await h.rpc("tools/call", {"name": "mezan_health"}, authorization=False)).json()["result"]
    calls = []
    def rpc(endpoint, token, request_id, method, params=None):
        if method == "initialize":
            return {"serverInfo": {"name": "Mezan MCP Gateway"}}
        if method == "tools/list":
            return catalog
        if not token:
            return challenge
        calls.append(params["name"])
        data = {"access": "read-only", "qoyod_network_access": False} if params["name"] == "mezan_health" else {"source": "mezan_google_ads_connections", "accounts": []}
        return {"structuredContent": data, "isError": False}
    monkeypatch.setattr(verifier, "_rpc", rpc)
    monkeypatch.setattr(verifier, "_request_json", lambda *args, **kwargs: (200, {"content-type": "application/json"}, protected_resource_metadata()))
    monkeypatch.setattr(verifier, "_verify_authorization_server_contract", lambda issuer: None)
    verifier.verify("https://mezan.test/api/ai/mcp", "test-token", google_ads=google_enabled)
    assert ("mezan_google_ads_accounts" in calls) is google_enabled
    with pytest.raises(verifier.VerificationError, match="allowlist"):
        verifier.verify("https://mezan.test/api/ai/mcp", "test-token", google_ads=not google_enabled)
