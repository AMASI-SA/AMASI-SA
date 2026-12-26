"""Two controlled native-provider scenarios; no source fixes or live HTTP."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import uuid

import httpx
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from integrations_control_center import dashboard_ads_platform_refresh as native
from integrations_control_center.ads_platform_hourly import PLATFORM_HOURLY_COLLECTION
from mezan_mcp.ads_decision_marketing import budget_monitor
from mezan_mcp.ads_decision_sources import DecisionDatabase
from tests.test_google_ads_management import mongo_uri

ROOT = Path(__file__).resolve().parents[2]
assert Path(native.__file__).resolve().is_relative_to(ROOT / "backend")
OWNER = "hourly-probe-owner"
DAY = date(2026, 12, 26)
CLOCK = datetime(2026, 12, 26, 20, 59, 59, tzinfo=timezone.utc)
START = datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
PERIOD = {"start": START, "end": START + timedelta(days=1), "now": CLOCK,
          "from_date": DAY.isoformat(), "to_date": DAY.isoformat(), "timezone": "Asia/Riyadh"}


@pytest_asyncio.fixture
async def db(mongo_uri):
    client = AsyncIOMotorClient(mongo_uri,
        serverSelectionTimeoutMS=1000)
    name = "hourly_completeness_probe_" + uuid.uuid4().hex
    assert name.startswith("hourly_completeness_probe_") and len(name.rsplit("_", 1)[-1]) == 32
    database = client[name]
    await database.command("ping")
    yield database
    await client.drop_database(name)
    client.close()


def meta_row(hour, spend="0"):
    row = {"hourly_stats_aggregated_by_advertiser_time_zone": f"{hour:02d}:00:00 - {hour:02d}:59:59",
        "impressions": "0", "clicks": "0", "actions": [], "account_currency": "SAR", "account_id": "1001",
        "date_start": DAY.isoformat(), "date_stop": DAY.isoformat()}
    if spend is not None:
        row["spend"] = spend
    return row


def tiktok_row(hour, spend="0"):
    metrics = {"impressions": "0", "clicks": "0", "conversion": "0"}
    if spend is not None:
        metrics["spend"] = spend
    return {"dimensions": {"advertiser_id": "2001", "stat_time_hour": f"{DAY} {hour:02d}:00:00"},
            "metrics": metrics}


async def exercise(db, monkeypatch, platform, wire_case):
    aid = "act_1001" if platform == "meta" else "2001"
    account = {"user_id": OWNER, "provider": platform + "_ads", "external_account_id": aid,
        "ad_account_id": aid, "mezan_integration_account_id": "native-" + aid,
        "connection_provenance": "api_connection", "connection_status": "connected",
        "mezan_selected": True, "currency": "SAR", "timezone": "Asia/Riyadh"}
    await db.mezan_integration_accounts_v2.insert_one(account)
    calls, deliveries = [], []
    row = meta_row if platform == "meta" else tiktok_row
    rows = [row(hour) for hour in range(24)]
    if wire_case == "metric_missing":
        rows[1] = row(1, None)
    if wire_case == "page_incomplete":
        rows = [row(0, "10")]

    def provider(request):
        assert request.method == "GET"
        expected_host = "graph.facebook.com" if platform == "meta" else "business-api.tiktok.com"
        assert request.url.host == expected_host
        page2 = request.url.params.get("after") == "probe2" if platform == "meta" else request.url.params.get("page") == "2"
        delivered = [row(1, "20")] if page2 else deepcopy(rows)
        calls.append({"method": request.method, "host": request.url.host, "path": request.url.path,
            "page": request.url.params.get("page"), "after": request.url.params.get("after"),
            "requested_page_size": request.url.params.get("page_size") or request.url.params.get("limit")})
        deliveries.extend(deepcopy(delivered))
        if platform == "meta":
            assert request.url.path.endswith("/act_1001/insights")
            paging = {"next": "https://graph.facebook.com/v22.0/act_1001/insights?after=probe2"} if wire_case == "page_incomplete" and not page2 else {}
            return httpx.Response(200, json={"data": delivered, "paging": paging})
        assert request.url.path.endswith("/report/integrated/get/")
        info = {"page": 2 if page2 else 1,
                "total_page": 2 if wire_case == "page_incomplete" else 1,
                "total_number": 2 if wire_case == "page_incomplete" else 24}
        return httpx.Response(200, json={"code": 0, "data": {"list": delivered, "page_info": info}})

    # Only external prerequisites and clock are fixtures. Native account selection,
    # metric parsing, zero-fill, paging behavior, writer and reader are untouched.
    async def credential(*args):
        assert args[0] is db and args[1] == OWNER
        return "mock-auth-boundary-only"

    module = native.meta if platform == "meta" else native.tiktok
    monkeypatch.setattr(native, platform + "_oauth_configured", lambda: True)
    monkeypatch.setattr(module, platform + "_reporting_enabled", lambda: True)
    monkeypatch.setattr(module, "_credential", credential)
    if platform == "meta":
        monkeypatch.setattr(module, "meta_appsecret_proof", lambda _: "mock-proof-auth-boundary-only")
    monkeypatch.setattr(native, "_utcnow", lambda: CLOCK)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(native.httpx, "AsyncClient",
        lambda **options: real_client(transport=httpx.MockTransport(provider), **options))
    refresh = await (native._refresh_meta_hourly(db, OWNER, DAY) if platform == "meta"
                     else native._refresh_tiktok_hourly(db, OWNER, DAY))
    assert refresh["hourly_rows_saved"] == 24, refresh
    stored = await db[PLATFORM_HOURLY_COLLECTION].find({"user_id": OWNER}, {"_id": 0}).sort("hour_index_account_local", 1).to_list(25)
    before_reader = deepcopy(stored)
    scoped = DecisionDatabase(db, OWNER)
    report = await budget_monitor(scoped, OWNER, PERIOD, scopes=frozenset({"mezan:finance:read"}))
    after_reader = await db[PLATFORM_HOURLY_COLLECTION].find({"user_id": OWNER}, {"_id": 0}).sort("hour_index_account_local", 1).to_list(25)
    assert after_reader == before_reader
    part = next(item for group in report["platforms"] for item in group["accounts"] if item["platform"] == platform)
    explicit = [(i, item.get("spend") if platform == "meta" else item.get("metrics", {}).get("spend")) for i, item in enumerate(deliveries)]
    trace = {"platform": platform, "wire_case": wire_case,
        "source_entrypoint": native.__name__ + "." + ("_refresh_meta_hourly" if platform == "meta" else "_refresh_tiktok_hourly"),
        "native_selected_account_count": 1, "HTTP_calls": calls,
        "delivered_rows": len(deliveries), "delivered_spend_fields": explicit,
        "declared_pending_page": wire_case == "page_incomplete",
        "missing_metric_rows": [index for index, value in explicit if value is None],
        "native_refresh_result": refresh,
        "persisted_rows": len(stored), "persisted_hours": [item["hour_index_account_local"] for item in stored],
        "persisted_hour_1_spend_native": next(item["spend_native"] for item in stored if item["hour_index_account_local"] == 1),
        "persisted_total_native": sum(item["spend_native"] for item in stored),
        "budget_monitor": {key: report.get(key) for key in ["complete", "total_spend_sar", "known_subtotal_sar", "automatic_spend_enforcement", "unknown_is_zero"]},
        "account_part": part, "reader_source_unchanged": True,
        "shared_reader_bytes": scoped.bytes, "shared_reader_rows": scoped.rows,
        "real_flags_env_or_connection_changes": False,
        "fixture_boundaries": ["OAuth configured predicate", "reporting enabled predicate", "credential boundary", "Meta appsecret proof boundary (synthetic)", "UTC clock", "HTTP MockTransport"],
        "target_logic_mocked": False, "provider_or_financial_writes": False,
        "qualification": "Protocol-declared partial/missing metric fixture; not evidence that live API emits it at this <=24-hour cardinality, nor live lost revenue."}
    print(json.dumps(trace, sort_keys=True, default=str))
    assert len(calls) == 1 and refresh["status"] == "complete" and refresh["hourly_rows_saved"] == 24
    assert len(stored) == 24 and part["hours_expected"] == part["hours_known"] == 24
    if wire_case == "explicit_zero_24":
        assert len(deliveries) == 24 and all(value == "0" for _, value in explicit)
        assert report["complete"] is True and report["total_spend_sar"] == 0
    else:
        # Desired fail-closed completeness, measured only after the full native
        # producer→Mongo→public-tool reader trace has been saved above.
        assert report["complete"] is False, "Unexhausted pagination/missing spend was accepted as a complete 24-hour financial observation"


@pytest.mark.asyncio
@pytest.mark.parametrize("wire_case", ["explicit_zero_24", "page_incomplete", "metric_missing"])
async def test_meta_native_hourly_completeness(db, monkeypatch, wire_case):
    await exercise(db, monkeypatch, "meta", wire_case)


@pytest.mark.asyncio
@pytest.mark.parametrize("wire_case", ["explicit_zero_24", "page_incomplete", "metric_missing"])
async def test_tiktok_native_hourly_completeness(db, monkeypatch, wire_case):
    await exercise(db, monkeypatch, "tiktok", wire_case)
