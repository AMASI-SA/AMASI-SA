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



def snap_period_facts(*, days=7, entities=30, level="campaign", start=START, account_id="a"):
    """Synthetic exact-hour source facts, with an independently known row count."""
    entity_type = {"campaign": "campaign", "group": "ad_squad", "ad": "ad"}[level]
    return [{"user_id": "owner", "provider": "snapchat_ads", "ad_account_id": account_id,
             "entity_type": entity_type, "external_id": f"synthetic-{level}-{entity}",
             "campaign_id": f"synthetic-campaign-{entity}" if level == "campaign" else "synthetic-parent",
             "ad_squad_id": f"synthetic-group-{entity}" if level == "group" else "synthetic-group" if level == "ad" else None,
             "ad_id": f"synthetic-ad-{entity}" if level == "ad" else None,
             "hour_start_utc": start + timedelta(hours=hour),
             "action_report_time": "conversion", "attribution_key": SNAP_ATTRIBUTION_KEY,
             "currency": "SAR", "spend_native": 1, "impressions": 2, "swipes": 1,
             "purchases": 0, "purchase_value_native": 0, "coverage": {"status": "complete"},
             "updated_at": start + timedelta(days=days, hours=1)}
            for hour in range(days * 24) for entity in range(entities)]


def snap_period(*, days=7, start=START):
    end = start + timedelta(days=days)
    return {"start": start, "end": end, "now": end + timedelta(hours=1),
            "from_date": start.astimezone(timezone(timedelta(hours=3))).date().isoformat(),
            "to_date": (end - timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=3))).date().isoformat()}


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["campaign", "group", "ad"])
async def test_snapchat_weekly_entity_read_preserves_all_daily_facts(level):
    rows = snap_period_facts(level=level)
    assert len(rows) == 5040  # 30 entities * 24 hours * 7 days, 720 per day.
    original = deepcopy(rows)
    db = DB(mezan_integration_accounts_v2=[account("snapchat_ads")],
            mezan_snapchat_hourly_facts_v2=rows)
    result = await campaign_profitability(db, "owner", snap_period(), [],
        arguments={"platform": "snapchat", "level": level, "limit": 2}, scopes=SCOPES)
    assert result["total_entities"] == 30
    assert len(result["items"]) == 2 and result["next_offset"] == 2
    assert all(row["spend_sar"] == 168 and row["platform_attribution"]["complete"] for row in result["items"])
    assert all(row["eligible_to_scale"] is False for row in result["items"])
    assert result["unknown_is_zero"] is False
    reads = [query for name, query, _ in db.reads if name == "mezan_snapchat_hourly_facts_v2"]
    assert len(reads) == 7
    for day, query in enumerate(reads):
        assert query["hour_start_utc"] == {"$gte": START + timedelta(days=day), "$lt": START + timedelta(days=day + 1)}
        assert query["user_id"] == "owner" and query["ad_account_id"] == "a"
        assert query["entity_type"] == {"campaign": "campaign", "group": "ad_squad", "ad": "ad"}[level]
        assert query["action_report_time"] == "conversion" and query["attribution_key"] == SNAP_ATTRIBUTION_KEY
    assert db.rows["mezan_snapchat_hourly_facts_v2"] == original


@pytest.mark.asyncio
async def test_snapchat_daily_limit_still_fails_closed_without_truncation():
    from mezan_mcp.ads_decision_marketing import _performance
    rows = snap_period_facts(days=1, entities=1)
    rows = [{**rows[0], "campaign_id": f"synthetic-{index}"} for index in range(5001)]
    db = DB(mezan_snapchat_hourly_facts_v2=rows)
    with pytest.raises(ValueError, match="^ads_decision_source_scope_too_large$"):
        await _performance(db, "owner", snap_period(), {("snapchat", "a"): account("snapchat_ads")}, {}, "campaign", {}, SCOPES)


@pytest.mark.asyncio
async def test_snapchat_exact_daily_capacity_preserves_next_window_row():
    from mezan_mcp.ads_decision_marketing import _performance
    first = snap_period_facts(days=1, entities=1)[0]
    rows = [{**first, "campaign_id": f"synthetic-{index}"} for index in range(5000)]
    rows.append({**first, "campaign_id": "synthetic-next-day", "hour_start_utc": START + timedelta(days=1)})
    db = DB(mezan_snapchat_hourly_facts_v2=rows)
    result = await _performance(db, "owner", snap_period(days=2), {("snapchat", "a"): account("snapchat_ads")}, {}, "campaign", {}, SCOPES)
    assert sum(map(len, result.values())) == 5001
    assert ("snapchat", "a", "synthetic-next-day", "", "") in result


@pytest.mark.asyncio
@pytest.mark.parametrize("cutoff", [timedelta(hours=24), timedelta(hours=31, minutes=30), timedelta(hours=48)])
async def test_snapchat_windows_are_half_open_and_stop_at_now_or_end(cutoff):
    from mezan_mcp.ads_decision_marketing import _performance
    point = snap_period_facts(days=1, entities=1)[0]
    instants = [START - timedelta(microseconds=1), START, START + timedelta(days=1),
                START + cutoff, START + timedelta(days=2)]
    rows = [{**point, "hour_start_utc": instant} for instant in sorted(set(instants))]
    period = {**snap_period(days=2), "now": START + cutoff}
    db = DB(mezan_snapchat_hourly_facts_v2=rows)
    result = await _performance(db, "owner", period, {("snapchat", "a"): account("snapchat_ads")}, {}, "campaign", {}, SCOPES)
    actual = [r["hour_start_utc"] for group in result.values() for r in group]
    assert actual == [t for t in sorted(set(instants)) if START <= t < START + cutoff]
    reads = [q["hour_start_utc"] for name, q, _ in db.reads]
    assert reads[0]["$gte"] == START and reads[-1]["$lt"] == START + cutoff
    assert all(timedelta(0) < q["$lt"] - q["$gte"] <= timedelta(days=1) for q in reads)
    assert all(left["$lt"] == right["$gte"] for left, right in zip(reads, reads[1:]))


@pytest.mark.asyncio
@pytest.mark.parametrize("level,filters", [
    ("campaign", {"campaign_id": "synthetic-campaign-1"}),
    ("group", {"campaign_id": "synthetic-parent", "group_id": "synthetic-group-1"}),
    ("ad", {"campaign_id": "synthetic-parent", "group_id": "synthetic-group", "ad_id": "synthetic-ad-1"}),
])
async def test_snapchat_window_filters_keep_owner_account_hierarchy_and_attribution(level, filters):
    from mezan_mcp.ads_decision_marketing import _performance
    rows = snap_period_facts(days=2, entities=2, level=level)
    rows += [{**r, "user_id": "another-owner"} for r in rows]
    rows += [{**r, "ad_account_id": "another-account"} for r in rows[:96]]
    rows += [{**r, "attribution_key": "other-window"} for r in rows[:96]]
    rows += [{**r, "action_report_time": "impression"} for r in rows[:96]]
    db = DB(mezan_snapchat_hourly_facts_v2=rows)
    accounts = {("snapchat", "a"): account("snapchat_ads"), ("snapchat", "another-account"): account("snapchat_ads", "another-account")}
    result = await _performance(db, "owner", snap_period(days=2), accounts, {}, level,
        {"account_id": "a", **filters}, frozenset({"mezan:snapchat_ads:read"}))
    assert len(result) == 1 and sum(map(len, result.values())) == 48
    assert all(row["user_id"] == "owner" and row["ad_account_id"] == "a" for values in result.values() for row in values)
    assert all(q["ad_account_id"] == "a" and q["attribution_key"] == SNAP_ATTRIBUTION_KEY for _, q, _ in db.reads)
    denied = DB(mezan_snapchat_hourly_facts_v2=rows)
    assert await _performance(denied, "owner", snap_period(days=2), accounts, {}, level, {}, frozenset()) == {}
    assert denied.reads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change,gap", [("duplicate", "entity_fact_identity_ambiguous"),
                                         ("missing", "entity_period_coverage_incomplete"),
                                         ("incomplete", "entity_coverage_incomplete")])
async def test_snapchat_window_boundaries_preserve_duplicate_and_unknown_gates(change, gap):
    rows = snap_period_facts(days=2, entities=1)
    boundary = next(i for i, row in enumerate(rows) if row["hour_start_utc"] == START + timedelta(days=1))
    if change == "duplicate": rows.append(deepcopy(rows[boundary]))
    elif change == "missing": rows.pop(boundary)
    else: rows[boundary]["coverage"]["status"] = "partial"
    result = await campaign_profitability(DB(mezan_integration_accounts_v2=[account("snapchat_ads")],
        mezan_snapchat_hourly_facts_v2=rows), "owner", snap_period(days=2), [], arguments={"platform": "snapchat"}, scopes=SCOPES)
    row = result["items"][0]
    assert row["spend_sar"] is None and row["complete"] is False and row["eligible_to_scale"] is False
    assert gap in row["gaps"] and result["unknown_is_zero"] is False


class SnapshotCursor(Cursor):
    def __init__(self, rows, raw):
        super().__init__(rows)
        self.offset, self.raw = 0, raw

    def batch_size(self, count):
        return self

    def max_time_ms(self, count):
        assert 0 < count <= 2000
        return self

    async def to_list(self, length):
        page = deepcopy(self.rows[self.offset:self.offset + length])
        self.offset += len(page)
        return page

    async def close(self):
        self.raw.closed += 1


class SnapshotCollection(Collection):
    def find(self, query, projection, *, session):
        assert session is self.db.session
        self.db.sessions.append(session)
        if self.name == "mezan_snapchat_hourly_facts_v2" and query["hour_start_utc"]["$gte"] >= START + timedelta(days=1):
            if self.db.expire_clock is not None:
                self.db.expire_clock[0] = 16
        return SnapshotCursor(super().find(query, projection).rows, self.db)


class SnapshotDB(DB):
    def __init__(self, session, *, expire_clock=None, **rows):
        super().__init__(**rows)
        self.session, self.sessions, self.closed = session, [], 0
        self.expire_clock = expire_clock

    def __getitem__(self, name):
        return SnapshotCollection(self, name)


@pytest.mark.asyncio
async def test_snapchat_daily_reads_keep_bound_snapshot_session_and_global_row_accounting():
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    session = object()
    raw = SnapshotDB(session, mezan_integration_accounts_v2=[account("snapchat_ads")],
        mezan_snapchat_hourly_facts_v2=snap_period_facts())
    db = DecisionDatabase(raw, "owner", session=session)
    result = await campaign_profitability(db, "owner", snap_period(), [], arguments={"platform": "snapchat"}, scopes=SCOPES)
    assert result["total_entities"] == 30
    assert db.evidence["mezan_snapchat_hourly_facts_v2"]["records_read"] == 5040
    assert raw.sessions and all(s is session for s in raw.sessions)
    assert raw.closed == len(raw.sessions)


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["rows", "bytes", "time"])
async def test_snapchat_daily_reads_never_reset_global_capacity_or_deadline(budget, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from mezan_mcp import ads_decision_sources as source
    assert (source.MAX_BYTES, source.MAX_ROWS, source.MAX_SECONDS) == (16 * 1024 * 1024, 20000, 15)
    rows = snap_period_facts(entities=125) if budget == "rows" else snap_period_facts(days=2)
    if budget == "bytes": rows = [{**r, "external_id": "synthetic-" + "x" * 12000} for r in rows]
    clock = [0]
    if budget == "time": monkeypatch.setattr(source, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    session = object()
    raw = SnapshotDB(session, expire_clock=clock if budget == "time" else None,
        mezan_integration_accounts_v2=[account("snapchat_ads")], mezan_snapchat_hourly_facts_v2=rows)
    db = source.DecisionDatabase(raw, "owner", session=session)
    with pytest.raises(HTTPException) as caught:
        await campaign_profitability(db, "owner", snap_period(), [], arguments={"platform": "snapchat"}, scopes=SCOPES)
    assert caught.value.status_code == 503
    assert caught.value.detail["code"] == "finance_mcp_decision_" + ("read_timeout" if budget == "time" else "source_capacity")
    snap_reads = [q for name, q, _ in raw.reads if name == "mezan_snapchat_hourly_facts_v2"]
    assert len(snap_reads) >= 2
    assert all(timedelta(0) < q["hour_start_utc"]["$lt"] - q["hour_start_utc"]["$gte"] <= timedelta(days=1) for q in snap_reads)



@pytest.mark.asyncio
async def test_snapchat_weekly_native_snapshot_stays_consistent_across_windows(monkeypatch):
    uri = os.environ.get("GOOGLE_ADS_TEST_MONGO_URI")
    if not uri:
        pytest.skip("disposable local Mongo replica set not configured")
    assert "127.0.0.1" in uri or "localhost" in uri
    from motor.motor_asyncio import AsyncIOMotorClient
    from mezan_mcp import ads_decision_marketing as marketing
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    name = "mezan_snap_windows_" + uuid4().hex
    raw = client[name]
    try:
        await raw.mezan_integration_accounts_v2.insert_many([
            account("snapchat_ads"), {**account("snapchat_ads", "foreign"), "user_id": "another-owner"}])
        rows = snap_period_facts()
        foreign = {**rows[0], "user_id": "another-owner", "spend_native": 9999}
        await raw.mezan_snapchat_hourly_facts_v2.insert_many(rows)
        await raw.mezan_snapchat_hourly_facts_v2.insert_one(foreign)
        original_read = marketing._read
        changed = False

        async def read_with_concurrent_source_change(db, collection, owner, query=None, **kwargs):
            nonlocal changed
            result = await original_read(db, collection, owner, query, **kwargs)
            if collection == marketing.SNAP_HOURS and not changed:
                changed = True
                # A separate source writer must not alter this read's snapshot.
                await raw.mezan_snapchat_hourly_facts_v2.update_many(
                    {"user_id": "owner", "hour_start_utc": {"$gte": START + timedelta(days=1)}},
                    {"$set": {"spend_native": 2}})
            return result

        monkeypatch.setattr(marketing, "_read", read_with_concurrent_source_change)
        async with await client.start_session(snapshot=True) as session:
            db = DecisionDatabase(raw, "owner", session=session)
            result = await marketing.campaign_profitability(db, "owner", snap_period(), [],
                arguments={"platform": "snapchat"}, scopes=SCOPES)
            assert db.evidence[marketing.SNAP_HOURS]["records_read"] == 5040
        assert changed is True and result["total_entities"] == 30
        assert all(row["spend_sar"] == 168 for row in result["items"])
        assert await raw.mezan_snapchat_hourly_facts_v2.count_documents({"user_id": "owner", "spend_native": 2}) == 4320
        assert result["unknown_is_zero"] is False
    finally:
        await client.drop_database(name)
        client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("attribution_mode", ["unattributed", "ambiguous", "matched_unknown_cost_control"])
async def test_r2_unresolved_attribution_keeps_campaign_financial_row_unknown(attribution_mode, tmp_path):
    """Conservative R2 contract probe; all amounts and identities are synthetic."""
    import json

    fact = {**order("r2-one"), "complete": False, "profit_before_ads_sar": None,
            "product_cost_sar": None, "execution_cost_sar": None}
    attribution_rows = []
    if attribution_mode != "unattributed":
        attribution_row = ledger("r2-one")
        if attribution_mode == "ambiguous":
            attribution_row["attribution"].update(quality="ambiguous", decision_safe=False)
        attribution_rows.append(attribution_row)
    db = DB(mezan_integration_accounts_v2=[account()],
            mezan_attribution_order_ledger_v1=attribution_rows,
            mezan_meta_campaign_performance_daily_v2=[{
                "ad_account_id": "a", "campaign_id": "c", "date": "2026-12-26",
                "currency_native": "SAR", "spend_native": 30, "purchases": 4,
                "purchase_value_native": 1000, "clicks": 20,
                "observed_at": NOW.isoformat()}])
    result = await campaign_profitability(db, "owner", PERIOD, [fact], scopes=SCOPES)
    assert len(result["items"]) == 1
    row = result["items"][0]
    observation = {
        "synthetic_only": True, "attribution_mode": attribution_mode,
        "source_orders": result["attribution_coverage"]["source_orders"],
        "ambiguous_orders": result["attribution_coverage"]["ambiguous_orders"],
        "unattributed_orders": result["attribution_coverage"]["unattributed_orders"],
        "top_complete": result["complete"], "row_complete": row["complete"],
        "eligible_to_scale": row["eligible_to_scale"],
        "profitability_status_token": row["profitability_status"],
        "confirmed_orders_in_entity_bucket": row["salla"]["confirmed_orders"],
        "provider_complete": row["platform_attribution"]["complete"],
        "provider_spend_is_null": row["spend_sar"] is None,
        "profit_before_is_null": row["profit_before_advertising_sar"] is None,
        "profit_after_is_null": row["profit_after_advertising_sar"] is None,
        "product_cost_is_null": row["salla"]["product_cost_sar"] is None,
        "execution_cost_is_null": row["salla"]["execution_cost_sar"] is None,
        "read_collections": [name for name, *_ in db.reads],
    }
    (tmp_path / "r2-observation.json").write_text(json.dumps(observation, indent=2) + "\n", encoding="utf-8")
    assert result["read_only"] is True and result["unknown_is_zero"] is False
    assert result["attribution_coverage"]["source_orders"] == 1
    assert row["platform_attribution"]["complete"] is True and row["spend_sar"] is not None
    assert result["complete"] is False and row["eligible_to_scale"] is False
    assert "never-emit" not in str(result)
    if attribution_mode == "unattributed":
        assert result["attribution_coverage"]["unattributed_orders"] == 1
    elif attribution_mode == "ambiguous":
        assert result["attribution_coverage"]["ambiguous_orders"] == 1
    else:
        assert result["attribution_coverage"]["unattributed_orders"] == 0
        assert result["attribution_coverage"]["ambiguous_orders"] == 0
        assert row["salla"]["confirmed_orders"] == 1
    assert row["complete"] is False
    assert row["profit_before_advertising_sar"] is None
    assert row["profit_after_advertising_sar"] is None
    assert row["profitability_status"] == "unknown"


def _r2_campaign_coverage_db(attribution_rows, currency="SAR"):
    return DB(mezan_integration_accounts_v2=[account(currency=currency)],
              mezan_attribution_order_ledger_v1=attribution_rows,
              mezan_meta_campaign_performance_daily_v2=[{
                  "ad_account_id": "a", "campaign_id": "c", "date": "2026-12-26",
                  "currency_native": currency, "spend_native": 30, "purchases": 4,
                  "purchase_value_native": 1000, "clicks": 20,
                  "observed_at": NOW.isoformat()}])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["matched_complete", "zero_source_orders", "matched_pending", "known_other_campaign"])
async def test_r2_complete_attribution_preserves_known_and_true_empty_results(case):
    facts, attribution_rows, arguments = [], [], None
    if case != "zero_source_orders":
        facts = [order("r2-known", confirmed=case != "matched_pending")]
        attribution_rows = [ledger("r2-known")]
    if case == "known_other_campaign":
        facts.append(order("r2-other"))
        attribution_rows.append(ledger("r2-other", campaign="other"))
        arguments = {"campaign_id": "c"}
    result = await campaign_profitability(_r2_campaign_coverage_db(attribution_rows),
                                         "owner", PERIOD, facts, arguments=arguments, scopes=SCOPES)
    row = result["items"][0]
    assert result["complete"] is True and row["complete"] is True
    assert row["platform_attribution"]["purchases"] == 4 and row["spend_sar"] == 30
    assert "order_attribution_incomplete" not in row["gaps"]
    assert result["attribution_coverage"]["ambiguous_orders"] == 0
    assert result["attribution_coverage"]["unattributed_orders"] == 0
    if case in {"matched_complete", "known_other_campaign"}:
        assert row["salla"]["confirmed_orders"] == 1
        assert row["salla"]["revenue_sar"] == 200
        assert row["salla"]["product_cost_sar"] == 60
        assert row["salla"]["execution_cost_sar"] == 40
        assert row["profit_before_advertising_sar"] == 100
        assert row["profit_after_advertising_sar"] == 70
        assert row["eligible_to_scale"] is True
        assert row["purchased_products"][0]["quantity"] == 2
    else:
        assert row["salla"]["confirmed_orders"] == 0
        assert row["salla"]["revenue_sar"] == 0
        assert row["salla"]["product_cost_sar"] == 0
        assert row["salla"]["execution_cost_sar"] == 0
        assert row["profit_before_advertising_sar"] == 0
        assert row["profit_after_advertising_sar"] == -row["spend_sar"]
        assert row["eligible_to_scale"] is False
        assert row["salla"]["pending_orders"] == int(case == "matched_pending")


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", ["unattributed", "inferred", "ambiguous", "duplicate_ledger", "duplicate_facts", "unavailable_account", "missing_identity"])
async def test_r2_attribution_gaps_keep_known_facts_without_final_campaign_profit(gap):
    known = {**order("r2-known"), "native_order_margin_complete": True,
             "order_margin_before_shared_operating_expenses_sar": 100}
    unknown = {**order("r2-gap"), "complete": False, "profit_before_ads_sar": None,
               "product_cost_sar": None, "execution_cost_sar": None}
    facts = [known, unknown]
    attribution_rows = [ledger("r2-known")]
    if gap in {"inferred", "ambiguous"}:
        attribution_row = ledger("r2-gap")
        attribution_row["attribution"].update(quality=gap, decision_safe=False)
        attribution_rows.append(attribution_row)
    elif gap == "duplicate_ledger":
        attribution_rows.extend([ledger("r2-gap"), ledger("r2-gap", "tiktok")])
    elif gap == "duplicate_facts":
        attribution_rows.append(ledger("r2-gap"))
        facts.append(deepcopy(unknown))
    elif gap == "unavailable_account":
        attribution_row = ledger("r2-gap")
        attribution_row["attribution"]["account_id"] = "unavailable"
        attribution_rows.append(attribution_row)
    elif gap == "missing_identity":
        unknown["order_key"] = ""
    result = await campaign_profitability(_r2_campaign_coverage_db(attribution_rows),
                                         "owner", PERIOD, facts, scopes=SCOPES)
    row = result["items"][0]
    assert result["read_only"] is True and result["unknown_is_zero"] is False
    assert result["complete"] is False and row["complete"] is False
    assert row["eligible_to_scale"] is False and row["profitability_status"] == "unknown"
    assert "order_attribution_incomplete" in row["gaps"]
    assert "confirmed_order_costs_incomplete" not in row["gaps"]
    assert row["profit_before_advertising_sar"] is None
    assert row["profit_after_advertising_sar"] is None
    assert row["order_margin_before_shared_operating_expenses_sar"] is None
    assert row["order_margin_after_ads_before_unallocated_expenses_sar"] is None
    assert row["native_order_margin_complete"] is False
    assert row["known_order_margin_before_shared_operating_expenses_subtotal_sar"] == 100
    assert row["salla"]["confirmed_orders"] == 1
    assert row["salla"]["revenue_sar"] == 200
    assert row["salla"]["product_cost_sar"] == 60
    assert row["salla"]["execution_cost_sar"] == 40
    assert row["purchased_products"][0]["quantity"] == 2
    assert row["spend_sar"] == 30 and row["platform_attribution"]["purchases"] == 4
    assert row["roas"] is None and row["roi"] is None
    assert row["cost_per_confirmed_order_sar"] is None and row["conversion_rate"] is None
    coverage = result["attribution_coverage"]
    assert coverage["source_orders"] == len(facts)
    assert sum(coverage[key] for key in ("unattributed_orders", "ambiguous_orders", "scope_or_account_unavailable_orders")) == 1
    assert "never-emit" not in str(result)


@pytest.mark.asyncio
async def test_r2_missing_campaign_fx_does_not_invent_an_exchange_rate():
    result = await campaign_profitability(_r2_campaign_coverage_db([ledger("r2-known")], currency="USD"),
                                         "owner", PERIOD, [order("r2-known")], scopes=SCOPES)
    row = result["items"][0]
    assert row["spend_sar"] is None and row["profit_after_advertising_sar"] is None
    assert row["profit_before_advertising_sar"] == 100
    assert row["complete"] is False and row["eligible_to_scale"] is False
    assert row["profitability_status"] == "unknown"
    assert "order_attribution_incomplete" not in row["gaps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ambiguous", [False, True])
async def test_r2_unresolved_empty_entity_bucket_does_not_zero_fill_financial_facts(ambiguous):
    attribution_rows = []
    if ambiguous:
        attribution_row = ledger("r2-gap")
        attribution_row["attribution"].update(quality="ambiguous", decision_safe=False)
        attribution_rows.append(attribution_row)
    fact = {**order("r2-gap"), "complete": False, "profit_before_ads_sar": None,
            "product_cost_sar": None, "execution_cost_sar": None}
    result = await campaign_profitability(_r2_campaign_coverage_db(attribution_rows),
                                         "owner", PERIOD, [fact], scopes=SCOPES)
    row = result["items"][0]
    assert row["salla"]["confirmed_orders"] == 0
    for name in ("revenue_sar", "revenue_ex_vat_sar", "product_cost_sar", "execution_cost_sar"):
        assert row["salla"][name] is None
    assert row["profit_before_advertising_sar"] is None
    assert row["profit_after_advertising_sar"] is None
    assert row["spend_sar"] == 30 and row["platform_attribution"]["complete"] is True
    assert row["complete"] is False and row["profitability_status"] == "unknown"


# Pure regression: synthetic saved catalogues; no DB client or provider calls.
def _synthetic_budget_catalogue(count=501):
    return [{"ad_account_id": "synthetic-snap-account", "entity_type": "campaign",
             "external_id": "synthetic-campaign-" + str(i), "active": True,
             "status": "ACTIVE", "updated_at": NOW,
             "raw": {"daily_budget_micro": 1000000}} for i in range(count)]


@pytest.mark.asyncio
async def test_snap_budget_501_uses_existing_snapshot_read_budget():
    from types import SimpleNamespace
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    from mezan_mcp.ads_decision_marketing import _budget_observations, SNAP_ENTITIES
    session = SimpleNamespace(in_transaction=True)
    raw = SnapshotDB(session, mezan_snapchat_entity_facts_v2=_synthetic_budget_catalogue())
    db = DecisionDatabase(raw, "owner", session=session)
    result = await _budget_observations(db, "owner",
        {("snapchat", "synthetic-snap-account"): account("snapchat_ads", "synthetic-snap-account")},
        {}, NOW, SCOPES)
    assert not any(gap["reason"] == "saved_budget_catalogue_capacity" for gap in result["gaps"])
    assert db.evidence[SNAP_ENTITIES]["records_read"] == 501
    assert len(result["items"]) == 100 and result["complete"] is False
    assert all(item["configured_limit_only"] and item["authority_eligible"] is False for item in result["items"])
    assert raw.closed == len(raw.sessions) == 1


@pytest.mark.asyncio
async def test_snap_budget_501_without_guard_keeps_original_capacity_refusal():
    from mezan_mcp.ads_decision_marketing import _budget_observations
    raw = DB(mezan_snapchat_entity_facts_v2=_synthetic_budget_catalogue())
    result = await _budget_observations(raw, "owner",
        {("snapchat", "synthetic-snap-account"): account("snapchat_ads", "synthetic-snap-account")},
        {}, NOW, SCOPES)
    assert any(gap["reason"] == "saved_budget_catalogue_capacity" and gap["source_limit"] == 500
               and gap["observed_rows"] == 501 for gap in result["gaps"])
    assert len(result["items"]) == 100 and result["complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [None, False])
async def test_snap_budget_guard_without_active_transaction_keeps_500(active):
    from types import SimpleNamespace
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    from mezan_mcp.ads_decision_marketing import _budget_observations
    session = None if active is None else SimpleNamespace(in_transaction=active)
    raw = SnapshotDB(session, mezan_snapchat_entity_facts_v2=_synthetic_budget_catalogue())
    result = await _budget_observations(DecisionDatabase(raw, "owner", session=session), "owner",
        {("snapchat", "synthetic-snap-account"): account("snapchat_ads", "synthetic-snap-account")},
        {}, NOW, SCOPES)
    assert any(g["reason"] == "saved_budget_catalogue_capacity" and g["source_limit"] == 500 for g in result["gaps"])
    assert result["complete"] is False and raw.closed == 1


@pytest.mark.asyncio
async def test_snap_budget_extended_catalogue_preserves_missing_tail_metadata():
    from types import SimpleNamespace
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    from mezan_mcp.ads_decision_marketing import _budget_observations
    rows = _synthetic_budget_catalogue(); rows[-1]["raw"] = {}
    session = SimpleNamespace(in_transaction=True)
    raw = SnapshotDB(session, mezan_snapchat_entity_facts_v2=rows)
    result = await _budget_observations(DecisionDatabase(raw, "owner", session=session), "owner",
        {("snapchat", "synthetic-snap-account"): account("snapchat_ads", "synthetic-snap-account")},
        {}, NOW, SCOPES)
    assert any(g["reason"] == "saved_native_budget_value_unproven" for g in result["gaps"])
    assert result["complete"] is False and len(result["items"]) == 100


@pytest.mark.asyncio
async def test_snap_budget_existing_owner_account_active_hierarchy_filters_remain():
    from types import SimpleNamespace
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    from mezan_mcp.ads_decision_marketing import _budget_observations, SNAP_ENTITIES
    rows = _synthetic_budget_catalogue()
    rows += [{**rows[0], "user_id": "synthetic-other-owner"},
             {**rows[0], "ad_account_id": "synthetic-other-account"},
             {**rows[0], "entity_type": "ad"}, {**rows[0], "active": False}]
    session = SimpleNamespace(in_transaction=True)
    raw = SnapshotDB(session, mezan_snapchat_entity_facts_v2=rows)
    db = DecisionDatabase(raw, "owner", session=session)
    result = await _budget_observations(db, "owner",
        {("snapchat", "synthetic-snap-account"): account("snapchat_ads", "synthetic-snap-account")},
        {}, NOW, SCOPES)
    assert db.evidence[SNAP_ENTITIES]["records_read"] == 501
    query = raw.reads[0][1]
    assert query["user_id"] == "owner" and query["active"] is True
    assert query["entity_type"] == {"$in": ["campaign", "ad_squad"]}
    assert not any(g["reason"] == "saved_budget_catalogue_capacity" for g in result["gaps"])


@pytest.mark.asyncio
@pytest.mark.parametrize("resource", ["rows", "bytes", "time"])
async def test_snap_budget_extended_catalogue_never_resets_global_budget(resource, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from mezan_mcp import ads_decision_sources as source
    from mezan_mcp.ads_decision_marketing import _budget_observations
    assert (source.MAX_ROWS, source.MAX_BYTES, source.MAX_SECONDS) == (20000, 16 * 1024 * 1024, 15)
    clock = [100]
    if resource == "time":
        monkeypatch.setattr(source, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        original = SnapshotCursor.to_list
        async def delayed(self, length):
            rows = await original(self, length); clock[0] = 116; return rows
        monkeypatch.setattr(SnapshotCursor, "to_list", delayed)
    session = SimpleNamespace(in_transaction=True)
    raw = SnapshotDB(session, mezan_snapchat_entity_facts_v2=_synthetic_budget_catalogue())
    db = source.DecisionDatabase(raw, "owner", session=session)
    if resource == "rows": db.consume("prior_saved_hour_read", [{} for _ in range(source.MAX_ROWS - 400)])
    if resource == "bytes": db.consume("prior_saved_hour_read", [{"padding": "x" * (source.MAX_BYTES - 4096)}])
    with pytest.raises(HTTPException) as caught:
        await _budget_observations(db, "owner",
            {("snapchat", "synthetic-snap-account"): account("snapchat_ads", "synthetic-snap-account")},
            {}, NOW, SCOPES)
    assert caught.value.status_code == 503
    assert caught.value.detail["code"] == "finance_mcp_decision_" + ("read_timeout" if resource == "time" else "source_capacity")
    assert raw.closed == 1


@pytest.mark.asyncio
async def test_snap_budget_extended_catalogue_does_not_certify_spend_or_other_accounts():
    from types import SimpleNamespace
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    session = SimpleNamespace(in_transaction=True)
    raw = SnapshotDB(session,
        mezan_integration_accounts_v2=[account("snapchat_ads", "synthetic-snap-account"), account("meta_ads", "synthetic-meta-account")],
        mezan_snapchat_entity_facts_v2=_synthetic_budget_catalogue(),
        mezan_meta_campaign_performance_daily_v2=[{"ad_account_id": "synthetic-meta-account",
            "campaign_id": "synthetic-meta-campaign", "date": NOW.date().isoformat(),
            "daily_budget_native": 1, "status": "ACTIVE", "observed_at": NOW}])
    db = DecisionDatabase(raw, "owner", session=session)
    result = await budget_monitor(db, "owner", PERIOD, scopes=SCOPES)
    assert result["complete"] is False and result["unknown_is_zero"] is False
    assert result["total_spend_sar"] is None and result["remaining_sar"] is None
    assert result["automatic_spend_enforcement"] is False
    parts = [part for platform in result["platforms"] for part in platform["accounts"]]
    assert {p["account_id"] for p in parts} == {"synthetic-snap-account", "synthetic-meta-account"}
    assert all(p["complete"] is False and p["spend_sar"] is None for p in parts)
    assert db.evidence["mezan_meta_campaign_performance_daily_v2"]["records_read"] == 1
    assert result["budgets"]["complete"] is False and len(result["budgets"]["items"]) == 100
    assert "nested_and_lifetime_limits_not_added" in result["budgets"]["aggregation"]


@pytest.mark.asyncio
async def test_snap_budget_501_native_snapshot_via_public_caller(monkeypatch):
    """Native501 regression; auth/release fixtures only, real public snapshot reader."""
    uri = os.environ.get("GOOGLE_ADS_TEST_MONGO_URI")
    if not uri:
        pytest.skip("disposable exact-loopback Mongo replica set not configured")
    import re
    import hashlib
    from urllib.parse import urlsplit
    from threading import Lock
    from types import SimpleNamespace
    from bson import BSON
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.monitoring import CommandListener
    from mezan_mcp import ads_decision_read, finance_read
    from mezan_mcp.ads_decision_marketing import SNAP_ENTITIES

    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname == "127.0.0.1"
    assert parsed.username is None and parsed.password is None
    assert parsed.port is not None and 0 < parsed.port <= 65535
    assert parsed.netloc == "127.0.0.1:" + str(parsed.port)
    assert parsed.path in {"", "/"}
    name = "mezan_snap_budget_native501_" + uuid4().hex
    assert re.fullmatch(r"mezan_snap_budget_native501_[a-f0-9]{32}", name)

    class ReadWindow(CommandListener):
        def __init__(self):
            self.enabled = False
            self.events, self.failed_names = [], []
            self.overflow = False
            self.lock = Lock()

        def started(self, event):
            if not self.enabled:
                return
            command = event.command
            with self.lock:
                if len(self.events) >= 2048:
                    self.overflow = True
                    return
                record = {"name": event.command_name,
                    "owned_database": event.database_name == name,
                    "starts_snapshot": command.get("startTransaction") is True
                        and (command.get("readConcern") or {}).get("level") == "snapshot",
                    "in_transaction": command.get("autocommit") is False
                        and "txnNumber" in command and "lsid" in command,
                    "catalogue": command.get("find") == SNAP_ENTITIES}
                if record["catalogue"]:
                    record["filter"] = dict(command.get("filter") or {})
                self.events.append(record)

        def succeeded(self, event):
            pass

        def failed(self, event):
            if self.enabled:
                with self.lock:
                    self.failed_names.append(event.command_name)

    window = ReadWindow()
    client, owned = None, False
    try:
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000,
            connectTimeoutMS=3000, socketTimeoutMS=5000, event_listeners=[window])
        raw = client[name]
        assert await raw.list_collection_names() == []
        owned = True
        await raw.mezan_integration_accounts_v2.insert_one(
            account("snapchat_ads", "synthetic-snap-account"))
        stamp = datetime.now(timezone.utc)
        rows = [{"user_id": "owner", **row, "updated_at": stamp}
                for row in _synthetic_budget_catalogue()]
        assert len(rows) == 501
        await raw[SNAP_ENTITIES].insert_many(rows)
        before = await raw[SNAP_ENTITIES].find({}).sort("external_id", 1).to_list(None)
        before_digest = hashlib.sha256(b"".join(BSON.encode(row) for row in before)).hexdigest()
        principal = SimpleNamespace(scopes=SCOPES)
        release = {"source_git_sha": "a" * 40, "release_id": "rg5-" + "b" * 64,
                   "protocol_version": 5}
        async def fixture_authorize(db, actor, *, deadline=None):
            assert db is raw and actor is principal
            return "owner"
        monkeypatch.setattr(finance_read, "authorize", fixture_authorize)
        monkeypatch.setattr(finance_read, "release_identity", lambda: deepcopy(release))
        window.enabled = True
        try:
            result = await ads_decision_read.invoke(
                raw, "mezan_ads_budget_monitor", principal, {})
        finally:
            window.enabled = False

        # On unchanged B this is the intended RED: local500 catalogue refusal.
        assert not any(gap["reason"] == "saved_budget_catalogue_capacity"
                       for gap in result["budgets"]["gaps"])
        assert result["read_only"] is True and result["unknown_is_zero"] is False
        assert result["automatic_spend_enforcement"] is False
        assert result["complete"] is False and result["total_spend_sar"] is None
        assert result["remaining_sar"] is None
        assert len(result["budgets"]["items"]) == 100 and result["budgets"]["complete"] is False
        assert all(item["configured_limit_only"] is True and item["authority_eligible"] is False
                   for item in result["budgets"]["items"])
        selected = [item for item in result["sources"] if item["source"] == SNAP_ENTITIES]
        assert len(selected) == 1 and selected[0]["records_read"] == 501
        assert not window.overflow and not window.failed_names
        assert any(event["owned_database"] and event["starts_snapshot"]
                   and event["in_transaction"] for event in window.events)
        catalogue_reads = [event for event in window.events if event["catalogue"]]
        assert catalogue_reads and all(event["owned_database"] and event["in_transaction"]
                                       for event in catalogue_reads)
        assert all(event["filter"] == {"user_id": "owner",
            "ad_account_id": "synthetic-snap-account", "active": True,
            "entity_type": {"$in": ["campaign", "ad_squad"]}} for event in catalogue_reads)
        assert not any(event["name"] in {"insert", "update", "delete", "findAndModify",
            "bulkWrite", "create", "createIndexes", "drop", "dropDatabase", "renameCollection"}
                       for event in window.events)
        after = await raw[SNAP_ENTITIES].find({}).sort("external_id", 1).to_list(None)
        assert len(before) == len(after) == 501
        assert hashlib.sha256(b"".join(BSON.encode(row) for row in after)).hexdigest() == before_digest
    finally:
        if client is not None:
            try:
                if owned:
                    assert re.fullmatch(r"mezan_snap_budget_native501_[a-f0-9]{32}", name)
                    await client.drop_database(name)
                    assert await client[name].list_collection_names() == []
            finally:
                client.close()
