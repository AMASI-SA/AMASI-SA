"""Real-Mongo approval atomicity; run explicitly with a disposable localhost RS.

Not a mock substitute: absence of the replica set fails this acceptance suite.
"""
import asyncio
from copy import deepcopy
from bson import json_util
from fastapi import FastAPI, HTTPException
import httpx
import pytest

from .test_store_delivery_noncash_review import seed, NOW
from operational_balance_store import STATES, mutate
from operational_balance_service import report, create_movement
from operational_driver_review_store import EVENTS, ReviewDatabase
import operational_driver_payment_review as service


def run(fn):
    import os
    from urllib.parse import urlparse, parse_qs
    from uuid import uuid4
    from motor.motor_asyncio import AsyncIOMotorClient
    uri = os.environ.get('MZ2_TEST_MONGO_URI') or os.environ.get('OPERATIONAL_TEST_MONGO_URI', '')
    parsed = urlparse(uri)
    assert parsed.scheme == 'mongodb' and parsed.hostname in {'127.0.0.1', 'localhost', '::1'}
    assert not parsed.username and not parsed.password and parse_qs(parsed.query).get('replicaSet')
    async def execute():
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        database = client['operational_driver_review_test_' + uuid4().hex]
        try:
            assert (await client.admin.command('hello')).get('setName')
            return await fn(database)
        finally:
            await client.drop_database(database.name)
            client.close()
    return asyncio.run(execute())


async def snapshot(db):
    return {name: sorted(json_util.dumps(r, sort_keys=True) for r in await db[name].find({}).to_list(None))
            for name in await db.list_collection_names() if not name.startswith('system.')}


def test_driver_approval_and_replay_require_intact_archived_history():
    from operational_balance_archive import AUDIT_PAGES, MARKER, content_key, manifest

    async def scenario(db):
        assignment, payload = await seed(db, 'bank_transfer')
        events = [{'id': 'existing-reconciliation'}]
        key = content_key('owner', 0, events)
        pointer = manifest(1, [{'id': key, 'count': 1}])
        page = {'_id': key, 'owner_id': 'owner', 'start': 0, 'events': events}
        await db[STATES].update_one({'_id': 'owner'}, {'$set': {MARKER: pointer, 'engine.audit': {'tail': []}}})
        await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'revision': 0}}, upsert=True)
        await db.create_collection(EVENTS)

        async def approve():
            return await service.review_payment(db, owner='owner', actor='owner',
                                                assignment_id=assignment, payload=payload, clock=NOW)

        async def must_refuse():
            before = await snapshot(db)
            with pytest.raises(HTTPException) as exc:
                await service.options(db, owner='owner', actor='owner', assignment_id=assignment, clock=NOW)
            assert exc.value.detail['code'] == 'operational_audit_archive_invalid'
            with pytest.raises(HTTPException) as exc:
                await approve()
            assert exc.value.detail['code'] == 'operational_audit_archive_invalid'
            assert await snapshot(db) == before

        await must_refuse()
        await db[AUDIT_PAGES].insert_one(page)
        result = await approve()
        assert await approve() == result
        saved = await db[STATES].find_one({'_id': 'owner'})
        assert saved[MARKER] == pointer and saved['engine']['audit'] == {'tail': []}
        assert sum(m.get('id') == result['movement_id'] for m in saved['movements']) == 1
        await db[AUDIT_PAGES].update_one({'_id': key}, {'$set': {'events.0.id': 'corrupt'}})
        await must_refuse()
    run(scenario)


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
def test_packed_financial_snapshot_approval_and_replay_preserve_all_prior_money(method):
    from operational_balance_archive import SNAPSHOT, compact_financial_snapshot
    from operational_balance_store import read
    async def scenario(db):
        assignment, payload = await seed(db, method)
        original = await read(db, 'owner')
        original['engine']['facts'] = {'retained-proof': {'amount': '17.25', 'evidence': 'unchanged' * 10000}}
        encoded = compact_financial_snapshot(original, 20_000)
        await db[STATES].replace_one({'_id': 'owner', 'owner_id': 'owner'}, encoded)
        result = await service.review_payment(db, owner='owner', actor='owner',
            assignment_id=assignment, payload=payload, clock=NOW)
        assert await service.review_payment(db, owner='owner', actor='owner',
            assignment_id=assignment, payload=payload, clock=NOW) == result
        saved = await read(db, 'owner')
        head = await db[STATES].find_one({'_id': 'owner', 'owner_id': 'owner'})
        assert SNAPSHOT in head
        assert saved['engine']['facts'] == original['engine']['facts']
        assert saved['engine']['obligations']['shipping:order-1'] == original['engine']['obligations']['shipping:order-1']
        assert saved['openings'] == original['openings']
        projection = report(saved)
        assert projection['summary']['actual_liquidity'] == ('1200.00' if method == 'bank_transfer' else '1000.00')
        assert len(saved.get(service.FACTS, {})) == 1
        assert await db[EVENTS].count_documents({'kind': 'decision'}) == 1
        if method == 'card_terminal':
            assert saved['engine']['obligations'][result['obligation_id']]['confirmed'] == '200.00'
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.mz2_shipping_native_events_v2.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
def test_real_concurrent_approval_is_exactly_once_and_preserves_old_order_fees(method, monkeypatch):
    original_single = service.single
    reads = []

    async def traced_single(database, collection, query, code):
        row = await original_single(database, collection, query, code)
        if isinstance(database, ReviewDatabase) and collection in {service.REVIEWS, service.COLLECTIONS, STATES}:
            # Scalar test diagnostics only; never emit financial rows or receipt
            # contents. Keep the actual database/session behavior unchanged.
            reads.append({'attempt': asyncio.current_task().get_name(), 'collection': collection,
                'status': row.get('status'), 'revision': row.get('revision', 1),
                'payment_confirmed': row.get('payment_confirmed'),
                'has_recorded_event': bool(row.get('operational_event_id')),
                'order_identity_matches': None if collection == STATES else
                    (row.get('order_id') == 'order-1' and row.get('order_number') == '1'
                     and row.get('driver_id') == 'driver')})
        return row

    monkeypatch.setattr(service, 'single', traced_single)

    async def scenario(db):
        assignment, payload = await seed(db, method)
        before = await db[STATES].find_one({'_id': 'owner'})
        attempts = [asyncio.create_task(service.review_payment(db, owner='owner', actor='owner',
            assignment_id=assignment, payload=payload, clock=NOW), name=f'approval-{index}') for index in range(3)]
        # Join every attempt before the disposable database is dropped. An early
        # failure must not close Mongo underneath the remaining transactions.
        results = await asyncio.gather(*attempts, return_exceptions=True)
        failures = [{'attempt': index, 'type': type(result).__name__,
                     'code': result.detail.get('code') if isinstance(result, HTTPException)
                             and isinstance(result.detail, dict) else None}
                    for index, result in enumerate(results) if isinstance(result, BaseException)]
        if failures:
            saved_review = await db[service.REVIEWS].find_one({'user_id': 'owner', 'assignment_id': assignment})
            saved_collection = await db[service.COLLECTIONS].find_one({'user_id': 'owner', 'assignment_id': assignment})
            assert not failures, {'failures': failures, 'reads': reads[-30:],
                'decision_count': await db[EVENTS].count_documents({'kind': 'decision'}),
                'saved_review_status': saved_review.get('status'),
                'saved_collection_confirmed': saved_collection.get('payment_confirmed')}
        assert results[0] == results[1] == results[2]
        state = await db[STATES].find_one({'_id': 'owner'})
        assert state['openings'] == before['openings']
        assert state['engine']['obligations']['shipping:order-1'] == before['engine']['obligations']['shipping:order-1']
        projection = report(state)
        assert projection['summary']['actual_liquidity'] == ('1200.00' if method == 'bank_transfer' else '1000.00')
        pos = [r for r in projection['parties'] if r['party_type'] == 'pos_receivable']
        assert (pos[0]['outstanding_receivable'] if pos else '0.00') == ('200.00' if method == 'card_terminal' else '0.00')
        driver = next(r for r in projection['parties'] if r['party_type'] == 'store_driver')
        assert driver['outstanding_payable'] == '20.00' and driver['outstanding_receivable'] == '0.00'
        assert len(state.get(service.FACTS, {})) == 1
        assert await db[EVENTS].count_documents({'kind': 'decision'}) == 1
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.mz2_shipping_native_events_v2.count_documents({}) == 0
        assert (await db.store_delivery_assignments.find_one({'id': assignment}))['status'] == 'delivered'
        # Same request after activation does not switch financial backends.
        await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'ledger_backend_state': 'v2_active'}})
        assert await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment, payload=payload, clock=NOW) == results[0]
        assert await db[STATES].find_one({'_id': 'owner'}) == state
    run(scenario)


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
def test_real_failure_after_metadata_or_money_rolls_back_everything(method, monkeypatch):
    original = ReviewDatabase.__getitem__
    async def scenario(db):
        assignment, payload = await seed(db, method)
        # Precreate the fence and events collection so the exact snapshot is stable.
        await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'revision': 0}}, upsert=True)
        await db.create_collection(EVENTS)
        before = await snapshot(db)
        class RefuseState:
            def __init__(self, target): self.target = target
            def __getattr__(self, name): return getattr(self.target, name)
            async def replace_one(self, *args, **kwargs):
                raise HTTPException(409, detail={'code': 'synthetic_late_failure'})
        def inject(self, name):
            result = original(self, name)
            return RefuseState(result) if name == STATES else result
        monkeypatch.setattr(ReviewDatabase, '__getitem__', inject)
        with pytest.raises(HTTPException):
            await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment, payload=payload, clock=NOW)
        assert await snapshot(db) == before
    run(scenario)


@pytest.mark.parametrize('case', ['native_phase', 'wrong_scope', 'wrong_revision', 'revoked_actor', 'wrong_pos_amount', 'same_day_bank'])
def test_real_failures_have_no_partial_financial_or_review_effect(case):
    async def scenario(db):
        assignment, payload = await seed(db, 'bank_transfer' if case == 'same_day_bank' else 'card_terminal',
                                          day='2026-10-05' if case == 'same_day_bank' else '2026-10-06')
        await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'revision': 0}}, upsert=True)
        if case == 'native_phase': await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'ledger_backend_state': 'v2_active'}})
        if case == 'wrong_scope': payload.expected_session_scope = 'changed'
        if case == 'wrong_revision': payload.expected_review_revision = 2
        if case == 'revoked_actor': await db.users.update_one({'id': 'owner'}, {'$set': {'disabled': True}})
        if case == 'wrong_pos_amount': payload.pos_reviewed_amount = '199.99'
        before = await snapshot(db)
        with pytest.raises(HTTPException):
            await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment, payload=payload, clock=NOW)
        assert await snapshot(db) == before
    run(scenario)


@pytest.mark.parametrize("mobile", [False, True])
def test_real_pos_settlement_uses_existing_operational_allocation_without_second_driver_cash(mobile):
    async def scenario(db):
        assignment, payload = await seed(db)
        from operational_pos_identity import configure_pos
        from operational_balance_store import digest
        await db.mz2_opening_facts_v2.delete_many({'user_id': 'owner'})
        before = await db[STATES].find_one({'_id': 'owner'})
        binding = await configure_pos(db, 'owner', 'owner', None, digest(['owner', 'owner']))
        assert await configure_pos(db, 'owner', 'owner', None, digest(['owner', 'owner'])) == binding
        assert (await db[STATES].find_one({'_id': 'owner'}))['openings'] == before['openings']
        assert await db.mz2_opening_facts_v2.count_documents({}) == 0
        options = await service.options(db, owner='owner', actor='owner', assignment_id=assignment, clock=NOW)
        assert options['pos_receivables'] == [{'id': binding['id'], 'display_name': 'ذمة الشبكة', 'is_default': True}]
        payload.destination_financial_id = binding['id']
        result = await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment, payload=payload, clock=NOW)
        assert result == await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment,
                                                     payload=payload, clock=NOW)
        request = {'request_id': 'synthetic-pos-settlement', 'party_type': 'pos_receivable',
                   'party_id': payload.destination_financial_id, 'currency': 'SAR', 'direction': 'incoming',
                   'kind': 'collection', 'amount': '150.00', 'bank_id': 'bank', 'note': 'Synthetic received payment',
                   'allocations': [], 'bank_arrival_confirmed': True, 'reference': 'TEST-BANK-REF',
                   'business_date': NOW[:10], 'actual_fee_amount': '2.50', 'fee_reference': 'TEST-FEE'}
        source = 'employee_app' if mobile else 'mezan2'
        if mobile:
            del request['reference']
        invalid = [{'bank_arrival_confirmed': False}, {'amount': '201'}, {'fee_reference': ''},
                   {'business_date': None}]
        if not mobile:
            invalid.append({'reference': ''})
        async def post(command):
            return await create_movement(db, 'owner', 'owner', command, clock=NOW, source=source)
        for change in invalid:
            with pytest.raises(HTTPException):
                await post({**request, 'request_id': digest(change), **change})
        posted = await post(request)
        assert posted['reference'] == ('' if mobile else 'TEST-BANK-REF')
        assert posted == await post(request)
        with pytest.raises(HTTPException) as duplicate:
            await post({**request, 'request_id': 'synthetic-new-request'})
        assert duplicate.value.detail['code'] == ('operational_pos_insufficient' if mobile else 'operational_reference_duplicate')
        state = await db[STATES].find_one({'_id': 'owner'})
        result = report(state)
        assert result['summary']['actual_liquidity'] == '1150.00'
        assert next(r for r in result['parties'] if r['party_type'] == 'pos_receivable')['outstanding_receivable'] == '47.50'
        assert next(r for r in result['parties'] if r['party_type'] == 'store_driver')['outstanding_receivable'] == '0.00'
    run(scenario)


def test_real_http_manual_dispatch_accepts_legacy_payload_and_supports_saved_retry(monkeypatch):
    from store_delivery_payment_review_routes import make_store_delivery_payment_review_router
    monkeypatch.setattr(service, 'now', lambda: NOW)
    async def scenario(db):
        assignment, payload = await seed(db)
        async def actor(): return {'id': 'owner', 'role': 'owner'}
        app = FastAPI(); app.include_router(make_store_delivery_payment_review_router(db, actor))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
            url = '/store-delivery/payment-review/' + assignment
            options = await client.get(url + '/approval-options')
            assert options.status_code == 200 and options.json()['financial_source'] == 'operational'
            response = await client.post(url, json={'decision': 'approved'})
            assert response.status_code == 200, response.text
            saved_ack = response.json()
            assert saved_ack['state'] == 'manually_approved'
            response = await client.post(url, json=payload.model_dump(mode='json'))
            assert response.status_code == 200, response.text
            assert response.json() == saved_ack
            assert (await client.post(url, json=payload.model_dump(mode='json'))).json() == saved_ack
            assert (await db[STATES].find_one({'_id': 'owner'}))['movements'] == []
            assert (await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment}))['accounting_posting_status'] == 'queued'
    run(scenario)


def test_real_rejection_has_no_money_and_cannot_be_replayed_as_approval():
    async def scenario(db):
        assignment, approval = await seed(db)
        rejected = approval.model_copy(update={'decision': 'rejected', 'note': 'Receipt is not acceptable'})
        before = await db[STATES].find_one({'_id': 'owner'})
        await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment, payload=rejected, clock=NOW)
        state = await db[STATES].find_one({'_id': 'owner'})
        assert state['engine'] == before['engine'] and state['movements'] == before['movements']
        with pytest.raises(HTTPException):
            await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment, payload=approval, clock=NOW)
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)
