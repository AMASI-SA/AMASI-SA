"""The dashboard display and profit reader must use the same saved TikTok facts."""
from __future__ import annotations

from copy import deepcopy
from datetime import date

import pytest

import dashboard_v2_routes as executive
from integrations_control_center import dashboard_ads_platform_spend_routes as display
from integrations_control_center.ads_platform_hourly import local_hour_start_utc
from integrations_control_center.ad_daily_close_proof import close_proof
from tests.test_dashboard_four_platform_spend_v1 import FakeDB


OWNER = "native-spend-owner"
DAY = "2026-11-14"
NEXT_DAY = "2026-11-15"
ACCOUNT = "direct-tiktok-account"


def account(account_id=ACCOUNT, **extra):
    return {
        "user_id": OWNER,
        "provider": "tiktok_ads",
        "ad_account_id": account_id,
        "connection_status": "connected",
        "connection_provenance": "api_connection",
        "currency": "SAR",
        **extra,
    }


def fact(amount, *, day=DAY, account_id=ACCOUNT, **extra):
    row = {
        "user_id": OWNER,
        "provider": "tiktok_ads",
        "ad_account_id": account_id,
        "date": day,
        "spend_native": amount,
        "spend_sar": amount,
        "currency_native": "SAR",
        "account_timezone": "Asia/Riyadh",
        "observed_at": day + "T12:00:00+03:00",
        "source_mode": "tiktok_marketing_reporting_v2",
        **extra,
    }
    if "source_close_proof" not in extra:
        row["source_close_proof"] = close_proof(
            account_id=row["ad_account_id"], business_date=row["date"],
            timezone=row["account_timezone"], currency=row["currency_native"],
            spend=row["spend_native"], provider_row_count=1,
            complete_response=True, explicit_spend_present=True, identity_proven=True,
            source_mode=row["source_mode"], observed_at=row["observed_at"],
        )
    return row


def database(*, facts=(), accounts=None, ledger_amount=1.25, extra=None):
    rows = {
        "mezan_integrations_v2": [{
            "user_id": OWNER, "provider": "tiktok_ads",
            "connection_status": "connected", "connection_provenance": "api_connection",
        }],
        "mezan_integration_accounts_v2": [account()] if accounts is None else accounts,
        "mezan_tiktok_performance_daily_v2": list(facts),
        "counterparties": [{
            "user_id": OWNER, "kind": "ad_account", "ad_provider": "tiktok", "id": "old-bridge",
        }],
        "ad_account_ledger": [{
            "user_id": OWNER, "counterparty_id": "old-bridge", "type": "spend",
            "date": day, "amount": ledger_amount,
        } for day in (DAY, NEXT_DAY)],
        "tiktok_ads_daily": [{
            "user_id": OWNER, "date": DAY, "updated_at": DAY + "T10:00:00+00:00",
        }],
        **(extra or {}),
    }
    return FakeDB(rows)


@pytest.fixture(autouse=True)
def saved_only_shared_providers(monkeypatch):
    async def saved_snapchat(*_args, **kwargs):
        start, end = kwargs["date_from"], kwargs["date_to"]
        dates = [start.isoformat()] if start == end else [start.isoformat(), end.isoformat()]
        return {
            "total_sar": 10.0 * len(dates), "known_total_sar": 10.0 * len(dates),
            "rows": [{"date": day, "spend_sar": 10.0} for day in dates],
            "daily_sar": {day: 10.0 for day in dates}, "hourly_sar": {},
            "bank_commissions": {"accounts": [], "total_fee_sar": 0.0,
                                 "coverage": {"complete": True}},
            "quality": {
                "status": "provisional", "amount_available": True, "amount_complete": False,
                "provisional": True, "connected": True,
            },
        }

    async def no_shadow(*_args, **_kwargs):
        return None

    async def no_provider_request(*_args, **_kwargs):
        raise AssertionError("Saved dashboard reads must never make a provider request")

    import httpx
    monkeypatch.setattr(httpx.AsyncClient, "request", no_provider_request)
    monkeypatch.setattr(executive, "load_unified_marketing_dashboard_spend", saved_snapchat)
    monkeypatch.setattr(display, "load_unified_marketing_dashboard_spend", saved_snapchat)
    monkeypatch.setattr(display, "load_dashboard_unified_shadow", no_shadow)


async def both(db, *, end=DAY):
    canonical = await executive.build_mezan_v2_ads(db, OWNER, from_date=DAY, to_date=end)
    shown = await display.build_dashboard_platform_spend(db, OWNER, date_from=DAY, date_to=end)
    return canonical, shown


@pytest.mark.asyncio
@pytest.mark.parametrize("native_amount", [245.25, 0.0])
async def test_connected_native_tiktok_overrides_stale_make_even_for_observed_zero(native_amount):
    db = database(facts=[fact(native_amount)])
    before = deepcopy({name: collection.rows for name, collection in db.collections.items()})

    canonical, shown = await both(db)

    assert canonical["breakdown"]["tiktok"] == native_amount
    assert shown["provider_totals_sar"]["tiktok"] == native_amount
    assert shown["total_sar"] == canonical["total"] == 10 + native_amount
    assert shown["providers"]["tiktok"]["hourly_source"] != "make_daily_total_marker"
    assert shown["providers"]["tiktok"]["hourly_available"] is False
    assert all(row["tiktok"] is None for row in shown["hourly_spend"])
    assert {name: db[name].rows for name in before} == before
    assert shown["provider_write_reached"] is False
    assert shown["accounting_write_reached"] is False


@pytest.mark.asyncio
async def test_native_tiktok_uses_canonical_owner_account_scope():
    db = database(
        accounts=[
            account(), account("disconnected", connection_status="disconnected"),
            account("manual", connection_provenance="manual"),
            account("foreign", user_id="different-owner"),
        ],
        facts=[
            fact(25.0), fact(400.0, account_id="disconnected"),
            fact(800.0, account_id="manual"), fact(1600.0, account_id="foreign"),
            fact(3200.0, user_id="different-owner"),
        ],
    )

    canonical, shown = await both(db)

    assert canonical["breakdown"]["tiktok"] == shown["provider_totals_sar"]["tiktok"] == 25.0
    assert canonical["total"] == shown["total_sar"] == 35.0


@pytest.mark.asyncio
async def test_native_tiktok_uses_account_fx_and_rounds_selected_range_once():
    db = database(
        accounts=[account(currency="USD")],
        facts=[fact(0.001, day=day, currency_native="USD", spend_sar=9.0) for day in (DAY, NEXT_DAY)],
        extra={"mezan_ad_account_cost_settings_v2": [{
            "user_id": OWNER, "provider": "tiktok_ads", "external_account_id": ACCOUNT,
            "native_currency": "USD", "exchange_rate_to_sar": 3.7544,
            "apply_bank_commission": False,
        }]},
    )

    canonical, shown = await both(db, end=NEXT_DAY)

    expected = round((0.001 + 0.001) * 3.7544, 2)
    assert canonical["breakdown"]["tiktok"] == shown["provider_totals_sar"]["tiktok"] == expected
    assert shown["total_sar"] == canonical["total"] == round(20 + expected, 2)


@pytest.mark.asyncio
async def test_native_tiktok_hourly_data_excludes_accounts_outside_direct_authority():
    hour = local_hour_start_utc(date.fromisoformat(DAY), 3, "Asia/Riyadh").isoformat(timespec="seconds")
    db = database(facts=[fact(25.0)], extra={"mezan_ads_platform_hourly_v2": [
        {"user_id": OWNER, "provider": "tiktok", "ad_account_id": ident,
         "hour_start_utc": hour, "spend_sar": amount}
        for ident, amount in ((ACCOUNT, 25.0), ("unconnected-account", 900.0))
    ]})

    _, shown = await both(db)

    assert shown["hourly_spend"][3]["tiktok"] == 25.0
    assert shown["providers"]["tiktok"]["hourly_source"] == "provider_native"


@pytest.mark.asyncio
async def test_make_only_historical_bridge_still_reads_its_saved_amount():
    db = database(accounts=[], facts=[fact(0.25)])

    shown = await display.build_dashboard_platform_spend(db, OWNER, date_from=DAY, date_to=DAY)

    assert shown["provider_totals_sar"]["tiktok"] == 1.25
    assert shown["providers"]["tiktok"]["hourly_source"] == "make_daily_total_marker"


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_facts,accounts,end,known", [
    ([], [account()], DAY, 0.0),
    ([fact(25.0)], [account(), account("second-native")], DAY, 25.0),
    ([fact(25.0)], [account()], NEXT_DAY, 25.0),
    ([fact(None, spend_sar=None)], [account()], DAY, 0.0),
    ([fact(True)], [account()], DAY, 0.0),
    ([fact("not-an-amount")], [account()], DAY, 0.0),
])
async def test_missing_or_unusable_native_account_day_stays_unknown_without_make(
    saved_facts, accounts, end, known,
):
    db = database(facts=saved_facts, accounts=accounts, ledger_amount=999.0)

    shown = await display.build_dashboard_platform_spend(db, OWNER, date_from=DAY, date_to=end)

    assert shown["provider_totals_sar"]["tiktok"] is None
    assert shown["total_sar"] is None
    assert shown["spend_quality"]["status"] == "incomplete"
    assert shown["spend_quality"]["amount_available"] is False
    assert shown["providers"]["tiktok"]["known_total_sar"] == known
    assert shown["known_total_sar"] == known + (10.0 if end == DAY else 20.0)
    assert shown["providers"]["tiktok"]["hourly_source"] != "make_daily_total_marker"


@pytest.mark.asyncio
async def test_all_connected_accounts_with_explicit_zero_are_complete():
    ids = ["native-a", "native-b", "native-c", "native-d"]
    db = database(accounts=[account(ident) for ident in ids],
                  facts=[fact(0.0, account_id=ident) for ident in ids])

    canonical, shown = await both(db)

    assert shown["provider_totals_sar"]["tiktok"] == canonical["breakdown"]["tiktok"] == 0.0
    assert shown["total_sar"] == canonical["total"] == 10.0
    assert shown["spend_quality"]["amount_available"] is True


@pytest.mark.asyncio
async def test_truncated_native_read_is_incomplete_without_bridge_fallback(monkeypatch):
    ids = ["native-a", "native-b", "native-c"]
    monkeypatch.setattr(display, "MAX_DAILY_ROWS", 2)
    db = database(accounts=[account(ident) for ident in ids],
                  facts=[fact(10.0, account_id=ident) for ident in ids])

    shown = await display.build_dashboard_platform_spend(db, OWNER, date_from=DAY, date_to=DAY)

    assert shown["total_sar"] is None
    assert shown["provider_totals_sar"]["tiktok"] is None
    assert shown["providers"]["tiktok"]["known_total_sar"] == 20.0
    assert shown["providers"]["tiktok"]["reason_codes"] == ["tiktok_saved_rows_truncated"]


@pytest.mark.asyncio
async def test_direct_tiktok_read_never_reads_make_collections(monkeypatch):
    db = database(facts=[fact(25.0)])

    def legacy_read_is_forbidden(*_args, **_kwargs):
        raise AssertionError("Connected native TikTok must not read the abandoned bridge")

    for name in ("counterparties", "ad_account_ledger", "tiktok_ads_daily"):
        monkeypatch.setattr(db[name], "find", legacy_read_is_forbidden)

    canonical, shown = await both(db)

    assert shown["total_sar"] == canonical["total"] == 35.0


@pytest.mark.asyncio
@pytest.mark.parametrize("facts", [
    [fact(25.0, source_close_proof=None)],
    [fact(25.0), fact(25.0)],
    [fact(0.0, source_close_proof={"complete": True, "complete_response": True,
        "explicit_spend_present": True, "account_id": ACCOUNT, "business_date": DAY})],
])
async def test_unverified_or_duplicate_tiktok_fact_never_becomes_complete_on_either_surface(facts):
    canonical, shown = await both(database(facts=facts))
    assert canonical["total"] is None
    assert shown["total_sar"] is None
    assert canonical["spend_quality"]["tiktok"]["coverage_complete"] is False
    assert shown["providers"]["tiktok"]["known_total_sar"] == 0.0
    assert canonical["breakdown"]["tiktok"] == 0.0


@pytest.mark.asyncio
async def test_multi_advertiser_missing_day_keeps_only_verified_subtotal_on_both_surfaces():
    db = database(accounts=[account(), account("second-native")],
                  facts=[fact(25.0), fact(10.0, account_id="second-native"),
                         fact(30.0, day=NEXT_DAY)])
    canonical, shown = await both(db, end=NEXT_DAY)
    assert canonical["total"] is shown["total_sar"] is None
    assert canonical["breakdown"]["tiktok"] == shown["providers"]["tiktok"]["known_total_sar"] == 65.0
    assert canonical["spend_quality"]["tiktok"]["missing_account_days"] == 1

@pytest.mark.asyncio
@pytest.mark.parametrize("saved_facts,known", [([], 0.0), ([fact(25.0)], 25.0)])
async def test_executive_metrics_do_not_present_incomplete_tiktok_subtotal_as_total(saved_facts, known):
    from dashboard_v2_ads_executive import (
        build_salla_ads_executive_breakdown,
        build_salla_ads_executive_breakdown_cooperative,
    )
    db = database(facts=saved_facts, accounts=[account(), account("second-native")])
    canonical, shown = await both(db)
    assert canonical["breakdown"]["tiktok"] == known
    assert canonical["total"] is shown["total_sar"] is None
    assert shown["provider_totals_sar"]["tiktok"] is None
    sync_result = build_salla_ads_executive_breakdown([], canonical)
    cooperative_result = await build_salla_ads_executive_breakdown_cooperative([], canonical)
    assert sync_result == cooperative_result
    result = sync_result
    provider = result["providers"]["tiktok"]
    assert provider["coverage_complete"] is False
    assert provider["amount_complete"] is False
    for key in ("spend_sar", "platform_reported_orders", "platform_cost_per_order_sar", "actual_roas"):
        assert provider[key] is None
    assert result["total"]["spend_sar"] is None
    assert result["total"]["actual_roas"] is None
    assert result["coverage"]["spend_amount_complete"] is False
    assert result["accounting_write_reached"] is False
    assert result["qoyod_write_reached"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0.0, 25.0])
async def test_executive_metrics_keep_verified_tiktok_amount_including_explicit_zero(amount):
    from dashboard_v2_ads_executive import (
        build_salla_ads_executive_breakdown,
        build_salla_ads_executive_breakdown_cooperative,
    )
    canonical, shown = await both(database(facts=[fact(amount)]))
    result = build_salla_ads_executive_breakdown([], canonical)
    assert result == await build_salla_ads_executive_breakdown_cooperative([], canonical)
    assert result["providers"]["tiktok"]["spend_sar"] == amount
    assert result["providers"]["tiktok"]["coverage_complete"] is True
    assert result["total"]["spend_sar"] == canonical["total"] == shown["total_sar"]


@pytest.mark.asyncio
async def test_incomplete_tiktok_keeps_verified_day_and_unknown_full_metrics():
    db = database(accounts=[account(), account("second-native")],
                  facts=[fact(25.0), fact(10.0, account_id="second-native"),
                         fact(30.0, day=NEXT_DAY)])
    canonical, shown = await both(db, end=NEXT_DAY)
    assert canonical["breakdown"]["tiktok"] == 65.0  # compatibility subtotal
    assert canonical["providers"]["tiktok"]["known_subtotal_sar"] == 65.0
    assert canonical["providers"]["tiktok"]["amount_complete"] is False
    assert canonical["providers"]["tiktok"]["amount_available"] is False
    for key in ("spend", "orders", "revenue", "roas", "cpa", "cpc"):
        assert canonical["providers"]["tiktok"][key] is None
    assert [row["tiktok"] for row in canonical["history"]] == [35.0, None]
    assert canonical["tiktok_daily_known_subtotals_sar"] == {DAY: 35.0, NEXT_DAY: 30.0}
    assert canonical["bank_commissions"]["coverage"]["complete"] is False
    assert canonical["total"] is shown["total_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("facts,subtotal,daily,complete", [
    ([], None, None, False),
    ([fact(0.0)], 0.0, 0.0, True),
    ([fact(0.0), fact(0.0)], None, None, False),
])
async def test_tiktok_zero_requires_verified_unambiguous_coverage(facts, subtotal, daily, complete):
    canonical, _ = await both(database(facts=facts))
    metrics = canonical["providers"]["tiktok"]
    assert metrics["known_subtotal_sar"] == subtotal
    assert metrics["spend"] == daily
    assert metrics["amount_complete"] is complete
    assert canonical["history"][0]["tiktok"] == daily
    assert canonical["tiktok_daily_known_subtotals_sar"][DAY] == subtotal


@pytest.mark.asyncio
async def test_standalone_tiktok_summary_preserves_partial_and_confirmed_zero(monkeypatch):
    monkeypatch.setattr(executive, "_today_riyadh", lambda: date.fromisoformat(NEXT_DAY))
    db = database(
        accounts=[account(), account("second-native")],
        facts=[fact(25.0), fact(0.0, day=NEXT_DAY),
               fact(0.0, day=NEXT_DAY, account_id="second-native")],
    )
    before = deepcopy({name: collection.rows for name, collection in db.collections.items()})
    summary = await executive.build_provider_summary(db, OWNER, "tiktok")
    assert summary["today"]["spend"] == 0.0
    assert summary["today"]["amount_complete"] is True
    assert summary["month"]["spend"] is None
    assert summary["last_30d"]["spend"] is None
    assert summary["month"]["known_subtotal_sar"] == 25.0
    history = {row["date"]: row for row in summary["history"]}
    assert history[DAY]["spend"] is None
    assert history[DAY]["known_subtotal_sar"] == 25.0
    assert history[NEXT_DAY]["spend"] == 0.0
    assert history["2026-11-13"]["known_subtotal_sar"] is None
    assert summary["source_only"] is True
    assert {name: db[name].rows for name in before} == before


@pytest.mark.asyncio
@pytest.mark.parametrize("facts,accounts", [
    ([fact(25.0), fact(25.0)], [account()]),
    ([fact(25.0, source_close_proof=None)], [account()]),
    ([], [account()]),
    ([], []),
])
async def test_standalone_tiktok_summary_missing_or_ambiguous_is_not_zero(
    monkeypatch, facts, accounts,
):
    monkeypatch.setattr(executive, "_today_riyadh", lambda: date.fromisoformat(DAY))
    summary = await executive.build_provider_summary(
        database(facts=facts, accounts=accounts), OWNER, "tiktok"
    )
    for period in ("today", "month", "last_30d"):
        assert summary[period]["spend"] is None
        assert summary[period]["known_subtotal_sar"] is None
        assert summary[period]["amount_complete"] is False
    assert summary["history"][-1]["spend"] is None


@pytest.mark.asyncio
async def test_standalone_tiktok_summary_includes_month_start_on_day_31(monkeypatch):
    monkeypatch.setattr(executive, "_today_riyadh", lambda: date(2026, 10, 31))
    facts = [fact(1.0, day=date(2026, 10, day).isoformat()) for day in range(1, 32)]
    summary = await executive.build_provider_summary(
        database(facts=facts), OWNER, "tiktok"
    )
    assert summary["month"]["spend"] == 31.0
    assert summary["month"]["amount_complete"] is True
    assert summary["last_30d"]["spend"] == 30.0
    assert summary["history"][0]["date"] == "2026-10-02"


@pytest.mark.asyncio
@pytest.mark.parametrize("meta_amount,expected_available", [(None, False), (0.0, True)])
async def test_combined_ad_cost_coverage_does_not_certify_missing_meta_amount(
    monkeypatch, meta_amount, expected_available,
):
    original = executive._provider_rows

    async def provider_rows(db, user_id, provider, *args, **kwargs):
        if provider == "meta":
            return [{"ad_account_id": "meta-test-account", "date": DAY,
                     "currency_native": "SAR", "spend_native": meta_amount,
                     "spend_sar": meta_amount}]
        return await original(db, user_id, provider, *args, **kwargs)

    monkeypatch.setattr(executive, "_provider_rows", provider_rows)
    canonical = await executive.build_mezan_v2_ads(
        database(facts=[fact(0.0)]), OWNER, from_date=DAY, to_date=DAY,
    )
    assert canonical["spend_quality"]["amount_available"] is expected_available
    assert canonical["spend_quality"]["meta_tiktok_cost_coverage"]["complete"] is expected_available
    assert canonical["bank_commissions"]["coverage"]["complete"] is expected_available
    assert canonical["total"] == (10.0 if expected_available else None)
    assert canonical["bank_commissions"]["total_fee_sar"] == (0.0 if expected_available else None)


@pytest.mark.asyncio
async def test_spend_availability_does_not_prove_snapchat_commission_coverage(monkeypatch):
    original = executive.load_unified_marketing_dashboard_spend

    async def without_fee_evidence(*args, **kwargs):
        result = await original(*args, **kwargs)
        result["bank_commissions"] = {"accounts": [], "total_fee_sar": 0.0}
        return result

    monkeypatch.setattr(executive, "load_unified_marketing_dashboard_spend", without_fee_evidence)
    canonical = await executive.build_mezan_v2_ads(
        database(facts=[fact(0.0)]), OWNER, from_date=DAY, to_date=DAY,
    )
    assert canonical["total"] == 10.0
    assert canonical["spend_quality"]["amount_available"] is True
    assert canonical["bank_commissions"]["coverage"]["snapchat_fee_available"] is False
    assert canonical["bank_commissions"]["coverage"]["complete"] is False
    assert canonical["bank_commissions"]["total_fee_sar"] is None


@pytest.mark.parametrize("value,expected", [
    (None, False), ({"total_fee_sar": 0}, False),
    ({"total_fee_sar": 0, "coverage": {"complete": False}}, False),
    ({"total_fee_sar": None, "coverage": {"complete": True}}, False),
    ({"total_fee_sar": True, "coverage": {"complete": True}}, False),
    ({"total_fee_sar": float("nan"), "coverage": {"complete": True}}, False),
    ({"total_fee_sar": float("inf"), "coverage": {"complete": True}}, False),
    ({"total_fee_sar": -1, "coverage": {"complete": True}}, False),
    ({"total_fee_sar": 0, "coverage": {"complete": True}}, True),
    ({"total_fee_sar": 2.5, "coverage": {"complete": True}}, True),
])
def test_bank_fee_amount_requires_explicit_valid_coverage(value, expected):
    from dashboard_v2_ad_costs import bank_commission_amount_available
    assert bank_commission_amount_available(value) is expected
