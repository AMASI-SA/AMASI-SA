"""External storage preserves existing scoped reads and fail-closed results."""
from copy import deepcopy

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import operational_balance_archive as archive
import operational_balance_store as store
from operational_state_pages import PAGED, read_view
from test_operational_balance_overflow_roundtrip import noise, paged_fixture


async def seed_read_pages(db, pages):
    # mongomock-motor.with_options returns a synchronous collection. These
    # cases exercise reads; real majority staging is covered by the Mongo suite.
    for row in pages:
        await db[archive.AUDIT_PAGES].insert_one(row)


@pytest.fixture(autouse=True)
def enable_pages(monkeypatch):
    monkeypatch.setenv('OPERATIONAL_STATE_PAGES_WRITE_ENABLED', 'true')


@pytest.mark.asyncio
async def test_full_value_projection_rejects_a_contradictory_inline_marker():
    db = AsyncMongoMockClient().paged_marker_views
    _, (stored, pages) = paged_fixture()
    await seed_read_pages(db, pages)
    stored['engine']['facts'] = {}
    await db[store.STATES].insert_one(stored)
    with pytest.raises(HTTPException) as rejected:
        await read_view(db, {'_id': 'owner', 'owner_id': 'owner'}, {'engine.facts': 1})
    assert rejected.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize('accepted', [False, True])
async def test_paged_provider_fee_evidence_is_exact_or_absent_without_posting(accepted):
    from test_provider_fee_statement_actual_sources import load, seeded
    db, state = await seeded(accepted=accepted)
    state['engine']['provider_fee_inputs']['padding'] = ''.join(noise(24))
    stored, pages = archive.prepare(state['owner_id'], {}, state, state, 8000)
    assert PAGED in stored
    await seed_read_pages(db, pages)
    await db[store.STATES].replace_one({'_id': state['_id']}, stored)
    result = await load(db)
    if accepted:
        assert result['order-one']['available'] is True
        assert result['order-one']['fee_total'] == '8.05'
        assert result['order-one']['plan_id'] == 'Installments3Months'
    else:
        assert result == {}
    assert await db[store.STATES].find_one({'_id': state['_id']}) == stored
    assert await db.general_ledger.count_documents({}) == 0


@pytest.mark.asyncio
async def test_paged_inventory_rows_keep_supplier_own_scope_and_pagination():
    from test_web_extra_pages import fixture, resource
    db, _, client = await fixture([('extra.inventory_purchases', 'read')],
                                 [resource('supplier', 'supplier', 'own')])
    state = store.initial('owner')
    state['inventory_purchases'] = [
        {'id': str(i), 'supplier_id': 'supplier', 'actor_id': 'staff',
         'invoice_number': 'own-' + str(i), 'gross': '12.00', 'note': text}
        for i, text in enumerate(noise(10))]
    state['inventory_purchases'] += [
        {'id': 'private', 'supplier_id': 'supplier', 'actor_id': 'peer', 'invoice_number': 'PRIVATE'},
        {'id': 'hidden', 'supplier_id': 'hidden', 'actor_id': 'staff', 'invoice_number': 'HIDDEN'}]
    stored, pages = archive.prepare('owner', {}, store.initial('owner'), state, 8000)
    assert 'inventory_purchases' in stored[PAGED]['fields']
    await seed_read_pages(db, pages)
    await db[store.STATES].insert_one(stored)
    async with client:
        first = await client.get('extra.inventory_purchases')
        second = await client.get('extra.inventory_purchases?page=2')
    assert first.status_code == second.status_code == 200
    assert first.json()['has_more'] and len(first.json()['rows']) == 8
    assert not second.json()['has_more'] and len(second.json()['rows']) == 2
    assert all(row['invoice_number'].startswith('own-')
               for row in first.json()['rows'] + second.json()['rows'])
    assert 'PRIVATE' not in first.text + second.text and 'HIDDEN' not in first.text + second.text


@pytest.mark.asyncio
async def test_mobile_statement_history_retains_paged_review_counts():
    from test_provider_statement_employee_access import setup, grant, MOBILE, STAFF
    from test_operational_balance_statement_reconciliation import document, RECONCILIATION, STATEMENTS
    db, client = await setup()
    doc = document()
    await db[STATEMENTS].insert_one(doc)
    state = await db[store.STATES].find_one({'_id': 'owner'})
    counts = {'matched': 1, 'missing': 0, 'different': 0, 'blocked': 0}
    state[RECONCILIATION] = {'statement_summaries': {doc['id']: {'counts': counts}},
                             'padding': ''.join(noise(24))}
    stored, pages = archive.prepare('owner', {}, state, state, 8000)
    assert RECONCILIATION in stored[PAGED]['fields']
    await seed_read_pages(db, pages)
    await db[store.STATES].replace_one({'_id': 'owner'}, stored)
    async with client:
        assert (await grant(client, 'read'))[0].status_code == 200
        response = await client.get(MOBILE, headers=STAFF)
    assert response.status_code == 200, response.text
    item = response.json()['items'][0]
    assert item['counts'] == counts and item['status'] == 'matched'
    assert await db[store.STATES].find_one({'_id': 'owner'}) == stored


@pytest.mark.asyncio
async def test_real_paged_employee_statement_remains_self_only_and_revocable(monkeypatch):
    from test_employee_balance_reads import EmployeeBalanceReadsTests
    from mobile_app_permissions import MOBILE_APP_ACCESS
    context = EmployeeBalanceReadsTests()
    await context.asyncSetUp()
    try:
        monkeypatch.setattr(store, 'MAX_STATE_BYTES', 8000)
        for text in noise(20, 400):
            await context.movement(amount='1.25', note=text)
        await context.movement(party_id='peer-employee', amount='400.00', note='PRIVATE PEER')
        raw = await context.db[store.STATES].find_one({'_id': 'owner'})
        assert 'movements' in raw[PAGED]['fields']
        before = deepcopy(raw)
        response = await context.page()
        assert response.status_code == 200, response.text
        assert response.json()['summary']['current_balance'] == '1975.00'
        assert response.json()['summary']['custody_amount'] == '500.00'
        assert 'PRIVATE PEER' not in response.text and 'peer-employee' not in response.text
        await context.db[MOBILE_APP_ACCESS].update_one({'user_id': 'staff'}, {'$set': {'enabled': False}})
        assert (await context.page()).status_code == 403
        assert await context.db[store.STATES].find_one({'_id': 'owner'}) == before
    finally:
        await context.asyncTearDown()
