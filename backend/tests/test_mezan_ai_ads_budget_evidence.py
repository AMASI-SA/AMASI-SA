"""Real saved-source budget collection; current native formats cannot admit ads."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import uuid

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from mezan_mcp import ai_ads_authority as authority, finance_read
from mezan_mcp import ads_decision_marketing as marketing
from mezan_mcp.security import Principal
import mezan_ai_ads_budget_evidence as collector

OWNER = "collector-owner"
CLOCK = datetime(2026, 12, 26, 3, 30, tzinfo=timezone.utc)
START = datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
RELEASE = {"release_id": "rg5-" + "a" * 64, "source_git_sha": "b" * 40, "protocol_version": 5}
PRINCIPAL = Principal("collector-subject", OWNER, frozenset({"mezan:read", finance_read.SCOPE}))


@pytest_asyncio.fixture
async def db(mongo_uri, monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", "https://collector.example.test/")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1,
        "issuer": "https://collector.example.test/", "subject": PRINCIPAL.subject,
        "tenant_id": OWNER, "actor_id": OWNER, "enabled": True}))
    monkeypatch.setattr(finance_read, "release_identity", lambda: dict(RELEASE))
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "ai_ads_budget_evidence_test_" + uuid.uuid4().hex
    data = client[name]
    await data.users.insert_one({"id": OWNER, "role": "owner"})
    draft = await authority.prepare_policy(data, OWNER, OWNER, {"request_id": "collector-native-policy", "expected_revision": 0,
        "daily_cap_sar": "15000", "expires_at": (CLOCK + timedelta(days=7)).isoformat(), "grants": []}, now=CLOCK)
    status = await authority.configure_from_draft(data, OWNER, OWNER, draft["draft_id"], draft["digest"], expected_revision=0, now=CLOCK)
    assert status["revision"] == 1 and status["effective_enabled"] is False
    yield data
    await client.drop_database(name)
    client.close()


async def sources(db, *, amount=100):
    for platform in ("snapchat", "tiktok", "meta", "google"):
        aid = platform + "-account"
        currency = "USD" if platform == "meta" else "SAR"
        await db[marketing.ACCOUNTS].insert_one({"user_id": OWNER, "provider": platform + "_ads",
            "ad_account_id": aid, "external_account_id": aid, "mezan_integration_account_id": "native-" + aid,
            "currency": currency, "timezone": "Asia/Riyadh", "connection_provenance": "api_connection", "connection_status": "connected"})
        for index in range(7):
            row = {"user_id": OWNER, "ad_account_id": aid, "spend_native": amount}
            point = START + timedelta(hours=index)
            if platform == "snapchat":
                row.update(entity_type="ad_account", hour_start_utc=point, currency=currency, updated_at=CLOCK.isoformat(),
                    action_report_time="conversion", attribution_key=marketing.SNAP_ATTRIBUTION_KEY, coverage={"status": "complete"})
                await db[marketing.SNAP_HOURS].insert_one(row)
            else:
                row.update(provider=platform, hour_start_utc=point.isoformat(timespec="seconds"),
                    account_timezone="Asia/Riyadh", currency_native=currency, observed_at=CLOCK.isoformat())
                if platform in {"meta", "tiktok"}:
                    row["coverage"] = {"version": 1, "status": "complete", "complete_response": True,
                        "explicit_spend_present": True, "provider_row_count": 1, "provider": platform,
                        "ad_account_id": aid, "hour_start_utc": row["hour_start_utc"],
                        "account_timezone": "Asia/Riyadh", "currency_native": currency,
                        "observed_at": CLOCK.isoformat()}
                await db[marketing.HOURS].insert_one(row)
    await db[marketing.FX].insert_one({"user_id": OWNER, "mezan_integration_account_id": "native-meta-account",
        "native_currency": "USD", "exchange_rate_to_sar": "3.80", "updated_at": CLOCK})
    await db[marketing.SNAP_ENTITIES].insert_many([{"user_id": OWNER, "ad_account_id": "snapchat-account", "entity_type": kind,
        "external_id": kind + "-1", "active": True, "status": "ACTIVE", "updated_at": CLOCK.isoformat(),
        "raw": {"daily_budget_micro": amount * 10000000}} for kind in ("campaign", "ad_squad")])
    await db[marketing.META_CAMPAIGNS].insert_one({"user_id": OWNER, "ad_account_id": "meta-account", "campaign_id": "meta-campaign",
        "date": "2026-12-26", "daily_budget_native": amount * 10, "currency_native": "USD", "status": "ACTIVE", "observed_at": CLOCK.isoformat()})
    await db[marketing.TIKTOK_ENTITIES].insert_many([{"user_id": OWNER, "ad_account_id": "tiktok-account", "entity_type": kind,
        "complete": True, "observed_at": CLOCK.isoformat(), "entities": [{"entity_id": kind + "-1", "status": "STATUS_ENABLE",
            "budget_native": amount * 10, "budget_mode": "BUDGET_MODE_DAY"}]} for kind in ("campaign", "adgroup")])


async def collect(db, **changes):
    return await collector.collect_budget_evidence(db, PRINCIPAL, expected_policy_revision=1, clock=CLOCK, **changes)


async def saved(db):
    return {name: await db[name].find({}).to_list(None) for name in await db.list_collection_names()}


@pytest.mark.asyncio
async def test_collects_real_all_platform_spend_and_fx_but_does_not_mint_commitment_proof(db):
    await sources(db)
    before = await saved(db)
    result = await collect(db)
    report = result.diagnostics
    assert result.evidence is None
    assert report["status"] == "blocked_native_commitment_and_lag_proof" and report["activation_goal_complete"] is False
    assert report["day"] == "2026-12-26" and report["actual_spend_sar"] == 4760
    assert report["spend_coverage_complete"] is True and report["fx_complete"] is True
    assert report["policy_revision"] == 1 and report["policy_daily_cap_sar"] == 15000
    assert len(report["expected_accounts"]) == 4
    assert report["committed_remaining_sar"] is None and report["reporting_lag_buffer_sar"] is None
    assert report["hard_spend_cap_guaranteed"] is False and report["execution_authority_granted"] is False
    assert await saved(db) == before
    assert report["source_read_budget"]["bytes"] <= 16 * 1024 * 1024 and report["source_read_budget"]["rows"] <= 20000
    assert {item["platform"] for item in report["platform_source_gaps"]} == {"snapchat", "tiktok", "meta", "google"}


@pytest.mark.asyncio
async def test_nested_and_lifetime_budget_observations_are_never_summed_as_commitments(db):
    await sources(db)
    await db[marketing.SNAP_ENTITIES].update_one({"entity_type": "campaign"}, {"$unset": {"raw.daily_budget_micro": ""}, "$set": {"raw.lifetime_spend_cap_micro": 999000000000}})
    # A child-level performance row must not be counted beside account spend.
    await db[marketing.SNAP_HOURS].insert_one({"user_id": OWNER, "ad_account_id": "snapchat-account", "entity_type": "ad_squad",
        "hour_start_utc": START, "spend_native": 900000, "currency": "SAR", "action_report_time": "conversion", "attribution_key": marketing.SNAP_ATTRIBUTION_KEY})
    result = await collect(db)
    assert result.diagnostics["actual_spend_sar"] == 4760
    observations = result.diagnostics["individual_budget_observations"]["items"]
    assert any(item["budget_mode"] == "lifetime" and item["level"] == "campaign" for item in observations)
    assert any(item["level"] == "ad_squad" for item in observations)
    assert result.evidence is None and result.diagnostics["committed_remaining_sar"] is None


@pytest.mark.asyncio
async def test_missing_accounts_and_missing_foreign_fx_are_unknown_not_zero_or_peg(db):
    empty = await collect(db)
    assert empty.evidence is None and empty.diagnostics["actual_spend_sar"] is None and empty.diagnostics["known_spend_subtotal_sar"] is None
    await sources(db)
    await db[marketing.FX].delete_many({})
    result = await collect(db)
    assert result.evidence is None and result.diagnostics["actual_spend_sar"] is None
    assert result.diagnostics["known_spend_subtotal_sar"] == 2100
    assert result.diagnostics["fx_complete"] is False
    meta = next(item for item in result.diagnostics["fx"] if item["platform"] == "meta")
    assert meta["rate_to_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["stale_spend", "future_spend", "stale_fx", "missing_hour", "duplicate_account", "disconnected"])
async def test_incomplete_or_old_native_sources_cannot_support_admission(db, mutation):
    await sources(db)
    if mutation in {"stale_spend", "future_spend"}:
        stamp = CLOCK + timedelta(minutes=1) if mutation == "future_spend" else CLOCK - timedelta(minutes=2)
        await db[marketing.HOURS].update_many({}, {"$set": {"observed_at": stamp.isoformat()}})
        await db[marketing.SNAP_HOURS].update_many({}, {"$set": {"updated_at": stamp.isoformat()}})
    elif mutation == "stale_fx":
        await db[marketing.FX].update_many({}, {"$set": {"updated_at": CLOCK - timedelta(minutes=2)}})
    elif mutation == "missing_hour":
        await db[marketing.HOURS].delete_one({"provider": "meta"})
    elif mutation == "duplicate_account":
        row = await db[marketing.ACCOUNTS].find_one({"provider": "meta_ads"}, {"_id": 0})
        await db[marketing.ACCOUNTS].insert_one(row)
    else:
        await db[marketing.ACCOUNTS].update_one({"provider": "meta_ads"}, {"$set": {"connection_status": "disconnected"}})
    result = await collect(db)
    assert result.evidence is None and result.diagnostics["actual_spend_sar"] is None
    assert result.diagnostics["blocked_reasons"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["owner", "policy", "account", "fx", "release"])
async def test_live_revocation_and_source_changes_after_snapshot_deny_output(db, monkeypatch, mutation):
    await sources(db)
    native = marketing.budget_monitor
    async def source_then_change(*args, **kwargs):
        result = await native(*args, **kwargs)
        if mutation == "owner":
            await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
        elif mutation == "policy":
            await db[authority.CONTROLS].update_one({"user_id": OWNER}, {"$inc": {"revision": 1}})
        elif mutation == "account":
            await db[marketing.ACCOUNTS].update_one({"provider": "google_ads"}, {"$set": {"connection_status": "disconnected"}})
        elif mutation == "fx":
            await db[marketing.FX].update_one({}, {"$set": {"exchange_rate_to_sar": "4.20"}})
        else:
            monkeypatch.setattr(finance_read, "release_identity", lambda: {**RELEASE, "source_git_sha": "c" * 40})
        return result
    monkeypatch.setattr(marketing, "budget_monitor", source_then_change)
    with pytest.raises(HTTPException) as captured:
        await collect(db)
    assert captured.value.status_code == (403 if mutation == "owner" else 409)


@pytest.mark.asyncio
async def test_explicit_zero_spend_and_forged_complete_fields_still_do_not_supply_native_bounds(db):
    await sources(db, amount=0)
    await db[marketing.HOURS].update_many({}, {"$set": {"commitments_complete": True, "reporting_lag_buffer_sar": 0, "committed_remaining_sar": 0}})
    await db[marketing.TIKTOK_ENTITIES].update_many({}, {"$set": {"commitments_complete": True, "reporting_lag_complete": True}})
    result = await collect(db)
    assert result.diagnostics["actual_spend_sar"] == 0 and result.diagnostics["known_spend_subtotal_sar"] == 0
    assert result.evidence is None and result.diagnostics["commitments_complete"] is False
    assert result.diagnostics["reporting_lag_buffer_sar"] is None


@pytest.mark.asyncio
async def test_wrong_owner_revision_and_naive_clock_are_rejected(db):
    wrong = Principal("collector-subject", "foreign-owner", PRINCIPAL.scopes)
    with pytest.raises(HTTPException) as captured:
        await collector.collect_budget_evidence(db, wrong, expected_policy_revision=1, clock=CLOCK)
    assert captured.value.status_code == 403
    with pytest.raises(HTTPException) as captured:
        await collector.collect_budget_evidence(db, PRINCIPAL, expected_policy_revision=0, clock=CLOCK)
    assert captured.value.status_code == 409
    with pytest.raises(ValueError, match="aware"):
        await collector.collect_budget_evidence(db, PRINCIPAL, expected_policy_revision=1, clock=CLOCK.replace(tzinfo=None))


@pytest.mark.asyncio
async def test_source_digest_is_stable_for_same_saved_evidence_and_excludes_private_metadata(db):
    await sources(db)
    await db[marketing.ACCOUNTS].update_many({}, {"$set": {"access_token": "private-access", "customer_email": "buyer@example.test"}})
    one = await collect(db)
    two = await collect(db)
    assert one.diagnostics["source_digest"] == two.diagnostics["source_digest"]
    assert "private-access" not in repr(one) and "buyer@example.test" not in repr(one)
    assert len(json.dumps(one.diagnostics, allow_nan=False).encode()) <= 512 * 1024


@pytest.mark.asyncio
async def test_a_fresh_older_hour_cannot_hide_stale_current_hour_in_admission_witness(db):
    await sources(db)
    await db[marketing.HOURS].update_one({"provider": "meta", "hour_start_utc": (START + timedelta(hours=6)).isoformat(timespec="seconds")},
        {"$set": {"observed_at": (CLOCK - timedelta(minutes=2)).isoformat(),
                  "coverage.observed_at": (CLOCK - timedelta(minutes=2)).isoformat()}})
    result = await collect(db)
    assert result.diagnostics["spend_coverage_complete"] is True  # Native monitor's broad freshness is 15m.
    assert result.diagnostics["spend_observation_fresh_for_admission"] is False
    assert result.diagnostics["known_spend_subtotal_sar"] == 4760
    assert result.diagnostics["actual_spend_sar"] is None and result.evidence is None


@pytest.mark.asyncio
async def test_missing_native_policy_is_explicit_and_cannot_be_inferred_from_daily_cap_default(db):
    await sources(db)
    await db[authority.CONTROLS].delete_many({})
    result = await collector.collect_budget_evidence(db, PRINCIPAL, expected_policy_revision=0, clock=CLOCK)
    assert result.evidence is None and result.diagnostics["policy_present"] is False
    assert result.diagnostics["policy_revision"] is None and result.diagnostics["policy_daily_cap_sar"] is None
    assert "native_policy_not_configured" in result.diagnostics["blocked_reasons"]


@pytest.mark.asyncio
async def test_shared_read_capacity_denial_is_not_swallowed_as_a_usable_partial_witness(db, monkeypatch):
    from mezan_mcp import ads_decision_sources
    await sources(db)
    before = await saved(db)
    monkeypatch.setattr(ads_decision_sources, "MAX_BYTES", 1)
    with pytest.raises(HTTPException) as captured:
        await collect(db)
    assert captured.value.status_code == 503 and captured.value.detail["code"].endswith("source_capacity")
    assert await saved(db) == before


@pytest.mark.asyncio
async def test_account_and_gap_lists_over_one_hundred_are_not_silently_truncated(db):
    await db[marketing.ACCOUNTS].insert_many([{"user_id": OWNER, "provider": "google_ads", "external_account_id": f"google-account-{index}",
        "ad_account_id": f"google-account-{index}", "mezan_integration_account_id": f"native-{index}", "connection_status": "connected",
        "connection_provenance": "api_connection", "currency": "SAR", "timezone": "Asia/Riyadh"} for index in range(110)])
    result = await collect(db)
    assert result.evidence is None and len(result.diagnostics["expected_accounts"]) == 110
    assert len(result.diagnostics["fx"]) == 110
    assert len(result.diagnostics["individual_budget_observations"]["gaps"]) == 110
