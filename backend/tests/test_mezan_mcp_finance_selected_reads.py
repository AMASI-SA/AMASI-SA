"""Large unrelated native history cannot prevent a bounded, fenced evidence page."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from mezan_mcp import finance_read as finance
from operational_balance_store import initial
from operational_state_pages import PAGED, prepare, storage_fields
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import OWNER, error, h, payload, records


async def large_history(h, *, paged_facts=False, fee_evidence=None):
    state = deepcopy(h.state)
    state['engine']['facts'] = {'native-fact': {
        'order_id': 'synthetic-order', 'amount': '12.34', 'currency': 'SAR',
        'notes': 'private synthetic text',
    }}
    if paged_facts:
        state['engine']['facts'] = {f'fact-{i}': {'order_id': f'synthetic-{i}',
            'amount': '12.34', 'currency': 'SAR', 'notes': 'private ' + 'x' * 160}
            for i in range(22)}
    if fee_evidence is not None:
        state['engine']['facts'] = {'native-fact': fee_evidence}
    state['audit'] = [{'action': 'balance_saved', 'after': {'amount': '2.00'},
                       'notes': 'private ' + 'x' * 500} for _ in range(120)]
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 5000)
    assert PAGED in stored
    if paged_facts:
        assert 'engine.facts' in storage_fields(OWNER, stored)
    await h.db[finance.STATES].replace_one({'_id': OWNER}, stored)
    await h.db[finance.PAGES].insert_many(pages)
    return stored


@pytest.mark.asyncio
async def test_large_manifest_distinguishes_verified_header_from_unread_content(h, monkeypatch):
    await large_history(h)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    before = await records(h.db)
    data = payload(await h.call())
    assert data['revision'] == 7 and data['read_only'] is True
    assert data['native_logical_state_verified'] is False
    assert data['native_read_scope']['kind'] == 'storage_manifest'
    audit = next(row for row in data['sections'] if row['section'] == 'audit')
    assert audit['present'] is True and audit['records'] is None
    assert audit['content_verified'] is False
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_small_evidence_page_uses_native_selected_root_without_rehydrating_history(h, monkeypatch):
    await large_history(h)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    before = await records(h.db)
    data = payload(await h.call('records', section='facts', expected_revision=7))
    assert data['total_records'] == 1 and data['section_complete'] is True
    assert data['records'][0]['value']['amount'] == '12.34'
    assert data['native_read_scope']['kind'] == 'selected_roots'
    assert data['native_read_scope']['paths'] == ['engine.facts']
    assert data['native_read_scope']['selected_content_verified'] is True
    assert data['native_logical_state_verified'] is False
    assert 'private synthetic text' not in json.dumps(data)
    assert 'synthetic-order' not in json.dumps(data)
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_requested_oversized_section_still_fails_the_original_resource_budget(h, monkeypatch):
    await large_history(h)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    before = await records(h.db)
    assert error(await h.call('records', section='audit', expected_revision=7)) == 'finance_mcp_capacity_exceeded'
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_selected_read_keeps_the_final_revision_fence(h, monkeypatch):
    await large_history(h)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    original = finance.bounded_read

    async def change_before_fence(collection, query, projection=None, **kwargs):
        if collection.name == finance.STATES and projection == {'revision': 1, 'owner_id': 1}:
            await h.db[finance.STATES].update_one({'_id': OWNER}, {'$inc': {'revision': 1}})
        return await original(collection, query, projection, **kwargs)

    monkeypatch.setattr(finance, 'bounded_read', change_before_fence)
    assert error(await h.call('records', section='facts', expected_revision=7)) == 'finance_mcp_revision_changed'


@pytest.mark.asyncio
async def test_native_paged_section_validates_only_its_owned_pages_and_never_writes(h, monkeypatch):
    await large_history(h, paged_facts=True)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    before = await records(h.db)
    original = finance.bounded_read
    paths = []

    async def observe(collection, query, projection=None, **kwargs):
        row = await original(collection, query, projection, **kwargs)
        if collection.name == finance.PAGES and row:
            paths.append(row['path'])
        return row

    monkeypatch.setattr(finance, 'bounded_read', observe)
    data = payload(await h.call('records', section='facts', expected_revision=7))
    assert data['total_records'] == 22 and len(data['records']) == 22
    assert paths and set(paths) == {'engine.facts'}
    assert data['native_read_scope']['selected_content_verified'] is True
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_corrupt_selected_native_page_fails_closed_and_releases_the_reader(h, monkeypatch):
    await large_history(h, paged_facts=True)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    row = await h.db[finance.PAGES].find_one({'owner_id': OWNER, 'path': 'engine.facts', 'kind': 'state_leaf_v1'})
    await h.db[finance.PAGES].update_one({'_id': row['_id']}, {'$set': {'data': b'bad'}})
    assert error(await h.call('records', section='facts', expected_revision=7)) == 'operational_audit_archive_invalid'
    assert finance._busy is False
    await h.db[finance.PAGES].replace_one({'_id': row['_id']}, row)
    assert payload(await h.call('records', section='facts', expected_revision=7))['total_records'] == 22


@pytest.mark.asyncio
async def test_selected_read_rechecks_owner_authorization_after_projection(h, monkeypatch):
    await large_history(h)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    original = finance.bounded_read
    calls = 0

    async def revoke_after_selected_header(collection, query, projection=None, **kwargs):
        nonlocal calls
        row = await original(collection, query, projection, **kwargs)
        if collection.name == finance.STATES and projection is None:
            calls += 1
            if calls == 2:
                await h.db.users.update_one({'id': OWNER}, {'$set': {'disabled': True}})
        return row

    monkeypatch.setattr(finance, 'bounded_read', revoke_after_selected_header)
    assert error(await h.call('records', section='facts', expected_revision=7)).startswith('finance_mcp_')
    assert finance._busy is False


@pytest.mark.asyncio
async def test_fallback_shares_the_original_deadline_instead_of_getting_another_budget(h, monkeypatch):
    await large_history(h)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    clock = {'at': 0.0}
    monkeypatch.setattr(finance, 'time', SimpleNamespace(monotonic=lambda: clock['at']))
    original = finance.preflight

    def elapsed_preflight(owner, stored, selected=None):
        try:
            return original(owner, stored, selected)
        except Exception:
            clock['at'] = finance.MAX_SECONDS + 1
            raise

    monkeypatch.setattr(finance, 'preflight', elapsed_preflight)
    assert error(await h.call('records', section='facts', expected_revision=7)) == 'finance_mcp_read_timeout'
    assert finance._busy is False


@pytest.mark.asyncio
async def test_actual_fee_evidence_preserves_both_units_and_aliases_source_identity(h, monkeypatch):
    evidence = {'order_id': 'synthetic-order', 'provider': 'salla', 'currency': 'KWD',
        'amount': '12.50', 'statement_currency': 'SAR', 'statement_amount': '151.00',
        'fee_currency': 'SAR', 'fee_net': '3.60', 'fee_vat': '0.55', 'fee_total': '4.15',
        'statement_fx': {'schema': 'operational_statement_fx_v1', 'native_paid': '12.50',
            'sar_paid': '151.00', 'basis': 'salla_statement_order_total_fee_only',
            'receipt_id': 'synthetic-private-receipt', 'principal_semantics': 'salla_order_total'},
        'sources': [{'file_hash': 'c' * 64, 'row_fingerprint': 'd' * 64,
            'principal_amount': '151.00', 'file_received_at': '2026-12-02T10:00:00+03:00'}],
        'notes': 'private synthetic text'}
    await large_history(h, fee_evidence=evidence)
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    before = await records(h.db)
    data = payload(await h.call('records', section='facts', expected_revision=7))
    value = data['records'][0]['value']
    assert (value['currency'], value['amount'], value['statement_currency'], value['statement_amount']) == ('KWD', '12.50', 'SAR', '151.00')
    assert (value['fee_currency'], value['fee_net'], value['fee_vat'], value['fee_total']) == ('SAR', '3.60', '0.55', '4.15')
    assert value['statement_fx']['native_paid'] == '12.50'
    assert value['statement_fx']['sar_paid'] == '151.00'
    assert value['statement_fx']['basis'] == 'salla_statement_order_total_fee_only'
    assert value['sources'][0]['principal_amount'] == '151.00'
    assert 'file_hash_ref' in value['sources'][0] and 'file_hash' not in value['sources'][0]
    encoded = json.dumps(data)
    assert all(raw not in encoded for raw in ('synthetic-private-receipt', 'synthetic-order', 'private synthetic text', 'c' * 64))
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_nested_section_uses_the_native_parent_root_without_disclosing_its_siblings(h, monkeypatch):
    state = deepcopy(h.state)
    state['audit'] = [{'notes': 'unrelated ' + 'x' * 500} for _ in range(120)]
    state['snapshot'] = {'report': {'safe-total': {'amount': '7.00', 'currency': 'SAR'}},
                         'private_sibling': 'private sibling ' + 'x' * 6000}
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 5000)
    assert 'snapshot' in storage_fields(OWNER, stored)
    await h.db[finance.STATES].replace_one({'_id': OWNER}, stored)
    await h.db[finance.PAGES].insert_many(pages)
    monkeypatch.setattr(finance, 'MAX_BYTES', 16384)
    manifest = payload(await h.call())
    row = next(row for row in manifest['sections'] if row['section'] == 'saved_balance_report')
    assert row['present'] is None and row['records'] is None and row['content_verified'] is False
    data = payload(await h.call('records', section='saved_balance_report', expected_revision=7))
    assert data['total_records'] == 1 and data['records'][0]['value']['amount'] == '7.00'
    assert data['native_read_scope']['paths'] == ['snapshot.report']
    assert 'private sibling' not in json.dumps(data)


@pytest.mark.asyncio
async def test_unread_corruption_cannot_turn_selected_verification_into_whole_state_proof(h, monkeypatch):
    await large_history(h, paged_facts=True)
    row = await h.db[finance.PAGES].find_one({'owner_id': OWNER, 'path': 'audit', 'kind': 'state_leaf_v1'})
    await h.db[finance.PAGES].update_one({'_id': row['_id']}, {'$set': {'data': b'bad'}})
    monkeypatch.setattr(finance, 'MAX_BYTES', 8192)
    data = payload(await h.call('records', section='facts', expected_revision=7))
    assert data['total_records'] == 22
    assert data['native_read_scope']['selected_content_verified'] is True
    assert data['native_logical_state_verified'] is False
