"""PM 8232806154: terminal evidence cannot depend on arrival order or review.

Real Mongo only, using the same disposable loopback fixture as the unchanged
original nine and first thirty review cases. No provider or business writes.
"""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from test_marketplace_hub_mongo import marketplace_mongo_uri, real_workspace
from test_marketplace_hub_event_ordering import event
from test_marketplace_hub_mongo_review import (
    COMPONENT, OWNER, SELLER, assert_business_unchanged, concurrently, prepare,
    protect_business_collections, read_order, restarted, review_body,
)
from marketplace_hub.contract import CHANNELS, ContractError, identity, validate_event
from marketplace_hub.store import ORDERS, component_preview, event_digest


PAIRS = ("cancelled_newer_confirmed", "returned_newer_shipped", "equal_time_mixed_terminal_labels")
BLOCKED = "terminal_evidence_requires_reconciliation"


def terminal_pair(channel, pair):
    if pair == "cancelled_newer_confirmed":
        terminal = event(channel, "cancelled", cancelled=2, event_id="synthetic-full-cancellation")
        active = event(channel, "confirmed", event_id="synthetic-newer-confirmation", when="2026-12-30T12:00:01Z")
    elif pair == "returned_newer_shipped":
        terminal = event(channel, "returned", shipped=2, returned=2, event_id="synthetic-full-return")
        active = event(channel, "shipped", shipped=2, event_id="synthetic-newer-shipment", when="2026-12-30T12:00:01Z")
    else:
        assert pair == "equal_time_mixed_terminal_labels"
        terminal = event(channel, "cancelled", shipped=1, cancelled=1, event_id="synthetic-mixed-cancellation")
        active = event(channel, "shipped", shipped=1, cancelled=1, event_id="synthetic-mixed-shipment")
    return terminal, active


async def add_shared_component_control(store, channel):
    """A separate single product proves quarantine does not hide shared demand."""
    await store.put_mapping(OWNER, {"channel": channel, "seller_id": SELLER,
        "seller_sku": "SYNTHETIC-SINGLE", "variant_id": "synthetic-single", "listing_id": None,
        "mezan_product_id": "synthetic-single-product", "mezan_variant_id": "synthetic-single",
        "components": [{"component_sku": COMPONENT, "units": 1}]})
    control = event(channel, event_id="synthetic-independent-control")
    control["external_order_id"] = "SYNTHETIC-INDEPENDENT-CONTROL"
    control["lines"][0].update(quantity=1, seller_sku="SYNTHETIC-SINGLE", variant_id="synthetic-single")
    await store.ingest(OWNER, control)


def assert_all_evidence_retained(row, terminal, active):
    expected = {item["event_id"]: validate_event(item) for item in (terminal, active)}
    visible = {row["event_id"]: validate_event(row)}
    for conflict in row["conflicts"]:
        candidate = conflict["candidate"]
        visible[candidate["event_id"]] = validate_event(candidate)
    assert visible == expected
    assert row["lines"][0]["quantity"] == 2
    assert {item["event_id"] for item in row["event_history"]} == set(expected)


async def assert_review_excludes_only_ambiguous_order(store, channel, terminal, active):
    row = await read_order(store, channel, terminal["external_order_id"])
    assert row["review_required"] is True and row["review_status"] == "conflicted"
    assert row["legacy_receipts_pending"] == 0
    assert len(row["conflicts"]) == 1 and row["conflicts"][0]["status"] == "open"
    conflict = row["conflicts"][0]
    assert conflict["can_retain_confirmed"] is False
    assert conflict["resolution_blocked_reason"] == BLOCKED
    assert_all_evidence_retained(row, terminal, active)
    preview = component_preview([row])
    assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 1
    combined = (await store.overview(OWNER))["component_preview"]
    assert combined["requirements"] == [{"component_sku": COMPONENT, "required_units": 1}]
    assert combined["excluded_conflicted_orders"] == 1 and combined["unknown_lines"] == 0
    return row


async def assert_retain_decisions_cannot_discard_terminal_evidence(store, row):
    body = review_body(row, note="تجربة قرار لا يجوز أن يسقط دليل الإلغاء أو المرتجع")
    # Both stale and future revisions must be refused, without weakening the
    # ordinary review-CAS contract or changing the persisted terminal proof.
    for revision in (row["revision"] - 1, row["revision"] + 1):
        with pytest.raises(ContractError) as refused:
            await store.resolve_review(OWNER, {**body, "expected_revision": revision}, actor_id="synthetic-reviewer")
        assert str(refused.value) in {BLOCKED, "staging_review_revision_changed"}
    with pytest.raises(ContractError, match=f"^{BLOCKED}$"):
        await store.resolve_review(OWNER, body, actor_id="synthetic-reviewer")
    unchanged = await read_order(store, row["channel"], row["external_order_id"])
    assert unchanged == row


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("arrival", ("terminal_first", "active_first", "independent_client_race"))
async def test_real_terminal_pairs_stay_reviewable_across_arrival_restart_replay_and_resolution(real_workspace, channel, pair, arrival):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    await add_shared_component_control(store, channel)
    protected = await protect_business_collections(db)
    terminal, active = terminal_pair(channel, pair)
    if arrival == "independent_client_race":
        outcomes = await concurrently(uri, name, [terminal, active])
    else:
        events = [terminal, active] if arrival == "terminal_first" else [active, terminal]
        outcomes = [await store.ingest(OWNER, item) for item in events]
    assert sorted(result["outcome"] for result in outcomes) == ["conflict_terminal_evidence", "inserted"]
    async with restarted(uri, name) as fresh:
        row = await assert_review_excludes_only_ambiguous_order(fresh, channel, terminal, active)
        assert row["revision"] == 2
        for replay in (terminal, active, active, terminal):
            assert (await fresh.ingest(OWNER, replay))["outcome"] == "duplicate"
        assert await read_order(fresh, channel, terminal["external_order_id"]) == row
        await assert_retain_decisions_cannot_discard_terminal_evidence(fresh, row)
    async with restarted(uri, name) as fresh:
        stable = await assert_review_excludes_only_ambiguous_order(fresh, channel, terminal, active)
        assert stable == row
        await assert_retain_decisions_cannot_discard_terminal_evidence(fresh, stable)
        assert (await fresh.ingest(OWNER, terminal))["outcome"] == "duplicate"
        assert (await fresh.ingest(OWNER, active))["outcome"] == "duplicate"
    persisted = await db[ORDERS].find_one({"_id": row["order_key"]})
    assert persisted["revision"] == 2 and len(persisted["receipts"]) == 2
    assert not any(item.get("resolution") for item in persisted["conflicts"].values())
    await assert_business_unchanged(db, protected)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("pair", PAIRS)
async def test_real_legacy_reason_cannot_bypass_terminal_evidence_guard_after_restart(real_workspace, channel, pair):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    await add_shared_component_control(store, channel)
    protected = await protect_business_collections(db)
    terminal, active = terminal_pair(channel, pair)
    inserted = await store.ingest(OWNER, active)
    row = await db[ORDERS].find_one({"_id": inserted["order"]["order_key"]})
    # The vulnerable previous policy used this older reason. Guarding only a
    # newly named reason would leave its existing open conflicts resolvable.
    old_reason = "conflict_source_time_regression" if pair != "equal_time_mixed_terminal_labels" else "conflict_equal_timestamp"
    key = identity(terminal["event_id"])
    candidate = validate_event(terminal)
    row["receipts"][key] = event_digest(candidate)
    row["event_history"][key] = {"event_id": candidate["event_id"], "status": candidate["status"],
                                 "occurred_at": candidate["occurred_at"], "outcome": old_reason}
    row["conflicts"][key] = {"event_id": candidate["event_id"], "reason": old_reason,
                              "status": "open", "candidate": deepcopy(candidate)}
    row["revision"] = 2
    replaced = await db[ORDERS].replace_one({"_id": row["_id"], "revision": 1}, row)
    assert replaced.modified_count == 1
    async with restarted(uri, name) as fresh:
        projected = await assert_review_excludes_only_ambiguous_order(fresh, channel, terminal, active)
        assert projected["conflicts"][0]["reason"] == old_reason
        await assert_retain_decisions_cannot_discard_terminal_evidence(fresh, projected)
        assert (await fresh.ingest(OWNER, terminal))["outcome"] == "duplicate"
        assert await read_order(fresh, channel, terminal["external_order_id"]) == projected
    await assert_business_unchanged(db, protected)
