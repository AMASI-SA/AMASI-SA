"""Actual isolated Mongo evidence for the existing physical stock projection."""
from copy import deepcopy
import pytest
from test_operational_balance_inventory import seed
from test_operational_balance_integration import run
from test_operational_balance_app_permissions import client,grant,WRITE,READ
from operational_inventory_projection import projection,SOURCES

async def setup(db):
 await seed(db);await grant(db,[WRITE,READ])
 await db.warehouse_locations_warehouses.insert_one({'id':'wh','user_id':'owner','name':'Test warehouse'})
 await db.warehouse_locations.insert_one({'id':'loc','user_id':'owner','warehouse_id':'wh','code':'W-1','purpose':'permanent_storage','state':'occupied','occupancy':{'total_quantity':110,'items':[
  {'product_id':'product','item_type':'product','quantity':10,'receipt_id':'raw','preparation_state':'requires_preparation','specifications':{'اللون':'ذهبي'}},
  {'product_id':'product','item_type':'product','quantity':100,'receipt_id':'ready','preparation_state':'ready_complete','specifications':{'اللون':'فضي','الاسم':'عبير'}}]}})
 await db.mezan_inventory_reservations_v2.insert_one({'id':'hold','user_id':'owner','order_number':'synthetic-only','status':'active','allocations':[{'inventory_row_key':'receipt:raw','location_id':'loc','quantity':1}]})
 await db.mz2_inventory_cost_states.insert_one({'user_id':'owner','inventory_identity':{'item_type':'product','product_id':'product','variant_id':None},'authoritative':True,'cost_policy_version':'moving-weighted-average-v1','average_cost':'12.50'})

 # Fixtures now include actual receipt evidence; purchase-report rows alone
 # must never imply physical availability.
 from product_inventory_rules import build_inventory_configuration_key
 loc=await db.warehouse_locations.find_one({'id':'loc'})
 for index,item in enumerate(loc['occupancy']['items']):
  key=build_inventory_configuration_key(sku='product',preparation_state=item['preparation_state'],specifications=item['specifications'])
  await db.warehouse_locations.update_one({'id':'loc'},{'$set':{f'occupancy.items.{index}.configuration_key':key}})
  await db.mezan_inventory_receipts_v2.insert_one({**item,'id':item['receipt_id'],'configuration_key':key,'user_id':'owner','location_id':'loc','warehouse_id':'wh','source_type':'purchase_invoice','source_id':'invoice','source_line_id':str(index),'status':'posted'})

async def snapshot(db):return {name:await db[name].find({}).to_list(1000) for name in SOURCES}

def test_physical_authority_raw_customized_cost_reservations_and_zero_writes():
 async def scenario(db):
  await setup(db);before=await snapshot(db)
  async with client(db, 'owner') as c:
   r=await c.get('/api/operational-balances/inventory');assert r.status_code==200,r.text
   result=r.json();assert result['source']=='warehouse_locations' and result['read_only'] and result['schema_version']==1
   raw,ready=result['items'];assert (raw['physical'],raw['reserved'],raw['available'])==(10,1,9)
   assert ready['physical']==100 and ready['available']==100 and ready['specifications']['الاسم']=='عبير'
   assert raw['unit_cost']=='12.50' and raw['inventory_value']=='125.00'
   assert sum(l['physical'] for l in result['items'])==110
  assert await snapshot(db)==before
 run(scenario)

@pytest.mark.parametrize('condition',['quarantine','pending_inspection','damaged','not_sellable'])
def test_held_stock_never_available(condition):
 async def scenario(db):
  await setup(db)
  await db.warehouse_locations.update_one({'id':'loc'},{'$set':{'occupancy.items.0.condition':condition}})
  row=(await projection(db,'owner'))['items'][0]
  assert row['physical']==10 and row['held']==9 and row['reserved']==1 and row['available']==0
 run(scenario)

@pytest.mark.parametrize('problem',['duplicate','excess','missing','location'])
def test_ambiguous_reservation_fail_closed(problem):
 async def scenario(db):
  await setup(db)
  if problem=='duplicate':await db.mezan_inventory_reservations_v2.insert_one({'id':'hold','user_id':'owner','status':'active','allocations':[{'inventory_row_key':'receipt:raw','quantity':1}]})
  if problem=='excess':await db.mezan_inventory_reservations_v2.update_one({}, {'$set':{'allocations.0.quantity':11}})
  if problem=='missing':await db.mezan_inventory_reservations_v2.update_one({}, {'$set':{'allocations.0.inventory_row_key':'unknown'}})
  if problem=='location':await db.mezan_inventory_reservations_v2.update_one({}, {'$set':{'allocations.0.location_id':'other'}})
  row=(await projection(db,'owner'))['items'][0]
  assert row['available'] is None and row['reserved'] is None and row['availability_issues']
 run(scenario)

def test_component_without_sku_exact_unit_reservations_no_service_or_legacy_fallback():
 async def scenario(db):
  await setup(db)
  await db.mezan_cost_resources_v2.update_one({'id':'component'},{'$set':{'track_inventory':True}})
  await db.warehouse_locations.update_one({'id':'loc'},{'$push':{'occupancy.items':{'item_type':'stock_component','resource_id':'component','receipt_id':'component-lot','quantity':4,'configuration_key':'component-config'}}})
  await db.mezan_inventory_receipts_v2.insert_one({'id':'component-lot','user_id':'owner','location_id':'loc','warehouse_id':'wh','source_type':'purchase_invoice','source_id':'invoice','source_line_id':'component','status':'posted','item_type':'stock_component','resource_id':'component','quantity':4,'configuration_key':'component-config'})
  for index in range(2):
   await db.mezan_component_consumption_units_v1.insert_one({'_id':'unit-'+str(index),'user_id':'owner','state':'reserved','order_line_id':'same-line','allocations':[{'id':'allocation-'+str(index),'location_id':'loc','lot_id':'component-lot','resource_id':'component','quantity':'1'}]})
  await db.products.insert_one({'id':'legacy-product','user_id':'owner','name':'Legacy must not appear'})
  await db.warehouse_locations.update_one({'id':'loc'},{'$push':{'occupancy.items':{'product_id':'legacy-product','receipt_id':'legacy','quantity':999}}})
  result=await projection(db,'owner');component=next(r for r in result['items'] if r['kind']=='component')
  assert component['sku'] is None and component['physical']==4 and component['reserved']==2 and component['available']==2
  assert component['unit_cost'] is None and component['inventory_value'] is None
  assert len(result['items'])==3 and result['warnings']
 run(scenario)

@pytest.mark.parametrize('permissions,status',[([],403),([WRITE],403),([READ],403),([READ,WRITE],403)])
def test_reports_permission(permissions,status):
 async def scenario(db):
  await setup(db);await grant(db,permissions)
  async with client(db) as c:
   r=await c.get('/api/operational-balances/inventory');assert r.status_code==status,r.text
 run(scenario)

def test_unknown_cost_and_other_owner_do_not_leak():
 async def scenario(db):
  await setup(db);await db.mz2_inventory_cost_states.delete_many({})
  await db.mz2_inventory_cost_states.insert_one({'user_id':'other','inventory_identity':{'item_type':'product','product_id':'product'},'authoritative':True,'cost_policy_version':'moving-weighted-average-v1','average_cost':'999'})
  result=await projection(db,'owner');assert all(r['unit_cost'] is None and r['inventory_value'] is None for r in result['items'])
  assert (await projection(db,'other'))['items']==[]
 run(scenario)


@pytest.mark.parametrize("extra_rows", [0, 1000])
def test_mcp_inventory_reads_real_snapshot_without_financial_state_or_source_writes(monkeypatch, extra_rows):
    """Native transaction, real warehouse data and actual MCP page producer.

    The only stubs are the deployment identity and sampled process RSS
    admission (CI has no production release/cgroup identity).
    """
    import json
    import os
    import time
    from decimal import Decimal
    from mezan_mcp import inventory_read as inventory, finance_read as reads
    import operational_finance_read_model as budgets
    from mezan_mcp.finance_projection import alias

    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", "https://synthetic-mcp.example.test/")
    monkeypatch.setenv("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({
        "schema_version": 1, "issuer": "https://synthetic-mcp.example.test/",
        "subject": "synthetic-owner", "tenant_id": "owner", "actor_id": "owner", "enabled": True
    }))
    release = {"source_git_sha": "a" * 40, "release_id": "rg5-" + "b" * 64,
               "protocol_version": 5, "verified_identity_available": True}
    monkeypatch.setattr(reads, "release_identity", lambda: dict(release))

    def rss():
        with open("/proc/self/statm", encoding="ascii") as stream:
            return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")

    monkeypatch.setattr(budgets, "resource_sample", rss)

    async def source_snapshot(db):
        names = sorted(await db.list_collection_names())
        return {name: await db[name].find().sort("_id", 1).to_list(10000)
                for name in names if name not in {inventory.COLLECTION, inventory.PAGES}}

    async def scenario(db):
        await setup(db)
        # Show the stock copy is independent even if the entire financial
        # aggregate is absent. No read of logical_state or report is needed.
        await db[reads.STATES].delete_many({})
        if extra_rows:
            loc = await db.warehouse_locations.find_one({"id": "loc", "user_id": "owner"})
            original_item = loc["occupancy"]["items"][1]
            original_receipt = await db.mezan_inventory_receipts_v2.find_one({"id": "ready"})
            items, receipts = [], []
            for i in range(extra_rows):
                ref = "synthetic-lot-" + str(i)
                item = {**deepcopy(original_item), "receipt_id": ref, "quantity": 1}
                receipt = {**deepcopy(original_receipt), **item, "id": ref,
                           "source_line_id": "synthetic-line-" + str(i)}
                receipt.pop("_id", None)
                items.append(item)
                receipts.append(receipt)
            await db.warehouse_locations.update_one({"id": "loc"}, {
                "$push": {"occupancy.items": {"$each": items}},
                "$inc": {"occupancy.total_quantity": extra_rows}})
            await db.mezan_inventory_receipts_v2.insert_many(receipts)
        # Foreign cost must not contaminate the native owner-scoped valuation.
        await db.mz2_inventory_cost_states.insert_one({
            "user_id": "other", "inventory_identity": {"item_type": "product", "product_id": "product"},
            "authoritative": True, "cost_policy_version": "moving-weighted-average-v1", "average_cost": "999.00"})
        before = await source_snapshot(db)
        start, cpu = time.monotonic(), time.process_time()
        outcome = await inventory.build_once(db)
        wall_ms = round((time.monotonic()-start)*1000)
        cpu_ms = round((time.process_time()-cpu)*1000)
        assert outcome == "updated", await db[inventory.COLLECTION].find_one({"_id": "owner"})
        principal = budgets.configured_identity()
        status = await inventory.read_ready(db, principal, {"section": "status"})
        assert status["observation_complete"] and status["snapshot_complete"]
        assert status["total_records"] == 2 + extra_rows
        assert status["financial_revision"] is None and status["source_current"] is None
        generation = status["snapshot_generation"]
        offset, items = 0, []
        while offset is not None:
            data = await inventory.read_ready(db, principal, {"section": "items",
                "expected_generation": generation, "offset": offset, "limit": 50})
            assert len(data["records"]) <= 50
            items.extend(data["records"])
            offset = data["next_offset"]
        assert len({row["row_ref"] for row in items}) == len(items) == 2 + extra_rows
        assert all(row["product_id_ref"] == alias("owner", "product") for row in items)
        assert sum(Decimal(row["physical"]) for row in items) == 110 + extra_rows
        assert sum(Decimal(row["reserved"]) for row in items) == 1
        assert sum(Decimal(row["available"]) for row in items) == 109 + extra_rows
        assert all(Decimal(row["unit_cost"]) == Decimal("12.50") for row in items)
        assert sum(Decimal(row["inventory_value"]) for row in items) == Decimal("12.50")*(110+extra_rows)
        assert all(row["cost_basis"] == "moving-weighted-average-v1" for row in items)
        serialized = json.dumps(items, ensure_ascii=False)
        assert "عبير" not in serialized and "specifications" not in serialized
        assert "synthetic-lot-" not in serialized
        assert await source_snapshot(db) == before
        assert await db[reads.STATES].count_documents({}) == 0
        print("MCP_NATIVE_STOCK_BENCHMARK", json.dumps({
            "rows": len(items), "wall_ms": wall_ms, "cpu_ms": cpu_ms,
            "build_metrics": status["build_metrics"], "native_replica_set": True,
            "original_collections_unchanged": True}))

    run(scenario)

def test_mcp_inventory_source_byte_limit_preserves_originals(monkeypatch):
    from fastapi import HTTPException
    from mezan_mcp import finance_read, inventory_read
    async def scenario(db):
        await setup(db)
        before = await snapshot(db)
        monkeypatch.setattr(finance_read, "MAX_BYTES", 50)
        with pytest.raises(HTTPException) as error:
            await inventory_read.source_projection(db, "owner")
        assert error.value.detail["code"] == "finance_mcp_inventory_source_capacity"
        assert await snapshot(db) == before
    run(scenario)


def test_mcp_inventory_budget_excludes_provider_payloads_and_closed_holds(monkeypatch):
    from mezan_mcp import finance_read, inventory_read
    import operational_inventory_projection as native

    async def scenario(db):
        await setup(db)
        await db.mezan_products_v2.update_one({'mezan_product_id':'product'}, {'$set':{
            'raw_salla':{'private_provider_payload':'x'*100000},
            'description':'private catalogue text'*5000}})
        await db.mezan_inventory_reservations_v2.insert_many([
            {'user_id':'owner','status':'released','id':str(i),
             'allocations':[{'private_history':'x'*10000}]} for i in range(12)])
        await db.mezan_component_consumption_units_v1.insert_many([
            {'user_id':'owner','state':'consumed','id':str(i),
             'allocations':[{'private_history':'x'*10000}]} for i in range(12)])
        await db.mezan_products_v2.insert_many([
            {'user_id':'owner','mezan_product_id':'unstocked-'+str(i),'name':'Unused',
             'raw_salla':{'private_provider_payload':'x'*10000}} for i in range(12)])
        monkeypatch.setattr(finance_read,'MAX_BYTES',16384)
        monkeypatch.setattr(native,'LIMIT',8)
        source=await inventory_read.source_projection(db,'owner')
        assert [(r['physical'],r['reserved'],r['available']) for r in source['items']] == [(10,1,9),(100,0,100)]
        assert all(r['unit_cost']=='12.50' for r in source['items'])
        # The native evidence remains intact; no cleanup is needed or allowed.
        original=await db.mezan_products_v2.find_one({'mezan_product_id':'product'})
        assert len(original['raw_salla']['private_provider_payload'])==100000
        assert await db.mezan_inventory_reservations_v2.count_documents({'status':'released'})==12
    run(scenario)


def test_physical_reservation_projection_uses_linear_identity_joins(monkeypatch):
    import operational_inventory_projection as native
    from collections import defaultdict

    count=1000
    items=[{'product_id':'product','item_type':'product','quantity':2,'receipt_id':'lot-'+str(i)}
           for i in range(count)]
    data={name:[] for name in SOURCES}
    data['mezan_inventory_reservations_v2']=[{'id':'hold-'+str(i),'status':'active',
        'allocations':[{'inventory_row_key':'receipt:lot-'+str(i),'quantity':1}]} for i in range(count)]
    product={'mezan_product_id':'product','name':'Synthetic','unit':'piece'}
    warehouse={'id':'wh','name':'Synthetic'}
    location={'id':'loc','warehouse_id':'wh','occupancy':{'items':items}}
    visits=defaultdict(int)
    def counted(values):
        for row in values:
            visits['rows']+=1
            yield row
    monkeypatch.setattr(native,'checked_rows',counted)
    monkeypatch.setattr(native,'_inventory_eligibility',lambda *args:None)
    result=native._project_rows('owner',data,{'product':product},{},{'wh':warehouse},
        {'loc':location},{},[])
    assert len(result['items'])==count
    assert all((row['physical'],row['reserved'],row['available'])==(2,1,1) for row in result['items'])
    assert visits['rows'] < 12*count
