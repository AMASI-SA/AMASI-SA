"""Prospective commission-only policy, synthetic review acceptance."""
from ads_manager.account_cost_settings import (
    commission_history_on_save, commission_policy_for_day,
)
from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows


def setting(pct, enabled=True):
    return {
        "provider": "meta_ads", "external_account_id": "a",
        "native_currency": "SAR", "exchange_rate_to_sar": 1,
        "bank_commission_pct": pct, "apply_bank_commission": enabled,
    }


def save(previous, new, day):
    return {**new, **commission_history_on_save(previous, "meta_ads", new, day)}


def report(settings, *days):
    rows = [{"date": day, "ad_account_id": "a", "currency_native": "SAR",
             "spend_native": 100} for day in days]
    return apply_cost_settings_to_fact_rows({"meta": rows}, [], settings)


def test_first_addition_preserves_confirmed_zero_and_spanning_report():
    before = report([], "2026-11-28")
    current = save(None, setting(2), "2026-11-29")
    assert before["total_fee_sar"] == 0
    assert report([current], "2026-11-28")["total_fee_sar"] == 0
    assert report([current], "2026-11-29")["total_fee_sar"] == 2
    assert report([current], "2026-11-28", "2026-11-29")["total_fee_sar"] == 2


def test_change_resave_and_reopen_keep_old_days():
    original = setting(2)
    changed = save(original, setting(3), "2026-11-29")
    assert report([original], "2026-11-28")["total_fee_sar"] == 2
    assert report([changed], "2026-11-28")["total_fee_sar"] == 2
    assert report([changed], "2026-11-28", "2026-11-29")["total_fee_sar"] == 5
    again = save(changed, setting(3), "2026-11-30")
    assert again == changed
    assert report([again], "2026-11-28", "2026-11-29", "2026-11-30")["total_fee_sar"] == 8


def test_disable_and_same_day_replacement_preserve_prior_days():
    first = save(None, setting(2), "2026-11-28")
    second = save(first, setting(3), "2026-11-29")
    third = save(second, setting(0, False), "2026-11-29")
    assert len(third["bank_commission_revisions"]) == 2
    assert report([third], "2026-11-28", "2026-11-29")["total_fee_sar"] == 2


def test_commission_history_does_not_change_fx():
    original = {**setting(2), "native_currency": "USD", "exchange_rate_to_sar": 3.75}
    current = save(original, {**original, "bank_commission_pct": 3}, "2026-11-29")
    rows = [{"date": day, "ad_account_id": "a", "currency_native": "USD", "spend_native": 100}
            for day in ("2026-11-28", "2026-11-29")]
    result = apply_cost_settings_to_fact_rows({"meta": rows}, [], [current])
    assert result["total_effective_spend_sar"] == 750
    assert result["total_fee_sar"] == 18.75


def test_missing_date_with_history_is_unresolved_not_zero():
    current = save(None, setting(2), "2026-11-29")
    assert commission_policy_for_day(current, "meta_ads", None)["apply_bank_commission"] is None
    assert report([current], None)["total_fee_sar"] is None


def test_snapchat_spanning_rate_preserves_provider_default():
    old = {"provider": "snapchat_ads", "external_account_id": "snap",
           "native_currency": "SAR", "exchange_rate_to_sar": 1,
           "bank_commission_pct": 4, "apply_bank_commission": True}
    current = {**old, **commission_history_on_save(None, "snapchat_ads", old, "2026-11-29")}
    def run(*days):
        return apply_cost_settings_to_fact_rows(
            {"snapchat": [{"date": day, "ad_account_id": "snap",
                           "currency_native": "SAR", "spend_native": 100}
                          for day in days]}, [], [current])
    assert run("2026-11-28")["total_fee_sar"] == 2.30
    assert run("2026-11-29")["total_fee_sar"] == 4
    assert run("2026-11-28", "2026-11-29")["total_fee_sar"] == 6.30
