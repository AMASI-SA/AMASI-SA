"""Saved Snapchat charts must expose their scope independently of headlines."""
from copy import deepcopy

import pytest

from integrations_control_center import snapchat_account_timezone_manager as native
from integrations_control_center import snapchat_campaign_management as management
from mezan_mcp import snapchat_reporting


OWNER = "scope-owner"
ACCOUNT = "scope-account"
DAY = "2026-12-01"


def saved_report(result_source, *, totals_scope="all_ads_direct_account_total", hourly=True):
    return {
        "selected_account_id": ACCOUNT,
        "date_from": DAY,
        "date_to": DAY,
        "account_timezone": "America/Los_Angeles",
        "result_source": result_source,
        "action_report_time": "conversion",
        "totals": {"spend_sar": 80, "orders": 4},
        "daily": [{"date": DAY, "spend_sar": 80, "orders": 4}],
        "hourly": [{"hour_index": 0, "spend_sar": 80, "orders": 4}] if hourly else [],
        "campaigns": [{"campaign_id": "campaign-1", "spend_sar": 12}],
        "source": {
            "report_scope": "single_selected_account_native_timezone",
            "platform_totals_scope": totals_scope,
            "platform_source_isolated": True,
            "stored_granularity": "ACCOUNT_LOCAL_HOUR",
            "hourly_result_source": result_source,
            "hourly_action_report_time": "conversion",
            "salla_attribution": {"account_totals_exact_match_only": True},
            "salla_hourly_attribution": {"campaign_rows_exact_match_only": True},
        },
    }


async def read_saved(monkeypatch, reports, *, campaign_id=None, to_date=DAY):
    calls = []
    database = object()

    async def selected_account(db, owner, account_id):
        assert (db, owner, account_id) == (database, OWNER, ACCOUNT)

    async def report(db, owner, **kwargs):
        assert (db, owner) == (database, OWNER)
        calls.append(kwargs)
        return reports[kwargs["result_source"]]

    monkeypatch.setattr(management, "_selected_account", selected_account)
    monkeypatch.setattr(native, "build_account_timezone_campaign_report", report)
    arguments = {"account_id": ACCOUNT, "from_date": DAY, "to_date": to_date}
    if campaign_id is not None:
        arguments["campaign_id"] = campaign_id
    output = await snapchat_reporting.read_workspace(database, OWNER, arguments)
    assert [call["result_source"] for call in calls] == ["platform", "salla"]
    assert all(call["campaign_query"] == campaign_id for call in calls)
    assert all(call["active_campaigns_only"] is False for call in calls)
    assert output["live_provider_read"] is False
    assert output["accounting_write_reached"] is False
    return output


@pytest.mark.asyncio
@pytest.mark.parametrize("campaign_id", ["campaign-1", None])
async def test_filtered_totals_do_not_claim_account_charts_match(monkeypatch, campaign_id):
    platform = saved_report("platform", totals_scope="filtered_campaign_sum")
    platform["totals"]["spend_sar"] = 12
    # A native status filter can produce a filtered total independently of the
    # MCP campaign argument. Trust the native scope, not the argument alone.
    platform["active_campaigns_only"] = campaign_id is None
    reports = {"platform": platform, "salla": saved_report("salla")}
    before = deepcopy(reports)
    output = await read_saved(monkeypatch, reports, campaign_id=campaign_id)
    scope = output["snapchat"]["scope_reconciliation"]
    assert scope["totals_scope"] == "filtered_campaigns"
    assert scope["daily_scope"] == scope["hourly_scope"] == "selected_account_all_campaigns"
    assert scope["same_scope"] is False
    assert scope["status"] == "different_scopes"
    assert {"daily_totals_scope_mismatch", "hourly_totals_scope_mismatch"} <= set(scope["missing_data"])
    assert scope["equality_verified"] is scope["snapshot_alignment_verified"] is False
    for key, original in [("snapchat", platform), ("salla_attribution", reports["salla"])]:
        assert {name: value for name, value in output[key].items() if name != "scope_reconciliation"} == original
    assert reports == before


@pytest.mark.asyncio
@pytest.mark.parametrize("source_key", ["platform_totals_scope", "report_scope", "stored_granularity"])
async def test_missing_provenance_keeps_unfiltered_comparison_unverified(monkeypatch, source_key):
    platform = saved_report("platform")
    platform["source"].pop(source_key)
    output = await read_saved(monkeypatch, {"platform": platform, "salla": saved_report("salla")})
    scope = output["snapchat"]["scope_reconciliation"]
    assert scope["same_scope"] is None
    assert scope["status"] == "not_verified"
    expected = {"platform_totals_scope": "totals_scope_unverified", "report_scope": "daily_scope_unverified",
                "stored_granularity": "hourly_scope_unverified"}[source_key]
    assert expected in scope["missing_data"]
    assert scope["equality_verified"] is scope["snapshot_alignment_verified"] is False


@pytest.mark.asyncio
async def test_same_scope_does_not_prove_same_snapshot_or_equal_values(monkeypatch):
    platform = saved_report("platform")
    platform["hourly"][0]["spend_sar"] = 79
    output = await read_saved(monkeypatch, {"platform": platform, "salla": saved_report("salla")})
    scope = output["snapchat"]["scope_reconciliation"]
    assert scope["same_scope"] is True
    assert scope["status"] == "not_verified"
    assert scope["equality_verified"] is scope["snapshot_alignment_verified"] is False
    assert {"series_totals_equality_unverified", "series_snapshot_alignment_unverified"} <= set(scope["missing_data"])
    assert output["snapchat"]["hourly"][0]["spend_sar"] == 79


@pytest.mark.asyncio
async def test_salla_keeps_exact_attribution_scope_separate_from_platform_filter(monkeypatch):
    reports = {"platform": saved_report("platform", totals_scope="filtered_campaign_sum"),
               "salla": saved_report("salla", totals_scope="filtered_campaign_sum")}
    output = await read_saved(monkeypatch, reports, campaign_id="campaign-1")
    scope = output["salla_attribution"]["scope_reconciliation"]
    assert scope["totals_scope"] == scope["daily_scope"] == scope["hourly_scope"] == "selected_account_exact_attribution"
    assert scope["same_scope"] is True
    assert scope["equality_verified"] is scope["snapshot_alignment_verified"] is False


@pytest.mark.asyncio
async def test_empty_multiday_hourly_axis_is_unavailable(monkeypatch):
    reports = {source: saved_report(source, hourly=False) for source in ("platform", "salla")}
    output = await read_saved(monkeypatch, reports, to_date="2026-12-02")
    for name in ("snapchat", "salla_attribution"):
        scope = output[name]["scope_reconciliation"]
        assert scope["hourly_scope"] == "not_available"
        assert "hourly_series_unavailable" in scope["missing_data"]
        assert scope["same_scope"] is None
        assert scope["equality_verified"] is scope["snapshot_alignment_verified"] is False


@pytest.mark.asyncio
async def test_unrecognized_native_scope_is_not_promoted(monkeypatch):
    reports = {"platform": saved_report("platform", totals_scope="future_scope"), "salla": saved_report("salla")}
    output = await read_saved(monkeypatch, reports)
    scope = output["snapchat"]["scope_reconciliation"]
    assert scope["totals_scope"] == "unverified"
    assert scope["same_scope"] is None
    assert "totals_scope_unverified" in scope["missing_data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("hourly_result_source", "salla"), ("hourly_action_report_time", "impression")])
async def test_hourly_result_source_and_action_window_must_match(monkeypatch, field, value):
    platform = saved_report("platform")
    platform["source"][field] = value
    output = await read_saved(monkeypatch, {"platform": platform, "salla": saved_report("salla")})
    scope = output["snapchat"]["scope_reconciliation"]
    assert scope["hourly_scope"] == "unverified"
    assert scope["same_scope"] is None
    assert "hourly_scope_unverified" in scope["missing_data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action_report_time", [None, "legacy"])
async def test_missing_or_unsupported_action_window_is_not_scope_proof(monkeypatch, action_report_time):
    platform = saved_report("platform")
    platform["action_report_time"] = platform["source"]["hourly_action_report_time"] = action_report_time
    output = await read_saved(monkeypatch, {"platform": platform, "salla": saved_report("salla")})
    scope = output["snapchat"]["scope_reconciliation"]
    assert scope["hourly_scope"] == "unverified"
    assert scope["same_scope"] is None
