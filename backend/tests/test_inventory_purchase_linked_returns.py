"""Loopback Mongo only. Real HTTP receipt, return and existing operational adjustment."""
from copy import deepcopy
import pytest
from test_operational_balance_integration import run, started, NOW
from test_operational_balance_opening_inventory import client
from test_operational_balance_standalone_inventory import setup
from test_operational_inventory_purchase_receipts import command, OWNER
from operational_inventory_purchase_receipts import save, context
from operational_balance_inventory import save_purchase
from operational_balance_store import digest, read

BASE = '/api/operational-balances'
SCOPE = digest(['owner', 'owner'])


async def seed(db, quantities=(2, 3)):
    await setup(db)
    await db.mezan_inventory_receipts_v2.create_index([('user_id',1),('idempotency_key',1)],unique=True)
    await started(db, supplier='0')
    purchase = await save_purchase(db, 'owner', 'owner', {
        'request_id':'general-invoice', 'expected_session_scope':SCOPE,
        'supplier_id':'supplier', 'invoice_number':'LAB-5', 'invoice_date':'2026-10-07',
        'receipt_tracking_version':1, 'lines':[{'kind':'product', 'item_id':'product',
        'quantity':5, 'unit_price':'12.50', 'tax':'9.38',
        'purchase_configuration':{'state':'ready','selections':[],'inputs':[]}}]}, clock=NOW)
    receipts = []
    for i, q in enumerate(quantities):
        body = await command(db, purchase, quantity=q, request_id='general-batch-'+str(i))
        receipt = await save(db, OWNER, purchase['id'], body)
        assert await save(db, OWNER, purchase['id'], body) == receipt
        receipts.append(receipt)
    last = receipts[-1]
    path = f"{BASE}/inventory-purchases/{purchase['id']}/receipts/{last['receipt_id']}/returns"
    body = dict(request_id='return-at-shelf', expected_session_scope=SCOPE,
        line_id=last['lines'][0]['invoice_line_id'], quantity=1, location_id='shelf',
        reference='EXIT-01', return_date='2026-10-08')
    return purchase, receipts, path, body


async def exit_command(c, path, body):
    p = await c.post(path+'/preview', json=body)
    assert p.status_code == 200, p.text
    return dict(body, preview_hash=p.json()['preview_hash'])


def credit(purchase, event):
    return dict(request_id='supplier-credit-1', expected_session_scope=SCOPE, invoice_id=purchase['id'],
        reference='CN-01', business_date='2026-10-09', kind='return', accepted=True,
        physical_return_id=event['id'], confirmed_values=event['amounts'],
        lines=[dict(kind='product', item_id='product', purchase_line_key=purchase['lines'][0]['purchase_line_key'],
                    quantity=event['quantity'])])


def test_two_plus_three_real_credit_and_replay():
    async def scenario(db):
        purchase, batches, path, body = await seed(db)
        before = await read(db, 'owner')
        assert purchase['outstanding'] == '71.88'
        async with client(db, 'owner') as c:
            payload = await exit_command(c, path, body)
            response = await c.post(path+'/save', json=payload)
            assert response.status_code == 200, response.text
            event = response.json()
            assert event['receipt_id'] == batches[1]['receipt_id']
            assert event['amounts'] == {'net':'12.50','tax':'1.88','gross':'14.38'}
            assert (await c.post(path+'/save', json=payload)).json() == event
            assert (await read(db,'owner'))['engine'] == before['engine']
            assert (await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']['total_quantity'] == 4
            money = credit(purchase, event)
            url = BASE+'/supplier-adjustments'
            wrong = deepcopy(money)
            wrong['confirmed_values']['tax'] = '1.87'
            wrong['request_id'] = 'rejected-tax'
            assert (await c.post(url,json=wrong)).status_code == 409
            ack = await c.post(url,json=money)
            assert ack.status_code == 200, ack.text
            assert ack.json()['outstanding'] == '57.50'
            assert (await c.post(url,json=money)).json() == ack.json()
            duplicate = dict(money, request_id='another-credit', reference='CN-02')
            assert (await c.post(url,json=duplicate)).status_code == 409
            res = await c.get(f"{BASE}/inventory-purchases/{purchase['id']}/receiving-context")
            assert res.status_code == 200, res.text
            result = res.json()['invoice']
            assert result['return_history'][0]['credit_id'] == ack.json()['adjustments'][0]['id']
            assert result['lines'][0]['pending_receipt_quantity'] == 0
            assert result['lines'][0]['physically_returned_quantity'] == 1
            assert len(result['receipt_history']) == 2
            assert (await c.post(path+'/save',json=payload)).json() == event
        final = await read(db,'owner')
        assert len(final['supplier_adjustments']) == 1 and final['movements'] == before['movements']
        assert final['engine']['obligations'][purchase['obligation_id']]['confirmed'] == '57.50'
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.warehouse_location_events.count_documents({}) == 3
    run(scenario)


def test_partial_return_keeps_inbound_quantity_and_cost_and_final_cent():
    from operational_inventory_projection import projection
    async def scenario(db):
        purchase, batches, path, body = await seed(db,(2,))
        async with client(db,'owner') as c:
            for index in range(2):
                req = dict(body,reference='OUT-'+str(index),request_id='partial-return-'+str(index))
                evt = (await c.post(path+'/save',json=await exit_command(c,path,req))).json()
                projection_rows = (await projection(db,'owner'))['items']
                assert sum(x['physical'] for x in projection_rows)==1-index
                assert all(x['operational_unit_cost']=='12.50' and x['available']==0 for x in projection_rows)
                cmd = dict(credit(purchase,evt),reference='CREDIT-'+str(index),request_id='credit-partial-'+str(index))
                ack = await c.post(BASE+'/supplier-adjustments',json=cmd)
                assert ack.status_code==200,ack.text
                view = (await context(db,OWNER,purchase['id']))['invoice']['lines'][0]
                assert view['pending_receipt_quantity']==3 and view['net_received_quantity']==1-index
            remaining = await command(db,purchase,quantity=3,request_id='receive-last')
            saved = await save(db,OWNER,purchase['id'],remaining)
            new_path = path.replace(batches[0]['receipt_id'],saved['receipt_id'])
            last = dict(body,quantity=3,reference='EXIT-03',request_id='final-exit')
            event = (await c.post(new_path+'/save',json=await exit_command(c,new_path,last))).json()
            ack = await c.post(BASE+'/supplier-adjustments',json=credit(purchase,event))
            assert ack.status_code==200,ack.text
            row = ack.json()
            assert row['outstanding']==row['lines'][0]['remaining_tax']==row['lines'][0]['remaining_net']=='0.00'
            assert len(row['adjustments'])==3
            assert (await db.warehouse_locations.find_one({'id':'shelf'}))['state']=='empty'
    run(scenario)


def test_conflicts_and_scope_and_stale_preview():
    async def scenario(db):
        purchase, batches, path, body = await seed(db)
        async with client(db,'staff') as staff:
            assert (await staff.post(path+'/preview',json=body)).status_code==403
        async with client(db,'owner') as c:
            for change in [dict(line_id='f'*64),dict(location_id='another'),dict(quantity=4),
                           dict(expected_session_scope='b'*64),dict(return_date='2026-10-01')]:
                assert (await c.post(path+'/preview',json=dict(body,**change))).status_code==409
            assert (await c.post(path+'/preview',json=dict(body,amount='0.01'))).status_code==422
            invalid = path.replace(batches[-1]['receipt_id'],'f'*64)
            assert (await c.post(invalid+'/preview',json=body)).status_code==409
            cmd = await exit_command(c,path,body)
            draft = credit(purchase,dict(quantity=1,amounts={},id=''))
            del draft['physical_return_id'],draft['confirmed_values']
            draft['request_id']='unlinked-return'
            assert (await c.post(BASE+'/supplier-adjustments',json=draft)).status_code==409
            await db.mezan_inventory_reservations_v2.insert_one({'user_id':'owner','status':'active',
                'allocations':[{'location_id':'shelf'}]})
            assert (await c.post(path+'/save',json=cmd)).status_code==409
            await db.mezan_inventory_reservations_v2.delete_many({'user_id':'owner'})
            pid = digest(['standalone_inventory_purchase_receipt','owner',batches[-1]['receipt_id'],0])
            await db.warehouse_location_events.delete_one({'_id':pid})
            assert (await c.post(path+'/save',json=cmd)).status_code==409
            assert (await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']['total_quantity']==5
    run(scenario)


def test_atomic_failure_and_concurrent_credit(monkeypatch):
    import asyncio
    import operational_inventory_purchase_returns as service
    from fastapi import HTTPException
    async def scenario(db):
        purchase, batches, path, body = await seed(db)
        async with client(db,'owner') as c:
            cmd=await exit_command(c,path,body)
            url=path+'/save'
            before=await read(db,'owner')
            with monkeypatch.context() as mp:
                def stop(*a):
                    raise HTTPException(409,'synthetic_abort')
                mp.setattr(service,'changed_occupancy',stop)
                assert (await c.post(url,json=cmd)).status_code==409
            assert await read(db,'owner')==before
            assert await db.warehouse_location_events.count_documents({})==2
            res=await asyncio.gather(*(c.post(url,json=cmd) for _ in range(2)))
            assert sorted(r.status_code for r in res) in ([200,200],[200,429])
            event=next(r.json() for r in res if r.status_code==200)
            assert (await c.post(url,json=dict(cmd,quantity=2))).status_code==409
            payload=credit(purchase,event)
            res=await asyncio.gather(*(c.post(BASE+'/supplier-adjustments',json=payload) for _ in range(3)))
            assert all(r.status_code==200 for r in res),[r.text for r in res]
            assert len((await read(db,'owner'))['supplier_adjustments'])==1
            assert await db.warehouse_location_events.count_documents({})==3
            assert (await c.post(path+'/preview',json=dict(body,request_id='new-intent'))).status_code==409
    run(scenario)


def test_split_landed_cost_lots_require_exact_proof_and_preserve_shared_bin():
    from inventory_bin_occupancy import verified_bin_lots
    async def scenario(db):
        await setup(db)
        await started(db, supplier='0')
        purchase = await save_purchase(db,'owner','owner',{
            'request_id':'split-lot-purchase','expected_session_scope':SCOPE,
            'supplier_id':'supplier','supplier_invoice_number':'LAB-SPLIT',
            'invoice_date':NOW[:10],'receipt_tracking_version':1,
            'landed_costs':{'shipping':'0.05','discount':'0.01','payment_fee':'0.03'},
            'lines':[{'kind':'product','item_id':'product','quantity':5,'unit_price':'12.50',
                      'tax':'0','purchase_configuration':{'state':'ready','selections':[],
                      'inputs':[],'deferred_option_ids':[]}}]},clock=NOW)
        received = await save(db,OWNER,purchase['id'],await command(db,purchase,quantity=5))
        # Save responses intentionally omit history. Read it through the same
        # receiving-context projection as the UI, and identify the exact batch.
        assert 'receipt_history' not in received['invoice']
        snapshot = await context(db, OWNER, purchase['id'])
        batch, = (r for r in snapshot['invoice']['receipt_history'] if r['id'] == received['receipt_id'])
        lots = batch['lines']
        assert [(l['unit_cost'],l['returnable_quantity']) for l in lots]==[('12.52',2),('12.51',3)]
        assert lots[0]['proof_id']!=lots[1]['proof_id'] and lots[0]['line_id']==lots[1]['line_id']
        path=f"{BASE}/inventory-purchases/{purchase['id']}/receipts/{received['receipt_id']}/returns"
        body=dict(request_id='split-lot-return',expected_session_scope=SCOPE,line_id=lots[0]['line_id'],
                  quantity=1,location_id='shelf',reference='EXIT-SPLIT',return_date='2026-10-08')
        async with client(db,'owner') as c:
            assert (await c.post(path+'/preview',json=body)).status_code==409
            assert (await c.post(path+'/preview',json=dict(body,proof_id='a'*64))).status_code==409
            selected=dict(body,proof_id=lots[1]['proof_id'])
            cmd=await exit_command(c,path,selected)
            assert (await c.post(path+'/save',json=dict(cmd,proof_id=lots[0]['proof_id']))).status_code==409
            result=await c.post(path+'/save',json=cmd)
            assert result.status_code==200,result.text
            event=result.json()
            assert event['proof_id']==selected['proof_id'] and event['source_line_id']=='1'
            assert (await c.post(path+'/save',json=cmd)).json()==event
            loc=await db.warehouse_locations.find_one({'id':'shelf'})
            assert await verified_bin_lots(db,'owner',loc)
            ctx=await context(db,OWNER,purchase['id'])
            assert [r['returnable_quantity'] for r in ctx['invoice']['receipt_history'][0]['lines']]==[2,2]
            assert ctx['invoice']['lines'][0]['net_received_quantity']==4
            assert ctx['invoice']['outstanding']=='62.57'
            assert event['amounts']=={'net':'12.51','tax':'0.00','gross':'12.51'}
            payload=credit(purchase,event)
            ack=await c.post(BASE+'/supplier-adjustments',json=payload)
            assert ack.status_code==200,ack.text
            assert ack.json()['outstanding']=='50.06'
            assert (await c.post(BASE+'/supplier-adjustments',json=payload)).json()==ack.json()
            assert len((await read(db,'owner'))['supplier_adjustments'])==1
    run(scenario)
