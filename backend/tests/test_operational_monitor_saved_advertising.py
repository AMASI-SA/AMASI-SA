"""Synthetic-only tests for read-only advertising monitoring adapter.

These tests do not contact advertising platforms, actual DBs or journals.
"""
import asyncio
import copy
from datetime import datetime, timezone
import sys
import types

import pytest

import operational_monitor_saved_advertising as adapter


OWNER = "owner-fixture"
START = "2026-12-07"
END = "2026-12-13"


def provider(name, status="matched", basis="account_day_aligned"):
    return {
        "provider": name,
        "connection_status": "connected",
        "reconciliation": {
            "status": status,
            "comparison_basis": basis,
            "gap_sar": 17.30,
            "provider_reported_spend_sar": 200,
            "booked_ad_expense_sar": 182.70,
        },
        "campaigns": [{"account": "DO_NOT_EXPOSE"}],
    }


def overview(providers=None):
    if providers is None:
        providers = [
            provider("snapchat"),
            provider("tiktok"),
            provider("meta"),
        ]
    return {
        "range": {
            "date_from": START, "date_to": END,
            "timezone": "Asia/Riyadh", "provider": "all",
        },
        "policy": {
            "mode": "observe_only", "mutations_allowed": False,
            "advertising_mutations_enabled": False,
        },
        "coverage": {
            "source_row_limit_reached": [], "source_warnings": [],
        },
        "providers": providers,
        "private_ledger_entries": ["DO_NOT_EXPOSE"],
    }


def project(value, **kwargs):
    return adapter.prepared_saved_advertising_gap_cases(
        value, owner_id=OWNER, expected_from=START,
        expected_to=END, **kwargs,
    )


def test_exact_matched_providers_yield_empty_partial_not_certified_zero():
    out = project(overview())
    assert out["category"] == "advertising"
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 0 and out["findings"] == []
    assert out["financial_posting_performed"] is False
    assert out["source_reads_performed"] is True


def test_account_day_drift_is_review_not_missing_journal():
    data = overview()
    data["providers"][0] = provider("snapchat", "drift", "account_day_aligned")
    out = project(data)
    assert out["observed_count"] == 1
    record = out["findings"][0]
    assert record["status"] == "needs_review"
    assert record["reason_code"] == "advertising_account_day_spend_drift"
    assert record["source_type"] == "saved_ads_manager_provider_vs_booked_expense"
    assert record["currency"] == "SAR"
    assert "expected_effect" not in record
    assert "amount" not in record
    assert "not_posted" not in str(record)


@pytest.mark.parametrize("status,basis,expected", [
    ("not_comparable", "aggregate_period_only", "advertising_aggregate_only_not_matched"),
    ("not_comparable", "unavailable", "advertising_source_or_ledger_incomplete"),
    ("no_data", "unavailable", "advertising_provider_spend_unavailable"),
])
def test_incomplete_or_aggregate_only_is_not_posted_claim(status, basis, expected):
    data = overview()
    data["providers"][1] = provider("tiktok", status, basis)
    out = project(data)
    assert out["observed_count"] == 1
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == expected
    assert "amount" not in out["findings"][0]


def test_source_row_limit_downgrades_drift_to_unavailable_not_posting():
    data = overview()
    data["providers"][2] = provider("meta", "drift", "account_day_aligned")
    data["coverage"]["source_row_limit_reached"] = ["tiktok_ads_daily"]
    out = project(data)
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == "advertising_period_evidence_incomplete"


def test_cached_match_does_not_suppress_truncated_source_warning():
    data = overview()
    data["coverage"]["source_warnings"] = ["incomplete provider source"]
    out = project(data)
    assert out["count"] is None
    assert out["observed_count"] == 3
    assert all(
        row["status"] == "source_unavailable"
        and row["reason_code"] == "advertising_period_evidence_incomplete"
        for row in out["findings"]
    )


def test_no_source_fields_secrets_or_original_reports_leak():
    data = overview()
    data["providers"][0] = provider("snapchat", "drift", "account_day_aligned")
    data["private_ledger_entries"] = ["SECRET_LEDGER"]
    data["providers"][0]["private_bank"] = "SECRET_BANK"
    result = project(data)
    text = str(result)
    assert "SECRET_LEDGER" not in text
    assert "SECRET_BANK" not in text
    assert "DO_NOT_EXPOSE" not in text
    assert "gap_sar" not in text
    # Opaque grouping hashes can coincidentally contain the digits "200".
    # No actual monetary value or original report field may be exported.
    assert all(value not in (200, "200", "200.00") for row in result["findings"] for value in row.values())
    assert all("amount" not in row and "gap_sar" not in row for row in result["findings"])


@pytest.mark.parametrize("change", [
    lambda d: d["range"].update({"date_to": "2026-12-12"}),
    lambda d: d["range"].update({"provider": "snapchat"}),
    lambda d: d["range"].update({"timezone": "UTC"}),
    lambda d: d["policy"].update({"mode": "operate"}),
    lambda d: d["policy"].update({"mutations_allowed": True}),
    lambda d: d["coverage"].update({"source_row_limit_reached": None}),
    lambda d: d.update(providers=d["providers"][:2]),
    lambda d: d["providers"][1].update({"provider": "snapchat"}),
    lambda d: d["providers"][0].update({"provider": "foreign"}),
    lambda d: d["providers"][0]["reconciliation"].update({"status": "not_posted"}),
    lambda d: d["providers"][0]["reconciliation"].update({"status": "drift", "comparison_basis": "aggregate_period_only"}),
    lambda d: d["providers"][0]["reconciliation"].update({"status": "matched", "comparison_basis": "unavailable"}),
])
def test_malformed_scope_provider_or_comparison_is_rejected(change):
    data = overview()
    change(data)
    with pytest.raises(ValueError):
        project(data)


def test_owner_and_period_limits_are_strict():
    with pytest.raises(ValueError):
        adapter.prepared_saved_advertising_gap_cases(
            overview(), owner_id=" ", expected_from=START, expected_to=END)
    with pytest.raises(ValueError):
        adapter.prepared_saved_advertising_gap_cases(
            overview(), owner_id=OWNER, expected_from="2026-12-01", expected_to=END)
    with pytest.raises(ValueError):
        adapter.prepared_saved_advertising_gap_cases(
            overview(), owner_id=OWNER, expected_from=END, expected_to=START)


def test_collector_calls_only_saved_readonly_service_with_7_completed_riyadh_days(monkeypatch):
    calls = []
    class FakeService:
        def __init__(self, db, *, now):
            assert db is db_marker
            calls.append(("constructed", now()))
        async def overview(self, owner, **kwargs):
            calls.append(("overview", owner, kwargs))
            assert kwargs["date_from"] == START
            assert kwargs["date_to"] == END
            assert kwargs["provider"] == "all"
            assert kwargs["limit"] == 1
            return overview()
    fake = types.ModuleType("ads_manager.service")
    fake.AdsManagerService = FakeService
    monkeypatch.setitem(sys.modules, "ads_manager.service", fake)
    real_datetime = datetime
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = real_datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)
            return fixed if tz is None else fixed.astimezone(tz)
    monkeypatch.setattr(adapter, "datetime", FixedDateTime)
    db_marker = object()
    out = asyncio.run(adapter.collect_saved_advertising_gap_cases(db_marker, OWNER))
    assert out["observed_count"] == 0 and out["count"] is None
    assert [call[0] for call in calls] == ["constructed", "overview"]
    assert calls[1][1] == OWNER
    assert out["financial_posting_performed"] is False
