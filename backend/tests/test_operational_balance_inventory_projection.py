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


async def bundle_product_hold(db):
    """Use the native bundle allocator's actual product-leaf wire contract."""
    from bundle_fulfillment_v2 import inventory_lots, allocate_leaves
    await setup(db)
    await db.mezan_inventory_reservations_v2.delete_many({'user_id':'owner'})
    await db.mezan_products_v2.update_one({'mezan_product_id':'product'}, {'$set':{'variants':[{'id':'v1'},{'id':'v2'}]}})
    variant={'variant_id':'v1','salla_variant_id':'v1'}
    await db.warehouse_locations.update_one({'id':'loc'}, {'$set':{f'occupancy.items.0.{key}':value for key,value in variant.items()}})
    await db.mezan_inventory_receipts_v2.update_one({'id':'raw'}, {'$set':variant})
    lots=await inventory_lots(db,'owner',[],pin=False)
    leaves,allocations=await allocate_leaves(db,'owner',[{'leaf_id':'product-leaf','kind':'product',
        'product_id':'product','mezan_product_id':'product','salla_product_id':'product','variant_id':'v1',
        'sourcing_mode':'stock','quantity':'2','customization':{'اللون':'ذهبي'}}],lots,unit_id='bundle-unit')
    assert len(allocations)==1 and allocations[0]['lot_id']=='raw'
    await db.mezan_component_consumption_units_v1.insert_one({'_id':'bundle-unit','user_id':'owner',
        'state':'reserved','bundle_leaves':leaves,'allocations':allocations})
    await db.warehouse_locations.update_one({'id':'loc'},{'$push':{'occupancy.items':{
        'item_type':'stock_component','resource_id':'component','receipt_id':'component-lot',
        'quantity':4,'configuration_key':'component-config'}}})
    await db.mezan_inventory_receipts_v2.insert_one({'id':'component-lot','user_id':'owner','location_id':'loc',
        'warehouse_id':'wh','source_type':'purchase_invoice','source_id':'invoice','source_line_id':'component',
        'status':'posted','item_type':'stock_component','resource_id':'component','quantity':4,'configuration_key':'component-config'})
    await db.mezan_component_consumption_units_v1.insert_one({'_id':'component-unit','user_id':'owner','state':'reserved',
        'allocations':[{'id':'component-allocation','location_id':'loc','lot_id':'component-lot','resource_id':'component','quantity':'1'}]})
    return allocations[0]


def test_bundle_product_hold_matches_native_consumer_and_preserves_component_holds_without_writes():
    async def scenario(db):
        from fulfillment_v2_routes import _inventory_rows, _load_inventory_evidence
        allocation=await bundle_product_hold(db)
        assert allocation['inventory_identity']['item_type']=='product' and allocation['resource_id'].startswith('bundle-product:')
        before=await snapshot(db)
        locations=await db.warehouse_locations.find({'user_id':'owner'}).to_list(10)
        evidence=await _load_inventory_evidence(db,'owner',locations)
        original=next(row for row in _inventory_rows(locations,evidence) if row['receipt_id']=='raw')
        result=await projection(db,'owner')
        raw,ready,component=result['items']
        assert original['remaining']==8 and (raw['physical'],raw['reserved'],raw['available'])==(10,2,8)
        assert raw['available']==original['remaining'] and raw['variant_id']=='v1'
        assert (component['physical'],component['reserved'],component['available'])==(4,1,3)
        assert ready['available']==100 and not result['warnings']
        assert await snapshot(db)==before
    run(scenario)


@pytest.mark.parametrize('mismatch',['variant','product','missing_identity','receipt','location','configuration','duplicate','excess','invalid_quantity'])
def test_bundle_product_hold_mismatch_never_proves_free_stock_or_changes_component_hold(mismatch):
    async def scenario(db):
        allocation=await bundle_product_hold(db)
        changes={'variant':{'allocations.0.inventory_identity.variant_id':'v2'},
            'product':{'allocations.0.inventory_identity.product_id':'other','allocations.0.inventory_identity.salla_product_id':'other'},
            'missing_identity':{'allocations.0.inventory_identity.product_id':None,'allocations.0.inventory_identity.salla_product_id':None},
            'receipt':{'allocations.0.lot_id':'missing'},'location':{'allocations.0.location_id':'missing'},
            'excess':{'allocations.0.quantity':'11'},'invalid_quantity':{'allocations.0.quantity':'NaN'}}
        if mismatch=='configuration':
            await db.warehouse_locations.update_one({'id':'loc'},{'$set':{'occupancy.items.0.configuration_key':'changed-after-reservation'}})
        elif mismatch=='duplicate':
            await db.mezan_component_consumption_units_v1.update_one({'_id':'bundle-unit'},{'$push':{'allocations':allocation}})
        else:
            await db.mezan_component_consumption_units_v1.update_one({'_id':'bundle-unit'},{'$set':changes[mismatch]})
        before=await snapshot(db)
        rows=(await projection(db,'owner'))['items']
        if mismatch=='configuration':
            assert rows[0]['available']==0
        else:
            assert rows[0]['available'] is None
        assert rows[0]['availability_issues']
        component=next(row for row in rows if row['kind']=='component')
        assert (component['physical'],component['reserved'],component['available'])==(4,1,3)
        assert await snapshot(db)==before
    run(scenario)


def test_bundle_allocation_without_typed_identity_cannot_be_assumed_to_be_a_component():
    async def scenario(db):
        await bundle_product_hold(db)
        await db.mezan_component_consumption_units_v1.update_one({'_id':'bundle-unit'},
            {'$unset':{'allocations.0.inventory_identity':''}})
        before=await snapshot(db)
        rows=(await projection(db,'owner'))['items']
        assert all(row['available'] is None and row['availability_issues'] for row in rows)
        assert await snapshot(db)==before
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
    monkeypatch.setattr(native,'_inventory_eligibility',lambda *args, allow_supplier_service:None)
    result=native._project_rows('owner',data,{'product':product},{},{'wh':warehouse},
        {'loc':location},{},[])
    assert len(result['items'])==count
    assert all((row['physical'],row['reserved'],row['available'])==(2,1,1) for row in result['items'])
    assert visits['rows'] < 12*count


@pytest.mark.parametrize('duplicate_lot',[False,True],ids=['200-unique-lots','200-rows-200-holds-one-lot'])
def test_bundle_product_join_operations_are_bounded_for_unique_and_ambiguous_lots(monkeypatch,duplicate_lot):
    from collections import Counter
    from bundle_fulfillment_v2 import identity, stock_key
    import operational_inventory_projection as native
    import purchase_receiving_service as receiving

    count=200
    lots=['shared-lot' if duplicate_lot else 'lot-'+str(index) for index in range(count)]
    items=[{'item_type':'product','product_id':'product','quantity':2,'receipt_id':lot} for lot in lots]
    items.append({'item_type':'stock_component','resource_id':'component','quantity':4,'receipt_id':'component-lot'})
    leaf={'kind':'product','product_id':'product','variant_id':None}
    data={name:[] for name in SOURCES}
    data['mezan_inventory_reservations_v2']=[{'id':'direct-hold','status':'active','allocations':[
        {'inventory_row_key':'receipt:'+lots[0],'location_id':'loc','quantity':1}]}]
    data['mezan_component_consumption_units_v1']=[{'id':'bundle-unit-'+str(index),'state':'reserved','allocations':[
        {'id':'allocation-'+str(index),'resource_id':stock_key(leaf),'inventory_identity':identity(leaf),
         'location_id':'loc','lot_id':lot,'quantity':'1','bundle_leaf_id':'leaf'}]} for index,lot in enumerate(lots)]
    data['mezan_component_consumption_units_v1'].append({'id':'component-unit','state':'reserved','allocations':[
        {'id':'component-allocation','resource_id':'component','location_id':'loc','lot_id':'component-lot','quantity':'1'}]})
    product={'mezan_product_id':'product','name':'Synthetic product'}
    resource={'id':'component','name':'Synthetic component','track_inventory':True}
    location={'id':'loc','warehouse_id':'wh','occupancy':{'items':items}}
    operations=Counter()
    native_match=receiving.same_identity
    def counted_match(*args):
        operations['matches']+=1
        return native_match(*args)
    def counted_rows(values):
        for row in values:
            operations['row_visits']+=1
            yield row
    monkeypatch.setattr(receiving,'same_identity',counted_match)
    monkeypatch.setattr(native,'checked_rows',counted_rows)
    # This unit measures joins; native receipt/eligibility is covered by the
    # real Mongo and native-allocator cases above.
    monkeypatch.setattr(native,'_inventory_eligibility',lambda *args, allow_supplier_service:None)
    result=native._project_rows('owner',data,{'product':product},{'component':resource},
        {'wh':{'id':'wh'}},{'loc':location},{},[])
    product_rows=[row for row in result['items'] if row['kind']=='product']
    component=next(row for row in result['items'] if row['kind']=='component')
    assert operations['matches']==(0 if duplicate_lot else count)
    assert operations['row_visits']<=8*(len(items)+count+2)
    if duplicate_lot:
        assert all(row['available'] is None and row['reserved'] is None and row['availability_issues'] for row in product_rows)
        assert result['warnings']
    else:
        assert (product_rows[0]['physical'],product_rows[0]['reserved'],product_rows[0]['available'])==(2,2,0)
        assert all((row['physical'],row['reserved'],row['available'])==(2,1,1) for row in product_rows[1:])
        assert not result['warnings']
    assert (component['physical'],component['reserved'],component['available'])==(4,1,3)


@pytest.mark.parametrize("catalog_source", ["options", "raw_salla"])
@pytest.mark.parametrize("field", ["main_image", "display_preparation"])
def test_native_catalog_projection_preserves_stock_display_and_bundle_holds(catalog_source, field):
    async def scenario(db):
        from operational_balance_store import digest
        from operational_purchase_metadata import configuration
        from option_preparation_policy import FIELD, _catalog, build_policy
        from option_preparation_plan import READY, INTERNAL
        from operational_inventory_projection import records, _stock_display

        allocation = await bundle_product_hold(db)
        product = await db.mezan_products_v2.find_one({"user_id": "owner", "mezan_product_id": "product"})
        product.update(main_image="https://example.org/base.jpg",
            variants=[{"id": "v1", "image": "https://example.org/variant.jpg"}, {"id": "v2"}],
            options=[{"id": "gift", "name": "Gift", "type": "text", "required": False}])
        if catalog_source == "raw_salla":
            product["raw_salla"] = {"options": product.pop("options"), "description": "excluded provider description"}
        catalog = _catalog(product)
        policy = build_policy(catalog["options"], {"default_route": READY,
            "rules": {"gift": {"physical": False, "route": INTERNAL}}})
        policy.update(token=digest(["product", product.get("salla_product_id"), catalog["options"]]),
                      updated_by="owner", revision=1)
        product[FIELD] = policy
        await db.mezan_products_v2.replace_one({"_id": product["_id"]}, deepcopy(product))
        config, _ = configuration({"state": "raw", "selections": [], "inputs": [],
            "deferred_option_ids": ["gift"]}, catalog)
        await db.warehouse_locations.update_one({"id": "loc", "user_id": "owner"},
            {"$set": {"occupancy.items.0.purchase_configuration": config}})
        await db.mezan_inventory_receipts_v2.update_one({"id": "raw", "user_id": "owner"},
            {"$set": {"purchase_configuration": config}})
        location = await db.warehouse_locations.find_one({"id": "loc", "user_id": "owner"})
        item = location["occupancy"]["items"][0]
        expected = _stock_display(product, item, "v1", None)
        assert expected == {"main_image": "https://example.org/variant.jpg", "display_preparation": READY}

        async def all_collections():
            return {name: await db[name].find({}).sort("_id", 1).to_list(None)
                    for name in sorted(await db.list_collection_names())}

        before = await all_collections()
        for include_salla in (False, True):
            projected = (await records(db, "owner", "mezan_products_v2",
                identities={"product"}, include_salla=include_salla))[0]
            assert _catalog(projected)["options"] == catalog["options"]
            assert _stock_display(projected, item, "v1", None) == expected
            assert "description" not in projected.get("raw_salla", {})
        result = await projection(db, "owner")
        raw, ready, component = result["items"]
        assert (raw["physical"], raw["reserved"], raw["available"]) == (10, 2, 8)
        assert (component["physical"], component["reserved"], component["available"]) == (4, 1, 3)
        assert ready["available"] == 100 and result["warnings"] == []
        assert raw["preparation_state"] == item["preparation_state"] == "requires_preparation"
        assert allocation["inventory_identity"]["item_type"] == "product"
        assert raw[field] == expected[field]
        assert await all_collections() == before
    run(scenario)
