"""Review-only TikTok binding evidence regression tests."""
import pytest

from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows
from dashboard_tiktok_coverage import costed_tiktok_reporting_rows, verified_tiktok_reporting_rows
from integrations_control_center.ad_daily_close_proof import close_proof

DAY = "2026-11-15"


def account(identity="binding-a", external="a", provider="tiktok_ads"):
    return {"provider": provider, "external_account_id": external,
            "mezan_integration_account_id": identity, "currency": "USD"}


def setting(identity="binding-a", external="a", provider="tiktok_ads", rate=3.7544):
    return {**account(identity, external, provider), "native_currency": "USD",
            "exchange_rate_to_sar": rate, "apply_bank_commission": False,
            "bank_commission_pct": 0}


def fact(identity="binding-a", external="a", amount=2):
    return {"ad_account_id": external, "mezan_integration_account_id": identity,
            "date": DAY, "currency_native": "USD", "spend_native": amount,
            "spend_sar": amount * 3.7544, "account_timezone": "Asia/Riyadh",
            "source_mode": "tiktok_marketing_reporting_v2", "observed_at": DAY + "T12:00:00+03:00",
            "source_close_proof": close_proof(
                account_id=external, business_date=DAY, timezone="Asia/Riyadh", currency="USD",
                spend=amount, provider_row_count=1, complete_response=True,
                explicit_spend_present=True, identity_proven=True,
                source_mode="tiktok_marketing_reporting_v2", observed_at=DAY + "T12:00:00+03:00",
            )}


@pytest.mark.parametrize("accounts,settings,identity,issue", [
    ([account(), account("binding-other")], [setting()], "binding-a", "ambiguous_binding"),
    ([account(), account(external="other")], [setting()], "binding-a", "ambiguous_binding"),
    ([account(provider="meta_ads")], [setting()], "binding-a", "conflicting_binding"),
    ([account("binding-new")], [setting()], "binding-a", "conflicting_binding"),
    ([account()], [setting(), setting("binding-other", rate=4)], "binding-a", "ambiguous_binding"),
    ([account()], [setting(external="other")], "binding-a", "conflicting_binding"),
    ([account()], [setting(provider="meta_ads")], "binding-a", "conflicting_binding"),
    ([account(), account(external="other", provider="meta_ads")], [setting()], "", "ambiguous_binding"),
    ([account()], [setting("binding-old")], "binding-a", "conflicting_binding"),
])
def test_binding_ambiguity_is_not_a_valued_fact(accounts, settings, identity, issue):
    raw, verified = verified_tiktok_reporting_rows(["a"], DAY, DAY, [fact(identity)])
    result = apply_cost_settings_to_fact_rows({"tiktok": verified}, accounts, settings)
    row = result["platform_rows"]["tiktok"][0]
    assert raw["coverage_complete"]
    assert row["effective_cost_issue"] == issue
    assert row["effective_spend_sar"] is None
    assert result["coverage"]["tiktok_binding_unresolved_rows"] == 1
    assert result["accounts"] == []
    assert result["total_fee_sar"] is None
    coverage, rows = costed_tiktok_reporting_rows(["a"], DAY, DAY, raw, [row])
    assert not coverage["coverage_complete"]
    assert not rows


@pytest.mark.parametrize("identity", ["binding-a", ""])
def test_agreeing_binding_or_unambiguous_external_lookup(identity):
    result = apply_cost_settings_to_fact_rows(
        {"tiktok": [fact(identity)]}, [account()], [setting()]
    )
    assert result["coverage"]["complete"]
    assert result["coverage"]["tiktok_binding_unresolved_rows"] == 0
    assert result["platform_rows"]["tiktok"][0]["effective_spend_sar"] == 7.5088


def test_unrelated_provider_external_id_does_not_collide():
    result = apply_cost_settings_to_fact_rows(
        {"tiktok": [fact()]}, [account(), account("meta-binding", provider="meta_ads")],
        [setting(), setting("meta-binding", provider="meta_ads")]
    )
    assert result["coverage"]["complete"]


def test_other_verified_account_and_confirmed_zero_survive_conflict():
    facts = [fact(), fact("binding-b", "b", 0), fact("binding-c", "c", 2)]
    raw, verified = verified_tiktok_reporting_rows(["a", "b", "c"], DAY, DAY, facts)
    result = apply_cost_settings_to_fact_rows(
        {"tiktok": verified},
        [account(), account("duplicate-a"), account("binding-b", "b"), account("binding-c", "c")],
        [setting(), setting("binding-b", "b"), setting("binding-c", "c")]
    )
    coverage, rows = costed_tiktok_reporting_rows(
        ["a", "b", "c"], DAY, DAY, raw, result["platform_rows"]["tiktok"]
    )
    assert not coverage["coverage_complete"]
    assert {r["ad_account_id"]: r["effective_spend_sar"] for r in rows} == {"b": 0, "c": 7.5088}
