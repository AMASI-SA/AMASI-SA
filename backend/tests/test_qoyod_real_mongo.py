"""Real Mongo tests. No production fallback and no provider transport."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
import uuid
import json

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from bson.codec_options import CodecOptions

from integrations.qoyod import scheduled_scan as scans
from integrations.qoyod.candidate_orders import build_candidate_audit
from integrations.qoyod.models import ensure_qoyod_indexes
from qoyod_auto_unified import incremental


async def wait_for(predicate, seconds=15):
    async with asyncio.timeout(seconds):
        while not await predicate():
            await asyncio.sleep(.04)


@pytest_asyncio.fixture
async def real_db():
    uri = os.environ.get('QOYOD_TEST_MONGO_URI', '')
    if not uri:
        pytest.skip('QOYOD_TEST_MONGO_URI required; no production fallback')
    assert uri.startswith('mongodb://127.0.0.1:')
    client = AsyncIOMotorClient(uri, tz_aware=True, serverSelectionTimeoutMS=5000)
    assert (await client.admin.command('hello')).get('setName')
    db = client['qoyod_test_' + uuid.uuid4().hex]
    await ensure_qoyod_indexes(db)
    await db.unified_orders.create_index([('user_id', 1), ('order_number', 1)], unique=True)
    await db.unified_orders.create_index([('user_id', 1), ('order_date', -1)])
    children = []
    yield db, children
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
    assert db.name.startswith('qoyod_test_')
    await client.drop_database(db.name)
    client.close()


@pytest.mark.asyncio
async def test_full_invoice_sync_identity_lookup_does_not_scan_archive(real_db):
    """Reproduce the missing index, then exercise normal startup repair."""
    db, _ = real_db
    assert db.name.startswith('qoyod_test_')
    await db.qoyod_invoices.insert_many([
        {'user_id': 'main', 'qoyod_invoice_id': str(i),
         'salla_order_id': f'qoyod-sync:{i}'}
        for i in range(1, 16001)
    ])
    # A provider identity may have historical duplicates. The lookup index
    # must not impose a new uniqueness constraint or remove either record.
    await db.qoyod_invoices.insert_one({
        'user_id': 'main', 'qoyod_invoice_id': '15999',
        'salla_order_id': 'historical-duplicate',
    })
    name = 'qoyod_invoice_provider_id_lookup'
    if name in await db.qoyod_invoices.index_information():
        await db.qoyod_invoices.drop_index(name)
    query = {'user_id': 'main', 'qoyod_invoice_id': '15999'}

    async def explain():
        plan = await db.command('explain', {
            'find': 'qoyod_invoices', 'filter': query,
        }, verbosity='executionStats')
        return plan['executionStats']

    baseline = await explain()
    assert baseline['nReturned'] == 2
    assert baseline['totalDocsExamined'] >= 16000
    await ensure_qoyod_indexes(db)
    await ensure_qoyod_indexes(db)
    repaired = await explain()
    assert repaired['nReturned'] == 2
    assert repaired['totalDocsExamined'] <= 2
    assert repaired['totalKeysExamined'] <= 2
    assert await db.qoyod_invoices.count_documents(query) == 2


def spawn(db, children, action, label):
    path = Path(__file__).with_name('qoyod_mongo_process_worker.py')
    child = subprocess.Popen([sys.executable, str(path), db.name, action, label],
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    children.append(child)
    return child


@pytest.mark.asyncio
async def test_scheduled_and_manual_workers_exclude_each_other_and_renew(real_db):
    db, children = real_db
    spawn(db, children, 'scheduled_scan', 'scheduled')
    spawn(db, children, 'manual_scan', 'manual')
    async def ready():
        return await db.test_workers.count_documents({'ready': True}) == 2
    await wait_for(ready)
    await db.test_control.insert_one({'_id': 'start'})
    async def attempted():
        return await db.test_workers.count_documents({'accepted': {'$exists': True}}) == 2
    await wait_for(attempted)
    assert await db.test_workers.count_documents({'accepted': True}) == 1
    assert len({row['pid'] async for row in db.test_workers.find({})}) == 2
    initial = await db.qoyod_full_scans.find_one({'_id': 'main'})
    async def renewed():
        current = await db.qoyod_full_scans.find_one({'_id': 'main'})
        return current['lease_until'] > initial['lease_until'] + timedelta(seconds=10)
    await wait_for(renewed, seconds=30)  # Actual production 20-second heartbeat.
    assert not (await scans.request_scan(db, tenant='main', owner='owner', manual=True))['accepted']
    assert (await db.test_control.find_one({'_id': 'peak'}))['count'] == 1
    await db.test_control.insert_one({'_id': 'release'})
    async def done():
        return await db.test_workers.count_documents({'done': True}) == 2
    await wait_for(done)
    assert (await scans.read_scan(db, tenant='main', owner='owner'))['report']['ok']


@pytest.mark.asyncio
async def test_worker_crash_recovers_in_same_slot_after_expiry(real_db):
    db, children = real_db
    child = spawn(db, children, 'crash_scan', 'crashing')
    await db.test_control.insert_one({'_id': 'start'})
    async def entered():
        return await db.test_workers.find_one({'_id': 'crashing', 'entered': True})
    await wait_for(entered)
    old = await db.qoyod_full_scans.find_one({'_id': 'main'})
    child.kill()  # Only this fixture's synthetic process, never an app worker.
    child.wait(timeout=10)
    async def expired():
        return datetime.now(timezone.utc) >= old['lease_until']
    await wait_for(expired, seconds=6)
    async def replacement(*args, **kwargs):
        return {'ok': True, 'rows': ['recovered']}, {'count': 0, 'complete': True}
    result = await scans.request_scan(db, tenant='main', owner='owner', manual=True, executor=replacement)
    assert result['accepted'] is True
    await asyncio.gather(*list(scans._TASKS))
    assert (await scans.read_scan(db, tenant='main', owner='owner'))['report']['rows'] == ['recovered']
    # A resumed stale worker cannot publish over the replacement.
    await scans._run(db, 'main', 'owner', old, replacement)
    saved = await db.qoyod_full_scans.find_one({'_id': 'main'})
    assert saved['token'] != old['token']


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_send_lock_allows_only_one_worker_to_create_invoice(real_db, failed):
    db, children = real_db
    if failed:
        await db.qoyod_manual_send_locks.insert_one({'user_id': 'main', 'order_number': 'same-order',
            'lock_id': 'failed-attempt', 'status': 'failed'})
    action = 'failed_lock' if failed else 'fresh_lock'
    spawn(db, children, action, 'sender-a')
    spawn(db, children, action, 'sender-b')
    await db.test_control.insert_one({'_id': 'start'})
    async def done():
        return await db.test_workers.count_documents({'done': True}) == 2
    await wait_for(done)
    assert await db.test_invoice_sink.count_documents({}) == 1
    assert await db.test_workers.count_documents({'lock_won': True}) == 1


def canonical(ref, **extra):
    return {'user_id': 'owner', 'order_number': ref, 'order_date': '2026-11-01',
            'order_status': 'completed', 'payment_method': 'mada', 'payment_status': 'paid',
            'total_amount': 100, **extra}


@pytest.mark.asyncio
async def test_manual_send_durable_job_coalesces_two_processes_and_repeated_clicks(real_db):
    from integrations.qoyod_manual import send_jobs
    db, children = real_db
    owner = {'id': 'owner', 'role': 'owner'}
    await db.users.insert_one(owner)
    await db.qoyod_settings.insert_one({'user_id': 'main', 'security_owner_id': 'owner'})
    await send_jobs.ensure_indexes(db)
    queued = await asyncio.gather(*[
        send_jobs.enqueue(db, user=owner, order_number='same-order', request_id=str(i))
        for i in range(8)])
    assert len({result['job']['id'] for result in queued}) == 1
    spawn(db, children, 'manual_job', 'manual-a')
    spawn(db, children, 'manual_job', 'manual-b')
    async def ready():
        return await db.test_workers.count_documents({'ready': True}) == 2
    await wait_for(ready)
    await db.test_control.insert_one({'_id': 'start'})
    async def entered():
        return await db.test_workers.count_documents({'entered': True}) == 1
    await wait_for(entered)
    async def other_done():
        return await db.test_workers.count_documents({'accepted': False}) == 1
    await wait_for(other_done)
    assert await db.test_invoice_sink.count_documents({}) == 1
    await db.test_control.insert_one({'_id': 'release'})
    async def done():
        return await db.test_workers.count_documents({'done': True}) == 2
    await wait_for(done)
    result = await send_jobs.read_job(db, user=owner, job_id=queued[0]['job']['id'])
    assert result['job']['status'] == 'succeeded'
    assert result['job']['result']['invoice_id'] == 'synthetic-once'
    assert (await send_jobs.enqueue(db, user=owner, order_number='same-order',
                                   operation='retry', request_id='again'))['job']['status'] == 'succeeded'


@pytest.mark.asyncio
async def test_new_event_during_read_survives_checkpoint(real_db):
    db, _ = real_db
    await db.unified_orders.insert_one(canonical('new', payment_status='unpaid'))
    await incremental.mark_dirty(db, 'owner', 'new')
    async def event_during_read(inner, **kwargs):
        old = await build_candidate_audit(inner, **kwargs)
        await inner.unified_orders.update_one({'order_number': 'new'}, {'$set': {'payment_status': 'paid'}})
        await incremental.mark_dirty(inner, 'owner', 'new')
        return old
    first = await incremental.discover(db, 'owner', event_during_read)
    assert not first['orders']
    assert (await db.qoyod_order_followup.find_one({'order_number': 'new'}))['priority'] == 0
    second = await incremental.discover(db, 'owner', build_candidate_audit)
    assert [r['order_number'] for r in second['orders']] == ['new']


@pytest.mark.asyncio
async def test_recovery_replays_page_after_partial_failure_without_losing_orders(real_db, monkeypatch):
    db, _ = real_db
    await db.unified_orders.insert_many([canonical(str(i).zfill(4)) for i in range(250)])
    original = incremental.write_batch
    async def fail_after_persist(collection, operations):
        await original(collection, operations)
        raise RuntimeError('synthetic crash before checkpoint')
    monkeypatch.setattr(incremental, 'write_batch', fail_after_persist)
    with pytest.raises(RuntimeError):
        await incremental.recover_page(db, 'owner')
    assert await db.qoyod_followup_cursors.count_documents({}) == 0
    monkeypatch.setattr(incremental, 'write_batch', original)
    for _ in range(4):
        await incremental.recover_page(db, 'owner')
        await db.qoyod_followup_cursors.update_many({}, {'$unset': {'next_sweep_at': ''}})
    assert await db.qoyod_order_followup.count_documents({}) == 250
    await db.unified_orders.insert_one(canonical('0000-missed'))
    await incremental.recover_page(db, 'owner')
    assert await db.qoyod_order_followup.find_one({'order_number': '0000-missed'})


@pytest.mark.asyncio
async def test_declared_indexes_exist_and_queue_reads_use_them(real_db):
    db, _ = real_db
    index = await db.qoyod_order_followup.index_information()
    assert index['qoyod_followup_owner_order']['unique'] is True
    assert index['qoyod_followup_due']['key'] == [('user_id', 1), ('priority', 1), ('next_check_at', 1), ('order_number', 1)]
    await incremental.mark_dirty(db, 'owner', 'one')
    plan = await db.command('explain', {'find': 'qoyod_order_followup',
        'filter': {'user_id': 'owner', 'priority': 0, 'next_check_at': {'$lte': datetime.now(timezone.utc)}},
        'sort': {'next_check_at': 1, 'order_number': 1}, 'limit': 50}, verbosity='executionStats',
        codec_options=CodecOptions(unicode_decode_error_handler='replace'))
    # This Windows Mongo build emits invalid UTF-8 in serverInfo.host only.
    # Do not weaken the application data codec or hide malformed plan values.
    def replacement_paths(value, path=''):
        if isinstance(value, dict):
            return [p for k, v in value.items() for p in replacement_paths(v, f'{path}.{k}')]
        if isinstance(value, list):
            return [p for i, v in enumerate(value) for p in replacement_paths(v, f'{path}[{i}]')]
        return [path] if isinstance(value, str) and '\ufffd' in value else []
    assert set(replacement_paths(plan)) <= {'.serverInfo.host'}
    assert 'qoyod_followup_due' in str(plan['queryPlanner']['winningPlan'])
    assert plan['executionStats']['totalDocsExamined'] <= 1
    assert (await db.qoyod_scan_views.index_information())['qoyod_scan_view_generation']['unique'] is True


@pytest.mark.asyncio
async def test_committed_intake_hint_is_acknowledged_only_after_queue_persistence(real_db, monkeypatch):
    db, _ = real_db
    await db.unified_orders.insert_one(canonical('committed', qoyod_followup_dirty=True, qoyod_followup_revision='r1'))
    original = incremental.write_batch
    async def crash_after_queue(collection, operations):
        if collection.name == 'unified_orders':
            raise RuntimeError('synthetic crash before acknowledgement')
        await original(collection, operations)
    monkeypatch.setattr(incremental, 'write_batch', crash_after_queue)
    with pytest.raises(RuntimeError):
        await incremental.drain_dirty_page(db, 'owner')
    assert (await db.unified_orders.find_one({'order_number': 'committed'}))['qoyod_followup_dirty'] is True
    assert await db.qoyod_order_followup.count_documents({}) == 1

    monkeypatch.setattr(incremental, 'write_batch', original)
    assert await incremental.drain_dirty_page(db, 'owner') == 1
    assert (await db.unified_orders.find_one({'order_number': 'committed'}))['qoyod_followup_dirty'] is False
    assert await db.qoyod_order_followup.count_documents({}) == 1


@pytest.mark.asyncio
async def test_canonical_hint_commits_or_rolls_back_with_restricted_order_transaction(real_db):
    from orders_db import upsert_order
    from operational_atomic import operational_owner
    db, _ = real_db
    await db.mz2_atomic_owners.insert_one({'_id': 'owner', 'revision': 0, 'writes_paused': True, 'control_revision': 0})
    async def aborted(scoped):
        await upsert_order(scoped, 'owner', 'atomic', canonical('atomic'), source='make')
        raise RuntimeError('synthetic transaction rollback')
    with pytest.raises(RuntimeError):
        await operational_owner(db, 'owner', aborted)
    assert await db.unified_orders.count_documents({}) == 0
    assert await db.qoyod_order_followup.count_documents({}) == 0
    async def committed(scoped):
        return await upsert_order(scoped, 'owner', 'atomic', canonical('atomic'), source='make')
    await operational_owner(db, 'owner', committed)
    stored = await db.unified_orders.find_one({'order_number': 'atomic'})
    assert stored['qoyod_followup_dirty'] is True
    assert await db.qoyod_order_followup.count_documents({}) == 0
    await incremental.drain_dirty_page(db, 'owner')
    assert await db.qoyod_order_followup.count_documents({}) == 1


@pytest.mark.asyncio
async def test_indexed_invoice_lookup_preserves_proof_and_avoids_history_scan(real_db):
    db, _ = real_db
    refs = ['plan-b', 'official', 'raw', 'alias-only']
    await db.unified_orders.insert_many([canonical(ref) for ref in refs])
    invoices = [
        {'reference': 'plan-b', 'source': 'plan_b_send'},
        {'qoyod_official_reference': 'official', 'reference_provenance': 'qoyod.reference'},
        {'raw_response': {'reference': 'raw'}},
        {'external_reference': 'alias-only', 'reference': 'alias-only', 'source': 'synced_from_qoyod'},
    ]
    invoices += [{'reference': f'history-{i}', 'source': 'plan_b_send'} for i in range(1000)]
    await db.qoyod_invoices.insert_many([
        {'user_id': 'main', 'qoyod_invoice_id': str(i + 1), 'salla_order_id': str(i), **row}
        for i, row in enumerate(invoices)
    ])
    captured = []
    class Invoices:
        def find(self, query, projection):
            captured.append(query)
            return db.qoyod_invoices.find(query, projection)
    class TracedDB:
        qoyod_invoices = Invoices()
        def __getattr__(self, name):
            return getattr(db, name)
    args = dict(orders_user_id='owner', markers_user_id='main', order_numbers=refs,
                lightweight=True, include_inbox_evidence=False)
    before = await build_candidate_audit(db, **args)
    after = await build_candidate_audit(TracedDB(), **args, indexed_reference_lookup=True)
    assert before['sent_references'] == after['sent_references'] == {'plan-b', 'official', 'raw'}
    assert before['unsent_references'] == after['unsent_references'] == {'alias-only'}
    plan = await db.command('explain', {'find': 'qoyod_invoices', 'filter': captured[0],
        'sort': {'issue_date': -1, 'created_at': -1}}, verbosity='executionStats',
        codec_options=CodecOptions(unicode_decode_error_handler='replace'))
    def indexes(value):
        if isinstance(value, dict):
            return ([value['indexName']] if 'indexName' in value else []) + [x for v in value.values() for x in indexes(v)]
        return [x for v in value for x in indexes(v)] if isinstance(value, list) else []
    assert '\ufffd' not in json.dumps({k: v for k, v in plan.items() if k != 'serverInfo'}, ensure_ascii=False, default=str)
    names = set(indexes(plan['queryPlanner']['winningPlan']))
    assert names == {'qoyod_invoice_reference', 'qoyod_invoice_official_reference', 'qoyod_invoice_raw_reference'}
    assert plan['executionStats']['totalDocsExamined'] <= 2 * len(refs)
    assert plan['executionStats']['nReturned'] == 3
    target = os.environ.get('QOYOD_EVIDENCE_DIR')
    if target:
        (Path(target) / 'real-mongo-indexes.json').write_text(json.dumps({
            'invoice_history_rows': 1004, 'lookup_references': 4,
            'winning_indexes': sorted(names),
            'docs_examined': plan['executionStats']['totalDocsExamined'],
            'keys_examined': plan['executionStats']['totalKeysExamined'],
            'returned': plan['executionStats']['nReturned'],
            'diagnostic_host_omitted': True,
        }, indent=2) + '\n', encoding='utf-8')


@pytest.mark.asyncio
async def test_real_sender_success_then_retry_creates_only_one_invoice(real_db, monkeypatch):
    from cryptography.fernet import Fernet
    from unittest.mock import AsyncMock
    import httpx
    from tests.test_qoyod_manual_send_plan_b import test_send_happy_path_creates_invoice_and_payment
    db, _ = real_db
    monkeypatch.setenv('QOYOD_TOKEN_ENC_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('QOYOD_API_BASE', 'https://qoyod.invalid/2.0')
    monkeypatch.setattr(httpx.AsyncClient, 'request', AsyncMock(side_effect=AssertionError('unexpected real transport')))
    # Reuse the public sender test with REAL storage/locks. Its provider
    # transport alone is synthetic; it asserts one invoice/payment and blocks
    # the second call with already_sent before another provider request.
    await test_send_happy_path_creates_invoice_and_payment(db)
    lock = await db.qoyod_manual_send_locks.find_one({'order_number': 'A200'})
    assert lock['status'] == 'succeeded'
    assert await db.qoyod_invoices.count_documents({'reference': 'A200'}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('actor', ['manual-ui', 'auto-plan-b:real-test'])
async def test_real_sender_unknown_reference_never_creates_invoice(real_db, monkeypatch, actor):
    from tests import test_qoyod_manual_send_plan_b as sender_tests
    db, _ = real_db
    original_seed = sender_tests._seed_settings
    async def seed_with_old_display(inner, **kwargs):
        await original_seed(inner, **kwargs)
        await inner.qoyod_settings.update_one({'user_id': 'main'}, {'$set': {'last_successful_scan_summary': {
            'count': 0, 'complete': True, 'orders_user_id': 'main',
            'verified_at': '2026-07-01T00:00:00+00:00', 'expires_at': '2026-07-01T00:15:00+00:00'}}})
    monkeypatch.setattr(sender_tests, '_seed_settings', seed_with_old_display)
    await sender_tests.test_unknown_qoyod_reference_lookup_never_reaches_a_write(db, monkeypatch, 503, actor)
    assert await db.qoyod_invoices.count_documents({}) == 0
    assert (await db.qoyod_manual_send_locks.find_one({}))['status'] == 'failed'


@pytest.mark.asyncio
async def test_prelookup_transfer_has_one_winner_and_fences_old_finalization(real_db):
    from integrations.qoyod_manual import reference_review as review
    from integrations.qoyod_manual.send import _acquire_lock, _finalize_lock, ManualSendRefused
    from tests.test_qoyod_reference_review import prelookup_case
    db, _ = real_db
    _, lock, _ = prelookup_case()
    await db.qoyod_manual_send_locks.insert_one(lock)
    saved = await db.qoyod_manual_send_locks.find_one({'order_number': '123'})
    previous = review.prelookup_lock_snapshot(saved, 'main', '123')
    results = await asyncio.gather(*[
        _acquire_lock(db, user_id='main', order_number='123', actor=actor,
                      expected_prelookup_lock=previous)
        for actor in ('reviewer-one', 'reviewer-two')], return_exceptions=True)
    winners = [value for value in results if isinstance(value, str)]
    assert len(winners) == 1
    assert sum(isinstance(value, ManualSendRefused) for value in results) == 1
    await _finalize_lock(db, user_id='main', order_number='123', lock_id=lock['lock_id'],
                         status='failed', error={'code': 'old-worker-returned'})
    with pytest.raises(review.ReviewRequired):
        await review.mark_reference_phase(db, 'main', '123', lock['actor'], lock['lock_id'], before_lookup=False)
    current = await db.qoyod_manual_send_locks.find_one({'order_number': '123'})
    assert current['lock_id'] == winners[0]
    assert current['status'] == 'in_progress' and current['last_error'] is None
    assert 'reference_phase' not in current
    assert await db.qoyod_manual_send_locks.count_documents({}) == 1


@pytest.mark.asyncio
async def test_prelookup_transfer_fences_real_sender_paused_in_reference_get(real_db):
    from tests.test_qoyod_reference_review import paused_sender_transfer
    db, _ = real_db
    await paused_sender_transfer(db)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed_field', ['write_phase', 'invoice_id', 'phase_time', 'actor', 'started_at'])
async def test_prelookup_transfer_loses_cas_if_old_worker_advances(real_db, changed_field):
    from types import SimpleNamespace
    from integrations.qoyod_manual import reference_review as review
    from integrations.qoyod_manual.send import _acquire_lock, ManualSendRefused
    from tests.test_qoyod_reference_review import prelookup_case
    db, _ = real_db
    _, lock, _ = prelookup_case()
    coll = db.qoyod_manual_send_locks
    await coll.insert_one(lock)
    previous = review.prelookup_lock_snapshot(await coll.find_one({'order_number': '123'}), 'main', '123')
    at_cas, continue_cas = asyncio.Event(), asyncio.Event()

    class PausedCollection:
        create_index = coll.create_index
        find_one = coll.find_one

        async def update_one(self, selector, update):
            at_cas.set()
            await continue_cas.wait()
            return await coll.update_one(selector, update)

    task = asyncio.create_task(_acquire_lock(SimpleNamespace(qoyod_manual_send_locks=PausedCollection()),
        user_id='main', order_number='123', actor='reviewer', expected_prelookup_lock=previous))
    await asyncio.wait_for(at_cas.wait(), timeout=5)
    if changed_field == 'write_phase':
        await review.mark_reference_phase(db, 'main', '123', lock['actor'], lock['lock_id'], before_lookup=False)
    else:
        change = {'invoice_id': {'manual_qoyod_invoice_id': '42'},
                  'phase_time': {'reference_phase.at': datetime.now(timezone.utc)},
                  'actor': {'actor': 'other-worker'},
                  'started_at': {'started_at': datetime.now(timezone.utc)}}[changed_field]
        await coll.update_one({'order_number': '123'}, {'$set': change})
    before = await coll.find_one({'order_number': '123'})
    continue_cas.set()
    with pytest.raises(ManualSendRefused):
        await task
    assert await coll.find_one({'order_number': '123'}) == before
