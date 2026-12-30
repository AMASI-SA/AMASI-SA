"""Synthetic only. No sockets, production gates or ERP writes."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import operational_opening_inventory as stock
import operational_inventory_purchase_receipts as receipts
from operational_balance_store import digest, STATES
import operational_opening_supplier_exit as exits


TOKEN = 'salla-opening-' + digest(['123', ''])


async def seed(salla=False):
    db = AsyncMongoMockClient().isolated
    await db.users.insert_one(dict(id='o', role='owner'))
    await db[STATES].insert_one(dict(_id='o', owner_id='o', revision=4))
    await db.warehouse_locations_warehouses.insert_one(dict(user_id='o', id='w', status='active'))
    await db[stock.LOCATIONS].insert_one(dict(user_id='o', id='s', warehouse_id='w', state='empty', occupancy=None))
    identity = dict(item_type='product', product_id='p', mezan_product_id='p', sku='P',
                    salla_variant_id=None, configuration_key='blue')
    line = dict(kind='product', inventory_identity=identity, quantity=3, unit='piece',
                warehouse_id='w', location_id='s', preparation_state='ready', specifications={},
                unit_cost='4.50', total_cost='13.50', purchase_configuration={})
    source = exits.entry.SOURCE if salla else stock.SOURCE
    batch = digest([source, 'o', TOKEN] if salla else [source, 'o'])
    result = dict(batch_id=batch, total_quantity=3, total_cost='13.50', status='approved', lines=[line], currency='SAR', financial_effect='none')
    stamp = '2026-12-01T10:00:00+00:00'
    await db[exits.entry.ENTRIES if salla else stock.BATCHES].insert_one(dict(_id=batch if salla else 'o', id=batch, user_id='o', recorded_by='o',
        recorded_at=stamp, source_type=source, result=result, financial_effect='none',
        schema_version=stock.SCHEMA, request_hash=digest('req'), preview_hash=digest('preview')))
    await stock.place_compiled(db, 'o', result, stamp, batch, source=source)
    proof = await db[stock.RECEIPTS].find_one({})
    request = dict(request_id='exit-one', expected_session_scope=digest(['o','o']),
                   proof_id=proof['id'], location_id='s', quantity=2, reference='physical-1')
    return db, proof, request


def simulate(monkeypatch, db, proof):
    # Only this test supplies the missing independent, approved lot/supplier link.
    proof_digest = digest(proof)

    async def accepted(scoped, owner, pid):
        return dict(owner=owner, opening_token=TOKEN, salla_product_id='123', proof_id=pid, proof_hash=proof_digest, supplier_id='vendor',
                    approval_id='approved-link', approved=True, standalone=True, shared=False)

    async def transaction(database, owner, callback, *, profile):
        assert database is db and profile == 'purchase_receiving'
        return await callback(db)

    async def gate(database, owner, operation, callback, *, standalone):
        assert standalone and operation == exits.EVENT
        return await callback()

    monkeypatch.setattr(exits, 'ENABLED', True)
    monkeypatch.setattr(exits, 'entity', AsyncMock())
    monkeypatch.setattr(exits, 'approved_link', accepted)
    monkeypatch.setattr(exits, 'operational_owner', transaction)
    monkeypatch.setattr(exits, 'admitted', gate)
    monkeypatch.setattr(exits, 'active_gate', AsyncMock())


def test_blocked_without_approval(monkeypatch):
    async def run():
        db, proof, req = await seed()
        with pytest.raises(HTTPException) as exc:
            await exits.execute(db, {'id':'o'}, req, save=False)
        assert exc.value.status_code == 423
        with pytest.raises(HTTPException):
            await exits.execute(db, {'id':'o'}, req, save=True)
        monkeypatch.setattr(exits, 'ENABLED', True)
        with pytest.raises(HTTPException):
            await exits.execute(db, {'id':'o'}, req, save=False)
        assert await db.warehouse_location_events.count_documents({}) == 1
    asyncio.run(run())


@pytest.mark.parametrize('salla', [False, True])
def test_once_partial_and_conflict(monkeypatch, salla):
    async def run():
        db, proof, req = await seed(salla)
        simulate(monkeypatch, db, proof)
        preview = await exits.execute(db, {'id':'o'}, req, save=False)
        body = dict(req, preview_hash=preview['preview_hash'])
        loc = await db[stock.LOCATIONS].find_one({})
        event = await exits.execute(db, {'id':'o'}, body, save=True)
        assert event == await exits.execute(db, {'id':'o'}, body, save=True)
        from operational_inventory_purchase_returns import changed_occupancy, residual_evidence
        stored = await db[exits.EVENTS].find_one({'_id':event['id']})
        assert receipts.validate_insert(exits.EVENTS, stored)
        assert not receipts.validate_insert(exits.EVENTS, dict(stored, quantity=1))
        after = await db[stock.LOCATIONS].find_one({})
        sandbox = AsyncMongoMockClient().validator
        for name in (stock.RECEIPTS, exits.EVENTS, 'warehouse_locations_warehouses'):
            await sandbox[name].insert_many(await db[name].find({}).to_list(10))
        await sandbox[stock.LOCATIONS].insert_one(loc)
        query = dict(user_id='o', id='s', occupancy=loc['occupancy'])
        update = changed_occupancy(loc, stored, source=proof['source_type'])
        assert await receipts.validate_update(sandbox, 'o', stock.LOCATIONS, query, update)
        evidence = {('s', proof['id']):[deepcopy(proof)]}
        await residual_evidence(db, 'o', {'s':after}, evidence)
        assert evidence[('s', proof['id'])][0]['operational_total_cost'] == '4.50'
        assert event == await exits.read_exit(db, {'id':'o'}, event['id'])
        assert event['operational_total_cost'] == '9.00' and event['financial_effect'] == 'none'
        assert not {'invoice_id','credit_id','amounts'} & event.keys()
        for change in [dict(quantity=1), dict(request_id='retry-two'), dict(preview_hash='0'*64)]:
            with pytest.raises(HTTPException):
                await exits.execute(db, {'id':'o'}, dict(body, **change), save=True)
        assert (await db[stock.LOCATIONS].find_one({}))['occupancy']['total_quantity'] == 1
        assert (await db[STATES].find_one({}))['revision'] == 5
        assert await db[stock.RECEIPTS].find_one({}) == proof
        assert await db.warehouse_location_events.count_documents({}) == 2
        assert not receipts.validate_insert('warehouse_location_events', dict(event, event_type='invalid'))
    asyncio.run(run())


@pytest.mark.parametrize('case', ['consumed','reserved','component','adopted','supplier','shared','cost','identity',
                                  'over','location','owner','invoice','stale'])
def test_hold(monkeypatch, case):
    async def run():
        db, proof, req = await seed()
        simulate(monkeypatch, db, proof)
        before = await exits.execute(db, {'id':'o'}, req, save=False)
        if case in ('reserved','component'):
            coll, rule = (('mezan_inventory_reservations_v2', dict(status='active')) if case == 'reserved'
                          else ('mezan_component_consumption_units_v1', dict(state='reserved')))
            await db[coll].insert_one(dict(user_id='o', allocations=[dict(lot_id=proof['id'])], **rule))
        elif case == 'consumed':
            await db.mezan_inventory_reservations_v2.insert_one(dict(user_id='o', status='consumed', lot_id=proof['id']))
        elif case == 'adopted':
            await db[stock.RECEIPTS].insert_one(dict(user_id='o', adopted_receipt_ids=[proof['id']]))
        elif case in ('supplier','shared'):
            link = await exits.approved_link(db, 'o', proof['id'])
            link.update({'supplier_id':''} if case == 'supplier' else {'shared':True})
            monkeypatch.setattr(exits, 'approved_link', AsyncMock(return_value=link))
        elif case in ('cost','identity','invoice'):
            field = {'cost':'operational_unit_cost','identity':'sku','invoice':'source_type'}[case]
            await db[stock.RECEIPTS].update_one({}, {'$set':{field:receipts.SOURCE if case=='invoice' else 'X'}})
        elif case == 'over':
            req['quantity'] = 4
        elif case == 'location':
            req['location_id'] = 'other'
        elif case == 'owner':
            req['expected_session_scope'] = digest(['other','other'])
        else:
            await db[STATES].update_one({}, {'$inc':{'revision':1}})
        if case != 'stale':
            with pytest.raises(HTTPException):
                await exits.execute(db, {'id':'o'}, req, save=False)
        with pytest.raises(HTTPException):
            await exits.execute(db, {'id':'o'}, dict(req, preview_hash=before['preview_hash']), save=True)
        assert await db.warehouse_location_events.count_documents({}) == 1
        assert (await db[stock.LOCATIONS].find_one({}))['occupancy']['total_quantity'] == 3
    asyncio.run(run())


def test_documented_purchase_keeps_existing_writer_and_revision_fence():
    import operational_inventory_purchase_returns as returns

    async def run():
        db, _, _ = await seed()
        assert exits.ENABLED is False
        pid = digest([receipts.SOURCE, 'o', 'receipt', 0])
        item = dict(source_type=receipts.SOURCE, receipt_id=pid, lot_id=pid, source_id='receipt',
                    source_line_id='0', quantity=3, unit='piece')
        occupancy = dict(items=[item], total_quantity=3)
        await db[stock.LOCATIONS].update_one({}, {'$set':{'occupancy':occupancy}})
        loc = await db[stock.LOCATIONS].find_one({})
        result = dict(event_type=returns.RETURN, source_type=receipts.SOURCE, invoice_id='invoice',
                      supplier_id='supplier', receipt_id='receipt', invoice_line_id='line', source_line_id='0',
                      proof_id=pid, location_id='s', warehouse_id='w', quantity=1, original_quantity=3,
                      unit='piece', reference='ref', return_date='2026-12-01', preview_hash=digest('p'),
                      amounts=dict(net='4.50', tax='0.00', gross='4.50'), financial_effect='none',
                      financial_writer=returns.WRITER, currency='SAR')
        await returns.persist_exit(db, 'o', result, loc, 4, 'first', digest('first'))
        stored = await db[returns.EVENTS].find_one({'_id':'first'})
        assert receipts.validate_insert(returns.EVENTS, stored)
        assert stored['financial_writer'] == returns.WRITER and 'event_hash' not in stored
        with pytest.raises(HTTPException):
            await returns.persist_exit(db, 'o', result, loc, 4, 'second', digest('second'))
        assert not await db[returns.EVENTS].find_one({'_id':'second'})
        assert (await db[stock.LOCATIONS].find_one({}))['occupancy']['total_quantity'] == 2
    asyncio.run(run())
