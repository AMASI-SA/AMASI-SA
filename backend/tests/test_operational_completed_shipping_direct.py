"""Prospective single-order deferred posting with real isolated Mongo.

No production endpoint, no source/event trigger and no historical replay.
"""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from operational_balance_store import STATES, initial, read
from operational_balance_sources import collect_sources
from operational_balance_engine import reconcile
from operational_new_shipping_posting import FLAG, CUTOFF, post_new_deferred_shipping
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
