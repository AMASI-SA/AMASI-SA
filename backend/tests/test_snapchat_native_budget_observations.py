"""Provider-native budget fields through real transport, writer and Mongo reads."""
from copy import deepcopy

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


async def read_without_admission(db):
    before = await saved(db)
    result = await collect(db)
    assert await saved(db) == before
    assert result.evidence is None
    report = result.diagnostics
    assert report["committed_remaining_sar"] is None and report["reporting_lag_buffer_sar"] is None
    assert report["commitments_complete"] is report["reporting_lag_complete"] is False
    assert report["hard_spend_cap_guaranteed"] is report["execution_authority_granted"] is False
    assert report["provider_writes"] is report["financial_writes"] is report["refresh_queued"] is False
    assert report["actual_spend_sar"] == 4760
    assert report["source_read_budget"]["bytes"] <= 16 * 1024 * 1024
    assert report["source_read_budget"]["rows"] <= 20000
    return [row for row in report["individual_budget_observations"]["items"]
            if row["platform"] == "snapchat"]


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
