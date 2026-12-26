"""Native Google search transport diagnostics; synthetic provider facts, no writes."""
from copy import deepcopy
import json

import httpx
import pytest
import pytest_asyncio

from tests.test_mezan_mcp_google_ads import ACCOUNT, OTHER, h, payload
from mezan_mcp import google_ads
from mezan_mcp.security import Principal

ARGS = {"account_id": ACCOUNT, "campaign_id": "900", "from_date": "2026-12-19", "to_date": "2026-12-25"}


@pytest_asyncio.fixture
async def diagnostic(h):
    h.rows["conversion_goal_campaign_config"] = [{"conversionGoalCampaignConfig": {
        "campaign": f"customers/{ACCOUNT}/campaigns/900", "goalConfigLevel": "CAMPAIGN"}}]
    h.rows["campaign_conversion_goal"] = [{"campaignConversionGoal": {
        "campaign": f"customers/{ACCOUNT}/campaigns/900", "category": "PURCHASE", "origin": "WEBSITE", "biddable": False}}]
    h.rows["conversion_action"] = [{"conversionAction": {"id": "444", "resourceName": f"customers/{ACCOUNT}/conversionActions/444",
        "name": "Purchase", "category": "PURCHASE", "origin": "WEBSITE", "status": "ENABLED", "type": "WEBPAGE",
        "primaryForGoal": False, "countingType": "MANY_PER_CLICK", "clickThroughLookbackWindowDays": "30", "viewThroughLookbackWindowDays": "1",
        "attributionModelSettings": {"attributionModel": "GOOGLE_SEARCH_ATTRIBUTION_DATA_DRIVEN"},
        "tagSnippets": [{"eventSnippet": "private_tracking_script"}], "customerEmail": "never-return@example.test"}}]
    h.segment_rows = [{"campaign": {"id": "900"}, "segments": {"conversionAction": f"customers/{ACCOUNT}/conversionActions/444", "conversionActionName": "Purchase", "conversionActionCategory": "PURCHASE"},
        "metrics": {"conversions": "0", "allConversions": "2", "conversionsValue": "0", "allConversionsValue": "150"}}]
    h.truncate_sections = set()
    base = h.provider
    def provider(request):
        query = json.loads(request.content)["query"]
        if request.url.path.endswith("/googleAdsFields:search"):
            return base(request)
        if "segments.conversion_action" not in query:
            return base(request)
        h.requests.append((request.url.path, json.loads(request.content)))
        assert request.url.path.endswith("/googleAds:search")
        rows = deepcopy(h.segment_rows)
        if "metrics.conversions_by_conversion_date" in query:
            for row in rows:
                row["metrics"] = {"conversionsByConversionDate": "0", "allConversionsByConversionDate": "2",
                    "conversionsValueByConversionDate": "0", "allConversionsValueByConversionDate": "150"}
        response = {"results": rows}
        if "action_metrics" in h.truncate_sections:
            response["nextPageToken"] = "provider-next-page-not-a-secret"
        return httpx.Response(200, json=response)
    h.provider = provider
    return h


@pytest.mark.asyncio
async def test_diagnostic_catalog_and_live_native_projection_are_readonly(diagnostic):
    tools = (await diagnostic.rpc("tools/list")).json()["result"]["tools"]
    tool = next(row for row in tools if row["name"] == "mezan_google_ads_conversion_diagnostics")
    assert tool["annotations"]["readOnlyHint"] is True
    assert google_ads.GOOGLE_READ_SCOPE in tool["securitySchemes"][0]["scopes"]
    before = {name: await diagnostic.db[name].find().to_list(None) for name in await diagnostic.db.list_collection_names()}
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["campaign_goal_config"]["items"][0]["goal_config_level"] == "CAMPAIGN"
    assert data["campaign_goals"]["items"][0]["biddable"] is False
    assert data["purchase_actions"]["items"][0]["primary_for_goal"] is False
    assert data["metrics_by_conversion_action"]["items"][0]["metrics"]["all_conversions"] == "2"
    assert data["metrics_by_conversion_action"]["items"][0]["metrics"]["conversions"] == "0"
    assert data["browser_purchase_delivery_proven"] is False and data["root_cause_proven"] is False
    assert data["configuration_time_basis"] == "current_settings_not_historical_period_settings"
    assert data["period"]["timezone"] == "Asia/Riyadh"
    assert "private_tracking_script" not in repr(data) and "never-return@example.test" not in repr(data)
    assert all("tag_snippets" not in body["query"] for _, body in diagnostic.requests)
    assert all(path.endswith(("/googleAds:search", "/googleAdsFields:search")) for path, _ in diagnostic.requests)
    assert all(client.client.is_closed for client in diagnostic.clients)
    assert {name: await diagnostic.db[name].find().to_list(None) for name in await diagnostic.db.list_collection_names()} == before


@pytest.mark.asyncio
async def test_missing_optional_fields_remain_null_with_exact_field_gaps(diagnostic):
    diagnostic.gaps = {"conversion_action.primary_for_goal", "metrics.all_conversions"}
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["purchase_actions"]["items"][0]["primary_for_goal"] is None
    assert "conversion_action.primary_for_goal" in data["field_gaps"]
    assert data["metrics_by_conversion_action"]["items"][0]["metrics"]["all_conversions"] is None
    assert data["complete"] is False


@pytest.mark.asyncio
async def test_unavailable_resource_keeps_other_diagnostics_and_safe_error(diagnostic):
    diagnostic.gaps = {"campaign_conversion_goal.category", "campaign_conversion_goal.campaign"}
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["campaign_goals"]["complete"] is False
    assert data["campaign_goals"]["error_code"] == "google_ads_read_contract_unavailable"
    assert data["account_goals"]["items"][0]["category"] == "PURCHASE"
    assert data["purchase_actions"]["items"]


@pytest.mark.asyncio
async def test_paged_action_rows_and_provider_truncation_are_never_full_coverage(diagnostic):
    diagnostic.segment_rows += [{**deepcopy(diagnostic.segment_rows[0]), "segments": {
        "conversionAction": f"customers/{ACCOUNT}/conversionActions/445", "conversionActionName": "Second purchase"}}]
    first = payload(await diagnostic.call("conversion_diagnostics", {**ARGS, "limit": 1}))
    assert first["metrics_by_conversion_action"]["next_page"] == 2
    assert len(first["metrics_by_conversion_action"]["items"]) == 1
    second = payload(await diagnostic.call("conversion_diagnostics", {**ARGS, "limit": 1, "page": 2}))
    assert second["metrics_by_conversion_action"]["items"][0]["conversion_action_id"] == "445"
    assert second["campaign_goal_config"]["items"][0]["goal_config_level"] == "CAMPAIGN"
    diagnostic.truncate_sections.add("action_metrics")
    partial = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert partial["metrics_by_conversion_action"]["source_complete"] is False
    assert partial["complete"] is False


@pytest.mark.asyncio
async def test_empty_conversion_report_is_not_proof_that_purchase_event_never_fired(diagnostic):
    diagnostic.segment_rows = []
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["metrics_by_conversion_action"]["items"] == []
    assert data["metrics_by_conversion_action"]["zero_rows_may_be_omitted"] is True
    assert data["browser_purchase_delivery_proven"] is False


@pytest.mark.asyncio
async def test_unsupported_or_omitted_metric_is_not_read_as_zero(diagnostic):
    diagnostic.segment_rows[0]["metrics"].pop("conversions")
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["metrics_by_conversion_action"]["items"][0]["metrics"]["conversions"] is None
    assert "response_omitted:metrics.conversions" in data["field_gaps"]


@pytest.mark.asyncio
async def test_unproved_custom_goal_selection_is_not_reported_as_no_custom_goal(diagnostic):
    diagnostic.gaps = {"conversion_goal_campaign_config.custom_conversion_goal"}
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["custom_goal"]["not_applicable"] is None
    assert data["custom_goal"]["complete"] is False


@pytest.mark.asyncio
async def test_nonfinite_metrics_are_null_and_incomplete(diagnostic):
    diagnostic.segment_rows[0]["metrics"]["conversions"] = "NaN"
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["metrics_by_conversion_action"]["items"][0]["metrics"]["conversions"] is None
    assert "invalid_metric:metrics.conversions" in data["field_gaps"]


@pytest.mark.asyncio
async def test_custom_goal_membership_remains_visible_even_for_secondary_purchase_action(diagnostic):
    goal = f"customers/{ACCOUNT}/customConversionGoals/77"
    diagnostic.rows["conversion_goal_campaign_config"][0]["conversionGoalCampaignConfig"]["customConversionGoal"] = goal
    diagnostic.rows["custom_conversion_goal"] = [{"customConversionGoal": {"resourceName": goal, "name": "Purchase subset", "status": "ENABLED",
        "conversionActions": [f"customers/{ACCOUNT}/conversionActions/444"], "tagSnippet": "never-return"}}]
    data = payload(await diagnostic.call("conversion_diagnostics", ARGS))
    assert data["custom_goal"]["items"][0]["conversion_actions"] == [{"resource_name": f"customers/{ACCOUNT}/conversionActions/444"}]
    assert data["purchase_actions"]["items"][0]["primary_for_goal"] is False
    assert data["root_cause_proven"] is False
    assert "never-return" not in repr(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["scope", "foreign_account", "bad_campaign", "bad_period"])
async def test_invalid_scope_identity_and_period_do_not_reach_provider(diagnostic, change):
    arguments = dict(ARGS)
    if change == "scope":
        diagnostic.identity = Principal(diagnostic.identity.subject, diagnostic.identity.tenant_id, frozenset({"mezan:read"}))
    elif change == "foreign_account":
        arguments["account_id"] = OTHER
    elif change == "bad_campaign":
        arguments["campaign_id"] = "900 OR 1=1"
    else:
        arguments["to_date"] = "2026-12-18"
    result = await diagnostic.call("conversion_diagnostics", arguments)
    assert result.get("error") or result["result"]["isError"]
    assert not diagnostic.requests


@pytest.mark.asyncio
async def test_provider_failure_closes_native_client_without_secret_payload(diagnostic):
    diagnostic.fail = True
    result = await diagnostic.call("conversion_diagnostics", ARGS)
    assert result["result"]["isError"] is True
    assert all(client.client.is_closed for client in diagnostic.clients)
    assert "private-provider-secret" not in repr(result)
