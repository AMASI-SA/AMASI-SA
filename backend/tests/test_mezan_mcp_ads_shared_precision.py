"""Combined spend uses native precision until the requested aggregate is shown."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from mezan_mcp.ads_decision_marketing import (
    SNAP_ATTRIBUTION_KEY, budget_monitor, spend_for_period,
)
from tests.test_mezan_mcp_ads_decision_marketing import (
    DB, PERIOD, SCOPES, account, hours,
)

CLOCK = PERIOD["start"] + timedelta(hours=7)
OBSERVED_PERIOD = {**PERIOD, "end": CLOCK, "now": CLOCK}


def four_platforms(amount="0.005", *, currency="SAR", fx=None, missing=None):
    accounts, generic, snap, settings = [], [], [], []
    for platform in ("snapchat", "meta", "tiktok", "google"):
        # Identical external IDs in distinct providers are distinct accounts.
        connected = account(platform + "_ads", "same-id", currency)
        connected["mezan_integration_account_id"] = platform + "-native"
        accounts.append(connected)
        rows = hours("same-id", platform, value="0", currency=currency)
        for row in rows:
            row["observed_at"] = row["coverage"]["observed_at"] = CLOCK.isoformat()
        rows[-1]["spend_native"] = amount
        if platform == missing:
            rows.pop()
        if platform == "snapchat":
            snap.extend({**row,
                "hour_start_utc": datetime.fromisoformat(row["hour_start_utc"]),
                "currency": currency, "entity_type": "ad_account", "external_id": "same-id",
                "action_report_time": "conversion", "attribution_key": SNAP_ATTRIBUTION_KEY,
                "coverage": {"status": "complete"}, "updated_at": CLOCK} for row in rows)
        else:
            generic.extend(rows)
        if fx is not None:
            settings.append({"mezan_integration_account_id": connected["mezan_integration_account_id"],
                "native_currency": currency, "exchange_rate_to_sar": fx,
                "updated_at": CLOCK.isoformat()})
    return DB(mezan_integration_accounts_v2=accounts,
        mezan_ads_platform_hourly_v2=generic,
        mezan_snapchat_hourly_facts_v2=snap,
        mezan_ad_account_cost_settings_v2=settings)


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [budget_monitor, spend_for_period])
async def test_all_four_providers_round_combined_native_spend_once(reader):
    db = four_platforms()
    before = deepcopy(db.rows)
    result = await reader(db, "owner", OBSERVED_PERIOD, scopes=SCOPES)
    # Four half-halalas are two halalas, even if each account displays 0.00.
    assert result["complete"] is True
    assert result["total_spend_sar"] == 0.02
    assert result["known_subtotal_sar"] == 0.02
    assert db.rows == before


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [budget_monitor, spend_for_period])
async def test_fx_fraction_survives_the_cross_account_sum(reader):
    result = await reader(four_platforms("0.001", currency="USD", fx="4.25"),
        "owner", OBSERVED_PERIOD, scopes=SCOPES)
    # Four accounts each spent 0.00425 SAR: the combined 0.017 displays 0.02.
    assert result["complete"] is True
    assert result["total_spend_sar"] == 0.02
    assert result["known_subtotal_sar"] == 0.02


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [budget_monitor, spend_for_period])
async def test_incomplete_fourth_provider_retains_precise_known_subtotal(reader):
    result = await reader(four_platforms(missing="google"), "owner", OBSERVED_PERIOD, scopes=SCOPES)
    assert result["complete"] is False
    assert result["total_spend_sar"] is None
    # The three known half-halalas are still 0.015, displayed as 0.02.
    assert result["known_subtotal_sar"] == 0.02


@pytest.mark.asyncio
async def test_daily_cap_alert_uses_the_unrounded_combined_spend():
    result = await budget_monitor(four_platforms("3749.999"), "owner", OBSERVED_PERIOD, scopes=SCOPES)
    assert result["total_spend_sar"] == 15000
    assert "approaching_daily_cap" in result["alerts"]
    assert "daily_cap_reached" not in result["alerts"]


@pytest.mark.asyncio
async def test_forecast_keeps_closed_hour_precision_before_aggregation():
    db = four_platforms()
    for name in ("mezan_ads_platform_hourly_v2", "mezan_snapchat_hourly_facts_v2"):
        for row in db.rows[name]:
            row["spend_native"] = "0.001"
    result = await budget_monitor(db, "owner", OBSERVED_PERIOD, scopes=SCOPES)
    # Seven closed hours per account => 0.028 / 7 * 24 = 0.096 SAR.
    assert result["forecast_end_of_day_sar"] == 0.10


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [budget_monitor, spend_for_period])
async def test_two_meta_accounts_sum_before_platform_rounding(reader):
    db = four_platforms()
    connected = deepcopy(db.rows["mezan_integration_accounts_v2"][1])
    connected.update(external_account_id="second-meta", ad_account_id="second-meta",
                     mezan_integration_account_id="second-meta-native")
    db.rows["mezan_integration_accounts_v2"].append(connected)
    extra_hours = deepcopy([row for row in db.rows["mezan_ads_platform_hourly_v2"]
                           if row["provider"] == "meta"])
    for row in extra_hours:
        row["ad_account_id"] = row["coverage"]["ad_account_id"] = "second-meta"
    db.rows["mezan_ads_platform_hourly_v2"].extend(extra_hours)
    result = await reader(db, "owner", OBSERVED_PERIOD, scopes=SCOPES)
    meta = next(row for row in result["platforms"] if row["platform"] == "meta")
    assert meta["complete"] is True
    assert len(meta["accounts"]) == 2
    assert meta["spend_sar"] == meta["known_subtotal_sar"] == 0.01
    assert result["total_spend_sar"] == 0.02  # 0.025, rounded once (half even).
    # Exact Decimal accumulators are private; the public API remains JSON-safe.
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [budget_monitor, spend_for_period])
async def test_explicit_zero_spend_remains_complete_and_numeric(reader):
    result = await reader(four_platforms("0"), "owner", OBSERVED_PERIOD, scopes=SCOPES)
    assert result["complete"] is True
    assert result["total_spend_sar"] == result["known_subtotal_sar"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", ["3750", "3750.001"])
async def test_daily_cap_still_alerts_when_exact_spend_reaches_or_exceeds_it(amount):
    result = await budget_monitor(four_platforms(amount), "owner", OBSERVED_PERIOD, scopes=SCOPES)
    assert result["complete"] is True
    assert "daily_cap_reached" in result["alerts"]
