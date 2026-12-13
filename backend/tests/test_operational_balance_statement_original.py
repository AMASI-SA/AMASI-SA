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
@pytest.mark.parametrize('borrow', [False, True])
async def test_shared_statement_grant_cannot_acquire_owner_original_export(borrow):
    from test_provider_statement_employee_access import setup, grant, STAFF
    db, client = await setup()
    raw, doc = await seed(db)
    async with client:
        granted, _ = await grant(client, 'read')
        assert granted.status_code == 200, granted.text
        before = await snapshot(db)
        headers = {**STAFF, **({'X-Borrow': '1'} if borrow else {})}
        response = await client.get(url(doc), params=params(doc), headers=headers)
        assert response.status_code == 403, response.text
        assert raw not in response.content
        assert await snapshot(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['wrong_hash', 'wrong_session', 'missing_original',
                                  'duplicate_original', 'bytes', 'bytes_same_size', 'size', 'original_link', 'metadata'])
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
    elif change == 'bytes_same_size':
        await db.accounting_source_files.update_one(blob, {'$set': {'content': b'X' * len(raw)}})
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


@pytest.mark.asyncio
async def test_paypal_csv_download_preserves_exact_original_encoding_and_attachment_type():
    from test_operational_paypal_activity_csv import csv_body
    raw = csv_body(['11/27/2026,12:00,GMT,Synthetic,Payment,Completed,USD,100.00,-3.00,97.00,SYNTHETIC-TX,,'])
    db, client = await client_for()
    raw, doc = await seed(db, raw=raw, filename='paypal.csv')
    before = await snapshot(db)
    async with client:
        response = await client.get(url(doc), params=params(doc))
    assert response.status_code == 200, response.text
    assert response.content == raw
    assert response.headers['content-type'].startswith('text/csv')
    assert response.headers['content-disposition'].endswith('paypal.csv')
    assert await snapshot(db) == before


@pytest.mark.asyncio
async def test_declared_oversize_original_is_refused_without_exposing_bytes():
    from operational_provider_statement_intake import MAX_FILE_BYTES
    db, client = await client_for()
    raw, doc = await seed(db)
    await db.accounting_source_files.update_one({'user_id': 'owner'}, {'$set': {'size': MAX_FILE_BYTES + 1}})
    before = await snapshot(db)
    async with client:
        response = await client.get(url(doc), params=params(doc))
    assert response.status_code == 409, response.text
    assert raw not in response.content
    assert await snapshot(db) == before


@pytest.mark.asyncio
async def test_real_mongo_original_read_scopes_and_full_record_preservation():
    """Real Motor/BSON/cursor behavior; CI supplies an isolated Mongo8 replica set."""
    import os
    from uuid import uuid4
    from urllib.parse import urlsplit
    import httpx
    from fastapi import FastAPI
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.monitoring import CommandListener
    from operational_balance_routes import make_operational_balance_router
    from operational_balance_store import STATES
    from test_operational_balance_statement_reconciliation import saved_state

    uri = os.environ.get('OPERATIONAL_TEST_MONGO_URI')
    if not uri:
        pytest.skip('Set OPERATIONAL_TEST_MONGO_URI to an isolated loopback Mongo8 replica set')
    assert urlsplit(uri).hostname in ('127.0.0.1', 'localhost', '::1'), 'Isolated loopback fixture required'
    class SourceReads(CommandListener):
        def __init__(self):
            self.projections = []

        def started(self, event):
            if event.command_name == 'find' and event.command.get('find') == 'accounting_source_files':
                self.projections.append(dict(event.command.get('projection', {})))

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    observed = SourceReads()
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000, event_listeners=[observed])
    db = mongo['statement_original_' + uuid4().hex]
    try:
        await db.users.insert_many([{'id': 'owner', 'role': 'owner', 'is_active': True},
                                   {'id': 'other', 'role': 'owner', 'is_active': True}])
        await db[STATES].insert_one(saved_state())
        raw, doc = await seed(db)
        _, foreign = await seed(db, owner='other', raw=raw)
        app = FastAPI()

        async def principal():
            return {'id': 'owner'}

        app.include_router(make_operational_balance_router(db, principal), prefix='/api')
        before = await snapshot(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            response = await client.get(url(doc), params=params(doc))
            assert response.status_code == 200, response.text
            assert response.content == raw
            assert response.headers['x-content-sha256'] == sha256(raw).hexdigest()
            assert (await client.get(url(foreign), params=params(doc))).status_code == 404
            assert await snapshot(db) == before
            from operational_provider_statement_intake import MAX_FILE_BYTES
            await db.accounting_source_files.update_one({'user_id': 'owner'},
                                                       {'$set': {'size': MAX_FILE_BYTES + 1}})
            observed.projections.clear()
            refused = await client.get(url(doc), params=params(doc))
            assert refused.status_code == 409 and raw not in refused.content
            assert observed.projections and all(not p.get('content') for p in observed.projections)
            await db.accounting_source_files.update_one({'user_id': 'owner'},
                                                       {'$set': {'size': len(raw), 'content': b'X' * len(raw)}})
            refused = await client.get(url(doc), params=params(doc))
            assert refused.status_code == 409 and raw not in refused.content
    finally:
        mongo.close()
