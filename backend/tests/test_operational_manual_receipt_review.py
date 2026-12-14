"""Employee authorization, rather than receipt business validators, decides approval."""
import pytest
import asyncio
from copy import deepcopy
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from .test_store_delivery_noncash_review import seed, NOW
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
