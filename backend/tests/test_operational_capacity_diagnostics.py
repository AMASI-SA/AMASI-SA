"""Capacity observations cannot change storage, money, or the existing guards."""
from copy import deepcopy
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from bson import BSON, Decimal128
from fastapi import HTTPException

import operational_balance_archive as archive
import operational_balance_store as store
from operational_capacity_diagnostics import safe_capacity_diagnostic


def diagnostic(**changes):
    return {'version': 1, 'stage': 'snapshot_head', 'measured_bytes': 1001,
            'limit_bytes': 1000, **changes}


def state():
    result = store.initial('synthetic-owner')
    result.update(status='active', revision=7, started_at='2026-11-01T00:00:00+00:00')
    result['engine'] = {'audit': [], 'issues': [], 'facts': {'proof': {'amount': '1.00'}}}
    return result


@pytest.mark.parametrize('stage', ['issues_selection', 'issues_bson', 'issues_head',
    'snapshot_selection', 'snapshot_bson', 'snapshot_head', 'audit_page'])
def test_safe_capacity_contract_is_closed_and_idempotent(stage):
    payload = diagnostic(stage=stage, secret='PRIVATE-SENTINEL', components={
        'requests_bson_bytes': 21, 'snapshot_compressed_bytes': 37,
        'PRIVATE-SENTINEL': {'owner_id': 'PRIVATE-SENTINEL'}})
    expected = diagnostic(stage=stage, components={'requests_bson_bytes': 21, 'snapshot_compressed_bytes': 37})
    original = deepcopy(payload)
    assert safe_capacity_diagnostic(payload) == expected
    assert safe_capacity_diagnostic(expected) == expected
    assert payload == original
    assert 'PRIVATE-SENTINEL' not in json.dumps(expected)


@pytest.mark.parametrize('key,value', [
    ('version', True), ('version', 2), ('version', '1'),
    ('stage', 'PRIVATE-SENTINEL'), ('stage', []),
    ('measured_bytes', True), ('measured_bytes', -1), ('measured_bytes', 1.0),
    ('measured_bytes', 2 ** 31), ('limit_bytes', False), ('limit_bytes', 0),
    ('limit_bytes', '1000'), ('limit_bytes', 2 ** 31),
])
def test_invalid_required_capacity_values_are_not_formatted(key, value):
    assert safe_capacity_diagnostic(diagnostic(**{key: value})) is None


def test_unknown_or_invalid_component_values_are_dropped_without_coercion():
    class Unsafe:
        def __str__(self):
            raise AssertionError('Private values must never be formatted')

    value = diagnostic(components={'requests_bson_bytes': True, 'movements_bson_bytes': Unsafe(),
        'top_audit_bson_bytes': -1, 'reconciliation_bson_bytes': 2 ** 31,
        'engine_bson_bytes': 0, 'PRIVATE-SENTINEL': Unsafe()})
    assert safe_capacity_diagnostic(value) == diagnostic(components={'engine_bson_bytes': 0})
    assert safe_capacity_diagnostic(None) is None
    assert safe_capacity_diagnostic([]) is None


def test_sanitizer_has_no_web_bson_or_database_import_dependency():
    environment = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1])}
    code = ('import sys; from operational_capacity_diagnostics import safe_capacity_diagnostic; '
            "assert not any(k.split('.')[0] in {'bson','pymongo','motor','fastapi'} for k in sys.modules)")
    completed = subprocess.run([sys.executable, '-B', '-S', '-c', code], env=environment,
                               capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_custom_containers_scalars_and_oversized_observations_fail_closed():
    class CustomDict(dict):
        def get(self, *args):
            raise AssertionError('No custom container hooks')
    class CustomInt(int):
        pass
    class CustomString(str):
        def __str__(self):
            raise AssertionError('No custom scalar formatting')
    assert safe_capacity_diagnostic(CustomDict(diagnostic())) is None
    assert safe_capacity_diagnostic(diagnostic(stage=CustomString('snapshot_head'))) is None
    assert safe_capacity_diagnostic(diagnostic(measured_bytes=CustomInt(1001))) is None
    assert safe_capacity_diagnostic({**diagnostic(), CustomString('private'): 'sentinel'}) is None
    assert safe_capacity_diagnostic({**diagnostic(), **{str(i): None for i in range(33)}}) is None
    assert safe_capacity_diagnostic(diagnostic(components=CustomDict())) == diagnostic()


@pytest.mark.parametrize('field,helper,stage', [
    ('issues', archive.compact_issues, 'issues_bson'),
    ('facts', archive.compact_financial_snapshot, 'snapshot_bson'),
])
def test_plain_payload_at_limit_roundtrips_and_one_byte_above_rejects(monkeypatch, field, helper, stage):
    original = state()
    original['engine'][field] = [{'code': 'synthetic', 'note': 'x' * 3000}] if field == 'issues' else {
        'proof': {'amount': '1.00', 'evidence': 'x' * 3000}}
    payload = {'owner_id': original['owner_id'],
               'issues' if field == 'issues' else 'fields': original['engine']['issues'] if field == 'issues'
               else {key: original['engine'][key] for key in sorted(archive.SNAPSHOT_FIELDS) if key in original['engine']}}
    size = len(BSON.encode(payload))
    name = 'MAX_ISSUE_BSON' if field == 'issues' else 'MAX_SNAPSHOT_BSON'
    monkeypatch.setattr(archive, name, size)
    untouched = deepcopy(original)
    packed = helper(original, 30_000)
    restored = archive.unpack_issues(packed) if field == 'issues' else archive.unpack_financial_snapshot(packed)
    assert restored == untouched == original
    monkeypatch.setattr(archive, name, size - 1)
    with pytest.raises(archive.CapacityError) as caught:
        helper(original, 30_000)
    assert caught.value.capacity['stage'] == stage
    assert caught.value.capacity['measured_bytes'] == size
    assert caught.value.capacity['limit_bytes'] == size - 1
    assert original == untouched


@pytest.mark.parametrize('helper,stage', [
    (archive.compact_issues, 'issues_head'),
    (archive.compact_financial_snapshot, 'snapshot_head'),
])
def test_packed_head_exact_boundary_and_failure_components_preserve_input(helper, stage):
    original = state()
    original['requests'] = {'retry': {'result': 'PRIVATE-SENTINEL' * 100}}
    original['movements'] = [{'id': 'PRIVATE-SENTINEL', 'amount': Decimal128('1.25')}]
    original['audit'] = [{'id': 'PRIVATE-SENTINEL', 'after': {'kept': b'exact'}}]
    original['provider_statement_reconciliation'] = {'events': {'PRIVATE-SENTINEL': {'fee_total': '0.00'}}}
    original['engine']['issues'] = [{'code': 'synthetic', 'note': 'x' * 3000}]
    untouched = deepcopy(original)
    packed = helper(original, 30_000)
    exact = len(BSON.encode(packed))
    assert BSON.encode(helper(original, exact)) == BSON.encode(packed)
    with pytest.raises(archive.CapacityError) as caught:
        helper(original, exact - 1)
    capacity = caught.value.capacity
    assert capacity['stage'] == stage and capacity['measured_bytes'] == exact
    assert capacity['limit_bytes'] == exact - 1
    for key, label in [('requests', 'requests_bson_bytes'), ('movements', 'movements_bson_bytes'),
                       ('audit', 'top_audit_bson_bytes'), ('provider_statement_reconciliation', 'reconciliation_bson_bytes'),
                       ('engine', 'engine_bson_bytes')]:
        assert capacity['components'][label] == len(BSON.encode({key: packed[key]}))
    assert 'PRIVATE-SENTINEL' not in json.dumps(capacity)
    assert original == untouched


@pytest.mark.parametrize('helper,stage,engine', [
    (archive.compact_issues, 'issues_selection', {'issues': []}),
    (archive.compact_financial_snapshot, 'snapshot_selection', {}),
    (archive.compact_financial_snapshot, 'snapshot_selection', {'facts': archive.SNAPSHOT_MARK}),
])
def test_missing_or_already_marked_selection_keeps_the_original_error(helper, stage, engine):
    original = state(); original['engine'] = deepcopy(engine)
    before = deepcopy(original)
    with pytest.raises(archive.CapacityError, match='^operational state capacity$') as caught:
        helper(original, 1000)
    assert caught.value.capacity == diagnostic(stage=stage, measured_bytes=0, limit_bytes=1000)
    assert original == before


def test_oversized_audit_page_reports_its_actual_size_without_mutating_or_staging():
    original = state()
    candidate = deepcopy(original)
    candidate['engine']['audit'] = [{'id': 'PRIVATE-SENTINEL', 'after': {'note': 'x' * 4000}}]
    events = candidate['engine']['audit']
    key = archive.content_key(original['owner_id'], 0, events)
    page_size = len(BSON.encode({'_id': key, 'owner_id': original['owner_id'], 'start': 0, 'events': events}))
    unchanged = deepcopy((original, candidate))
    with pytest.raises(archive.CapacityError) as caught:
        archive.prepare(original['owner_id'], original, original, candidate, 1000)
    assert caught.value.capacity == diagnostic(stage='audit_page', measured_bytes=page_size, limit_bytes=1000)
    assert (original, candidate) == unchanged
    assert 'PRIVATE-SENTINEL' not in json.dumps(caught.value.capacity)


def test_legacy_capacity_error_keeps_its_args_and_has_no_diagnostic():
    error = archive.CapacityError('old fixed message')
    assert error.args == ('old fixed message',) and error.capacity is None


def test_existing_storage_guards_and_diagnostic_budget_are_unchanged():
    assert store.MAX_STATE_BYTES == 12 * 1024 * 1024
    assert archive.MAX_ISSUE_BSON == archive.MAX_SNAPSHOT_BSON == 64 * 1024 * 1024
    assert archive.PAGE_TARGET == 512 * 1024
    assert archive._CAPACITY_COMPONENT_BSON_BUDGET == 16 * 1024 * 1024


def test_both_packet_lengths_are_reported_and_both_packets_still_roundtrip():
    original = state()
    original['engine']['issues'] = [{'code': 'synthetic', 'note': 'x' * 3000}]
    original['engine']['facts']['typed'] = {'amount': Decimal128('1.25'), 'evidence': b'exact' * 600}
    issues = archive.compact_issues(original, 30_000, allow_oversize=True)
    packed = archive.compact_financial_snapshot(issues, 30_000)
    assert asyncio.run(archive.unpack(None, original['owner_id'], packed)) == original
    with pytest.raises(archive.CapacityError) as caught:
        archive.compact_financial_snapshot(issues, len(BSON.encode(packed)) - 1)
    components = caught.value.capacity['components']
    for field, prefix in ((archive.ISSUES, 'issues'), (archive.SNAPSHOT, 'snapshot')):
        assert components[prefix + '_plain_bytes'] == packed[field]['size']
        assert components[prefix + '_compressed_bytes'] == len(packed[field]['data'])


def test_head_breakdown_encodes_only_known_disjoint_fields_within_budget(monkeypatch):
    original = state()
    original['provider_statement_reconciliation'] = {'kept': 'source authority'}
    packed = archive.compact_financial_snapshot(original, 30_000)
    size = len(BSON.encode(packed))
    calls = []
    class ObservedBSON:
        @staticmethod
        def encode(value):
            result = BSON.encode(value)
            calls.append((set(value), len(result)))
            return result
    monkeypatch.setattr(archive, 'BSON', ObservedBSON)
    # Success keeps exactly the original payload and final-head encodings.
    archive.compact_financial_snapshot(original, size)
    assert len(calls) == 2
    calls.clear()
    monkeypatch.setattr(archive, '_CAPACITY_COMPONENT_BSON_BUDGET', size + 24)
    with pytest.raises(archive.CapacityError) as over_budget:
        archive.compact_financial_snapshot(original, size - 1)
    assert len(calls) == 2
    components = over_budget.value.capacity['components']
    assert set(components) == {'snapshot_plain_bytes', 'snapshot_compressed_bytes', 'unclassified_head_bytes'}
    assert components['snapshot_plain_bytes'] == packed[archive.SNAPSHOT]['size']
    assert components['snapshot_compressed_bytes'] == len(packed[archive.SNAPSHOT]['data'])
    calls.clear()
    budget = size + 25
    monkeypatch.setattr(archive, '_CAPACITY_COMPONENT_BSON_BUDGET', budget)
    with pytest.raises(archive.CapacityError):
        archive.compact_financial_snapshot(original, size - 1)
    assert len(calls) == 7
    assert [keys for keys, _ in calls[2:]] == [
        {'requests'}, {'movements'}, {'audit'}, {'provider_statement_reconciliation'}, {'engine'}]
    assert sum(length for _, length in calls[2:]) <= budget


@pytest.mark.parametrize('failure', ['encoding', 'breakdown', 'sanitizer'])
def test_diagnostic_failure_does_not_replace_capacity_error(monkeypatch, failure):
    original = state()
    size = len(BSON.encode(archive.compact_financial_snapshot(original, 30_000)))
    def unavailable(*args, **kwargs):
        raise RuntimeError('PRIVATE-SENTINEL')
    if failure == 'breakdown':
        monkeypatch.setattr(archive, '_head_capacity_components', unavailable)
    elif failure == 'sanitizer':
        monkeypatch.setattr(archive, 'safe_capacity_diagnostic', unavailable)
    else:
        class UnavailableBSON:
            @staticmethod
            def encode(value):
                if set(value) == {'requests'}:
                    unavailable()
                return BSON.encode(value)
        monkeypatch.setattr(archive, 'BSON', UnavailableBSON)
    with pytest.raises(archive.CapacityError, match='^operational state capacity$') as caught:
        archive.compact_financial_snapshot(original, size - 1)
    if failure == 'sanitizer':
        assert caught.value.capacity is None
    else:
        assert caught.value.capacity['stage'] == 'snapshot_head'
        assert 'PRIVATE-SENTINEL' not in json.dumps(caught.value.capacity)


def test_cancellation_during_failure_breakdown_is_not_swallowed(monkeypatch):
    original = state()
    size = len(BSON.encode(archive.compact_financial_snapshot(original, 30_000)))
    def cancelled(*args):
        raise asyncio.CancelledError
    monkeypatch.setattr(archive, '_head_capacity_components', cancelled)
    with pytest.raises(asyncio.CancelledError):
        archive.compact_financial_snapshot(original, size - 1)


@pytest.mark.asyncio
async def test_actual_prepare_capacity_failure_keeps_saved_state_and_never_stages_pages(monkeypatch):
    original = state()
    class Collection:
        async def find_one(self, query):
            return deepcopy(original)
        async def replace_one(self, *args, **kwargs):
            pytest.fail('No CAS after failed storage preparation')
    async def stage(*args):
        pytest.fail('No archive page staging after failed storage preparation')
    async def changed(value):
        value['requests']['retained'] = {'result': {'evidence': 'PRIVATE-SENTINEL' * 150}}
        value['engine']['facts']['new-proof'] = {'amount': '1.00', 'evidence': 'x' * 3000}
    monkeypatch.setattr(store, 'MAX_STATE_BYTES', 1000)
    monkeypatch.setattr(store, 'stage_pages', stage)
    before = deepcopy(original)
    with pytest.raises(HTTPException) as caught:
        await store.mutate({store.STATES: Collection()}, original['owner_id'], changed)
    assert caught.value.detail['code'] == 'operational_capacity_requires_archive'
    assert caught.value.detail['capacity']['stage'] == 'snapshot_head'
    assert 'PRIVATE-SENTINEL' not in json.dumps(caught.value.detail)
    assert original == before


@pytest.mark.asyncio
@pytest.mark.parametrize('sanitize_failure', [False, True])
@pytest.mark.parametrize('payload', [None, diagnostic(), {'stage': 'PRIVATE-SENTINEL'}])
async def test_store_retains_409_contract_and_does_not_commit_on_capacity(monkeypatch, payload, sanitize_failure):
    original = state()
    class Collection:
        async def find_one(self, query):
            return deepcopy(original)
        async def replace_one(self, *args, **kwargs):
            pytest.fail('Capacity failure cannot dispatch a state CAS')
    database = {store.STATES: Collection()}
    def rejected(*args):
        raise archive.CapacityError('PRIVATE-SENTINEL', capacity=payload)
    async def changed(value):
        value['engine']['facts']['new'] = {'amount': '1.00'}
    monkeypatch.setattr(store, 'prepare', rejected)
    if sanitize_failure:
        def unavailable(*args):
            raise RuntimeError('PRIVATE-SENTINEL')
        monkeypatch.setattr(store, 'safe_capacity_diagnostic', unavailable)
    before = deepcopy(original)
    with pytest.raises(HTTPException) as caught:
        await store.mutate(database, original['owner_id'], changed)
    expected = {'code': 'operational_capacity_requires_archive',
                'message': 'بلغ السجل حد السعة؛ يلزم أرشفة معتمدة دون حذف التاريخ'}
    if payload == diagnostic() and not sanitize_failure:
        expected['capacity'] = diagnostic()
    assert caught.value.status_code == 409 and caught.value.detail == expected
    assert 'PRIVATE-SENTINEL' not in json.dumps(caught.value.detail)
    assert original == before
