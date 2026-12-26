"""Oversized native roots stay pageable under the original admission budget."""
from copy import deepcopy
import json
import struct
import time

from bson import BSON
from fastapi import HTTPException
import pytest
import pytest_asyncio

from mezan_mcp import finance_read as finance
from mezan_mcp import finance_stream as stream
from operational_balance_store import initial
from operational_state_pages import PAGED, prepare, prepare_value_replacement, storage_fields
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import OWNER, h, payload, error, records


@pytest_asyncio.fixture
async def many_records(h, monkeypatch):
    """About three MiB of real BSON, not 2000 HTTP calls or a giant archive."""
    state = deepcopy(h.state)
    state['movements'] = []
    state['engine']['audit'] = []
    state['audit'] = [{'amount': '1.00'} for _ in range(100005)]
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 1024 * 1024)
    root = storage_fields(OWNER, stored)['audit']
    raw = BSON.encode({'value': state['audit']})
    assert root['size'] == len(raw) < 4 * 1024 * 1024 and root['leaves'] < finance.MAX_PAGES
    await h.db[finance.STATES].replace_one({'_id': OWNER}, stored)
    await h.db[finance.PAGES].insert_many(pages)
    monkeypatch.setenv('JWT_SECRET', 'synthetic-large-native-cursor-test-only-secret-32')
    return stored, raw


def trusted_anchor(stored, raw, ordinal):
    """Fixture-only position in the exact BSON used by the native producer."""
    root = storage_fields(OWNER, stored)['audit']
    position = raw.index(b'\x03' + str(ordinal).encode() + b'\0')
    return stream.encode_cursor(stream.cursor_context(OWNER, stored, 'audit', root), ordinal, position)


@pytest.mark.asyncio
async def test_paged_section_over_100000_records_starts_small_and_continues_past_the_offset_ceiling(h, many_records):
    stored, raw = many_records
    before = await records(h.db)
    manifest = payload(await h.call())
    assert manifest['revision'] == 7 and manifest['native_read_scope']['kind'] == 'storage_manifest'
    assert next(row for row in manifest['sections'] if row['section'] == 'audit')['records'] is None
    first = payload(await h.call('records', section='audit', expected_revision=7, limit=2))
    assert first['native_read_scope']['kind'] == 'selected_record_page'
    assert first['native_logical_state_verified'] is False
    assert [row['index'] for row in first['records']] == [0, 1]
    assert first['next_cursor'] and first['total_records'] is None
    crossed = payload(await h.call('records', section='audit', expected_revision=7, limit=5,
        cursor=trusted_anchor(stored, raw, 99998)))
    assert [row['index'] for row in crossed['records']] == list(range(99998, 100003))
    assert crossed['next_cursor'] and crossed['next_offset'] is None and crossed['total_records'] is None
    last = payload(await h.call('records', section='audit', expected_revision=7, limit=5, cursor=crossed['next_cursor']))
    assert [row['index'] for row in last['records']] == [100003, 100004]
    assert last['total_records'] == 100005 and last['next_cursor'] is None and last['next_offset'] is None
    assert all(row['value']['amount'] == '1.00' for row in first['records'] + crossed['records'] + last['records'])
    assert last['section_complete'] is False and last['native_read_scope']['whole_root_verified'] is False
    assert (finance.MAX_ROWS, finance.MAX_BYTES, finance.MAX_PAGES) == (100000, 32 * 1024 * 1024, 256)
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_section_count_fallback_retains_one_archive_budget(h, many_records, monkeypatch):
    budgets=[]
    original=finance.NativeArchiveReads.__init__
    def observe(adapter,*args,**kwargs):
        original(adapter,*args,**kwargs)
        budgets.append(adapter._budget)
    monkeypatch.setattr(finance.NativeArchiveReads,'__init__',observe)
    data=payload(await h.call('records',section='audit',expected_revision=7,limit=1))
    assert len(data['records'])==1 and data['next_cursor']
    assert len(budgets)>=3 and all(budget is budgets[0] for budget in budgets)
    assert 0<budgets[0].pages<=256 and 0<budgets[0].bytes<=32*1024*1024
    assert 0<budgets[0].decoded_bytes<=32*1024*1024


def test_absolute_cursor_ordinal_is_bounded_by_native_root_bytes_and_consumed_position(monkeypatch):
    monkeypatch.setenv('JWT_SECRET','synthetic-ordinal-native-test-only-secret-32')
    context={'v':1,'owner':'synthetic-owner','revision':7,'path':'audit','root':'a'*64}
    root={'size':1000000}
    cursor=stream.encode_cursor(context,100001,300018)
    assert stream.decode_cursor(cursor,context,root)==(100001,300018)
    for ordinal,position in ((0,18),(True,18),(1,16),(100001,300017),((root['size']-17)//3+1,root['size']-3)):
        with pytest.raises(HTTPException) as failure:
            stream.decode_cursor(stream.encode_cursor(context,ordinal,position),context,root)
        assert failure.value.status_code==422 and failure.value.detail['code']=='finance_mcp_record_cursor_invalid'


@pytest.mark.asyncio
async def test_record_work_still_stops_at_100000_without_any_budget_override(many_records, monkeypatch):
    stored,raw=many_records
    examined=[]
    class MemoryRanges:
        """Byte I/O double; real BSON and the production page/work guards."""
        def __init__(self,adapter,owner,path,root):
            self.root,self.decoded_bytes=root,0
        async def read(self,position,length):
            assert 0<=position<=position+length<=len(raw)
            return raw[position:position+length]
        async def integer(self,position):
            return struct.unpack('<i',raw[position:position+4])[0]
        async def cstring(self,position):
            end=raw.index(b'\0',position)
            examined.append(position)
            return raw[position:end].decode(),end-position+1
    monkeypatch.setattr(stream,'NativeRanges',MemoryRanges)
    with pytest.raises(HTTPException) as failure:
        await stream.page(None,OWNER,stored,'audit',100000,1)
    assert len(examined)==100000
    assert failure.value.detail=={'code':'finance_mcp_capacity_exceeded',
        'capacity':{'reason':'section_rows','actual':100001,'limit':100000}}
    assert finance.MAX_ROWS==100000


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['pages','bytes','decoded_bytes'])
async def test_shared_archive_admission_is_not_reset_by_another_adapter(h,many_records,kind):
    row=await h.db[finance.PAGES].find_one({'owner_id':OWNER,'path':'audit','kind':'state_leaf_v1'})
    budget=finance._ArchiveBudget()
    cost=1 if kind=='pages' else len(BSON.encode(row)) if kind=='bytes' else row['size']
    limit=finance.MAX_PAGES if kind=='pages' else finance.MAX_BYTES
    setattr(budget,kind,limit-cost)
    first=finance.NativeArchiveReads(h.db,OWNER,time.monotonic()+10,budget=budget)
    second=finance.NativeArchiveReads(h.db,OWNER,time.monotonic()+10,budget=budget)
    selector={'_id':row['_id'],'owner_id':OWNER}
    assert await first[finance.PAGES].find_one(selector)==row
    with pytest.raises(HTTPException) as failure:
        await second[finance.PAGES].find_one(selector)
    assert failure.value.detail['capacity']['actual']>limit
    assert failure.value.detail['capacity']['limit']==limit


@pytest.mark.asyncio
@pytest.mark.parametrize('section',['movements','saved_balance_report','provider_fees'])
async def test_section_row_fallback_cannot_stream_ineligible_sections(h,many_records,section):
    assert error(await h.call('records',section=section,expected_revision=7,limit=1))=='finance_mcp_capacity_exceeded'
    assert finance._busy is False


@pytest.mark.asyncio
async def test_large_inline_section_retains_its_original_capacity_denial(h,many_records):
    _,raw=many_records
    state=deepcopy(h.state)
    state['audit']=BSON(raw).decode()['value']
    await h.db[finance.STATES].replace_one({'_id':OWNER},state)
    before=await records(h.db)
    assert error(await h.call())=='finance_mcp_capacity_exceeded'
    assert error(await h.call('records',section='audit',expected_revision=7,limit=1))=='finance_mcp_capacity_exceeded'
    assert await records(h.db)==before


async def replacement_root(h,stored,raw):
    from pymongo import ReplaceOne
    values=BSON(raw).decode()['value']
    values[0]={'amount':'2.00'}
    metadata,pages=prepare_value_replacement(OWNER,stored,'audit',values,1024*1024)
    if pages:
        await h.db[finance.PAGES].bulk_write([ReplaceOne({'_id':page['_id']},page,upsert=True) for page in pages])
    return metadata


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['revision','owner','root'])
async def test_large_continuation_is_bound_to_current_owner_revision_and_root(h,many_records,change):
    stored,raw=many_records
    cursor=trusted_anchor(stored,raw,100000)
    if change=='revision':
        await h.db[finance.STATES].update_one({'_id':OWNER},{'$inc':{'revision':1}})
        expected='finance_mcp_revision_changed'
    elif change=='owner':
        await h.db.users.update_one({'id':OWNER},{'$set':{'disabled':True}})
        expected='finance_mcp_owner_inactive'
    else:
        metadata=await replacement_root(h,stored,raw)
        await h.db[finance.STATES].update_one({'_id':OWNER},{'$set':{PAGED:metadata}})
        expected='finance_mcp_record_cursor_invalid'
    assert error(await h.call('records',section='audit',expected_revision=7,limit=2,cursor=cursor))==expected
    assert finance._busy is False


@pytest.mark.asyncio
async def test_root_replaced_at_the_same_revision_during_continuation_is_discarded(h,many_records,monkeypatch):
    stored,raw=many_records
    cursor=trusted_anchor(stored,raw,100000)
    metadata=await replacement_root(h,stored,raw)
    original=finance.bounded_read
    changed=[]
    async def replace_before_fence(collection,query,projection=None,**kwargs):
        if collection.name==finance.STATES and projection=={'revision':1,'owner_id':1} and not changed:
            changed.append(True)
            await h.db[finance.STATES].update_one({'_id':OWNER},{'$set':{PAGED:metadata}})
        return await original(collection,query,projection,**kwargs)
    monkeypatch.setattr(finance,'bounded_read',replace_before_fence)
    assert error(await h.call('records',section='audit',expected_revision=7,limit=2,cursor=cursor))=='finance_mcp_revision_changed'
    assert changed==[True] and finance._busy is False


@pytest.mark.asyncio
async def test_large_continuation_cannot_expand_public_page_or_raw_offset_limits(h,many_records):
    for arguments in ({'limit':51},{'offset':100001}):
        result=await h.call('records',section='audit',expected_revision=7,**arguments)
        assert result['error']['code']==-32602


async def seed(h,monkeypatch):
    state=deepcopy(h.state)
    state['movements']=[]
    state['audit']=[{'action':'balance_saved','after':{'amount':str(i)+'.00'},
        'notes':'private synthetic customer payload '+'x'*800} for i in range(180)]
    stored,pages=prepare(OWNER,initial(OWNER),initial(OWNER),state,5000)
    assert storage_fields(OWNER,stored)['audit']['size'] > 100000
    await h.db[finance.STATES].replace_one({'_id':OWNER},stored)
    await h.db[finance.PAGES].insert_many(pages)
    monkeypatch.setattr(finance,'MAX_BYTES',16384)
    monkeypatch.setenv('JWT_SECRET','synthetic-finance-cursor-test-only-secret-32')
    return stored


@pytest.mark.asyncio
async def test_all_oversized_native_records_page_with_bounded_memory_no_writes(h,monkeypatch):
    await seed(h,monkeypatch)
    before=await records(h.db)
    cursor=None
    received=[]
    while True:
        arguments={'section':'audit','expected_revision':7,'limit':4}
        if cursor:
            arguments['cursor']=cursor
        data=payload(await h.call('records',**arguments))
        assert data['record_order']=='native_storage_order_at_revision'
        assert data['native_read_scope']['decoded_leaf_bytes']<=16384
        assert data['native_read_scope']['whole_root_verified'] is False
        assert data['native_logical_state_verified'] is False
        assert data['page_complete'] is True
        assert 'private synthetic' not in json.dumps(data)
        received.extend(data['records'])
        cursor=data['next_cursor']
        if cursor is None:
            assert data['total_records']==180
            break
        assert data['total_records'] is None
    assert [row['index'] for row in received]==list(range(180))
    assert [row['value']['after']['amount'] for row in received]==[str(i)+'.00' for i in range(180)]
    assert await records(h.db)==before


@pytest.mark.asyncio
async def test_cursor_bound_to_exact_revision_section_owner_and_root(h,monkeypatch):
    await seed(h,monkeypatch)
    first=payload(await h.call('records',section='audit',expected_revision=7,limit=4))
    cursor=first['next_cursor']
    assert error(await h.call('records',section='audit',expected_revision=7,
        limit=4,cursor=cursor[:-1]+('0' if cursor[-1]!='0' else '1'))) == 'finance_mcp_record_cursor_invalid'
    assert error(await h.call('records',section='audit',expected_revision=7,
        limit=4,cursor=cursor,offset=2)) == 'finance_mcp_record_cursor_offset_mismatch'
    await h.db[finance.STATES].update_one({'_id':OWNER},{'$inc':{'revision':1}})
    assert error(await h.call('records',section='audit',expected_revision=7,
        limit=4,cursor=cursor)) == 'finance_mcp_revision_changed'
    assert finance._busy is False


@pytest.mark.asyncio
async def test_corrupt_visited_leaf_fails_closed(h,monkeypatch):
    await seed(h,monkeypatch)
    page=await h.db[finance.PAGES].find_one({'owner_id':OWNER,'path':'audit','kind':'state_leaf_v1','offset':0})
    await h.db[finance.PAGES].update_one({'_id':page['_id']},{'$set':{'data':b'corrupt'}})
    assert error(await h.call('records',section='audit',expected_revision=7,limit=4)) == 'finance_mcp_archive_record_page_invalid'
    assert finance._busy is False


@pytest.mark.asyncio
async def test_streamed_page_retains_final_revision_and_authorization_fence(h,monkeypatch):
    await seed(h,monkeypatch)
    original=finance.bounded_read
    async def change_before_fence(collection,query,projection=None,**kwargs):
        if collection.name==finance.STATES and projection=={'revision':1,'owner_id':1}:
            await h.db[finance.STATES].update_one({'_id':OWNER},{'$inc':{'revision':1}})
        return await original(collection,query,projection,**kwargs)
    monkeypatch.setattr(finance,'bounded_read',change_before_fence)
    assert error(await h.call('records',section='audit',expected_revision=7,limit=4)) == 'finance_mcp_revision_changed'
    assert finance._busy is False
