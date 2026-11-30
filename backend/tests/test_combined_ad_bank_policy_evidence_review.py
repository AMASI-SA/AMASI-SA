"""Review-only regressions for spend vs. ad-bank fee policy evidence."""
import pytest

from dashboard_v2_ad_costs import (
    apply_cost_settings_to_fact_rows,
    bank_commission_amount_available,
)


def fact(account="a", spend=100):
    return {
        "ad_account_id": account, "currency_native": "SAR",
        "spend_native": spend, "spend_sar": spend,
    }


def setting(provider, account="a", **fee_policy):
    return {
        "provider": provider + "_ads", "external_account_id": account,
        "native_currency": "SAR", "exchange_rate_to_sar": 1,
        **fee_policy,
    }


@pytest.mark.parametrize("provider", ["meta", "tiktok"])
@pytest.mark.parametrize("policy", [
    {"apply_bank_commission": True},
    {"apply_bank_commission": True, "bank_commission_pct": -1},
    {"apply_bank_commission": True, "bank_commission_pct": 21},
    {"apply_bank_commission": True, "bank_commission_pct": True},
    {"apply_bank_commission": True, "bank_commission_pct": float("nan")},
    {"apply_bank_commission": "false", "bank_commission_pct": 2},
    {"bank_commission_pct": 2},
])
def test_ambiguous_policy_does_not_certify_zero(provider, policy):
    result = apply_cost_settings_to_fact_rows(
        {provider: [fact()]}, [], [setting(provider, **policy)]
    )
    assert result["coverage"]["complete"] is True
    assert result["total_effective_spend_sar"] == 100
    assert result["coverage"]["bank_commission_complete"] is False
    assert result["coverage"]["unresolved_bank_commission_accounts"] == 1
    assert result["total_fee_sar"] is None
    assert result["accounts"][0]["bank_commission_fee_sar"] is None
    assert not bank_commission_amount_available(result)


@pytest.mark.parametrize("policy,spend,expected", [
    ({"apply_bank_commission": False}, 100, 0),
    ({"apply_bank_commission": True, "bank_commission_pct": 0}, 100, 0),
    ({"apply_bank_commission": True, "bank_commission_pct": 2.3}, 100, 2.3),
    ({"apply_bank_commission": True}, 0, 0),
])
def test_confirmed_fee_or_zero_remains_numeric(policy, spend, expected):
    result = apply_cost_settings_to_fact_rows(
        {"meta": [fact(spend=spend)]}, [], [setting("meta", **policy)]
    )
    assert bank_commission_amount_available(result)
    assert result["total_fee_sar"] == expected


def test_partial_known_fee_is_not_complete_portfolio_fee():
    result = apply_cost_settings_to_fact_rows(
        {"meta": [fact("a"), fact("b")]}, [], [
            setting("meta", "a", apply_bank_commission=True, bank_commission_pct=2),
            setting("meta", "b", apply_bank_commission=True),
        ]
    )
    assert result["total_effective_spend_sar"] == 200
    assert result["known_fee_sar"] == 2
    assert result["total_fee_sar"] is None
    assert not bank_commission_amount_available(result)


def test_absent_record_preserves_existing_provider_default():
    result = apply_cost_settings_to_fact_rows({"meta": [fact()]}, [], [])
    assert bank_commission_amount_available(result)
    assert result["total_fee_sar"] == 0
