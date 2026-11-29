"""Exact business-date membership for TikTok account-day coverage."""
import pytest

from dashboard_tiktok_coverage import verified_tiktok_reporting_rows


def fact(day, amount=0, account="a"):
    return {
        "ad_account_id": account,
        "date": day,
        "spend_native": amount,
        "spend_sar": amount,
        "currency_native": "SAR",
        "account_timezone": "Asia/Riyadh",
        "source_close_proof": {
            "complete": True, "complete_response": True,
            "explicit_spend_present": True, "account_id": account,
            "business_date": day, "zero_confirmed": amount == 0,
        },
    }


@pytest.mark.parametrize("bad_day", ["2026-11-14T00:00:00", "2026-11-14x", "2026-11-14 ", "20261115", "2026-W46-7"])
def test_malformed_day_cannot_replace_missing_expected_day(bad_day):
    known = fact("2026-11-14", 7)
    coverage, rows = verified_tiktok_reporting_rows(
        ["a"], "2026-11-14", "2026-11-15", [known, fact(bad_day, 5)]
    )
    assert not coverage["coverage_complete"]
    assert coverage["missing_account_days"] == 1
    assert rows == [known]


def test_complete_canonical_days_preserve_explicit_zero_and_ignore_outside_range():
    inside = [fact("2026-11-14"), fact("2026-11-15", 7)]
    coverage, rows = verified_tiktok_reporting_rows(
        ["a"], "2026-11-14", "2026-11-15",
        inside + [fact("2026-11-16", 9), fact("2026-11-14x", 4, "other")],
    )
    assert coverage["coverage_complete"]
    assert rows == inside


def test_malformed_expected_account_row_prevents_false_complete_even_with_all_days():
    inside = [fact("2026-11-14"), fact("2026-11-15", 7)]
    coverage, rows = verified_tiktok_reporting_rows(
        ["a"], "2026-11-14", "2026-11-15", inside + [fact("2026-11-14x", 4)]
    )
    assert not coverage["coverage_complete"]
    assert rows == inside
