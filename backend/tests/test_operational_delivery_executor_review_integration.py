"""Actual owner HTTP, transactional native release, CAS and durable identical replay."""
import asyncio
from copy import deepcopy

import pytest
from pydantic import ValidationError

from operational_balance_archive import compact_financial_snapshot, stage_pages
from operational_balance_engine import reconcile
from operational_balance_sources import collect_sources
from operational_balance_store import STATES, digest, initial, read
from operational_delivery_register import PREFIX as REGISTER
from operational_delivery_executor_review_routes import ConfirmInput
from store_courier_domain import WORKFLOWS
from store_delivery_handover_routes import EVENTS
from store_delivery_customer_instruction_routes import STORE_DELIVERY_INSTRUCTIONS
from test_operational_balance_external_executor_confirmation import released_fixture
from test_operational_balance_delivery_confirmation_integration import client_for
from test_operational_balance_integration import run
from test_operational_courier_dispatch import LATER, PARTY

BASE = '/api/operational-balances/delivery-executor-reviews'


async def seed(db, *, packed=False):
    state, data, source, driver, row = await asyncio.to_thread(released_fixture, confirmed=False)
    row.update(active=True, status=row.pop('prior_assignment_status'), shipping_company_snapshot='مندوب الرياض')
    for key in ('unassigned_at', 'unassigned_by', 'unassignment_reason'):
        row.pop(key, None)
    source.update(order_id='100', store_delivery_assignment_id=row['id'], store_delivery_driver_id=driver['id'],
                  store_delivery_status='out_for_delivery', store_delivery_fee_snapshot=20)
    data[WORKFLOWS] = [{'user_id': 'owner', 'order_number': '10', 'stage': 'delivered',
        'assembly_status': 'completed', 'carrier_label_print_confirmed': True,
        'store_delivery_assignment_id': row['id'], 'store_courier_driver_profile_id': driver['id'],
        'store_courier_assignment_state': 'delivering'}]
    before = {**initial('owner'), **state}
    before['revision'] = 2
    before['engine']['facts']['unrelated-proof'] = {'note': 'preserved' * 8000}
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    if packed == 'paged':
        from operational_state_pages import prepare
        stored, pages = prepare('owner', before, before, before, 16 * 1024)
        await stage_pages(db, pages)
    else:
        stored = compact_financial_snapshot(before, 12 * 1024 * 1024) if packed else before
    await db[STATES].insert_one(stored)
    return before, {'order_number': '10', 'reason': 'Owner confirmed actual external delivery',
                    'expected_session_scope': digest(['owner', 'owner']), 'visible': True}


def confirming(body, preview):
    return {**body, 'request_id': 'external-owner-review-1',
            'expected_preview_hash': preview['preview_hash'], 'physical_external_delivery_confirmed': True}


@pytest.mark.parametrize('value', [False, 1, 'true', None])
def test_owner_executor_model_requires_an_explicit_boolean(value):
    with pytest.raises(ValidationError):
        ConfirmInput(order_number='10', reason='actual external service', visible=True,
            request_id='owner-external-1', expected_preview_hash='a' * 64, expected_session_scope='b' * 64,
            physical_external_delivery_confirmed=value)


@pytest.mark.parametrize('packed', [False, True, 'paged'])
def test_owner_http_atomic_release_replay_and_reconciliation_preserve_money(monkeypatch, packed):
    import operational_delivery_executor_review_service as service
    monkeypatch.setattr(service, 'now', lambda: LATER)
    async def scenario(db):
        before, body = await seed(db, packed=packed)
        raw_before = await db[STATES].find_one({'_id': 'owner'})
        source_before = await db.unified_orders.find_one({'user_id': 'owner'})
        workflow_before = await db[WORKFLOWS].find_one({'user_id': 'owner'})
        async with client_for(db) as client:
            preview = await client.post(BASE + '/preview', json=body)
            assert preview.status_code == 200, preview.text
            plan = preview.json()
            assert plan['can_confirm'] and plan['financial_effect'] == 'no_fee_cash_or_posting'
            assert plan['after']['courier_party_id'] == PARTY
            assert await db[STATES].find_one({'_id': 'owner'}) == raw_before
            request = confirming(body, plan)
            responses = await asyncio.gather(*(client.post(BASE + '/confirm', json=request) for _ in range(2)))
            assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
            assert responses[0].json() == responses[1].json()
            after = await read(db, 'owner')
            assert after['revision'] == before['revision'] + 1
            assert {k: v for k, v in after.items() if k != 'revision'} == {k: v for k, v in before.items() if k != 'revision'}
            raw_after = await db[STATES].find_one({'_id': 'owner'})
            assert {k: v for k, v in raw_after.items() if k != 'revision'} == {k: v for k, v in raw_before.items() if k != 'revision'}
            assignment = await db.store_delivery_assignments.find_one({'user_id': 'owner'})
            assert assignment['active'] is False and assignment['status'] == 'unassigned'
            assert assignment['delivery_fee_snapshot'] == 20 and not assignment.get('delivered_at')
            assert assignment['owner_executor_confirmation']['confirmed_by'] == 'owner'
            assert await db[EVENTS].count_documents({'event_type': 'store_delivery_owner_executor_confirmed'}) == 1
            assert await db[EVENTS].count_documents({'event_type': 'store_delivery_unassigned'}) == 1
            source_after = await db.unified_orders.find_one({'user_id': 'owner'})
            assert source_after['raw_by_source'] == source_before['raw_by_source']
            assert source_after['salla_shipping_current'] == source_before['salla_shipping_current']
            assert source_after['store_delivery_status'] == 'unassigned'
            workflow_after = await db[WORKFLOWS].find_one({'user_id': 'owner'})
            assert workflow_after['stage'] == workflow_before['stage']
            assert workflow_after['carrier_label_print_confirmed'] is True
            projected = reconcile(after, await collect_sources(db, 'owner', after['started_at'], LATER,
                operational_state=after), LATER)
            assert projected['engine']['delivery_register'][REGISTER + '100']['party_id'] == PARTY
            assert projected['movements'] == before['movements'] and projected['openings'] == before['openings']
            assert await db.general_ledger.count_documents({}) == 0
            conflict = await client.post(BASE + '/confirm', json={**request, 'reason': 'different authority'})
            assert conflict.status_code == 409
            assert await db[EVENTS].count_documents({'event_type': 'store_delivery_owner_executor_confirmed'}) == 1
    run(scenario)


@pytest.mark.parametrize('change', ['revision', 'source', 'fee', 'earning', 'workflow_proof', 'actor', 'owner_role', 'acknowledgement'])
def test_changed_or_financial_owner_confirmation_is_atomic_and_does_not_release(monkeypatch, change):
    import operational_delivery_executor_review_service as service
    monkeypatch.setattr(service, 'now', lambda: LATER)
    async def scenario(db):
        _, body = await seed(db)
        async with client_for(db) as client:
            preview = await client.post(BASE + '/preview', json=body)
            assert preview.status_code == 200, preview.text
            request = confirming(body, preview.json())
            headers = {}
            if change == 'revision':
                await db[STATES].update_one({'_id': 'owner'}, {'$inc': {'revision': 1}})
            elif change == 'source':
                await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {'raw_by_source.salla_direct.status': 'canceled'}})
            elif change == 'fee':
                await db.store_delivery_assignments.update_one({'user_id': 'owner'}, {'$set': {'delivery_fee_snapshot': 25}})
            elif change == 'earning':
                await db.store_delivery_driver_earnings.insert_one({'user_id': 'owner', 'assignment_id': 'original-assignment'})
            elif change == 'workflow_proof':
                await db[WORKFLOWS].update_one({'user_id': 'owner'}, {'$set': {'store_courier_delivered_at': LATER}})
            elif change == 'actor':
                headers = {'x-test-mobile': 'staff_principal'}
            elif change == 'owner_role':
                await db.users.update_one({'id': 'owner'}, {'$set': {'role': 'employee', 'created_by': 'other'}})
            elif change == 'acknowledgement':
                await db[STORE_DELIVERY_INSTRUCTIONS].insert_one({'user_id': 'owner', 'order_id': '100',
                    'driver_id': 'synthetic-driver', 'status': 'active', 'acknowledged_at': LATER})
            current = await read(db, 'owner')
            native = await db.store_delivery_assignments.find_one({'user_id': 'owner'})
            response = await client.post(BASE + '/confirm', json=request, headers=headers)
            assert response.status_code == (403 if change in {'actor', 'owner_role'} else 409), response.text
            assert await read(db, 'owner') == current
            assert await db.store_delivery_assignments.find_one({'user_id': 'owner'}) == native
            assert await db[EVENTS].count_documents({}) == 0
    run(scenario)


def test_failure_after_native_writes_rolls_back_the_entire_review_and_same_request_can_recover(monkeypatch):
    from fastapi import HTTPException
    import operational_delivery_executor_review_service as service
    monkeypatch.setattr(service, 'now', lambda: LATER)
    original = service.revoke_in_transaction
    async def fail_after_native(*args, **kwargs):
        await original(*args, **kwargs)
        raise HTTPException(503, detail={'code': 'synthetic_transaction_interruption'})
    async def scenario(db):
        _, body = await seed(db)
        async with client_for(db) as client:
            preview = await client.post(BASE + '/preview', json=body)
            assert preview.status_code == 200, preview.text
            request = confirming(body, preview.json())
            originals = {name: await db[name].find({}).to_list(None)
                         for name in (STATES, 'unified_orders', 'store_delivery_assignments', WORKFLOWS, EVENTS)}
            monkeypatch.setattr(service, 'revoke_in_transaction', fail_after_native)
            failed = await client.post(BASE + '/confirm', json=request)
            assert failed.status_code == 503
            for name, rows in originals.items():
                assert await db[name].find({}).to_list(None) == rows
            monkeypatch.setattr(service, 'revoke_in_transaction', original)
            recovered = await client.post(BASE + '/confirm', json=request)
            assert recovered.status_code == 200, recovered.text
            assert await db[EVENTS].count_documents({'event_type': 'store_delivery_owner_executor_confirmed'}) == 1
    run(scenario)
