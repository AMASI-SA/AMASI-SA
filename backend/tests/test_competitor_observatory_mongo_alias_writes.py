"""Original native routes/policy and real Mongo; only the preview producer is synthetic.

These storage races do not consume browser-preview permits or change their TTL.
The full preview transport remains covered by the HTTPS lifecycle cases.
"""
import asyncio
import json
from datetime import timezone

import pytest

from competitor_observatory.result_validation import validate_remote_result
from competitor_observatory.config_store import load_runtime_configuration
from competitor_observatory.service import ObservatoryService, SOURCES, SNAPSHOTS
from tests.test_competitor_observatory_mongo_https_worker import (
    BASE, category_observation, https_cluster, worker_config,
)


URLS = {name: f'https://shop.example/category/{name}?sort=bestSell' for name in ('one', 'two', 'three')}


def opposite(url):
    return url.replace('?sort=', '/?sort=') if '/?sort=' not in url else url.replace('/?sort=', '?sort=')


async def configure(h, browser, monkeypatch):
    config = worker_config()
    config['profiles'][0]['list_paths'].append('/category/[A-Za-z0-9]+/?')
    config['profiles'][0]['sources'] = [
        {'url': url, 'scope': 'Synthetic category', 'sort': 'best_selling'} for url in URLS.values()]
    await h.approve(browser, config=config)

    async def verified_fixture_preview(self, owner, url, *, request_key=None):
        definition = {'url': url, 'profile_id': 'fixture', 'scope_kind': 'category',
                      'source_values': ['101'], 'sort': 'best_selling'}
        return validate_remote_result('preview', category_observation(url, preview=True), definition, self.config)

    monkeypatch.setattr(ObservatoryService, 'preview', verified_fixture_preview)


async def save(h, browser, url, source=None):
    path = BASE + '/sources' + (f'/{source["id"]}' if source else '')
    return await browser.request('PATCH' if source else 'POST', path, headers=h.native(), json={'url': url})


async def seed_original_archive(h, browser, source):
    """Publish synthetic history through the original owner archive routes."""
    stamp = (await h.db.command('hello'))['localTime'].replace(tzinfo=timezone.utc).isoformat()
    raw = validate_remote_result('collection', category_observation(source['url']), source,
                                await load_runtime_configuration(h.db, 'owner-a'))
    archive = {'schema_version': 1, 'snapshots': [{
        'source_id': source['id'], 'definition_key': source['definition_key'], 'captured_at': stamp,
        'products': raw['products'], 'evidence': raw['evidence'], 'sort': 'best_selling',
        'complete': True, 'sort_verified': True}]}
    preview = await browser.post(BASE + '/archive/preview', headers=h.native(), json={'archive': archive})
    assert preview.status_code == 200 and preview.json()['snapshot_count'] == 1, preview.text
    imported = await browser.post(BASE + '/archive/import', headers=h.native(),
                                  json={'preview_token': preview.json()['preview_token']})
    assert imported.status_code == 200 and imported.json()['imported_count'] == 1, imported.text


@pytest.mark.asyncio
@pytest.mark.parametrize('recreate_slash', [False, True])
async def test_actual_mongo_recreate_previous_destination_after_edit_keeps_separate_history(
        https_cluster, monkeypatch, record_testsuite_property, recreate_slash):
    h = https_cluster
    async with h.browser() as browser:
        await configure(h, browser, monkeypatch)
        response = await save(h, browser, URLS['one'])
        assert response.status_code == 201, response.text
        first = response.json()
        await seed_original_archive(h, browser, first)
        changed = await save(h, browser, URLS['two'], first)
        assert changed.status_code == 200 and changed.json()['id'] == first['id'], changed.text
        moved = changed.json()
        await seed_original_archive(h, browser, moved)
        before = await h.db[SOURCES].find_one({'user_id': 'owner-a', 'id': moved['id']})
        requested = opposite(URLS['one']) if recreate_slash else URLS['one']
        recreated = await save(h, browser, requested)
        record_testsuite_property('observatory_recreate_after_edit_' + str(recreate_slash), json.dumps({
            'HTTP_status': recreated.status_code, 'active_policy_epoch': before['remote_config_epoch'],
            'moved_record_unchanged': await h.db[SOURCES].find_one({'_id': before['_id']}) == before}))
        assert recreated.status_code == 201, recreated.text
        fresh = recreated.json()
        assert fresh['id'] != moved['id'] and fresh['url'] == requested
        assert await h.db[SOURCES].find_one({'_id': before['_id']}) == before
        empty = await browser.get(BASE + '/report', headers=h.native(), params={'source_id': fresh['id']})
        assert empty.status_code == 200 and empty.json()['products'] == [], empty.text
        await seed_original_archive(h, browser, fresh)
        alias = await save(h, browser, opposite(requested))
        assert alias.status_code == 201 and alias.json()['id'] == fresh['id'], alias.text
        assert alias.json()['url'] == requested
        assert await h.db[SOURCES].count_documents({'user_id': 'owner-a'}) == 2
        for source in (moved, fresh):
            report = await browser.get(BASE + '/report', headers=h.native(), params={'source_id': source['id']})
            assert report.status_code == 200 and report.json()['comparison']['baseline_only'] is True, report.text
            assert len(report.json()['products']) == 35
            assert all(p['previous_rank'] is None and p['delta_rank'] is None for p in report.json()['products'])
        assert await h.db[SNAPSHOTS].count_documents({'source_id': moved['id']}) == 2
        assert await h.db[SNAPSHOTS].count_documents({'source_id': fresh['id']}) == 1
        assert await h.db[SOURCES].find_one({'_id': before['_id']}) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('second_operation', ['create', 'patch'])
@pytest.mark.parametrize('first_writer', [0, 1])
async def test_actual_mongo_edit_destination_races_after_both_reads_keep_one_destination(
        https_cluster, monkeypatch, record_testsuite_property, second_operation, first_writer):
    h = https_cluster
    async with h.browser() as browser:
        await configure(h, browser, monkeypatch)
        left_response = await save(h, browser, URLS['one'])
        assert left_response.status_code == 201, left_response.text
        left = left_response.json()
        await seed_original_archive(h, browser, left)
        right = None
        if second_operation == 'patch':
            right_response = await save(h, browser, URLS['two'])
            assert right_response.status_code == 201, right_response.text
            right = right_response.json()
            await seed_original_archive(h, browser, right)
        originals = {s['id']: await h.db[SOURCES].find_one({'id': s['id'], 'user_id': 'owner-a'})
                     for s in (left, right) if s}
        target = [URLS['three'], opposite(URLS['three'])]
        original_write = ObservatoryService._write_source
        both, first_finished = asyncio.Event(), asyncio.Event()
        arrived, order = 0, []

        async def after_both_prechecks(self, owner, query, mutation, *, upsert=False):
            nonlocal arrived
            url = mutation.get('$set', {}).get('url')
            if url not in target:
                return await original_write(self, owner, query, mutation, upsert=upsert)
            index = target.index(url)
            arrived += 1
            if arrived == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 5)
            if index != first_writer:
                await asyncio.wait_for(first_finished.wait(), 5)
            order.append(index)
            try:
                # The actual Mongo-backed native policy acquire/write/release
                # stays untouched; only request timing is controlled here.
                return await original_write(self, owner, query, mutation, upsert=upsert)
            finally:
                if index == first_writer:
                    first_finished.set()

        monkeypatch.setattr(ObservatoryService, '_write_source', after_both_prechecks)
        responses = await asyncio.wait_for(asyncio.gather(
            save(h, browser, target[0], left), save(h, browser, target[1], right)), 10)
        rows = await h.db[SOURCES].find({'user_id': 'owner-a', 'url': {'$in': target}}).to_list(3)
        record_testsuite_property(f'observatory_destination_race_{second_operation}_{first_writer}', json.dumps({
            'both_prechecks_before_writes': arrived == 2, 'actual_native_write_order': order,
            'HTTP_statuses': [r.status_code for r in responses], 'destination_rows': len(rows),
            'active_policy_epochs': [row.get('remote_config_epoch') for row in rows]}))
        assert arrived == 2 and order == [first_writer, 1 - first_writer]
        assert len(rows) == 1, [r.status_code for r in responses]
        winner = rows[0]
        for index, (response, previous) in enumerate(zip(responses, (left, right))):
            if previous is None:
                assert response.status_code == 201 and response.json()['id'] == winner['id'], response.text
            elif index == first_writer:
                assert response.status_code == 200 and response.json()['id'] == previous['id'], response.text
                assert winner['id'] == previous['id']
            else:
                assert response.status_code == 409 and response.json()['detail']['code'] == 'duplicate_source', response.text
                assert await h.db[SOURCES].find_one({'id': previous['id']}) == originals[previous['id']]
        assert winner['remote_config_epoch'] == 1
        report = await browser.get(BASE + '/report', headers=h.native(), params={'source_id': winner['id']})
        assert report.status_code == 200 and report.json()['products'] == [], report.text


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy_id_length', [32, 64])
async def test_actual_mongo_legacy_destination_rows_need_no_backfill_and_keep_identity(
        https_cluster, monkeypatch, legacy_id_length):
    h = https_cluster
    async with h.browser() as browser:
        await configure(h, browser, monkeypatch)
        response = await save(h, browser, URLS['one'])
        assert response.status_code == 201, response.text
        source = response.json()
        # Disposable fixture for both previously used ID formats, with the old
        # schema that has no destination key. No runtime migration is invoked.
        row = await h.db[SOURCES].find_one({'id': source['id']})
        await h.db[SOURCES].delete_one({'_id': row['_id']})
        row['_id'] = row['id'] = '9' * legacy_id_length
        row.pop('destination_key', None)
        await h.db[SOURCES].insert_one(row)
        source['id'] = row['id']
        await seed_original_archive(h, browser, source)
        before = await h.db[SOURCES].find_one({'_id': row['_id']})
        configured = await load_runtime_configuration(h.db, 'owner-a')
        await ObservatoryService(h.db, config=configured).initialize()
        assert await h.db[SOURCES].find_one({'_id': row['_id']}) == before
        duplicate = await save(h, browser, opposite(URLS['one']))
        assert duplicate.status_code == 201 and duplicate.json()['id'] == source['id'], duplicate.text
        assert await h.db[SOURCES].find_one({'_id': row['_id']}) == before
        updated = await save(h, browser, opposite(URLS['one']), source)
        assert updated.status_code == 200 and updated.json()['id'] == source['id'], updated.text
        after = await h.db[SOURCES].find_one({'_id': row['_id']})
        for field in ('url', 'definition_key', 'definition_started_at', 'created_at',
                      'accepted_snapshots', 'accepted_contents', 'last_success_snapshot_id'):
            assert after.get(field) == before.get(field)
        assert isinstance(after['destination_key'], str)
        assert await h.db[SOURCES].count_documents({'user_id': 'owner-a'}) == 1
        report = await browser.get(BASE + '/report', headers=h.native(), params={'source_id': source['id']})
        assert report.status_code == 200 and report.json()['comparison']['baseline_only'] is True, report.text
        assert len(report.json()['products']) == 35
