"""Provider-native budget fields through real transport, writer and Mongo reads."""
from copy import deepcopy
from datetime import timedelta

import httpx
import pytest

from snapchat_v2.client import SnapchatV2Client
from snapchat_v2.entities import sync_entities
from mezan_mcp.ads_decision_sources import DecisionDatabase
from mezan_mcp import ads_decision_marketing as marketing
from tests.test_mezan_ai_ads_budget_evidence import (
    CLOCK, OWNER, collect, db, mongo_uri, saved, sources,
)

ACCOUNT = "snapchat-account"


class Tokens:
    async def get_access_token(self, user_id, *, force_refresh=False):
        assert user_id == OWNER and force_refresh is False
        return "mock-native-only"


async def native_catalogue(db, *, campaigns, squads):
    """Use the actual native HTTP decoder and entity writer, without a live URL."""
    # Replace this shared fixture's hand-authored budget seeds with native rows.
    await db[marketing.SNAP_ENTITIES].delete_many({"user_id": OWNER, "ad_account_id": ACCOUNT})
    requests = []
    payloads = {
        "campaigns": ("campaign", deepcopy(campaigns)),
        "adsquads": ("adsquad", deepcopy(squads)),
    }

    def provider(request):
        assert request.method == "GET"
        assert request.url.host == "adsapi.snapchat.com"
        assert request.url.path.startswith("/v1/adaccounts/" + ACCOUNT + "/")
        kind = request.url.path.rsplit("/", 1)[-1]
        assert kind in payloads
        singular, rows = payloads[kind]
        requests.append((request.method, request.url.path))
        return httpx.Response(200, json={"request_status": "SUCCESS",
            kind: [{singular: row} for row in rows], "paging": {}})

    native = SnapchatV2Client(db, OWNER, token_store=Tokens(), now=lambda: CLOCK,
        client_factory=lambda **options: httpx.AsyncClient(
            transport=httpx.MockTransport(provider), **options))
    fetched = {}
    for kind in ("campaign", "ad_squad"):
        page = await native.fetch_entities(ACCOUNT, kind)
        assert page["coverage"]["status"] == "complete"
        assert page["coverage"]["expected_requests"] == page["coverage"]["completed_requests"] == 1
        await sync_entities(db, user_id=OWNER, ad_account_id=ACCOUNT, entity_type=kind,
            rows=page["rows"], sync_run_id="native-budget-test-cycle", now=CLOCK)
        fetched[kind] = page["rows"]
    assert len(requests) == native.provider_calls == 2
    return fetched


async def read_without_admission(db, *, with_report=False, expected_spend=4760):
    before = await saved(db)
    result = await collect(db)
    assert await saved(db) == before
    assert result.evidence is None
    report = result.diagnostics
    assert report["committed_remaining_sar"] is None and report["reporting_lag_buffer_sar"] is None
    assert report["commitments_complete"] is report["reporting_lag_complete"] is False
    assert report["hard_spend_cap_guaranteed"] is report["execution_authority_granted"] is False
    assert report["provider_writes"] is report["financial_writes"] is report["refresh_queued"] is False
    assert report["actual_spend_sar"] == expected_spend
    assert report["source_read_budget"]["bytes"] <= 16 * 1024 * 1024
    assert report["source_read_budget"]["rows"] <= 20000
    items = [row for row in report["individual_budget_observations"]["items"]
             if row["platform"] == "snapchat"]
    assert all(row["configured_limit_only"] is True and row["authority_eligible"] is False for row in items)
    return report if with_report else items


@pytest.mark.asyncio
async def test_campaign_native_lifetime_spend_cap_survives_real_projection(db):
    await sources(db)
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE",
                    "lifetime_spend_cap_micro": 125000000}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign",
                 "status": "ACTIVE", "daily_budget_micro": 7000000}])
    raw = await db[marketing.SNAP_ENTITIES].find_one({"external_id": "native-campaign"})
    assert raw["raw"]["lifetime_spend_cap_micro"] == 125000000
    # Real DecisionDatabase + Mongo dotted projections, never an in-memory row fake.
    scoped = DecisionDatabase(db, OWNER)
    projected = await scoped[marketing.SNAP_ENTITIES].find_one({
        "user_id": OWNER, "ad_account_id": ACCOUNT, "external_id": "native-campaign"})
    assert (projected.get("raw") or {}).get("lifetime_spend_cap_micro") == 125000000
    observations = await read_without_admission(db)
    campaign = [row for row in observations if row["entity_id"] == "native-campaign"]
    assert [(row["budget_mode"], row["amount_native"]) for row in campaign] == [("lifetime", 125)]


@pytest.mark.asyncio
async def test_adsquad_native_lifetime_budget_survives_http_writer_and_collector(db):
    await sources(db)
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "daily_budget_micro": 11000000}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign",
                 "status": "ACTIVE", "lifetime_budget_micro": 30000000}])
    raw = await db[marketing.SNAP_ENTITIES].find_one({"external_id": "native-squad"})
    assert raw["raw"].get("lifetime_budget_micro") == 30000000
    observations = await read_without_admission(db)
    squad = [row for row in observations if row["entity_id"] == "native-squad"]
    assert [(row["budget_mode"], row["amount_native"]) for row in squad] == [("lifetime", 30)]


@pytest.mark.asyncio
async def test_daily_lifetime_and_parent_child_limits_are_individual_observations(db):
    await sources(db)
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE",
                    "daily_budget_micro": 11000000, "lifetime_spend_cap_micro": 125000000}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE",
                 "daily_budget_micro": 7000000, "lifetime_budget_micro": 30000000}])
    observations = await read_without_admission(db)
    assert {(row["level"], row["budget_mode"], row["amount_native"]) for row in observations} == {
        ("campaign", "daily", 11), ("campaign", "lifetime", 125),
        ("ad_squad", "daily", 7), ("ad_squad", "lifetime", 30)}
    assert {(row["level"], row["budget_mode"], row["native_limit_field"]) for row in observations} == {
        ("campaign", "daily", "daily_budget_micro"),
        ("campaign", "lifetime", "lifetime_spend_cap_micro"),
        ("ad_squad", "daily", "daily_budget_micro"),
        ("ad_squad", "lifetime", "lifetime_budget_micro")}


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["campaign", "ad_squad"])
@pytest.mark.parametrize("value", [None, False, True, -1000000, "NaN", "Infinity", "not-money"])
async def test_native_missing_or_invalid_lifetime_value_is_unknown(db, level, value):
    await sources(db)
    campaign = {"id": "native-campaign", "status": "ACTIVE"}
    squad = {"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE"}
    target, other = (campaign, squad) if level == "campaign" else (squad, campaign)
    target["lifetime_spend_cap_micro" if level == "campaign" else "lifetime_budget_micro"] = value
    other["daily_budget_micro"] = 11000000
    await native_catalogue(db, campaigns=[campaign], squads=[squad])
    items = [row for row in await read_without_admission(db) if row["level"] == level]
    assert len(items) == 1
    assert items[0]["amount_native"] is items[0]["amount_sar"] is None
    assert items[0]["budget_mode"] == ("unknown" if value is None else "lifetime")


@pytest.mark.asyncio
async def test_explicit_native_zero_is_distinct_from_absent_limits(db):
    await sources(db)
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "lifetime_spend_cap_micro": 0}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign",
                 "status": "ACTIVE", "lifetime_budget_micro": 0}])
    items = await read_without_admission(db)
    assert len(items) == 2
    assert all(row["amount_native"] == row["amount_sar"] == 0 and row["budget_mode"] == "lifetime" for row in items)


@pytest.mark.asyncio
async def test_lifetime_names_from_the_wrong_entity_type_are_not_promoted(db):
    await sources(db)
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "lifetime_budget_micro": 999000000}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE",
                 "lifetime_spend_cap_micro": 888000000}])
    items = await read_without_admission(db)
    assert len(items) == 2
    assert all(row["amount_native"] is None and row["budget_mode"] == "unknown"
               and row["native_limit_field"] is None for row in items)


@pytest.mark.asyncio
async def test_native_budget_projection_excludes_other_owner_and_account(db):
    await sources(db)
    fetched = await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "lifetime_spend_cap_micro": 125000000}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE",
                 "lifetime_budget_micro": 30000000}])
    foreign = deepcopy(fetched["campaign"])
    foreign[0]["raw"]["lifetime_spend_cap_micro"] = 900000000000
    for user, account in (("other-test-owner", ACCOUNT), (OWNER, "other-test-account")):
        await sync_entities(db, user_id=user, ad_account_id=account, entity_type="campaign",
            rows=foreign, sync_run_id="foreign-native-test-cycle", now=CLOCK)
    items = await read_without_admission(db)
    assert len(items) == 2
    assert all(row["account_id"] == ACCOUNT for row in items)
    assert {row["amount_native"] for row in items} == {125, 30}


@pytest.mark.asyncio
@pytest.mark.parametrize("rate", [None, "4.20"])
async def test_native_budget_currency_uses_only_its_explicit_account_fx(db, rate):
    await sources(db)
    await db[marketing.ACCOUNTS].update_one({"user_id": OWNER, "ad_account_id": ACCOUNT},
        {"$set": {"currency": "USD"}})
    await db[marketing.SNAP_HOURS].update_many({"user_id": OWNER, "ad_account_id": ACCOUNT},
        {"$set": {"currency": "USD"}})
    if rate is not None:
        await db[marketing.FX].insert_one({"user_id": OWNER,
            "mezan_integration_account_id": "native-" + ACCOUNT,
            "native_currency": "USD", "exchange_rate_to_sar": rate, "updated_at": CLOCK})
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "lifetime_spend_cap_micro": 125000000}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE",
                 "lifetime_budget_micro": 30000000}])
    items = await read_without_admission(db, expected_spend=None if rate is None else 7000)
    assert {row["amount_native"] for row in items} == {125, 30}
    assert all(row["currency"] == "USD" for row in items)
    assert {row["amount_sar"] for row in items} == ({None} if rate is None else {525, 126})


@pytest.mark.asyncio
async def test_budget_field_preservation_does_not_expand_the_raw_payload_whitelist(db):
    await sources(db)
    rows = await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "lifetime_spend_cap_micro": 125000000,
                    "access_token": "mock-private-extra", "private_probe": "must-not-survive"}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE",
                 "lifetime_budget_micro": 30000000, "private_probe": "must-not-survive"}])
    assert rows["campaign"][0]["raw"] == {"lifetime_spend_cap_micro": 125000000}
    assert rows["ad_squad"][0]["raw"] == {"lifetime_budget_micro": 30000000}
    assert len(await read_without_admission(db)) == 2


@pytest.mark.asyncio
async def test_budget_observations_retain_native_schedule_and_source_time(db):
    await sources(db)
    start, end = CLOCK + timedelta(hours=1), CLOCK - timedelta(hours=1)
    await native_catalogue(db,
        campaigns=[{"id": "native-campaign", "status": "ACTIVE", "lifetime_spend_cap_micro": 125000000,
                    "start_time": start.isoformat()}],
        squads=[{"id": "native-squad", "campaign_id": "native-campaign", "status": "ACTIVE",
                 "lifetime_budget_micro": 30000000, "end_time": end.isoformat()}])
    items = {row["level"]: row for row in await read_without_admission(db)}
    assert items["campaign"]["schedule_state"] == "scheduled"
    assert items["campaign"]["starts_at"] == start.isoformat()
    assert items["ad_squad"]["schedule_state"] == "ended"
    assert items["ad_squad"]["ends_at"] == end.isoformat()
    assert all(row["observed_at"] == CLOCK.isoformat() and row["current"] is True for row in items.values())


@pytest.mark.asyncio
async def test_separate_limits_keep_existing_response_capacity_and_admission_denial(db):
    await sources(db)
    campaigns = [{"id": "native-campaign-" + str(index), "status": "ACTIVE",
                  "daily_budget_micro": 11000000, "lifetime_spend_cap_micro": 125000000}
                 for index in range(51)]
    await native_catalogue(db, campaigns=campaigns,
        squads=[{"id": "native-squad", "campaign_id": campaigns[0]["id"],
                 "status": "ACTIVE", "lifetime_budget_micro": 30000000}])
    report = await read_without_admission(db, with_report=True)
    assert len(report["individual_budget_observations"]["items"]) == 100
    assert report["individual_budget_observations"]["complete"] is False
