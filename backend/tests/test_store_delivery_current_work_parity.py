"""Staff and courier current-work lists describe the same native shipments."""
import asyncio
import os
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from store_delivery_handover_routes import ASSIGNMENTS, ORDERS
from store_delivery_reassignment_routes import make_store_delivery_reassignment_router
from store_delivery_driver_routes import make_store_delivery_driver_router
from test_store_delivery_current_status import ACTOR, DRIVER, assignment, ids, order, setup


@pytest.mark.parametrize('source_patch', [
    {'slug': 'delivered', 'name': 'تم التوصيل', 'shipping_company': 'External carrier'},
    {'slug': 'canceled', 'name': 'ملغي'},
    {'shipping_company': 'External carrier'},
])
def test_current_work_matches_before_pagination_and_keeps_review_history(monkeypatch, source_patch):
    db, courier, _, provider = setup(monkeypatch,
        target_order=order('target', **source_patch),
        target_assignment=assignment('target', shipping_company_snapshot='مندوب الرياض'))

    async def seed():
        await db[ORDERS].insert_many([order('second'), order('third')])
        await db[ASSIGNMENTS].insert_many([assignment('second'), assignment('third')])
        await db[ASSIGNMENTS].update_many({'driver_id': 'driver'}, {'$set': {'delivery_fee_snapshot': 20}})

    async def snapshot():
        return {name: await db[name].find({}).to_list(None) for name in (
            ASSIGNMENTS, ORDERS, 'store_delivery_collections', 'store_delivery_driver_earnings')}

    asyncio.run(seed())
    before = asyncio.run(snapshot())
    app = FastAPI()
    app.include_router(make_store_delivery_reassignment_router(db, lambda: {'id': 'merchant', 'role': 'owner'}))
    app.include_router(make_store_delivery_driver_router(db, lambda: {'id': 'merchant', 'role': 'owner'}))
    staff = TestClient(app)
    path = '/store-delivery/assignments?driver_id=driver&status=current'
    home = courier.get('/store-delivery/app/deliveries/home').json()
    expected = {'assignment-current', 'assignment-second', 'assignment-third'}
    assert ids(home['items']) == expected and home['total'] == 3
    response = staff.get(path)
    assert response.status_code == 200
    result = response.json()
    assert ids(result['items']) == expected  # Historical fourth row is not current work.
    assert result['total'] == 3
    assert result['summary']['delivery_fee_total'] == 60
    assert result['review_required_total'] == 1
    assert [row['assignment_id'] for row in result['review_required']] == ['assignment-target']
    pages = [staff.get(path + f'&limit=1&offset={offset}&include_summary=false').json()
             for offset in range(3)]
    assert {row['id'] for page in pages for row in page['items']} == expected
    assert [page['has_more'] for page in pages] == [True, True, False]
    assert all(page['total'] == 3 and page['summary'] is None for page in pages)
    directory = staff.get('/store-delivery/drivers').json()
    driver = next(row for row in directory['items'] if row['id'] == 'driver')
    assert driver['delivery_counts']['current_delivery_count'] == 3
    assert driver['delivery_counts']['out_for_delivery_count'] == 3
    assert driver['delivery_counts']['delivered_count'] == 1
    assert driver['assignment_review_required_count'] == 1
    assert asyncio.run(snapshot()) == before
    provider.assert_not_awaited()


def test_missing_source_is_explicit_review_and_does_not_invent_delivery(monkeypatch):
    db, _, _, _ = setup(monkeypatch)
    asyncio.run(db[ORDERS].delete_one({'order_number': 'target'}))
    app = FastAPI()
    app.include_router(make_store_delivery_reassignment_router(db, lambda: {'id': 'merchant', 'role': 'owner'}))
    client = TestClient(app)
    result = client.get('/store-delivery/assignments?driver_id=driver&status=current').json()
    assert ids(result['items']) == {'assignment-current'}
    assert result['current_source_complete'] is False
    assert result['review_required_total'] == 1
    assert result['review_required'][0]['recorded_status'] == 'out_for_delivery'
    history = client.get('/store-delivery/assignments?driver_id=driver&status=delivered').json()
    assert ids(history['items']) == {'assignment-history'} and history['total'] == 1
    assert asyncio.run(db[ASSIGNMENTS].count_documents({'id': 'assignment-target', 'active': True})) == 1


@pytest.mark.asyncio
async def test_public_current_work_parity_with_real_mongo_and_no_writes(monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    from httpx import ASGITransport, AsyncClient
    import store_delivery_driver_app_routes as courier_routes
    uri = os.environ.get('MZ2_TEST_MONGO_URI')
    if not uri:
        pytest.skip('Requires the disposable real Mongo configured by focused CI')
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    db = mongo['courier_current_parity_' + uuid.uuid4().hex]
    try:
        await db['store_drivers'].insert_one(dict(DRIVER))
        await db[ORDERS].insert_many([order(n) for n in ('201', '202', '203')] + [
            order('204', slug='delivered', name='تم التوصيل', shipping_company='External carrier')])
        await db[ASSIGNMENTS].insert_many([
            assignment(n, delivery_fee_snapshot=20, shipping_company_snapshot='مندوب الرياض')
            for n in ('201', '202', '203', '204')])
        app = FastAPI()
        app.include_router(courier_routes.make_store_delivery_driver_app_router(db, lambda: ACTOR))
        app.include_router(make_store_delivery_reassignment_router(db, lambda: {'id': 'merchant', 'role': 'owner'}))
        app.include_router(make_store_delivery_driver_router(db, lambda: {'id': 'merchant', 'role': 'owner'}))
        watched = (ASSIGNMENTS, ORDERS, 'store_delivery_collections', 'store_delivery_driver_earnings')
        before = {name: await db[name].find({}).to_list(None) for name in watched}
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            home = await client.get('/store-delivery/app/deliveries/home')
            staff = await client.get('/store-delivery/assignments?driver_id=driver&status=current&limit=2')
            page = await client.get('/store-delivery/assignments?driver_id=driver&status=current&limit=2&offset=2&include_summary=false')
            directory = await client.get('/store-delivery/drivers')
        assert [r.status_code for r in (home, staff, page, directory)] == [200] * 4
        assert home.json()['total'] == staff.json()['total'] == page.json()['total'] == 3
        assert ids(home.json()['items']) == ids(staff.json()['items'] + page.json()['items'])
        assert staff.json()['review_required_total'] == 1
        assert staff.json()['summary']['delivery_fee_total'] == 60
        assert page.json()['has_more'] is False
        assert directory.json()['items'][0]['delivery_counts']['current_delivery_count'] == 3
        assert {name: await db[name].find({}).to_list(None) for name in watched} == before
    finally:
        await mongo.drop_database(db.name)
        mongo.close()

