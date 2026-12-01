"""Prospective single-order deferred posting with real isolated Mongo.

No production endpoint, no source/event trigger and no historical replay.
"""
from copy import deepcopy
import asyncio
import pytest
from fastapi import HTTPException
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from test_operational_balance_prepaid_shipping import fixture as prepaid_fixture

from operational_balance_store import STATES, initial, read
from operational_balance_sources import collect_sources
from operational_balance_engine import reconcile
from operational_new_shipping_posting import FLAG, CUTOFF, PREPAID_FLAG, post_new_deferred_shipping
from test_operational_balance_integration import run
from test_operational_completed_shipping_integration import deferred
from test_operational_completed_shipping_expansion import without_label
from test_operational_balance_prepaid_shipping import COMPLETED
from test_operational_balance_delivery_cutover import START, NOW


async def seed(db, *, old=False, activated=True):
    data, state = deferred(old=old, activated=activated)
    without_label(data)
    original = {**initial("owner"), **state, "revision": 1}
    await db[STATES].insert_one(deepcopy(original))
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    return original


async def call(db, session, **kwargs):
    args = dict(owner="owner", order_id="100", order_number="10",
                completed_at=COMPLETED, clock=NOW, session=session)
    args.update(kwargs)
    return await post_new_deferred_shipping(db, **args)


def enable(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(CUTOFF, START)


def test_disabled_and_missing_transaction_are_fail_closed(monkeypatch):
    async def scenario(db):
        monkeypatch.delenv(FLAG, raising=False)
        assert (await call(db, None))["status"] == "disabled"
        enable(monkeypatch)
        with pytest.raises(HTTPException):
            await call(db, None)
        assert await db[STATES].count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("abort", [False, True])
def test_direct_shipping_transaction_and_replay(monkeypatch, abort):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db)
        async with await db.client.start_session() as session:
            session.start_transaction(read_concern=ReadConcern("snapshot"),
                                      write_concern=WriteConcern("majority"))
            result = await call(db, session)
            assert result["status"] == "posted"
            if abort:
                await session.abort_transaction()
            else:
                await session.commit_transaction()
        saved = await read(db, "owner")
        if abort:
            assert saved == original
            return
        assert saved["revision"] == 2
        assert saved["engine"]["obligations"]["shipping-completed:100"]["confirmed"] == "34.50"
        assert saved["engine"]["as_of"] == original["engine"]["as_of"]
        assert saved["openings"] == original["openings"]
        assert saved["movements"] == original["movements"]
        assert set(saved["engine"]["facts"]) == {"completed_shipping:100"}
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                repeated = await call(db, session)
                assert repeated["status"] == "already_posted"
        assert await read(db, "owner") == saved
        sources = await collect_sources(db, "owner", START, NOW, operational_state=saved)
        projected = reconcile(saved, sources, NOW)
        assert projected["engine"]["obligations"]["shipping-completed:100"] == saved["engine"]["obligations"]["shipping-completed:100"]
        assert len([k for k in projected["engine"]["obligations"] if k.startswith("shipping-completed:")]) == 1
    run(scenario)


@pytest.mark.parametrize("block", ["old_order", "no_activation", "late_cutoff",
    "wrong_time", "wrong_identity", "native_overlap", "missing_cutoff"])
def test_prospective_holds_never_write(monkeypatch, block):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db, old=block == "old_order", activated=block != "no_activation")
        args = {}
        if block == "late_cutoff":
            monkeypatch.setenv(CUTOFF, NOW)
        elif block == "missing_cutoff":
            monkeypatch.delenv(CUTOFF)
        elif block == "wrong_time":
            args["completed_at"] = NOW
        elif block == "wrong_identity":
            args["order_id"] = "foreign"
        elif block == "native_overlap":
            await db.mz2_shipping_native_events_v2.insert_one(
                {"user_id": "owner", "kind": "fee", "order_number": "10"})
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                result = await call(db, session, **args)
                assert result["status"] == "held"
        assert await read(db, "owner") == original
    run(scenario)


@pytest.mark.parametrize("native_source", ["owner", "settings"])
def test_native_cutover_refuses_new_operational_fee(monkeypatch, native_source):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db)
        if native_source == "owner":
            await db.mz2_atomic_owners.insert_one({"_id": "owner", "ledger_backend_state": "v2_active"})
        else:
            await db.settings.insert_one({"user_id": "owner",
                "mezan2_financial_cutover": {"status": "active"}})
        control = await db.mz2_atomic_owners.find_one({"_id": "owner"})
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                result = await call(db, session)
                assert result == {"status": "held", "reason": "shipping_direct_accounting_inactive_required"}
        assert await read(db, "owner") == original
        assert await db.mz2_atomic_owners.find_one({"_id": "owner"}) == control
    run(scenario)


def test_cutover_after_snapshot_aborts_transaction_and_retry_holds(monkeypatch):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db)
        await db.mz2_atomic_owners.insert_one({"_id": "owner", "revision": 1,
                                              "ledger_backend_state": "v2_inactive"})
        import operational_new_shipping_posting as writer
        real = writer.review_candidate
        attempts = 0
        async def cutover_after_read(*args, **kwargs):
            nonlocal attempts
            result = await real(*args, **kwargs)
            attempts += 1
            if attempts == 1:
                # Independently commit the same control row while the
                # operational writer still owns its earlier snapshot.
                await db.mz2_atomic_owners.update_one({"_id": "owner"}, {
                    "$set": {"ledger_backend_state": "v2_active"},
                    "$inc": {"revision": 1}})
            return result
        monkeypatch.setattr(writer, "review_candidate", cutover_after_read)
        async with await db.client.start_session() as session:
            async def commit(active):
                return await call(db, active)
            result = await session.with_transaction(commit, read_concern=ReadConcern("snapshot"),
                                                   write_concern=WriteConcern("majority"))
        assert result == {"status": "held", "reason": "shipping_direct_accounting_inactive_required"}
        assert await read(db, "owner") == original
        control = await db.mz2_atomic_owners.find_one({"_id": "owner"})
        assert control["ledger_backend_state"] == "v2_active" and control["revision"] == 2
        assert attempts == 1
    run(scenario)


def test_concurrent_duplicate_transactions_post_exactly_once(monkeypatch):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db)
        await db.mz2_atomic_owners.insert_one({"_id":"owner","revision":1,
                                              "ledger_backend_state":"v2_inactive"})
        async def one():
            async with await db.client.start_session() as session:
                async def commit(active):
                    return await call(db, active)
                return await session.with_transaction(commit, read_concern=ReadConcern("snapshot"),
                                                       write_concern=WriteConcern("majority"))
        results = await asyncio.gather(one(), one())
        assert sorted(r["status"] for r in results) == ["already_posted", "posted"]
        saved = await read(db, "owner")
        assert saved["revision"] == original["revision"] + 1
        assert saved["engine"]["obligations"]["shipping-completed:100"]["confirmed"] == "34.50"
        assert saved["movements"] == original["movements"]
        assert (await db.mz2_atomic_owners.find_one({"_id":"owner"}))["revision"] == 2
    run(scenario)


def test_prepaid_completion_is_not_proof_of_actual_wallet_debit(monkeypatch):
    enable(monkeypatch)
    async def scenario(db):
        data, state = prepaid_fixture(old=False)
        original = {**initial("owner"), **state, "revision": 1}
        await db[STATES].insert_one(deepcopy(original))
        for name, rows in data.items():
            if rows:
                await db[name].insert_many(deepcopy(rows))
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                result = await call(db, session)
                assert result == {"status": "held", "reason": "shipping_direct_prepaid_debit_proof_required"}
        assert await read(db, "owner") == original
        assert await db.mz2_atomic_owners.find_one({"_id":"owner"}) is None
    run(scenario)


async def seed_prepaid(db, *, old=False, inactive_cash=False, activated=True):
    from operational_completed_shipping_admission import initialize_admission
    data, state = prepaid_fixture(old=old)
    if inactive_cash:
        data["mz2_financial_accounts"][0]["status"] = "inactive"
    original = {**initial("owner"), **state, "revision": 1}
    if activated:
        initialize_admission(original, START)
    await db[STATES].insert_one(deepcopy(original))
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    return original


@pytest.mark.parametrize("abort", [False, True])
def test_prepaid_direct_pair_is_atomic_and_matches_canonical_refresh(monkeypatch, abort):
    enable(monkeypatch)
    monkeypatch.setenv(PREPAID_FLAG, "1")
    async def scenario(db):
        original = await seed_prepaid(db)
        async with await db.client.start_session() as session:
            session.start_transaction(read_concern=ReadConcern("snapshot"),
                                      write_concern=WriteConcern("majority"))
            result = await call(db, session)
            assert result["status"] == "posted", result
            assert result["obligation_id"] == "shipping-prepaid:100"
            assert result["movement_id"] == "shipping-prepaid-payment:100"
            if abort:
                await session.abort_transaction()
            else:
                await session.commit_transaction()
        saved = await read(db, "owner")
        if abort:
            assert saved == original
            return
        assert saved["revision"] == original["revision"] + 1
        move, = saved["movements"]
        assert (move["amount"], move["direction"], move["bank_id"]) == ("34.50", "outgoing", "salla-cash")
        assert move["allocations"] == [{"obligation_id": "shipping-prepaid:100", "amount": "34.50"}]
        assert saved["engine"]["obligations"]["shipping-prepaid:100"]["confirmed"] == "34.50"
        assert saved["engine"]["as_of"] == original["engine"]["as_of"]
        assert saved["openings"] == original["openings"]
        from operational_balance_service import report
        position = report(saved)
        courier = next(row for row in position["parties"] if row["party_type"] == "courier")
        wallet = next(row for row in position["parties"] if row["party_type"] == "cash")
        assert courier["outstanding_payable"] == "0.00"
        assert wallet["actual"] == "-34.50"
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                replay = await call(db, session)
                assert replay["status"] == "already_posted", replay
        assert await read(db, "owner") == saved
        sources = await collect_sources(db, "owner", START, NOW, operational_state=saved)
        refreshed = reconcile(saved, sources, NOW)
        assert refreshed["movements"] == saved["movements"]
        assert refreshed["engine"]["obligations"]["shipping-prepaid:100"] == saved["engine"]["obligations"]["shipping-prepaid:100"]
    run(scenario)


@pytest.mark.parametrize("block", ["old_order", "inactive_cash", "no_activation", "previous_payment"])
def test_prepaid_new_gate_cannot_duplicate_or_change_old_balances(monkeypatch, block):
    enable(monkeypatch)
    monkeypatch.setenv(PREPAID_FLAG, "1")
    async def scenario(db):
        original = await seed_prepaid(db, old=block == "old_order",
            inactive_cash=block == "inactive_cash", activated=block != "no_activation")
        if block == "previous_payment":
            movement = {"id": "prior-purchase", "order_number": "10", "bank_id": "salla-cash",
                        "direction": "outgoing", "kind": "payment", "amount": "34.50",
                        "party_type": "cash", "party_id": "salla-cash", "currency": "SAR", "allocations": []}
            await db[STATES].update_one({"_id": "owner"}, {"$push": {"movements": movement}})
            original["movements"].append(movement)
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                result = await call(db, session)
                assert result["status"] == "held", result
        assert await read(db, "owner") == original
    run(scenario)
