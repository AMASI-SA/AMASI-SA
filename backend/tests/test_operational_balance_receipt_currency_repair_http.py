"""Real snapshot reads, owner HTTP, archive/CAS and replay; disposable loopback Mongo."""
from copy import deepcopy
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import FastAPI

from operational_balance_routes import make_operational_balance_router
from operational_balance_store import STATES, digest, read
from test_operational_balance_supplier_invoice_preview import database, contents
from test_operational_balance_receipt_currency_repair import sample


async def seed(db, *, paged=False):
    state, invoice, key, _, proofs = sample()
    state['engine']['as_of'] = '2026-09-04T09:00:00+00:00'
    state['_id'] = state['owner_id']
    if paged:
        from operational_state_pages import prepare
        from operational_balance_archive import stage_pages
        state['engine']['facts'].update({f'retained-proof-{i}': {'proof': 'synthetic original ' * 250}
                                        for i in range(350)})
        packed, pages = prepare('shop', state, state, state, 1024*1024)
        await stage_pages(db, pages)
    else:
        packed = deepcopy(state)
    invoice['session_id'] = 'receiving-session'
    await db[STATES].insert_one(packed)
    await db.users.insert_many([dict(id='shop', role='owner', is_active=True),
        dict(id='foreign', role='owner', is_active=True),
        dict(id='staff', role='employee', created_by='shop', is_active=True)])
    await db.mezan_supplier_invoices_v2.insert_one(deepcopy(invoice))
    await db.mezan_suppliers_v2.insert_one(dict(user_id='shop', id='maker', name='Synthetic maker'))
    await db.mezan_supplier_receiving_events_v1.insert_one(dict(user_id='shop', id='scan',
        piece_id='piece-one', order_number='11', order_item_id='salla:11:line', unit_index=1,
        session_id='receiving-session', supplier_context={'id':'maker'}, supplier_invoice_id=invoice['id'],
        finalized_at=invoice['approved_at'], financial_invoice_created=True,
        event_type='supplier_piece_service_recorded', experiment_mode=False))
    await db.unified_orders.insert_one(dict(user_id='shop', raw_by_source={'salla_direct':dict(
        id='order', reference_id='11', created_at=state['started_at'],
        items=[dict(id='line', quantity=1)])}))
    return state, invoice, key


async def client_request(db, *, method='GET', principal='shop', suffix='', json=None):
    app = FastAPI()
    async def current(): return {'id': principal}
    app.include_router(make_operational_balance_router(db, current), prefix='/api')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
        return await client.request(method, '/api/operational-balances/supplier-invoice-review'+suffix, json=json)


async def preview(db, state, invoice):
    response = await client_request(db, suffix='/receiving/'+invoice['id']+'/correction-preview?'+urlencode(
        dict(expected_as_of=state['engine']['as_of'], expected_revision=state['revision'])))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['posting_allowed'] is False and result['read_only'] is True
    assert result['currency_repair']['can_correct'] is True, result
    return dict(invoice_id=invoice['id'], expected_as_of=state['engine']['as_of'],
        expected_revision=state['revision'], expected_session_scope=digest(['shop','shop']),
        expected_preview_hash=result['currency_repair']['preview_hash'], request_id='synthetic-currency-repair')


@pytest.mark.asyncio
@pytest.mark.parametrize('paged', [False, True])
async def test_exact_http_correction_preserves_every_other_record_and_replays_once(paged):
    async with database() as db:
        state, invoice, key = await seed(db, paged=paged)
        before = await contents(db)
        payload = await preview(db, state, invoice)
        assert before == await contents(db)
        response = await client_request(db, method='POST', suffix='/receiving/currency-repair', json=payload)
        assert response.status_code == 200, response.text
        assert response.json() == dict(ok=True, invoice_id=invoice['id'], bank_movements_created=0,
                                       allocations_changed=False, openings_changed=False)
        after = await read(db, 'shop')
        assert after['revision'] == 8
        assert after['movements'] == state['movements'] and after['openings'] == state['openings']
        assert after['engine']['obligations'][key] == dict(state['engine']['obligations'][key],
            currency='SAR', source_invoice_id=invoice['id'])
        assert all(after['engine']['facts'][k] == v for k,v in state['engine']['facts'].items())
        assert len(after['audit']) == 1 and len(after['requests']) == 1
        saved = await contents(db)
        replay = await client_request(db, method='POST', suffix='/receiving/currency-repair', json=payload)
        assert replay.status_code == 200 and replay.json() == response.json()
        assert await contents(db) == saved
        for name, records in before.items():
            from operational_balance_archive import AUDIT_PAGES
            if name not in {STATES, AUDIT_PAGES}:
                assert saved[name] == records
            elif name == AUDIT_PAGES:
                preserved = {row['_id']:row for row in saved[name]}
                assert all(preserved[row['_id']] == row for row in records)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['revision', 'source', 'allocation', 'native', 'native-request',
    'native-ledger', 'foreign-owner', 'staff', 'session'])
async def test_owner_source_or_settlement_change_cannot_become_a_currency_write(change):
    async with database() as db:
        state, invoice, key = await seed(db)
        payload = await preview(db, state, invoice)
        principal = 'shop'
        if change == 'revision': await db[STATES].update_one({'_id':'shop'}, {'$inc':{'revision':1}})
        elif change == 'source':
            await db.mezan_supplier_invoices_v2.update_one({'id':invoice['id']}, {'$set':{'total_halalas':1}})
        elif change == 'allocation':
            await db[STATES].update_one({'_id':'shop'}, {'$set':{'movements.0.allocations':[dict(obligation_id=key, amount='1.00')]}})
        elif change == 'native':
            await db.mz2_supplier_settlements_v2.insert_one(dict(user_id='shop', invoice_id=invoice['id'], kind='payment'))
        elif change == 'native-request':
            await db.mz2_supplier_payment_operations.insert_one(dict(user_id='shop',
                request={'invoice_id':invoice['id']}, status='succeeded'))
        elif change == 'native-ledger':
            from accounting_ledger_v2 import GENERAL_LEDGER_COLLECTION
            await db[GENERAL_LEDGER_COLLECTION].insert_one(dict(user_id='shop', metadata={'invoice_id':invoice['id']}))
        elif change in {'foreign-owner','staff'}: principal = 'foreign' if change == 'foreign-owner' else 'staff'
        elif change == 'session': payload['expected_session_scope'] = 'a'*64
        before = await contents(db)
        response = await client_request(db, method='POST', principal=principal, suffix='/receiving/currency-repair', json=payload)
        assert response.status_code in {403,409}, response.text
        assert await contents(db) == before


@pytest.mark.asyncio
async def test_source_change_at_final_admission_keeps_prior_financial_state(monkeypatch):
    import operational_receipt_currency_repair_service as service
    async with database() as db:
        state, invoice, key = await seed(db)
        payload = await preview(db, state, invoice)
        original, calls = service._fresh_plan, []
        async def change_before_final_check(db_, owner, payload_):
            calls.append(True)
            if len(calls) == 2:
                await db_.unified_orders.update_one({'user_id':'shop'},
                    {'$set':{'g47_salla_snapshot.requires_authoritative_refresh':True}})
            return await original(db_, owner, payload_)
        monkeypatch.setattr(service, '_fresh_plan', change_before_final_check)
        response = await client_request(db, method='POST', suffix='/receiving/currency-repair', json=payload)
        assert response.status_code == 409 and len(calls) == 2, response.text
        after = await read(db, 'shop')
        assert after == state


@pytest.mark.asyncio
async def test_real_cas_conflict_preserves_concurrent_movement_without_reinterpreting_it(monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    async with database() as db:
        state, invoice, key = await seed(db)
        payload = await preview(db, state, invoice)
        original, intercepted = AsyncIOMotorCollection.replace_one, []
        concurrent = dict(id='concurrent-owner-payment', party_type='supplier', party_id='maker',
            currency='SAR', kind='payment', direction='outgoing', amount='3.00', allocations=[])
        async def race(collection, query, replacement, *args, **kwargs):
            if collection.name == STATES and collection.database.name == db.name and not intercepted:
                intercepted.append(True)
                await collection.update_one({'_id':'shop'}, {'$inc':{'revision':1}, '$push':{'movements':concurrent}})
            return await original(collection, query, replacement, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, 'replace_one', race)
        response = await client_request(db, method='POST', suffix='/receiving/currency-repair', json=payload)
        assert response.status_code == 409 and intercepted, response.text
        after = await read(db, 'shop')
        assert after['revision'] == state['revision']+1
        assert after['engine'] == state['engine'] and after['audit'] == state['audit'] and after['requests'] == state['requests']
        assert after['movements'] == [*state['movements'], concurrent]
