"""Generation identity, completeness and variant-demand acceptance checks."""
from copy import deepcopy
from datetime import datetime,timezone

from fastapi import HTTPException
import pytest
import pytest_asyncio

from mezan_mcp import inventory_read as inventory
from mezan_mcp.ads_decision_read import period_for
from mezan_mcp.ads_decision_reports import inventory_availability
from mezan_mcp.ads_decision_sources import DecisionDatabase
from tests.test_mezan_mcp_inventory_snapshot import stock,native_row
from tests.test_mezan_mcp_finance_read import h,OWNER,records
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
