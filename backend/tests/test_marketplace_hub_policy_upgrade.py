"""Policy v2 -> v3 evidence/review continuity using synthetic MockMongo only."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS, CONTRACT_VERSION, POLICY_VERSION, ContractError, identity, validate_event
from marketplace_hub.store import ORDERS, StagingStore, event_digest


pytestmark = pytest.mark.asyncio
OWNER = "synthetic-policy-upgrade-owner"
SELLER = "synthetic-policy-upgrade-seller"


@pytest.fixture
def db():
    return AsyncMongoMockClient()["synthetic_marketplace_policy_upgrade"]


def event(channel, event_id, *, status="confirmed", shipped=0, cancelled=0, returned=0,
          when="2026-12-30T12:00:00Z"):
    return {"channel": channel, "seller_id": SELLER, "external_order_id": "SYNTHETIC-UPGRADE-ORDER",
            "event_id": event_id, "occurred_at": when, "status": status,
            "currency": "SAR", "fulfillment": "merchant",
            "lines": [{"external_line_id": "synthetic-upgrade-line", "seller_sku": "SYNTHETIC-UPGRADE-SKU",
                "variant_id": "synthetic-upgrade-blue", "listing_id": None, "title": "منتج ترقية اصطناعي",
                "quantity": 2, "shipped_quantity": shipped, "cancelled_quantity": cancelled,
                "returned_quantity": returned, "unit_price": None,
                "options": [{"name": "اللون", "value": "أزرق"}]}]}


def terminal_pair(channel, kind):
    if kind == "cancelled":
        return (event(channel, "synthetic-terminal", status="cancelled", cancelled=2),
                event(channel, "synthetic-competing", when="2026-12-30T12:00:01Z"))
    if kind == "returned":
        return (event(channel, "synthetic-terminal", status="returned", shipped=2, returned=2),
                event(channel, "synthetic-competing", status="shipped", shipped=2, when="2026-12-30T12:00:01Z"))
    if kind == "mixed":
        return (event(channel, "synthetic-terminal", status="cancelled", shipped=1, cancelled=1),
                event(channel, "synthetic-competing", status="shipped", shipped=1, cancelled=1))
    raise AssertionError("unknown synthetic case")


async def setup(db, channel):
    store = StagingStore(db)
    await store.initialize()
    await store.register_account(OWNER, channel, SELLER, "حساب ترقية اصطناعي")
    await store.put_mapping(OWNER, {"channel": channel, "seller_id": SELLER,
        "seller_sku": "SYNTHETIC-UPGRADE-SKU", "variant_id": "synthetic-upgrade-blue", "listing_id": None,
        "mezan_product_id": "SYNTHETIC-UPGRADE-PRODUCT",
        "components": [{"component_sku": "SYNTHETIC-UPGRADE-SHARED", "units": 1}]})
    return store


async def seed_v2(db, snapshot_event, other_event, *, conflict=None):
    snapshot = {**validate_event(snapshot_event), "contract_version": CONTRACT_VERSION, "synthetic": True}
    other = validate_event(other_event)
    snapshot_key, other_key = identity(snapshot["event_id"]), identity(other["event_id"])
    row = {"_id": identity(OWNER, snapshot["channel"], SELLER, snapshot["external_order_id"]),
        "owner_id": OWNER, "channel": snapshot["channel"], "seller_id": SELLER,
        "revision": 8, "snapshot": snapshot, "policy_version": "line-evidence-v2",
        "receipts": {snapshot_key: event_digest(validate_event(snapshot_event)), other_key: event_digest(other)},
        # Actual v2 history did not tag individual entries with policy_version.
        "event_history": {
            snapshot_key: {"event_id": snapshot["event_id"], "status": snapshot["status"],
                "occurred_at": snapshot["occurred_at"], "outcome": "inserted"},
            other_key: {"event_id": other["event_id"], "status": other["status"],
                "occurred_at": other["occurred_at"], "outcome": "terminal"},
        }, "conflicts": {other_key: deepcopy(conflict)} if conflict else {}}
    await db[ORDERS].insert_one(row)
    return row


def decision(order, *, event_id=None):
    return {"channel": order["channel"], "seller_id": SELLER, "external_order_id": order["external_order_id"],
        "event_id": event_id or order["conflicts"][0]["event_id"], "expected_revision": order["revision"],
        "decision": "retain_confirmed", "note": "مراجعة ترقية اصطناعية موثقة"}


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("kind", ["cancelled", "returned", "mixed"])
async def test_v2_ignored_terminal_receipt_replays_under_v3_without_losing_identity_or_evidence(db, channel, kind):
    store = await setup(db, channel)
    terminal, other = terminal_pair(channel, kind)
    original = await seed_v2(db, terminal, other)
    before = (await store.list_orders(OWNER))["orders"][0]
    assert before["review_required"] is True and before["legacy_receipts_pending"] == 1
    assert before["conflicts"] == []
    assert (await store.overview(OWNER))["component_preview"]["excluded_conflicted_orders"] == 1
    assert (await store.overview(OWNER))["component_preview"]["requirements"] == []
    changed = deepcopy(other)
    changed["lines"][0]["unit_price"] = "19.00"
    with pytest.raises(ContractError, match="event_identity_conflict"):
        await store.ingest(OWNER, changed)
    assert (await db[ORDERS].find_one({"_id": original["_id"]}))["revision"] == 8

    # A stored v2 "terminal" outcome cannot veto exact reevaluation after restart.
    migrated = await StagingStore(db).ingest(OWNER, other)
    order = migrated["order"]
    assert migrated["outcome"] == "conflict_terminal_evidence"
    assert order["review_required"] is True and order["legacy_receipts_pending"] == 0
    assert order["lines"] == before["lines"]
    conflict = order["conflicts"][0]
    assert conflict["candidate"] == validate_event(other)
    assert conflict["baseline"]["lines"] == validate_event(terminal)["lines"]
    assert conflict["can_retain_confirmed"] is False
    assert conflict["resolution_blocked_reason"] == "terminal_evidence_requires_reconciliation"
    stored = await db[ORDERS].find_one({"_id": original["_id"]})
    assert stored["policy_version"] == POLICY_VERSION == "line-evidence-v3"
    assert stored["receipts"] == original["receipts"]
    assert all(entry["policy_version"] == POLICY_VERSION for entry in stored["event_history"].values())
    assert stored["event_history"][identity(other["event_id"])]["reprocessed_legacy_receipt"] is True
    replay = await StagingStore(db).ingest(OWNER, other)
    assert replay["outcome"] == "duplicate"
    assert replay["order"]["revision"] == order["revision"]
    assert replay["order"]["review_required"] is True
    with pytest.raises(ContractError, match="event_identity_conflict"):
        await StagingStore(db).ingest(OWNER, changed)
    with pytest.raises(ContractError, match="terminal_evidence_requires_reconciliation"):
        await StagingStore(db).resolve_review(OWNER, decision(order), actor_id="synthetic-upgrade-reviewer")
    assert (await store.overview(OWNER))["component_preview"]["requirements"] == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ordinary_review_is_blocked_until_every_v2_receipt_has_been_replayed(db, channel):
    store = await setup(db, channel)
    first = event(channel, "synthetic-confirmed")
    candidate = event(channel, "synthetic-pending", status="pending", when="2026-12-30T12:00:01Z")
    conflict = {"event_id": candidate["event_id"], "reason": "conflict_state_regression",
                "status": "open", "candidate": validate_event(candidate)}
    original = await seed_v2(db, first, candidate, conflict=conflict)
    order = (await StagingStore(db).list_orders(OWNER))["orders"][0]
    assert order["legacy_receipts_pending"] == 1 and order["review_required"] is True
    assert order["conflicts"][0]["can_retain_confirmed"] is True
    with pytest.raises(ContractError, match="legacy_events_require_replay"):
        await store.resolve_review(OWNER, decision(order), actor_id="synthetic-upgrade-reviewer")
    assert (await store.overview(OWNER))["component_preview"]["requirements"] == []
    result = await StagingStore(db).ingest(OWNER, candidate)
    assert result["outcome"] == "conflict_state_regression"
    assert result["order"]["legacy_receipts_pending"] == 0
    reviewed = await StagingStore(db).resolve_review(OWNER, decision(result["order"]), actor_id="synthetic-upgrade-reviewer")
    assert reviewed["outcome"] == "resolved" and reviewed["order"]["review_required"] is False
    assert (await store.overview(OWNER))["component_preview"]["requirements"] == [{"component_sku": "SYNTHETIC-UPGRADE-SHARED", "required_units": 2}]
    assert (await db[ORDERS].find_one({"_id": original["_id"]}))["policy_version"] == POLICY_VERSION


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("kind", ["cancelled", "returned", "mixed"])
async def test_v2_resolved_terminal_conflict_is_open_again_and_old_resolution_cannot_bypass_guard(db, channel, kind):
    await setup(db, channel)
    terminal, active = terminal_pair(channel, kind)
    legacy_resolution = {"decision": "retain_confirmed", "note": "قرار سابق اصطناعي",
        "reviewed_by": "synthetic-old-reviewer", "expected_revision": 7,
        "reviewed_at": "2026-12-30T13:00:00+00:00"}
    conflict = {"event_id": terminal["event_id"], "reason": "conflict_equal_timestamp" if kind == "mixed" else "conflict_source_time_regression",
                "status": "resolved", "candidate": validate_event(terminal), "resolution": legacy_resolution}
    original = await seed_v2(db, active, terminal, conflict=conflict)
    restarted = StagingStore(db)
    order = (await restarted.list_orders(OWNER))["orders"][0]
    projected = order["conflicts"][0]
    assert projected["status"] == "open" and projected["can_retain_confirmed"] is False
    assert projected["resolution_invalidated_by_policy"] == POLICY_VERSION
    assert projected["resolution"] == legacy_resolution
    assert order["review_required"] is True
    # Exact old actor/reason/revision used to yield resolution_duplicate. v3
    # checks protected evidence before this idempotency shortcut.
    retry = {**decision(order, event_id=terminal["event_id"]), "expected_revision": 7, "note": legacy_resolution["note"]}
    with pytest.raises(ContractError, match="terminal_evidence_requires_reconciliation"):
        await restarted.resolve_review(OWNER, retry, actor_id=legacy_resolution["reviewed_by"])
    assert (await db[ORDERS].find_one({"_id": original["_id"]}))["conflicts"][identity(terminal["event_id"])]["resolution"] == legacy_resolution
    replay = await StagingStore(db).ingest(OWNER, terminal)
    assert replay["outcome"] == "conflict_terminal_evidence"
    after = replay["order"]["conflicts"][0]
    assert after["status"] == "open" and after["can_retain_confirmed"] is False
    # Reprocessing a rejected old override must preserve its audit evidence.
    assert after["resolution"] == legacy_resolution
    assert after["resolution_invalidated_by_policy"] == POLICY_VERSION
    assert (await restarted.overview(OWNER))["component_preview"]["requirements"] == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_resolved_ordinary_conflict_keeps_its_original_baseline_after_valid_cancellation(db, channel):
    store = await setup(db, channel)
    first = event(channel, "synthetic-confirmed")
    pending = event(channel, "synthetic-pending", status="pending", when="2026-12-30T12:00:01Z")
    await store.ingest(OWNER, first)
    conflict = (await store.ingest(OWNER, pending))["order"]
    accepted = decision(conflict)
    resolved = await store.resolve_review(OWNER, accepted, actor_id="synthetic-upgrade-reviewer")
    assert resolved["order"]["review_required"] is False
    baseline = deepcopy(resolved["order"]["conflicts"][0]["baseline"])
    audit = deepcopy(resolved["order"]["conflicts"][0]["resolution"])
    cancelled = event(channel, "synthetic-valid-cancellation", status="cancelled", cancelled=2,
                      when="2026-12-30T12:00:02Z")
    result = await StagingStore(db).ingest(OWNER, cancelled)
    assert result["outcome"] == "updated" and result["order"]["status"] == "cancelled"
    order = result["order"]
    assert order["review_required"] is False and order["legacy_receipts_pending"] == 0
    retained_conflict = order["conflicts"][0]
    assert retained_conflict["status"] == "resolved" and retained_conflict["can_retain_confirmed"] is True
    assert retained_conflict["baseline"] == baseline
    assert retained_conflict["resolution"] == audit
    replay = await StagingStore(db).ingest(OWNER, pending)
    assert replay["outcome"] == "duplicate" and replay["order"]["review_required"] is False
    old_decision = await StagingStore(db).resolve_review(OWNER, accepted, actor_id="synthetic-upgrade-reviewer")
    assert old_decision["outcome"] == "resolution_duplicate"
    assert old_decision["order"]["lines"][0]["cancelled_quantity"] == 2
    preview = (await store.overview(OWNER))["component_preview"]
    assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 0
