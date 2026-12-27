from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest

from mezan_mcp.ads_decision_marketing import (
    SNAP_ATTRIBUTION_KEY, budget_monitor, campaign_profitability, spend_for_period,
)

NOW = datetime(2026, 12, 26, 3, 30, tzinfo=timezone.utc)
START = datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
PERIOD = {"start": START, "end": START + timedelta(days=1), "now": NOW,
          "from_date": "2026-12-26", "to_date": "2026-12-26"}
SCOPES = frozenset({"mezan:finance:read"})


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *args):
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    async def to_list(self, length):
        return deepcopy(self.rows[:length])


class Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def find(self, query, projection):
        assert query.get("user_id") == "owner"
        assert projection.get("_id") == 0
        self.db.reads.append((self.name, query, projection))
        def matches(row):
            for key, expected in query.items():
                value = row.get(key)
                if isinstance(expected, dict):
                    for operator, operand in expected.items():
                        if operator == "$in" and value not in operand:
                            return False
                        if operator == "$gte" and (value is None or value < operand):
                            return False
                        if operator == "$lte" and (value is None or value > operand):
                            return False
                        if operator == "$lt" and (value is None or value >= operand):
                            return False
                elif value != expected:
                    return False
            return True
        return Cursor([row for row in self.db.rows.get(self.name, []) if matches(row)])


class DB:
    def __init__(self, **rows):
        self.rows = {name: [{"user_id": "owner", **row} for row in values]
                     for name, values in rows.items()}
        self.reads = []

    def __getitem__(self, name):
        return Collection(self, name)


def account(provider="meta_ads", key="a", currency="SAR"):
    return {"user_id": "owner", "provider": provider, "external_account_id": key,
            "ad_account_id": key, "mezan_integration_account_id": "native-" + key,
            "connection_provenance": "api_connection", "connection_status": "connected",
            "currency": currency, "timezone": "Asia/Riyadh"}


def hours(key="a", platform="meta", value=100, currency="SAR"):
    return [{"user_id": "owner", "provider": platform, "ad_account_id": key,
             "hour_start_utc": (START + timedelta(hours=i)).isoformat(timespec="seconds"),
             "account_timezone": "Asia/Riyadh", "currency_native": currency,
             "spend_native": value, "observed_at": NOW.isoformat(),
             "coverage": {"version": 1, "status": "complete", "complete_response": True,
                 "explicit_spend_present": True, "provider_row_count": 1,
                 "provider": platform, "ad_account_id": key,
                 "hour_start_utc": (START + timedelta(hours=i)).isoformat(timespec="seconds"),
                 "account_timezone": "Asia/Riyadh", "currency_native": currency,
                 "observed_at": NOW.isoformat()}}
            for i in range(7)]


@pytest.mark.asyncio
async def test_budget_riyadh_hourly_total_and_forecast():
    db = DB(mezan_integration_accounts_v2=[account()], mezan_ads_platform_hourly_v2=hours(value=2100))
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["day"] == "2026-12-26"
    assert result["day_start_utc"] == START.isoformat()
    assert result["daily_cap_sar"] == 15000
    assert result["total_spend_sar"] == 14700
    assert "approaching_daily_cap" in result["alerts"]
    assert result["forecast_end_of_day_sar"] > 15000
    assert "forecast_exceeds_daily_cap" in result["alerts"]


@pytest.mark.asyncio
async def test_missing_account_spend_never_becomes_zero():
    db = DB(mezan_integration_accounts_v2=[account(), account("google_ads", "b")],
            mezan_ads_platform_hourly_v2=hours())
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] is None
    assert result["known_subtotal_sar"] == 700
    assert result["forecast_end_of_day_sar"] is None
    google = next(row for row in result["platforms"] if row["platform"] == "google")
    assert google["spend_sar"] is None
    assert google["complete"] is False


@pytest.mark.asyncio
async def test_missing_fx_does_not_use_fixed_usd_peg():
    rows = hours(currency="USD")
    db = DB(mezan_integration_accounts_v2=[account(currency="USD")],
            mezan_ads_platform_hourly_v2=rows)
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] is None
    assert result["known_subtotal_sar"] is None
    assert "fx_missing_or_currency_mismatch" in result["platforms"][2]["accounts"][0]["gaps"]


@pytest.mark.asyncio
async def test_native_account_fx_is_applied_to_actual_hourly_native_amount():
    db = DB(mezan_integration_accounts_v2=[account(currency="USD")],
            mezan_ad_account_cost_settings_v2=[{"mezan_integration_account_id": "native-a",
                "native_currency": "USD", "exchange_rate_to_sar": 3.8, "updated_at": NOW.isoformat()}],
            mezan_ads_platform_hourly_v2=[{**row, "spend_sar": 1}
                                        for row in hours(value=100, currency="USD")])
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] == 2660


@pytest.mark.asyncio
async def test_duplicate_hour_and_missing_hour_are_incomplete():
    rows = hours()[:-1]
    db = DB(mezan_integration_accounts_v2=[account()],
            mezan_ads_platform_hourly_v2=rows + [rows[0]])
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] is None
    assert result["complete"] is False
    assert result["forecast_end_of_day_sar"] is None


@pytest.mark.asyncio
async def test_scope_missing_avoids_hourly_reads():
    db = DB(mezan_integration_accounts_v2=[account()])
    result = await budget_monitor(db, "owner", PERIOD)
    assert result["complete"] is False
    assert not any(name.endswith("hourly_v2") for name, *_ in db.reads)


def ledger(key, platform="meta", campaign="c"):
    return {"order_key": key, "order_created_at": START.isoformat(),
            "attribution": {"quality": "confirmed", "decision_safe": True,
                "provider": platform, "account_id": "a", "campaign_id": campaign}}


def order(key, confirmed=True):
    return {"order_key": key, "order_number": "never-emit-" + key,
            "confirmed": confirmed, "status_category": "confirmed" if confirmed else "pending",
            "revenue_sar": 200, "revenue_ex_vat_sar": 200, "product_cost_sar": 60, "execution_cost_sar": 40,
            "profit_before_ads_sar": 100, "complete": True,
            "products": [{"product_id": "p", "sku": "AMS11509", "variant_id": "size-1", "quantity": 2}]}


@pytest.mark.asyncio
async def test_campaign_pending_orders_excluded_and_ad_spend_once():
    db = DB(mezan_integration_accounts_v2=[account()],
            mezan_attribution_order_ledger_v1=[ledger("one"), ledger("pending")],
            mezan_meta_campaign_performance_daily_v2=[{"ad_account_id": "a", "campaign_id": "c",
                "date": "2026-12-26", "currency_native": "SAR", "spend_native": 30,
                "purchases": 4, "purchase_value_native": 1000, "clicks": 20,
                "observed_at": NOW.isoformat()}])
    result = await campaign_profitability(db, "owner", PERIOD,
                                         [order("one"), order("pending", False)], scopes=SCOPES)
    row = result["items"][0]
    assert row["salla"]["confirmed_orders"] == 1
    assert row["salla"]["pending_orders"] == 1
    assert row["salla"]["revenue_sar"] == 200
    assert row["profit_before_advertising_sar"] == 100
    assert row["profit_after_advertising_sar"] == 70
    assert row["platform_attribution"]["purchases"] == 4
    assert row["salla"]["confirmed_orders"] != row["platform_attribution"]["purchases"]
    assert row["purchased_products"][0]["quantity"] == 2
    assert "never-emit" not in str(result)


@pytest.mark.asyncio
async def test_duplicate_order_claimed_by_two_platforms_is_excluded_from_both():
    db = DB(mezan_integration_accounts_v2=[account(), account("tiktok_ads")],
            mezan_attribution_order_ledger_v1=[ledger("one"), ledger("one", "tiktok")])
    result = await campaign_profitability(db, "owner", PERIOD, [order("one")], scopes=SCOPES)
    assert result["attribution_coverage"]["ambiguous_orders"] == 1
    assert all(row["salla"]["confirmed_orders"] == 0 for row in result["items"])


@pytest.mark.asyncio
async def test_campaign_unknown_cost_has_no_complete_profit():
    db = DB(mezan_integration_accounts_v2=[account()], mezan_attribution_order_ledger_v1=[ledger("one")])
    result = await campaign_profitability(db, "owner", PERIOD,
        [{**order("one"), "complete": False, "profit_before_ads_sar": None}], scopes=SCOPES)
    row = result["items"][0]
    assert row["profit_before_advertising_sar"] is None
    assert row["profit_after_advertising_sar"] is None
    assert row["eligible_to_scale"] is False


@pytest.mark.asyncio
async def test_daily_campaign_facts_do_not_cross_account_timezone_boundary():
    db = DB(mezan_integration_accounts_v2=[{**account(), "timezone": "America/Los_Angeles"}],
            mezan_attribution_order_ledger_v1=[ledger("one")],
            mezan_meta_campaign_performance_daily_v2=[{"ad_account_id": "a", "campaign_id": "c",
                "date": "2026-12-26", "currency_native": "SAR", "spend_native": 30}])
    result = await campaign_profitability(db, "owner", PERIOD, [order("one")], scopes=SCOPES)
    assert result["items"][0]["spend_sar"] is None
    assert "account_day_does_not_match_riyadh_period" in result["items"][0]["gaps"]


@pytest.mark.asyncio
async def test_saved_period_spend_uses_exact_hours_and_account_fx():
    end = START + timedelta(hours=7)
    period = {**PERIOD, "end": end, "now": end + timedelta(days=1)}
    db = DB(mezan_integration_accounts_v2=[account()], mezan_ads_platform_hourly_v2=hours())
    result = await spend_for_period(db, "owner", period, scopes=SCOPES)
    assert result["total_spend_sar"] == 700
    assert result["complete"] is True
    assert all(name not in {"mezan_meta_performance_daily_v2", "daily_costs"}
               for name, *_ in db.reads)


@pytest.mark.asyncio
async def test_partial_period_boundary_is_not_allocated_by_guess():
    period = {**PERIOD, "start": START + timedelta(minutes=30),
              "end": START + timedelta(hours=6), "now": NOW}
    db = DB(mezan_integration_accounts_v2=[account()], mezan_ads_platform_hourly_v2=hours())
    result = await spend_for_period(db, "owner", period, scopes=SCOPES)
    assert result["total_spend_sar"] is None
    assert result["known_subtotal_sar"] == 500
    assert "partial_hour_boundary" in result["accounts"][0]["gaps"]


@pytest.mark.asyncio
async def test_snapchat_account_and_entity_hierarchy_never_double_count():
    rows = [{**row, "provider": "snapchat_ads", "hour_start_utc": datetime.fromisoformat(row["hour_start_utc"]),
             "currency": "SAR", "entity_type": "ad_account", "external_id": "a",
             "action_report_time": "conversion", "attribution_key": SNAP_ATTRIBUTION_KEY,
             "coverage": {"status": "complete"}, "updated_at": NOW}
            for row in hours()]
    extra = [{**row, "entity_type": "campaign", "external_id": "c"} for row in rows]
    other_window = [{**row, "attribution_key": "old-window", "spend_native": 9999} for row in rows]
    db = DB(mezan_integration_accounts_v2=[account("snapchat_ads")],
            mezan_snapchat_hourly_facts_v2=rows + extra + other_window)
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] == 700
    assert result["complete"] is True


@pytest.mark.asyncio
async def test_current_source_age_does_not_prove_freshness_from_request_time():
    rows = [{**row, "observed_at": (NOW - timedelta(hours=1)).isoformat()} for row in hours()]
    db = DB(mezan_integration_accounts_v2=[account()], mezan_ads_platform_hourly_v2=rows)
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] is None
    assert result["known_subtotal_sar"] == 700
    assert result["as_of"] != result["platforms"][2]["accounts"][0]["as_of"]


@pytest.mark.asyncio
async def test_campaign_roas_and_roi_use_ex_vat_revenue_and_actual_costs():
    db = DB(mezan_integration_accounts_v2=[account()],
            mezan_attribution_order_ledger_v1=[ledger("one")],
            mezan_meta_campaign_performance_daily_v2=[{"ad_account_id": "a", "campaign_id": "c",
                "date": "2026-12-26", "currency_native": "SAR", "spend_native": 30,
                "purchases": 4, "purchase_value_native": 1000, "clicks": 20,
                "observed_at": NOW.isoformat()}])
    value = {**order("one"), "revenue_sar": 230, "revenue_ex_vat_sar": 200}
    row = (await campaign_profitability(db, "owner", PERIOD, [value], scopes=SCOPES))["items"][0]
    assert row["roas"] == pytest.approx(200 / 30)
    assert row["roi"] == pytest.approx(70 / 130)
    assert row["platform_attribution"]["roas"] == pytest.approx(1000 / 30)


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_native_order_margin_does_not_certify_campaign_profit_or_scale(partial):
    db = DB(mezan_integration_accounts_v2=[account()],
        mezan_attribution_order_ledger_v1=[ledger("one"), *([ledger("two")] if partial else [])],
        mezan_meta_campaign_performance_daily_v2=[{"ad_account_id": "a", "campaign_id": "c",
            "date": "2026-12-26", "currency_native": "SAR", "spend_native": 30,
            "purchases": 1, "purchase_value_native": 200, "clicks": 20, "observed_at": NOW.isoformat()}])
    fact = {**order("one"), "profit_before_ads_sar": None, "complete": False,
        "order_margin_before_shared_operating_expenses_sar": 137.25, "native_order_margin_complete": True,
        "expense_coverage_gaps": ["direct_operating_expense_coverage_unproven"]}
    facts = [fact]
    if partial:
        facts.append({**fact, "order_key": "two", "order_margin_before_shared_operating_expenses_sar": None,
            "native_order_margin_complete": False, "margin_missing_data": ["historical_shipping_cost_missing"]})
    result = (await campaign_profitability(db, "owner", PERIOD, facts, scopes=SCOPES))["items"][0]
    assert result["known_order_margin_before_shared_operating_expenses_subtotal_sar"] == 137.25
    assert result["order_margin_before_shared_operating_expenses_sar"] == (None if partial else 137.25)
    assert result["order_margin_after_ads_before_unallocated_expenses_sar"] == (None if partial else 107.25)
    assert result["native_order_margin_complete"] is (not partial)
    assert result["profit_before_advertising_sar"] is None and result["profit_after_advertising_sar"] is None
    assert result["eligible_to_scale"] is False and result["complete"] is False


@pytest.mark.asyncio
async def test_detached_campaign_product_does_not_reappear_from_old_verified_event():
    link = {"association_key": "association", "provider": "meta_ads", "account_id": "a",
            "campaign_id": "c", "product_id": "p", "evidence": {"verification_status": "verified"}}
    db = DB(mezan_integration_accounts_v2=[account()],
            mezan_attribution_order_ledger_v1=[ledger("one")],
            mezan_campaign_product_links_v2=[{**link, "state": "active", "revision": 1},
                                          {**link, "state": "inactive", "revision": 2}])
    row = (await campaign_profitability(db, "owner", PERIOD, [order("one")], scopes=SCOPES))["items"][0]
    assert row["advertised_products"] == []


@pytest.mark.asyncio
async def test_saved_hourly_native_mongo_projection_and_tenant_isolation():
    uri = os.environ.get("GOOGLE_ADS_TEST_MONGO_URI")
    if not uri:
        pytest.skip("disposable local Mongo replica set not configured")
    assert "127.0.0.1" in uri or "localhost" in uri
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    name = "mezan_ads_decision_marketing_" + uuid4().hex
    db = client[name]
    try:
        await db.mezan_integration_accounts_v2.insert_one(account())
        await db.mezan_integration_accounts_v2.insert_one({**account("google_ads", "other"),
                                                        "user_id": "different-owner"})
        await db.mezan_ads_platform_hourly_v2.insert_many(hours())
        await db.mezan_ads_platform_hourly_v2.insert_many([
            {**row, "user_id": "different-owner", "spend_native": 99999} for row in hours()])
        before = await db.mezan_ads_platform_hourly_v2.count_documents({})
        result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
        assert result["total_spend_sar"] == 700
        assert len(result["platforms"][2]["accounts"]) == 1
        assert result["platforms"][3]["connected"] is False
        assert await db.mezan_ads_platform_hourly_v2.count_documents({}) == before
        assert set(await db.list_collection_names()) == {
            "mezan_integration_accounts_v2", "mezan_ads_platform_hourly_v2"}
    finally:
        await client.drop_database(name)
        client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_fresh_older_hour_cannot_hide_a_stale_or_missing_current_observation(missing):
    rows = hours()
    if missing:
        rows[-1].pop("observed_at")
    else:
        rows[-1]["observed_at"] = (NOW - timedelta(hours=1)).isoformat()
    result = await budget_monitor(DB(mezan_integration_accounts_v2=[account()], mezan_ads_platform_hourly_v2=rows),
        "owner", PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] is None and result["remaining_sar"] is None
    assert result["known_subtotal_sar"] == 700
    assert "source_stale_or_timestamp_missing" in result["platforms"][2]["accounts"][0]["gaps"]


@pytest.mark.asyncio
async def test_snapchat_bson_hour_instants_are_read_as_utc_without_changing_saved_facts():
    uri = os.environ.get("GOOGLE_ADS_TEST_MONGO_URI")
    if not uri:
        pytest.skip("disposable local Mongo replica set not configured")
    assert "127.0.0.1" in uri or "localhost" in uri
    from motor.motor_asyncio import AsyncIOMotorClient
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    name = "mezan_ads_bson_hours_" + uuid4().hex
    db = client[name]
    try:
        await db.mezan_integration_accounts_v2.insert_one(account("snapchat_ads"))
        rows = [{**row, "provider": "snapchat_ads", "hour_start_utc": datetime.fromisoformat(row["hour_start_utc"]),
            "observed_at": NOW, "updated_at": NOW, "currency": "SAR", "entity_type": "ad_account", "external_id": "a",
            "action_report_time": "conversion", "attribution_key": SNAP_ATTRIBUTION_KEY,
            "coverage": {"status": "complete"}} for row in hours()]
        await db.mezan_snapchat_hourly_facts_v2.insert_many(rows)
        before = await db.mezan_snapchat_hourly_facts_v2.find().sort("_id", 1).to_list(None)
        result = await budget_monitor(DecisionDatabase(db, "owner"), "owner", PERIOD, scopes=SCOPES)
        assert result["total_spend_sar"] == 700 and result["complete"] is True, result["platforms"][0]["accounts"]
        assert await db.mezan_snapchat_hourly_facts_v2.find().sort("_id", 1).to_list(None) == before
    finally:
        await client.drop_database(name)
        client.close()
