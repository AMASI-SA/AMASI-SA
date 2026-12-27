"""Native HTTP -> sync/writer -> isolated Mongo -> actual financial reader.

Only authentication, configuration, clock and HTTP are fixture boundaries.
No provider, production, financial, authority or release action is performed.
"""
import asyncio
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import httpx
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from integrations_control_center import dashboard_ads_platform_refresh as native
from integrations_control_center.ads_platform_hourly import PLATFORM_HOURLY_COLLECTION, upsert_platform_hour
from mezan_mcp.ads_decision_marketing import budget_monitor, spend_for_period
from mezan_mcp.ads_decision_sources import DecisionDatabase
from tests.test_google_ads_management import mongo_uri

OWNER = "native-hourly-owner"
DAY = date(2026, 12, 26)
CLOCK = datetime(2026, 12, 26, 20, 30, tzinfo=timezone.utc)  # Riyadh23:30:24 hour starts.
START = datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
REAL_CLIENT = httpx.AsyncClient
IDS = {"meta": "act_1001", "tiktok": "2001"}
SCOPES = frozenset({"mezan:finance:read"})


@pytest_asyncio.fixture
async def db(mongo_uri):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "native_hourly_evidence_" + uuid4().hex
    database = client[name]
    await database.command("ping")
    try:
        yield database
    finally:
        await client.drop_database(name)
        client.close()


def rows(platform, day=DAY):
    if platform == "meta":
        return [{"account_id": "1001", "account_currency": "SAR", "date_start": str(day),
                 "date_stop": str(day), "hourly_stats_aggregated_by_advertiser_time_zone":
                     f"{hour:02d}:00:00 - {hour:02d}:59:59", "spend": "0",
                 "impressions": "0", "clicks": "0", "actions": []} for hour in range(24)]
    return [{"dimensions": {"advertiser_id": "2001", "stat_time_hour": f"{day} {hour:02d}:00:00"},
             "metrics": {"spend": "0", "impressions": "0", "clicks": "0", "conversion": "0"}}
            for hour in range(24)]


def metrics(platform, row):
    return row if platform == "meta" else row["metrics"]


def packet(platform, batch, *, page=1, total_pages=1, total=None, cursor=None):
    if platform == "meta":
        paging = {} if cursor is None else {"next": "https://graph.facebook.com/ignored-safe-origin",
                                           "cursors": {"after": cursor}}
        return {"data": batch, "paging": paging}
    return {"code": 0, "data": {"list": batch, "page_info": {
        "page": page, "total_page": total_pages, "total_number": len(batch) if total is None else total}}}


async def sync(db, monkeypatch, platform, packets, *, clock=CLOCK, day=DAY, zone="Asia/Riyadh", delay=0):
    aid = IDS[platform]
    await db.mezan_integration_accounts_v2.update_one({"user_id": OWNER, "provider": platform + "_ads",
        "external_account_id": aid}, {"$set": {"user_id": OWNER, "provider": platform + "_ads",
        "external_account_id": aid, "ad_account_id": aid, "mezan_integration_account_id": "native-" + aid,
        "connection_provenance": "api_connection", "connection_status": "connected", "mezan_selected": True,
        "currency": "SAR", "timezone": zone}}, upsert=True)
    calls = []

    async def transport(request):
        assert request.method == "GET"
        assert request.url.host == ("graph.facebook.com" if platform == "meta" else "business-api.tiktok.com")
        assert request.url.path.endswith("/" + aid + "/insights" if platform == "meta" else "/report/integrated/get/")
        index = len(calls)
        calls.append({"host": request.url.host, "path": request.url.path,
                      "page": request.url.params.get("page"), "after": request.url.params.get("after")})
        if delay:
            await asyncio.sleep(delay)
        assert index < len(packets), "native read exceeded the controlled response sequence"
        response = packets[index]
        if isinstance(response, Exception):
            raise response
        return httpx.Response(200, json=deepcopy(response))

    async def credential(actual_db, owner, *_args):
        assert actual_db is db and owner == OWNER
        return "synthetic-auth-boundary"

    module = native.meta if platform == "meta" else native.tiktok
    monkeypatch.setattr(native, platform + "_oauth_configured", lambda: True)
    monkeypatch.setattr(module, platform + "_reporting_enabled", lambda: True)
    monkeypatch.setattr(module, "_credential", credential)
    if platform == "meta":
        monkeypatch.setattr(module, "meta_appsecret_proof", lambda _: "synthetic-proof-boundary")
    monkeypatch.setattr(native, "_utcnow", lambda: clock)
    monkeypatch.setattr(native.httpx, "AsyncClient", lambda **kwargs:
        REAL_CLIENT(transport=httpx.MockTransport(transport), **kwargs))
    result = await (native._refresh_meta_hourly(db, OWNER, day) if platform == "meta"
                    else native._refresh_tiktok_hourly(db, OWNER, day))
    return result, calls


async def read(db, platform, clock=CLOCK):
    period = {"start": START, "end": START + timedelta(days=1), "now": clock,
              "from_date": str(DAY), "to_date": str(DAY), "timezone": "Asia/Riyadh"}
    before = await db[PLATFORM_HOURLY_COLLECTION].find({}, {"_id": 0}).sort("hour_start_utc", 1).to_list(101)
    report = await budget_monitor(DecisionDatabase(db, OWNER), OWNER, period, scopes=SCOPES)
    closed = {**period, "end": clock.replace(minute=0, second=0, microsecond=0)}
    arbitrary = await spend_for_period(DecisionDatabase(db, OWNER), OWNER, closed, scopes=SCOPES)
    after = await db[PLATFORM_HOURLY_COLLECTION].find({}, {"_id": 0}).sort("hour_start_utc", 1).to_list(101)
    assert before == after
    part = next(account for group in report["platforms"] for account in group["accounts"]
                if account["platform"] == platform)
    assert report["automatic_spend_enforcement"] is False and report["unknown_is_zero"] is False
    return report, arbitrary, part, before


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
@pytest.mark.parametrize("wire_case", ["explicit_zero_24", "page_incomplete", "metric_missing"])
async def test_native_hourly_completeness(db, monkeypatch, platform, wire_case):
    batch = rows(platform)
    if wire_case == "metric_missing":
        metrics(platform, batch[1]).pop("spend")
    if wire_case == "page_incomplete":
        metrics(platform, batch[0])["spend"] = "10"
        response = packet(platform, batch[:1], total_pages=2, total=24, cursor="page2")
        packets = [response, httpx.ReadTimeout("synthetic boundary timeout")]
    else:
        packets = [packet(platform, batch)]
    result, calls = await sync(db, monkeypatch, platform, packets)
    report, arbitrary, part, saved = await read(db, platform)
    assert len(saved) == 24 and part["hours_expected"] == 24
    if wire_case == "explicit_zero_24":
        assert len(calls) == 1 and result["status"] == "complete"
        assert report["complete"] and arbitrary["complete"]
        assert report["total_spend_sar"] == arbitrary["total_spend_sar"] == 0
        assert part["hours_known"] == 24
        assert all(row["spend_native"] == 0 and row["coverage"]["explicit_spend_present"] for row in saved)
    else:
        assert report["complete"] is False and arbitrary["complete"] is False
        assert report["total_spend_sar"] is None and arbitrary["total_spend_sar"] is None
        assert report["remaining_sar"] is None and report["forecast_end_of_day_sar"] is None
        assert part["hours_known"] < 24 and result["status"] in {"partial", "failed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
@pytest.mark.parametrize("bad", [None, "", True, "NaN", "Infinity", "-1", "bad", "1e999"])
async def test_invalid_spend_never_becomes_zero(db, monkeypatch, platform, bad):
    batch = rows(platform)
    metrics(platform, batch[1])["spend"] = bad
    await sync(db, monkeypatch, platform, [packet(platform, batch)])
    report, arbitrary, part, saved = await read(db, platform)
    hour = next(row for row in saved if row["hour_index_account_local"] == 1)
    assert hour["spend_native"] is None and hour["observed_at"] is None
    assert hour["coverage"]["status"] == "incomplete"
    assert report["total_spend_sar"] is None and arbitrary["total_spend_sar"] is None
    assert part["hours_known"] == 23


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
@pytest.mark.parametrize("bad", ["missing_hour", "duplicate_hour", "account", "day", "currency"])
async def test_hour_identity_and_source_scope_fail_closed(db, monkeypatch, platform, bad):
    batch = rows(platform)
    if bad == "missing_hour":
        batch.pop(1)
    elif bad == "duplicate_hour":
        batch[1] = deepcopy(batch[0])
    elif bad == "account":
        (batch[1] if platform == "meta" else batch[1]["dimensions"])["account_id" if platform == "meta" else "advertiser_id"] = "9999"
    elif bad == "day":
        if platform == "meta":
            batch[1]["date_start"] = "2026-12-25"
        else:
            batch[1]["dimensions"]["stat_time_hour"] = "2026-12-25 01:00:00"
    elif platform == "meta":
        batch[1]["account_currency"] = "USD"
    await sync(db, monkeypatch, platform, [packet(platform, batch)])
    if bad == "currency" and platform == "tiktok":
        # TikTok has no currency column here: native account currency and the
        # stored proof/FX cannot be rebound by changing the saved row alone.
        await db[PLATFORM_HOURLY_COLLECTION].update_one({"user_id": OWNER, "hour_index_account_local": 1},
                                                       {"$set": {"currency_native": "USD"}})
    report, arbitrary, part, _ = await read(db, platform)
    assert not report["complete"] and not arbitrary["complete"] and part["hours_known"] < 24
    assert report["total_spend_sar"] is None and arbitrary["total_spend_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
async def test_partial_complete_failed_and_recovery_keep_actual_source_time(db, monkeypatch, platform):
    batch = rows(platform)
    metrics(platform, batch[1]).pop("spend")
    await sync(db, monkeypatch, platform, [packet(platform, batch)])
    assert (await read(db, platform))[2]["hours_known"] == 23
    batch = rows(platform)
    metrics(platform, batch[1])["spend"] = "5"
    good_clock = CLOCK + timedelta(seconds=30)
    await sync(db, monkeypatch, platform, [packet(platform, batch)], clock=good_clock)
    good, _, part, saved = await read(db, platform, good_clock)
    assert good["complete"] and good["total_spend_sar"] == 5 and part["hours_known"] == 24
    value_fields = ("hour_start_utc", "spend_native", "spend_sar", "currency_native", "observed_at", "updated_at")
    financial = [{key: row.get(key) for key in value_fields} for row in saved]
    failed_clock = good_clock + timedelta(seconds=30)
    await sync(db, monkeypatch, platform, [httpx.ReadTimeout("synthetic boundary timeout")], clock=failed_clock)
    failed, arbitrary, part, saved = await read(db, platform, failed_clock)
    assert [{key: row.get(key) for key in value_fields} for row in saved] == financial
    assert all(row["last_attempt_at"] == failed_clock.isoformat() and row["observed_at"] == good_clock.isoformat() for row in saved)
    assert not failed["complete"] and not arbitrary["complete"] and part["hours_known"] == 0
    assert failed["total_spend_sar"] is None and failed["forecast_end_of_day_sar"] is None
    assert failed["known_subtotal_sar"] == 5
    assert "previous_or_unqualified" in failed["known_subtotal_basis"]
    metrics(platform, batch[1])["spend"] = "7"
    clock = failed_clock + timedelta(seconds=30)
    await sync(db, monkeypatch, platform, [packet(platform, batch)], clock=clock)
    good, _, part, _ = await read(db, platform, clock)
    assert good["complete"] and good["total_spend_sar"] == 7 and part["hours_known"] == 24
    # An older failure cannot replace the newer actual observation/CAS.
    await sync(db, monkeypatch, platform, [httpx.ReadTimeout("older failure")], clock=good_clock)
    assert (await read(db, platform, clock))[0]["total_spend_sar"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
async def test_existing_native_pager_exhausts_two_pages(db, monkeypatch, platform):
    batch = rows(platform)
    metrics(platform, batch[1])["spend"] = "10"
    metrics(platform, batch[13])["spend"] = "20"
    responses = [packet(platform, batch[:12], total_pages=2, total=24, cursor="page2"),
                 packet(platform, batch[12:], page=2, total_pages=2, total=24)]
    result, calls = await sync(db, monkeypatch, platform, responses)
    report, arbitrary, part, _ = await read(db, platform)
    assert len(calls) == 2 and result["status"] == "complete"
    assert report["total_spend_sar"] == arbitrary["total_spend_sar"] == 30
    assert report["complete"] and part["hours_known"] == 24


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
@pytest.mark.parametrize("bad", ["cap", "changed_or_repeated", "timeout"])
async def test_native_pagination_and_overall_timeout_are_bounded(db, monkeypatch, platform, bad):
    batch = rows(platform)
    delay = 0
    if bad == "timeout":
        monkeypatch.setattr(native, "META_HOURLY_TIMEOUT_SECONDS" if platform == "meta" else "TIKTOK_HOURLY_TIMEOUT_SECONDS", .01)
        responses, delay = [packet(platform, batch)], .05
    elif bad == "cap":
        if platform == "meta":
            responses = [packet(platform, [batch[i]], cursor="next" + str(i)) for i in range(20)]
        else:
            responses = [packet(platform, batch[:1], total_pages=41, total=24)]
    else:
        responses = [packet(platform, batch[:1], total_pages=2, total=24, cursor="same"),
                     packet(platform, batch[1:2], page=2, total_pages=3, total=24, cursor="same")]
    result, calls = await sync(db, monkeypatch, platform, responses, delay=delay)
    report, arbitrary, part, _ = await read(db, platform)
    assert result["status"] == "failed" and result["errors_count"] == 1
    assert not report["complete"] and not arbitrary["complete"] and part["hours_known"] == 0
    assert len(calls) <= (20 if platform == "meta" else 40)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
@pytest.mark.parametrize("bound", ["rows", "bytes", "pagination_type"])
async def test_native_response_bounds_never_materialize_complete_hours(db, monkeypatch, platform, bound):
    batch = rows(platform)
    if bound == "rows":
        batch.append(deepcopy(batch[0]))
    elif bound == "bytes":
        batch[0]["unexpected_provider_blob"] = "x" * (24 * 16 * 1024)
    response = packet(platform, batch)
    if bound == "pagination_type":
        if platform == "meta":
            response["paging"] = []
        else:
            response["data"]["page_info"]["page"] = True
    result, calls = await sync(db, monkeypatch, platform, [response])
    report, arbitrary, part, saved = await read(db, platform)
    assert len(calls) == 1 and result["status"] == "failed"
    assert report["total_spend_sar"] is None and arbitrary["total_spend_sar"] is None
    assert part["hours_known"] == 0 and all(row["spend_native"] is None for row in saved)
    assert all("unexpected_provider_blob" not in row and len(str(row)) < 2048 for row in saved)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["paging_null", "next_null", "next_zero", "next_false",
    "next_list", "next_object", "next_empty", "next_whitespace", "cursors_null",
    "cursors_list", "after_boolean", "after_number", "after_list", "before_number"])
async def test_meta_invalid_typed_paging_never_proves_complete_hours(db, monkeypatch, case):
    batch = rows("meta")
    response = packet("meta", batch)
    invalid_next = {"next_null": None, "next_zero": 0, "next_false": False,
                    "next_list": [], "next_object": {}, "next_empty": "", "next_whitespace": " "}
    if case == "paging_null":
        response["paging"] = None
    elif case in invalid_next:
        response["paging"]["next"] = invalid_next[case]
    elif case.startswith("cursors_"):
        response["paging"]["cursors"] = None if case == "cursors_null" else []
    elif case == "before_number":
        response["paging"]["cursors"] = {"before": 7}
    else:
        response = packet("meta", batch[:12], cursor="page2")
        response["paging"]["cursors"]["after"] = {
            "after_boolean": True, "after_number": 7, "after_list": ["page2"]}[case]
    responses = [response, packet("meta", batch[12:])]
    result, calls = await sync(db, monkeypatch, "meta", responses)
    report, arbitrary, part, saved = await read(db, "meta")
    assert report["complete"] is False and arbitrary["complete"] is False
    assert report["total_spend_sar"] is None and report["remaining_sar"] is None
    assert report["forecast_end_of_day_sar"] is None and part["hours_known"] == 0
    assert result["status"] == "failed" and len(calls) == 1
    assert all(row["spend_native"] is None and row["coverage"]["status"] == "incomplete" for row in saved)


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["paging_absent", "empty_paging", "typed_cursors_only"])
async def test_meta_supported_terminal_shape_keeps_explicit_zero(db, monkeypatch, terminal):
    response = packet("meta", rows("meta"))
    if terminal == "paging_absent":
        response.pop("paging")
    elif terminal == "typed_cursors_only":
        response["paging"]["cursors"] = {"before": "opaque-before", "after": "opaque-after"}
    result, calls = await sync(db, monkeypatch, "meta", [response])
    report, arbitrary, part, _ = await read(db, "meta")
    assert result["status"] == "complete" and len(calls) == 1
    assert report["complete"] and arbitrary["complete"] and part["hours_known"] == 24
    assert report["total_spend_sar"] == arbitrary["total_spend_sar"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
@pytest.mark.parametrize("mutation", ["legacy", "owner", "account", "timezone", "native_timezone", "observation"])
async def test_read_boundary_never_rebinds_legacy_or_current_proof(db, monkeypatch, platform, mutation):
    await sync(db, monkeypatch, platform, [packet(platform, rows(platform))])
    key = {"user_id": OWNER, "hour_index_account_local": 1}
    change = {"legacy": {"$unset": {"coverage": ""}},
              "owner": {"$set": {"user_id": "other-owner"}},
              "account": {"$set": {"ad_account_id": "other-account"}},
              "timezone": {"$set": {"account_timezone": "UTC"}},
              "native_timezone": {"$set": {"timezone": "UTC"}},
              "observation": {"$set": {"observed_at": (CLOCK + timedelta(seconds=30)).isoformat()}}}[mutation]
    if mutation == "native_timezone":
        await db.mezan_integration_accounts_v2.update_one({"user_id": OWNER}, change)
    else:
        await db[PLATFORM_HOURLY_COLLECTION].update_one(key, change)
    report, arbitrary, part, _ = await read(db, platform)
    assert not report["complete"] and not arbitrary["complete"]
    assert report["total_spend_sar"] is None and arbitrary["total_spend_sar"] is None
    assert part["hours_known"] == (0 if mutation == "native_timezone" else 23)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
async def test_riyadh_day_requires_both_native_utc_dates(db, monkeypatch, platform):
    previous = DAY - timedelta(days=1)
    first, second = rows(platform, previous), rows(platform)
    metrics(platform, first[21])["spend"] = "5"
    metrics(platform, second[1])["spend"] = "7"
    await sync(db, monkeypatch, platform, [packet(platform, first)], day=previous, zone="UTC")
    incomplete, _, part, _ = await read(db, platform)
    assert not incomplete["complete"] and part["hours_known"] == 3
    await sync(db, monkeypatch, platform, [packet(platform, second)], zone="UTC")
    report, arbitrary, part, saved = await read(db, platform)
    assert report["complete"] and report["total_spend_sar"] == 12 and part["hours_known"] == 24
    assert arbitrary["total_spend_sar"] == 12 and len(saved) == 48


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "tiktok"])
async def test_observation_before_hour_start_cannot_prove_later_spend(db, monkeypatch, platform):
    before = datetime(2026, 12, 25, 21, 55, tzinfo=timezone.utc)  # Riyadh00:55.
    after = before + timedelta(minutes=10)  # Riyadh01:05,within15m freshness.
    response = packet(platform, rows(platform))
    await sync(db, monkeypatch, platform, [response], clock=before)
    period = {"start": START, "end": START + timedelta(days=1), "now": after,
              "from_date": str(DAY), "to_date": str(DAY)}
    report = await budget_monitor(DecisionDatabase(db, OWNER), OWNER, period, scopes=SCOPES)
    assert report["complete"] is False and report["total_spend_sar"] is None
    future = await db[PLATFORM_HOURLY_COLLECTION].find_one({"user_id": OWNER, "hour_index_account_local": 1})
    assert future["spend_native"] is None and future["coverage"]["status"] == "incomplete"
    assert future["coverage"]["explicit_spend_present"] is True
    # Independently guard a stored pre-hour certificate, not only the producer.
    earlier = {**future["coverage"], "status": "complete", "reason": None}
    await db[PLATFORM_HOURLY_COLLECTION].update_one({"_id": future["_id"]}, {"$set": {
        "spend_native": 0, "spend_sar": 0, "coverage": earlier,
        "observed_at": before.isoformat(), "updated_at": before.isoformat()}})
    report = await budget_monitor(DecisionDatabase(db, OWNER), OWNER, period, scopes=SCOPES)
    assert report["complete"] is False and report["total_spend_sar"] is None
    # A genuine later native observation, after hour1 starts, can qualify it.
    await sync(db, monkeypatch, platform, [response], clock=after)
    report = await budget_monitor(DecisionDatabase(db, OWNER), OWNER, period, scopes=SCOPES)
    part = next(account for group in report["platforms"] for account in group["accounts"]
                if account["platform"] == platform)
    assert report["complete"] and report["total_spend_sar"] == 0 and part["hours_known"] == 2


@pytest.mark.asyncio
async def test_google_shared_writer_default_contract_is_unchanged(db):
    await db.mezan_integration_accounts_v2.insert_one({"user_id": OWNER, "provider": "google_ads",
        "external_account_id": "google1", "ad_account_id": "google1", "currency": "SAR",
        "timezone": "Asia/Riyadh", "connection_provenance": "api_connection", "connection_status": "connected"})
    for hour in range(24):
        await upsert_platform_hour(db, user_id=OWNER, provider="google", ad_account_id="google1", display_name=None,
            day=DAY, hour_index=hour, account_timezone="Asia/Riyadh", currency_native="SAR", spend_native=0,
            fx_rate_to_sar=1, spend_sar=0, source_mode="original-google-contract", observed_at=CLOCK.isoformat())
    report, arbitrary, part, saved = await read(db, "google")
    assert report["complete"] and arbitrary["complete"] and report["total_spend_sar"] == 0
    assert part["hours_known"] == 24 and all("coverage" not in row for row in saved)
    assert all(row["source_only"] is True and row["accounting_eligible"] is False for row in saved)
