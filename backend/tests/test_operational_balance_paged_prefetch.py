"""Isolated Mongo parity, bounded concurrency and fail-closed paged reads."""
import asyncio
from datetime import datetime, timezone
import os
from urllib.parse import urlsplit

from bson import BSON, Decimal128, Int64
from fastapi import HTTPException
import pytest

import operational_audit_prefetch as prefetch
import operational_balance_archive as archive
import operational_balance_store as store
import operational_demand_refresh as demand
import operational_state_pages as pages
from demand_read_mongo_fixture import read_db, read_mongo_uri as demand_read_mongo_uri
from test_operational_balance_demand_refresh import Request


@pytest.fixture(scope="session")
def read_mongo_uri(tmp_path_factory, request):
    # The stock gate also runs this file but advertises its owned replica
    # via the MZ2/operational names instead of the demand-read name.
    if not (os.environ.get("DEMAND_READ_TEST_MONGO_URI") or os.environ.get("DEMAND_READ_TEST_MONGOD")):
        supplied = {os.environ[name] for name in ("OPERATIONAL_TEST_MONGO_URI", "MZ2_TEST_MONGO_URI")
                    if os.environ.get(name)}
        if supplied:
            assert len(supplied) == 1, "Conflicting isolated Mongo capabilities"
            uri = supplied.pop()
            parsed = urlsplit(uri)
            assert parsed.scheme == "mongodb" and parsed.hostname == "127.0.0.1" and parsed.port
            assert parsed.username is None and parsed.password is None and parsed.path in ("", "/")
            yield uri
            return
    yield from demand_read_mongo_uri.__wrapped__(tmp_path_factory, request)


async def seed(db):
    state = store.initial("owner")
    state.update(revision=7, status="active", started_at="2026-01-01T00:00:00+00:00")
    value = {"proof": "x" * 24000, "amount": Decimal128("123.4500"),
             "count": Int64(9), "date": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    ref, documents = pages._encode("owner", "engine.facts", value, 4096)
    assert ref["leaves"] > 8
    state["engine"]["facts"] = dict(pages.VALUE_MARK)
    state[pages.PAGED] = pages._metadata("owner", {"engine.facts": ref})
    state[archive.SNAPSHOT] = dict(pages.OLD_READER_GUARD)
    await db[archive.AUDIT_PAGES].insert_many(documents)
    await db[store.STATES].insert_one(state)
    return documents


async def read_visible(db, verify, operation=None):
    async def unchanged(state):
        return state
    return await demand.run_visible_refresh(Request(), db, "owner", "owner", verify,
        lambda: store.mutate(db, "owner", operation or unchanged, replacement_state=True))


@pytest.mark.asyncio
async def test_paged_mongo_bson_parity_fewer_gates_and_bounded_reads(read_db, monkeypatch):
    documents = await seed(read_db)
    original_capability = prefetch._collection
    original_read = prefetch._read_raw
    head_before = await read_db[store.STATES].find_one({"_id": "owner"})
    baseline = await store.read(read_db, "owner")
    serial_gates = fast_gates = active = peak = 0
    reads = []

    async def serial_verify():
        nonlocal serial_gates
        serial_gates += 1
    async def fast_verify():
        nonlocal fast_gates
        fast_gates += 1

    monkeypatch.setattr(prefetch, "_collection", lambda db, owner: None)
    serial = await read_visible(read_db, serial_verify)
    monkeypatch.setattr(prefetch, "_collection", original_capability)

    async def observed(collection, owner, ref):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        reads.append(ref["id"])
        try:
            await asyncio.sleep(0)
            return await original_read(collection, owner, ref)
        finally:
            active -= 1

    monkeypatch.setattr(prefetch, "_read_raw", observed)
    fast = await read_visible(read_db, fast_verify)
    assert BSON.encode(fast) == BSON.encode(serial) == BSON.encode(baseline)
    assert len(reads) == len(documents) == len(set(reads))
    assert 1 < peak <= prefetch.PREFETCH_PAGES
    assert active == 0 and fast_gates < serial_gates
    assert await read_db[store.STATES].find_one({"_id": "owner"}) == head_before
    assert await read_db[archive.AUDIT_PAGES].count_documents({}) == len(documents)
    assert await read_db[demand.LEASES].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing", "owner", "data"])
async def test_paged_mongo_corruption_never_calls_financial_operation(read_db, damage):
    documents = await seed(read_db)
    leaf = next(row for row in documents if row["kind"] == "state_leaf_v1")
    collection = read_db[archive.AUDIT_PAGES]
    if damage == "missing":
        await collection.delete_one({"_id": leaf["_id"]})
    else:
        await collection.update_one({"_id": leaf["_id"]}, {"$set":
            {"owner_id": "other"} if damage == "owner" else {"data": b"corrupt"}})
    head_before = await read_db[store.STATES].find_one({"_id": "owner"})
    async def verify():
        pass
    async def forbidden(state):
        pytest.fail("financial operation reached with corrupt immutable page")
    with pytest.raises(HTTPException) as caught:
        await read_visible(read_db, verify, forbidden)
    assert caught.value.detail["code"] == "operational_audit_archive_invalid"
    assert await read_db[store.STATES].find_one({"_id": "owner"}) == head_before
    assert await read_db[demand.LEASES].count_documents({}) == 0


@pytest.mark.asyncio
async def test_paged_mongo_joins_prefetch_on_cancel(read_db, monkeypatch):
    await seed(read_db)
    head_before = await read_db[store.STATES].find_one({"_id": "owner"})
    original = prefetch._read_raw
    entered = asyncio.Event()
    release = asyncio.Event()
    active = 0

    async def delayed(collection, owner, ref):
        nonlocal active
        active += 1
        try:
            entered.set()
            await release.wait()
            return await original(collection, owner, ref)
        finally:
            active -= 1

    monkeypatch.setattr(prefetch, "_read_raw", delayed)
    async def verify():
        pass
    async def forbidden(state):
        pytest.fail("financial operation reached after cancellation")
    task = asyncio.create_task(read_visible(read_db, verify, forbidden))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert active == 0
    assert await read_db[store.STATES].find_one({"_id": "owner"}) == head_before
    assert await read_db[demand.LEASES].count_documents({}) == 0
