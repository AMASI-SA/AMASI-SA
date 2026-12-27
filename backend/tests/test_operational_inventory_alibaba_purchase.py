"""Synthetic AMS13384 purchase; isolated memory DB only, no provider calls."""
import asyncio
from decimal import Decimal
import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from operational_balance_inventory import preview_purchase, purchase_confirmation_digest, save_purchase, purchase_view, normalize_purchase_payload
from operational_balance_routes import InventoryPurchase
from operational_balance_service import create_movement
from operational_balance_store import OPERATION_CLAIMS, read, digest
from operational_inventory_purchase_receipts import compile_receipt, enrich_purchase, receipt_cost_lots, RECEIPTS
from operational_purchase_metadata import products
from test_operational_balance_integration import started, NOW, movement

OWNER = 'owner'
SCOPE = digest([OWNER, OWNER])
ITEM = 'mpv2_986327141'
OPTION = '367583747'
SIZE_IDS = ('1316404449','408148962','1782119139','1141185004')
VARIANT_IDS = ('348084506','1719957531','811763556','38774373')
URL = 'https://example.com/supplier/product/ams13384'


def command():
    return {'request_id':'synthetic-alibaba-ams13384','supplier_id':'supplier','supplier_invoice_number':'LAB-AMS13384',
        'expected_session_scope':SCOPE,'invoice_date':NOW[:10],'receipt_tracking_version':1,
        'landed_costs':{'shipping':'1.29','discount':'0.21','payment_fee':'0.45'},
        'lines':[{'kind':'product','item_id':ITEM,'quantity':q,'unit_price':cost,'tax':tax,'supplier_product_url':URL,
                  'purchase_configuration':{'state':'ready','selections':[{'option_id':OPTION,'value_id':oid}],
                                            'inputs':[],'deferred_option_ids':[]}}
                 for oid,q,cost,tax in zip(SIZE_IDS,(2,3,5,7),('2.11','3.22','4.33','5.44'),('0.01','0.02','0.03','0.04'))]}


async def setup():
    db = AsyncMongoMockClient()['isolated_alibaba_purchase']
    await db.users.insert_one({'id':OWNER,'role':'owner'})
    await db.mz2_financial_accounts.insert_one({'id':'bank','user_id':OWNER,'name':'Test bank',
        'account_type':'bank','currency':'SAR','status':'active'})
    await db.mezan_suppliers_v2.insert_one({'id':'supplier','user_id':OWNER,'name':'Test Alibaba supplier','status':'active'})
    await started(db,supplier='0')
    await db.mezan_products_v2.insert_one({'user_id':OWNER,'mezan_product_id':ITEM,'sku':'AMS13384',
        'salla_product_id':986327141,'name':'AMS13384 synthetic','status':'hidden','quantity':0,
        'product_type':'product','options':[{'id':OPTION,'name':'size','type':'select','required':True,
            'values':[{'id':oid,'name':label} for oid,label in zip(SIZE_IDS,('S','M','L','XL'))]}],
        'variants_count':4,'variants':[{'id':vid,'sku':'AMS13384','stock_quantity':0,
            'selections':[],'related_option_values':[int(oid)]} for oid,vid in zip(SIZE_IDS,VARIANT_IDS)]})
    await db.warehouse_locations_warehouses.insert_one({'user_id':OWNER,'id':'warehouse','name':'Stock',
        'status':'active','inventory_scope':'standalone'})
    await db.warehouse_locations.insert_one({'user_id':OWNER,'id':'shelf','warehouse_id':'warehouse','name':'Shelf 024',
        'code':'024','state':'empty','max_items':100,'occupancy':None})
    return db


def test_hidden_variants_landed_preview_replay_paid_in_transit():
    async def scenario():
        db=await setup()
        before=await read(db,OWNER); claims=await db[OPERATION_CLAIMS].count_documents({})
        original=await db.mezan_products_v2.find_one({'mezan_product_id':ITEM})
        assert await products(db,OWNER)==[]
        catalogue=(await products(db,OWNER,inventory_purchase=True))[0]
        assert catalogue['salla_hidden'] and not catalogue['configuration_issues'], catalogue
        assert [combo[0]['value_id'] for combo in catalogue['selection_combinations']]==list(SIZE_IDS)
        payload=InventoryPurchase.model_validate(command()).model_dump(exclude_none=True)
        p=await preview_purchase(db,OWNER,OWNER,payload,clock=NOW)
        assert await read(db,OWNER)==before and await db[OPERATION_CLAIMS].count_documents({})==claims
        assert p['merchandise_net']=='73.61' and p['net']=='75.14' and p['tax']=='0.10' and p['gross']=='75.24'
        assert [l['quantity'] for l in p['lines']]==[2,3,5,7]
        assert [l['unit_price'] for l in p['lines']]==['2.11','3.22','4.33','5.44']
        assert len({l['purchase_line_key'] for l in p['lines']})==4
        assert all(l['supplier_product_url']==URL for l in p['lines'])
        for key,exp in payload['landed_costs'].items():
            assert sum(Decimal(l['landed_cost_allocation'][key]) for l in p['lines'])==Decimal(exp)
        confirmation=purchase_confirmation_digest(p)
        saved=await save_purchase(db,OWNER,OWNER,payload,clock='2026-10-07T12:01:00+00:00',confirmation_digest=confirmation)
        assert purchase_confirmation_digest(saved)==confirmation
        assert saved==await save_purchase(db,OWNER,OWNER,payload,clock=NOW,confirmation_digest=confirmation)
        with pytest.raises(HTTPException) as err:
            await save_purchase(db,OWNER,OWNER,payload,clock=NOW,confirmation_digest='0'*64)
        assert err.value.detail['code']=='inventory_purchase_preview_changed'
        with pytest.raises(HTTPException) as err:
            await save_purchase(db,OWNER,OWNER,{**payload,'request_id':'duplicate-reference','supplier_invoice_number':'lab-ams13384'},clock=NOW)
        assert err.value.detail['code']=='inventory_invoice_duplicate'
        state=await read(db,OWNER)
        assert len(state['inventory_purchases'])==1 and not state['movements']
        async def current():
            state=await read(db,OWNER)
            return await enrich_purchase(db,OWNER,purchase_view(state,state['inventory_purchases'][0]))
        assert (await current())['receipt_status']=='not_received'
        payment={**movement(),'request_id':'synthetic-payment','amount':saved['gross'],'kind':'settlement',
            'expected_session_scope':SCOPE,'allocations':[{'obligation_id':saved['obligation_id'],'amount':saved['gross']}]}
        paid=await create_movement(db,OWNER,OWNER,payment,clock=NOW)
        assert paid==await create_movement(db,OWNER,OWNER,payment,clock=NOW)
        v=await current()
        assert v['outstanding']=='0.00' and v['receipt_status']=='not_received'
        assert len((await read(db,OWNER))['movements'])==1 and await db[RECEIPTS].count_documents({})==0
        request={'request_id':'synthetic-receipt','expected_session_scope':SCOPE,'receipt_date':NOW[:10],
            'lines':[{'line_id':l['line_id'],'location_id':'shelf','quantity':l['quantity']} for l in v['lines']]}
        result,_=await compile_receipt(db,OWNER,saved['id'],request)
        assert result['total_cost']==saved['net']
        assert sum(r['quantity'] for r in result['lines'])==17
        assert {r['inventory_identity']['salla_variant_id'] for r in result['lines']}==set(VARIANT_IDS)
        for line in v['lines']:
            assert sum(Decimal(r['total_cost']) for r in result['lines'] if r['invoice_line_id']==line['line_id'])==Decimal(line['net'])
        assert await db[RECEIPTS].count_documents({})==0
        assert (await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy'] is None
        assert await db.mezan_products_v2.find_one({'mezan_product_id':ITEM})==original
        assert await db.accounting_general_ledger_v2.count_documents({})==0
    asyncio.run(scenario())


@pytest.mark.parametrize('received,chunks',[(0,(1,2,1,1)),(0,(3,2)),(1,(2,2))])
def test_exact_lots_at_partial_receipt_boundaries(received,chunks):
    line={'quantity':5,'unit_price':'1.00','net':'5.03','landed_cost_allocation':{'shipping':'0.03'},
          'received_quantity':received}
    amount=Decimal('1.01')*received
    for q in chunks:
        lots=receipt_cost_lots(line,q)
        assert len(lots)<=2 and sum(n for n,c in lots)==q
        amount+=sum(Decimal(c)*n for n,c in lots)
        line['received_quantity']+=q
    assert line['received_quantity']==5 and amount==Decimal('5.03')


def test_invalid_preview_stale_confirmation_and_legacy_hash():
    async def scenario():
        db=await setup()
        before=await read(db,OWNER)
        body=command()
        for denied in [
            {**body,'expected_session_scope':'0'*64},
            {**body,'supplier_invoice_number':''},
            {**body,'receipt_tracking_version':None},
            {**body,'landed_costs':{'shipping':'0','discount':'9999','payment_fee':'0'}},
            {**body,'lines':[{**body['lines'][0],'supplier_product_url':'https://user:pass@example.com'}]},
            {**body,'lines':[{**body['lines'][0],'supplier_product_url':'https://example.com?access_token=secret'}]},
            {**body,'lines':[{**body['lines'][0],'purchase_configuration':{'state':'raw','selections':[],'inputs':[],'deferred_option_ids':[]}}]},
        ]:
            with pytest.raises(HTTPException):
                await preview_purchase(db,OWNER,OWNER,denied,clock=NOW)
            assert await read(db,OWNER)==before
        result=await preview_purchase(db,OWNER,OWNER,body,clock=NOW)
        await db.mezan_suppliers_v2.update_one({'id':'supplier'},{'$set':{'name':'Changed'}})
        with pytest.raises(HTTPException) as err:
            await save_purchase(db,OWNER,OWNER,body,clock=NOW,confirmation_digest=purchase_confirmation_digest(result))
        assert err.value.detail['code']=='inventory_purchase_preview_changed'
        assert await read(db,OWNER)==before
    asyncio.run(scenario())
    payload={'request_id':'legacy-invoice','supplier_id':'supplier','invoice_number':'LAB-LEGACY','note':'',
             'invoice_date':NOW[:10],'expected_session_scope':SCOPE,
             'lines':[{'kind':'product','item_id':'visible','quantity':1,'unit_price':'1.00','tax':'0'}]}
    assert normalize_purchase_payload(InventoryPurchase.model_validate(payload).model_dump(exclude_none=True))==payload


def test_entry_only_options_skip_report_and_respect_move_scope(monkeypatch):
    from fastapi import FastAPI, Header
    import httpx
    import operational_balance_routes as routes
    async def scenario():
        db=await setup()
        await db.users.insert_one({'id':'viewer','role':'employee','created_by':OWNER,
                                   'operational_balance_permissions':['view']})
        def no_report(*args,**kwargs):
            raise AssertionError('entry-only list cannot build full report')
        monkeypatch.setattr(routes,'report',no_report)
        app=FastAPI()
        async def principal(x_user: str=Header(default=OWNER)):
            return {'id':x_user}
        app.include_router(routes.make_operational_balance_router(db,principal))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://isolated') as c:
            for kind,identity in [('supplier','supplier'),('bank','bank')]:
                path=f'/operational-balances/entities/{kind}?entry_only=true'
                response=await c.get(path)
                assert response.status_code==200,response.text
                assert [row['id'] for row in response.json()['items']]==[identity]
            assert (await c.get('/operational-balances/entities/supplier?entry_only=true',headers={'x-user':'viewer'})).status_code==403
    asyncio.run(scenario())
