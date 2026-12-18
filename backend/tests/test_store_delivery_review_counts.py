"""Approval badges count the whole pending cohort, not a visible queue page."""
from copy import deepcopy

import pytest
from mongomock_motor import AsyncMongoMockClient

from store_delivery_review_counts import pending_review_counts


@pytest.mark.asyncio
async def test_pending_counts_are_complete_tenant_scoped_and_split_bank_from_pos():
    db = AsyncMongoMockClient().review_count_test
    reviews = [{'user_id': 'owner', 'driver_id': 'driver', 'id': str(i), 'status': 'pending',
                'payment_method': 'bank_transfer'} for i in range(1001)]
    reviews += [{'user_id': 'owner', 'driver_id': 'driver', 'status': 'pending', 'payment_method': 'card_terminal'},
                {'user_id': 'owner', 'driver_id': 'second', 'status': 'pending', 'payment_method': 'card_terminal'}]
    reviews += [{**reviews[0], 'id': str(i), **patch} for i, patch in enumerate([
        {'user_id': 'foreign'}, {'status': 'approved'}, {'status': 'rejected'},
        {'driver_id': 'hidden'}, {'payment_method': 'cash'},
    ])]
    await db.store_delivery_payment_reviews.insert_many(deepcopy(reviews))
    before = await db.store_delivery_payment_reviews.find({}).to_list(None)
    actual = await pending_review_counts(db, 'owner', ['driver', 'second', 'empty'])
    assert actual['driver'] == {'cancellations': 0, 'bank_receipts': 1001, 'card_payments': 1,
                                'payments': 1002, 'total': 1002}
    assert actual['second']['payments'] == 1 and actual['empty']['total'] == 0
    assert 'hidden' not in actual
    assert await db.store_delivery_payment_reviews.find({}).to_list(None) == before


@pytest.mark.asyncio
async def test_only_unresolved_active_customer_cancellation_requests_are_counted():
    db = AsyncMongoMockClient().cancel_count_test
    base = {'user_id': 'owner', 'driver_id': 'driver', 'active': True,
            'delivery_exception_code': 'customer_requested_cancel'}
    await db.store_delivery_assignments.insert_many([
        {**base, 'status': status} for status in ('assigned', 'out_for_delivery', 'cancel_syncing')
    ] + [{**base, 'status': 'assigned', **patch} for patch in (
        {'user_id': 'foreign'}, {'driver_id': 'other'}, {'active': False}, {'status': 'delivered'},
        {'status': 'canceled'}, {'delivery_exception_code': 'customer_unreachable'},
    )])
    before = await db.store_delivery_assignments.find({}).to_list(None)
    actual = await pending_review_counts(db, 'owner', ['driver'])
    assert actual['driver'] == {'cancellations': 3, 'bank_receipts': 0, 'card_payments': 0,
                                'payments': 0, 'total': 3}
    assert await db.store_delivery_assignments.find({}).to_list(None) == before


@pytest.mark.asyncio
async def test_empty_directory_does_not_read_review_sources():
    class NoReads:
        def __getitem__(self, name):
            raise AssertionError('Empty directory must not open ' + name)
    assert await pending_review_counts(NoReads(), 'owner', []) == {}


@pytest.mark.asyncio
async def test_directory_and_detail_return_the_same_live_counts_and_recheck_tenant_scope():
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from store_delivery_driver_routes import make_store_delivery_driver_router
    db = AsyncMongoMockClient().driver_count_http
    await db.store_drivers.insert_many([
        {'user_id': 'owner', 'id': 'driver', 'name': 'Synthetic driver', 'status': 'active'},
        {'user_id': 'foreign', 'id': 'foreign-driver', 'name': 'Foreign', 'status': 'active'},
    ])
    await db.store_delivery_payment_reviews.insert_one({'user_id': 'owner', 'driver_id': 'driver',
        'id': 'review', 'status': 'pending', 'payment_method': 'bank_transfer'})
    principal = {'id': 'staff', 'role': 'employee', 'created_by': 'owner',
                 'extra_permissions': ['store_delivery.manage']}
    app = FastAPI(); app.include_router(make_store_delivery_driver_router(db, lambda: principal))
    async with AsyncClient(transport=ASGITransport(app), base_url='http://synthetic') as client:
        directory = await client.get('/store-delivery/drivers')
        detail = await client.get('/store-delivery/drivers/driver')
        assert directory.status_code == detail.status_code == 200, (directory.text, detail.text)
        assert directory.json()['total'] == 1
        assert directory.json()['items'][0]['pending_approvals'] == detail.json()['pending_approvals']
        assert detail.json()['pending_approvals']['payments'] == 1
        await db.store_delivery_payment_reviews.update_one({'id': 'review'}, {'$set': {'status': 'approved'}})
        assert (await client.get('/store-delivery/drivers/driver')).json()['pending_approvals']['payments'] == 0
        assert (await client.get('/store-delivery/drivers/foreign-driver')).status_code == 404
        principal['denied_permissions'] = ['store_delivery.manage']
        assert (await client.get('/store-delivery/drivers')).status_code == 403
