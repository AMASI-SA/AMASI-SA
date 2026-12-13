"""Private original-byte downloads; synthetic files, no financial posting."""
from copy import deepcopy
from hashlib import sha256
from urllib.parse import quote

import pytest

from accounting_source_files import preserve_original
from operational_balance_store import digest
from operational_provider_statement_intake import normalize_statement
from operational_provider_statement_reconciliation import STATEMENTS, statement_document
from test_operational_balance_statement_intake import content, workbook
from test_operational_balance_statement_reconciliation import client_for, STAMP


BASE = '/api/operational-balances/provider-statements'


async def seed(db, *, owner='owner', raw=None, filename='original.xlsx'):
    raw = raw or content(workbook())
    doc = statement_document(owner, owner, filename, normalize_statement(raw), STAMP)
    await db[STATEMENTS].insert_one(deepcopy(doc))
    await preserve_original(db, owner, doc['original_file_id'], raw)
    return raw, doc


def url(doc):
    return BASE + '/' + doc['id'] + '/original'


def params(doc, owner='owner'):
    return {'expected_file_hash': doc['statement']['file_hash'],
            'expected_session_scope': digest([owner, owner])}


async def snapshot(db):
    return {name: await db[name].find({}).to_list(None)
            for name in sorted(await db.list_collection_names())}


@pytest.mark.asyncio
async def test_owner_download_is_exact_original_and_changes_no_saved_record():
    db, client = await client_for()
    raw, doc = await seed(db, filename='../folder/كشف المصدر.xlsx')
    before = await snapshot(db)
    async with client:
        result = await client.get(url(doc), params=params(doc))
    assert result.status_code == 200, result.text
    assert result.content == raw
    assert result.headers['x-content-sha256'] == sha256(raw).hexdigest()
    assert result.headers['x-mezan-session-scope'] == digest(['owner', 'owner'])
    assert result.headers['content-type'] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    assert result.headers['content-disposition'] == "attachment; filename*=UTF-8''" + quote('كشف المصدر.xlsx', safe='')
    assert result.headers['cache-control'] == 'private, no-store'
    assert result.headers['x-content-type-options'] == 'nosniff'
    assert await snapshot(db) == before


@pytest.mark.asyncio
async def test_review_only_source_download_does_not_reinterpret_or_approve_it():
    wb = workbook(headers=['Order ID', 'Net bill amount', 'Total deduction for EMKAN'],
                  rows=[['synthetic-provider-uuid', 100, 3.45]])
    raw = content(wb)
    db, client = await client_for()
    raw, doc = await seed(db, raw=raw)
    assert doc['statement']['provider'] == 'emkan'
    assert doc['statement']['rows'][0]['event_type'] == 'unsupported'
    before = await snapshot(db)
    async with client:
        response = await client.get(url(doc), params=params(doc))
    assert response.status_code == 200, response.text
    assert response.content == raw
    assert await snapshot(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('actor', ['other', 'staff'])
async def test_original_cannot_cross_owner_or_employee_boundary(actor):
    db, client = await client_for()
    raw, doc = await seed(db)
    async with client:
        response = await client.get(url(doc), params=params(doc), headers={'X-Test-User': actor})
    assert response.status_code in (403, 404)
    assert raw not in response.content


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['wrong_hash', 'wrong_session', 'missing_original',
                                  'duplicate_original', 'bytes', 'size', 'original_link', 'metadata'])
async def test_missing_changed_or_ambiguous_original_never_returns_bytes(change):
    db, client = await client_for()
    raw, doc = await seed(db)
    query = params(doc)
    blob = {'user_id': 'owner', 'file_id': doc['original_file_id']}
    if change == 'wrong_hash':
        query['expected_file_hash'] = 'a' * 64
    elif change == 'wrong_session':
        query['expected_session_scope'] = digest(['other', 'other'])
    elif change == 'missing_original':
        await db.accounting_source_files.delete_many(blob)
    elif change == 'duplicate_original':
        other = await db.accounting_source_files.find_one(blob)
        other['_id'] = 'synthetic-conflicting-original'
        await db.accounting_source_files.insert_one(other)
    elif change == 'bytes':
        await db.accounting_source_files.update_one(blob, {'$set': {'content': b'changed'}})
    elif change == 'size':
        await db.accounting_source_files.update_one(blob, {'$set': {'size': True}})
    elif change == 'original_link':
        await db[STATEMENTS].update_one({'_id': doc['id']}, {'$set': {'original_file_id': 'some-other-file'}})
    elif change == 'metadata':
        await db[STATEMENTS].update_one({'_id': doc['id']}, {'$set': {'metadata.file_hash': 'b' * 64}})
    before = await snapshot(db)
    async with client:
        response = await client.get(url(doc), params=query)
    assert response.status_code in (403, 404, 409), response.text
    assert response.headers.get('x-content-sha256') is None
    assert raw not in response.content
    assert await snapshot(db) == before


@pytest.mark.asyncio
async def test_scope_is_rechecked_after_original_read(monkeypatch):
    import operational_statement_original as original
    db, client = await client_for()
    raw, doc = await seed(db)
    read_original = original.original_for_statement

    async def revoke_after_read(*args, **kwargs):
        result = await read_original(*args, **kwargs)
        await db.users.update_one({'id': 'owner'}, {'$set': {'disabled': True}})
        return result

    monkeypatch.setattr(original, 'original_for_statement', revoke_after_read)
    async with client:
        response = await client.get(url(doc), params=params(doc))
    assert response.status_code == 403, response.text
    assert raw not in response.content


@pytest.mark.asyncio
async def test_original_does_not_require_or_load_the_financial_aggregate(monkeypatch):
    import operational_provider_statement_reconciliation as reconciliation
    db, client = await client_for()
    raw, doc = await seed(db)

    async def forbidden(*args, **kwargs):
        raise AssertionError('An original download must not hydrate or reconcile financial state')

    monkeypatch.setattr(reconciliation, 'read', forbidden)
    async with client:
        response = await client.get(url(doc), params=params(doc))
    assert response.status_code == 200, response.text
    assert response.content == raw
