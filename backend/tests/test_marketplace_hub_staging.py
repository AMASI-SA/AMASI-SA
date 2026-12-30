"""Common integration acceptance matrix. All samples and owners are synthetic."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys

import pytest
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS, ContractError
from marketplace_hub.demo import run_demo, scenario_events
from marketplace_hub.store import ACCOUNTS, MAPPINGS, ORDERS, STAGING_COLLECTIONS, StagingStore

pytestmark = pytest.mark.asyncio


@pytest.fixture
def database():
    return AsyncMongoMockClient()["synthetic_marketplace_tests"]


async def setup(database, channel="amazon_sa", seller="synthetic-a", owner="synthetic-owner"):
    store = StagingStore(database)
    await store.initialize()
    await store.register_account(owner, channel, seller, "حساب اصطناعي")
    return store


@pytest.mark.parametrize("channel", CHANNELS)
async def test_adapter_to_persistent_order_option_unknown_connection(database, channel):
    store = await setup(database, channel)
    result = await run_demo(store, "synthetic-owner", channel, "synthetic-a", "baseline")
    order = result["orders"][0]
    assert order["channel"] == channel and order["synthetic"] is True
    assert order["lines"][0]["options"] == [{"name": "اللون", "value": "أزرق"}]
    assert order["lines"][0]["mapping_status"] == "unmatched"
    assert result["live_enabled"] is False
    for row in result["channels"]:
        assert row["products_count"] is None and row["orders_count"] is None
    assert result["accounts"][0]["connection_status"] == "disconnected"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_duplicate_concurrent_instances_are_one_order_and_line(database, channel):
    store = await setup(database, channel)
    event = scenario_events(channel, "synthetic-a", "baseline")[0]
    # Separate store instances model separate workers, not a process-local mutex.
    results = await asyncio.gather(*(StagingStore(database).ingest("synthetic-owner", event) for _ in range(20)))
    assert sum(result["outcome"] == "inserted" for result in results) == 1
    assert await database[ORDERS].count_documents({}) == 1
    row = (await store.list_orders("synthetic-owner"))["orders"][0]
    assert len(row["lines"]) == 1 and row["revision"] == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancelled_then_stale_or_new_active_never_reopens(database, channel):
    store = await setup(database, channel)
    events = scenario_events(channel, "synthetic-a", "stale_after_cancel")
    for event in events:
        await store.ingest("synthetic-owner", event)
    active = {**deepcopy(events[0]), "event_id": "synthetic-new-active", "occurred_at": "2027-01-01T00:00:00Z"}
    result = await store.ingest("synthetic-owner", active)
    assert result["outcome"] == "conflict_terminal_evidence"
    assert result["order"]["review_required"] is True
    assert result["order"]["conflicts"][0]["candidate"]["event_id"] == active["event_id"]
    assert result["order"]["conflicts"][0]["can_retain_confirmed"] is False
    row = (await store.list_orders("synthetic-owner"))["orders"][0]
    assert row["status"] == "cancelled" and row["lines"][0]["cancelled_quantity"] == 2
    before = deepcopy(row)
    await store.ingest("synthetic-owner", events[0])
    assert (await store.list_orders("synthetic-owner"))["orders"][0] == before


async def test_same_order_id_across_sellers_channels_and_tenants_isolated(database):
    for owner, channel, seller in (("synthetic-owner", "amazon_sa", "synthetic-a"),
                                   ("synthetic-owner", "amazon_sa", "synthetic-b"),
                                   ("synthetic-owner", "noon_ksa", "synthetic-a"),
                                   ("synthetic-other-owner", "amazon_sa", "synthetic-a")):
        store = await setup(database, channel, seller, owner)
        event = scenario_events(channel, seller, "baseline")[0]
        event["external_order_id"] = "SYNTHETIC-SAME-ORDER"
        await store.ingest(owner, event)
    assert await database[ORDERS].count_documents({}) == 4
    assert len((await store.list_orders("synthetic-owner"))["orders"]) == 3
    assert len((await store.list_orders("synthetic-other-owner"))["orders"]) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_partial_shipments_returns_are_cumulative_without_inventory_effect(database, channel):
    store = await setup(database, channel)
    result = await run_demo(store, "synthetic-owner", channel, "synthetic-a", "partial_return")
    line = result["orders"][0]["lines"][0]
    assert (line["quantity"], line["shipped_quantity"], line["returned_quantity"]) == (2, 1, 1)
    assert result["orders"][0]["status"] == "partially_returned"
    assert result["component_preview"]["stock_effect"] is False
    assert set(await database.list_collection_names()) == set(STAGING_COLLECTIONS)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_exact_variant_mapping_rejects_wrong_variant(database, channel):
    store = await setup(database, channel)
    event = scenario_events(channel, "synthetic-a", "unmatched_variant")[0]
    line = event["lines"][0]
    await store.put_mapping("synthetic-owner", {"channel": channel, "seller_id": "synthetic-a", "seller_sku": line["seller_sku"],
                            "variant_id": "synthetic-wrong-variant", "listing_id": line["listing_id"],
                            "mezan_product_id": "SYNTHETIC-PRODUCT", "components": []})
    row = (await store.ingest("synthetic-owner", event))["order"]
    assert row["lines"][0]["mapping_status"] == "unmatched"
    await store.put_mapping("synthetic-owner", {"channel": channel, "seller_id": "synthetic-a", "seller_sku": line["seller_sku"],
                            "variant_id": line["variant_id"], "listing_id": line["listing_id"],
                            "mezan_product_id": "SYNTHETIC-PRODUCT", "components": []})
    assert (await store.list_orders("synthetic-owner"))["orders"][0]["lines"][0]["mapping_status"] == "matched"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_shared_bundle_component_is_single_aggregated_demand_without_reservation(database, channel):
    store = await setup(database, channel)
    result = await run_demo(store, "synthetic-owner", channel, "synthetic-a", "shared_component")
    assert result["component_preview"] == {"requirements": [{"component_sku": "SYNTHETIC-SHARED", "required_units": 5}],
                                           "unknown_lines": 0, "excluded_platform_lines": 0,
                                           "unproven_fulfillment_lines": 0, "excluded_conflicted_orders": 0,
                                           "synthetic": True, "stock_effect": False}
    assert len(result["orders"][0]["lines"]) == 2
    assert set(await database.list_collection_names()) == set(STAGING_COLLECTIONS)


async def test_event_identity_conflict_fails_without_changing_snapshot(database):
    store = await setup(database)
    event = scenario_events("amazon_sa", "synthetic-a", "baseline")[0]
    await store.ingest("synthetic-owner", event)
    event["lines"][0]["quantity"] = 3
    with pytest.raises(ContractError, match="event_identity_conflict"):
        await store.ingest("synthetic-owner", event)
    assert (await store.list_orders("synthetic-owner"))["orders"][0]["lines"][0]["quantity"] == 2


async def test_padded_account_identity_is_canonical_and_registered_name_is_truthful(database):
    store = await setup(database, seller=" synthetic-a ")
    row = await store.register_account("synthetic-owner", "amazon_sa", "synthetic-a", "different proposed name")
    assert row["display_name"] == "حساب اصطناعي"
    event = scenario_events("amazon_sa", "synthetic-a", "baseline")[0]
    assert (await store.ingest("synthetic-owner", event))["outcome"] == "inserted"


async def test_ignored_event_identity_is_also_immutable(database):
    store = await setup(database)
    events = scenario_events("amazon_sa", "synthetic-a", "split_shipment")
    for event in events:
        await store.ingest("synthetic-owner", event)
    ignored = {**deepcopy(events[0]), "event_id": "synthetic-stale-other"}
    assert (await store.ingest("synthetic-owner", ignored))["outcome"] == "stale"
    ignored["occurred_at"] = "2027-01-01T00:00:00Z"
    with pytest.raises(ContractError, match="event_identity_conflict"):
        await store.ingest("synthetic-owner", ignored)


async def test_platform_stock_never_contributes_to_merchant_component_preview(database):
    store = await setup(database)
    events = scenario_events("amazon_sa", "synthetic-a", "shared_component")
    event = events[0]
    event["fulfillment"] = "platform"
    for line in event["lines"]:
        await store.put_mapping("synthetic-owner", {"channel": "amazon_sa", "seller_id": "synthetic-a", "seller_sku": line["seller_sku"],
                                "mezan_product_id": line["seller_sku"], "components": [{"component_sku": "SYNTHETIC-SHARED", "units": 2}]})
    await store.ingest("synthetic-owner", event)
    preview = (await store.overview("synthetic-owner"))["component_preview"]
    assert preview["requirements"] == []
    assert preview["excluded_platform_lines"] == 2


async def test_no_operational_side_effects_even_on_retry_and_failures(database):
    protected = ("orders", "orders_v2", "reservations", "inventory", "salla_tokens", "journal_entries", "erp_outbox")
    for name in protected:
        await database[name].insert_one({"_id": "synthetic-sentinel", "value": "unchanged"})
    before = {name: await database[name].find({}).to_list(length=20) for name in protected}
    for channel in CHANNELS:
        store = await setup(database, channel)
        for scenario in ("baseline", "cancelled", "stale_after_cancel", "split_shipment", "partial_return", "unmatched_variant", "shared_component"):
            await run_demo(store, "synthetic-owner", channel, "synthetic-a", scenario)
    after = {name: await database[name].find({}).to_list(length=20) for name in protected}
    assert after == before
