"""Read prior HTTPS round proof from its own stored observation, without writes."""
from copy import deepcopy

import pytest
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.result_validation import validate_remote_result
from competitor_observatory.service import ObservatoryService, RUNS, SNAPSHOTS
from test_competitor_observatory_remote_validation import CONFIG, SOURCE, capture


async def records(*, duplicate=False):
    db = AsyncMongoMockClient().run_proof
    service = ObservatoryService(db, config=deepcopy(CONFIG))
    derived = validate_remote_result('collection', capture(), SOURCE, CONFIG)
    run = {'_id': 'current-run', 'id': 'current-run', 'user_id': 'owner', 'source_id': 'source',
           'definition_key': 'definition', 'sort': 'best_selling', 'status': 'succeeded',
           'complete': True, 'sort_verified': True, 'snapshot_id': 'older-snapshot' if duplicate else 'current-snapshot',
           'duplicate_observation': duplicate, 'created_at': '2026-12-31T12:00:00+00:00',
           'remote_receipt': {'status': 'accepted', 'result_sha256': 'a' * 64}}
    snapshot = {'_id': 'current-snapshot', 'id': 'current-snapshot', 'user_id': 'owner', 'run_id': 'current-run',
                'source_id': 'source', 'definition_key': 'definition', 'qualified': True,
                'complete': True, 'sort_verified': True, 'sort': 'best_selling', **derived}
    await db[RUNS].insert_one(run)
    await db[SNAPSHOTS].insert_one(snapshot)
    return db, service, run, snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize('duplicate', [False, True])
async def test_existing_round_uses_its_own_verified_summary_and_does_not_write_back(duplicate):
    db, service, run, snapshot = await records(duplicate=duplicate)
    result = (await service.list_runs('owner'))['runs'][0]
    assert result['evidence']['exhausted'] is True
    assert result['evidence']['terminal_confirmed'] is True
    assert result['evidence']['api_order_matches'] is True
    assert result['evidence']['batches'] == 2
    assert 'observation_facts' not in result['evidence'] and 'remote_receipt' not in result
    assert await db[RUNS].find_one({'_id': run['_id']}) == run
    assert await db[SNAPSHOTS].find_one({'_id': snapshot['_id']}) == snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize('mutation', ['missing', 'owner', 'run', 'source', 'definition', 'unqualified', 'incomplete', 'sort', 'unexhausted', 'nonterminal', 'unordered', 'invalid'])
async def test_missing_or_mismatched_proof_never_becomes_a_completion_claim(mutation):
    db, service, _, snapshot = await records()
    changes = {'owner': {'user_id': 'other'}, 'run': {'run_id': 'other'}, 'source': {'source_id': 'other'},
               'definition': {'definition_key': 'other'}, 'unqualified': {'qualified': False},
               'incomplete': {'complete': False}, 'sort': {'sort_verified': False},
               'unexhausted': {'evidence.exhausted': False}, 'nonterminal': {'evidence.terminal_confirmed': False},
               'unordered': {'evidence.api_order_matches': False}, 'invalid': {'evidence': None}}
    if mutation == 'missing':
        await db[SNAPSHOTS].delete_one({'_id': snapshot['_id']})
    else:
        await db[SNAPSHOTS].update_one({'_id': snapshot['_id']}, {'$set': changes[mutation]})
    result = (await service.list_runs('owner'))['runs'][0]
    assert result.get('evidence', {}).get('exhausted') is not True


@pytest.mark.asyncio
async def test_duplicate_pointer_never_borrows_an_earlier_rounds_exhaustion_proof():
    db, service, _, snapshot = await records(duplicate=True)
    await db[SNAPSHOTS].delete_one({'_id': snapshot['_id']})
    await db[SNAPSHOTS].insert_one({**snapshot, '_id': 'older-snapshot', 'id': 'older-snapshot', 'run_id': 'older-run'})
    result = (await service.list_runs('owner'))['runs'][0]
    assert result.get('evidence', {}).get('exhausted') is not True


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['queued', 'running', 'quarantined', 'failed'])
async def test_round_state_never_promotes_a_different_stored_snapshot(status):
    db, service, _, _ = await records()
    await db[RUNS].update_one({'_id': 'current-run'}, {'$set': {'status': status}})
    assert (await service.list_runs('owner'))['runs'][0].get('evidence', {}).get('exhausted') is not True


@pytest.mark.asyncio
async def test_two_matching_attempt_proofs_are_ambiguous_and_neither_is_selected():
    db, service, _, snapshot = await records(duplicate=True)
    await db[SNAPSHOTS].insert_one({**snapshot, '_id': 'second-attempt', 'id': 'second-attempt'})
    assert (await service.list_runs('owner'))['runs'][0].get('evidence', {}).get('exhausted') is not True


@pytest.mark.asyncio
async def test_nonduplicate_pointer_must_match_the_same_run_snapshot():
    db, service, _, _ = await records()
    await db[RUNS].update_one({'_id': 'current-run'}, {'$set': {'snapshot_id': 'unrelated'}})
    assert (await service.list_runs('owner'))['runs'][0].get('evidence', {}).get('exhausted') is not True


@pytest.mark.asyncio
async def test_old_remote_run_flags_cannot_replace_missing_own_observation_facts():
    db, service, _, snapshot = await records()
    await db[RUNS].update_one({'_id': 'current-run'}, {'$set': {'evidence': {'exhausted': True}}})
    await db[SNAPSHOTS].delete_one({'_id': snapshot['_id']})
    assert (await service.list_runs('owner'))['runs'][0].get('evidence', {}).get('exhausted') is not True
