from dashboard_v2_ad_costs import (
    apply_cost_settings_to_fact_rows,
    bank_commission_payment_breakdown,
    merge_ad_bank_fees_into_dashboard,
    recognized_bank_commission_summary,
)
from copy import deepcopy
from datetime import date

from mongomock_motor import AsyncMongoMockClient
import pytest


def test_native_spend_uses_per_account_rate_and_bank_fee_once():
    rows = {
        "snapchat": [{
            "ad_account_id": "snap-usd",
            "spend_native": 1000,
            "spend_sar": 3750,
            "currency": "USD",
        }],
        "meta": [{
            "ad_account_id": "meta-sar",
            "spend_native": 500,
            "spend_sar": 500,
            "currency_native": "SAR",
        }],
        "tiktok": [],
    }
    accounts = [
        {
            "provider": "snapchat_ads",
            "external_account_id": "snap-usd",
            "mezan_integration_account_id": "m-snap",
            "display_name": "أماسي سناب",
            "currency": "USD",
        },
        {
            "provider": "meta_ads",
            "external_account_id": "meta-sar",
            "mezan_integration_account_id": "m-meta",
            "display_name": "أماسي ميتا",
            "currency": "SAR",
        },
    ]
    settings = [{
        "provider": "snapchat_ads",
        "external_account_id": "snap-usd",
        "mezan_integration_account_id": "m-snap",
        "native_currency": "USD",
        "exchange_rate_to_sar": 3.7544,
        "bank_commission_pct": 2.3,
        "apply_bank_commission": True,
    }]

    result = apply_cost_settings_to_fact_rows(rows, accounts, settings)

    snap = result["platform_rows"]["snapchat"][0]
    meta = result["platform_rows"]["meta"][0]
    assert snap["effective_spend_sar"] == 3754.4
    assert meta["effective_spend_sar"] == 500
    assert result["total_effective_spend_sar"] == 4254.4
    assert result["total_fee_sar"] == 86.35
    assert result["coverage"]["legacy_ads_currency_settings_read"] is False

    entry = bank_commission_payment_breakdown(result)
    assert entry["key"] == "ad_bank_commissions"
    assert entry["fee_amount"] == 86.35
    assert len(entry["sub_methods"]) == 2

    response = {
        "totals": {
            "total_payment_fees": 110,
            "net_profit": 1000,
            "net_sales": 1200,
        },
        "net_sales_config": {"deduct_payment_fees": True},
        "payment_breakdown": [{"key": "tamara", "name": "تمارا", "fee_amount": 110}],
    }
    merge_ad_bank_fees_into_dashboard(response, {"bank_commissions": result})
    assert response["totals"]["ad_bank_commission_fees"] == 86.35
    assert response["totals"]["total_payment_fees"] == 196.35
    assert response["totals"]["net_profit"] == 913.65
    assert response["totals"]["net_sales"] == 1113.65
    assert [row["key"] for row in response["payment_breakdown"]] == [
        "tamara",
        "ad_bank_commissions",
    ]


def test_snapchat_defaults_apply_before_account_is_explicitly_saved():
    result = apply_cost_settings_to_fact_rows(
        {
            "snapchat": [{
                "ad_account_id": "snap-default",
                "spend_native": 100,
                "currency": "USD",
            }],
            "meta": [],
            "tiktok": [],
        },
        [{
            "provider": "snapchat_ads",
            "external_account_id": "snap-default",
            "mezan_integration_account_id": "m-default",
            "display_name": "سناب افتراضي",
            "currency": "USD",
        }],
        [],
    )
    account = result["accounts"][0]
    assert account["configured"] is False
    assert account["exchange_rate_to_sar"] == 3.7544
    assert account["bank_commission_pct"] == 2.3
    assert account["spend_sar"] == 375.44
    assert account["bank_commission_fee_sar"] == 8.64


def test_known_account_fee_and_zero_do_not_certify_unknown_portfolio_fee():
    for known in (0, 2):
        result = apply_cost_settings_to_fact_rows(
            {"meta": [{"ad_account_id": key, "spend_native": 100, "currency_native": "SAR"}
                      for key in ("known", "unknown")]}, [], [
                {"provider": "meta_ads", "external_account_id": "known", "native_currency": "SAR",
                 "exchange_rate_to_sar": 1, "apply_bank_commission": True, "bank_commission_pct": known},
                {"provider": "meta_ads", "external_account_id": "unknown", "native_currency": "SAR",
                 "exchange_rate_to_sar": 1, "apply_bank_commission": True},
            ])
        original = deepcopy(result)
        recognized = recognized_bank_commission_summary(result)
        assert recognized["total_fee_sar"] == known
        assert [row["external_account_id"] for row in recognized["accounts"]] == ["known"]
        assert result == original
        assert result["total_fee_sar"] is None
        assert result["coverage"]["bank_commission_complete"] is False
        result["configuration_read_complete"] = False
        result["coverage"]["unresolved_rows"] = 1
        assert recognized_bank_commission_summary(result) is None


@pytest.mark.parametrize("fee,complete", [(None, True), (False, True), (float("nan"), True),
                                          (float("inf"), True), (10**400, True), (-1, True), (0, False), (2, None)])
def test_unknown_or_invalid_account_fee_never_becomes_recognized_zero(fee, complete):
    value = {"total_fee_sar": None, "coverage": {"complete": False}, "accounts": [{
        "bank_commission_fee_sar": fee, "bank_commission_complete": complete,
        "spend_sar": 100, "apply_bank_commission": True}]}
    assert recognized_bank_commission_summary(value) is None


def test_recognized_fee_and_subject_aggregates_must_remain_finite():
    for fee, subject in ((1e308, 100), (2, 1e308)):
        source = {"coverage": {"complete": True}, "accounts": [],
                  "total_fee_sar": fee, "fee_subject_spend_sar": subject}
        assert recognized_bank_commission_summary(source, source) is None


def test_incomplete_snapchat_portfolio_retains_only_proved_account_commission():
    from unified_marketing.readers.dashboard_portfolio import combine_dashboard_spend
    day = date(2026, 11, 24)
    known = {"total_sar": 100, "daily_sar": {day.isoformat(): 100},
             "quality": {"complete": True, "amount_available": True, "coverage_complete": True},
             "bank_commissions": {"accounts": [{"provider": "snapchat_ads", "external_account_id": "known",
                "bank_commission_complete": True, "bank_commission_fee_sar": 2,
                "spend_sar": 100, "apply_bank_commission": True}], "total_fee_sar": 2,
                "fee_subject_spend_sar": 100, "total_effective_spend_sar": 100, "coverage": {"complete": True}}}
    missing = {"total_sar": None, "quality": {"complete": False, "amount_available": False}}
    result = combine_dashboard_spend([known, missing], [], day, day, "Asia/Riyadh")
    assert result["total_sar"] is None
    assert result["daily_sar"][day.isoformat()] is None
    assert result["quality"]["amount_available"] is False
    assert result["quality"]["complete"] is False
    bank = result["bank_commissions"]
    assert bank["total_fee_sar"] is None
    assert bank["coverage"]["complete"] is False
    assert recognized_bank_commission_summary(bank)["total_fee_sar"] == 2
    known["bank_commissions"]["accounts"] = []
    assert combine_dashboard_spend([known, missing], [], day, day, "Asia/Riyadh")["bank_commissions"] is None


def _dated_incomplete_setting(provider, *, known_first=False, known_pct=2):
    known = {"apply_bank_commission": True, "bank_commission_pct": known_pct}
    unknown = {"apply_bank_commission": True, "bank_commission_pct": None}
    baseline, current = (known, unknown) if known_first else (unknown, known)
    return {"provider": provider + "_ads", "external_account_id": "dated-account",
        "native_currency": "SAR", "exchange_rate_to_sar": 1, **current,
        "bank_commission_baseline": baseline,
        "bank_commission_revisions": [{"effective_date": "2026-11-25", **current}]}


@pytest.mark.parametrize("provider", ["meta", "tiktok", "google", "snapchat"])
@pytest.mark.parametrize("known_first", [False, True])
def test_same_account_keeps_known_dated_fee_without_certifying_unknown_day(provider, known_first):
    rows = [{"ad_account_id": "dated-account", "date": day,
             "currency_native": "SAR", "spend_native": 100}
            for day in ("2026-11-24", "2026-11-25")]
    # Reversing the read order must not decide whether a proved bucket survives.
    if known_first:
        rows.reverse()
    result = apply_cost_settings_to_fact_rows({provider: rows}, [],
        [_dated_incomplete_setting(provider, known_first=known_first)])
    assert result["total_effective_spend_sar"] == 200
    assert result["total_fee_sar"] is None
    assert result["known_fee_sar"] == 2
    row = result["accounts"][0]
    assert row["bank_commission_fee_sar"] is None
    assert row["bank_commission_complete"] is False
    assert row["recognized_commission"] == {
        "fee_sar": 2, "fee_subject_spend_sar": 100, "spend_sar": 100}
    original = deepcopy(result)
    recognized = recognized_bank_commission_summary(result)
    assert recognized["total_fee_sar"] == 2
    assert recognized["fee_subject_spend_sar"] == 100
    assert result == original
    detail = bank_commission_payment_breakdown(recognized)
    assert detail["fee_amount"] == 2
    assert detail["sub_methods"][0]["fee_amount"] == 2
    assert detail["sub_methods"][0]["total_sales"] == 100
    assert detail["sub_methods"][0]["bank_commission_complete"] is False
    assert detail["sub_methods"][0]["recognized_partial"] is True
    result["configuration_read_complete"] = False
    assert recognized_bank_commission_summary(result) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("known_first", [False, True])
async def test_snapchat_same_account_carries_known_dated_fee_through_cost_and_bank_seams(known_first):
    from snapchat_v2.reconciliation import calculate_cost_components
    from unified_marketing.readers.snapchat_v2 import _dashboard_bank_commissions
    db = AsyncMongoMockClient().snap_dated_commission
    await db.mezan_ad_account_cost_settings_v2.insert_one({"user_id": "owner",
        **_dated_incomplete_setting("snapchat", known_first=known_first)})
    account = {"ad_account_id": "dated-account", "currency": "SAR", "timezone": "Asia/Riyadh"}
    cost = await calculate_cost_components(_ReadOnlyDatabase(db), user_id="owner", account=account,
        spend_native=200, daily_spend=[("2026-11-24", 100), ("2026-11-25", 100)])
    assert cost["commission_sar"] is None and cost["final_cost_sar"] is None
    assert cost["recognized_commission"] == {
        "fee_sar": 2, "fee_subject_spend_sar": 100, "spend_sar": 100}
    bank = _dashboard_bank_commissions(account, cost, spend_native=200)
    assert bank["total_fee_sar"] is None and bank["coverage"]["complete"] is False
    assert bank["accounts"][0]["bank_commission_fee_sar"] is None
    recognized = recognized_bank_commission_summary(bank)
    assert recognized["total_fee_sar"] == 2
    assert recognized["fee_subject_spend_sar"] == 100
    response = {"totals": {"total_payment_fees": 10, "net_profit": 780}}
    merge_ad_bank_fees_into_dashboard(response, {"bank_commissions": recognized})
    assert response["totals"]["total_payment_fees"] == 12
    assert response["totals"]["net_profit"] == 778
    assert response["payment_breakdown"][0]["sub_methods"][0]["fee_amount"] == 2


def test_same_account_known_zero_is_separate_from_unknown_positive_day():
    setting = _dated_incomplete_setting("meta", known_pct=0)
    rows = [{"ad_account_id": "dated-account", "date": day,
             "currency_native": "SAR", "spend_native": 100}
            for day in ("2026-11-24", "2026-11-25")]
    result = apply_cost_settings_to_fact_rows({"meta": rows}, [], [setting])
    assert result["total_fee_sar"] is None
    assert result["accounts"][0]["bank_commission_complete"] is False
    recognized = recognized_bank_commission_summary(result)
    assert recognized["total_fee_sar"] == 0
    assert recognized["fee_subject_spend_sar"] == 100
    assert recognized["accounts"][0]["recognized_commission"]["spend_sar"] == 100


def test_unknown_policy_on_verified_zero_spend_does_not_hide_complete_known_fee():
    rows = [{"ad_account_id": "dated-account", "date": day,
             "currency_native": "SAR", "spend_native": amount}
            for day, amount in (("2026-11-24", 0), ("2026-11-25", 100))]
    result = apply_cost_settings_to_fact_rows({"meta": rows}, [], [_dated_incomplete_setting("meta")])
    assert result["total_fee_sar"] == 2
    assert result["accounts"][0]["bank_commission_complete"] is True
    assert "recognized_commission" not in result["accounts"][0]


def test_recognized_dated_buckets_keep_per_rate_rounding():
    setting = _dated_incomplete_setting("meta", known_pct=.2)
    setting["bank_commission_revisions"].insert(0, {
        "effective_date": "2026-11-24", "apply_bank_commission": True, "bank_commission_pct": .1})
    rows = [{"ad_account_id": "dated-account", "date": day,
             "currency_native": "SAR", "spend_native": amount}
            for day, amount in (("2026-11-23", 100), ("2026-11-24", 3), ("2026-11-25", 1.5))]
    result = apply_cost_settings_to_fact_rows({"meta": rows}, [], [setting])
    assert result["total_fee_sar"] is None
    # Each dated rate bucket rounds to zero. Rounding the raw combined .006
    # would incorrectly recognize .01 instead.
    assert result["known_fee_sar"] == 0
    assert recognized_bank_commission_summary(result)["total_fee_sar"] == 0
    assert result["accounts"][0]["recognized_commission"]["fee_subject_spend_sar"] == 4.5


@pytest.mark.parametrize("change", [
    {"fee_sar": True}, {"fee_sar": float("inf")}, {"fee_sar": -1},
    {"fee_subject_spend_sar": None}, {"fee_subject_spend_sar": 101},
    {"spend_sar": float("nan")}, {"spend_sar": 201}, {"fee_subject_spend_sar": 0},
])
def test_invalid_recognized_day_subset_does_not_manufacture_known_fee(change):
    row = {"spend_sar": 200, "bank_commission_fee_sar": None, "bank_commission_complete": False,
           "recognized_commission": {"fee_sar": 2, "fee_subject_spend_sar": 100, "spend_sar": 100, **change}}
    assert recognized_bank_commission_summary({"accounts": [row], "coverage": {"complete": False}}) is None


class _ReadOnlyCollection:
    def __init__(self, collection):
        self.collection = collection

    def __getattr__(self, name):
        if name not in {"find", "find_one", "count_documents", "distinct", "aggregate"}:
            raise AssertionError("The dashboard must not mutate the synthetic database")
        return getattr(self.collection, name)


class _ReadOnlyDatabase:
    def __init__(self, database):
        self.database = database

    def __getitem__(self, name):
        return _ReadOnlyCollection(self.database[name])

    def __getattr__(self, name):
        return self[name]


async def _known_google_and_other_policy(unknown_provider, other_pct, *, missing_snapchat=False,
                                        order_method="mada", dated_google=False, known_first=False):
    """Exercise real source selection, valuation, legacy fees and final reducer."""
    import dashboard_v2_routes as dashboard
    import legacy_dashboard_reader
    from integrations_control_center.ad_daily_close_proof import close_proof
    owner, day, observed = "known-bank-owner", "2026-11-24", "2026-11-25T12:00:00+00:00"
    db = AsyncMongoMockClient().known_bank_regression
    await db.unified_orders.insert_one({"user_id": owner, "order_number": "1", "order_date": day,
        "order_status": "completed", "payment_method": order_method, "currency": "SAR", "total_amount": 1000,
        "shipping_company": "carrier", "shipping_cost": 0,
        "products": [{"product_id": "product-one", "quantity": 1, "total": 1000}]})
    await db.settings.insert_one({"user_id": owner,
        "payment_fee_defaults_version": "salla-tamara-tabby-emkan-statements-2026-08-v4",
        "payment_methods": [{"name": "mada", "commission_percent": 0, "fixed_fee": 10, "vat_percent": 0}],
        "shipping_companies": [{"name": "carrier", "cost_per_order": 10, "vat_percent": 0}]})
    await db.mezan_products_v2.insert_one({"user_id": owner, "id": "catalog-one", "salla_product_id": "product-one"})
    await db.mezan_product_cost_profiles_v2.insert_one({"user_id": owner, "id": "profile-one",
        "salla_product_id": "product-one", "base_cost": 100})
    await db.mezan_integrations_v2.insert_one({"user_id": owner, "provider": "google_ads",
        "connection_status": "connected", "connection_provenance": "api_connection"})
    if missing_snapchat:
        await db.mezan_integrations_v2.insert_one({"user_id": owner, "provider": "snapchat_ads",
            "connection_status": "connected", "connection_provenance": "api_connection"})
    for provider, external, internal, spend in (("google_ads", "1234567890", "google-internal", 100),
                                               (unknown_provider + "_ads", "other-one", "other-internal", 50)):
        await db.mezan_integration_accounts_v2.insert_one({"user_id": owner, "provider": provider,
            "ad_account_id": external, "external_account_id": external, "mezan_integration_account_id": internal,
            "connection_status": "connected", "connection_provenance": "api_connection", "mezan_selected": True,
            "currency": "SAR", "timezone": "Asia/Riyadh"})
        setting = {"user_id": owner, "provider": provider, "external_account_id": external,
            "mezan_integration_account_id": internal, "native_currency": "SAR", "exchange_rate_to_sar": 1,
            "apply_bank_commission": True}
        if provider == "google_ads":
            setting["bank_commission_pct"] = 2
            if dated_google:
                setting = {**setting, **_dated_incomplete_setting("google", known_first=known_first),
                           "external_account_id": external}
        elif other_pct is not None:
            setting["bank_commission_pct"] = other_pct
        await db.mezan_ad_account_cost_settings_v2.insert_one(setting)
        source_mode = {"google_ads": "google_ads_reporting_v1", "meta_ads": "meta_marketing_reporting_v2",
                       "tiktok_ads": "tiktok_marketing_reporting_v2"}[provider]
        fact = {"user_id": owner, "provider": provider, "ad_account_id": external, "date": day,
            "currency_native": "SAR", "spend_native": spend, "spend_sar": spend,
            "fx_rate_to_sar": 1, "account_timezone": "Asia/Riyadh", "source_mode": source_mode,
            "observed_at": observed, "source_close_proof": close_proof(account_id=external, business_date=day,
                timezone="Asia/Riyadh", currency="SAR", spend=spend, provider_row_count=1,
                complete_response=True, explicit_spend_present=True, identity_proven=True,
                source_mode=source_mode, observed_at=observed)}
        collection = "mezan_google_ads_performance_daily_v2" if provider == "google_ads" else f"mezan_{unknown_provider}_performance_daily_v2"
        await db[collection].insert_one(fact)
        if dated_google:
            later_day = "2026-11-25"
            later_observed = "2026-11-26T12:00:00+00:00"
            later = {key: value for key, value in fact.items() if key != "_id"}
            later.update(date=later_day, observed_at=later_observed,
                source_close_proof=close_proof(account_id=external, business_date=later_day,
                    timezone="Asia/Riyadh", currency="SAR", spend=spend, provider_row_count=1,
                    complete_response=True, explicit_spend_present=True, identity_proven=True,
                    source_mode=source_mode, observed_at=later_observed))
            await db[collection].insert_one(later)
    read_db = _ReadOnlyDatabase(db)
    async def legacy(**options):
        assert options["persist_settings"] is False and options["allow_self_heal"] is False
        return await legacy_dashboard_reader.dashboard(database=read_db, owner_id=owner, **options)
    return await dashboard._compute_dashboard_v2(read_db, legacy, user={"id": owner, "role": "owner"},
        from_date=day, to_date="2026-11-25" if dated_google else day,
        include_month_kpis=False, include_product_rows=False,
        include_account_results=False, persist_settings=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown_provider", ["meta", "tiktok"])
@pytest.mark.parametrize("other_pct", [None, 0, 3])
async def test_known_google_fee_is_deducted_once_despite_other_unknown_policy(unknown_provider, other_pct):
    result = await _known_google_and_other_policy(unknown_provider, other_pct)
    totals, bank = result["totals"], result["ads_v2"]["bank_commissions"]
    known_fee = 2 + (1.5 if other_pct == 3 else 0)
    assert totals["total_sales"] == 1000
    assert totals["total_product_cost"] == 100
    assert totals["total_shipping_cost"] == 10
    assert totals["operating_expenses_total"] == 0
    assert totals["total_ads_cost"] == 150
    assert totals["ads_spend_amount_available"] is True
    assert totals["payment_fees_complete"] is True
    assert totals["total_payment_fees"] == 10 + known_fee
    assert totals["net_profit"] == 730 - known_fee
    assert result["payment_fee_authority"]["known_payment_fees_sar"] == 10
    if other_pct is None:
        assert totals["ad_bank_commission_fees"] is None
        assert bank["total_fee_sar"] is None
        assert bank["coverage"]["complete"] is False
        assert bank["recognized_commissions"]["total_fee_sar"] == 2
    else:
        assert totals["ad_bank_commission_fees"] == known_fee
        assert bank["coverage"]["complete"] is True
        assert "recognized_commissions" not in bank
    groups = [row for row in result["payment_breakdown"] if row["key"] == "ad_bank_commissions"]
    assert len(groups) == 1
    assert groups[0]["fee_amount"] == known_fee
    assert sum(row["fee_amount"] for row in groups[0]["sub_methods"]) == known_fee


@pytest.mark.asyncio
async def test_unknown_ad_spend_keeps_known_order_and_account_fees_but_profit_unknown():
    result = await _known_google_and_other_policy("meta", None, missing_snapchat=True)
    totals, bank = result["totals"], result["ads_v2"]["bank_commissions"]
    assert totals["total_ads_cost"] is None and totals["net_profit"] is None
    assert totals["ads_spend_amount_available"] is False
    assert totals["payment_fees_complete"] is True
    assert totals["total_payment_fees"] == 12
    assert totals["ad_bank_commission_fees"] is None
    assert bank["total_fee_sar"] is None and bank["coverage"]["complete"] is False
    assert bank["recognized_commissions"]["total_fee_sar"] == 2


@pytest.mark.asyncio
async def test_unknown_order_fee_remains_pending_after_known_account_fee_merge():
    result = await _known_google_and_other_policy("meta", None, order_method="unconfigured-payment-method")
    totals = result["totals"]
    assert totals["total_ads_cost"] == 150
    assert totals["payment_fees_complete"] is False
    assert totals["total_payment_fees"] is None and totals["net_profit"] is None
    assert result["ads_v2"]["bank_commissions"]["recognized_commissions"]["total_fee_sar"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("known_first", [False, True])
@pytest.mark.parametrize("missing_snapchat", [False, True])
async def test_dated_account_known_fee_reaches_final_dashboard_once(known_first, missing_snapchat):
    result = await _known_google_and_other_policy("meta", None, dated_google=True,
        known_first=known_first, missing_snapchat=missing_snapchat)
    totals, bank = result["totals"], result["ads_v2"]["bank_commissions"]
    assert totals["total_payment_fees"] == 12
    assert totals["net_profit"] == (None if missing_snapchat else 578)
    assert totals["total_ads_cost"] == (None if missing_snapchat else 300)
    assert totals["ad_bank_commission_fees"] is None
    assert bank["total_fee_sar"] is None and bank["coverage"]["complete"] is False
    recognized = bank["recognized_commissions"]
    assert recognized["total_fee_sar"] == 2
    assert recognized["fee_subject_spend_sar"] == 100
    assert len(recognized["accounts"]) == 1
    assert recognized["accounts"][0]["bank_commission_fee_sar"] is None
    groups = [row for row in result["payment_breakdown"] if row["key"] == "ad_bank_commissions"]
    assert len(groups) == 1 and len(groups[0]["sub_methods"]) == 1
    detail = groups[0]["sub_methods"][0]
    assert detail["fee_amount"] == 2 and detail["total_sales"] == 100
    assert detail["commission_percent"] == 2 and detail["apply_bank_commission"] is True
    assert detail["recognized_partial"] is True
    assert "الجزء المثبت" in detail["display"]
