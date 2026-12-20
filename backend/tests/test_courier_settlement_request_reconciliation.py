"""A lost save response must not create another courier confirmation request."""
import asyncio
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

import store_delivery_settlement_routes as service


def test_same_request_is_saved_once_and_read_back_without_reposting(monkeypatch):
    async def scenario():
        db = AsyncMongoMockClient()['courier_request_test']
        await db.store_drivers.insert_one({'user_id': 'owner', 'id': 'driver', 'name': 'Synthetic'})
        await db.accounts.insert_one({'user_id': 'owner', 'id': 'cash', 'account_type': 'cash', 'status': 'active'})
        totals = {'cod_cash_custody': 500, 'delivery_earnings_due': 200}
        async def summary(*args, **kwargs):
            return totals
        monkeypatch.setattr(service, '_totals', summary)
        async def principal():
            return {'id': 'owner', 'role': 'owner'}
        app = FastAPI()
        app.include_router(service.make_store_delivery_settlement_router(db, principal))
        request_id = str(uuid4())
        path = '/store-delivery/settlements/driver/driver'
        body = {'amount': 100, 'account_id': 'cash', 'request_id': request_id}
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://synthetic') as client:
            initial = await client.post(path + '/cod-remittance', json=body)
            assert initial.status_code == 201, initial.text
            again = await client.post(path + '/cod-remittance', json=body)
            assert again.status_code == 201, again.text
            assert initial.json()['settlement']['id'] == again.json()['settlement']['id']
            lookup = await client.get(path + '/operation-status', params={'request_id': request_id})
            assert lookup.status_code == 200, lookup.text
            assert lookup.json()['status'] == 'completed'
            assert lookup.json()['result']['settlement']['status'] == 'pending_driver_confirmation'
            conflict = await client.post(path + '/cod-remittance', json={**body, 'amount': 101})
            assert conflict.status_code == 409
            missing = await client.get(path + '/operation-status', params={'request_id': str(uuid4())})
            assert missing.json()['status'] == 'not_found'
        assert await db[service.SETTLEMENTS].count_documents({}) == 1
        assert await db.store_delivery_events.count_documents({'event_type': 'store_delivery_settlement_requested'}) == 1
        assert await db.general_ledger.count_documents({}) == 0
    asyncio.run(scenario())
