"""Review-only regressions for Meta amount evidence and fee coverage."""
import pytest

from dashboard_v2_ad_costs import (
    apply_cost_settings_to_fact_rows,
    bank_commission_amount_available,
)


def fact(account="a", **values):
    return {"ad_account_id": account, "currency_native": "SAR", **values}


@pytest.mark.parametrize("invalid", [-1, True, "invalid", float("nan"), float("inf")])
@pytest.mark.parametrize("field", ["spend_native", "spend_sar"])
def test_invalid_amount_is_not_confirmed_zero(field, invalid):
    row = fact(**{field: invalid})
    if field == "spend_native":
        row["spend_sar"] = 100
    result = apply_cost_settings_to_fact_rows({"meta": [row]}, [], [])
    assert result["coverage"]["complete"] is False
    assert result["coverage"]["meta_numeric_unresolved_rows"] == 1
    assert result["platform_rows"]["meta"][0]["effective_spend_sar"] is None
    assert result["platform_rows"]["meta"][0]["effective_cost_unresolved"] is True
    assert result["accounts"] == []
    assert result["total_fee_sar"] is None
    assert not bank_commission_amount_available(result)


@pytest.mark.parametrize("row", [
    fact(spend_native=0),
    fact(spend_sar=0),
    fact(spend_native=0, spend_sar="unused"),
])
def test_confirmed_zero_remains_available(row):
    result = apply_cost_settings_to_fact_rows({"meta": [row]}, [], [])
    assert result["coverage"]["complete"] is True
    assert result["total_effective_spend_sar"] == 0
    assert bank_commission_amount_available(result)


def test_missing_amount_does_not_erase_other_known_account():
    result = apply_cost_settings_to_fact_rows(
        {"meta": [fact("a", spend_native=100), fact("b")]}, [], []
    )
    assert result["coverage"]["complete"] is False
    assert result["total_effective_spend_sar"] == 100
    assert [account["external_account_id"] for account in result["accounts"]] == ["a"]
    assert result["total_fee_sar"] is None


def test_nonfinite_effective_amount_is_unresolved():
    row = {"ad_account_id": "a", "currency_native": "USD", "spend_native": 1e308}
    result = apply_cost_settings_to_fact_rows({"meta": [row]}, [], [])
    assert result["coverage"]["complete"] is False
    assert result["platform_rows"]["meta"][0]["effective_cost_issue"] == "invalid_effective_spend"
    assert result["total_fee_sar"] is None
