"""Durable review, legacy replay and independently bounded overview lists."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from marketplace_hub.contract import CHANNELS, ContractError, ReviewConflict, identity, reduce_event, validate_event
from marketplace_hub.store import ORDERS, StagingStore, event_digest
from test_marketplace_hub_event_ordering import event

pytestmark = pytest.mark.asyncio


@pytest.fixture
def db():
    return AsyncMongoMockClient()["synthetic_marketplace_review"]


async def setup(db, channel="amazon_sa"):
    store = StagingStore(db)
    await store.initialize()
    await store.register_account("synthetic-owner", channel, "synthetic-review-seller", "بائع اصطناعي")
    await store.put_mapping("synthetic-owner", {"channel": channel, "seller_id": "synthetic-review-seller",
                            "seller_sku": "SYNTHETIC-SKU", "variant_id": "synthetic-blue", "listing_id": None,
                            "mezan_product_id": "SYNTHETIC-PRODUCT", "components": [{"component_sku": "SYNTHETIC-SHARED", "units": 1}]})
    return store


def decision(order):
    return {"channel": order["channel"], "seller_id": order["seller_id"], "external_order_id": order["external_order_id"],
            "event_id": order["conflicts"][0]["event_id"], "expected_revision": order["revision"],
            "decision": "retain_confirmed", "note": "مراجعة اصطناعية: رفض التراجع غير المثبت والإبقاء على الدليل المحفوظ"}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_conflict_is_persisted_excluded_reviewed_and_not_reopened_by_duplicates(db, channel):
    store = await setup(db, channel)
    before, candidate = event(channel), event(channel, "pending", when="2026-12-30T12:00:01Z")
    await store.ingest("synthetic-owner", before)
    result = await store.ingest("synthetic-owner", candidate)
    assert result["outcome"] == "conflict_state_regression"
    order = result["order"]
    assert order["status"] == "confirmed" and order["review_required"] is True
    assert order["conflicts"][0]["candidate"]["status"] == "pending"
    preview = (await store.overview("synthetic-owner"))["component_preview"]
    assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 1
    restarted = StagingStore(db)
    duplicate = await restarted.ingest("synthetic-owner", candidate)
    assert duplicate["outcome"] == "duplicate" and duplicate["order"]["review_required"] is True
    reviewed = await restarted.resolve_review("synthetic-owner", decision(order), actor_id="synthetic-reviewer")
    assert reviewed["outcome"] == "resolved" and reviewed["order"]["review_required"] is False
    assert reviewed["order"]["status"] == "confirmed"
    assert reviewed["order"]["lines"] == order["lines"]
    assert (await restarted.resolve_review("synthetic-owner", decision(order), actor_id="synthetic-reviewer"))["outcome"] == "resolution_duplicate"
    assert (await restarted.ingest("synthetic-owner", candidate))["order"]["review_required"] is False
    assert (await restarted.overview("synthetic-owner"))["component_preview"]["requirements"] == [{"component_sku": "SYNTHETIC-SHARED", "required_units": 2}]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_regression_in_either_arrival_direction_cannot_enter_confirmed_component_totals(db, channel):
    await setup(db, channel)
    first, second = event(channel), event(channel, "pending", when="2026-12-30T12:00:01Z")
    for index, events in enumerate(((first, second), (second, first))):
        store = StagingStore(db)
        for item in events:
            await store.ingest("synthetic-owner", {**item, "external_order_id": f"SYNTHETIC-DIRECTION-{index}"})
    overview = await store.overview("synthetic-owner")
    assert all(order["review_required"] for order in overview["orders"])
    assert overview["component_preview"]["requirements"] == []
    assert overview["component_preview"]["excluded_conflicted_orders"] == 2


async def test_reviewer_cannot_use_stale_revision_change_identity_or_accept_candidate(db):
    store = await setup(db)
    await store.ingest("synthetic-owner", event())
    order = (await store.ingest("synthetic-owner", event(status="pending", when="2026-12-30T12:00:01Z")))["order"]
    raw = decision(order)
    with pytest.raises(ReviewConflict, match="revision_changed"):
        await store.resolve_review("synthetic-owner", {**raw, "expected_revision": order["revision"] - 1}, actor_id="synthetic-reviewer")
    with pytest.raises(ContractError, match="invalid_review_decision"):
        await store.resolve_review("synthetic-owner", {**raw, "decision": "accept_candidate"}, actor_id="synthetic-reviewer")
    with pytest.raises(ContractError, match="staging_order_not_found"):
        await store.resolve_review("synthetic-other-owner", raw, actor_id="synthetic-reviewer")
    assert (await store.list_orders("synthetic-owner"))["orders"][0]["review_required"] is True


@pytest.mark.parametrize("channel", CHANNELS)
async def test_exact_legacy_digest_replay_can_recover_previously_dropped_same_time_progress(db, channel):
    store = await setup(db, channel)
    first, shipped = event(channel), event(channel, "shipped", shipped=2)
    snapshot, _ = reduce_event(None, first)
    key = identity("synthetic-owner", channel, first["seller_id"], first["external_order_id"])
    await db[ORDERS].insert_one({"_id": key, "owner_id": "synthetic-owner", "channel": channel,
                                "seller_id": first["seller_id"], "revision": 2, "snapshot": snapshot,
                                "receipts": {identity(item["event_id"]): event_digest(validate_event(item)) for item in (first, shipped)}})
    legacy = (await store.list_orders("synthetic-owner"))["orders"][0]
    assert legacy["review_required"] and legacy["legacy_receipts_pending"] == 1
    assert (await store.overview("synthetic-owner"))["component_preview"]["requirements"] == []
    result = await StagingStore(db).ingest("synthetic-owner", shipped)
    assert result["outcome"] == "updated" and result["order"]["status"] == "shipped"
    assert result["order"]["legacy_receipts_pending"] == 0
    assert result["order"]["review_required"] is False
    assert result["order"]["event_history"][1]["reprocessed_legacy_receipt"] is True


@pytest.mark.parametrize("channel", CHANNELS)
async def test_201_mappings_with_one_order_have_independent_visible_overflow(db, channel):
    store = await setup(db, channel)
    for index in range(200):
        await store.put_mapping("synthetic-owner", {"channel": channel, "seller_id": "synthetic-review-seller",
                                "seller_sku": f"SYNTHETIC-OTHER-{index}", "mezan_product_id": f"SYNTHETIC-PRODUCT-{index}"})
    await store.ingest("synthetic-owner", event(channel))
    overview = await store.overview("synthetic-owner")
    assert len(overview["orders"]) == 1 and len(overview["mappings"]) == 200
    assert overview["mappings_truncated"] is True
    assert overview["accounts_truncated"] is False
    assert overview["orders_truncated"] is False and overview["truncated"] is False
    assert overview["orders"][0]["lines"][0]["mapping_status"] == "matched"


async def test_201_accounts_with_zero_orders_have_independent_visible_overflow(db):
    store = await setup(db)
    for index in range(200):
        await store.register_account("synthetic-owner", "amazon_sa", f"synthetic-extra-{index}", "حساب اصطناعي")
    overview = await store.overview("synthetic-owner")
    assert len(overview["accounts"]) == 200 and overview["accounts_truncated"] is True
    assert overview["orders"] == [] and overview["orders_truncated"] is False
    assert overview["mappings_truncated"] is False


async def test_review_reason_preserves_multiline_evidence_without_changing_snapshot(db):
    store = await setup(db)
    await store.ingest("synthetic-owner", event())
    order = (await store.ingest("synthetic-owner", event(status="pending", when="2026-12-30T12:00:01Z")))["order"]
    raw = {**decision(order), "note": "المصدر: مراجعة اصطناعية\nالقرار: الإبقاء على الكميات المحفوظة"}
    result = await store.resolve_review("synthetic-owner", raw, actor_id="synthetic-reviewer")
    assert result["order"]["conflicts"][0]["resolution"]["note"] == raw["note"]
    assert result["order"]["lines"] == order["lines"]
