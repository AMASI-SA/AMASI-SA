"""Real Mongo snapshot/HTTP/CAS proof for owner-only delivery adoption."""
import asyncio
from copy import deepcopy

import pytest

from operational_balance_engine import reconcile
from operational_balance_sources import collect_sources
from operational_balance_store import STATES, initial, read, digest
from operational_driver_delivery_adoption import PREFIX
from test_operational_balance_integration import run
from test_operational_balance_delivery_confirmation_integration import client_for
from test_operational_balance_driver_delivery_adoption import fixture
from test_operational_courier_dispatch import OBSERVED, LATER
from test_operational_balance_sources import HardBoundaryDB

BASE = '/api/operational-balances/driver-delivery-adoptions'


def body():
    return {'order_numbers': ['10'], 'driver_id': 'synthetic-driver', 'amount': '20.00',
        'created_from': '2026-11-01', 'expected_session_scope': digest(['owner', 'owner']), 'visible': True}


async def seed(db):
    state, data, _, _ = fixture()
    sources = await collect_sources(HardBoundaryDB(data), 'owner', state['started_at'], OBSERVED, operational_state=state)
    state = {**initial('owner'), **reconcile(state, sources, OBSERVED)}
    state['engine']['facts']['unrelated-proof'] = {'preserve': True}
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    await db[STATES].insert_one(state)
    return state


def test_actual_owner_preview_confirm_cas_replay_and_reconcile_preserve_original_sources(monkeypatch):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)
    async def scenario(db):
        await seed(db)
        previous = await read(db, 'owner')
        originals = {name: await db[name].find({'user_id': 'owner'}, {'_id': 0}).to_list(None)
            for name in ('unified_orders', 'store_drivers', 'store_delivery_assignments',
                         'store_delivery_driver_earnings', 'store_delivery_collections')}
        async with client_for(db) as client:
            preview = await client.post(BASE + '/preview', json=body())
            assert preview.status_code == 200, preview.text
            proposal = preview.json()
            assert proposal['can_confirm'] and proposal['fee_total'] == '20.00'
            assert await read(db, 'owner') == previous
            request = {**body(), 'expected_preview_hash': proposal['preview_hash'], 'request_id': 'unique-save-1',
                'evidence_ref': 'owner reviewed physical driver, fee, opening and prior payouts',
                'confirm_delivery_fee_and_previous_payments': True}
            responses = await asyncio.gather(client.post(BASE + '/confirm', json=request),
                client.post(BASE + '/confirm', json=request))
            assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
            assert responses[0].json() == responses[1].json()
            saved = await read(db, 'owner')
            assert saved['engine']['obligations'] == previous['engine']['obligations']
            assert saved['movements'] == previous['movements'] and saved['openings'] == previous['openings']
            assert len(saved['audit']) == len(previous['audit']) + 1
            assert PREFIX + '100' in saved['engine']['facts']
            assert saved['engine']['facts']['unrelated-proof'] == {'preserve': True}
            again = await client.post(BASE + '/confirm', json={**request, 'request_id': 'new-save-2'})
            assert again.status_code == 200, again.text
            assert await read(db, 'owner') == saved
            source = await collect_sources(db, 'owner', saved['started_at'], LATER, operational_state=saved)
            result = reconcile(saved, source, LATER)
            assert result['engine']['obligations']['shipping:100:base_shipping']['confirmed'] == '20.00'
            assert result['engine']['obligations']['shipping:100:base_shipping']['party_id'] == 'synthetic-driver'
            assert result['movements'] == previous['movements']
            repeated = reconcile(result, await collect_sources(db, 'owner', result['started_at'], LATER,
                operational_state=result), LATER)
            assert repeated['engine']['obligations'] == result['engine']['obligations']
            for name, docs in originals.items():
                assert await db[name].find({'user_id': 'owner'}, {'_id': 0}).to_list(None) == docs
            assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize('change', ['source', 'driver', 'assignment', 'earning', 'collection', 'role'])
def test_changes_after_preview_cannot_save_authority(change, monkeypatch):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)
    async def scenario(db):
        await seed(db)
        async with client_for(db) as client:
            result = await client.post(BASE + '/preview', json=body())
            assert result.status_code == 200 and result.json()['can_confirm'], result.text
            request = {**body(), 'expected_preview_hash': result.json()['preview_hash'], 'request_id': 'stale-save-1',
                'evidence_ref': 'owner reviewed original evidence', 'confirm_delivery_fee_and_previous_payments': True}
            if change == 'source': await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {'raw_by_source.salla_direct.updated_at': LATER}})
            elif change == 'driver': await db.store_drivers.update_one({'user_id': 'owner'}, {'$set': {'status': 'inactive'}})
            elif change == 'role': await db.users.update_one({'id': 'owner'}, {'$set': {'role': 'employee'}})
            else:
                collection = {'assignment': 'store_delivery_assignments', 'earning': 'store_delivery_driver_earnings',
                    'collection': 'store_delivery_collections'}[change]
                await db[collection].insert_one({'user_id': 'owner', 'id': 'new-native', 'order_id': '100',
                    'order_number': '10', 'driver_id': 'other', 'active': True})
            before = await read(db, 'owner')
            denied = await client.post(BASE + '/confirm', json=request)
            assert denied.status_code in (403, 409), denied.text
            assert await read(db, 'owner') == before
    run(scenario)


@pytest.mark.parametrize('headers', [{'x-test-user': 'staff'}, {'x-test-user': 'viewer'},
    {'x-test-user': 'other'}, {'x-test-mobile': 'staff_principal'}])
def test_owner_native_actor_scope_is_not_replaced_by_an_owner_subject(headers, monkeypatch):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)
    async def scenario(db):
        await seed(db)
        before = await read(db, 'owner')
        async with client_for(db) as client:
            response = await client.post(BASE + '/preview', json=body(), headers=headers)
            assert response.status_code == 403, response.text
        assert await read(db, 'owner') == before
    run(scenario)
