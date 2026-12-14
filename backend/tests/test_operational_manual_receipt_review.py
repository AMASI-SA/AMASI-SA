"""Employee authorization, rather than receipt business validators, decides approval."""
import pytest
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
