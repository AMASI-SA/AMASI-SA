"""Disposable loopback replica-set tests; no storefront, payment, or accounting calls."""
import pytest
from fastapi import HTTPException
from copy import deepcopy

from test_operational_balance_integration import run, started, NOW
from test_operational_balance_standalone_inventory import setup, command, OWNER
from standalone_inventory_entry import save, preview, context
from operational_opening_inventory import RECEIPTS
from operational_inventory_projection import projection
from operational_balance_inventory import save_purchase
from operational_balance_store import digest
from operational_inventory_purchase_receipts import (context as purchase_context,
    preview as receipt_preview, save as receipt_save)
from inventory_bin_occupancy import occupancy_summary


async def second_product(db):
    await db.mezan_products_v2.insert_one({'user_id':'owner','mezan_product_id':'second',
        'name':'Second independent item','sku':'SKU2','options':[],'variants':[],'variants_count':0})


def test_two_manual_products_one_bin_independent_costs_replay_capacity():
    async def scenario(db):
        await setup(db)
        await second_product(db)
        a=await command(db,quantity=4)
        one=await save(db,OWNER,a)
        before=(await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']['items'][0]
        body={'request_id':'mixed-second-product','lines':[{'kind':'product','item_id':'second','location_id':'shelf',
              'quantity':5,'unit_cost':'7.30','purchase_configuration':{'state':'ready','selections':[],'inputs':[]}}]}
        p=await preview(db,OWNER,body)
        b={**body,'preview_hash':p['preview_hash']}
        two=await save(db,OWNER,b)
        assert await save(db,OWNER,b)==two
        assert await save(db,OWNER,a)==one
        loc=await db.warehouse_locations.find_one({'id':'shelf'})
        assert loc['occupancy']['items'][0]==before
        assert loc['occupancy']['total_quantity']==9
        assert [item['product_id'] for item in loc['occupancy']['items']]==['product','second']
        distinct={item['receipt_id'] for item in loc['occupancy']['items']}
        assert len(distinct)==await db[RECEIPTS].count_documents({})==2
        location=(await context(db,OWNER))['locations'][0]
        assert location['occupancy_known'] and location['total_quantity']==9
        assert location['distinct_product_count']==2 and location['remaining_capacity']==11
        stock=await projection(db,'owner')
        assert {r['product_id']:(r['physical'],r['operational_unit_cost'],r['available']) for r in stock['items']}=={
            'product':(4,'12.50',0),'second':(5,'7.30',0)}
        with pytest.raises(HTTPException):
            await preview(db,OWNER,{**body,'request_id':'mixed-overflow','lines':[{**body['lines'][0],'quantity':12}]})
        assert (await db.warehouse_locations.find_one({'id':'shelf'}))==loc
        assert await db.mezan_inventory_reservations_v2.count_documents({})==0
        assert await db.mz2_inventory_cost_states.count_documents({})==0
        assert await db.accounting_general_ledger_v2.count_documents({})==0
    run(scenario)


def test_two_linked_invoice_products_in_one_existing_bin_and_replay():
    async def scenario(db):
        await setup(db); await started(db,supplier='0'); await second_product(db)
        await save(db,OWNER,await command(db,quantity=2))
        old=(await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']['items'][0]
        cfg={'state':'ready','selections':[],'inputs':[]}
        invoice=await save_purchase(db,'owner','owner',{'request_id':'mixed-bin-invoice','invoice_number':'MIX-0001',
            'supplier_id':'supplier','expected_session_scope':digest(['owner','owner']),
            'invoice_date':NOW[:10],'receipt_tracking_version':1,
            'lines':[{'kind':'product','item_id':item,'quantity':q,'unit_price':price,'tax':'0',
                      'purchase_configuration':cfg} for item,q,price in [('product',3,'4.50'),('second',4,'6.25')]]},clock=NOW)
        view=(await purchase_context(db,OWNER,invoice['id']))['invoice']
        request={'request_id':'mixed-receiving','expected_session_scope':digest(['owner','owner']),
                 'receipt_date':NOW[:10],'lines':[{'line_id':line['line_id'],'location_id':'shelf','quantity':line['quantity']}
                                                  for line in view['lines']]}
        p=await receipt_preview(db,OWNER,invoice['id'],request)
        approved=await receipt_save(db,OWNER,invoice['id'],{**request,'preview_hash':p['preview_hash']})
        assert await receipt_save(db,OWNER,invoice['id'],{**request,'preview_hash':p['preview_hash']})==approved
        loc=(await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']
        assert loc['items'][0]==old and loc['total_quantity']==9 and len(loc['items'])==3
        assert len({r['receipt_id'] for r in loc['items']})==3
        assert (await purchase_context(db,OWNER,invoice['id']))['invoice']['receipt_status']=='received'
        assert await db.accounting_general_ledger_v2.count_documents({})==0
        stock=await projection(db,'owner')
        assert sorted((r['product_id'],r['physical'],r['operational_unit_cost']) for r in stock['items'])==[
            ('product',2,'12.50'),('product',3,'4.50'),('second',4,'6.25')]
    run(scenario)


def test_unproven_lot_does_not_allow_append_and_unknown_not_empty():
    async def scenario(db):
        await setup(db); await second_product(db)
        await save(db,OWNER,await command(db,quantity=2))
        loc=await db.warehouse_locations.find_one({'id':'shelf'})
        # Deliberately remove source proof from this disposable test database only.
        await db[RECEIPTS].delete_one({'id':loc['occupancy']['items'][0]['receipt_id']})
        req={'request_id':'unknown-mixed-append','lines':[{'kind':'product','item_id':'second','quantity':1,
            'unit_cost':'2','location_id':'shelf','purchase_configuration':{'state':'ready','selections':[],'inputs':[]}}]}
        with pytest.raises(HTTPException) as err:
            await preview(db,OWNER,req)
        assert err.value.detail['code']=='standalone_inventory_occupancy_invalid'
        assert await db.warehouse_locations.find_one({'id':'shelf'})==loc
    run(scenario)

    assert occupancy_summary({'state':'occupied','occupancy':None})['occupancy_known'] is False
    assert occupancy_summary({'state':'empty','occupancy':None})['distinct_product_count']==0


def test_existing_native_proven_stock_in_same_bin_preserved_without_revaluation():
    from product_inventory_rules import build_inventory_configuration_key
    from purchase_receiving_service import identity_key, COST_POLICY
    async def scenario(db):
        await setup(db); await second_product(db)
        configuration=build_inventory_configuration_key(sku='SKU1',preparation_state='ready_complete',specifications={})
        identity={'item_type':'product','product_id':'product','mezan_product_id':'product','variant_id':None,
            'salla_variant_id':None,'sku':'SKU1','configuration_key':configuration}
        item={**identity,'receipt_id':'native-lot','lot_id':'native-lot','source_type':'purchase_invoice',
            'source_id':'native-invoice','source_line_id':'line-1','quantity':3,'preparation_state':'ready_complete',
            'specifications':{},'condition':'good','cost_policy_version':COST_POLICY}
        await db[RECEIPTS].insert_one({'_id':'native-lot','id':'native-lot','user_id':'owner',**item,
            'schema_version':'g47-v1','status':'posted','location_id':'shelf','warehouse_id':'warehouse'})
        await db.warehouse_locations.update_one({'id':'shelf'},{'$set':{
            'occupancy':{'items':[item],'total_quantity':3},'state':'occupied'}})
        await db.mz2_inventory_cost_states.insert_one({'_id':identity_key('owner',identity),'user_id':'owner',
            'inventory_identity':identity,'authoritative':True,'cost_policy_version':COST_POLICY,'average_cost':'4.500000'})
        await db.mezan_inventory_reservations_v2.insert_one({'id':'hold','user_id':'owner','status':'active',
            'order_number':'TEST','allocations':[{'location_id':'shelf','receipt_id':'native-lot','quantity':1}]})
        old_costs=await db.mz2_inventory_cost_states.find({}).to_list(10)
        old_holds=await db.mezan_inventory_reservations_v2.find({}).to_list(10)
        req={'request_id':'mixed-with-native','lines':[{'kind':'product','item_id':'second','quantity':2,
            'unit_cost':'7.00','location_id':'shelf','purchase_configuration':{'state':'ready','selections':[],'inputs':[]}}]}
        p=await preview(db,OWNER,req)
        approved=await save(db,OWNER,{**req,'preview_hash':p['preview_hash']})
        assert await save(db,OWNER,{**req,'preview_hash':p['preview_hash']})==approved
        occupancy=(await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']
        assert occupancy['items'][0]==item and occupancy['total_quantity']==5
        assert len(occupancy['items'])==2
        assert await db.mz2_inventory_cost_states.find({}).to_list(10)==old_costs
        assert await db.mezan_inventory_reservations_v2.find({}).to_list(10)==old_holds
        assert await db.accounting_general_ledger_v2.count_documents({})==0
        assert (await context(db,OWNER))['locations'][0]['distinct_product_count']==2
    run(scenario)


def test_salla_two_distinct_openings_41_and_45_same_bin_keep_available_costs_and_hold():
    """Mirrors the successful production shape with synthetic IDs and data."""
    from salla_stock_opening import cached_counts, capture_openings
    async def scenario(db):
        await setup(db)
        await db.warehouse_locations.update_one({'id':'shelf'},{'$set':{'max_items':100,'display_code':'211'}})
        cases=[('synthetic-AMS10012','1000012',41,'6.00'),('synthetic-AMS10015','1000015',45,'7.00')]
        before_hold=None
        for index,(pid,sid,quantity,cost) in enumerate(cases):
            product={'user_id':'owner','mezan_product_id':pid,'salla_product_id':sid,'sku':pid,
                'name':pid,'product_type':'product','status':'active','quantity':quantity,
                'source_revision':'test-'+sid,'last_synced_at':NOW,'options':[],'variants':[],
                'options_count':0,'variants_count':0,'cost_price_from_salla':cost}
            await db.mezan_products_v2.insert_one(product)
            await capture_openings(db.mezan_products_v2,product,None)
            stored=await db.mezan_products_v2.find_one({'mezan_product_id':pid})
            count,=cached_counts(stored)
            req={'request_id':count['opening'],'lines':[{'kind':'product','item_id':pid,'quantity':quantity,
                'unit_cost':cost,'location_id':'shelf','purchase_configuration':{'state':'ready','selections':[],
                    'inputs':[],'deferred_option_ids':[]}}]}
            p=await preview(db,OWNER,req)
            saved=await save(db,OWNER,{**req,'preview_hash':p['preview_hash']})
            assert await save(db,OWNER,{**req,'preview_hash':p['preview_hash']})==saved
            if index==0:
                item=(await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy']['items'][0]
                rid=item['receipt_id']
                before=(await projection(db,'owner'))['items'][0]
                assert before['available']==41 and before['operational_unit_cost']=='6.00'
                await db.mezan_inventory_reservations_v2.insert_one({'id':'synthetic-hold','user_id':'owner','status':'active',
                    'order_number':'TEST-HOLD','allocations':[{'location_id':'shelf','inventory_row_key':'receipt:'+rid,
                        'receipt_id':rid,'quantity':3}]})
                before_hold=await db.mezan_inventory_reservations_v2.find_one({'id':'synthetic-hold'})
        assert await db.mezan_inventory_reservations_v2.find_one({'id':'synthetic-hold'})==before_hold
        location=(await context(db,OWNER))['locations'][0]
        assert location['total_quantity']==86 and location['distinct_product_count']==2
        physical=await db.warehouse_locations.find_one({'id':'shelf'})
        assert physical['occupancy']['items'][0]==item
        stock=await projection(db,'owner')
        assert {row['product_id']:(row['physical'],row['reserved'],row['available'],row['operational_unit_cost'])
                for row in stock['items']}=={'synthetic-AMS10012':(41,3,38,'6.00'),'synthetic-AMS10015':(45,0,45,'7.00')}
        assert await db.mz2_inventory_cost_states.count_documents({})==0
        assert await db.accounting_general_ledger_v2.count_documents({})==0
    run(scenario)
