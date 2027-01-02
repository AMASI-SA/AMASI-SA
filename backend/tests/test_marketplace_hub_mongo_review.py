"""Independent PM-review acceptance against an owned, disposable real Mongo.

The original nine Mongo cases remain in their own unchanged module. These
tests exercise persisted lifecycle evidence, conflict replay and review CAS
through separate clients; they never read a business database or provider.
"""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import sys

from motor.motor_asyncio import AsyncIOMotorClient
import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from test_marketplace_hub_mongo import marketplace_mongo_uri, real_workspace
from test_marketplace_hub_event_ordering import event
from marketplace_hub.contract import CHANNELS, ContractError, ReviewConflict, identity, validate_event
from marketplace_hub.store import ORDERS, StagingStore, event_digest


OWNER = "synthetic-owner"
SELLER = "synthetic-review-seller"
COMPONENT = "SYNTHETIC-COMPONENT"
PROTECTED = ("orders", "reservations", "inventory", "journal_entries", "salla_tokens", "erp_outbox")


async def prepare(store, channel):
    await store.register_account(OWNER, channel, SELLER, "حساب مراجعة اصطناعي")
    await store.put_mapping(OWNER, {
        "channel": channel, "seller_id": SELLER, "seller_sku": "SYNTHETIC-SKU",
        "variant_id": "synthetic-blue", "listing_id": None,
        "mezan_product_id": "synthetic-product", "mezan_variant_id": "synthetic-blue",
        "components": [{"component_sku": COMPONENT, "units": 1}],
    })


@asynccontextmanager
async def restarted(uri, name):
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    try:
        await client.admin.command("ping")
        yield StagingStore(client[name])
    finally:
        client.close()


async def concurrently(uri, name, events):
    """Each participant owns its own connection pool, with a bounded start gate."""
    async with AsyncExitStack() as stack:
        stores = [await stack.enter_async_context(restarted(uri, name)) for _ in events]
        ready = [asyncio.Event() for _ in events]
        start = asyncio.Event()

        async def submit(index):
            ready[index].set()
            await start.wait()
            return await stores[index].ingest(OWNER, events[index])

        tasks = [asyncio.create_task(submit(index)) for index in range(len(events))]
        await asyncio.gather(*(item.wait() for item in ready))
        start.set()
        return await asyncio.wait_for(asyncio.gather(*tasks), timeout=15)


async def read_order(store, channel, order_id):
    orders = (await store.list_orders(OWNER, channel, SELLER))["orders"]
    matching = [row for row in orders if row["external_order_id"] == order_id]
    assert len(matching) == 1
    return matching[0]


async def protect_business_collections(db):
    for name in PROTECTED:
        await db[name].insert_one({"_id": "synthetic-sentinel", "version": 1})
    return {name: await db[name].find({}).to_list(length=10) for name in PROTECTED}


async def assert_business_unchanged(db, before):
    for name, rows in before.items():
        assert await db[name].find({}).to_list(length=10) == rows


def review_body(row, *, note="إبقاء الحالة المثبتة ورفض التحديث غير المدعوم"):
    open_conflicts = [item for item in row["conflicts"] if item["status"] == "open"]
    assert len(open_conflicts) == 1
    return {"channel": row["channel"], "seller_id": row["seller_id"],
            "external_order_id": row["external_order_id"], "event_id": open_conflicts[0]["event_id"],
            "expected_revision": row["revision"], "decision": "retain_confirmed", "note": note}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("before,after,expected", [
    ({"status": "confirmed"}, {"status": "shipped", "shipped": 2}, "shipped"),
    ({"status": "partially_returned", "shipped": 2, "returned": 1},
     {"status": "returned", "shipped": 2, "returned": 2}, "returned"),
    ({"status": "confirmed"}, {"status": "cancelled", "cancelled": 2}, "cancelled"),
])
async def test_real_equal_time_progress_converges_in_both_orders_and_client_race(real_workspace, channel, before, after, expected):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    proofs = []
    for mode in ("forward", "reverse", "race"):
        order_id = f"SYNTHETIC-{expected}-{mode}"
        earlier = {**event(channel, **before), "external_order_id": order_id}
        progressed = {**event(channel, **after), "external_order_id": order_id}
        if mode == "race":
            await concurrently(uri, name, [earlier, progressed])
        else:
            arrival = [earlier, progressed] if mode == "forward" else [progressed, earlier]
            for item in arrival:
                await store.ingest(OWNER, item)
        async with restarted(uri, name) as fresh:
            row = await read_order(fresh, channel, order_id)
            assert row["status"] == expected
            assert row["review_status"] == "clear" and row["review_required"] is False
            assert row["conflicts"] == [] and row["legacy_receipts_pending"] == 0
            assert row["lines"][0]["quantity"] == 2
            assert row["lines"][0]["shipped_quantity"] == after.get("shipped", 0)
            assert row["lines"][0]["returned_quantity"] == after.get("returned", 0)
            assert row["lines"][0]["cancelled_quantity"] == after.get("cancelled", 0)
            assert row["revision"] == 2 and len(row["event_history"]) == 2
            for replay in (progressed, earlier, earlier, progressed):
                assert (await fresh.ingest(OWNER, replay))["outcome"] == "duplicate"
            stable = await read_order(fresh, channel, order_id)
            assert stable["revision"] == row["revision"]
            proof = validate_event(stable)
            proof.pop("external_order_id")
            proofs.append(proof)
            preview = (await fresh.overview(OWNER))["component_preview"]
            assert preview["requirements"] == []
            assert preview["excluded_conflicted_orders"] == 0 and preview["unknown_lines"] == 0
        stored = await db[ORDERS].find_one({"_id": row["order_key"]})
        assert len(stored["receipts"]) == 2 and len(stored["snapshot"]["lines"]) == 1
    assert proofs[0] == proofs[1] == proofs[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("reverse", [False, True])
async def test_real_newer_pending_conflict_survives_restart_replay_and_component_exclusion(real_workspace, channel, reverse):
    uri, name, _, store = real_workspace
    await prepare(store, channel)
    confirmed = event(channel)
    pending = event(channel, "pending", when="2026-12-30T12:00:01Z")
    arrivals = [pending, confirmed] if reverse else [confirmed, pending]
    first = await store.ingest(OWNER, arrivals[0])
    assert first["order"]["lines"][0]["quantity"] == 2
    assert (await store.overview(OWNER))["component_preview"]["requirements"] == [
        {"component_sku": COMPONENT, "required_units": 2}]
    result = await store.ingest(OWNER, arrivals[1])
    assert result["outcome"] == "conflict_state_regression"
    async with restarted(uri, name) as fresh:
        row = await read_order(fresh, channel, confirmed["external_order_id"])
        assert row["status"] == arrivals[0]["status"]
        assert row["review_required"] is True and row["review_status"] == "conflicted"
        assert row["legacy_receipts_pending"] == 0
        assert len(row["conflicts"]) == 1 and row["conflicts"][0]["status"] == "open"
        assert row["conflicts"][0]["candidate"] == validate_event(arrivals[1])
        assert (await fresh.ingest(OWNER, arrivals[1]))["outcome"] == "duplicate"
        persisted = await read_order(fresh, channel, confirmed["external_order_id"])
        assert persisted["revision"] == row["revision"] and persisted["review_required"] is True
        preview = (await fresh.overview(OWNER))["component_preview"]
        assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 1
        assert len(persisted["event_history"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_pending_confirmed_client_race_never_becomes_unreviewed_component_demand(real_workspace, channel):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    confirmed = event(channel)
    pending = event(channel, "pending", when="2026-12-30T12:00:01Z")
    await concurrently(uri, name, [confirmed, pending])
    async with restarted(uri, name) as fresh:
        row = await read_order(fresh, channel, confirmed["external_order_id"])
        assert row["review_required"] is True and row["revision"] == 2
        assert row["status"] in {"confirmed", "pending"}
        assert len([item for item in row["conflicts"] if item["status"] == "open"]) == 1
        for replay in (confirmed, pending):
            assert (await fresh.ingest(OWNER, replay))["outcome"] == "duplicate"
        preview = (await fresh.overview(OWNER))["component_preview"]
        assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 1
    stored = await db[ORDERS].find_one({"_id": row["order_key"]})
    assert len(stored["receipts"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_restart_review_retains_proof_and_duplicate_decision_or_candidate_cannot_reopen(real_workspace, channel):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    protected = await protect_business_collections(db)
    confirmed = event(channel)
    pending = event(channel, "pending", when="2026-12-30T12:00:01Z")
    await store.ingest(OWNER, confirmed)
    await store.ingest(OWNER, pending)
    async with restarted(uri, name) as fresh:
        before = await read_order(fresh, channel, confirmed["external_order_id"])
        body = review_body(before)
        result = await fresh.resolve_review(OWNER, body, actor_id="synthetic-reviewer")
        assert result["outcome"] == "resolved"
        row = result["order"]
        assert validate_event(row) == validate_event(before)
        assert row["status"] == "confirmed" and row["lines"][0]["quantity"] == 2
        assert row["revision"] == before["revision"] + 1
        assert row["review_status"] == "clear" and row["review_required"] is False
        resolution = row["conflicts"][0]["resolution"]
        assert row["conflicts"][0]["status"] == "resolved"
        assert resolution["reviewed_by"] == "synthetic-reviewer" and resolution["note"] == body["note"]
        assert datetime.fromisoformat(resolution["reviewed_at"]).utcoffset() is not None
    async with restarted(uri, name) as fresh:
        persisted = await read_order(fresh, channel, confirmed["external_order_id"])
        assert persisted["conflicts"][0]["resolution"] == resolution
        assert (await fresh.resolve_review(OWNER, body, actor_id="synthetic-reviewer"))["outcome"] == "resolution_duplicate"
        assert (await fresh.ingest(OWNER, pending))["outcome"] == "duplicate"
        stable = await read_order(fresh, channel, confirmed["external_order_id"])
        assert stable["revision"] == row["revision"] and stable["review_required"] is False
        assert validate_event(stable) == validate_event(confirmed)
        preview = (await fresh.overview(OWNER))["component_preview"]
        assert preview["requirements"] == [{"component_sku": COMPONENT, "required_units": 2}]
        assert preview["excluded_conflicted_orders"] == 0
    await assert_business_unchanged(db, protected)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_wrong_revision_and_concurrent_different_decisions_allow_one_review_cas(real_workspace, channel):
    uri, name, _, store = real_workspace
    await prepare(store, channel)
    confirmed = event(channel)
    await store.ingest(OWNER, confirmed)
    await store.ingest(OWNER, event(channel, "pending", when="2026-12-30T12:00:01Z"))
    row = await read_order(store, channel, confirmed["external_order_id"])
    wrong = review_body(row)
    wrong["expected_revision"] -= 1
    with pytest.raises(ReviewConflict, match="staging_review_revision_changed"):
        await store.resolve_review(OWNER, wrong, actor_id="synthetic-reviewer")
    assert (await read_order(store, channel, confirmed["external_order_id"]))["revision"] == row["revision"]
    decisions = [review_body(row, note=f"قرار اصطناعي مستقل {index}") for index in range(2)]
    actors = ["synthetic-reviewer-a", "synthetic-reviewer-b"]
    async with AsyncExitStack() as stack:
        clients = [await stack.enter_async_context(restarted(uri, name)) for _ in decisions]
        gate = asyncio.Event()

        async def resolve(index):
            await gate.wait()
            return await clients[index].resolve_review(OWNER, decisions[index], actor_id=actors[index])

        tasks = [asyncio.create_task(resolve(index)) for index in range(2)]
        gate.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=15)
    assert sum(isinstance(result, dict) and result["outcome"] == "resolved" for result in results) == 1
    assert sum(isinstance(result, ReviewConflict) for result in results) == 1
    winner = next(index for index, result in enumerate(results) if isinstance(result, dict))
    async with restarted(uri, name) as fresh:
        stable = await read_order(fresh, channel, confirmed["external_order_id"])
        assert stable["revision"] == row["revision"] + 1 and stable["review_required"] is False
        resolution = stable["conflicts"][0]["resolution"]
        assert resolution["note"] == decisions[winner]["note"] and resolution["reviewed_by"] == actors[winner]
        assert (await fresh.resolve_review(OWNER, decisions[winner], actor_id=actors[winner]))["outcome"] == "resolution_duplicate"
        assert validate_event(stable) == validate_event(confirmed)


async def seed_digest_only_receipts(db, store, confirmed, ignored):
    """Construct the previous persisted format, without weakening new ingestion."""
    result = await store.ingest(OWNER, confirmed)
    row = await db[ORDERS].find_one({"_id": result["order"]["order_key"]})
    old_revision = row["revision"]
    for item in ignored:
        canonical = validate_event(item)
        row["receipts"][identity(canonical["event_id"])] = event_digest(canonical)
    for field in ("event_history", "conflicts", "policy_version"):
        row.pop(field, None)
    row["revision"] += len(ignored)
    replaced = await db[ORDERS].replace_one({"_id": row["_id"], "revision": old_revision}, row)
    assert replaced.modified_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_legacy_same_time_shipped_digest_requires_exact_replay_and_recovers_progress(real_workspace, channel):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    confirmed = event(channel)
    shipped = event(channel, "shipped", shipped=2)
    await seed_digest_only_receipts(db, store, confirmed, [shipped])
    async with restarted(uri, name) as fresh:
        pending = await read_order(fresh, channel, confirmed["external_order_id"])
        assert pending["status"] == "confirmed" and pending["legacy_receipts_pending"] == 1
        assert pending["review_required"] is True
        preview = (await fresh.overview(OWNER))["component_preview"]
        assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 1
        altered = deepcopy(shipped)
        altered["lines"][0]["unit_price"] = "1.00"
        with pytest.raises(ContractError, match="event_identity_conflict"):
            await fresh.ingest(OWNER, altered)
        assert (await read_order(fresh, channel, confirmed["external_order_id"]))["revision"] == pending["revision"]
        replay = await fresh.ingest(OWNER, shipped)
        assert replay["outcome"] == "updated"
        row = replay["order"]
        assert row["status"] == "shipped" and row["lines"][0]["shipped_quantity"] == 2
        assert row["legacy_receipts_pending"] == 0 and row["review_required"] is False and row["conflicts"] == []
        assert any(item["event_id"] == shipped["event_id"] and item["reprocessed_legacy_receipt"] is True
                   for item in row["event_history"])
    async with restarted(uri, name) as fresh:
        assert (await fresh.ingest(OWNER, shipped))["outcome"] == "duplicate"
        stable = await read_order(fresh, channel, confirmed["external_order_id"])
        assert stable["status"] == "shipped" and stable["review_required"] is False
        assert (await fresh.overview(OWNER))["component_preview"]["requirements"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_legacy_conflict_and_other_unknown_receipts_cannot_be_silently_unquarantined(real_workspace, channel):
    uri, name, db, store = real_workspace
    await prepare(store, channel)
    confirmed = event(channel)
    candidate = event(channel, "pending", event_id="synthetic-legacy-conflict")
    older = event(channel, event_id="synthetic-legacy-older", when="2026-12-30T11:59:59Z")
    await seed_digest_only_receipts(db, store, confirmed, [candidate, older])
    async with restarted(uri, name) as fresh:
        assert (await read_order(fresh, channel, confirmed["external_order_id"]))["legacy_receipts_pending"] == 2
        replay = await fresh.ingest(OWNER, candidate)
        assert replay["outcome"] == "conflict_state_regression"
        row = replay["order"]
        assert row["review_required"] is True and row["legacy_receipts_pending"] == 1
        assert row["conflicts"][0]["status"] == "open"
        with pytest.raises(ContractError, match="legacy_events_require_replay"):
            await fresh.resolve_review(OWNER, review_body(row), actor_id="synthetic-reviewer")
        assert (await fresh.ingest(OWNER, older))["outcome"] == "stale"
    async with restarted(uri, name) as fresh:
        assert (await fresh.ingest(OWNER, candidate))["outcome"] == "duplicate"
        stable = await read_order(fresh, channel, confirmed["external_order_id"])
        assert stable["legacy_receipts_pending"] == 0 and stable["review_required"] is True
        assert stable["conflicts"][0]["status"] == "open" and stable["status"] == "confirmed"
        assert len(stable["event_history"]) == 3
        preview = (await fresh.overview(OWNER))["component_preview"]
        assert preview["requirements"] == [] and preview["excluded_conflicted_orders"] == 1
