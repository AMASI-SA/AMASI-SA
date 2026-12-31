"""MCP inventory generation boundary with disposable real Mongo derived pages."""
from copy import deepcopy
from datetime import datetime, timezone
import json

import httpx
import pytest
import pytest_asyncio

from mezan_mcp import finance_read as reads, inventory_read as inventory
import operational_finance_read_model as model
from tests.test_mezan_mcp_finance_read import h, OWNER, payload, error, records
from tests.test_google_ads_management import mongo_uri


def native_row(i):
    return {"id": "native-row-" + str(i), "kind": "product", "product_id": "product-" + str(i),
            "resource_id": None, "variant_id": None, "warehouse_id": "warehouse", "location_id": "location",
            "name": "private customer@example.test", "specifications": {"name": "private-name"},
            "unit": "piece", "physical": 10, "reserved": 2, "held": 0, "available": 8,
            "financially_pending": 0, "unit_cost": "12.50", "inventory_value": "125.00",
            "cost_basis": "moving-weighted-average-v1", "availability_issues": []}


@pytest_asyncio.fixture
async def stock(h, monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", "true")
    monkeypatch.setattr(model, "resource_sample", lambda: 10000000)
    state = {"schema_version": 1, "source": "warehouse_locations", "read_only": True,
             "observed_at": datetime.now(timezone.utc).isoformat(),
             "items": [native_row(i) for i in range(121)], "warnings": []}
    async def project(db, owner):
        assert db is h.db and owner == OWNER
        return deepcopy(state)
    monkeypatch.setattr(inventory, "source_projection", project)
    async def call(**args):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as web:
            return (await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "mezan_inventory_snapshot", "arguments": args}})).json()
    h.stock_call, h.stock_source = call, state
    return h


@pytest.mark.asyncio
async def test_independent_pages_and_no_original_writes(stock):
    before = await records(stock.db)
    status = payload(await stock.stock_call())
    assert not status["snapshot_complete"] and status["source_current"] is None
    assert await records(stock.db) == before
    assert await inventory.build_once(stock.db) == "updated"
    after = await records(stock.db)
    assert {k: v for k, v in after.items() if k not in {inventory.COLLECTION, inventory.PAGES}} == before
    status = payload(await stock.stock_call())
    assert status["snapshot_complete"] and status["total_records"] == 121
    assert status["data_complete"] and status["financial_revision"] is None
    assert status["source_current"] is None
    generation = status["snapshot_generation"]
    data = payload(await stock.stock_call(section="items", expected_generation=generation, offset=40, limit=50))
    assert len(data["records"]) == 50 and data["next_offset"] == 90
    assert data["records"][0]["unit_cost"] == "12.50"
    assert all(row["physical"] == "10" and row["available"] == "8" for row in data["records"])
    assert "private" not in json.dumps(data) and "product-1" not in json.dumps(data)
    assert error(await stock.stock_call(section="items")) == "finance_mcp_inventory_generation_required"
    assert error(await stock.stock_call(section="items", expected_generation="f"*32)) == "finance_mcp_inventory_generation_changed"
    assert await records(stock.db) == after


@pytest.mark.asyncio
async def test_unknown_cost_is_not_zero_and_opening_is_not_valuation(stock):
    stock.stock_source["items"] = [{**native_row(0), "unit_cost": None, "inventory_value": None,
        "cost_basis": None, "available": None, "held": None, "reserved": None,
        "financially_pending": 10, "financial_effect": "none", "operational_currency": "SAR",
        "operational_unit_cost": "10.00", "operational_inventory_value": "100.00"}]
    assert await inventory.build_once(stock.db) == "updated"
    status = payload(await stock.stock_call())
    assert not status["data_complete"] and status["unknown_cost_count"] == 1
    data = payload(await stock.stock_call(section="items", expected_generation=status["snapshot_generation"]))
    row = data["records"][0]
    assert row["unit_cost"] is None and row["inventory_value"] is None
    assert row["available"] is None and row["operational_cost_evidence_only"]
    assert row["operational_inventory_value"] == "100.00"


@pytest.mark.asyncio
async def test_corrupt_page_never_exposes_unapproved_fields(stock):
    assert await inventory.build_once(stock.db) == "updated"
    status = payload(await stock.stock_call())
    gen = status["snapshot_generation"]
    await stock.db[inventory.PAGES].update_one({"_id": inventory.page_key(OWNER, gen, 0)},
        {"$set": {"rows.0.email": "private@example.test"}})
    data = await stock.stock_call(section="items", expected_generation=gen)
    assert error(data) == "finance_mcp_inventory_snapshot_invalid"
    assert "private@example" not in json.dumps(data)


def test_inventory_opt_in(monkeypatch):
    from mezan_mcp.gateway import tool_descriptors
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.delenv("MEZAN_MCP_INVENTORY_READ_ENABLED", raising=False)
    assert not any(d["name"] == "mezan_inventory_snapshot" for d in tool_descriptors())
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", "true")
    tool = next(d for d in tool_descriptors() if d["name"] == "mezan_inventory_snapshot")
    assert tool["annotations"]["readOnlyHint"] and reads.SCOPE in tool["securitySchemes"][0]["scopes"]


# Pure request-reader evidence diagnostics; native fixtures above remain unchanged.
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import time

from mezan_mcp import finance_read as reads, inventory_read as inventory

R1_OWNER='synthetic-r1-owner'
R1_GENERATION='1'*32
R1_RELEASE={'source_git_sha':'6323a799bcc342a6b681d1fd81355c8bbcc97e38',
         'release_id':'rg5-'+'f'*64,'protocol_version':5,
         'verified_identity_available':True,'boot_started_at':'2026-12-28T00:00:00+00:00'}

class R1_FakeCursor:
    def __init__(self, db): self.db=db;self.closed=False
    def batch_size(self,value): return self
    def limit(self,value): return self
    def max_time_ms(self,value): assert value>0;return self
    def sort(self,*args): return self
    async def to_list(self,length=None): return []
    async def close(self): self.closed=True

class R1_FakeCollection:
    def __init__(self, db, name): self.db,self.name=db,name
    def _record(self,query,projection):
        self.db.calls.append({'collection':self.name,'query':deepcopy(query),'projection':deepcopy(projection)})
        if self.name==inventory.COLLECTION:
            assert query.get('_id')==R1_OWNER and query.get('owner_id')==R1_OWNER
        else:
            assert query.get('user_id')==R1_OWNER
    async def find_one(self,query,projection=None,**kwargs):
        self._record(query,projection)
        return deepcopy(self.db.meta) if self.name==inventory.COLLECTION else None
    def find(self,query,projection=None,**kwargs):
        self._record(query,projection);return R1_FakeCursor(self.db)
    def __getattr__(self,name):
        if name in {'insert_one','insert_many','update_one','update_many','replace_one','delete_one','delete_many','create_index','create_indexes','aggregate'}:
            def forbidden(*args,**kwargs):self.db.forbidden.append(name);raise AssertionError('Writer/general aggregate must never run')
            return forbidden
        raise AttributeError(name)

class R1_FakeContext:
    async def __aenter__(self): return self
    async def __aexit__(self,*args): return False
    def start_transaction(self,**kwargs): return R1_FakeContext()

class R1_FakeClient:
    async def start_session(self): return R1_FakeContext()

class R1_FakeDB:
    def __init__(self):
        self.calls=[];self.forbidden=[];self.client=R1_FakeClient()
        self.meta={'_id':R1_OWNER,'owner_id':R1_OWNER,'schema':inventory.SCHEMA,'update_state':'ready',
            'ready':{'generation':R1_GENERATION,'release_id':R1_RELEASE['release_id'],
                'observed_at':datetime.now(timezone.utc).isoformat(),'count':1,'page_count':1,
                'warning_count':0,'unknown_cost_count':0,'unknown_availability_count':0}}
    def __getitem__(self,name):
        assert name in {inventory.COLLECTION,inventory.PAGES,'mezan_products_v2','warehouse_locations','warehouse_locations_warehouses','mezan_inventory_receipts_v2','mz2_inventory_stocktakes'}
        return R1_FakeCollection(self,name)


def R1_prepared(monkeypatch):
    db=R1_FakeDB();principal=SimpleNamespace(subject='synthetic-reader',tenant_id='synthetic-tenant',scopes={'mezan:read',reads.SCOPE})
    monkeypatch.setenv('MEZAN_MCP_FINANCE_READ_ENABLED','true')
    monkeypatch.setenv('MEZAN_MCP_INVENTORY_READ_ENABLED','true')
    async def authorize(actual,actor,*,deadline):
        assert actual is db and actor is principal and deadline>time.monotonic()
        return R1_OWNER
    monkeypatch.setattr(reads,'authorize',authorize)
    monkeypatch.setattr(reads,'release_identity',lambda:deepcopy(R1_RELEASE))
    return db,principal


@pytest.mark.asyncio
async def test_product_evidence_missing_catalogue_is_unknown_not_saved_status(monkeypatch):
    db,principal=R1_prepared(monkeypatch)
    result=await reads.invoke(db,'mezan_inventory_snapshot',principal,
        {'section':'product_evidence','sku':'SYN-R1-001','expected_generation':R1_GENERATION})
    assert result.get('section')=='product_evidence', 'The original stable reader returns only saved status and has no native product-evidence branch'
    evidence=result.get('evidence') or {}
    assert evidence.get('reason')=='catalog_identity_unresolved'
    assert evidence.get('inventory_coverage_proven') is False
    assert evidence.get('unknown_is_zero') is False
    assert all(evidence.get(k) is None for k in ('physical','reserved','held','available'))
    assert db.forbidden==[]


@pytest.mark.asyncio
async def test_original_default_status_remains_owner_bound_and_read_only(monkeypatch):
    db,principal=R1_prepared(monkeypatch)
    result=await reads.invoke(db,'mezan_inventory_snapshot',principal,{})
    assert result['read_only'] is True and result['snapshot_generation']==R1_GENERATION
    assert result['snapshot_complete'] is True and result['source_current'] is None
    assert result['financial_revision'] is None and 'section' not in result
    assert db.forbidden==[] and len(db.calls)==2
    assert all(row['collection']==inventory.COLLECTION for row in db.calls)


class R1_RowsCursor(R1_FakeCursor):
    def __init__(self, db, rows):
        super().__init__(db)
        self.rows, self.offset, self.maximum = deepcopy(rows), 0, len(rows)
    def limit(self, value):
        self.maximum = value
        return self
    async def to_list(self, length=None):
        end = min(self.maximum, len(self.rows), self.offset + (length or len(self.rows)))
        rows = self.rows[self.offset:end]
        self.offset = end
        return deepcopy(rows)


class R1_Transaction(R1_FakeContext):
    def __init__(self, db): self.db = db
    async def __aexit__(self, kind, exc, traceback):
        if kind is None:
            if self.db.expire_at_commit:
                self.db.captured_budget.deadline = 0
            if self.db.change_generation:
                self.db.meta['ready']['generation'] = '2' * 32
            self.db.after_transaction = True
        return False


class R1_Session(R1_FakeContext):
    def __init__(self, db): self.db = db
    def start_transaction(self, **kwargs):
        self.db.concerns.append(kwargs['read_concern'].level)
        return R1_Transaction(self.db)


class R1_SessionClient:
    def __init__(self, db): self.db = db
    async def start_session(self):
        if self.db.unsupported_snapshot:
            raise NotImplementedError('synthetic unsupported native session')
        return R1_Session(self.db)


class R1_SeededCollection(R1_FakeCollection):
    def _record(self, query, projection):
        self.db.calls.append({'collection': self.name, 'query': deepcopy(query), 'projection': deepcopy(projection)})
        if self.name in {inventory.COLLECTION, inventory.PAGES}:
            assert query.get('owner_id') == R1_OWNER
        else:
            assert query.get('user_id') == R1_OWNER
        assert not ({'name', 'notes', 'specifications', 'audit', 'email'} & set(projection or {}))
    def find(self, query, projection=None, **kwargs):
        self._record(query, projection)
        if self.name == 'mezan_products_v2':
            rows = [self.db.product_header] if 'variant_array_size' in projection else [self.db.product_variants]
        elif self.name == inventory.PAGES:
            rows = []
        elif self.name == 'warehouse_locations':
            rows = self.db.location_headers if 'item_count' in projection else self.db.location_bodies
        elif self.name == 'warehouse_locations_warehouses':
            rows = self.db.warehouses
        elif self.name == 'mezan_inventory_receipts_v2':
            rows = self.db.receipts
        elif self.name == 'mz2_inventory_stocktakes':
            rows = [self.db.count_header] if 'line_count' in projection else [self.db.count_body]
        else:
            raise AssertionError('Unexpected fixed operation')
        return R1_RowsCursor(self.db, rows)


class R1_SeededDB(R1_FakeDB):
    def __init__(self):
        super().__init__()
        self.meta['ready'].update(count=0, page_count=0)
        self.client = R1_SessionClient(self)
        self.concerns = []
        self.unsupported_snapshot = self.expire_at_commit = self.change_generation = self.after_transaction = False
        self.product_header = {'mezan_product_id': 'native-product-1', 'salla_product_id': '501',
            'variant_array_size': 1, 'name_present': True}
        self.product_variants = {'mezan_product_id': 'native-product-1', 'variants': [{'id': 201}]}
        self.location_headers = [{'id': 'native-location', 'warehouse_id': 'native-warehouse', 'item_count': 1}]
        self.location_bodies = [{'id': 'native-location', 'warehouse_id': 'native-warehouse',
            'occupancy': {'items': [{'id': 'native-item', 'mezan_product_id': 'native-product-1',
                'variant_id': 201, 'receipt_id': 'native-receipt', 'private_note': 'never-output@example.test'}]}}]
        self.warehouses = [{'id': 'native-warehouse', 'status': 'active'}]
        self.receipts = [{'_id': 'mongo-native-receipt', 'id': 'native-receipt', 'location_id': 'native-location',
            'mezan_product_id': 'native-product-1', 'variant_id': 201, 'source_type': 'inventory_adjustment',
            'source_id': 'native-count', 'source_line_id': 'native-line', 'status': 'posted'}]
        self.count_header = {'_id': 'native-count', 'id': 'native-count', 'status': 'posted', 'line_count': 1}
        self.count_body = {'_id': 'native-count', 'id': 'native-count', 'lines': [{'id': 'native-line',
            'product_id': 'native-product-1', 'variant_id': 201, 'location_id': 'native-location',
            'warehouse_id': 'native-warehouse'}]}
    def __getitem__(self, name):
        assert name in {inventory.COLLECTION, inventory.PAGES, 'mezan_products_v2', 'warehouse_locations',
                       'warehouse_locations_warehouses', 'mezan_inventory_receipts_v2', 'mz2_inventory_stocktakes'}
        return R1_SeededCollection(self, name)


def r1_seeded(monkeypatch):
    db, principal = R1_prepared(monkeypatch)
    seeded = R1_SeededDB()
    async def authorize(actual, actor, *, deadline):
        assert actual is seeded and actor is principal and deadline > time.monotonic()
        return R1_OWNER
    monkeypatch.setattr(reads, 'authorize', authorize)
    return seeded, principal


async def r1_evidence(db, principal):
    return await reads.invoke(db, 'mezan_inventory_snapshot', principal,
        {'section': 'product_evidence', 'sku': 'SYN-R1-001', 'variant_id': '201', 'expected_generation': R1_GENERATION})


@pytest.mark.asyncio
async def test_r1_product_evidence_continues_native_after_empty_saved_rows(monkeypatch):
    db, principal = r1_seeded(monkeypatch)
    result = await r1_evidence(db, principal)
    evidence = result['evidence']
    assert evidence['selected_snapshot_scope_complete'] and evidence['selected_snapshot_row_count'] == 0
    assert evidence['native_witness_scope_complete'] and evidence['diagnostic_enumeration_complete']
    assert evidence['native_item_count'] == evidence['receipt_header_count'] == evidence['linked_stocktake_count'] == 1
    assert db.concerns == ['snapshot']
    query = next(row['query'] for row in db.calls if row['collection'] == 'warehouse_locations')
    assert '$and' in query['occupancy.items']['$elemMatch']
    assert evidence['observation_equivalence_proven'] is False and evidence['inventory_coverage_proven'] is False
    assert result['complete'] is False and result['data_complete'] is False and result['source_current'] is None
    assert all(evidence[key] is None for key in ('physical', 'reserved', 'held', 'available'))
    text = json.dumps(result)
    assert all(value not in text for value in ('native-product-1', 'native-location', 'native-receipt', 'native-count', 'never-output@example.test'))
    assert db.forbidden == []


@pytest.mark.asyncio
async def test_r1_product_evidence_no_partial_receipt_positive(monkeypatch):
    db, principal = r1_seeded(monkeypatch)
    db.location_headers[0]['item_count'] = 2
    db.location_bodies[0]['occupancy']['items'].append({'id': 'another-item', 'mezan_product_id': 'native-product-1',
        'variant_id': 201, 'receipt_id': 'unproven-receipt'})
    result = await r1_evidence(db, principal)
    evidence = result['evidence']
    assert evidence['reason'] == 'native_receipt_header_unproven'
    assert not evidence['native_witness_scope_complete'] and not evidence['diagnostic_enumeration_complete']
    assert evidence['native_item_count'] is None and evidence['receipt_header_count'] is None
    assert all(evidence[key] is None for key in ('physical', 'reserved', 'held', 'available'))


@pytest.mark.asyncio
async def test_r1_product_evidence_variant_prescreen_and_no_foreign_row_borrow(monkeypatch):
    db, principal = r1_seeded(monkeypatch)
    db.product_header['variant_array_size'] = 9
    result = await r1_evidence(db, principal)
    assert result['evidence']['reason'] == 'selected_variant_unresolved'
    assert not any('variants.id' in row['projection'] for row in db.calls)
    db, principal = r1_seeded(monkeypatch)
    db.location_bodies[0]['occupancy']['items'][0]['variant_id'] = True
    result = await r1_evidence(db, principal)
    assert result['evidence']['reason'] == 'native_item_scope_unproven'
    assert result['evidence']['native_item_count'] is None


@pytest.mark.asyncio
async def test_r1_product_evidence_sentinel_and_original_financial_capacity_refuse(monkeypatch):
    from fastapi import HTTPException
    from mezan_mcp import ads_decision_sources as source
    db, principal = r1_seeded(monkeypatch)
    db.location_headers = [{'id': 'loc-' + str(i), 'warehouse_id': 'native-warehouse', 'item_count': 1} for i in range(3)]
    result = await r1_evidence(db, principal)
    assert result['evidence']['reason'] == 'diagnostic_scope_capacity_unproven'
    assert not result['evidence']['native_witness_scope_complete']
    assert not any(row['collection'] == 'warehouse_locations' and 'occupancy.items.id' in row['projection'] for row in db.calls)
    db, principal = r1_seeded(monkeypatch)
    monkeypatch.setattr(source, 'MAX_BYTES', 64)
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db, principal)
    assert raised.value.detail == {'code': 'finance_mcp_decision_source_capacity'}


@pytest.mark.asyncio
async def test_r1_product_evidence_real_snapshot_contract_has_no_unsupported_fallback(monkeypatch):
    from fastapi import HTTPException
    db, principal = r1_seeded(monkeypatch)
    db.unsupported_snapshot = True
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db, principal)
    assert raised.value.detail == {'code': 'finance_mcp_inventory_native_snapshot_unavailable'}
    assert not any(row['collection'] == 'mezan_products_v2' for row in db.calls)


@pytest.mark.asyncio
async def test_r1_product_evidence_post_session_deadline_and_generation_fences(monkeypatch):
    from fastapi import HTTPException
    from mezan_mcp import inventory_evidence_read as helper
    original = helper.DecisionDatabase
    db, principal = r1_seeded(monkeypatch)
    class CapturedBudget(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            db.captured_budget = self
    monkeypatch.setattr(helper, 'DecisionDatabase', CapturedBudget)
    db.expire_at_commit = True
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db, principal)
    assert raised.value.detail == {'code': 'finance_mcp_decision_read_timeout'}
    monkeypatch.setattr(helper, 'DecisionDatabase', original)
    db, principal = r1_seeded(monkeypatch)
    db.change_generation = True
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db, principal)
    assert raised.value.detail == {'code': 'finance_mcp_inventory_generation_changed'}


@pytest.mark.asyncio
async def test_r1_product_evidence_post_await_owner_and_release_fences(monkeypatch):
    from fastapi import HTTPException
    db, principal = r1_seeded(monkeypatch)
    async def changing_owner(actual, actor, *, deadline):
        assert actual is db and actor is principal
        return 'unbound-owner' if db.after_transaction else R1_OWNER
    monkeypatch.setattr(reads, 'authorize', changing_owner)
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db, principal)
    assert raised.value.detail == {'code': 'finance_mcp_owner_binding_invalid'}
    db, principal = r1_seeded(monkeypatch)
    monkeypatch.setattr(reads, 'release_identity', lambda: {**R1_RELEASE,
        'release_id': 'rg5-' + 'e' * 64} if db.after_transaction else deepcopy(R1_RELEASE))
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db, principal)
    assert raised.value.detail == {'code': 'finance_mcp_release_changed'}


@pytest.mark.asyncio
async def test_r1_product_evidence_requires_explicit_section_and_single_selector(monkeypatch):
    from fastapi import HTTPException
    db, principal = R1_prepared(monkeypatch)
    with pytest.raises(HTTPException) as raised:
        await reads.invoke(db, 'mezan_inventory_snapshot', principal, {'sku': 'SYN-R1-001'})
    assert raised.value.detail == {'code': 'finance_mcp_inventory_evidence_section_required'}
    with pytest.raises(HTTPException) as raised:
        await reads.invoke(db, 'mezan_inventory_snapshot', principal, {'section': 'product_evidence',
            'sku': 'SYN-R1-001', 'product_id': 'native-product-1', 'expected_generation': R1_GENERATION})
    assert raised.value.detail == {'code': 'finance_mcp_inventory_evidence_selector_invalid'}


# Root review regression cases; external RED preserved independently.
import pytest
from fastapi import HTTPException
from mezan_mcp import inventory_evidence_read as helper

@pytest.mark.asyncio
@pytest.mark.parametrize('salla_id',['501',501])
async def test_product_evidence_review_documented_salla_only_item(monkeypatch,salla_id):
    db,principal=r1_seeded(monkeypatch)
    item=db.location_bodies[0]['occupancy']['items'][0]
    item.pop('mezan_product_id');item['product_id']=salla_id
    receipt=db.receipts[0]
    receipt.pop('mezan_product_id');receipt['product_id']=salla_id
    result=await r1_evidence(db,principal)
    evidence=result['evidence']
    assert evidence['native_witness_scope_complete'],evidence
    assert evidence['native_item_count']==evidence['receipt_header_count']==evidence['linked_stocktake_count']==1
    assert evidence['inventory_coverage_proven'] is False
    assert all(evidence[k] is None for k in ('physical','reserved','held','available'))
    assert db.forbidden==[]

@pytest.mark.asyncio
async def test_product_evidence_review_large_saved_scope_does_not_block_native(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    pages=helper.MAX_CANONICAL_PAGES+1
    db.meta['ready'].update(count=pages*inventory.PAGE_SIZE,page_count=pages)
    result=await r1_evidence(db,principal)
    evidence=result['evidence']
    assert evidence['native_witness_scope_complete'],evidence
    assert evidence['native_snapshot_proven'] is True
    assert evidence['selected_snapshot_scope_complete'] is False
    assert evidence['selected_snapshot_row_count'] is None
    assert evidence['diagnostic_enumeration_complete'] is False
    assert evidence['reason']=='canonical_page_scope_incomplete'
    assert evidence['inventory_coverage_proven'] is False
    assert all(evidence[k] is None for k in ('physical','reserved','held','available'))
    assert not any(row['collection']==inventory.PAGES for row in db.calls)
    assert any(row['collection']=='warehouse_locations' for row in db.calls)
    assert db.forbidden==[]

@pytest.mark.asyncio
@pytest.mark.parametrize('conflict',['undeclared_product','conflicting_native'])
async def test_product_evidence_review_unbound_product_is_not_borrowed(monkeypatch,conflict):
    db,principal=r1_seeded(monkeypatch)
    item=db.location_bodies[0]['occupancy']['items'][0]
    item.pop('mezan_product_id');item['product_id']='undeclared-product'
    if conflict=='conflicting_native':
        item['product_id']=501;item['mezan_product_id']='different-native'
    result=await r1_evidence(db,principal)
    assert not result['evidence']['native_witness_scope_complete']
    assert result['evidence']['native_item_count'] is None
    assert db.forbidden==[]

@pytest.mark.asyncio
async def test_product_evidence_review_saved_financial_capacity_still_refuses(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    async def capacity_failure(*args,**kwargs):
        helper.fail('source_capacity')
    monkeypatch.setattr(helper,'_saved_rows',capacity_failure)
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db,principal)
    assert raised.value.detail=={'code':'finance_mcp_decision_source_capacity'}
    assert not any(row['collection']=='warehouse_locations' for row in db.calls)
    assert db.forbidden==[]

@pytest.mark.asyncio
async def test_product_evidence_review_original_native_fixture_control(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    result=await r1_evidence(db,principal)
    assert result['evidence']['native_witness_scope_complete']
    assert result['evidence']['selected_snapshot_scope_complete']
    assert db.forbidden==[]


@pytest.mark.asyncio
async def test_product_evidence_review_contradictory_product_fields_are_unproven(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    db.location_bodies[0]['occupancy']['items'][0]['product_id']='not-in-native-crosswalk'
    result=await r1_evidence(db,principal)
    assert result['evidence']['native_witness_scope_complete'] is False
    assert result['evidence']['native_item_count'] is None
    assert db.forbidden==[]

@pytest.mark.asyncio
async def test_product_evidence_review_large_saved_scope_preserves_post_commit_deadline(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    pages=helper.MAX_CANONICAL_PAGES+1
    db.meta['ready'].update(count=pages*inventory.PAGE_SIZE,page_count=pages)
    original=helper.DecisionDatabase
    class CapturedBudget(original):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            db.captured_budget=self
    monkeypatch.setattr(helper,'DecisionDatabase',CapturedBudget)
    db.expire_at_commit=True
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db,principal)
    assert raised.value.detail=={'code':'finance_mcp_decision_read_timeout'}
    assert any(row['collection']=='warehouse_locations' for row in db.calls)
    assert not any(row['collection']==inventory.PAGES for row in db.calls)
    assert db.forbidden==[]

@pytest.mark.asyncio
async def test_product_evidence_review_large_saved_scope_preserves_native_byte_capacity(monkeypatch):
    from mezan_mcp import ads_decision_sources as source
    db,principal=r1_seeded(monkeypatch)
    pages=helper.MAX_CANONICAL_PAGES+1
    db.meta['ready'].update(count=pages*inventory.PAGE_SIZE,page_count=pages)
    monkeypatch.setattr(source,'MAX_BYTES',512)
    with pytest.raises(HTTPException) as raised:
        await r1_evidence(db,principal)
    assert raised.value.detail=={'code':'finance_mcp_decision_source_capacity'}
    assert any(row['collection']=='warehouse_locations' for row in db.calls)
    assert not any(row['collection']==inventory.PAGES for row in db.calls)
    assert db.forbidden==[]


# Root mixed-candidate regression; original external RED remains frozen.
from copy import deepcopy
import pytest


def r1_mixed_candidate(db,changes):
    db.location_headers[0]['item_count']=2
    item=deepcopy(db.location_bodies[0]['occupancy']['items'][0])
    item.update(id='synthetic-mixed-item',receipt_id='synthetic-unresolved-receipt')
    item.update(changes)
    db.location_bodies[0]['occupancy']['items'].append(item)


@pytest.mark.asyncio
async def test_product_evidence_mixed_product_conflict_is_unproven(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    r1_mixed_candidate(db,{'mezan_product_id':'different-native','product_id':501,'variant_id':201})
    result=await r1_evidence(db,principal)
    evidence=result['evidence']
    assert evidence['native_witness_scope_complete'] is False,evidence
    assert evidence['native_item_count'] is None
    assert evidence['diagnostic_enumeration_complete'] is False
    assert all(evidence[k] is None for k in ('physical','reserved','held','available'))
    assert db.forbidden==[]


@pytest.mark.asyncio
async def test_product_evidence_mixed_variant_conflict_is_unproven(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    r1_mixed_candidate(db,{'variant_id':201,'salla_variant_id':202})
    result=await r1_evidence(db,principal)
    evidence=result['evidence']
    assert evidence['native_witness_scope_complete'] is False,evidence
    assert evidence['native_item_count'] is None
    assert evidence['diagnostic_enumeration_complete'] is False
    assert all(evidence[k] is None for k in ('physical','reserved','held','available'))
    assert db.forbidden==[]


@pytest.mark.asyncio
@pytest.mark.parametrize('unrelated',[
    {'mezan_product_id':'other-product','product_id':'other-external','variant_id':201},
    {'variant_id':202,'salla_variant_id':202},
    {'mezan_product_id':'different-native','product_id':501,'variant_id':202},
    {'mezan_product_id':'other-product','product_id':'other-external','variant_id':201,'salla_variant_id':202},
],ids=['other-product','other-variant','product-conflict-on-other-variant','variant-conflict-on-other-product'])
async def test_product_evidence_mixed_unrelated_records_do_not_poison_scope(monkeypatch,unrelated):
    db,principal=r1_seeded(monkeypatch)
    r1_mixed_candidate(db,unrelated)
    result=await r1_evidence(db,principal)
    evidence=result['evidence']
    assert evidence['native_witness_scope_complete'] is True,evidence
    assert evidence['native_item_count']==evidence['receipt_header_count']==evidence['linked_stocktake_count']==1
    assert evidence['inventory_coverage_proven'] is False
    assert all(evidence[k] is None for k in ('physical','reserved','held','available'))
    assert db.forbidden==[]


@pytest.mark.asyncio
async def test_product_evidence_mixed_known_other_variant_conflicts_are_unrelated(monkeypatch):
    db,principal=r1_seeded(monkeypatch)
    r1_mixed_candidate(db,{'variant_id':202,'salla_variant_id':203})
    result=await r1_evidence(db,principal)
    evidence=result['evidence']
    assert evidence['native_witness_scope_complete'] is True,evidence
    assert evidence['native_item_count']==evidence['receipt_header_count']==evidence['linked_stocktake_count']==1
    assert evidence['inventory_coverage_proven'] is False
    assert all(evidence[k] is None for k in ('physical','reserved','held','available'))
    assert db.forbidden==[]


# First-level malformed identity arrays may overlap the selected product in
# native matching, but must never be promoted to a scalar identity witness.
@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'mezan_product_id': None, 'product_id': ['native-product-1']},
    {'mezan_product_id': None, 'product_id': [501]},
    {'mezan_product_id': None, 'product_id': ['501']},
    {'mezan_product_id': 'different-native', 'product_id': [501]},
    {'mezan_product_id': ['native-product-1'], 'product_id': 'different-external'},
], ids=['native-in-product-array', 'integer-alias-in-array', 'string-alias-in-array',
        'array-alias-with-conflicting-native', 'native-array-with-conflicting-alias'])
async def test_product_evidence_array_identity_intersection_is_unproven(monkeypatch, changes):
    db, principal = r1_seeded(monkeypatch)
    r1_mixed_candidate(db, changes)
    result = await r1_evidence(db, principal)
    evidence = result['evidence']
    assert evidence['reason'] == 'native_item_scope_unproven', evidence
    assert evidence['native_witness_scope_complete'] is False
    assert evidence['native_snapshot_proven'] is False
    assert evidence['native_item_count'] is None
    assert evidence['unknown_is_zero'] is False
    assert evidence['inventory_coverage_proven'] is False
    assert result['complete'] is False
    assert all(evidence[key] is None for key in ('physical', 'reserved', 'held', 'available'))
    assert db.forbidden == []


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'mezan_product_id': None, 'product_id': ['unrelated-product']},
    {'mezan_product_id': 'different-native', 'product_id': ['different-external']},
    {'mezan_product_id': None, 'product_id': [['native-product-1']]},
    {'mezan_product_id': None, 'product_id': ['native-product-1'], 'variant_id': 202},
    {'mezan_product_id': None, 'product_id': ['native-product-1'], 'variant_id': 202, 'salla_variant_id': 203},
    {'mezan_product_id': None, 'product_id': ['native-product-1'], 'item_type': 'stock_component'},
    {'mezan_product_id': None, 'product_id': ['native-product-1'], 'resource_id': 'synthetic-component'},
], ids=['unrelated-array', 'unrelated-array-and-scalar', 'no-recursive-array-equivalence',
        'known-other-variant', 'both-conflicting-variants-known-other', 'stock-component', 'resource-component'])
async def test_product_evidence_array_unrelated_records_preserve_scope(monkeypatch, changes):
    db, principal = r1_seeded(monkeypatch)
    r1_mixed_candidate(db, changes)
    result = await r1_evidence(db, principal)
    evidence = result['evidence']
    assert evidence['native_witness_scope_complete'] is True, evidence
    assert evidence['native_item_count'] == evidence['receipt_header_count'] == evidence['linked_stocktake_count'] == 1
    assert evidence['unknown_is_zero'] is False
    assert evidence['inventory_coverage_proven'] is False
    assert result['complete'] is False
    assert all(evidence[key] is None for key in ('physical', 'reserved', 'held', 'available'))
    assert db.forbidden == []


@pytest.mark.asyncio
@pytest.mark.parametrize('alias', [501, '501'], ids=['integer', 'string'])
async def test_product_evidence_array_fix_preserves_valid_scalar_alias(monkeypatch, alias):
    db, principal = r1_seeded(monkeypatch)
    item = db.location_bodies[0]['occupancy']['items'][0]
    item.pop('mezan_product_id')
    item['product_id'] = alias
    result = await r1_evidence(db, principal)
    evidence = result['evidence']
    assert evidence['native_witness_scope_complete'] is True, evidence
    assert evidence['native_item_count'] == 1
    assert evidence['unknown_is_zero'] is False
    assert evidence['inventory_coverage_proven'] is False
    assert all(evidence[key] is None for key in ('physical', 'reserved', 'held', 'available'))
    assert db.forbidden == []


@pytest.mark.parametrize('member', [None, False, {}, ['native-product-1']],
                         ids=['null', 'bool', 'dict', 'nested-array'])
def test_product_evidence_array_noncanonical_member_never_matches_none_key(member):
    from mezan_mcp.inventory_evidence_read import _item_relation
    # The invalid negative string makes a None bound key, while its typed int
    # remains a separate valid canonical key. A malformed member cannot match None.
    item = {'product_id': [member], 'variant_id': 201}
    assert _item_relation(item, 'native-product-1', '201',
                          ['native-product-1', '-501', -501]) == 'unrelated'
