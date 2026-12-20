"""Correction is evidence first; its separate review owns the only money effect."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from .test_store_delivery_noncash_review import seed, START, NOW, DELIVERED
from .test_operational_driver_review_mongo import run
from operational_balance_store import STATES, read
from operational_balance_service import report


async def correction_seed(db):
    assignment, _ = await seed(db, 'bank_transfer')
    await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
        'remaining_amount': 200, 'currency': 'SAR',
        'raw_by_source.salla_direct.created_at': '2026-10-05T10:00:00+00:00',
        'raw_by_source.salla_direct.payment.paid_amount': '100.00'}})
    await db.mz2_financial_accounts.insert_one({'user_id': 'owner', 'id': 'cash',
        'name': 'Synthetic cashbox', 'currency': 'SAR', 'account_type': 'cash', 'status': 'active'})
    state = await read(db, 'owner')
    review = await db.store_delivery_payment_reviews.find_one({'assignment_id': assignment})
    collection = await db.store_delivery_collections.find_one({'assignment_id': assignment})
    from operational_driver_responsibility import register_pending
    delivery = {'schema': 'operational_delivery_event_v1', 'assignment_id': assignment,
        'order_id': 'order-1', 'order_number': '1', 'party_id': 'driver', 'party_type': 'store_driver',
        'currency': 'SAR', 'delivered_at': DELIVERED, 'order_created_at': '2026-10-05T10:00:00+00:00'}
    register_pending(state, delivery, review, collection, event_id='delivery-event', cutoff=START, as_of=NOW)
    await db[STATES].replace_one({'_id': 'owner'}, state)
    return assignment


@pytest.mark.parametrize('method,location,liquidity,custody', [
    ('cash', 'courier', '1000.00', '200.00'),
    ('cash', 'company', '1200.00', '0.00'),
    ('bank_transfer', None, '1200.00', '0.00'),
    ('card_terminal', None, '1000.00', '0.00'),
])
def test_save_does_not_post_and_separate_retry_safe_review_reclassifies_once(method, location, liquidity, custody, monkeypatch):
    from store_delivery_payment_review_routes import make_store_delivery_payment_review_router
    import operational_driver_payment_correction as service
    monkeypatch.setattr(service, 'now', lambda: NOW)
    async def scenario(db):
        assignment = await correction_seed(db)
        before = await read(db, 'owner')
        async def principal(): return {'id': 'owner', 'role': 'owner'}
        app = FastAPI(); app.include_router(make_store_delivery_payment_review_router(db, principal))
        path = '/store-delivery/payment-review/' + assignment
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://synthetic') as client:
            option = await client.get(path + '/correction-options')
            assert option.status_code == 200, option.text
            choice = option.json()
            assert choice['amount'] == '200.00'
            destination = ('cash' if location == 'company' else 'bank' if method == 'bank_transfer'
                           else choice['pos_accounts'][0]['id'] if method == 'card_terminal' else None)
            body = {'request_id': str(uuid4()), 'payment_method': method, 'cash_location': location,
                'destination_id': destination, 'cash_received_confirmed': location == 'company',
                'reason': 'Synthetic correction', 'expected_review_revision': choice['expected_review_revision'],
                'expected_source_hash': choice['expected_source_hash'], 'expected_financial_source': 'operational',
                'expected_session_scope': choice['session_scope']}
            correction = await client.post(path + '/correction', json=body)
            assert correction.status_code == 200, correction.text
            assert (await client.post(path + '/correction', json=body)).json() == correction.json()
            assert await read(db, 'owner') == before
            assert (await db.store_delivery_payment_reviews.find_one({}))['status'] == 'pending'
            assert (await client.get(path + '/operation-status', params={'request_id': body['request_id']})).json()['status'] == 'completed'
            refreshed = (await client.get(path + '/correction-options')).json()
            finalize = {'request_id': str(uuid4()), 'expected_review_revision': refreshed['expected_review_revision'],
                'expected_source_hash': refreshed['expected_source_hash'], 'expected_financial_source': 'operational',
                'expected_session_scope': refreshed['session_scope'], 'record_new_receipt': method == 'bank_transfer'}
            outcome = await client.post(path + '/finalize', json=finalize)
            assert outcome.status_code == 200, outcome.text
            assert outcome.json()['state'] == 'operational_recorded'
            assert (await client.post(path + '/finalize', json=finalize)).json() == outcome.json()
            assert (await client.get(path + '/operation-status', params={'request_id': finalize['request_id']})).json()['result'] == outcome.json()
        state = await read(db, 'owner')
        assert state['openings'] == before['openings']
        assert state['engine']['obligations']['shipping:order-1'] == before['engine']['obligations']['shipping:order-1']
        assert report(state)['summary']['actual_liquidity'] == liquidity
        from operational_driver_account_read import project_accounts
        actual = project_accounts(state)['drivers']['driver']
        assert actual['cod_cash_custody'] == float(custody)
        assert actual['pending_noncash_responsibility'] == 0
        from operational_driver_review_report import validated_review_facts
        facts, issues = validated_review_facts(state)
        assert len(facts) == 1 and not issues
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)
