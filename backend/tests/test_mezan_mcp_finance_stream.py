"""Oversized native roots stay pageable under the original admission budget."""
from copy import deepcopy
import json

import pytest

from mezan_mcp import finance_read as finance
from operational_balance_store import initial
from operational_state_pages import prepare, storage_fields
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import OWNER, h, payload, error, records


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
