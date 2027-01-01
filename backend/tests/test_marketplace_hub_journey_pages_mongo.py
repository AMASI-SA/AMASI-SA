"""Actual disposable Mongo proof for overlapped pages and held replacement claims."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS
from marketplace_hub.proposals import POOLS, ProposalStore, ZERO_EFFECTS
from marketplace_hub.readonly import CONNECTIONS
from test_marketplace_hub_mongo import marketplace_mongo_uri
from test_marketplace_hub_journey_pages import SELLER, binding, line, order, page, prepare

OWNER, POOL = "synthetic-pages-owner", "synthetic-pages-pool"
CHECKPOINTS = "synthetic_journey_pages_test_checkpoints"
PROTECTED = ("orders", "orders_v2", "mezan_inventory_reservations_v2", "mezan_component_consumption_units_v1",
             "warehouse_locations", "journal_entries", "salla_tokens", "erp_outbox", "qoyod_invoices")


@pytest_asyncio.fixture
async def page_workspace(marketplace_mongo_uri):
    client = AsyncIOMotorClient(marketplace_mongo_uri, serverSelectionTimeoutMS=3000)
    name = "marketplace_hub_synthetic_jp_" + uuid4().hex
    assert len(name.encode("utf-8")) <= 63
    db = client[name]
    assert isinstance(db, AsyncIOMotorDatabase)
    for collection in PROTECTED:
        await db[collection].insert_one({"_id": "synthetic-pages-protected", "version": 1})
    before = {collection: await db[collection].find({}).to_list(length=10) for collection in PROTECTED}
    await ProposalStore(db).seed_pool(OWNER, POOL, {
        "synthetic": True, "source": "synthetic_single_balance_authority", "generation": "synthetic-pages-v1",
        "warehouse_id": "SYN-PAGES-WAREHOUSE", "available": {f"SYN-PAGES-{color}": 50 for color in ("BLUE", "RED", "GREEN")},
    })
    try:
        yield marketplace_mongo_uri, name, db
    finally:
        try:
            for collection, expected in before.items():
                assert await db[collection].find({}).to_list(length=10) == expected
            assert CONNECTIONS not in await db.list_collection_names()
            assert set(await db.list_collection_names()) <= {*PROTECTED, POOLS, CHECKPOINTS}
        finally:
            await client.drop_database(name)
            client.close()


def resources(result):
    return {row["component_sku"]: row for row in result["resources"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("status", ["confirmed", "partially_shipped"])
async def test_real_overlapping_page_restart_replay_keeps_two_units_and_twenty_four(page_workspace, channel, status):
    uri, name, db = page_workspace
    first_page = page(channel, [order(channel, status=status, lines=[line(channel, shipped=int(status == "partially_shipped"))])])
    second_page = deepcopy(first_page)
    second_page["observed_at"] = "2026-12-31T12:00:00Z"
    second_page["records"][0]["lines"][0]["options"].reverse()
    initial = prepare(channel, first_page["records"])
    first = await ProposalStore(db).propose(OWNER, POOL, initial["allocator_requests"][0])
    assert first["outcome"] == "allocated"
    expected_claim = 1 if status == "partially_shipped" else 2
    assert resources(first)["SYN-PAGES-BLUE"]["proposed_units"] == expected_claim
    await db[CHECKPOINTS].insert_one({"_id": "synthetic-page-run", "channel": channel, "seller_id": SELLER,
        "pages": [first_page, second_page], "synthetic": True})
    restarted_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    try:
        restarted = restarted_client[name]
        saved = await restarted[CHECKPOINTS].find_one({"_id": "synthetic-page-run"})
        rows = [row for saved_page in saved["pages"] for row in saved_page["records"]]
        resumed = prepare(saved["channel"], rows, seller=saved["seller_id"])
        assert resumed["summary"]["units"] == 2 and resumed["summary"]["listed_gross"] == "24.00"
        assert len(resumed["allocator_requests"]) == 1
        assert resumed["allocator_requests"] == initial["allocator_requests"]
        replay = await ProposalStore(restarted).propose(OWNER, POOL, resumed["allocator_requests"][0])
        assert replay["outcome"] == "duplicate" and replay["revision"] == first["revision"]
        assert resources(replay)["SYN-PAGES-BLUE"]["proposed_units"] == expected_claim
        assert replay["effects"] == ZERO_EFFECTS
        stored = await restarted[POOLS].find_one({})
        assert len(stored["orders"]) == len(stored["receipts"]) == 1
    finally:
        restarted_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_conflicted_overlap_preserves_prior_claim_and_independent_order_after_restart(page_workspace, channel):
    uri, name, db = page_workspace
    baseline = order(channel)
    first = await ProposalStore(db).propose(OWNER, POOL, prepare(channel, [baseline])["allocator_requests"][0])
    changed = deepcopy(baseline)
    changed["lines"][0]["quantity"] = 3
    independent = order(channel, order_id="SYN-PAGES-INDEPENDENT", lines=[line(channel, color="red")])
    pages = [page(channel, [baseline]), page(channel, [changed, independent])]
    await db[CHECKPOINTS].insert_one({"_id": "synthetic-conflict-run", "channel": channel, "pages": pages, "synthetic": True})
    restarted_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    try:
        restarted = restarted_client[name]
        checkpoint = await restarted[CHECKPOINTS].find_one({"_id": "synthetic-conflict-run"})
        prepared = prepare(channel, [row for saved in checkpoint["pages"] for row in saved["records"]], revision=2)
        assert prepared["summary"]["units"] is prepared["summary"]["listed_gross"] is None
        assert prepared["summary"]["known_units_subtotal"] == 2
        assert prepared["summary"]["known_listed_gross_subtotal"] == "24.00"
        requests = {request["external_order_id"]: request for request in prepared["allocator_requests"]}
        assert len(requests) == 2
        assert requests[baseline["external_order_id"]]["match_status"] == "held"
        assert requests[baseline["external_order_id"]]["demands"] == []
        outcomes = await asyncio.gather(*(ProposalStore(restarted).propose(OWNER, POOL, request) for request in requests.values()))
        held = next(value for value in outcomes if value["order"]["external_order_id"] == baseline["external_order_id"])
        assert held["outcome"] == "held" and held["order"]["capacity_held"] is True
        assert held["order"]["claim_demands"] == first["order"]["claim_demands"]
        assert held["order"]["synthetic_revision"] == 2
        final = await ProposalStore(restarted).overview(OWNER, POOL)
        assert resources(final)["SYN-PAGES-BLUE"]["proposed_units"] == 2
        assert resources(final)["SYN-PAGES-RED"]["proposed_units"] == 2
        previous_revision = final["revision"]
        reordered = prepare(channel, list(reversed([row for saved in checkpoint["pages"] for row in saved["records"]])), revision=2)
        assert {request["external_order_id"]: request for request in reordered["allocator_requests"]} == requests
    finally:
        restarted_client.close()
    last_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    try:
        for request in requests.values():
            replay = await ProposalStore(last_client[name]).propose(OWNER, POOL, request)
            assert replay["outcome"] == "duplicate" and replay["revision"] == previous_revision
        assert resources(replay)["SYN-PAGES-BLUE"]["remaining_units"] == 48
        assert replay["effects"] == ZERO_EFFECTS
    finally:
        last_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_partial_cancel_with_one_unknown_option_quarantines_whole_prior_claim(page_workspace, channel):
    uri, name, db = page_workspace
    bindings = [binding(channel), binding(channel, sku="SYN-PAGES-SECOND-SKU", color="red"),
                binding(channel, sku="SYN-PAGES-INDEPENDENT-SKU", color="green")]
    baseline = order(channel, lines=[line(channel, quantity=1),
        line(channel, line_id="SYN-PAGES-SECOND", sku="SYN-PAGES-SECOND-SKU", color="red", quantity=2)])
    initial = prepare(channel, [baseline], mappings=bindings)
    first = await ProposalStore(db).propose(OWNER, POOL, initial["allocator_requests"][0])
    assert first["outcome"] == "allocated"
    changed = deepcopy(baseline)
    changed["lines"][1]["cancelled_quantity"] = 1
    changed["lines"][1]["options"] = None
    independent = order(channel, order_id="SYN-PAGES-INDEPENDENT", lines=[
        line(channel, sku="SYN-PAGES-INDEPENDENT-SKU", color="green")])
    await db[CHECKPOINTS].insert_one({"_id": "synthetic-partial-unknown", "records": [changed, independent], "synthetic": True})
    restarted_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    try:
        restarted = restarted_client[name]
        checkpoint = await restarted[CHECKPOINTS].find_one({"_id": "synthetic-partial-unknown"})
        prepared = prepare(channel, checkpoint["records"], revision=2, mappings=bindings)
        affected = next(row for row in prepared["orders"] if row["external_order_id"] == baseline["external_order_id"])
        assert affected["lifecycle"]["known"] is True
        assert affected["match_status"] == "held"
        assert affected["impact"]["inventory"]["known"] is False
        assert affected["impact"]["inventory"]["requirements"] == [{"component_sku": "SYN-PAGES-BLUE", "required_units": 1}]
        assert affected["impact"]["settlement"]["known"] is False
        requests = {value["external_order_id"]: value for value in prepared["allocator_requests"]}
        affected_request = requests[baseline["external_order_id"]]
        assert affected_request["match_status"] == "held" and affected_request["demands"] == []
        held = await ProposalStore(restarted).propose(OWNER, POOL, affected_request)
        assert held["outcome"] == "held" and held["order"]["capacity_held"] is True
        assert held["order"]["claim_demands"] == first["order"]["claim_demands"]
        assert held["order"]["synthetic_revision"] == 2
        accepted = await ProposalStore(restarted).propose(OWNER, POOL, requests[independent["external_order_id"]])
        assert accepted["outcome"] == "allocated"
        assert resources(accepted)["SYN-PAGES-BLUE"]["proposed_units"] == 1
        assert resources(accepted)["SYN-PAGES-RED"]["proposed_units"] == 2
        assert resources(accepted)["SYN-PAGES-GREEN"]["proposed_units"] == 2
        assert (await ProposalStore(restarted).propose(OWNER, POOL, affected_request))["outcome"] == "duplicate"
        revision = accepted["revision"]
    finally:
        restarted_client.close()
    resumed = ProposalStore(db)
    replay = await resumed.propose(OWNER, POOL, affected_request)
    assert replay["outcome"] == "duplicate" and replay["revision"] == revision
    assert resources(replay)["SYN-PAGES-RED"]["remaining_units"] == 48
    assert replay["effects"] == ZERO_EFFECTS


@pytest.mark.asyncio
async def test_real_same_order_number_keeps_channel_seller_and_package_claims_separate(page_workspace):
    _, _, db = page_workspace
    scopes = [("amazon_sa", SELLER, "SYN-PACK-A"), ("amazon_sa", SELLER, "SYN-PACK-B"),
              ("amazon_sa", "synthetic-other-seller", "SYN-PACK-A"),
              ("noon_ksa", SELLER, "SYN-PACK-A"), ("trendyol_ksa", SELLER, "SYN-PACK-A")]
    prepared = [prepare(channel, [order(channel, order_id="SYN-SAME-NUMBER", package_id=package)], seller=seller)
                for channel, seller, package in scopes]
    keys = {value["orders"][0]["source_key"] for value in prepared}
    assert len(keys) == 5
    assert all(value["summary"]["units"] == 2 and value["summary"]["listed_gross"] == "24.00" for value in prepared)
    results = await asyncio.gather(*(ProposalStore(db).propose(OWNER, POOL, value["allocator_requests"][0]) for value in prepared))
    assert all(result["outcome"] == "allocated" for result in results)
    final = await ProposalStore(db).overview(OWNER, POOL)
    assert len(final["orders"]) == 5
    assert resources(final)["SYN-PAGES-BLUE"]["proposed_units"] == 10
    stored = await db[POOLS].find_one({})
    assert len(stored["orders"]) == len(stored["receipts"]) == 5
    assert final["effects"] == ZERO_EFFECTS
