"""Generation identity, completeness and variant-demand acceptance checks."""
from copy import deepcopy
from datetime import datetime,timezone

from bson.int64 import Int64
from bson.decimal128 import Decimal128
from fastapi import HTTPException
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import monitoring
import pytest
import pytest_asyncio

from mezan_mcp import inventory_read as inventory
from mezan_mcp.ads_decision_read import period_for
from mezan_mcp.ads_decision_reports import inventory_availability
from mezan_mcp.ads_decision_sources import DecisionDatabase, catalogue
from tests.test_mezan_mcp_inventory_snapshot import stock,native_row
from tests.test_mezan_mcp_finance_read import h,OWNER,records,payload
from tests.test_google_ads_management import mongo_uri


PRODUCT={'salla_product_id':'salla-product','mezan_product_id':'native-product','sku':'AMS11509',
    'variants':[{'id':'small','sku':'AMS11509-S'},{'id':'large','sku':'AMS11509-L'}]}


@pytest_asyncio.fixture
async def observed(stock):
    stock.stock_source['items']=[{**native_row(i),'product_id':'native-product',
        'variant_id':'small' if i%2==0 else 'large'} for i in range(60)]
    assert await inventory.build_once(stock.db)=='updated'
    return stock


async def report(h, *, products=None,facts=None,arguments=None):
    period=period_for({'from_date':'2026-12-01','to_date':'2026-12-02'},
        datetime(2026,12,3,tzinfo=timezone.utc))
    return await inventory_availability(h.db,DecisionDatabase(h.db,OWNER),OWNER,h.identity,
        arguments or {},period,products or [deepcopy(PRODUCT)],facts or [])


async def generation(h):
    return (await inventory.read_ready(h.db,h.identity,{'section':'status'}))['snapshot_generation']


@pytest.mark.asyncio
async def test_physical_and_variant_rates_are_exact_and_source_read_only(observed):
    before=await records(observed.db)
    facts=[{'confirmed':True,'products':[
        {'product_id':'salla-product','variant_id':'small','quantity':2},
        {'product_id':'native-product','variant_id':'small','quantity':1},
        {'product_id':'salla-product','variant_id':'large','quantity':4},
        {'product_id':'unselected-basket-product','variant_id':'small','quantity':100}]}]
    result=await report(observed,facts=facts)
    variants={row['variant_id']:row for row in result['items']}
    assert set(variants)=={'small','large'}
    assert all(row['physical']==300 and row['reserved']==60 and row['available']==240 for row in variants.values())
    assert variants['small']['average_daily_confirmed_units']==1.5
    assert variants['small']['days_until_stockout']==160
    assert variants['large']['average_daily_confirmed_units']==2
    assert variants['large']['days_until_stockout']==120
    assert variants['small']['sku']=='AMS11509-S'
    assert result['complete'] is True
    assert await records(observed.db)==before
    selected=await report(observed,facts=facts,arguments={'variant_id':'small'})
    assert len(selected['items'])==1 and selected['items'][0]['average_daily_confirmed_units']==1.5


@pytest.mark.asyncio
@pytest.mark.parametrize('problem',['duplicate','wrong_id','wrong_index','duplicate_row'])
async def test_page_identity_and_duplicate_stock_never_change_availability(observed,problem):
    gen=await generation(observed)
    page=await observed.db[inventory.PAGES].find_one({'_id':inventory.page_key(OWNER,gen,0)})
    if problem=='duplicate':
        await observed.db[inventory.PAGES].insert_one({**page,'_id':'d'*64})
    elif problem=='wrong_id':
        await observed.db[inventory.PAGES].delete_one({'_id':page['_id']})
        await observed.db[inventory.PAGES].insert_one({**page,'_id':'d'*64})
    elif problem=='wrong_index':
        await observed.db[inventory.PAGES].update_one({'_id':page['_id']},{'$set':{'index':1}})
    else:
        second=await observed.db[inventory.PAGES].find_one({'_id':inventory.page_key(OWNER,gen,1)})
        second['rows'][0]=deepcopy(page['rows'][0])
        await observed.db[inventory.PAGES].update_one({'_id':second['_id']},{'$set':{
            'rows':second['rows'],'content_sha256':inventory.checksum(second['rows'])}})
    with pytest.raises(HTTPException) as error:
        await report(observed)
    assert error.value.detail['code']=='finance_mcp_decision_inventory_snapshot_invalid'


@pytest.mark.asyncio
async def test_missing_relevant_page_is_not_a_partial_stock_total(observed):
    gen=await generation(observed)
    await observed.db[inventory.PAGES].delete_one({'_id':inventory.page_key(OWNER,gen,0)})
    with pytest.raises(HTTPException) as error:
        await report(observed)
    assert error.value.detail['code']=='finance_mcp_decision_inventory_snapshot_incomplete'


@pytest.mark.asyncio
async def test_disappeared_variant_cannot_receive_all_product_sales(observed):
    product={**deepcopy(PRODUCT),'variants':[{'id':'large','sku':'AMS11509-L'}]}
    facts=[{'confirmed':True,'products':[{'product_id':'salla-product','variant_id':'large','quantity':4}]}]
    result=await report(observed,products=[product],facts=facts)
    unknown=next(row for row in result['items'] if row['variant_id'] is None)
    assert unknown['average_daily_confirmed_units'] is None
    assert unknown['days_until_stockout'] is None
    assert unknown['complete'] is False
    assert 'inventory_variant_catalog_identity_missing' in unknown['missing_data']


@pytest.mark.asyncio
async def test_missing_confirmed_quantity_never_becomes_zero_sales(observed):
    facts=[{'confirmed':True,'products':[{'product_id':'salla-product','variant_id':'small','quantity':None}]}]
    result=await report(observed,facts=facts)
    small=next(row for row in result['items'] if row['variant_id']=='small')
    assert small['average_daily_confirmed_units'] is None
    assert small['days_until_stockout'] is None
    assert small['slow_moving'] is None
    assert 'confirmed_sales_quantity_missing' in small['missing_data']


@pytest.mark.asyncio
async def test_source_warning_preserves_subtotals_but_withholds_complete_stock(observed):
    await observed.db[inventory.COLLECTION].update_one({'_id':OWNER},{'$set':{'ready.warning_count':1}})
    result=await report(observed)
    assert result['complete'] is False
    assert all(row['available'] is None and row['known_observed_quantities']['available']==240 for row in result['items'])


@pytest.mark.asyncio
async def test_generation_change_after_page_read_is_rejected(observed,monkeypatch):
    original=inventory.read_ready
    changed=False
    async def replace_generation(db,principal,arguments):
        nonlocal changed
        result=await original(db,principal,arguments)
        if not changed:
            changed=True
            await db[inventory.COLLECTION].update_one({'_id':OWNER},{'$set':{'ready.generation':'f'*32}})
        return result
    monkeypatch.setattr(inventory,'read_ready',replace_generation)
    with pytest.raises(HTTPException) as error:
        await report(observed)
    assert error.value.detail['code']=='finance_mcp_inventory_generation_changed'


@pytest.mark.asyncio
async def test_selected_inventory_contents_share_the_source_byte_budget(observed,monkeypatch):
    import mezan_mcp.ads_decision_sources as sources
    monkeypatch.setattr(sources,'MAX_BYTES',1000)
    with pytest.raises(HTTPException) as error:
        await report(observed)
    assert error.value.detail['code']=='finance_mcp_decision_source_capacity'


async def public_inventory(h, **arguments):
    """Use the original authenticated app and the real public decision path."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url='https://test') as web:
        response = await web.post('/api/ai/mcp', headers={'Authorization':'Bearer synthetic'},
            json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{
                'name':'mezan_inventory_availability','arguments':{
                    'from_date':'2026-12-01','to_date':'2026-12-02',**arguments}}})
    assert response.status_code == 200
    return response.json()


def selected_product(variant_id='101', **changes):
    return {'user_id':OWNER,'salla_product_id':'salla-product','mezan_product_id':'native-product',
        'sku':'AMS-VARIANT-TEST','variants':[{'id':variant_id,'sku':None},{'id':'202','sku':'OTHER'}],**changes}


@pytest.mark.asyncio
@pytest.mark.parametrize('stored_kind', ['string','integer','bson_int64'])
@pytest.mark.parametrize('physical', ['absent','other_variant','aggregate','selected','explicit_zero'])
async def test_public_known_variant_keeps_exact_stock_or_unknown(stock, stored_kind, physical):
    stored_id = {'string':'101','integer':101,'bson_int64':Int64(101)}[stored_kind]
    await stock.db.mezan_products_v2.insert_one(selected_product(stored_id))
    rows = []
    if physical != 'absent':
        rows = [{**native_row(0),'product_id':'native-product',
                 'variant_id':None if physical == 'aggregate' else '202' if physical == 'other_variant' else '101'}]
        if physical == 'explicit_zero':
            rows[0].update(physical=0,reserved=0,held=0,available=0,inventory_value='0.00')
    stock.stock_source['items'] = rows
    assert await inventory.build_once(stock.db) == 'updated'
    before = await records(stock.db)
    result = payload(await public_inventory(stock, sku='AMS-VARIANT-TEST',
        product_id='salla-product',variant_id='101'))
    assert await records(stock.db) == before
    assert result['unknown_is_zero'] is False and result['read_only'] is True
    assert len(result['items']) == 1
    row = result['items'][0]
    assert (row['product_id'],row['variant_id'],row['sku']) == ('salla-product','101','AMS-VARIANT-TEST')
    if physical in {'selected','explicit_zero'}:
        expected = {'physical':10,'reserved':2,'held':0,'available':8} if physical == 'selected' else dict.fromkeys(('physical','reserved','held','available'),0)
        assert {key:row[key] for key in expected} == expected
        assert row['physical_inventory_complete'] is True and row['complete'] is True
    else:
        assert all(row[key] is None for key in ('physical','reserved','held','available','days_until_stockout'))
        assert all(value is None for value in row['known_observed_quantities'].values())
        assert row['physical_inventory_complete'] is False and row['complete'] is False
        assert 'physical_inventory_coverage_unproven' in row['missing_data']


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch', ['owner','product','sku','variant'])
async def test_public_variant_lookup_retains_every_catalogue_fence(stock, mismatch):
    changes = {'owner':{'user_id':'foreign-owner'},'product':{'salla_product_id':'other-product'},
               'sku':{'sku':'OTHER-SKU'},'variant':{'variants':[{'id':202,'sku':None}]}}[mismatch]
    await stock.db.mezan_products_v2.insert_one(selected_product(101,**changes))
    stock.stock_source['items'] = [{**native_row(0),'product_id':'native-product','variant_id':'101'}]
    assert await inventory.build_once(stock.db) == 'updated'
    before = await records(stock.db)
    result = payload(await public_inventory(stock, product_id='salla-product',sku='AMS-VARIANT-TEST',variant_id='101'))
    assert result['items'] == [] and result['complete'] is False
    assert await records(stock.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('duplicates', [[{'id':101},{'id':'101'}],[{'id':'101'},{'id':'101'}]])
async def test_public_duplicate_variant_identity_remains_ambiguous(stock, duplicates):
    await stock.db.mezan_products_v2.insert_one(selected_product(variants=duplicates))
    stock.stock_source['items'] = []
    assert await inventory.build_once(stock.db) == 'updated'
    before = await records(stock.db)
    response = await public_inventory(stock, product_id='salla-product',sku='AMS-VARIANT-TEST',variant_id='101')
    assert response['result']['isError'] is True
    assert response['result']['structuredContent']['error'] == 'finance_mcp_decision_inventory_variant_catalog_identity_ambiguous'
    assert await records(stock.db) == before


class CatalogueReadAudit(monitoring.CommandListener):
    def __init__(self):
        self.finds = []

    def started(self, event):
        if event.command_name == 'find' and event.command.get('find') == 'mezan_products_v2':
            self.finds.append(deepcopy(event.command))

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize(('requested','stored','candidates','matches'), [
    ('101',101,['101',101],True),
    ('101','101',['101',101],True),
    ('0',0,['0',0],True),
    ('0','0',['0',0],True),
    ('00101',101,['00101'],False),
    ('00101','00101',['00101'],True),
    ('leaf-a','leaf-a',['leaf-a'],True),
    ('9223372036854775807',Int64(9223372036854775807),['9223372036854775807',9223372036854775807],True),
    ('-9223372036854775808',Int64(-9223372036854775808),['-9223372036854775808',-9223372036854775808],True),
    ('9223372036854775808','9223372036854775808',['9223372036854775808'],True),
    ('+101',101,['+101'],False),
    ('-0',0,['-0'],False),
    ('101',101.0,['101',101],False),
    ('101',Decimal128('101'),['101',101],False),
    ('1',True,['1',1],False),
    ('101',[101],['101',101],False),
])
async def test_native_catalogue_variant_types_keep_bounded_conjunctive_query(h, mongo_uri, requested, stored, candidates, matches):
    await h.db.mezan_products_v2.insert_many([
        selected_product(stored),selected_product(stored,user_id='foreign-owner'),
        selected_product(stored,salla_product_id='other-product',mezan_product_id='other-native'),
        selected_product(stored,sku='OTHER-SKU')])
    before = await records(h.db)
    audit = CatalogueReadAudit()
    client = AsyncIOMotorClient(mongo_uri,serverSelectionTimeoutMS=1000,event_listeners=[audit])
    try:
        db = DecisionDatabase(client[h.db.name],OWNER)
        rows = await catalogue(db,OWNER,{'product_id':'salla-product','sku':'AMS-VARIANT-TEST',
            'variant_id':requested,'limit':1})
    finally:
        client.close()
    assert len(rows) == int(matches)
    if rows:
        assert rows[0]['salla_product_id'] == 'salla-product' and rows[0]['mezan_product_id'] == 'native-product'
    assert len(audit.finds) == 1
    command = audit.finds[0]
    assert command['filter'] == {'user_id':OWNER,'$and':[
        {'$or':[{'sku':'AMS-VARIANT-TEST'},{'variants.sku':'AMS-VARIANT-TEST'}]},
        {'$or':[{key:'salla-product'} for key in ('id','salla_product_id','mezan_product_id')]},
        {'variants':{'$elemMatch':{'id':{'$in':candidates,'$type':['string','int','long'],
            '$not':{'$type':'array'}}}}}]}
    assert command['limit'] == 2 and command.get('skip',0) == 0
    assert command['sort'] == {'salla_product_id':1}
    assert command['projection'] == {'_id':0,**dict.fromkeys(('salla_product_id','mezan_product_id','id','sku','name','price','sale_price',
        'variants.id','variants.sku','unlimited_quantity','lead_time_days','supplier_lead_time_days','last_synced_at','source_updated_at'),1)}
    assert await records(h.db) == before
