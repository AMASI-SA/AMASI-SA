"""Isolated loopback replica only. No Salla, ERP, ledger or production writes."""
import asyncio
from copy import deepcopy
import os
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
import pytest

from fulfillment_v2_routes import (_consume_order_inventory_reservations, _inventory_identity_snapshot,
                                   _load_inventory_evidence, _inventory_rows, _apply_inventory_reservations)
from inventory_write_gate import admitted
from purchase_receiving_service import stable_id
from return_decision_routes import make_return_decision_router
from test_operational_salla_release import consumed_product_fixture


def isolated(fn):
    async def run():
        uri = os.environ['MZ2_TEST_MONGO_URI']
        url = urlsplit(uri)
        assert url.hostname == '127.0.0.1' and not url.username and not url.password
        assert parse_qs(url.query)['replicaSet'] and ',' not in url.netloc
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        db = client['customer_restock_test_' + uuid4().hex]
        try:
            assert (await client.admin.command('hello'))['setName']
            async with AsyncClient(transport=ASGITransport(app=app_for(db)), base_url='http://test') as api:
                await fn(db, api)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def app_for(db):
    app = FastAPI()
    app.include_router(make_return_decision_router(db, lambda: {'id': 'test', 'role': 'owner'}), prefix='/api')
    return app


def path(case):
    return '/api/returns-v2/cases/' + case


async def inspect(db, api, case, amount, damaged=0, option='return_refund'):
    await db.return_cases.insert_one(dict(user_id='test', id=case, status='approved', version=2, order_number='order',
        approval={'selected_option': option}, events=[], execution_gates={'inventory': 'blocked_until_inspection'},
        selected_items=[dict(order_item_id='line', quantity_ordered=8, quantity_return=amount+damaged,
                             product_id='123', sku='fixture-v1')]))
    result = await api.post(path(case) + '/inspect', json=dict(expected_version=2, employee_note='verified',
        items=[dict(order_item_id='line', received_quantity=amount+damaged, accepted_quantity=amount+damaged,
                    sellable_quantity=amount, damaged_quantity=damaged)]))
    assert result.status_code == 200, result.text


async def seed(db, api, quantity=3):
    _, owner, loc, rid, _, _ = await consumed_product_fixture(db)
    await db.warehouse_locations_warehouses.update_one({"id": "w"}, {"$set": {"status": "active"}})
    await db.users.insert_one(dict(id=owner, role='owner', is_active=True))
    await db.mz2_atomic_owners.insert_one(dict(_id=owner, physical_inventory_writes_paused=False,
                                             inventory_control_revision=1, writes_paused=True))
    item = loc['occupancy']['items'][0]
    allocation = dict(receipt_id=rid, lot_id=rid, inventory_row_key='receipt:'+rid, location_id='l',
                      warehouse_id='w', quantity=quantity, eligibility_identity=_inventory_identity_snapshot(item))
    hold = dict(id='hold', user_id=owner, order_number='order', line_key='line', status='active',
                product_id='123', mezan_product_id='product', sku='fixture-v1',
                quantity=quantity, allocations=[allocation])
    await db.mezan_inventory_reservations_v2.insert_one(hold)
    await admitted(db, owner, 'fixture', lambda: _consume_order_inventory_reservations(
        db, user_id=owner, order_numbers=['order'], actor_id=owner, batch_id='batch'))
    await db.unified_orders.insert_one(dict(user_id=owner, order_number='order'))
    await inspect(db, api, 'case', 2, 1)
    return dict(expected_version=3, order_item_id='line', original_issue_id=stable_id(
        'inventory-issue', str(hold['_id']), 0), receipt_id=rid, location_id='l', quantity=2)


async def stock(db):
    return await db.warehouse_locations.find_one({'id': 'l'})


def test_committed_return_and_retry():
    async def scenario(db, api):
        payload = await seed(db, api)
        assert (await stock(db))['occupancy']['total_quantity'] == 5
        url = path('case') + '/restock'
        response = await api.post(url, json=payload)
        assert response.status_code == 200, response.text
        event = response.json()
        assert event['status'] == 'committed' and event['quantity'] == 2
        assert event['original_issue_id'] == payload['original_issue_id']
        assert event['proof_id'] == payload['receipt_id'] and event['financial_effect'] == 'none'
        assert (await api.post(url, json=payload)).json() == event
        assert (await stock(db))['occupancy']['total_quantity'] == 7
    isolated(scenario)
