"""Storage format damage must not erase financial guards or saved coverage."""
from copy import deepcopy
from datetime import date

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pymongo import _csot

import operational_balance_archive as archive
import operational_balance_store as store
import operational_state_pages as pages
from test_operational_balance_overflow_roundtrip import noise


class ReadCollection:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.collection = db.raw[name]

    async def find_one(self, query, projection=None, **kwargs):
        self.db.reads.append((self.name, deepcopy(query), deepcopy(projection), _csot.remaining()))
        # mongomock omits dotted $slice projections. Model that one Mongo
        # operation independently; all ordinary projections use mongomock.
        slices = {key: rule['$slice'] for key, rule in (projection or {}).items()
                  if '.' in key and isinstance(rule, dict) and set(rule) == {'$slice'}}
        columns = ({key: 1 if key in slices else rule for key, rule in projection.items()}
                   if projection is not None else None)
        result = await self.collection.find_one(query, columns, **kwargs)
        if result is not None:
            for path, count in slices.items():
                parent = result
                parts = path.split('.')
                for part in parts[:-1]:
                    parent = parent.get(part, {}) if isinstance(parent, dict) else {}
                if isinstance(parent, dict) and isinstance(parent.get(parts[-1]), list):
                    value = parent[parts[-1]]
                    parent[parts[-1]] = value[:count] if count >= 0 else value[count:]
            if self.name == archive.AUDIT_PAGES:
                self.db.page_paths.append(result['path'])
                assert result['path'] not in self.db.forbidden_paths, 'Unrelated history was fetched'
        return result

    def find(self, *args, **kwargs):
        return self.collection.find(*args, **kwargs)

    def aggregate(self, *args, **kwargs):
        return self.collection.aggregate(*args, **kwargs)


class ReadDatabase:
    def __init__(self):
        self.raw = AsyncMongoMockClient().paged_format
        self.reads, self.page_paths, self.forbidden_paths = [], [], set()

    def __getitem__(self, name):
        return ReadCollection(self, name)

    def __getattr__(self, name):
        return self[name]

    async def seed(self, state, documents=()):
        await self.raw[store.STATES].insert_one(deepcopy(state))
        for row in documents:
            await self.raw[archive.AUDIT_PAGES].insert_one(deepcopy(row))


def history_state():
    state = store.initial('owner')
    state.update(status='active', revision=8, started_at='2026-11-01T00:00:00+03:00')
    state['engine']['salary_days'] = {
        f'salary:employee:2026-11-{day:02d}': {'amount': '1.00', 'currency': 'SAR', 'proof': proof}
        for day, proof in enumerate(noise(30, 300), 1)}
    state['requests'] = {'receipt': {'hash': 'command', 'result': {
        'id': 'paid-once', 'party_type': 'employee', 'party_id': 'employee'}},
        'unrelated': {'proof': ''.join(noise(20))}}
    return state


def encode(state):
    owner = state['owner_id']
    return pages.prepare(owner, store.initial(owner), store.initial(owner), state, 8000)


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', ['manifest', 'guard', 'contradictory_guard'])
@pytest.mark.parametrize('projection', [
    None, {'_id': 0}, {'_id': 0, 'engine.salary_days': 1}, {'_id': 0, 'requests.receipt': 1},
    {'audit': 0}, {'_id': 0, 'owner_id': 0, 'revision': 0, archive.SNAPSHOT: 0, pages.PAGED: 0},
])
async def test_damaged_format_never_becomes_a_legacy_financial_projection(damage, projection):
    head, documents = encode(history_state())
    if damage == 'manifest':
        del head[pages.PAGED]
    elif damage == 'guard':
        del head[archive.SNAPSHOT]
    else:
        head[archive.SNAPSHOT]['paged_operational_state'] = False
    db = ReadDatabase()
    await db.seed(head, documents)
    with pytest.raises(HTTPException) as rejected:
        await pages.read_view(db, {'_id': 'owner', 'owner_id': 'owner'}, projection)
    assert rejected.value.status_code == 503
    assert rejected.value.detail['code'] == 'operational_audit_archive_invalid'
    assert db.page_paths == []
    assert await db.raw[store.STATES].find_one({'_id': 'owner'}) == head


@pytest.mark.asyncio
async def test_missing_manifest_cannot_allow_a_retroactive_salary_contract_change():
    from employees_v2_routes import _assert_salary_history_mutable
    head, documents = encode(history_state())
    for damaged, expected_status in ((False, 409), (True, 503)):
        stored = deepcopy(head)
        if damaged:
            del stored[pages.PAGED]
        db = ReadDatabase()
        await db.seed(stored, documents)
        with pytest.raises(HTTPException) as rejected:
            await _assert_salary_history_mutable(db, 'owner', {'id': 'employee'}, None, date(2026, 11, 1))
        assert rejected.value.status_code == expected_status
        assert await db.raw[store.STATES].find_one({'_id': 'owner'}) == stored


@pytest.mark.asyncio
async def test_missing_manifest_cannot_reclassify_a_committed_payout_as_pending(monkeypatch):
    import operational_workspace_pending as pending
    monkeypatch.setattr(pending, '_payout_identity', lambda row: ('receipt', 'command'))
    row = {'owner_id': 'owner', 'command': {'party_type': 'employee', 'party_id': 'employee'}}
    head, documents = encode(history_state())
    db = ReadDatabase()
    await db.seed(head, documents)
    assert (await pending._payout_resolution(db, row))['status'] == 'saved'
    await db.raw[store.STATES].update_one({'_id': 'owner'}, {'$unset': {pages.PAGED: ''}})
    with pytest.raises(HTTPException) as rejected:
        await pending._payout_resolution(db, row)
    assert rejected.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize('projection', [
    None, {'_id': 0}, {'_id': 1}, {'_id': 0, 'engine.absent.child': 1},
    {'_id': 0, 'engine.salary_days': 1}, {'_id': 0, archive.SNAPSHOT: 1},
    {'_id': 0, archive.SNAPSHOT + '.sha256': 1},
    {'_id': 0, archive.SNAPSHOT + '.version': 1},
    {'_id': 0, 'owner_id': 0, 'revision': 0, archive.SNAPSHOT: 0, pages.PAGED: 0, 'requests': 0},
    {'engine.salary_days': 0},
])
async def test_legacy_projection_shape_and_packet_bytes_are_unchanged(projection):
    state = history_state()
    state['engine']['facts'] = {'fact': {'amount': '1.00'}}
    stored = archive.compact_financial_snapshot(state, 200_000)
    db = ReadDatabase()
    await db.seed(stored)
    expected = await db.raw[store.STATES].find_one({'_id': 'owner'}, deepcopy(projection))
    actual = await pages.read_view(db, {'_id': 'owner', 'owner_id': 'owner'}, projection)
    assert actual == expected
    assert db.page_paths == []
    for _, _, columns, _ in db.reads:
        if columns and archive.SNAPSHOT in columns:
            assert not any(key.startswith(archive.SNAPSHOT + '.') for key in columns)
    if projection == {'_id': 1}:
        assert len(db.reads) == 1 and db.reads[0][2] == projection


@pytest.mark.asyncio
async def test_scalar_fences_need_no_archive_or_format_capability():
    head, documents = encode(history_state())
    del head[pages.PAGED]
    db = ReadDatabase()
    await db.seed(head, documents)
    projection = {'_id': 0, 'status': 1, 'revision': 1}
    assert await pages.read_view(db, {'_id': 'owner', 'owner_id': 'owner'}, projection) == {
        'status': 'active', 'revision': 8}
    assert db.reads[0][2] == projection and db.page_paths == []


@pytest.mark.asyncio
async def test_excluded_format_header_cannot_be_joined_to_a_different_revision(monkeypatch):
    head, documents = encode(history_state())
    db = ReadDatabase()
    await db.seed(head, documents)
    original = ReadCollection.find_one
    async def change_after_read(collection, query, projection=None, **kwargs):
        result = await original(collection, query, projection, **kwargs)
        if collection.name == store.STATES and projection.get(archive.SNAPSHOT) == 0:
            await db.raw[store.STATES].update_one({'_id': 'owner'}, {'$inc': {'revision': 1}})
        return result
    monkeypatch.setattr(ReadCollection, 'find_one', change_after_read)
    with pytest.raises(HTTPException) as rejected:
        await pages.read_view(db, {'_id': 'owner', 'owner_id': 'owner'},
                              {archive.SNAPSHOT: 0, 'owner_id': 0, 'revision': 0})
    assert rejected.value.status_code == 503 and db.page_paths == []
    assert db.reads[-1][1]['revision'] == head['revision']


@pytest.mark.asyncio
@pytest.mark.parametrize('value,count,expected', [
    ([1, 2, 3], 2, [1, 2]), ([1, 2, 3], -2, [2, 3]), ([1, 2, 3], 0, []),
    ({'malformed': True}, 2, {'malformed': True}),
])
async def test_nested_slice_keeps_its_bound_and_exposes_invalid_types_to_schema_validation(value, count, expected):
    state = store.initial('owner')
    state['engine']['coverage'] = {'rows': value, 'private': ''.join(noise(15))}
    head, documents = encode(state)
    projection = {'_id': 0, 'status': 1, 'engine.coverage.rows': {'$slice': count}}
    for stored, docs in ((state, []), (head, documents)):
        db = ReadDatabase()
        await db.seed(stored, docs)
        assert await pages.read_view(db, {'_id': 'owner', 'owner_id': 'owner'}, projection) == {
            'status': 'draft', 'engine': {'coverage': {'rows': expected}}}


def coverage_state():
    from operational_entity_freshness import FIELD, build_coverage
    from test_operational_balance_freshness import OWNER, at
    state = store.initial(OWNER)
    state.update(status='active', revision=7, started_at='2026-11-20T00:00:00+03:00')
    state['engine'] = {'as_of': at(30)}
    rows = [{'entity_type': 'ad_account', 'entity_id': f'snap-{i}', 'currency': 'SAR',
             'timezone': 'Asia/Riyadh', 'label': f'Account {i}', 'source_available': True}
            for i in range(20)]
    catalog = {'schema_version': 1, 'owner_id': OWNER, 'complete': True,
               'total_entities': len(rows), 'rows': rows}
    state['engine'][FIELD] = build_coverage(state, {'automatic_source_entities': catalog}, at(30))
    state['engine'][FIELD]['untrusted_private_payload'] = 'never-return-this'
    state['requests'] = {'old': {'proof': ''.join(noise(30))}}
    state['revision'] = 8
    return state


@pytest.mark.asyncio
async def test_paged_freshness_retains_known_gaps_and_only_reads_coverage_under_its_deadline(monkeypatch):
    import operational_balance_freshness as health
    import operational_source_freshness as source_health
    from operational_entity_freshness import FIELD
    from test_operational_balance_freshness import NOW, OWNER, sources
    async def read_sources(*args, **kwargs):
        return sources()
    monkeypatch.setattr(source_health, 'read_source_freshness', read_sources)
    state = coverage_state()
    head, documents = encode(state)
    assert 'engine.' + FIELD in head[pages.PAGED]['fields'] and 'requests' in head[pages.PAGED]['fields']
    inline = ReadDatabase()
    await inline.seed(state)
    expected = await health.read_freshness(inline, OWNER, OWNER, now=NOW)
    assert expected['freshness']['state'] == 'stale' and len(expected['entity_coverage']['rows']) == 20
    paged = ReadDatabase()
    paged.forbidden_paths.add('requests')
    await paged.seed(head, documents)
    actual = await health.read_freshness(paged, OWNER, OWNER, now=NOW)
    assert actual == expected and 'never-return-this' not in str(actual)
    assert set(paged.page_paths) == {'engine.' + FIELD}
    page_reads = [row for row in paged.reads if row[0] == archive.AUDIT_PAGES]
    assert page_reads and all(0 < remaining <= 1.5 for _, _, _, remaining in page_reads)
    assert await paged.raw[store.STATES].find_one({'_id': OWNER}) == head


@pytest.mark.asyncio
async def test_paged_freshness_keeps_explicit_row_cap_and_does_not_hide_malformed_rows():
    import operational_balance_freshness as health
    from operational_entity_freshness import FIELD, MAX_ENTITIES
    from test_operational_balance_freshness import OWNER
    state = coverage_state()
    state['engine'][FIELD]['rows'] *= 20
    head, documents = encode(state)
    db = ReadDatabase()
    db.forbidden_paths.add('requests')
    await db.seed(head, documents)
    result = await pages.read_view(db, {'_id': OWNER, 'owner_id': OWNER}, health._HEADER)
    assert len(result['engine'][FIELD]['rows']) == MAX_ENTITIES + 1
    assert 'untrusted_private_payload' not in result['engine'][FIELD]


@pytest.mark.asyncio
async def test_a_slice_still_verifies_the_complete_coverage_payload():
    import operational_balance_freshness as health
    from operational_entity_freshness import FIELD
    from test_operational_balance_freshness import OWNER
    state = coverage_state()
    state['engine'][FIELD]['rows'] *= 20
    head, documents = encode(state)
    db = ReadDatabase()
    db.forbidden_paths.add('requests')
    await db.seed(head, documents)
    tail = max((row for row in documents if row.get('path') == 'engine.' + FIELD
                and row.get('kind') == 'state_leaf_v1'), key=lambda row: row['offset'])
    await db.raw[archive.AUDIT_PAGES].update_one({'_id': tail['_id']}, {'$set': {'data': b'damaged tail'}})
    with pytest.raises(HTTPException) as rejected:
        await pages.read_view(db, {'_id': OWNER, 'owner_id': OWNER}, health._HEADER)
    assert rejected.value.status_code == 503


@pytest.mark.asyncio
async def test_cursor_hydration_requires_format_and_preserves_the_original_projection():
    state = history_state()
    head, documents = encode(state)
    db = ReadDatabase()
    await db.seed(head, documents)
    projection = {'_id': 0, 'requests.receipt': 1}
    columns = pages.format_projection(projection)
    stored = await db[store.STATES].find_one({'_id': 'owner', 'owner_id': 'owner'}, columns)
    expected = {'requests': {'receipt': state['requests']['receipt']}}
    assert await pages.hydrate_view(db, 'owner', stored, projection=projection) == expected
    del stored[pages.PAGED]
    with pytest.raises(HTTPException) as rejected:
        await pages.hydrate_view(db, 'owner', stored, projection=projection)
    assert rejected.value.status_code == 503


@pytest.mark.asyncio
async def test_inventory_projection_rejects_missing_manifest_instead_of_returning_no_purchases():
    from test_web_extra_pages import fixture, resource
    db, _, client = await fixture([('extra.inventory_purchases', 'read')],
                                 [resource('supplier', 'supplier', 'own')])
    state = store.initial('owner')
    state['inventory_purchases'] = [{'id': str(i), 'supplier_id': 'supplier', 'actor_id': 'staff',
                                    'invoice_number': str(i), 'proof': text} for i, text in enumerate(noise(15))]
    head, documents = encode(state)
    assert 'inventory_purchases' in head[pages.PAGED]['fields']
    del head[pages.PAGED]
    await db[store.STATES].insert_one(head)
    async with client:
        response = await client.get('extra.inventory_purchases')
    assert response.status_code == 503
    assert response.json()['detail']['code'] == 'operational_audit_archive_invalid'


@pytest.mark.asyncio
async def test_statement_history_rejects_missing_manifest_instead_of_losing_saved_review():
    from test_provider_statement_employee_access import setup, grant, MOBILE, STAFF
    from test_operational_balance_statement_reconciliation import document, RECONCILIATION, STATEMENTS
    db, client = await setup()
    doc = document()
    await db[STATEMENTS].insert_one(doc)
    state = await db[store.STATES].find_one({'_id': 'owner'})
    state[RECONCILIATION] = {'statement_summaries': {doc['id']: {
        'counts': {'matched': 1, 'missing': 0, 'different': 0, 'blocked': 0}}}, 'padding': ''.join(noise(20))}
    head, documents = encode(state)
    del head[pages.PAGED]
    await db[store.STATES].replace_one({'_id': 'owner'}, head)
    async with client:
        assert (await grant(client, 'read'))[0].status_code == 200
        response = await client.get(MOBILE, headers=STAFF)
    assert response.status_code == 503
    assert response.json()['detail']['code'] == 'operational_audit_archive_invalid'
