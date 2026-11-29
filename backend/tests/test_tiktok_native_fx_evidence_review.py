"""Review-only regression cases for TikTok native currency and FX evidence."""
import pytest

from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows
from dashboard_tiktok_coverage import costed_tiktok_reporting_rows, verified_tiktok_reporting_rows
from integrations_control_center.ad_daily_close_proof import close_proof

DAY = "2026-11-15"

def fact(account_id="a", currency="USD", amount=2):
    return {
        "ad_account_id": account_id, "date": DAY,
        "currency_native": currency, "spend_native": amount, "spend_sar": amount * 3.7544,
        "account_timezone": "Asia/Riyadh",
        "source_mode": "tiktok_marketing_reporting_v2",
        "observed_at": DAY + "T12:00:00+03:00",
        "source_close_proof": close_proof(
            account_id=account_id, business_date=DAY, timezone="Asia/Riyadh", currency=currency,
            spend=amount, provider_row_count=1, complete_response=True,
            explicit_spend_present=True, identity_proven=True,
            source_mode="tiktok_marketing_reporting_v2", observed_at=DAY + "T12:00:00+03:00",
        ),
    }

def setting(account_id="a", currency="USD", rate=3.7544):
    return {"provider": "tiktok_ads", "external_account_id": account_id,
            "native_currency": currency, "exchange_rate_to_sar": rate}

@pytest.mark.parametrize("config", [
    setting(currency="SAR", rate=1), setting(rate=0), setting(rate=True),
    setting(rate=None), setting(rate=float("nan")), setting(rate=21),
])
def test_invalid_tiktok_fx_is_unresolved_not_zero(config):
    raw = [fact()]
    before = raw[0].copy()
    source, verified = verified_tiktok_reporting_rows(["a"], DAY, DAY, raw)
    result = apply_cost_settings_to_fact_rows({"tiktok": verified}, [], [config])
    row = result["platform_rows"]["tiktok"][0]
    coverage, rows = costed_tiktok_reporting_rows(["a"], DAY, DAY, source, [row])
    assert source["coverage_complete"]
    assert not result["coverage"]["complete"]
    assert result["coverage"]["tiktok_fx_unresolved_rows"] == 1
    assert row["effective_spend_sar"] is None
    assert result["accounts"] == []
    assert not coverage["coverage_complete"]
    assert coverage["cost_unresolved_account_days"] == 1
    assert not rows
    assert raw[0] == before

def test_partial_conflict_keeps_explicit_zero_and_good_account():
    raw = [fact("a"), fact("b", amount=0), fact("c", amount=2)]
    source, verified = verified_tiktok_reporting_rows(["a", "b", "c"], DAY, DAY, raw)
    result = apply_cost_settings_to_fact_rows(
        {"tiktok": verified}, [], [setting("a", "SAR", 1), setting("b"), setting("c")]
    )
    coverage, rows = costed_tiktok_reporting_rows(
        ["a", "b", "c"], DAY, DAY, source, result["platform_rows"]["tiktok"]
    )
    assert not coverage["coverage_complete"]
    assert coverage["covered_account_days"] == 2
    assert {r["ad_account_id"]: r["effective_spend_sar"] for r in rows} == {
        "b": 0, "c": 7.5088,
    }

def test_existing_default_rate_preserved_when_setting_absent():
    result = apply_cost_settings_to_fact_rows({"tiktok": [fact()]}, [], [])
    assert result["coverage"]["complete"]
    assert result["platform_rows"]["tiktok"][0]["effective_spend_sar"] == 7.5088

def test_account_currency_conflict_blocked():
    accounts = [{"provider": "tiktok_ads", "external_account_id": "a", "currency": "SAR"}]
    result = apply_cost_settings_to_fact_rows({"tiktok": [fact()]}, accounts, [setting()])
    assert not result["coverage"]["complete"]
    assert result["platform_rows"]["tiktok"][0]["effective_cost_issue"] == "native_currency_conflict"
