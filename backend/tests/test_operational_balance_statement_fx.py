"""Statement money keeps its currency while covering one native customer payment."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_balance_service import report
from operational_provider_statement_fees import commission_entries
from operational_provider_statement_reconciliation import build_review
from operational_statement_payment import statement_record
from tests.test_operational_statement_payment import (
    FILE_AT, NOW, calculate, provider_claims, sources, state, statement,
)


def foreign_inputs(provider='salla', *, native='100.00', sar='375.00',
                   statement_principal=None, fee='3.45', currency='USD', with_fx=True):
    document = statement(provider, statement_principal or sar, fee)
    if provider == 'tamara':
        from operational_provider_statement_intake import normalize_statement
        from operational_provider_statement_reconciliation import statement_document
        from tests.test_operational_balance_statement_intake import content, workbook
        principal, charge = Decimal(statement_principal or sar), Decimal(fee)
        book = workbook('tamara', [['03/11/2026', 'synthetic-payment', '1001', None,
            'PAY_BY_INSTALMENTS', 'fully_captured', 'SAR', float(principal), 'Captured',
            float(principal), '03/11/2026', 0, 0, float(charge), float(charge), 0,
            float(principal-charge), 4]])
        document = statement_document('owner', 'owner', 'synthetic-fx.xlsx',
                                      normalize_statement(content(book)), FILE_AT)
    inputs = sources([document], total=native)
    order = inputs['orders'][0]
    order['currency'] = currency
    order['payment']['provider'] = provider
    order['payment']['order_page_balance'].update(
        provider=provider, currency=currency, recognition_basis='order_page_paid_v1',
        business_date_basis='order_creation_date')
    if with_fx:
        order['customer_payment_sar'] = {
            'currency': currency, 'native': {provider: native}, 'shares': {provider: sar},
            'paid': sar, 'basis': 'salla_order_fx',
        }
    return inputs, document


def provider_row(value, provider):
    return next(row for row in report(value, provider_balances_sar=True)
                ['details']['provider_balances']['SAR'] if row['provider'] == provider)


@pytest.mark.parametrize('provider', ['salla', 'tabby', 'tamara'])
def test_sar_statement_prices_native_paid_principal_and_records_exact_sar_fee(provider):
    inputs, document = foreign_inputs(provider)
    original = state()
    before = deepcopy((original, inputs))
    result = calculate(original, inputs)
    claim = provider_claims(result)[provider]
    assert (claim['currency'], claim['confirmed']) == ('USD', '100.00')
    proof = statement_record(result, 'order-one', provider)
    assert proof is not None, 'a proved SAR settlement must cover the native payment'
    assert proof['amount'] == '100.00' and proof['currency'] == 'USD'
    assert proof['statement_amount'] == '375.00' and proof['statement_currency'] == 'SAR'
    assert proof['sources'][0]['principal_amount'] == '375.00'
    row = provider_row(result, provider)
    assert row['known_gross'] == '375.00'
    assert row['actual_statement_fees'] == '3.45'
    assert row['known_net'] == '371.55' and row['pending_orders'] == 0
    commission, = commission_entries(result)
    assert (commission['currency'], commission['amount']) == ('SAR', '3.45')
    assert commission['obligation_id'] == claim['id']
    review = build_review(result, document, 'owner')
    assert review['rows'][0]['reason_code'] == 'statement_payment_proved'
    assert review['rows'][0]['fee_evidence_applied'] is True
    assert result['movements'] == original['movements']
    assert (original, inputs) == before


def test_small_sar_commission_is_not_lost_by_rounding_through_order_currency():
    inputs, _ = foreign_inputs(native='10.00', sar='123.47', fee='0.03', currency='KWD')
    result = calculate(state(), inputs)
    row = provider_row(result, 'salla')
    assert row['actual_statement_fees'] == '0.03'
    assert row['known_net'] == '123.44'
    assert [(row['currency'], row['amount']) for row in commission_entries(result)] == [('SAR', '0.03')]


def test_replay_and_missing_later_file_keep_native_payment_and_exact_sar_fee_once():
    inputs, _ = foreign_inputs()
    first = calculate(state(), inputs)
    assert statement_record(first, 'order-one', 'salla') is not None
    later = deepcopy(inputs)
    later['provider_statements'] = []
    second = calculate(first, later)
    assert provider_claims(second) == provider_claims(first)
    assert second['engine']['facts'] == first['engine']['facts']
    assert commission_entries(second) == commission_entries(first)
    assert provider_row(second, 'salla')['actual_statement_fees'] == '3.45'


def test_partial_sar_statement_covers_only_its_native_part_and_preserves_all_principal():
    inputs, document = foreign_inputs(statement_principal='150.00', fee='1.02')
    result = calculate(state(), inputs)
    assert provider_claims(result)['salla']['confirmed'] == '100.00'
    proof = statement_record(result, 'order-one', 'salla')
    assert proof is not None and proof['amount'] == '40.00'
    assert proof['statement_amount'] == '150.00'
    row = provider_row(result, 'salla')
    assert row['known_gross'] == '375.00'
    assert row['actual_statement_fees'] == '1.02'
    assert row['known_net'] == '373.98'
    assert len(commission_entries(result)) == 1


def test_unproved_conversion_never_relabels_order_amount_as_riyals_or_blocks_paid_principal():
    inputs, _ = foreign_inputs(with_fx=False)
    result = calculate(state(), inputs)
    assert provider_claims(result)['salla']['confirmed'] == '100.00'
    assert statement_record(result, 'order-one', 'salla') is None
    assert commission_entries(result) == []
    assert any(row['code'] == 'provider_statement_fx_unproven' for row in result['engine']['issues'])


def test_statement_above_verified_sar_paid_share_cannot_add_native_principal_or_fees():
    inputs, _ = foreign_inputs(statement_principal='376.00')
    result = calculate(state(), inputs)
    assert provider_claims(result)['salla']['confirmed'] == '100.00'
    assert statement_record(result, 'order-one', 'salla') is None
    assert commission_entries(result) == []
    assert any(row['code'] == 'provider_statement_order_total_conflict' for row in result['engine']['issues'])


def test_changed_fx_cannot_reprice_a_frozen_statement_or_duplicate_customer_payment():
    inputs, _ = foreign_inputs()
    first = calculate(state(), inputs)
    saved = statement_record(first, 'order-one', 'salla')
    assert saved is not None
    later = deepcopy(inputs)
    later['orders'][0]['customer_payment_sar'].update(shares={'salla': '400.00'}, paid='400.00')
    second = calculate(first, later)
    assert statement_record(second, 'order-one', 'salla') == saved
    assert provider_claims(second) == provider_claims(first)
    assert any(row['code'] == 'provider_statement_fx_conflict' for row in second['engine']['issues'])
    assert second['movements'] == first['movements']
