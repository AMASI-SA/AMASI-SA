"""Synthetic weekly statements bind existing effects; they never move bank money."""
from copy import deepcopy
import asyncio

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException
from mongomock_motor import AsyncMongoMockClient

from operational_balance_store import digest, initial, STATES, read
from operational_balance_service import report
from operational_balance_engine import reconcile
from operational_balance_routes import make_operational_balance_router
from operational_customer_returns import attach_returns
from operational_provider_statement_intake import normalize_statement
from operational_provider_statement_reconciliation import build_review, statement_document, STATEMENTS, RECONCILIATION
from test_operational_balance_statement_intake import content, workbook, sale


START = '2026-11-01T00:00:00+00:00'
PAID = '2026-11-02T10:00:00+00:00'
AS_OF = '2026-11-10T12:00:00+00:00'
STAMP = '2026-11-15T12:00:00+00:00'


def saved_state(provider='tabby', amount='100.00'):
    state = initial('owner')
    state.update(status='active', revision=1, started_at=START)
    state['engine'] = {
        'as_of': AS_OF,
        'facts': {'capture:paid-one': {'order_id': 'order-one', 'provider': provider, 'amount': amount}},
        'obligations': {'provider:order-one': {'id': 'provider:order-one', 'kind': 'provider',
            'party_type': 'provider', 'party_id': provider, 'currency': 'SAR', 'confirmed': amount,
            'expected': '0.00', 'direction': 'receivable', 'order_number': '1001',
            'business_date': '2026-11-02'}},
        'provider_fee_inputs': {'settings': {}, 'policies': [], 'source_mode': 'legacy_settings',
            'orders': {'order-one': {'order_number': '1001', 'currency': 'SAR', 'created_at': PAID,
                'updated_at': PAID, 'payment': {'provider': provider, 'currency': 'SAR', 'gross': amount,
                    'captures': [{'id': 'paid-one', 'amount': amount, 'captured_at': PAID}], 'refunds': []}}}},
        'issues': [],
    }
    return state


def document(provider='tabby'):
    raw = content(workbook(provider))
    return statement_document('owner', 'owner', 'weekly.xlsx', normalize_statement(raw), STAMP)


def refund_content(*, day='2026-11-03', amount=25):
    row = sale(**{'Sale/Refund Date': day, 'Type': 'partial refund', 'Order Amount': -amount,
        'Refundable Commission': -1.25, 'Non Refundable Commission': 0, 'Fixed Fee': 0,
        'Total Fee': -1.25, 'VAT Amount': -.19, 'Total Deduction': -1.44,
        'Transferred amount': -(amount - 1.44)})
    return content(workbook(rows=[row]))


def with_policy(state):
    state['engine']['provider_fee_inputs']['policies'] = [{
        'id': 'synthetic-policy', 'provider': 'tabby', 'currency': 'SAR', 'status': 'active',
        'effective_from': '2026-01-01', 'percentage': '2', 'fixed_amount': '0',
        'vat_treatment': 'exempt', 'refund_fee_treatment': 'retain', 'cancellation_fee_treatment': 'retain'}]
    return state


async def client_for(state=None):
    db = AsyncMongoMockClient()['statement_reconciliation_test']
    await db.users.insert_many([{'id': 'owner', 'role': 'owner', 'is_active': True},
        {'id': 'other', 'role': 'owner', 'is_active': True},
        {'id': 'staff', 'role': 'employee', 'created_by': 'owner', 'is_active': True}])
    selected = deepcopy(state or saved_state())
    await db[STATES].insert_one(selected)
    for oid, order in selected.get('engine', {}).get('provider_fee_inputs', {}).get('orders', {}).items():
        payment = order.get('payment') or {}
        captures = payment.get('captures') or []
        if len(captures) != 1:
            continue
        capture = captures[0]
        await db.unified_orders.insert_one({'user_id': 'owner', 'order_number': order['order_number'],
            'raw_by_source': {'salla_direct': {'id': oid, 'reference_id': order['order_number'],
                'currency': order['currency'], 'date': order['created_at'], 'updated_at': order['updated_at'],
                'payment': {'method': payment['provider'], 'status': 'captured',
                    'reference': capture['id'], 'paid_at': capture['captured_at'], 'paid_amount': capture['amount']}}}})
    app = FastAPI()
    async def principal(x_test_user: str = Header(default='owner')):
        return {'id': x_test_user}
    app.include_router(make_operational_balance_router(db, principal), prefix='/api')
    return db, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated')


BASE = '/api/operational-balances/provider-statements'


async def upload(client, raw=None, *, request='upload-statement-one', **form):
    return await client.post(BASE + '/upload', data={'request_id': request,
        'expected_session_scope': digest(['owner', 'owner']), 'expected_started_at': START, **form},
        files={'file': ('synthetic.xlsx', raw or content(workbook()),
                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})


def decision(view, *, request='confirm-statement-one'):
    row = view['rows'][0]
    action = row['allowed_actions'][0]
    payload = {'request_id': request, 'expected_session_scope': view['session_scope'],
        'expected_preview_hash': view['preview_hash'], 'confirmed': True,
        'decisions': [{'row_id': row['id'], 'action': action}]}
    if action in {'accept_statement', 'link_native_refund'}:
        payload['decisions'][0]['existing_id'] = row['existing'][0]['id']
    else:
        payload['confirmed_unrecorded'] = True
        if row.get('proposed_effect', {}).get('employee_case_id'):
            payload['decisions'][0]['existing_id'] = row['proposed_effect']['employee_case_id']
    return payload


def test_exact_unique_saved_capture_is_matched_without_mutating_source_or_state():
    state, statement = saved_state(), document()
    before = deepcopy((state, statement))
    view = build_review(state, statement, 'owner')
    row = view['rows'][0]
    assert row['status'] == 'matched'
    assert row['principal_amount'] == '100.00' and row['fee_total'] == '9.19'
    assert row['existing'][0]['id'] == 'capture:paid-one'
    assert view['bank_posting_allowed'] is False
    assert view['session_scope'] == digest(['owner', 'owner'])
    assert (state, statement) == before


@pytest.mark.parametrize('currency,sar_amount', [('KWD', '100.00'), ('QAR', '100.00'), ('KWD', '100.01')])
def test_salla_sar_statement_uses_exact_frozen_foreign_capture_basis(currency, sar_amount):
    from operational_provider_balance_sar import refresh_basis, usable_bases
    from operational_provider_statement_fees import prepare_statement_fee_context, resolve_statement_fees
    from operational_provider_statement_reconciliation import _review, _save_events
    from decimal import Decimal

    state = saved_state(provider='salla', amount='10.00')
    engine = state['engine']
    claim = engine['obligations']['provider:order-one']
    order = engine['provider_fee_inputs']['orders']['order-one']
    claim['currency'] = order['currency'] = order['payment']['currency'] = currency
    order['customer_payment_sar'] = {'currency': currency, 'native': {'salla': '10.00'},
        'shares': {'salla': sar_amount}, 'paid': sar_amount, 'basis': 'salla_list_paid'}
    refresh_basis(state, [{**order, 'id': 'order-one'}], engine['issues'])
    statement = document('salla')
    view, proposals = _review(state, statement, 'owner')
    row = view['rows'][0]
    if sar_amount != '100.00':
        assert not proposals and row['reason_code'] == 'statement_provider_or_currency_conflict'
        return
    assert row['status'] == 'matched' and row['reason_code'] == 'statement_sar_fee_matched'
    event = proposals[row['id']]['capture:paid-one']
    assert event['native_currency'] == currency and event['principal_amount'] == '10.00'
    assert event['fee_total'] == '3.45' and event['sar_settlement']['sar_paid'] == '100.00'
    before = deepcopy((engine['obligations'], engine['facts'], state['movements'], state['openings']))
    _save_events(state, {row['id']: event}, statement, 'owner', STAMP)
    assert (engine['obligations'], engine['facts'], state['movements'], state['openings']) == before
    assert build_review(state, statement, 'owner')['rows'][0]['reason_code'] == 'statement_confirmed'
    exported = deepcopy(statement['statement'])
    exported.update(file_hash='c' * 64, statement_reference='another-synthetic-statement')
    exported['rows'][0]['row_fingerprint'] = 'd' * 64
    other_statement = statement_document('owner', 'owner', 'another.xlsx', exported, STAMP)
    duplicate, proposed_again = _review(state, other_statement, 'owner')
    assert duplicate['rows'][0]['status'] == 'already_confirmed' and not proposed_again
    record = {'order_id': 'order-one', 'provider': 'salla', 'currency': 'SAR', 'native_currency': currency,
        'native_gross': Decimal('10'), 'native_refunded': Decimal('0'), 'gross': Decimal('100'),
        'fee_fx_basis': usable_bases(state)['provider:order-one']}
    result = resolve_statement_fees(state, 'provider:order-one', record,
        context=prepare_statement_fee_context(state), applied=Decimal(0), allocated_fee=Decimal(0),
        estimate=None, estimate_basis=None)
    assert result['complete'] and result['actual'] == Decimal('3.45')
    engine['provider_sar_basis']['provider:order-one']['conflict'] = True
    assert not build_review(state, statement, 'owner')['rows'][0]['can_confirm']


def test_missing_order_is_actionable_and_never_an_implicit_capture():
    state = saved_state()
    state['engine']['provider_fee_inputs']['orders'] = {}
    view = build_review(state, document(), 'owner')
    row = view['rows'][0]
    assert row['status'] == 'missing' and row['can_confirm'] is False
    assert row['action_url'] == '/operational-balances'
    assert view['counts']['missing'] == 1


def test_different_principal_is_review_only_and_cannot_be_approved_as_a_fee():
    view = build_review(saved_state(amount='90.00'), document(), 'owner')
    row = view['rows'][0]
    assert row['status'] == 'different' and row['can_confirm'] is False
    assert row['existing'][0]['amount'] == '90.00'
    assert row['allowed_actions'] == []


@pytest.mark.asyncio
async def test_real_xlsx_upload_matches_exact_capture_once_and_preserves_all_money():
    original = saved_state()
    db, client = await client_for(original)
    raw = content(workbook())
    async with client:
        response = await upload(client, raw)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['rows'][0]['status'] == 'matched'
        assert result['applied_row_ids'] == [result['rows'][0]['id']]
        after = await read(db, 'owner')
        assert after['movements'] == original['movements'] and after['openings'] == original['openings']
        assert after['engine']['facts'] == original['engine']['facts']
        assert after['engine']['obligations'] == original['engine']['obligations']
        assert after['engine']['as_of'] == AS_OF
        assert len(after[RECONCILIATION]['events']) == 1
        again = await upload(client, raw)
        assert again.status_code == 200 and again.json()['replayed'] is True
        assert await read(db, 'owner') == after
        duplicate = await upload(client, raw, request='upload-statement-new-request')
        assert duplicate.status_code == 200 and duplicate.json()['duplicate'] is True
        assert len((await read(db, 'owner'))[RECONCILIATION]['events']) == 1
        assert await db[STATEMENTS].count_documents({}) == 1
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.payment_adjustments.count_documents({}) == 0
        assert await db.unified_orders.count_documents({}) == 1


@pytest.mark.asyncio
async def test_real_xlsx_missing_refund_preview_confirm_replay_and_refresh_are_one_effect():
    original = with_policy(saved_state())
    db, client = await client_for(original)
    async with client:
        response = await upload(client, refund_content())
        assert response.status_code == 200, response.text
        view = response.json()
        row = view['rows'][0]
        assert row['status'] == 'missing' and row['can_confirm'], row
        assert row['allowed_actions'] == ['record_missing_refund']
        assert row['proposed_effect']['remaining_before'] == '100.00'
        assert row['proposed_effect']['remaining_after'] == '75.00'
        assert not any(key.startswith('refund:') for key in (await read(db, 'owner'))['engine']['facts'])
        url = BASE + '/' + view['statement']['id'] + '/confirm'
        payload = decision(view)
        denied = await client.post(url, json={**payload, 'confirmed_unrecorded': False})
        assert denied.status_code == 422
        accepted = await client.post(url, json=payload)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()['applied_row_ids'] == [row['id']]
        after = await read(db, 'owner')
        refunds = {key: val for key, val in after['engine']['facts'].items() if key.startswith('refund:')}
        assert len(refunds) == 1 and next(iter(refunds.values()))['amount'] == '25.00'
        assert after['engine']['obligations']['provider:order-one']['confirmed'] == '75.00'
        assert after['movements'] == original['movements'] and after['openings'] == original['openings']
        assert after['engine']['as_of'] == AS_OF
        assert report(after)['summary']['actual_liquidity'] == '0.00'
        replayed = await client.post(url, json=payload)
        assert replayed.status_code == 200 and replayed.json()['replayed'] is True
        assert await read(db, 'owner') == after
        source_order = {'id': 'order-one', **deepcopy(original['engine']['provider_fee_inputs']['orders']['order-one'])}
        sources = attach_returns(after, {'orders': [source_order],
            'fee_policies': original['engine']['provider_fee_inputs']['policies']})
        refreshed = reconcile(after, sources, AS_OF)
        assert refreshed['engine']['obligations']['provider:order-one']['confirmed'] == '75.00'
        assert {key: val for key, val in refreshed['engine']['facts'].items() if key.startswith('refund:')} == refunds
        assert report(refreshed)['summary']['actual_liquidity'] == '0.00'


@pytest.mark.asyncio
async def test_pending_employee_compensation_is_linked_in_place_without_second_debit():
    original = with_policy(saved_state())
    original['customer_returns'] = [{
        'id': 'employee-proof', 'case_type': 'order_compensation', 'status': 'salla_refund_recorded',
        'order_id': 'order-one', 'order_number': '1001', 'currency': 'SAR', 'amount': '25.00',
        'refund_source_type': None, 'refund_source_id': None, 'refund_reference': 'employee-refund-ref',
        'refunded_at': '2026-11-03T10:00:00+00:00', 'created_by': 'staff', 'created_at': PAID,
        'note': 'Synthetic employee refund evidence', 'items': [],
        'financial_effect': 'none_already_refunded_in_salla',
        'shipping': {'kind': 'none', 'id': None, 'amount': '0.00', 'status': 'completed', 'reference': ''}}]
    db, client = await client_for(original)
    async with client:
        response = await upload(client, refund_content())
        assert response.status_code == 200, response.text
        view = response.json()
        assert view['rows'][0]['can_confirm'], view['rows'][0]
        assert view['rows'][0]['existing'][0]['financial_effect'] == 'evidence_only'
        assert view['rows'][0]['proposed_effect']['employee_case_id'] == 'employee-proof'
        invalid = decision(view)
        invalid['decisions'][0].pop('existing_id')
        rejected = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=invalid)
        assert rejected.status_code == 422
        response = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=decision(view))
        assert response.status_code == 200, response.text
        after = await read(db, 'owner')
        assert len(after['customer_returns']) == 1
        case = after['customer_returns'][0]
        assert case['id'] == 'employee-proof' and case['created_by'] == 'staff'
        assert case['note'] == original['customer_returns'][0]['note']
        assert case['refunded_at'] == original['customer_returns'][0]['refunded_at']
        assert case['case_type'] == 'order_compensation' and case['status'] == 'salla_refund_confirmed'
        assert case['financial_effect'] == 'confirmed_statement_provider_refund_fact'
        provider = next(row for row in report(after)['parties'] if row['party_type'] == 'provider' and row['party_id'] == 'tabby')
        assert provider['actual'] == '0.00'
        assert after['engine']['obligations']['provider:order-one']['confirmed'] == '75.00'
        assert after['audit'][-1]['before']['employee_cases'][0] == original['customer_returns'][0]
        source_order = {'id': 'order-one', **deepcopy(original['engine']['provider_fee_inputs']['orders']['order-one'])}
        refreshed = reconcile(after, attach_returns(after, {'orders': [source_order],
            'fee_policies': original['engine']['provider_fee_inputs']['policies']}), AS_OF)
        assert refreshed['engine']['obligations']['provider:order-one']['confirmed'] == '75.00'
        assert sum(key.startswith('refund:') for key in refreshed['engine']['facts']) == 1
        provider = next(row for row in report(refreshed)['parties'] if row['party_type'] == 'provider' and row['party_id'] == 'tabby')
        assert provider['actual'] == '0.00'


@pytest.mark.asyncio
async def test_owner_scope_period_staleness_and_get_purity_at_http_boundary():
    db, client = await client_for()
    async with client:
        for actor in ('staff', 'other'):
            response = await client.get(BASE, headers={'x-test-user': actor})
            assert response.status_code == (403 if actor == 'staff' else 200)
        before = await read(db, 'owner')
        assert (await client.get(BASE)).json()['items'] == []
        assert await read(db, 'owner') == before
        assert await db[STATEMENTS].count_documents({}) == 0
        rejected = await upload(client, expected_session_scope='f' * 64)
        assert rejected.status_code == 409
        rejected = await upload(client, expected_started_at='2026-10-01T00:00:00+00:00')
        assert rejected.status_code == 409
        assert await db[STATEMENTS].count_documents({}) == 0
        view = (await upload(client)).json()
        snapshot = await read(db, 'owner')
        detail_url = BASE + '/' + view['statement']['id'] + '/review'
        assert (await client.get(detail_url)).status_code == 200
        assert (await client.get(detail_url, headers={'x-test-user': 'other'})).status_code == 404
        assert await read(db, 'owner') == snapshot


@pytest.mark.asyncio
async def test_later_different_native_refund_reference_never_doubles_statement_principal():
    original = with_policy(saved_state())
    db, client = await client_for(original)
    async with client:
        view = (await upload(client, refund_content(amount=20))).json()
        assert view['rows'][0]['can_confirm'], view['rows'][0]
        reply = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=decision(view))
        assert reply.status_code == 200, reply.text
        state = await read(db, 'owner')
        before = deepcopy(state)
        order = {'id': 'order-one', **deepcopy(original['engine']['provider_fee_inputs']['orders']['order-one'])}
        order['payment']['refunds'] = [{'id': 'later-native-refund', 'amount': '20.00',
                                       'status': 'executed', 'refunded_at': '2026-11-03T12:00:00+00:00'}]
        sources = {'orders': [order]}
        sources = attach_returns(state, sources)
        assert any(issue['code'] == 'provider_statement_refund_alias_review' for issue in sources['issues'])
        assert sources['orders'][0]['payment']['refunds'][0]['id'] != 'later-native-refund'
        refreshed = reconcile(state, sources, AS_OF)
        assert refreshed['engine']['obligations']['provider:order-one']['confirmed'] == '80.00'
        assert sum(key.startswith('refund:') for key in refreshed['engine']['facts']) == 1
        assert state == before
        assert state['engine']['obligations']['provider:order-one']['confirmed'] == '80.00'
        assert sum(key.startswith('refund:') for key in state['engine']['facts']) == 1


@pytest.mark.asyncio
async def test_native_alias_link_keeps_native_timestamp_and_removes_only_order_hold_without_money():
    original = with_policy(saved_state())
    db, client = await client_for(original)
    async with client:
        view = (await upload(client, refund_content(amount=20))).json()
        url = BASE + '/' + view['statement']['id']
        assert (await client.post(url + '/confirm', json=decision(view))).status_code == 200
        native = {'id': 'native-refund-later', 'amount': '20.00', 'currency': 'SAR',
            'status': 'executed', 'refunded_at': '2026-11-03T12:00:00+00:00'}
        await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
            'raw_by_source.salla_direct.payment_actions.refund_action.refunded_transactions': [native],
            'raw_by_source.salla_direct.payment_actions.refund_action.refund_amount': '20.00'}})
        before = await read(db, 'owner')
        result = await client.get(url + '/review')
        assert result.status_code == 200, result.text
        fresh = result.json()
        row = fresh['rows'][0]
        assert row['allowed_actions'] == ['link_native_refund'], row
        assert row['native_alias'] == {'id': native['id'], 'reference': native['id'],
            'amount': '20.00', 'native_currency': 'SAR', 'event_date': '2026-11-03', 'source': 'canonical_salla'}
        request = decision(fresh, request='link-native-refund-one')
        assert 'confirmed_unrecorded' not in request
        linked = await client.post(url + '/confirm', json=request)
        assert linked.status_code == 200, linked.text
        after = await read(db, 'owner')
        assert after['engine']['facts'] == before['engine']['facts']
        assert after['engine']['obligations'] == before['engine']['obligations']
        assert after['movements'] == before['movements'] and after['openings'] == before['openings']
        record = next(iter(after[RECONCILIATION]['refund_records'].values()))
        assert record['refunded_at'] != native['refunded_at']
        assert record['native_aliases'][native['id']]['refunded_at'] == native['refunded_at']
        assert (await client.post(url + '/confirm', json=request)).json()['replayed'] is True
        assert await read(db, 'owner') == after
        source_order = {'id': 'order-one', **deepcopy(original['engine']['provider_fee_inputs']['orders']['order-one'])}
        source_order['payment']['refunds'] = [native]
        sources = attach_returns(after, {'orders': [source_order], 'fee_policies': original['engine']['provider_fee_inputs']['policies']})
        assert not any(issue['code'] == 'provider_statement_refund_alias_review' for issue in sources.get('issues', []))
        refreshed = reconcile(after, sources, AS_OF)
        assert refreshed['engine']['obligations']['provider:order-one']['confirmed'] == '80.00'
        assert sum(key.startswith('refund:') for key in refreshed['engine']['facts']) == 1


@pytest.mark.asyncio
async def test_native_alias_after_partial_payout_links_metadata_but_keeps_fee_conflict_and_money():
    from operational_provider_statement_fees import statement_event_issue
    db, client = await client_for(with_policy(saved_state()))
    async with client:
        view = (await upload(client, refund_content(amount=20))).json()
        url = BASE + '/' + view['statement']['id']
        assert (await client.post(url + '/confirm', json=decision(view))).status_code == 200
        before = await read(db, 'owner')
        before['movements'].append({'id': 'partial-payout', 'kind': 'settlement', 'party_type': 'provider',
            'party_id': 'tabby', 'currency': 'SAR', 'amount': '47.00', 'actual_fee_amount': '3.00',
            'direction': 'incoming', 'bank_id': 'bank-one', 'bank_kind': 'bank',
            'allocations': [{'obligation_id': 'provider:order-one', 'amount': '50.00'}]})
        before['engine']['issues'] = [{'code': 'provider_statement_refund_alias_review',
            'source_id': 'provider:order-one', 'order_id': 'order-one', 'provider': 'tabby'}]
        before['revision'] += 1
        await db[STATES].replace_one({'_id': 'owner'}, before)
        event = next(iter(before[RECONCILIATION]['events'].values()))
        assert statement_event_issue(before, event) == 'provider_statement_fee_settlement_conflict'
        native = {'id': 'native-after-payout', 'amount': '20.00', 'currency': 'SAR',
            'status': 'executed', 'refunded_at': '2026-11-03T12:00:00+00:00'}
        await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
            'raw_by_source.salla_direct.payment_actions.refund_action.refunded_transactions': [native]}})
        response = await client.get(url + '/review')
        assert response.status_code == 200, response.text
        fresh = response.json()
        row = fresh['rows'][0]
        assert row['allowed_actions'] == ['link_native_refund'], row
        assert row.get('fee_evidence_applied') is not True
        request = decision(fresh, request='link-native-after-payout')
        result = await client.post(url + '/confirm', json=request)
        assert result.status_code == 200, result.text
        after = await read(db, 'owner')
        for field in ('facts', 'obligations', 'provider_fee_inputs'):
            assert after['engine'][field] == before['engine'][field]
        for field in ('movements', 'openings'):
            assert after[field] == before[field]
        assert after[RECONCILIATION]['events'] == before[RECONCILIATION]['events']
        assert statement_event_issue(after, event) == 'provider_statement_fee_settlement_conflict'
        provider = next(item for item in report(after)['details']['provider_balances']['SAR'] if item['provider'] == 'tabby')
        assert provider['fees_complete'] is False and provider['fee_status'] == 'review'
        assert provider['actual_settlement_fees'] == '3.00'
        assert report(after)['summary']['actual_liquidity'] == report(before)['summary']['actual_liquidity'] == '47.00'
        assert not any(issue['code'] == 'provider_statement_refund_alias_review' for issue in after['engine']['issues'])
        assert next(iter(after[RECONCILIATION]['refund_records'].values()))['native_aliases'][native['id']]['refunded_at'] == native['refunded_at']
        assert (await client.post(url + '/confirm', json=request)).json()['replayed'] is True
        assert await read(db, 'owner') == after


@pytest.mark.asyncio
@pytest.mark.parametrize('native', [
    {'payment_actions.refund_action.refunded_transactions': [{'id': 'native-refund', 'amount': 25}]},
    {'payment_actions.refund_action.refund_amount': 25},
    {'payment.refunded_amount': 25},
    {'payment.refunds': [{'id': 'native-refund', 'amount': 25}]},
])
async def test_canonical_salla_refund_observations_block_new_principal(native):
    db, client = await client_for(with_policy(saved_state()))
    await db.unified_orders.update_one({'user_id': 'owner'},
        {'$set': {'raw_by_source.salla_direct.' + key: value for key, value in native.items()}})
    async with client:
        response = await upload(client, refund_content())
        assert response.status_code == 200, response.text
        row = response.json()['rows'][0]
        assert row['can_confirm'] is False and row['reason_code'] == 'statement_native_duplicate_review'
        assert not any(key.startswith('refund:') for key in (await read(db, 'owner'))['engine']['facts'])


@pytest.mark.asyncio
async def test_day_only_refund_after_intraday_snapshot_is_not_assumed_executed_earlier():
    state = with_policy(saved_state())
    state['engine']['as_of'] = '2026-11-03T10:00:00+00:00'
    db, client = await client_for(state)
    async with client:
        result = (await upload(client, refund_content(day='2026-11-03'))).json()
        assert result['rows'][0]['can_confirm'] is False


@pytest.mark.asyncio
async def test_history_projects_metadata_only_and_distinguishes_never_reviewed(monkeypatch):
    import operational_provider_statement_reconciliation as service
    db, client = await client_for()
    async with client:
        uploaded = (await upload(client)).json()
    extra = document('salla')
    await db[STATEMENTS].insert_one(extra)
    before = await read(db, 'owner')
    accesses = []
    class ProjectedCollection:
        def __init__(self, name): self.name = name
        def find(self, query, projection):
            accesses.append((self.name, deepcopy(projection)))
            assert projection and 'statement' not in projection and 'engine.facts' not in projection
            return db[self.name].find(query, projection)
        def __getattr__(self, name): return getattr(db[self.name], name)
    class MetadataDB:
        def __getitem__(self, name):
            return ProjectedCollection(name) if name in {STATEMENTS, STATES} else db[name]
    def forbidden(*args, **kwargs): raise AssertionError('history must not load/reconcile full statement/state')
    monkeypatch.setattr(service, 'read', forbidden)
    monkeypatch.setattr(service, 'build_review', forbidden)
    monkeypatch.setattr(service, '_review', forbidden)
    result = await service.history(MetadataDB(), 'owner', 'owner')
    assert {name for name, _ in accesses} == {STATES, STATEMENTS}
    items = {item['id']: item for item in result['items']}
    assert items[uploaded['statement']['id']]['counts'] == uploaded['counts']
    assert items[uploaded['statement']['id']]['reviewed_at'] == uploaded['reviewed_at']
    assert items[extra['id']]['counts'] is None and items[extra['id']]['reviewed_at'] is None
    assert items[extra['id']]['status'] == 'needs_review' and 'rows' not in items[extra['id']]
    assert await read(db, 'owner') == before


@pytest.mark.asyncio
async def test_idempotency_receipts_are_compact_and_replay_keeps_current_review_read_only():
    db, client = await client_for(with_policy(saved_state()))
    async with client:
        first = (await upload(client, refund_content())).json()
        url = BASE + '/' + first['statement']['id'] + '/confirm'
        payload = decision(first)
        assert (await client.post(url, json=payload)).status_code == 200
        state = await read(db, 'owner')
        for receipt in state['requests'].values():
            assert set(receipt['result']) == {'statement_id', 'started_at', 'applied_row_ids', 'accepted_at', 'duplicate'}
            assert 'rows' not in receipt['result'] and 'statement' not in receipt['result']
        again = await client.post(url, json=payload)
        assert again.status_code == 200 and again.json()['replayed'] is True
        assert again.json()['counts']['confirmed'] == 1
        assert await read(db, 'owner') == state


@pytest.mark.asyncio
async def test_missing_capture_uses_saved_native_proof_and_only_adds_provider_principal():
    state = with_policy(saved_state())
    state['engine']['facts'].clear()
    state['engine']['obligations'].clear()
    db, client = await client_for(state)
    async with client:
        view = (await upload(client)).json()
        assert view['rows'][0]['allowed_actions'] == ['record_missing_capture'], view['rows'][0]
        accepted = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=decision(view))
        assert accepted.status_code == 200, accepted.text
        after = await read(db, 'owner')
        assert after['engine']['facts'] == saved_state()['engine']['facts']
        assert after['engine']['obligations']['provider:order-one']['confirmed'] == '100.00'
        assert after['movements'] == state['movements'] and after['openings'] == state['openings']


@pytest.mark.asyncio
@pytest.mark.parametrize('conflict', [False, True])
async def test_statement_plan_fills_only_missing_exact_configured_plan_for_refund(conflict):
    state = with_policy(saved_state())
    state['engine']['provider_fee_inputs']['policies'][0]['plan_id'] = 'Installments: 3 Months'
    if conflict:
        state['engine']['provider_fee_inputs']['orders']['order-one']['payment']['plan_id'] = 'another-source-plan'
    db, client = await client_for(state)
    async with client:
        view = (await upload(client, refund_content())).json()
        assert view['rows'][0]['can_confirm'] is (not conflict), view['rows'][0]
        if conflict:
            return
        accepted = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=decision(view))
        assert accepted.status_code == 200, accepted.text
        after = await read(db, 'owner')
        payment = after['engine']['provider_fee_inputs']['orders']['order-one']['payment']
        assert payment['plan_id'] == 'Installments: 3 Months'
        assert payment['plan_evidence']['statement_id'] == view['statement']['id']
        assert after['engine']['obligations']['provider:order-one']['confirmed'] == '75.00'


def test_legacy_confirmed_compensation_keeps_its_existing_direct_debit_and_forged_marker_fails():
    state = with_policy(saved_state())
    state['customer_returns'] = [{'id': 'legacy-case', 'case_type': 'order_compensation',
        'status': 'salla_refund_confirmed', 'refund_source_type': 'provider', 'refund_source_id': 'tabby',
        'refund_source_name': 'Tabby', 'order_id': 'order-one', 'order_number': '1001',
        'currency': 'SAR', 'amount': '25.00', 'refund_reference': 'legacy',
        'refunded_at': '2026-11-03T10:00:00+00:00'}]
    before = deepcopy(state)
    result = report(state)
    party = next(row for row in result['parties'] if row['party_type'] == 'provider' and row['party_id'] == 'tabby')
    assert party['actual'] == '-25.00' and state == before
    source = statement_document('owner', 'owner', 'synthetic-refund.xlsx', normalize_statement(refund_content()), STAMP)
    row = build_review(state, source, 'owner')['rows'][0]
    assert row['can_confirm'] is False and row['allowed_actions'] == []
    assert row['existing'][0]['financial_effect'] == 'already_recorded'
    assert state == before and not any(key.startswith('refund:') for key in state['engine']['facts'])
    state['customer_returns'][0].update(financial_effect='confirmed_statement_provider_refund_fact',
                                        statement_refund_record_id='forged')
    with pytest.raises(ValueError, match='provider_statement_refund_link_invalid'):
        report(state)


@pytest.mark.asyncio
async def test_native_source_change_after_preview_rejects_confirm_without_financial_effect():
    db, client = await client_for(with_policy(saved_state()))
    async with client:
        view = (await upload(client, refund_content())).json()
        before = await read(db, 'owner')
        await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
            'raw_by_source.salla_direct.payment_actions.refund_action.refund_amount': '25.00'}})
        rejected = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=decision(view))
        assert rejected.status_code == 409 and rejected.json()['detail']['code'] == 'provider_statement_preview_stale'
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
async def test_cas_rechecks_source_changes_after_review_before_commit(monkeypatch):
    import operational_provider_statement_reconciliation as service
    db, client = await client_for(with_policy(saved_state()))
    async with client:
        view = (await upload(client, refund_content())).json()
        before = await read(db, 'owner')
        original, calls = service._external_evidence, 0
        async def changed_source(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
                    'raw_by_source.salla_direct.payment_actions.refund_action.refund_amount': '25.00'}})
            return await original(*args)
        monkeypatch.setattr(service, '_external_evidence', changed_source)
        rejected = await client.post(BASE + '/' + view['statement']['id'] + '/confirm', json=decision(view))
        assert calls >= 2
        assert rejected.status_code == 409 and rejected.json()['detail']['code'] == 'provider_statement_preview_stale'
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
async def test_collect_sources_keeps_alias_proof_with_payment_none_and_other_order_refreshes():
    from operational_balance_sources import collect_sources
    original = with_policy(saved_state())
    db, client = await client_for(original)
    await db.mz2_provider_fee_policies_v2.insert_one({'user_id': 'owner',
        'policies': deepcopy(original['engine']['provider_fee_inputs']['policies'])})
    await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
        'raw_by_source.salla_direct.total': {'amount': '100.00', 'currency': 'SAR'},
        'raw_by_source.salla_direct.items': []}})
    async with client:
        view = (await upload(client, refund_content(amount=20))).json()
        url = BASE + '/' + view['statement']['id']
        assert (await client.post(url + '/confirm', json=decision(view))).status_code == 200
        approved = await read(db, 'owner')
        native = {'id': 'native-refund-later', 'amount': '20.00', 'currency': 'SAR',
            'status': 'executed', 'refunded_at': '2026-11-03T12:00:00+00:00'}
        await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
            'raw_by_source.salla_direct.payment_actions.refund_action.refunded_transactions': [native],
            'raw_by_source.salla_direct.payment_actions.refund_action.refund_amount': '20.00'}})
        second = deepcopy(await db.unified_orders.find_one({'user_id': 'owner'}, {'_id': 0}))
        second['order_number'] = '1002'
        second_raw = second['raw_by_source']['salla_direct']
        second_raw.update(id='order-two', reference_id='1002')
        second_raw.pop('payment_actions')
        second_raw['payment']['reference'] = 'paid-two'
        await db.unified_orders.insert_one(second)
        sources = await collect_sources(db, 'owner', START, AS_OF, operational_state=approved)
        first_order = next(order for order in sources['orders'] if order['id'] == 'order-one')
        assert first_order.get('payment') is None
        observed = first_order['statement_refund_observation']
        assert observed['unresolved'] is False and observed['refunds'][0]['reference'] == native['id']
        assert 'raw_by_source' not in observed and 'raw' not in observed
        assert 'statement_refund_observation' not in next(order for order in sources['orders'] if order['id'] == 'order-two')
        held = reconcile(approved, attach_returns(approved, sources), AS_OF)
        assert held['engine']['obligations']['provider:order-one']['confirmed'] == '80.00'
        assert held['engine']['obligations']['provider:order-two']['confirmed'] == '100.00'
        totals = next(row for row in report(held)['details']['provider_balances']['SAR'] if row['provider'] == 'tabby')
        assert totals['held_orders'] == 1 and totals['complete'] is False
        assert sum(key.startswith('refund:') for key in held['engine']['facts']) == 1
        held['revision'] = approved['revision'] + 1
        await db[STATES].replace_one({'_id': 'owner'}, held)
        fresh = (await client.get(url + '/review')).json()
        assert fresh['rows'][0]['allowed_actions'] == ['link_native_refund'], fresh['rows'][0]
        reply = await client.post(url + '/confirm', json=decision(fresh, request='link-collected-native'))
        assert reply.status_code == 200, reply.text
        linked = await read(db, 'owner')
        sources = await collect_sources(db, 'owner', START, AS_OF, operational_state=linked)
        refreshed = reconcile(linked, attach_returns(linked, sources), AS_OF)
        assert refreshed['engine']['obligations']['provider:order-one']['confirmed'] == '80.00'
        assert refreshed['engine']['obligations']['provider:order-two']['confirmed'] == '100.00'
        assert sum(key.startswith('refund:') for key in refreshed['engine']['facts']) == 1
        totals = next(row for row in report(refreshed)['details']['provider_balances']['SAR'] if row['provider'] == 'tabby')
        assert totals['held_orders'] == 0
        assert not any(issue['code'] == 'provider_statement_refund_alias_review' for issue in refreshed['engine']['issues'])


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['amount', 'date', 'second_alias', 'repeat'])
async def test_linked_native_alias_is_revalidated_and_repeated_identical_source_stays_one_effect(change):
    from operational_provider_statement_reconciliation import statement_refund_observation
    original = with_policy(saved_state())
    db, client = await client_for(original)
    async with client:
        view = (await upload(client, refund_content(amount=20))).json()
        url = BASE + '/' + view['statement']['id']
        assert (await client.post(url + '/confirm', json=decision(view))).status_code == 200
        native = {'id': 'native-one', 'amount': '20.00', 'currency': 'SAR',
            'status': 'executed', 'refunded_at': '2026-11-03T12:00:00+00:00'}
        await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
            'raw_by_source.salla_direct.payment_actions.refund_action.refunded_transactions': [native]}})
        fresh = (await client.get(url + '/review')).json()
        assert (await client.post(url + '/confirm', json=decision(fresh, request='link-native-one'))).status_code == 200
        state = await read(db, 'owner')
        observed = [deepcopy(native)]
        if change == 'amount': observed[0]['amount'] = '21.00'
        if change == 'date': observed[0]['refunded_at'] = '2026-11-03T13:00:00+00:00'
        if change == 'second_alias': observed.append({**native, 'id': 'native-two'})
        if change == 'repeat': observed.append(deepcopy(native))
        await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
            'raw_by_source.salla_direct.payment_actions.refund_action.refunded_transactions': observed}})
        raw = (await db.unified_orders.find_one({'user_id': 'owner'}))['raw_by_source']['salla_direct']
        source_order = {'id': 'order-one', **deepcopy(original['engine']['provider_fee_inputs']['orders']['order-one'])}
        source_order['payment'] = None
        source_order['statement_refund_observation'] = statement_refund_observation(state, raw,
            owner='owner', order_id='order-one', order_number='1001')
        sources = attach_returns(state, {'orders': [source_order],
            'fee_policies': original['engine']['provider_fee_inputs']['policies']})
        assert any(i['code'] == 'provider_statement_refund_alias_review' for i in sources.get('issues', [])) is (change != 'repeat')
        refreshed = reconcile(state, sources, AS_OF)
        assert refreshed['engine']['obligations']['provider:order-one']['confirmed'] == '80.00'
        assert sum(key.startswith('refund:') for key in refreshed['engine']['facts']) == 1
        review = (await client.get(url + '/review')).json()['rows'][0]
        assert review['can_confirm'] is False
        assert review['status'] == ('already_confirmed' if change == 'repeat' else 'different')


@pytest.mark.asyncio
async def test_upload_derives_variable_only_average_in_same_cas_and_replay_keeps_exact_source():
    db, client = await client_for()
    raw = content(workbook())
    async with client:
        response = await upload(client, raw)
        assert response.status_code == 200, response.text
        view = response.json()
        average = view['statement_average']
        assert average['available'] is True
        assert average['calculation'] == 'sale_variable_fees_before_vat_over_sale_principal'
        assert average['rate_percent'] == '6.99000000'
        assert average['fee_variable_net_total'] == '6.99' and average['fee_fixed_net_total'] == '1.00'
        assert average['fixed_amount_per_sale'] == '1.00000000' and average['vat_rate_percent'] == '15.00000000'
        assert view['rows'][0]['fee_total'] == '9.19'  # Actual complete fee is separate from variable percentage.
        after = await read(db, 'owner')
        profiles = after[RECONCILIATION]['average_profiles']
        assert len(profiles) == 1
        assert after['engine']['provider_fee_inputs']['average_profiles'] == list(profiles.values())
        assert after['engine']['as_of'] == AS_OF
        assert after['movements'] == [] and after['openings'] == {}
        repeated = await upload(client, raw)
        assert repeated.json()['replayed'] is True and await read(db, 'owner') == after
        duplicate = await upload(client, raw, request='upload-average-duplicate')
        assert duplicate.json()['duplicate'] is True
        assert (await read(db, 'owner'))[RECONCILIATION]['average_profiles'] == profiles
        history = (await client.get(BASE)).json()
        assert history['items'][0]['statement_average'] == average
        assert (await client.get(BASE + '/' + view['statement']['id'] + '/review')).json()['statement_average'] == average


@pytest.mark.asyncio
async def test_source_average_uses_newest_statement_date_and_keeps_older_file_reviewable():
    db, client = await client_for()
    async with client:
        first = (await upload(client)).json()
        wb = workbook(rows=[sale(**{'Refundable Commission': 6, 'Non Refundable Commission': 2,
            'Total Fee': 9, 'VAT Amount': 1.35, 'Total Deduction': 10.35, 'Transferred amount': 89.65})])
        wb.active['B1'], wb.active['B2'] = 'SYNTHETIC-NEWER-WEEK', '2026-11-14'
        newest = await upload(client, content(wb), request='upload-newer-average')
        assert newest.status_code == 200, newest.text
        newest = newest.json()
        assert newest['statement_average']['rate_percent'] == '8.00000000'
        state = await read(db, 'owner')
        expected = deepcopy(state[RECONCILIATION]['average_profiles'])
        assert next(iter(expected.values()))['statement_id'] == newest['statement']['id']
        wb = workbook()
        wb.active['B1'], wb.active['B2'] = 'SYNTHETIC-OLDER-WEEK', '2026-11-08'
        older = (await upload(client, content(wb), request='upload-older-average')).json()
        assert older['statement_average']['available'] is True
        assert older['statement_average']['statement_id'] == older['statement']['id']
        assert (await read(db, 'owner'))[RECONCILIATION]['average_profiles'] == expected
        assert first['statement_average']['statement_id'] != newest['statement_average']['statement_id']


@pytest.mark.asyncio
async def test_no_component_split_means_unavailable_average_without_blocking_actual_fee():
    db, client = await client_for(saved_state(provider='salla'))
    async with client:
        response = await upload(client, content(workbook('salla')))
        assert response.status_code == 200, response.text
        view = response.json()
        assert view['statement_average']['available'] is False
        assert view['statement_average']['reason_code'] == 'statement_average_component_split_missing'
        assert view['rows'][0]['fee_total'] == '3.45'
        assert len((await read(db, 'owner'))[RECONCILIATION]['events']) == 1
        assert not (await read(db, 'owner'))[RECONCILIATION].get('average_profiles')


@pytest.mark.asyncio
async def test_missing_vat_rate_keeps_variable_average_available_but_full_estimate_incomplete():
    db, client = await client_for()
    async with client:
        response = await upload(client, content(workbook(rows=[sale(**{'VAT Rate': None})])))
        assert response.status_code == 200, response.text
        average = response.json()['statement_average']
        assert average['available'] is True and average['rate_percent'] == '6.99000000'
        assert average['vat_rate'] is None and average['vat_rate_status'] == 'missing'
        assert average['full_estimate_requires_vat'] is True


@pytest.mark.asyncio
async def test_missing_effect_previews_are_bounded_per_upload_and_all_rows_remain_visible(monkeypatch):
    import operational_balance_engine as engine_module
    state = with_policy(saved_state())
    template = deepcopy(state['engine']['provider_fee_inputs']['orders']['order-one'])
    state['engine']['provider_fee_inputs']['orders'] = {}
    state['engine']['facts'], state['engine']['obligations'] = {}, {}
    rows = []
    base_refund = normalize_statement(refund_content())['rows'][0]
    for index in range(25):
        oid, number, receipt = 'order-' + str(index), str(1001 + index), 'paid-' + str(index)
        order = deepcopy(template)
        order['order_number'], order['payment']['captures'][0]['id'] = number, receipt
        state['engine']['provider_fee_inputs']['orders'][oid] = order
        state['engine']['facts']['capture:' + receipt] = {'order_id': oid, 'provider': 'tabby', 'amount': '100.00'}
        state['engine']['obligations']['provider:' + oid] = {**saved_state()['engine']['obligations']['provider:order-one'],
            'id': 'provider:' + oid, 'order_number': number}
        row = sale(**{'Sale/Refund Date': base_refund['event_date'], 'Type': 'partial refund', 'Order Amount': -25,
            'Refundable Commission': -1.25, 'Non Refundable Commission': 0, 'Fixed Fee': 0,
            'Total Fee': -1.25, 'VAT Amount': -.19, 'Total Deduction': -1.44, 'Transferred amount': -23.56})
        row[0] = number
        rows.append(row)
    original, calls = engine_module.reconcile, 0
    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)
    monkeypatch.setattr(engine_module, 'reconcile', counted)
    db, client = await client_for(state)
    async with client:
        response = await upload(client, content(workbook(rows=rows)))
        assert response.status_code == 200, response.text
        view = response.json()
        assert len(view['rows']) == 25 and calls == 20
        assert sum(row['can_confirm'] for row in view['rows']) == 20
        assert [row['reason_code'] for row in view['rows'][-5:]] == ['statement_missing_batch_limit'] * 5
        assert not any(key.startswith('refund:') for key in (await read(db, 'owner'))['engine']['facts'])


@pytest.mark.asyncio
async def test_upload_is_owner_only_and_cross_owner_native_rows_cannot_block_or_change_money():
    state = with_policy(saved_state())
    db, client = await client_for(state)
    await db.payment_refunds.insert_one({'user_id': 'other', 'provider': 'tabby', 'order_reference_id': '1001',
        'provider_refund_id': 'other-private-refund', 'amount': '25.00', 'currency': 'SAR', 'status': 'executed'})
    async with client:
        forbidden = await client.post(BASE + '/upload', headers={'x-test-user': 'staff'},
            data={'request_id': 'forbidden-upload', 'expected_session_scope': digest(['owner', 'staff']),
                  'expected_started_at': START}, files={'file': ('synthetic.xlsx', refund_content(),
                  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})
        assert forbidden.status_code == 403
        assert await db[STATEMENTS].count_documents({}) == 0
        assert await read(db, 'owner') == state
        view = (await upload(client, refund_content())).json()
        assert view['rows'][0]['can_confirm'] is True
        assert 'other-private-refund' not in str(view)


@pytest.mark.asyncio
async def test_concurrent_identical_confirmation_is_one_principal_and_one_receipt():
    db, client = await client_for(with_policy(saved_state()))
    async with client:
        view = (await upload(client, refund_content())).json()
        url, payload = BASE + '/' + view['statement']['id'] + '/confirm', decision(view)
        results = await asyncio.gather(client.post(url, json=payload), client.post(url, json=payload))
        assert all(response.status_code == 200 for response in results), [response.text for response in results]
        after = await read(db, 'owner')
        assert after['engine']['obligations']['provider:order-one']['confirmed'] == '75.00'
        assert sum(key.startswith('refund:') for key in after['engine']['facts']) == 1
        assert len(after['requests']) == 2  # One upload and one confirmation identity.
        assert sum(not response.json()['replayed'] for response in results) == 1


async def saved_legacy_file(db, *, raw=None, file_id='legacy-week-one', owner='owner', provider='tabby'):
    from accounting_source_files import preserve_original
    from hashlib import sha256
    raw = content(workbook(provider)) if raw is None else raw
    file_hash = sha256(raw).hexdigest()
    await db.settlement_files.insert_one({'id': file_id, 'user_id': owner, 'provider': provider,
        'filename': 'synthetic-previous-week.xlsx', 'uploaded_at': '2026-11-10T10:00:00+00:00',
        'file_hash': file_hash, 'file_size': len(raw), 'header': {'statement_id': 'SYNTHETIC-WEEK-1'},
        'totals': {'commission': 999999}, 'unmatched_orders': ['not-a-financial-source']})
    await preserve_original(db, owner, file_id, raw)
    return raw, {'request_id': 'use-saved-week-one', 'expected_session_scope': digest([owner, owner]),
        'expected_started_at': START, 'expected_file_hash': file_hash}


@pytest.mark.asyncio
async def test_saved_file_use_derives_fees_from_original_bytes_once_without_legacy_money_or_refresh():
    db, client = await client_for()
    raw, request = await saved_legacy_file(db)
    before = await read(db, 'owner')
    assert not before.get(RECONCILIATION, {}).get('average_profiles')
    legacy = await db.settlement_files.find_one({'user_id': 'owner'})
    source_orders = await db.unified_orders.find({'user_id': 'owner'}).to_list(100)
    async with client:
        listing = await client.get(BASE + '/saved-files')
        assert listing.status_code == 200, listing.text
        item = listing.json()['items'][0]
        assert item['id'] == 'legacy-week-one' and item['can_import'] is True and item['original_available'] is True
        assert 'totals' not in item
        response = await client.post(BASE + '/saved-files/legacy-week-one/use', json=request)
        assert response.status_code == 200, response.text
        view = response.json()
        assert view['statement_average']['rate_percent'] == '6.99000000'
        assert view['rows'][0]['fee_total'] == '9.19'
        after = await read(db, 'owner')
        for key in ('facts', 'obligations', 'as_of'):
            assert after['engine'][key] == before['engine'][key]
        assert after['movements'] == before['movements'] and after['openings'] == before['openings']
        assert await db.settlement_files.find_one({'user_id': 'owner'}) == legacy
        assert await db.unified_orders.find({'user_id': 'owner'}).to_list(100) == source_orders
        assert after[RECONCILIATION]['source_links'][digest('legacy-week-one')]['statement_id'] == view['statement']['id']
        assert len(after[RECONCILIATION]['events']) == 1
        provider = next(row for row in report(after)['details']['provider_balances']['SAR'] if row['provider'] == 'tabby')
        assert provider['actual_statement_fees'] == '9.19'
        replayed = await client.post(BASE + '/saved-files/legacy-week-one/use', json=request)
        assert replayed.status_code == 200 and replayed.json()['replayed'] is True
        assert await read(db, 'owner') == after
        duplicate = await upload(client, raw, request='upload-original-after-saved-use')
        assert duplicate.status_code == 200 and duplicate.json()['duplicate'] is True
        assert len((await read(db, 'owner'))[RECONCILIATION]['events']) == 1
        assert (await client.get(BASE + '/' + view['statement']['id'] + '/review')).json()['statement_average']['rate_percent'] == '6.99000000'


@pytest.mark.asyncio
@pytest.mark.parametrize('corruption', ['missing_original', 'metadata_hash', 'blob_hash', 'content_hash',
    'file_size', 'blob_size', 'oversize', 'missing_bytes', 'provider'])
async def test_saved_file_use_rejects_missing_or_changed_original_without_operational_writes(corruption):
    db, client = await client_for()
    raw, request = await saved_legacy_file(db)
    before = await read(db, 'owner')
    if corruption == 'missing_original':
        await db.accounting_source_files.delete_one({'user_id': 'owner', 'file_id': 'legacy-week-one'})
    elif corruption == 'metadata_hash':
        await db.settlement_files.update_one({'user_id': 'owner'}, {'$set': {'file_hash': 'f' * 64}})
    elif corruption == 'blob_hash':
        await db.accounting_source_files.update_one({'user_id': 'owner'}, {'$set': {'sha256': 'e' * 64}})
    elif corruption == 'content_hash':
        await db.accounting_source_files.update_one({'user_id': 'owner'}, {'$set': {'content': b'x' * len(raw)}})
    elif corruption == 'file_size':
        await db.settlement_files.update_one({'user_id': 'owner'}, {'$set': {'file_size': len(raw) + 1}})
    elif corruption == 'blob_size':
        await db.accounting_source_files.update_one({'user_id': 'owner'}, {'$set': {'size': len(raw) + 1}})
    elif corruption == 'oversize':
        await db.settlement_files.update_one({'user_id': 'owner'}, {'$set': {'file_size': 10 * 1024 * 1024 + 1}})
    elif corruption == 'missing_bytes':
        await db.accounting_source_files.update_one({'user_id': 'owner'}, {'$unset': {'content': ''}})
    else:
        await db.settlement_files.update_one({'user_id': 'owner'}, {'$set': {'provider': 'tamara'}})
    async with client:
        rejected = await client.post(BASE + '/saved-files/legacy-week-one/use', json=request)
        assert rejected.status_code == 409, rejected.text
        assert await read(db, 'owner') == before
        assert await db[STATEMENTS].count_documents({}) == 0
        if corruption == 'missing_original':
            row = (await client.get(BASE + '/saved-files')).json()['items'][0]
            assert row['original_available'] is False and row['can_import'] is False
            assert isinstance(row['unavailable_reason'], str) and row['unavailable_reason']


@pytest.mark.asyncio
async def test_saved_file_use_checks_owner_scope_period_and_request_binding():
    db, client = await client_for()
    raw, request = await saved_legacy_file(db)
    await saved_legacy_file(db, raw=raw, file_id='foreign-file', owner='other')
    before = await read(db, 'owner')
    async with client:
        assert (await client.get(BASE + '/saved-files', headers={'x-test-user': 'staff'})).status_code == 403
        assert (await client.post(BASE + '/saved-files/legacy-week-one/use', json=request,
                                 headers={'x-test-user': 'staff'})).status_code == 403
        assert (await client.post(BASE + '/saved-files/foreign-file/use', json=request)).status_code == 404
        assert (await client.post(BASE + '/saved-files/legacy-week-one/use', json={**request,
            'expected_session_scope': 'f' * 64})).status_code == 409
        assert (await client.post(BASE + '/saved-files/legacy-week-one/use', json={**request,
            'expected_started_at': '2026-10-01T00:00:00+00:00'})).status_code == 409
        assert await read(db, 'owner') == before
        accepted = await client.post(BASE + '/saved-files/legacy-week-one/use', json=request)
        assert accepted.status_code == 200, accepted.text
        after = await read(db, 'owner')
        changed = await client.post(BASE + '/saved-files/legacy-week-one/use', json={**request,
            'expected_file_hash': 'e' * 64})
        assert changed.status_code == 409 and changed.json()['detail']['code'] == 'operational_request_conflict'
        assert await read(db, 'owner') == after


@pytest.mark.asyncio
async def test_saved_file_use_validates_zip_before_parsing_or_preserving_operational_original():
    from io import BytesIO
    from zipfile import ZipFile
    out = BytesIO()
    with ZipFile(out, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('xl/workbook.xml', '<workbook/>')
        archive.writestr('../unexpected', 'synthetic')
    db, client = await client_for()
    _raw, request = await saved_legacy_file(db, raw=out.getvalue())
    before = await read(db, 'owner')
    async with client:
        rejected = await client.post(BASE + '/saved-files/legacy-week-one/use', json=request)
        assert rejected.status_code == 400 and rejected.json()['detail']['code'] == 'unsafe_xlsx_path'
        assert await read(db, 'owner') == before
        assert await db[STATEMENTS].count_documents({}) == 0
        assert await db.accounting_source_files.count_documents({'user_id': 'owner'}) == 1


@pytest.mark.asyncio
async def test_saved_file_history_is_bounded_metadata_only_and_has_no_writes(monkeypatch):
    import operational_provider_statement_reconciliation as service
    db, client = await client_for()
    await client.aclose()
    raw, _request = await saved_legacy_file(db)
    base = await db.settlement_files.find_one({'user_id': 'owner'}, {'_id': 0})
    await db.settlement_files.insert_many([{**base, 'id': 'more-' + str(index)} for index in range(55)])
    await db.settlement_files.insert_one({**base, 'id': 'unsupported-emkan', 'provider': 'emkan'})
    await saved_legacy_file(db, raw=raw, file_id='private-other-file', owner='other')
    before = await read(db, 'owner')
    calls = []
    class MetadataCollection:
        def __init__(self, name): self.name = name
        def find(self, query, projection):
            calls.append((self.name, deepcopy(query), deepcopy(projection)))
            assert projection and not any(field in projection for field in ('content', 'totals', 'unmatched_orders', 'rows', 'statement'))
            return db[self.name].find(query, projection)
        def __getattr__(self, name): return getattr(db[self.name], name)
    class MetadataDB:
        def __getitem__(self, name):
            return MetadataCollection(name) if name in {STATES, 'settlement_files', 'accounting_source_files'} else db[name]
    def forbidden(*args, **kwargs): raise AssertionError('saved-file history must not read/parse original bytes or write')
    for name in ('read', 'normalize_statement', 'preserve_original', 'mutate', 'build_review'):
        monkeypatch.setattr(service, name, forbidden)
    result = await service.saved_files(MetadataDB(), 'owner', 'owner')
    assert len(result['items']) == 50 and result['has_more'] is True
    assert all(row['provider'] in {'tabby', 'tamara', 'salla'} for row in result['items'])
    assert 'private-other-file' not in str(result)
    assert {name for name, _, _ in calls} == {STATES, 'settlement_files', 'accounting_source_files'}
    assert all(query.get('user_id', query.get('owner_id')) == 'owner' for _, query, _ in calls)
    assert await read(db, 'owner') == before
    with pytest.raises(HTTPException) as error:
        await service.saved_files(MetadataDB(), 'owner', 'owner', limit=101)
    assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_saved_refund_file_remains_explicit_missing_principal_review():
    db, client = await client_for(with_policy(saved_state()))
    _raw, request = await saved_legacy_file(db, raw=refund_content(amount=20))
    before = await read(db, 'owner')
    async with client:
        response = await client.post(BASE + '/saved-files/legacy-week-one/use', json=request)
        assert response.status_code == 200, response.text
        row = response.json()['rows'][0]
        assert row['allowed_actions'] == ['record_missing_refund'] and row['can_confirm'] is True
        after = await read(db, 'owner')
        assert after['engine']['facts'] == before['engine']['facts']
        assert after['engine']['obligations'] == before['engine']['obligations']
        assert after['engine']['as_of'] == before['engine']['as_of']
        assert after['movements'] == before['movements'] and after['openings'] == before['openings']
