"""Synthetic native-format invoices and fee precision; no actual merchant rows."""
from copy import deepcopy
from decimal import Decimal
from io import BytesIO

import openpyxl
import pytest

from operational_provider_statement_intake import normalize_statement
from operational_provider_statement_reconciliation import statement_document
from operational_provider_statement_fees import commission_entries, derive_statement_average_profile
from operational_balance_store import read
from tests.test_operational_statement_payment import calculate, provider_claims, state, FILE_AT
from test_operational_payment_entry_journal import inputs as page_inputs, rows as journal_rows, balance
from test_operational_balance_statement_reconciliation import client_for, upload


HEADERS = [
    'Merchant name', 'Merchant Code', None, 'Order ID', None,
    'Order creation date', 'Original bill Amount', 'REFUND STATUS',
    'Refunded amount', 'Net bill amount (Order amount after Refund if ',
    'Commission rate', 'Commission Amount', 'Refundable commission Rate',
    'Refundable commission Amount', 'Non-Refundable commission rate',
    'Non-Refundable commission Amount', 'Fixed Fee',
    'Total Fee (Commission + non refundable commission + Fixed Fee)',
    'VAT rate', 'VAT amount', 'Total deduction for EMKAN: (Total Fee + VAT amount)',
    'Settelment: The amount due to the merchant from EMKAN',
    'PO: Merchant code - Application ID - Order ID.', 'Application ID', 'Invoice Number',
]


def original(*, principal='88.88', rate='7.25', patch=None, headers=None):
    """Exact synthetic decimal source arithmetic, including both rounding signs."""
    gross = Decimal(principal)
    commission = gross * Decimal(rate) / 100
    fixed = Decimal('1.25')
    fee = commission + fixed
    tax = fee * Decimal('.15')
    fields = dict(zip(HEADERS, [
        'Synthetic merchant', 'synthetic-merchant', None, 'synthetic-provider-sale-a', None,
        '2026-11-03', str(gross), 'NO REFUND', '0', str(gross),
        rate, str(commission), '0', '0', '0', '0', str(fixed), str(fee),
        '15', str(tax), str(fee + tax), str(gross - fee - tax),
        'synthetic-merchant-synthetic-application-synthetic-provider-sale-a',
        'synthetic-application', '91001',
    ]))
    fields.update(patch or {})
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = 'Settlement Report'
    sheet.append(['Merchant Name:', 'Synthetic merchant', 'Total Settlement Today:', None,
                  str(gross - fee - tax)])
    sheet.append(['Date:', '2026-11-06', 'Closing Balance:', None, str(gross - fee - tax)])
    sheet.append(['Opening Balance:', '0', 'Settlement Fees:', None, '0'])
    chosen = HEADERS if headers is None else headers
    sheet.append(chosen)
    sheet.append([fields.get(k) for k in chosen])
    result = BytesIO()
    book.save(result)
    book.close()
    return result.getvalue()


def saved_statement(**kwargs):
    return statement_document('owner', 'owner', 'synthetic-emkan.xlsx',
        normalize_statement(original(**kwargs)), FILE_AT)


def independently_booked(principal='88.88'):
    inputs = page_inputs(total=principal, provider='emkan')
    order = inputs['orders'][0]
    order['order_number'] = '91001'
    order['payment']['order_page_balance'].update(provider='emkan', order_number='91001')
    booked = calculate(state(), inputs)
    assert provider_claims(booked)['emkan']['confirmed'] == principal
    return booked, inputs


def test_explicit_merchant_invoice_is_distinct_from_provider_uuid_and_po():
    row = normalize_statement(original())['rows'][0]
    assert row['order_number'] == '91001'
    assert row['provider_order_id'] == 'synthetic-provider-sale-a'
    assert row['event_reference'] is None  # PO is not a booked capture reference.
    assert row['event_type'] == 'sale' and row['blockers'] == []
    assert row['event_date'] == '2026-11-03'
    assert row['emkan_source']['invoice_number'] == '91001'
    assert row['emkan_source']['po_reference'].startswith('synthetic-merchant-')


@pytest.mark.parametrize('principal,reported,adjustment,net_fee,tax,total,transferred', [
    ('88.88', '7.69', '0.01', '7.70', '1.15', '8.85', '80.03'),
    ('100.07', '8.51', '-0.01', '8.50', '1.28', '9.78', '90.29'),
    ('120.00', '9.95', '0.00', '9.95', '1.49', '11.44', '108.56'),
])
def test_reported_precision_and_rounding_are_separate_and_exact(principal, reported, adjustment,
                                                              net_fee, tax, total, transferred):
    row = normalize_statement(original(principal=principal))['rows'][0]
    assert row['blockers'] == []
    assert row['reported_fee_net'] == reported
    assert row['source_rounding_adjustment'] == adjustment
    assert (row['fee_net'], row['fee_vat'], row['fee_total'], row['transferred_amount']) == (
        net_fee, tax, total, transferred)
    assert Decimal(row['fee_net']) == Decimal(reported) + Decimal(adjustment)
    assert Decimal(row['emkan_source']['raw']['total_fee']) == Decimal(principal) * Decimal('.0725') + Decimal('1.25')
    assert Decimal(row['principal_amount']) == Decimal(total) + Decimal(transferred)


@pytest.mark.asyncio
async def test_actual_deduction_creates_only_one_separate_commission_over_booked_principal():
    booked, inputs = independently_booked()
    before = deepcopy((booked, inputs))
    db, client = await client_for(booked)
    async with client:
        response = await upload(client, original())
    assert response.status_code == 200, response.text
    assert response.json()['counts']['matched'] == 1
    result = await read(db, 'owner')
    assert provider_claims(result) == provider_claims(booked)
    assert result['movements'] == booked['movements'] and result['openings'] == booked['openings']
    assert all(result['engine']['facts'].get(k) == v for k, v in booked['engine']['facts'].items())
    entry, = commission_entries(result)
    assert (entry['party_id'], entry['currency'], entry['amount']) == ('emkan', 'SAR', '8.85')
    assert entry['reported_fee_net'] == '7.69' and entry['source_rounding_adjustment'] == '0.01'
    journal = journal_rows(result, 'emkan')
    fee_row, = [row for row in journal if row['reason'] == 'provider_commission']
    assert fee_row['reported_fee_net'] == '7.69'
    assert fee_row['source_rounding_adjustment'] == '0.01'
    assert 'فرق تقريب الكشف 0.01' in fee_row['description']
    assert journal_rows(result, 'emkan', indexed=True) == journal
    assert commission_entries(calculate(result, inputs)) == [entry]
    assert booked == before[0]


def test_legacy_report_without_explicit_invoice_remains_review_only():
    row = normalize_statement(original(headers=HEADERS[:23]))['rows'][0]
    assert row['event_type'] == 'unsupported'
    assert 'statement_event_unsupported' in row['blockers']


def test_document_presence_cannot_approve_emkan_fees_or_create_principal():
    _, inputs = independently_booked()
    inputs['provider_statements'] = [saved_statement()]
    fresh = calculate(state(), inputs)
    assert commission_entries(fresh) == []
    assert provider_claims(fresh)['emkan']['confirmed'] == '88.88'


@pytest.mark.parametrize('patch', [
    {'Invoice Number': None}, {'Invoice Number': 'synthetic-provider-sale-a'},
    {'Invoice Number': True}, {'Invoice Number': '0'}, {'Order ID': None},
    {'REFUND STATUS': 'PARTIAL REFUND'}, {'Refunded amount': '1.00'},
    {'Refundable commission Amount': '0.01'}, {'Net bill amount (Order amount after Refund if ': '88.87'},
    {'Total Fee (Commission + non refundable commission + Fixed Fee)': '7.70'},
    {'VAT amount': None}, {'VAT amount': '1.15'}, {'VAT rate': True},
    {'Fixed Fee': '1.25001'}, {'Settelment: The amount due to the merchant from EMKAN': '80.03214'},
    {'Total deduction for EMKAN: (Total Fee + VAT amount)': '8.847871'},
    {'Order creation date': 'not a date'}, {'Commission Amount': 'NaN'},
])
def test_missing_ambiguous_refund_or_inexact_source_is_held_without_zero_defaults(patch):
    row = normalize_statement(original(patch=patch))['rows'][0]
    assert row['event_type'] == 'unsupported' and row['blockers']
    assert 'statement_event_unsupported' in row['blockers']


@pytest.mark.parametrize('extra', ['Invoice Number', 'Invoice Number: another reference',
                                  'VAT amount (another column)', 'Total Fee: another total'])
def test_duplicate_semantic_headers_never_choose_the_first_financial_column(extra):
    with pytest.raises(ValueError, match='statement_header_ambiguous'):
        normalize_statement(original(headers=[*HEADERS, extra]))


def test_incompatible_independent_half_cent_rounding_needs_review_not_a_guessed_leg():
    # Exact source deduction 9.775 and net 90.225 round to a combined100.01.
    # Neither original source leg may be silently rewritten to invent100.00.
    row = normalize_statement(original(principal='100.00'))['rows'][0]
    assert row['event_type'] == 'unsupported'
    assert 'statement_emkan_source_rounding_conflict' in row['blockers']


def test_decimal_text_and_numeric_reexport_keep_the_same_economic_row_identity():
    first = normalize_statement(original())
    changes = {'Commission Amount': 6.4438,
        'Total Fee (Commission + non refundable commission + Fixed Fee)': 7.6938,
        'VAT amount': 1.15407, 'Total deduction for EMKAN: (Total Fee + VAT amount)': 8.84787,
        'Settelment: The amount due to the merchant from EMKAN': 80.03213}
    second = normalize_statement(original(patch=changes))
    assert first['rows'][0]['row_fingerprint'] == second['rows'][0]['row_fingerprint']
    assert first['fingerprint'] == second['fingerprint']


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    lambda e: e.update(reported_fee_net='7.70'),
    lambda e: e.update(source_rounding_adjustment='0.00'),
    lambda e: e.update(statement_fx={}),
    lambda e: e['source'].update(payment_method='salla'),
    lambda e: e['source'].update(row_fingerprint='0' * 64),
    lambda e: e['source']['emkan_source'].update(invoice_number='91002'),
    lambda e: e['source']['emkan_source'].update(provider_order_id='another-provider-order'),
    lambda e: e['source']['emkan_source'].update(po_reference='a changed original field'),
    lambda e: e['source']['emkan_row_context'].update(merchant_account='another-merchant'),
    lambda e: e['source']['emkan_source']['raw'].update(total_deduction='8.85'),
])
async def test_accepted_source_and_rounding_are_rechecked_without_changing_booked_principal(change):
    booked, _ = independently_booked()
    db, client = await client_for(booked)
    async with client:
        response = await upload(client, original())
    assert response.status_code == 200
    saved = await read(db, 'owner')
    assert len(commission_entries(saved)) == 1
    event, = saved['engine']['provider_fee_inputs']['statement_events']
    change(event)
    assert commission_entries(saved) == []
    assert provider_claims(saved) == provider_claims(booked)
    assert saved['movements'] == booked['movements']


@pytest.mark.asyncio
async def test_reexport_with_a_different_po_does_not_replace_or_duplicate_the_first_fee():
    booked, _ = independently_booked()
    db, client = await client_for(booked)
    async with client:
        first = await upload(client, original())
        accepted = await read(db, 'owner')
        prior = deepcopy(commission_entries(accepted))
        second = await upload(client, original(patch={
            'PO: Merchant code - Application ID - Order ID.': 'another-export-po'}), request='second-source')
    assert first.status_code == second.status_code == 200
    assert second.json()['counts']['confirmed'] == 1
    saved = await read(db, 'owner')
    assert commission_entries(saved) == prior
    assert provider_claims(saved) == provider_claims(booked)


@pytest.mark.asyncio
async def test_later_payment_on_another_platform_keeps_original_principal_and_fee_entries():
    from operational_order_payment_events import entries
    booked, _ = independently_booked()
    db, client = await client_for(booked)
    async with client:
        result = await upload(client, original())
    assert result.status_code == 200
    saved = await read(db, 'owner')
    original_fees = deepcopy(commission_entries(saved))
    later = page_inputs(total='100.88', provider='tabby')
    later['orders'][0]['order_number'] = '91001'
    later['orders'][0]['payment']['order_page_balance']['order_number'] = '91001'
    fresh = calculate(saved, later)
    assert [(e['provider'], e['amount']) for e in entries(fresh, 'order-one')] == [
        ('emkan', '88.88'), ('tabby', '12.00')]
    assert commission_entries(fresh) == original_fees
    assert balance(fresh, 'emkan')['known_net'] == '80.03'
    journal = journal_rows(fresh, 'emkan')
    assert {(r['amount'], r['reason']) for r in journal} == {('88.88', 'provider_payment'), ('8.85', 'provider_commission')}
    assert journal_rows(fresh, 'emkan', indexed=True) == journal


@pytest.mark.asyncio
async def test_original_file_cannot_supply_a_missing_payment_or_bank_deposit():
    booked, _ = independently_booked()
    booked['engine']['facts'] = {}
    booked['engine']['obligations'] = {}
    before = deepcopy(booked)
    db, client = await client_for(booked)
    async with client:
        result = await upload(client, original())
    assert result.status_code == 200
    row, = result.json()['rows']
    assert row['status'] == 'missing' and row['can_confirm'] is False
    assert row['allowed_actions'] == [] and row['reason_code'] == 'statement_effect_missing'
    saved = await read(db, 'owner')
    assert commission_entries(saved) == []
    assert saved['engine']['facts'] == before['engine']['facts']
    assert saved['engine']['obligations'] == before['engine']['obligations']
    assert saved['movements'] == before['movements'] and saved['openings'] == before['openings']


def test_actual_emkan_statement_does_not_enable_estimated_pricing():
    booked, _ = independently_booked()
    doc = saved_statement()
    assert derive_statement_average_profile(booked, doc['statement'],
        statement_id=doc['id'], accepted_at=FILE_AT) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('borrowed', [False, True])
async def test_existing_employee_upload_grant_does_not_gain_emkan_fee_approval(borrowed):
    from operational_balance_store import STATES
    from test_provider_statement_employee_access import setup, grant, post_file
    booked, _ = independently_booked()
    db, client = await setup()
    await db[STATES].replace_one({'owner_id': 'owner'}, booked)
    async with client:
        permission, _ = await grant(client, providers=['emkan'])
        assert permission.status_code == 200
        before = await read(db, 'owner')
        headers = {'X-Actor': 'staff', 'X-Mobile': '1', **({'X-Borrow': '1'} if borrowed else {})}
        staff = await post_file(client, original(), provider='emkan', headers=headers)
        assert staff.status_code == 200, staff.text
        pending = await read(db, 'owner')
        assert commission_entries(pending) == []
        assert pending['engine']['facts'] == before['engine']['facts']
        assert pending['engine']['obligations'] == before['engine']['obligations']
        assert pending['movements'] == before['movements']
        # The owner can explicitly submit the same preserved source without
        # rewriting the employee's immutable document or gaining a new payment.
        owner = await upload(client, original(), request='owner-accept-emkan')
        assert owner.status_code == 200, owner.text
    accepted = await read(db, 'owner')
    assert len(commission_entries(accepted)) == 1
    assert provider_claims(accepted) == provider_claims(booked)


@pytest.mark.asyncio
async def test_valid_conflicting_source_keeps_the_first_accepted_commission_unchanged():
    booked, _ = independently_booked()
    db, client = await client_for(booked)
    async with client:
        first = await upload(client, original())
        assert first.status_code == 200, first.text
        accepted = deepcopy(commission_entries(await read(db, 'owner')))
        conflict = await upload(client, original(rate='8.25'), request='different-valid-fee')
        assert conflict.status_code == 200, conflict.text
        row, = conflict.json()['rows']
        assert row['status'] == 'different' and row['can_confirm'] is False
        assert row['reason_code'] == 'statement_event_conflict'
    saved = await read(db, 'owner')
    assert commission_entries(saved) == accepted
    assert provider_claims(saved) == provider_claims(booked)
    assert saved['movements'] == booked['movements'] and saved['openings'] == booked['openings']


async def prior_review_only_source(db, monkeypatch):
    from accounting_source_files import preserve_original
    from operational_balance_store import digest, mutate
    from operational_provider_statement_reconciliation import STATEMENTS, RECONCILIATION
    from test_operational_balance_statement_reconciliation import saved_legacy_file
    raw = original()
    # Exercise the unchanged pilot parser that deliberately ignored the
    # original Invoice Number, exactly as the stored predecessor did.
    with monkeypatch.context() as previous:
        previous.setattr('operational_emkan_statement.native_invoice_columns', lambda _header: None)
        normalized = normalize_statement(raw)
    assert normalized['rows'][0]['event_type'] == 'unsupported'
    predecessor = statement_document('owner', 'owner', 'old-emkan.xlsx', normalized, FILE_AT)
    await db[STATEMENTS].insert_one(deepcopy(predecessor))
    await preserve_original(db, 'owner', predecessor['original_file_id'], raw)
    _, payload = await saved_legacy_file(db, raw=raw, provider='emkan')
    link = {'file_id': 'legacy-week-one', 'provider': 'emkan', 'file_hash': normalized['file_hash'],
            'statement_id': predecessor['id'], 'linked_by': 'owner', 'linked_at': FILE_AT}
    async def bind(value):
        value.setdefault(RECONCILIATION, {}).setdefault('source_links', {})[digest('legacy-week-one')] = link
        return {'seeded_prior_review': True}
    await mutate(db, 'owner', bind)
    return raw, predecessor, payload, deepcopy(link)


@pytest.mark.asyncio
async def test_same_preserved_original_can_get_an_immutable_supported_interpretation(monkeypatch):
    from operational_balance_store import digest
    from operational_provider_statement_reconciliation import STATEMENTS, RECONCILIATION
    booked, _ = independently_booked()
    db, client = await client_for(booked)
    raw, predecessor, payload, old_link = await prior_review_only_source(db, monkeypatch)
    before = await read(db, 'owner')
    old_document = await db[STATEMENTS].find_one({'_id': predecessor['id']})
    legacy = await db.settlement_files.find_one({'user_id': 'owner'})
    async with client:
        response = await client.post('/api/operational-balances/provider-statements/saved-files/legacy-week-one/use', json=payload)
        assert response.status_code == 200, response.text
        view = response.json()
        assert view['counts']['matched'] == 1
        assert view['statement']['id'] != predecessor['id']
        saved = await read(db, 'owner')
        assert saved[RECONCILIATION]['source_links'][digest('legacy-week-one')] == old_link
        interpretation, = saved[RECONCILIATION]['source_interpretations'].values()
        assert interpretation['previous_statement_id'] == predecessor['id']
        assert interpretation['statement_id'] == view['statement']['id']
        assert interpretation['file_hash'] == payload['expected_file_hash']
        assert commission_entries(saved)[0]['amount'] == '8.85'
        for key in ('facts', 'obligations', 'as_of'):
            assert saved['engine'][key] == before['engine'][key]
        assert saved['movements'] == before['movements'] and saved['openings'] == before['openings']
        assert await db[STATEMENTS].find_one({'_id': predecessor['id']}) == old_document
        assert await db.settlement_files.find_one({'user_id': 'owner'}) == legacy
        for identity in (predecessor['id'], view['statement']['id']):
            downloaded = await client.get('/api/operational-balances/provider-statements/' + identity + '/original',
                params={'expected_file_hash': payload['expected_file_hash'], 'expected_session_scope': digest(['owner', 'owner'])})
            assert downloaded.status_code == 200 and downloaded.content == raw
        replay = await client.post('/api/operational-balances/provider-statements/saved-files/legacy-week-one/use', json=payload)
        assert replay.status_code == 200 and replay.json()['replayed'] is True
        assert await read(db, 'owner') == saved


@pytest.mark.asyncio
@pytest.mark.parametrize('corruption', ['different_hash', 'accepted_decision', 'accepted_row'])
async def test_source_successor_cannot_replace_changed_or_already_accepted_evidence(monkeypatch, corruption):
    from operational_balance_store import digest, mutate
    from operational_provider_statement_reconciliation import RECONCILIATION
    booked, _ = independently_booked()
    db, client = await client_for(booked)
    _, predecessor, payload, _ = await prior_review_only_source(db, monkeypatch)
    async def corrupt(value):
        records = value[RECONCILIATION]
        if corruption == 'different_hash':
            records['source_links'][digest('legacy-week-one')]['file_hash'] = '0' * 64
        elif corruption == 'accepted_decision':
            records.setdefault('decisions', {})['prior-decision'] = {'statement_id': predecessor['id']}
        else:
            records.setdefault('events', {})['prior-event'] = {'source': {
                'row_fingerprint': predecessor['statement']['rows'][0]['row_fingerprint']}}
        return {'seeded_guard_case': True}
    await mutate(db, 'owner', corrupt)
    before = await read(db, 'owner')
    async with client:
        response = await client.post('/api/operational-balances/provider-statements/saved-files/legacy-week-one/use', json=payload)
    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == 'provider_statement_saved_file_changed'
    assert await read(db, 'owner') == before


def test_real_mongo_original_reinterpretation_fee_refresh_reload_and_replay(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from operational_balance_routes import make_operational_balance_router
    from operational_balance_service import refresh
    from operational_balance_store import STATES, digest
    from operational_provider_statement_reconciliation import STATEMENTS, RECONCILIATION
    from operational_order_payment_events import entries
    from test_operational_balance_integration import run
    from test_operational_balance_order_page_payment_flow import order_document
    from test_operational_statement_payment import CREATED, NOW

    async def scenario(db):
        await db[STATES].insert_one(state())
        native = order_document('emkan_installment', '88.88', '0.00', number='91001', created=CREATED)
        source = native['raw_by_source']['salla_direct']
        source['total']['amount'] = '88.88'
        source['amounts'] = {'total': deepcopy(source['total'])}
        await db.unified_orders.insert_one(native)
        booked = await refresh(db, 'owner', clock=NOW)
        assert provider_claims(booked)['emkan']['confirmed'] == '88.88'
        assert len(entries(booked, source['id'])) == 1
        raw, predecessor, payload, old_link = await prior_review_only_source(db, monkeypatch)
        before = await read(db, 'owner')
        old_document = await db[STATEMENTS].find_one({'_id': predecessor['id']})
        legacy = await db.settlement_files.find_one({'user_id': 'owner'})
        native_before = await db.unified_orders.find_one({'_id': native['_id']})
        app = FastAPI()
        async def principal():
            return {'id': 'owner'}
        app.include_router(make_operational_balance_router(db, principal), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            url = '/api/operational-balances/provider-statements/saved-files/legacy-week-one/use'
            response = await client.post(url, json=payload)
            assert response.status_code == 200, response.text
            assert response.json()['counts']['matched'] == 1
            accepted = await read(db, 'owner')
            commission, = commission_entries(accepted)
            assert (commission['amount'], commission['reported_fee_net'], commission['source_rounding_adjustment']) == ('8.85', '7.69', '0.01')
            assert accepted[RECONCILIATION]['source_links'][digest('legacy-week-one')] == old_link
            assert len(accepted[RECONCILIATION]['source_interpretations']) == 1
            for key in ('facts', 'obligations', 'as_of'):
                assert accepted['engine'][key] == before['engine'][key]
            assert accepted['movements'] == before['movements'] and accepted['openings'] == before['openings']
            assert await db[STATEMENTS].find_one({'_id': predecessor['id']}) == old_document
            assert await db.settlement_files.find_one({'user_id': 'owner'}) == legacy
            assert await db.unified_orders.find_one({'_id': native['_id']}) == native_before
            replay = await client.post(url, json=payload)
            assert replay.status_code == 200 and replay.json()['replayed'] is True
            assert await read(db, 'owner') == accepted

            refreshed = await refresh(db, 'owner', clock='2026-11-12T13:00:00+00:00')
            loaded = await read(db, 'owner')
            assert commission_entries(refreshed) == commission_entries(loaded) == [commission]
            assert provider_claims(loaded) == provider_claims(booked)
            assert entries(loaded, source['id']) == entries(booked, source['id'])
            assert loaded['movements'] == booked['movements'] and loaded['openings'] == booked['openings']
            assert balance(loaded, 'emkan')['known_net'] == '80.03'
            assert journal_rows(loaded, 'emkan', indexed=True) == journal_rows(loaded, 'emkan')
            again = await client.post(url, json={**payload, 'request_id': 'use-after-native-refresh'})
            assert again.status_code == 200, again.text
            final = await read(db, 'owner')
            assert commission_entries(final) == [commission]
            assert final[RECONCILIATION]['source_links'][digest('legacy-week-one')] == old_link
            assert len(final[RECONCILIATION]['source_interpretations']) == 1
            for identity in (predecessor['id'], response.json()['statement']['id']):
                attachment = await client.get('/api/operational-balances/provider-statements/' + identity + '/original',
                    params={'expected_file_hash': payload['expected_file_hash'], 'expected_session_scope': digest(['owner', 'owner'])})
                assert attachment.status_code == 200 and attachment.content == raw

            # A later native paid-page increase is a new immutable receipt.
            # Its own source commission cannot rewrite the earlier receipt/fee.
            from test_operational_balance_order_page_payment_flow import remaining_action
            later_source = deepcopy(source)
            later_source['total']['amount'] = '100.88'
            later_source['amounts'] = {'total': deepcopy(later_source['total'])}
            later_source['updated_at'] = '2026-11-12T14:00:00+00:00'
            later_source['payment_actions']['remaining_action'] = remaining_action('100.88', '0.00')
            await db.unified_orders.update_one({'_id': native['_id']}, {'$set': {'raw_by_source.salla_direct': later_source}})
            later = await refresh(db, 'owner', clock='2026-11-12T14:05:00+00:00')
            receipts = entries(later, source['id'])
            assert receipts[0] == entries(booked, source['id'])[0]
            assert [(row['provider'], row['amount']) for row in receipts] == [('emkan', '88.88'), ('emkan', '12.00')]
            assert commission_entries(later) == [commission]
            second_raw = original(principal='12.00', patch={'Order ID': 'synthetic-provider-sale-b',
                'PO: Merchant code - Application ID - Order ID.': 'synthetic-later-po', 'Order creation date': '2026-11-12'})
            second = await upload(client, second_raw, request='later-native-receipt-fee')
            assert second.status_code == 200, second.text
            assert second.json()['counts']['matched'] == 1
            second_saved = await read(db, 'owner')
            fees = commission_entries(second_saved)
            assert next(row for row in fees if row['id'] == commission['id']) == commission
            assert sorted(row['amount'] for row in fees) == ['2.44', '8.85']
            assert len({row['id'] for row in fees}) == 2
            assert entries(second_saved, source['id']) == receipts
            assert second_saved['movements'] == booked['movements'] and second_saved['openings'] == booked['openings']
            assert balance(second_saved, 'emkan')['known_net'] == '89.59'
            assert journal_rows(second_saved, 'emkan', indexed=True) == journal_rows(second_saved, 'emkan')
            repeated = await upload(client, second_raw, request='later-native-receipt-fee')
            assert repeated.status_code == 200 and repeated.json()['replayed'] is True
            assert await read(db, 'owner') == second_saved
    run(scenario)

