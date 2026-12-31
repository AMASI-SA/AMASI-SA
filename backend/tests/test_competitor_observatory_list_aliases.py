"""One approved category slash alias, with original identity and proof retained."""
from copy import deepcopy
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.result_validation import RemoteEvidenceError, validate_remote_result
from competitor_observatory import service as service_module
from competitor_observatory.service import ObservatoryService, SOURCES, SNAPSHOTS
from test_competitor_observatory_remote_validation import CONFIG, capture


def alias_config():
    config = deepcopy(CONFIG)
    config['profiles'][0]['list_paths'] = ['/category/[A-Za-z0-9]+/?']
    return config


def observed(url, *, preview=False):
    result = capture(category=True)
    result.update(url=url, profile_id='fixture', scope='Synthetic category', scope_kind='category',
                  source_values=['101'], sort='best_selling', suggested_sources=[])
    if preview:
        result['sample'] = result.pop('products')[:6]
        result['evidence']['observation_facts']['end_reason'] = 'preview_only'
    return result


def source(url):
    return {'url': url, 'profile_id': 'fixture', 'scope_kind': 'category',
            'source_values': ['101'], 'sort': 'best_selling'}


@pytest.mark.parametrize('slash', ['', '/'])
@pytest.mark.parametrize('kind', ['preview', 'collection'])
def test_single_category_slash_alias_keeps_requested_identity_and_actual_document(slash, kind):
    requested = f'https://shop.example/category/one{slash}?sort=bestSell'
    actual = f'https://shop.example/category/one{"" if slash else "/"}?sort=bestSell'
    result = validate_remote_result(kind, observed(actual, preview=kind == 'preview'), source(requested), alias_config())
    assert result['url'] == requested
    assert result['evidence']['document_url'] == actual
    assert result['sort_verified'] is True
    assert result['evidence']['exhausted'] is (kind == 'collection')


@pytest.mark.parametrize('actual', [
    'https://other.example/category/one/?sort=bestSell',
    'https://shop.example/category/two/?sort=bestSell',
    'https://shop.example/category/one/?sort=ourSuggest',
    'https://shop.example/category/one/?sort=bestSell&filter=new',
    'https://shop.example/category/one/?sort_by=bestSell',
    'https://shop.example/category/one//?sort=bestSell',
    'https://shop.example/category/one/?sort=bestSell&sort=bestSell',
])
def test_category_alias_never_accepts_changed_destination_or_query(actual):
    with pytest.raises(RemoteEvidenceError):
        validate_remote_result('collection', observed(actual),
                               source('https://shop.example/category/one?sort=bestSell'), alias_config())


def test_alias_requires_both_spellings_in_the_same_profile_and_the_original_scope_pin():
    requested, actual = 'https://shop.example/category/one?sort=bestSell', 'https://shop.example/category/one/?sort=bestSell'
    config = alias_config()
    config['profiles'][0]['list_paths'] = ['/category/[A-Za-z0-9]+']
    with pytest.raises(RemoteEvidenceError):
        validate_remote_result('collection', observed(actual), source(requested), config)
    other = deepcopy(config['profiles'][0])
    other.update(id='other-profile', list_paths=['/category/[A-Za-z0-9]+/'])
    config['profiles'].append(other)
    with pytest.raises(RemoteEvidenceError):
        validate_remote_result('collection', observed(actual), source(requested), config)
    with pytest.raises(RemoteEvidenceError, match='remote_scope_unverified'):
        validate_remote_result('collection', observed(actual), {**source(requested), 'source_values': ['202']}, alias_config())


class VerifiedProducer:
    def __init__(self):
        self.document_url = None
        self.calls = 0

    async def preview_source(self, url, config):
        return validate_remote_result('preview', observed(self.document_url or url, preview=True), source(url), config)

    async def collect_source(self, definition, config):
        self.calls += 1
        result = observed(self.document_url or definition['url'])
        result['products'][0]['price'] = 100 + self.calls
        return validate_remote_result('collection', result, definition, config)


@pytest.mark.asyncio
@pytest.mark.parametrize('slash', ['', '/'])
async def test_preview_resave_opposite_spelling_and_collection_preserve_source_history(slash, monkeypatch):
    db = AsyncMongoMockClient().alias_lifecycle
    producer = VerifiedProducer()
    service = ObservatoryService(db, producer, alias_config())
    first_url = f'https://shop.example/category/one{slash}?sort=bestSell'
    alternate = f'https://shop.example/category/one{"" if slash else "/"}?sort=bestSell'
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(service_module, '_now', lambda: now)
    saved = await service.save_source('owner', {'url': first_url})
    run = await service.queue_run('owner', saved['id'], slot=now.isoformat(), now=now)
    assert (await service.process_run('owner', run['id'], now=now))['status'] == 'succeeded'
    before = await service.report('owner', source_id=saved['id'])
    producer.document_url = alternate
    assert (await service.preview('owner', first_url))['url'] == first_url
    updated = await service.save_source('owner', {'url': alternate}, saved['id'])
    duplicate = await service.save_source('owner', {'url': alternate})
    for current in (updated, duplicate):
        assert (current['id'], current['url'], current['definition_key']) == (saved['id'], first_url, saved['definition_key'])
    assert await db[SOURCES].count_documents({'user_id': 'owner'}) == 1
    unchanged = await service.report('owner', source_id=saved['id'])
    assert unchanged['comparison']['current_at'] == before['comparison']['current_at']
    later = now + timedelta(hours=8)
    monkeypatch.setattr(service_module, '_now', lambda: later)
    second = await service.queue_run('owner', saved['id'], slot=later.isoformat(), now=later)
    assert (await service.process_run('owner', second['id'], now=later))['status'] == 'succeeded'
    rows = await db[SNAPSHOTS].find({'user_id': 'owner', 'qualified': True}).to_list(10)
    assert len(rows) == 2 and {row['definition_key'] for row in rows} == {saved['definition_key']}
    assert (await service.report('owner', source_id=saved['id']))['comparison']['baseline_only'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('second_slash', [False, True])
async def test_first_opposite_spelling_inserts_race_without_overwriting_the_winning_identity(monkeypatch, second_slash):
    db = AsyncMongoMockClient().alias_race
    service = ObservatoryService(db, VerifiedProducer(), alias_config())
    original = service._write_source
    arrived, release = 0, asyncio.Event()
    ticks = iter(datetime(2026, 12, 31, 12, tzinfo=timezone.utc) + timedelta(seconds=i) for i in range(10))
    monkeypatch.setattr(service_module, '_now', lambda: next(ticks))

    async def both_previews_finished(*args, **kwargs):
        nonlocal arrived
        arrived += 1
        if arrived == 2:
            release.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, '_write_source', both_previews_finished)
    plain, slash = 'https://shop.example/category/one?sort=bestSell', 'https://shop.example/category/one/?sort=bestSell'
    results = await asyncio.wait_for(asyncio.gather(*(service.save_source('owner', {'url': url}) for url in (plain, slash if second_slash else plain))), 5)
    assert results[0]['id'] == results[1]['id']
    assert results[0]['url'] == results[1]['url']
    assert results[0]['definition_key'] == results[1]['definition_key']
    assert results[0]['definition_started_at'] == results[1]['definition_started_at']
    assert await db[SOURCES].count_documents({'user_id': 'owner'}) == 1


@pytest.mark.asyncio
async def test_alias_cannot_replace_the_observed_category_pin_of_an_existing_source():
    db = AsyncMongoMockClient().alias_scope
    producer = VerifiedProducer()
    service = ObservatoryService(db, producer, alias_config())
    saved = await service.save_source('owner', {'url': 'https://shop.example/category/one?sort=bestSell'})
    await db[SOURCES].update_one({'id': saved['id']}, {'$set': {'source_values': ['202']}})
    from competitor_observatory.service import ObservatoryError
    with pytest.raises(ObservatoryError, match='source_scope_changed'):
        await service.save_source('owner', {'url': 'https://shop.example/category/one/?sort=bestSell'})
    assert await db[SOURCES].count_documents({'user_id': 'owner'}) == 1
    assert (await db[SOURCES].find_one({'id': saved['id']}))['source_values'] == ['202']
