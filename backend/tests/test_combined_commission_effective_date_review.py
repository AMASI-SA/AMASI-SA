"""Prospective commission-only policy, synthetic review acceptance."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import ads_manager.account_cost_settings as cost_settings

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


@pytest.mark.asyncio
async def test_persist_and_reload_commission_revisions_on_riyadh_day(monkeypatch):
    account = {
        "user_id": "owner", "mezan_integration_account_id": "identity",
        "provider": "meta_ads", "external_account_id": "a", "currency": "SAR",
        "connection_provenance": "api_connection",
    }
    saved = {}
    accounts = SimpleNamespace(find_one=AsyncMock(return_value=account))

    async def find_one(query, projection):
        assert query == {"user_id": "owner", "mezan_integration_account_id": "identity"}
        return deepcopy(saved) if saved else None

    async def update_one(query, update, *, upsert):
        assert query["user_id"] == "owner"
        assert query["mezan_integration_account_id"] == "identity"
        if saved:
            assert query["updated_at"] == saved["updated_at"]
            assert not upsert
        else:
            assert query["updated_at"] == {"$exists": False}
            assert upsert
            saved.update(deepcopy(update["$setOnInsert"]))
        saved.update(deepcopy(update["$set"]))
        return SimpleNamespace(matched_count=1)

    collection = SimpleNamespace(find_one=find_one, update_one=update_one)
    db = {cost_settings.ACCOUNT_COLLECTION: accounts, cost_settings.COLLECTION: collection}
    monkeypatch.setattr(cost_settings, "ensure_account_cost_settings_indexes", AsyncMock())
    times = iter([
        "2026-11-28T20:59:00+00:00",  # still Nov 28 Riyadh
        "2026-11-28T21:00:00+00:00",  # Nov 29 Riyadh
        "2026-11-29T21:00:00+00:00",  # Nov 30 Riyadh
        "2026-11-30T21:00:00+00:00",  # unchanged resave Dec 1 Riyadh
    ])
    monkeypatch.setattr(cost_settings, "_now", lambda: next(times))

    async def persist(pct):
        await cost_settings.save_account_cost_settings(
            db, "owner", "identity",
            cost_settings.AccountCostSettingsInput(
                native_currency="SAR", exchange_rate_to_sar=1,
                bank_commission_pct=pct, apply_bank_commission=pct > 0,
            ),
        )
        return deepcopy(saved)

    initial = await persist(0)
    assert report([initial], "2026-11-28")["total_fee_sar"] == 0
    first = await persist(2)
    assert report([first], "2026-11-28", "2026-11-29")["total_fee_sar"] == 2
    changed = await persist(3)
    reloaded = await persist(3)
    assert reloaded["bank_commission_revisions"] == changed["bank_commission_revisions"]
    assert [r["effective_date"] for r in reloaded["bank_commission_revisions"]] == [
        "2026-11-29", "2026-11-30",
    ]
    assert [report([reloaded], day)["total_fee_sar"]
            for day in ("2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01")] == [0, 2, 3, 3]
    assert report([reloaded], "2026-11-28", "2026-11-29", "2026-11-30")["total_fee_sar"] == 5


def _tiktok_setting(account_id, currency, rate, pct):
    return {
        "provider": "tiktok_ads", "external_account_id": account_id,
        "mezan_integration_account_id": "binding-" + account_id,
        "native_currency": currency, "exchange_rate_to_sar": rate,
        "bank_commission_pct": pct, "apply_bank_commission": pct > 0,
    }


def _tiktok_save(previous, new, day):
    return {**new, **commission_history_on_save(previous, "tiktok_ads", new, day)}


def _tiktok_fact(account_id, currency, day, amount=100):
    from integrations_control_center.ad_daily_close_proof import close_proof

    observed_at = (day or "2026-12-01") + "T12:00:00+03:00"
    return {
        "ad_account_id": account_id, "mezan_integration_account_id": "binding-" + account_id,
        "date": day, "currency_native": currency, "spend_native": amount,
        "account_timezone": "Asia/Riyadh",
        "source_mode": "tiktok_marketing_reporting_v2", "observed_at": observed_at,
        "source_close_proof": close_proof(
            account_id=account_id, business_date=day, timezone="Asia/Riyadh", currency=currency,
            spend=amount, provider_row_count=1, complete_response=True,
            explicit_spend_present=True, identity_proven=True,
            source_mode="tiktok_marketing_reporting_v2", observed_at=observed_at,
        ),
    }


def _tiktok_accounts():
    return [
        {**_tiktok_setting("sar", "SAR", 1, 0), "currency": "SAR"},
        {**_tiktok_setting("usd", "USD", 3.75, 0), "currency": "USD"},
    ]


def test_tiktok_multi_account_commission_history_spanning_resave_reopen():
    days = ("2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01")
    sar_first = _tiktok_save(None, _tiktok_setting("sar", "SAR", 1, 2), days[1])
    sar_changed = _tiktok_save(sar_first, _tiktok_setting("sar", "SAR", 1, 3), days[2])
    usd_old = _tiktok_setting("usd", "USD", 3.75, 1)
    usd_changed = _tiktok_save(usd_old, _tiktok_setting("usd", "USD", 3.75, 2), days[2])
    sar_saved = _tiktok_save(sar_changed, _tiktok_setting("sar", "SAR", 1, 3), days[3])
    usd_saved = _tiktok_save(usd_changed, _tiktok_setting("usd", "USD", 3.75, 2), days[3])
    assert sar_saved == sar_changed
    assert usd_saved == usd_changed

    def run(selected_days, settings):
        rows = [_tiktok_fact(account_id, currency, day)
                for day in selected_days
                for account_id, currency in (("sar", "SAR"), ("usd", "USD"))]
        snapshot = deepcopy(rows)
        result = apply_cost_settings_to_fact_rows({"tiktok": rows}, _tiktok_accounts(), settings)
        assert rows == snapshot
        assert result["coverage"]["bank_commission_complete"]
        assert not result["coverage"]["accounting_write_reached"]
        return result

    assert run(days[:1], [usd_old])["total_fee_sar"] == 3.75
    assert run(days[:1], [sar_saved, usd_saved])["total_fee_sar"] == 3.75
    assert [run([day], [sar_saved, usd_saved])["total_fee_sar"] for day in days] == [
        3.75, 5.75, 10.5, 10.5,
    ]
    total = run(days, [sar_saved, usd_saved])
    by_account = {row["external_account_id"]: row for row in total["accounts"]}
    assert by_account["sar"]["bank_commission_fee_sar"] == 8
    assert by_account["usd"]["bank_commission_fee_sar"] == 22.5
    assert total["total_fee_sar"] == 30.5
    assert total["total_effective_spend_sar"] == 1900
    assert run(days, [sar_changed, usd_changed])["total_fee_sar"] == total["total_fee_sar"]


@pytest.mark.parametrize("issue", ["missing_day", "ambiguous_binding"])
def test_tiktok_dated_commission_incomplete_evidence_never_certifies_zero(issue):
    day = "2026-11-29"
    sar = _tiktok_save(None, _tiktok_setting("sar", "SAR", 1, 2), day)
    usd = _tiktok_save(None, _tiktok_setting("usd", "USD", 3.75, 2), day)
    settings = [sar, usd]
    rows = [_tiktok_fact("sar", "SAR", None if issue == "missing_day" else day),
            _tiktok_fact("usd", "USD", day)]
    if issue == "ambiguous_binding":
        settings.append({**sar, "mezan_integration_account_id": "other-sar-binding"})
    result = apply_cost_settings_to_fact_rows({"tiktok": rows}, _tiktok_accounts(), settings)
    assert result["total_fee_sar"] is None
    assert not result["coverage"]["bank_commission_complete"]
    assert result["known_fee_sar"] == 7.5
    assert not result["coverage"]["accounting_write_reached"]
