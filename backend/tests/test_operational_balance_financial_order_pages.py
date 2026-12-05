"""Capacity and global parity across page boundaries on an isolated MongoDB."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import patch

from bson import ObjectId
import pytest

from operational_balance_engine import reconcile
import operational_balance_sources as sources
import operational_order_read_pages as pages
from test_operational_balance_order_source_batches import db  # explicit loopback, per-test DB
from test_operational_balance_delivery_cutover import active
from test_operational_balance_sources import START, NOW, order

pytestmark = pytest.mark.asyncio


async def test_real_cursor_over_old_cap_reconciles_complete_cohort_and_old_edits(db, monkeypatch):
    count = 20003
    collection = db.unified_orders
    for i in range(1, count + 1, 1000):
        await collection.insert_many([{"_id": j, "user_id": "owner", "order_number": str(j),
            "raw_by_source": {"salla_direct": {"id": str(j), "reference_id": str(j),
                "created_at": "2020-01-01T00:00:00Z", "items": []}}}
            for j in range(i, min(i + 1000, count+1))])
    await collection.insert_one({"user_id":"unrelated", "order_number":"foreign"})
    last = order(id=str(count), reference_id=str(count), payment_method="mada")
    last.update(_id=count, order_number=str(count))
    await collection.replace_one({"_id": count}, last)
    old = order(id="2", reference_id="2")
    # An old record collides with the newest across 200 page boundaries.
    await collection.update_one({"_id": 1}, {"$set": {"raw_by_source.salla_direct.id": str(count)}})
    # An edit to a previously created record must be included on the next run.
    old.update(_id=2, order_number="2")
    await collection.replace_one({"_id": 2}, old)
    prior = active()
    untouched = deepcopy(prior)
    monkeypatch.setattr('operational_financial_activity.now', lambda: NOW)
    actual = await sources.collect_sources(db, 'owner', START, NOW, operational_state=prior)
    assert any(i['code'] == 'canonical_order_identity_ambiguous' for i in actual['issues'])
    assert '2' in {o['id'] for o in actual['orders']}
    assert str(count) not in {o['id'] for o in actual['orders']}

    # The original full reducer and every non-order authority are exercised.
    # Only the independent reference read is allowed to materialize the cohort.
    reader = sources.refresh_source_rows
    async def reference(database, owner, collection):
        if collection != 'unified_orders':
            return await reader(database, owner, collection)
        return await sources._source_cursor(database, owner, collection, refresh=True).to_list(count+1)
    with patch.object(sources, 'refresh_source_rows', reference):
        expected = await sources.collect_sources(db, 'owner', START, NOW, operational_state=prior)
    assert actual == expected
    assert reconcile(prior, actual, NOW) == reconcile(prior, expected, NOW)
    assert untouched == prior
    assert await db.operational_balance_states_v1.count_documents({}) == 0

    # Publish through the actual financial CAS, including profit reads and the
    # final receipt. A later failed full read must leave that revision intact.
    from fastapi import HTTPException
    from operational_balance_service import refresh
    from operational_balance_store import STATES, initial, read
    seeded = {**initial('owner'), **untouched, 'revision': 1}
    await db[STATES].insert_one(deepcopy(seeded))
    committed = await refresh(db, 'owner', clock=NOW)
    assert committed['engine']['as_of'] == NOW and committed['revision'] == 2
    assert committed['openings'] == seeded['openings']
    assert committed['movements'] == seeded['movements']
    monkeypatch.setattr(pages, 'MAX_STORED_BYTES', 1)
    with pytest.raises(HTTPException) as failed:
        await refresh(db, 'owner', clock=NOW)
    assert failed.value.detail['source_collection'] == 'unified_orders'
    assert await read(db, 'owner') == committed


async def test_authenticated_pages_preserve_bson_abort_and_close(db, monkeypatch):
    await db.unified_orders.insert_many([{"user_id":"owner", "order_number":str(i),
        "raw_by_source":{"salla_direct":{"id":ObjectId(), "created_at":datetime.now(timezone.utc),
            "other":{"value": 14.5}, "private":"synthetic-secret" * 50}}} for i in range(240)])
    with pages.order_page_scope():
        rows = await sources.refresh_source_rows(db, 'owner', 'unified_orders')
        assert isinstance(rows, pages.OrderPages) and len(rows) == 240
        handle = rows.file
        handle.seek(0)
        assert b"synthetic-secret" not in handle.read()
        expected = await sources._source_cursor(db, 'owner', 'unified_orders', refresh=True).to_list(241)
        assert list(rows) == list(rows) == expected
        assert dict(rows.get_rows([101, 0, 199])) == {i: expected[i] for i in [101, 0, 199]}
    assert handle.closed
    monkeypatch.setattr(pages, 'MAX_STORED_BYTES', 1)
    with pages.order_page_scope(), pytest.raises(ValueError, match="operational_source_scope_too_large"):
        await sources.refresh_source_rows(db, 'owner', 'unified_orders')
    assert await db.general_ledger.count_documents({}) == 0


@pytest.mark.parametrize("kind", ["approved_tariff", "conflicting_cod", "native_driver_fee",
    "driver_collection", "dated_courier", "undated_delivery", "prepaid_completion",
    "completed_capture", "split_tender", "shared_waybill_on_future_cancelled_order"])
async def test_paged_financial_evidence_replay_matches_complete_reader(db, monkeypatch, kind):
    from test_operational_balance_order_source_projection import parity_fixture
    data, prior = await asyncio.to_thread(parity_fixture, kind)
    prior = deepcopy(prior if prior is not None else active())
    untouched = deepcopy(prior)
    # Force each witness into a different page without changing any authority.
    monkeypatch.setattr(pages, "PAGE_ROWS", 1)
    monkeypatch.setattr("operational_financial_activity.now", lambda: NOW)
    await db.unified_orders.insert_one({"user_id": "owner", "order_number": "historical-extra",
        "raw_by_source": {"salla_direct": {"id": "historical-extra",
            "reference_id": "historical-extra", "created_at": "2020-01-01T00:00:00Z"}}})
    for name, documents in data.items():
        if documents:
            await db[name].insert_many(deepcopy(documents))
    actual = await sources.collect_sources(db, 'owner', START, NOW, operational_state=prior)
    with patch.object(sources, 'order_page_sink', return_value=None):
        expected = await sources.collect_sources(db, 'owner', START, NOW, operational_state=prior)
    assert actual == expected
    assert reconcile(prior, actual, NOW) == reconcile(prior, expected, NOW)
    assert prior == untouched


async def test_next_attempt_reads_old_source_corrections_and_removals(db, monkeypatch):
    monkeypatch.setattr(pages, 'PAGE_ROWS', 1)
    for n in range(2):
        doc = order(id=str(n+100), reference_id=str(n+10))
        doc.update(_id=n, order_number=str(n+10))
        await db.unified_orders.insert_one(doc)
    first = await sources.collect_sources(db, 'owner', START, NOW)
    assert {row['id'] for row in first['orders']} == {'100', '101'}
    # Only the native source changes. No later creation date or update timestamp.
    await db.unified_orders.update_one({'_id': 0}, {'$set': {'raw_by_source.salla_direct.id': '101'}})
    second = await sources.collect_sources(db, 'owner', START, NOW)
    assert not second['orders']
    assert any(i['code'] == 'canonical_order_identity_ambiguous' for i in second['issues'])
    await db.unified_orders.delete_one({'_id': 0})
    third = await sources.collect_sources(db, 'owner', START, NOW)
    assert {row['id'] for row in third['orders']} == {'101'}
    assert await db.operational_balance_states_v1.count_documents({}) == 0


async def test_concurrent_owner_pages_do_not_share_payloads_or_cleanup(db, monkeypatch):
    owners = ['first', 'second']
    monkeypatch.setattr(pages, 'PAGE_ROWS', 1)
    for owner in owners:
        await db.unified_orders.insert_many([{'user_id': owner, 'order_number': str(n)} for n in range(3)])
    opened = {owner: asyncio.Event() for owner in owners}
    first_closed = asyncio.Event()
    handles = {}

    async def read(owner, other):
        with pages.order_page_scope():
            rows = await sources.refresh_source_rows(db, owner, 'unified_orders')
            handles[owner] = rows.file
            opened[owner].set()
            await asyncio.wait_for(opened[other].wait(), 5)
            assert handles[other] is not handles[owner]
            if owner == 'second':
                await asyncio.wait_for(first_closed.wait(), 5)
                assert handles[other].closed
            assert [row['user_id'] for row in rows] == [owner] * 3
        assert handles[owner].closed
        if owner == 'first':
            first_closed.set()

    await asyncio.gather(read('first', 'second'), read('second', 'first'))


async def test_cancel_during_page_write_joins_before_file_close(db, monkeypatch):
    from threading import Event
    from operational_read_runtime import load_collections
    await db.unified_orders.insert_many([{'user_id': 'owner', 'order_number': str(n)} for n in range(3)])
    monkeypatch.setattr(pages, 'PAGE_ROWS', 1)
    started, release = Event(), Event()
    handles = []
    original = pages.OrderPages._flush

    def held_write(self):
        original(self)
        if not handles:
            handles.append(self.file)
            started.set()
            assert release.wait(5)

    monkeypatch.setattr(pages.OrderPages, '_flush', held_write)

    async def read():
        with pages.order_page_scope():
            await load_collections(db, 'owner', ['unified_orders'], reader=sources.refresh_source_rows)

    task = asyncio.create_task(read())
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        # It is unsafe to close the spill before its owned writer has joined.
        assert not task.done() and not handles[0].closed
    finally:
        release.set()
        if not task.done():
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert handles[0].closed
    assert await db.operational_balance_states_v1.count_documents({}) == 0


async def test_cost_authority_caps_rehydrated_bytes_and_preserves_large_single_order(db, monkeypatch):
    from bson import BSON
    import order_cost_authority as authority
    from operational_remaining_bundle_sources import _normalized_orders, _copy_item_read_view
    monkeypatch.setattr(pages, 'PAGE_ROWS', 1)
    byte_limit = 12 * 1024
    monkeypatch.setattr(pages, 'AUTHORITY_BATCH_BYTES', byte_limit, raising=False)
    docs = [
        {"user_id": "owner", "order_number": str(n), "raw_by_source": {"salla_direct": {"id": str(n), "reference_id": str(n),
            "items": [{"id": n, "product_id": n, "description": "X" * size}]}}}
        for n, size in ((4, 8000), (2, 4000), (1, 15000), (3, 4000), (5, 1800))
    ]
    await db.unified_orders.insert_many(deepcopy(docs))
    await db[authority.SNAPSHOTS].insert_one({
        "user_id": "owner", "order_number": "4", "order_item_id": "salla:4:4",
        "status": "frozen", "quantity": 1})
    seen = []
    materialize = pages.BundleOrders.batch
    def tracked(self, numbers):
        seen.append(list(numbers))
        return materialize(self, numbers)
    monkeypatch.setattr(pages.BundleOrders, 'batch', tracked)
    normalize = lambda raws: _normalized_orders(raws, _copy_item_read_view)
    with pages.order_page_scope():
        order_rows = await sources.refresh_source_rows(db, 'owner', 'unified_orders')
        raw = pages.RawOrders(order_rows)
        batches = pages.BundleOrders(raw, lambda r: normalize([r])[0])
        actual = await authority.load_order_cost_authority(db, 'owner', batches)
        expected = await authority.load_order_cost_authority(db, 'owner', normalize(list(raw)))
    assert ('4', 'salla:4:4') in actual['lines']
    assert actual['lines'] == expected['lines'] and actual['composite_products'] == expected['composite_products']
    assert [number for batch in seen for number in batch] == ['1', '2', '3', '4', '5']
    sizes = {d['raw_by_source']['salla_direct']['reference_id']: len(BSON.encode(d)) for d in docs}
    assert all(len(batch) == 1 or sum(sizes[n] for n in batch) <= byte_limit for batch in seen)
    assert any(len(batch) > 1 for batch in seen)  # small orders still share DB queries
