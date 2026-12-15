"""Employee authorization, rather than receipt business validators, decides approval."""
import pytest
import asyncio
from copy import deepcopy
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from .test_store_delivery_noncash_review import seed, NOW, START, DELIVERED
from .test_operational_driver_review_mongo import run
from operational_balance_store import STATES, read
from operational_balance_service import report


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
def test_permission_only_employee_approves_existing_android_payload_without_source_blockers(method, monkeypatch):
    from store_delivery_payment_review_routes import make_store_delivery_payment_review_router
    import operational_driver_payment_review as strict
    monkeypatch.setattr(strict, 'now', lambda: NOW)

    async def scenario(db):
        assignment, original = await seed(db, method)
        await db.users.insert_one({'id': 'staff', 'role': 'employee', 'created_by': 'owner', 'is_active': True,
            'operational_balance_access': {'owner_id': 'owner', 'enabled': True, 'version': 1,
                'operations': ['courier.review'], 'resources': []}})
        # Suspend these business blockers for this manual workflow. This does
        # not manufacture delivery/source/statement evidence in their place.
        await db.unified_orders.delete_many({})
        await db.store_delivery_receipts.update_many({}, {'$set': {'sha256': 'stale-proof'}})
        await db.mz2_daily_movements.delete_many({})
        await db.mz2_opening_facts_v2.delete_many({})
        async def principal():
            return await db.users.find_one({'id': 'staff'}, {'_id': 0})
        app = FastAPI()
        app.include_router(make_store_delivery_payment_review_router(db, principal))
        path = '/store-delivery/payment-review/' + assignment
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://synthetic') as client:
            options = await client.get(path + '/approval-options')
            assert options.status_code == 200, options.text
            data = options.json()
            assert data['can_approve'] is True and not data.get('blocker')
            choices = data['bank_movements'] if method == 'bank_transfer' else data['pos_receivables']
            assert choices
            body = {'decision': 'approved', 'note': 'Manual employee approval'}
            if method == 'bank_transfer':
                body.update(destination_financial_id=data['bank_account_id'], settlement_reference=choices[0]['id'])
            else:
                body.update(destination_financial_id=choices[0]['id'], pos_reviewed_amount='200.00')
            response = await client.post(path, json=body)
            assert response.status_code == 200, response.text
            assert response.json()['decision'] == 'approved'
            assert (await client.post(path, json={**body, 'note': 'retry'})).json() == response.json()
        saved = await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment})
        assert saved['status'] == 'approved' and saved['reviewed_by'] == 'staff'
        assert saved['accounting_posting_status'] == 'queued'
        from operational_manual_receipt_review import process_one
        posted = await process_one(db, owner='owner', event_id=response.json()['event_id'])
        assert posted['status'] == 'posted', posted
        state = await read(db, 'owner')
        summary = report(state)['summary']
        assert summary['actual_liquidity'] == ('1200.00' if method == 'bank_transfer' else '1000.00')
        assert len(state.get('driver_payment_review_facts', {})) == 1
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


def test_saved_acknowledgement_and_retry_do_not_wait_for_a_blocked_financial_owner():
    from operational_manual_receipt_review import approve, process_one
    from operational_driver_review_store import EVENTS

    async def scenario(db):
        first, _ = await seed(db, 'bank_transfer')
        second, _ = await seed(db, 'bank_transfer', suffix='2', setup=False)
        principal = {'id': 'owner'}
        async with await db.client.start_session() as session:
            session.start_transaction()
            await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'revision': 10}}, upsert=True, session=session)
            try:
                # This real unresolved owner write would make the old receipt
                # request wait. The acknowledgement capability cannot take it.
                result = await asyncio.wait_for(approve(db, principal=principal, assignment_id=first, clock=NOW), 3)
                retry = await asyncio.wait_for(approve(db, principal=principal, assignment_id=first,
                                                       note='lost response retry', clock=NOW), 3)
                other = await asyncio.wait_for(approve(db, principal=principal, assignment_id=second, clock=NOW), 3)
                assert result == retry and other['decision'] == 'approved'
                assert await db[EVENTS].count_documents({'posting_status': 'queued'}) == 2
                assert (await read(db, 'owner'))['movements'] == []
            finally:
                await session.abort_transaction()
        assert (await process_one(db, owner='owner', event_id=result['event_id']))['status'] == 'posted'
        assert (await process_one(db, owner='owner', event_id=other['event_id']))['status'] == 'posted'
        assert report(await read(db, 'owner'))['summary']['actual_liquidity'] == '1400.00'
    run(scenario)


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
def test_concurrent_acknowledgements_and_worker_restarts_record_money_once(method):
    from operational_manual_receipt_review import approve, process_one
    from operational_driver_review_store import EVENTS

    async def scenario(db):
        assignment, _ = await seed(db, method)
        requests = await asyncio.gather(*(approve(db, principal={'id': 'owner'}, assignment_id=assignment,
            note=str(n), clock=NOW) for n in range(3)))
        assert requests[0] == requests[1] == requests[2]
        before = await read(db, 'owner')
        assert before['movements'] == []
        results = await asyncio.gather(*(process_one(db, owner='owner', event_id=requests[0]['event_id']) for _ in range(3)))
        assert results[0] == results[1] == results[2]
        saved = await read(db, 'owner')
        assert len(saved.get('driver_payment_review_facts', {})) == 1
        assert await db[EVENTS].count_documents({'approval_policy': 'employee_manual_receipt_approval_v1'}) == 1
        assert await process_one(db, owner='owner', event_id=requests[0]['event_id']) == results[0]
        assert await read(db, 'owner') == saved
        assert saved['openings'] == before['openings']
        assert saved['engine']['obligations']['shipping:order-1'] == before['engine']['obligations']['shipping:order-1']
    run(scenario)


@pytest.mark.parametrize('case', ['no_permission', 'inactive', 'denied', 'foreign_tenant'])
def test_manual_policy_still_requires_current_permission_and_same_tenant(case):
    from operational_manual_receipt_review import approve
    from .test_operational_driver_review_mongo import snapshot
    from fastapi import HTTPException

    async def scenario(db):
        assignment, _ = await seed(db, 'bank_transfer')
        user = {'id': 'staff', 'role': 'employee', 'created_by': 'owner', 'is_active': True,
            'operational_balance_access': {'owner_id': 'owner', 'enabled': True, 'version': 1,
                'operations': ['courier.review'], 'resources': []}}
        if case == 'no_permission': user['operational_balance_access']['operations'] = []
        if case == 'inactive': user['is_active'] = False
        if case == 'denied': user['denied_permissions'] = ['store_delivery.payments.review']
        if case == 'foreign_tenant':
            user['created_by'] = 'other'
            user['operational_balance_access']['owner_id'] = 'other'
            await db.users.insert_one({'id': 'other', 'role': 'owner', 'is_active': True})
        await db.users.insert_one(user)
        before = await snapshot(db)
        with pytest.raises(HTTPException) as error:
            await approve(db, principal={'id': 'staff'}, assignment_id=assignment, clock=NOW)
        assert error.value.status_code in {403, 404}
        assert await snapshot(db) == before
    run(scenario)


def test_ack_capability_cannot_read_receipt_bytes_or_monetary_state():
    from operational_driver_review_store import ReviewDatabase
    from fastapi import HTTPException

    async def scenario(db):
        for name, query in ((STATES, {'_id': 'owner'}), ('store_delivery_receipts', {'user_id': 'owner'})):
            capability = ReviewDatabase(db, object(), 'owner', operation='manual_review')
            with pytest.raises(HTTPException) as error:
                await capability[name].find_one(query)
            assert error.value.detail['code'] == 'operational_driver_review_capability_denied'
    run(scenario)


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
def test_worker_failure_rolls_back_money_and_saved_job_resumes(method, monkeypatch):
    from operational_manual_receipt_review import approve, process_one
    import operational_driver_review_store as store
    original = store._Collection.update_one

    async def scenario(db):
        assignment, _ = await seed(db, method)
        ack = await approve(db, principal={'id': 'owner'}, assignment_id=assignment, clock=NOW)
        before = await read(db, 'owner')
        async def injected(collection, query, update):
            if update.get('$set', {}).get('posting_status') == 'posted':
                raise RuntimeError('synthetic failure after monetary staging')
            return await original(collection, query, update)
        with monkeypatch.context() as patch:
            patch.setattr(store._Collection, 'update_one', injected)
            with pytest.raises(RuntimeError):
                await process_one(db, owner='owner', event_id=ack['event_id'])
        assert await read(db, 'owner') == before
        queued = await db[store.EVENTS].find_one({'_id': ack['event_id']})
        assert queued['posting_status'] == 'queued'
        assert (await process_one(db, owner='owner', event_id=ack['event_id']))['status'] == 'posted'
        saved = await read(db, 'owner')
        assert len(saved['driver_payment_review_facts']) == 1
        assert await approve(db, principal={'id': 'owner'}, assignment_id=assignment, clock=NOW) == ack
    run(scenario)


@pytest.mark.parametrize('method', ['bank_transfer', 'card_terminal'])
@pytest.mark.parametrize('storage', ['inline', 'packed', 'paged', 'archived_packed'])
def test_worker_preserves_history_and_releases_saved_responsibility_for_every_storage(method, storage):
    from operational_manual_receipt_review import approve, process_one
    from operational_driver_responsibility import register_pending
    from operational_driver_review_report import validated_review_facts
    from operational_balance_archive import compact_financial_snapshot, stage_pages, MARKER, content_key, manifest

    async def scenario(db):
        assignment, _ = await seed(db, method)
        state = await read(db, 'owner')
        state['engine']['facts'] = {'retained': {'evidence': 'original-evidence' * 10000, 'amount': '17.25'}}
        state['engine']['audit'] = []
        state['engine']['issues'] = []
        review = await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment})
        collection = await db.store_delivery_collections.find_one({'assignment_id': assignment})
        delivery = {'schema': 'operational_delivery_event_v1', 'assignment_id': assignment,
            'order_id': 'order-1', 'order_number': '1', 'party_id': 'driver', 'party_type': 'store_driver',
            'currency': 'SAR', 'delivered_at': DELIVERED, 'order_created_at': '2026-10-05T10:00:00+00:00'}
        responsibility, _ = register_pending(state, delivery, review, collection, event_id='delivery-event',
                                             cutoff=START, as_of=NOW)
        old_fee = deepcopy(state['engine']['obligations']['shipping:order-1'])
        if storage == 'archived_packed':
            from operational_balance_store import AUDIT_PAGES
            events = [{'id': 'retained-reconciliation', 'note': 'immutable history'}]
            page = content_key('owner', 0, events)
            await db[AUDIT_PAGES].insert_one({'_id': page, 'owner_id': 'owner', 'start': 0, 'events': events})
            state[MARKER] = manifest(1, [{'id': page, 'count': 1}])
            state['engine']['audit'] = {'tail': []}
        raw = deepcopy(state)
        if storage in {'packed', 'archived_packed'}:
            raw = compact_financial_snapshot(state, 20_000)
        elif storage == 'paged':
            from operational_state_pages import prepare
            raw, pages = prepare('owner', state, state, state, 20_000)
            await stage_pages(db, pages)
        await db[STATES].replace_one({'_id': 'owner'}, raw)
        before = await read(db, 'owner')
        ack = await approve(db, principal={'id': 'owner'}, assignment_id=assignment, clock=NOW)
        assert await db[STATES].find_one({'_id': 'owner'}) == raw
        result = await process_one(db, owner='owner', event_id=ack['event_id'])
        assert result['status'] == 'posted', result
        saved = await read(db, 'owner')
        assert saved['engine']['facts'] == before['engine']['facts']
        assert saved['engine']['audit'] == before['engine']['audit']
        assert saved['engine']['obligations']['shipping:order-1'] == old_fee
        assert saved['openings'] == before['openings']
        assert saved['engine']['obligations'][responsibility]['confirmed'] == '0.00'
        facts, issues = validated_review_facts(saved)
        assert len(facts) == 1 and not issues
        driver = next(row for row in report(saved)['parties'] if row['party_type'] == 'store_driver')
        assert driver['outstanding_receivable'] == '0.00' and driver['outstanding_payable'] == '20.00'
        if storage == 'archived_packed':
            head = await db[STATES].find_one({'_id': 'owner'})
            assert head[MARKER] == raw[MARKER] and head['engine']['audit'] == raw['engine']['audit']
    run(scenario)


@pytest.mark.parametrize('legacy_link', [False, True])
def test_mobile_receipt_permission_is_fresh_and_keeps_the_real_employee_actor(legacy_link):
    from operational_manual_receipt_review import approve, options
    from mobile_app_permissions import MOBILE_APP_ACCESS
    from fastapi import HTTPException

    async def scenario(db):
        assignment, _ = await seed(db, 'card_terminal')
        user = {'id': 'staff', 'role': 'employee', 'is_active': True}
        if not legacy_link: user['created_by'] = 'owner'
        await db.users.insert_one(user)
        if legacy_link:
            await db.mezan_employees_v2.insert_one({'user_id': 'owner', 'account_user_id': 'staff'})
        await db[MOBILE_APP_ACCESS].insert_one({'owner_user_id': 'owner', 'user_id': 'staff', 'enabled': True,
                                               'permissions': ['app.action.couriers.payment_review']})
        principal = {'id': 'owner', '_mobile_actor_id': 'staff', '_mobile_owner_id': 'owner',
                     '_mobile_app_permissions': ['app.action.couriers.payment_review']}
        assert (await options(db, principal=principal, assignment_id=assignment))['can_approve']
        await db[MOBILE_APP_ACCESS].update_one({'user_id': 'staff'}, {'$set': {'permissions': []}})
        with pytest.raises(HTTPException) as error:
            await approve(db, principal=principal, assignment_id=assignment, clock=NOW)
        assert error.value.status_code == 403
        await db[MOBILE_APP_ACCESS].update_one({'user_id': 'staff'}, {'$set': {
            'permissions': ['app.action.couriers.payment_review']}})
        assert (await approve(db, principal=principal, assignment_id=assignment, clock=NOW))['decision'] == 'approved'
        row = await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment})
        assert row['reviewed_by'] == 'staff'
    run(scenario)


def test_unknown_saved_money_is_an_explicit_accounting_hold_without_rejecting_the_decision():
    from operational_manual_receipt_review import approve, process_one

    async def scenario(db):
        assignment, _ = await seed(db, 'bank_transfer')
        await db.store_delivery_payment_reviews.update_one({'assignment_id': assignment}, {'$set': {'amount': None}})
        before = await read(db, 'owner')
        ack = await approve(db, principal={'id': 'owner'}, assignment_id=assignment, clock=NOW)
        assert ack['decision'] == 'approved'
        assert (await process_one(db, owner='owner', event_id=ack['event_id']))['status'] == 'pending_accounting'
        assert await read(db, 'owner') == before
        review = await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment})
        assert review['status'] == 'approved' and review['accounting_posting_status'] == 'pending_accounting'
        assert review['accounting_posting_note']
    run(scenario)


def test_permission_revoked_after_decision_staging_rolls_back_acknowledgement_and_job(monkeypatch):
    from fastapi import HTTPException
    from operational_driver_review_store import EVENTS, ReviewDatabase
    from operational_manual_receipt_review import approve
    original_get = ReviewDatabase.__getitem__

    async def scenario(db):
        assignment, _ = await seed(db, 'bank_transfer')
        await db.users.insert_one({'id': 'staff', 'role': 'employee', 'created_by': 'owner', 'is_active': True,
            'operational_balance_access': {'owner_id': 'owner', 'enabled': True, 'version': 1,
                'operations': ['courier.review'], 'resources': []}})
        before = await read(db, 'owner')
        class RevokeAfterInsert:
            def __init__(self, target): self.target = target
            def __getattr__(self, name): return getattr(self.target, name)
            async def insert_one(self, row):
                result = await self.target.insert_one(row)
                await db.users.update_one({'id': 'staff'}, {'$set': {'operational_balance_access.operations': []}})
                return result
        def get(self, name):
            target = original_get(self, name)
            return RevokeAfterInsert(target) if name == EVENTS else target
        monkeypatch.setattr(ReviewDatabase, '__getitem__', get)
        with pytest.raises(HTTPException) as error:
            await approve(db, principal={'id': 'staff'}, assignment_id=assignment, clock=NOW)
        assert error.value.status_code == 403
        assert (await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment}))['status'] == 'pending'
        assert await db[EVENTS].count_documents({'approval_policy': 'employee_manual_receipt_approval_v1'}) == 0
        assert await read(db, 'owner') == before
    run(scenario)


def test_worker_resumes_a_durable_decision_with_a_fresh_client_and_stops_cleanly():
    from motor.motor_asyncio import AsyncIOMotorClient
    from operational_manual_receipt_review import approve
    from operational_manual_receipt_worker import start_worker
    from operational_driver_review_store import EVENTS
    import os

    async def scenario(db):
        assignment, _ = await seed(db, 'card_terminal')
        ack = await approve(db, principal={'id': 'owner'}, assignment_id=assignment, clock=NOW)
        uri = os.environ['MZ2_TEST_MONGO_URI']
        assert uri.startswith('mongodb://127.0.0.1:')
        fresh_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        task = await start_worker(fresh_client[db.name])
        try:
            async with asyncio.timeout(10):
                while (await db[EVENTS].find_one({'_id': ack['event_id']}))['posting_status'] != 'posted':
                    await asyncio.sleep(.05)
            state = await read(db, 'owner')
            assert len(state['driver_payment_review_facts']) == 1
            assert (await db[EVENTS].index_information())['manual_receipt_post_queue_v1']['key'] == [
                ('approval_policy', 1), ('posting_status', 1), ('at', 1)]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            fresh_client.close()
        assert task.cancelled()
    run(scenario)


@pytest.mark.parametrize('context,expected', [('operational_bound', True), ('native_v2', False), ('operational_active', True)])
def test_workflow_selection_preserves_native_journals_and_reads_only_the_phase_header(context, expected, monkeypatch):
    from operational_manual_receipt_review import uses_manual_workflow
    async def scenario(db):
        assignment, _ = await seed(db, 'bank_transfer')
        if context in {'operational_bound', 'native_v2'}:
            await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'ledger_backend_state': 'v2_active'}}, upsert=True)
        if context == 'operational_bound':
            await db.store_delivery_payment_reviews.update_one({'assignment_id': assignment},
                {'$set': {'bank_financial_source': 'operational'}})
        collection_type = type(db[STATES]); original_find = collection_type.find_one
        reads = []
        async def read(collection, query, *args, **kwargs):
            if collection.name == STATES:
                assert args == ({'_id': 0, 'status': 1},), 'Workflow dispatch read the monetary owner body'
                reads.append(True)
            return await original_find(collection, query, *args, **kwargs)
        monkeypatch.setattr(collection_type, 'find_one', read)
        assert await uses_manual_workflow(db, principal={'id': 'owner'}, assignment_id=assignment) is expected
        assert bool(reads) is (context != 'operational_bound')
    run(scenario)
