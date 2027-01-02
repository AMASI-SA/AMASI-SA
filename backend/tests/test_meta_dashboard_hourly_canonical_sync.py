import ast
from pathlib import Path


def test_meta_scheduler_reuses_existing_dashboard_hourly_projection():
    scheduler = Path("backend/integrations_control_center/ads_auto_sync_scheduler.py").read_text()
    dashboard_refresh = Path("backend/integrations_control_center/dashboard_ads_platform_refresh.py").read_text()

    assert any(
        isinstance(node, ast.ImportFrom)
        and node.level == 1
        and node.module == "dashboard_ads_platform_refresh"
        and any(name.name == "_refresh_meta_hourly" for name in node.names)
        for node in ast.parse(scheduler).body
    )
    assert "hourly = await _refresh_meta_hourly(db, user_id, end_date)" in scheduler
    assert "async def _refresh_meta_hourly(" in dashboard_refresh
    assert "hourly_stats_aggregated_by_advertiser_time_zone" in dashboard_refresh
    assert "upsert_platform_hour(" in dashboard_refresh


def test_meta_hourly_projection_stays_inside_existing_meta_sync_not_new_scheduler():
    scheduler = Path("backend/integrations_control_center/ads_auto_sync_scheduler.py").read_text()
    assert scheduler.count("async def auto_sync_loop(") == 1
    assert scheduler.count("async def _refresh_meta(") == 1
    assert 'result = {**result, "hourly": hourly}' in scheduler


# Runtime regressions below are preparation-only until Root authorizes a guarded
# old-body RED then candidate-body GREEN. All amounts/identities are synthetic.
from copy import deepcopy
from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def _hourly_producer(status="complete", *, errors=0, zone=None):
    # Actual _refresh_native_hourly shape has no timezone by default.
    value = {"provider": "meta_ads", "status": status,
             "hourly_rows_saved": 24, "errors_count": errors,
             "error_samples": ([{"ad_account_id": "act_fixture", "code": "hourly_explicit_hours_missing",
                                  "message": "source-owned generic diagnostic"}] if errors else []),
             "raw_provider_payload": {"access_token": "NEVER_RETAIN_PROVIDER_PAYLOAD"}}
    if zone is not None:
        value["timezone"] = zone
    return value


@pytest.fixture
def meta_case(monkeypatch):
    from integrations_control_center import ads_auto_sync_scheduler as scheduler
    # Reuse the existing scheduler's approved in-memory Mongo-shaped fixture.
    from test_ads_auto_sync_scheduler_v2 import _DB

    owner, run_id = "fixture-owner", "fixture-meta-run"
    now = datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc)
    db = _DB({scheduler.RUNS_COLLECTION: [{"user_id": owner, "run_id": run_id}]})
    daily = {"status": "complete", "date_from": "2026-01-02", "date_to": "2026-01-02",
             "accounts_attempted": 1, "accounts_complete": 1, "rows_saved": 7,
             "campaign_rows_saved": 3, "errors_count": 0, "error_samples": [],
             "native_daily_amount": None, "items": [{"saved_daily_amount": "123.45"}]}
    active, start = AsyncMock(return_value=None), AsyncMock(return_value=run_id)
    daily_call, hourly_call = AsyncMock(return_value=daily), AsyncMock(return_value=_hourly_producer())
    record_error, reauth = AsyncMock(return_value="fixture-error"), AsyncMock()
    monkeypatch.setattr(scheduler, "meta_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "meta_reporting_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: now)
    monkeypatch.setattr(scheduler, "_active_run", active)
    monkeypatch.setattr(scheduler, "_start_run", start)
    monkeypatch.setattr(scheduler, "run_meta_reporting_sync", daily_call)
    monkeypatch.setattr(scheduler, "_refresh_meta_hourly", hourly_call)
    monkeypatch.setattr(scheduler, "_record_error", record_error)
    monkeypatch.setattr(scheduler, "_mark_needs_reauth", reauth)
    original_finish = scheduler._finish_run
    final_results = []

    async def observe_finish(*args, **kwargs):
        final_results.append(deepcopy(kwargs))
        return await original_finish(*args, **kwargs)

    monkeypatch.setattr(scheduler, "_finish_run", observe_finish)
    return SimpleNamespace(scheduler=scheduler, db=db, owner=owner, run_id=run_id, now=now,
                           daily=daily, active=active, start=start, daily_call=daily_call,
                           hourly_call=hourly_call, record_error=record_error, reauth=reauth,
                           final_results=final_results)


async def _run_meta(case):
    return await case.scheduler._refresh_meta(
        case.db, user_id=case.owner, start_date=date(2026, 1, 2),
        end_date=date(2026, 1, 2), now=case.now)


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", [None, "Asia/Riyadh", "UTC"], ids=["no-zone", "Riyadh", "UTC"])
@pytest.mark.parametrize("status,errors", [("complete", 0), ("partial", 1), ("failed", 2)])
async def test_meta_actual_hourly_shape_updates_terminal_status_and_saved_summary(meta_case, status, errors, zone):
    case = meta_case
    original_daily = deepcopy(case.daily)
    hourly = _hourly_producer(status, errors=errors, zone=zone)
    original_hourly = deepcopy(hourly)
    case.hourly_call.return_value = hourly
    result = await _run_meta(case)
    expected_status = "complete" if status == "complete" else "partial"
    stored = case.db.rows[case.scheduler.RUNS_COLLECTION][0]
    assert result["status"] == stored["status"] == expected_status
    assert result["errors_count"] == stored["summary"]["errors_count"] == errors
    observed = stored["summary"]["hourly"]
    assert observed["status"] == status
    assert observed["hourly_rows_saved"] == 24 and observed["errors_count"] == errors
    if zone is None:
        assert "timezone" not in observed
    else:
        assert observed["timezone"] == zone
    assert result["rows_saved"] == stored["summary"]["rows_saved"] == 7
    assert result["campaign_rows_saved"] == 3 and result["accounts_complete"] == 1
    assert case.daily == original_daily and hourly == original_hourly
    raw_result = case.final_results[0]["result"]
    assert raw_result["native_daily_amount"] is None
    assert raw_result["items"] == [{"saved_daily_amount": "123.45"}]
    assert "NEVER_RETAIN_PROVIDER_PAYLOAD" not in json.dumps([result, stored])
    case.start.assert_awaited_once(); case.daily_call.assert_awaited_once(); case.hourly_call.assert_awaited_once()
    case.record_error.assert_not_awaited(); case.reauth.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    None, [], {"provider": "meta_ads"},
    {"status": "unknown"}, {"status": {}}, {"hourly_rows_saved": "24"}, {"errors_count": True},
    {"error_samples": "NEVER_RETAIN_PROVIDER_PAYLOAD"},
    {"error_samples": [{"code": "https://NEVER_RETAIN_PROVIDER_PAYLOAD", "raw": "secret"}]},
    {"timezone": "not/a/real-zone"}, {"provider": "google_ads"},
], ids=["none", "list", "missing", "status", "status-object", "rows", "bool-count", "samples-type", "unsafe-code", "bad-zone", "wrong-provider"])
async def test_meta_malformed_hourly_result_is_retained_as_incomplete_without_raw_payload(meta_case, bad):
    case = meta_case
    hourly = _hourly_producer()
    if isinstance(bad, dict) and bad != {"provider": "meta_ads"}:
        hourly.update(bad)
    else:
        hourly = bad
    case.hourly_call.return_value = hourly
    result = await _run_meta(case)
    stored = case.db.rows[case.scheduler.RUNS_COLLECTION][0]
    assert result["status"] == stored["status"] == "partial"
    assert result["errors_count"] >= 1
    assert stored["summary"]["hourly"]["status"] == "invalid"
    assert any(x.get("code") == "meta_hourly_result_invalid" for x in stored["summary"]["error_samples"])
    assert "NEVER_RETAIN_PROVIDER_PAYLOAD" not in json.dumps([result, stored])
    assert result["rows_saved"] == 7
    case.start.assert_awaited_once(); case.daily_call.assert_awaited_once(); case.hourly_call.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["partial", "failed"])
async def test_meta_incomplete_hourly_without_error_count_is_not_silently_complete(meta_case, status):
    case = meta_case
    case.hourly_call.return_value = _hourly_producer(status, errors=0)
    result = await _run_meta(case)
    assert result["status"] == "partial" and result["errors_count"] == 1
    assert result["hourly"]["status"] == status


@pytest.mark.asyncio
async def test_meta_combines_daily_and_hourly_errors_without_changing_daily_facts(meta_case):
    case = meta_case
    case.daily.update(status="partial", errors_count=2,
                      error_samples=[{"code": "daily_fixture_error", "message": "safe original diagnostic"}])
    before = deepcopy(case.daily)
    case.hourly_call.return_value = _hourly_producer("failed", errors=3)
    result = await _run_meta(case)
    stored = case.db.rows[case.scheduler.RUNS_COLLECTION][0]
    assert result["status"] == stored["status"] == "partial"
    assert result["errors_count"] == stored["summary"]["errors_count"] == 5
    assert any(x["code"] == "daily_fixture_error" for x in result["error_samples"])
    assert any(x["code"] == "hourly_explicit_hours_missing" for x in result["error_samples"])
    assert case.daily == before and result["rows_saved"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["meta_rate_limited", "meta_needs_reauth"])
async def test_meta_original_daily_error_path_and_quotas_are_unchanged(meta_case, code):
    case = meta_case
    case.daily_call.side_effect = case.scheduler.MetaReportingError(
        code, "source-owned safe diagnostic", status_code=429, retryable=True)
    result = await _run_meta(case)
    assert result["status"] == "failed"
    assert case.db.rows[case.scheduler.RUNS_COLLECTION][0]["status"] == "failed"
    case.daily_call.assert_awaited_once(); case.hourly_call.assert_not_awaited()
    case.record_error.assert_awaited_once()
    assert case.record_error.await_args.kwargs["code"] == code
    if code == "meta_needs_reauth":
        case.reauth.assert_awaited_once()
    else:
        case.reauth.assert_not_awaited()


@pytest.mark.asyncio
async def test_meta_existing_active_run_still_blocks_new_reporting(meta_case):
    case = meta_case
    case.active.return_value = {"run_id": "already-running"}
    result = await _run_meta(case)
    assert result["status"] == "skipped" and result["reason"] == "sync_in_progress"
    case.start.assert_not_awaited(); case.daily_call.assert_not_awaited(); case.hourly_call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["meta_oauth_configured", "meta_reporting_enabled"])
async def test_meta_existing_disabled_gate_still_precedes_any_run(meta_case, monkeypatch, flag):
    case = meta_case
    monkeypatch.setattr(case.scheduler, flag, lambda: False)
    result = await _run_meta(case)
    assert result["status"] == "skipped" and result["reason"] == "disabled"
    case.active.assert_not_awaited(); case.start.assert_not_awaited()
    case.daily_call.assert_not_awaited(); case.hourly_call.assert_not_awaited()


@pytest.mark.parametrize("zone", [None, "UTC", "Asia/Riyadh"])
def test_non_meta_hourly_summary_keeps_existing_timezone_contract(meta_case, zone):
    hourly = {"provider": "tiktok_ads", "status": "partial", "report_date": "2026-01-02",
              "source_dates": ["2026-01-02"], "hourly_rows_saved": 24, "errors_count": 1}
    if zone is not None:
        hourly["timezone"] = zone
    result = meta_case.scheduler._safe_summary({"hourly": hourly})
    if zone == "Asia/Riyadh":
        assert result["hourly"] == {key: hourly.get(key) for key in
            ("status", "report_date", "timezone", "source_dates", "hourly_rows_saved", "errors_count")}
    else:
        assert "hourly" not in result


@pytest.mark.asyncio
async def test_meta_known_disabled_hourly_shape_is_skipped_diagnostic_not_invalid(meta_case):
    case = meta_case
    case.hourly_call.return_value = {"provider": "meta_ads", "status": "skipped", "reason": "disabled"}
    result = await _run_meta(case)
    stored = case.db.rows[case.scheduler.RUNS_COLLECTION][0]
    assert result["status"] == stored["status"] == "partial"
    assert result["errors_count"] == 1 and result["rows_saved"] == 7
    assert stored["summary"]["hourly"] == {
        "status": "skipped", "hourly_rows_saved": None, "errors_count": 1, "reason": "disabled"}
    case.hourly_call.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("daily_status,expected", [
    ("partial", "partial"), ("failed", "failed"), ("skipped", "skipped"),
    ("unknown", "failed"), (None, "failed"), ({}, "failed"),
])
async def test_meta_daily_noncomplete_state_is_never_upgraded_by_successful_hourly(meta_case, daily_status, expected):
    case = meta_case
    case.daily["status"] = daily_status
    result = await _run_meta(case)
    assert result["status"] == case.db.rows[case.scheduler.RUNS_COLLECTION][0]["status"] == expected
    assert result["rows_saved"] == 7
    case.daily_call.assert_awaited_once(); case.hourly_call.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["meta_rate_limited", "meta_needs_reauth"])
async def test_meta_original_hourly_exception_path_does_not_retry_or_invent_success(meta_case, code):
    case = meta_case
    case.hourly_call.side_effect = case.scheduler.MetaReportingError(
        code, "source-owned safe diagnostic", status_code=429, retryable=True)
    result = await _run_meta(case)
    assert result["status"] == "failed"
    assert case.db.rows[case.scheduler.RUNS_COLLECTION][0]["status"] == "failed"
    case.daily_call.assert_awaited_once(); case.hourly_call.assert_awaited_once()
    case.record_error.assert_awaited_once()
    assert case.record_error.await_args.kwargs["code"] == code
    if code == "meta_needs_reauth":
        case.reauth.assert_awaited_once()
    else:
        case.reauth.assert_not_awaited()
