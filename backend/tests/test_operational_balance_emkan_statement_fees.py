"""Synthetic native-format invoices and fee precision; no actual merchant rows."""
from copy import deepcopy
from decimal import Decimal
from io import BytesIO

import openpyxl
import pytest

from operational_provider_statement_intake import normalize_statement
from operational_provider_statement_reconciliation import statement_document
from operational_provider_statement_fees import commission_entries
from operational_balance_store import read
from tests.test_operational_statement_payment import calculate, provider_claims, sources, state, FILE_AT
from test_operational_payment_entry_journal import inputs as page_inputs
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


def original(*, principal='88.88', patch=None, headers=None):
    """Exact synthetic decimal source arithmetic, including both rounding signs."""
    gross = Decimal(principal)
    commission = gross * Decimal('0.0725')
    fixed = Decimal('1.25')
    fee = commission + fixed
    tax = fee * Decimal('.15')
    fields = dict(zip(HEADERS, [
        'Synthetic merchant', 'synthetic-merchant', None, 'synthetic-provider-sale-a', None,
        '2026-11-03', str(gross), 'NO REFUND', '0', str(gross),
        '7.25', str(commission), '0', '0', '0', '0', str(fixed), str(fee),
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

