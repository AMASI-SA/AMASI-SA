"""Real Mongo/HTTP proof for the original-assignment owner fee review."""
import asyncio
from copy import deepcopy

import pytest

from operational_balance_engine import reconcile
from operational_balance_sources import collect_sources
from operational_balance_store import STATES, initial, read
from operational_driver_delivery_adoption import PREFIX
from test_operational_balance_integration import run
from test_operational_balance_delivery_confirmation_integration import client_for
from test_operational_balance_driver_original_assignment_adoption import assigned_fixture
from test_operational_balance_driver_original_assignment_review import payload
from test_operational_balance_sources import HardBoundaryDB
from test_operational_courier_dispatch import OBSERVED, LATER

BASE = '/api/operational-balances/driver-delivery-adoptions'


async def seed(db):
    state, data, _, driver, _ = assigned_fixture()
    source = await collect_sources(HardBoundaryDB(data), 'owner', state['started_at'], OBSERVED, operational_state=state)
    state = {**initial('owner'), **reconcile(state, source, OBSERVED)}
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    await db[STATES].insert_one(state)
    return state, payload(driver)


def test_original_assignment_actual_http_cas_replay_reconcile_keeps_native_rows_unchanged(monkeypatch):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)
    async def scenario(db):
        previous, body = await seed(db)
        originals = {name: await db[name].find({'user_id': 'owner'}, {'_id': 0}).to_list(None)
            for name in ('unified_orders', 'store_delivery_assignments', 'store_delivery_driver_earnings', 'store_delivery_collections')}
        async with client_for(db) as client:
            response = await client.post(BASE + '/preview', json=body)
            assert response.status_code == 200, response.text
            proposal = response.json()
            assert proposal['can_confirm'] and proposal['adoption_kind'] == 'existing_assignment'
            assert proposal['items'][0]['assignment_id'] == 'original-assignment'
            request = {**body, 'expected_preview_hash': proposal['preview_hash'], 'request_id': 'original-fee-save-1',
                'evidence_ref': 'Owner actual delivery and original native fee/opening/payout review',
                'confirm_delivery_fee_and_previous_payments': True}
            responses = await asyncio.gather(client.post(BASE + '/confirm', json=request), client.post(BASE + '/confirm', json=request))
            assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
            assert responses[0].json() == responses[1].json()
            saved = await read(db, 'owner')
            assert saved['engine']['obligations'] == previous['engine']['obligations']
            assert saved['movements'] == previous['movements'] and saved['openings'] == previous['openings']
            assert saved['engine']['facts'][PREFIX + '100']['assignment_id'] == 'original-assignment'
            assert len(saved['audit']) == len(previous['audit']) + 1
            result = reconcile(saved, await collect_sources(db, 'owner', saved['started_at'], LATER,
                operational_state=saved), LATER)
            fee = result['engine']['obligations']['shipping:100:base_shipping']
            assert (fee['confirmed'], fee['party_id'], fee['assignment_id']) == ('20.00', 'synthetic-driver', 'original-assignment')
            assert result['movements'] == previous['movements']
            for name, rows in originals.items():
                assert await db[name].find({'user_id': 'owner'}, {'_id': 0}).to_list(None) == rows
            assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize('change', ['fee', 'driver', 'active', 'earning'])
def test_original_assignment_changed_after_preview_cannot_save_owner_fee_authority(monkeypatch, change):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)
    async def scenario(db):
        _, body = await seed(db)
        async with client_for(db) as client:
            preview = await client.post(BASE + '/preview', json=body)
            assert preview.status_code == 200 and preview.json()['can_confirm'], preview.text
            proposal = preview.json()
            if change == 'earning':
                await db.store_delivery_driver_earnings.insert_one({'user_id': 'owner', 'order_id': '100', 'order_number': '10'})
            else:
                key, value = {'fee': ('delivery_fee_snapshot', 25), 'driver': ('driver_id', 'other'), 'active': ('active', False)}[change]
                await db.store_delivery_assignments.update_one({'user_id': 'owner'}, {'$set': {key: value}})
            before = await read(db, 'owner')
            response = await client.post(BASE + '/confirm', json={**body, 'expected_preview_hash': proposal['preview_hash'],
                'request_id': 'changed-original-save', 'evidence_ref': 'owner actual delivery',
                'confirm_delivery_fee_and_previous_payments': True})
            assert response.status_code == 409, response.text
            assert await read(db, 'owner') == before
    run(scenario)
