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


def foreign_source_document():
    from tests.test_operational_balance_order_page_payment_flow import order_document
    from tests.test_operational_statement_payment import CREATED
    document = order_document('mada', '100.00', '0.00', number='1001', created=CREATED)
    raw = document['raw_by_source']['salla_direct']
    raw['currency'] = raw['total']['currency'] = 'AED'
    raw['amounts'] = {'total': deepcopy(raw['total'])}
    for field in ('paid_amount', 'remaining_amount'):
        raw['payment_actions']['remaining_action'][field]['currency'] = 'AED'
    raw['exchange_rate'] = {'base_currency': 'SAR', 'exchange_currency': 'AED', 'rate': '3.75'}
    return document


def test_immediate_statement_source_preserves_foreign_order_and_its_verified_conversion():
    from operational_salla_statement_posting import _order
    source = foreign_source_document()
    before = deepcopy(source)
    prepared = _order(source, '1001', 'owner', NOW)
    assert prepared['currency'] == 'AED'
    assert prepared['customer_payment_sar']['native']['salla'] == '100.00'
    assert prepared['customer_payment_sar']['shares']['salla'] == '375.00'
    assert prepared['payment']['order_page_balance']['paid'] == '100.00'
    assert source == before


def test_real_mongo_foreign_source_refresh_persists_exact_sar_commission_once():
    from operational_balance_service import refresh
    from operational_balance_store import STATES, read
    from operational_statement_payment_sources import COLLECTION
    from tests.test_operational_balance_integration import run

    async def scenario(db):
        await db[STATES].insert_one(state())
        await db[COLLECTION].insert_one(statement(principal='375.00'))
        source = foreign_source_document()
        oid = source['salla_order_id']
        await db.unified_orders.insert_one(source)
        first = await refresh(db, 'owner', clock=NOW)
        loaded = await read(db, 'owner')
        proof = statement_record(loaded, oid, 'salla')
        assert proof is not None and proof['amount'] == '100.00'
        assert proof['statement_amount'] == '375.00'
        row = provider_row(loaded, 'salla')
        assert row['pending_orders'] == 0
        assert row['known_net'] == '371.55'
        commission, = commission_entries(loaded)
        assert (commission['currency'], commission['amount']) == ('SAR', '3.45')
        second = await refresh(db, 'owner', clock='2026-11-12T13:00:00+00:00')
        assert second['engine']['facts'] == first['engine']['facts']
        assert commission_entries(second) == commission_entries(first)
        assert second['movements'] == []
    run(scenario)


def test_immediate_first_statement_posts_native_principal_and_exact_sar_fee():
    from operational_salla_statement_posting import _order, apply_statement_batch
    from tests.test_operational_salla_statement_posting import older_snapshot
    document = statement(principal='375.00')
    original = older_snapshot()
    value = deepcopy(original)
    order = _order(foreign_source_document(), '1001', 'owner', NOW)
    outcome = apply_statement_batch(value, document, [document], {'1001': order}, set(), as_of=NOW)
    assert outcome['1001'] == {'status': 'posted', 'amount': '100.00', 'currency': 'AED'}
    assert provider_row(value, 'salla')['known_net'] == '371.55'
    assert [(r['currency'], r['amount']) for r in commission_entries(value)] == [('SAR', '3.45')]
    assert value['movements'] == original['movements']
    assert apply_statement_batch(value, document, [document], {'1001': order}, set(), as_of=NOW)['1001']['status'] == 'already_recorded'


def test_sar_refund_fee_credit_matches_the_already_executed_native_refund():
    from operational_provider_statement_intake import normalize_statement
    from operational_provider_statement_reconciliation import _review, statement_document
    from operational_provider_statement_fees import freeze_statement_fee_events
    from tests.test_operational_balance_statement_intake import content, workbook
    inputs, _ = foreign_inputs()
    inputs['orders'][0]['payment']['refunds'] = [
        {'id': 'executed-native-refund', 'amount': '20.00', 'status': 'executed',
         'refunded_at': '2026-11-04T12:00:00+00:00'}]
    value = calculate(state(), inputs)
    document = statement_document('owner', 'owner', 'synthetic-refund.xlsx',
        normalize_statement(content(workbook('salla', [['1001', -75, 'مدى', -.75, -74.25, 0, -74.25]]))), FILE_AT)
    review, proposals = _review(value, document, 'owner')
    row = review['rows'][0]
    assert row['status'] == 'matched' and row['can_confirm'] is True
    event, = next(iter(proposals.values())).values()
    # Model an accepted input to the public fee freezer; principal was already
    # posted by the executed refund above, never by this statement fee credit.
    value['provider_statement_reconciliation'] = {'events': {event['event_key']: event}}
    freeze_statement_fee_events(value)
    result = provider_row(value, 'salla')
    assert result['actual_statement_fees'] == '2.70'
    assert result['known_net'] == '297.30'
    commissions = commission_entries(value)
    assert sorted((r['currency'], r['amount'], r['side']) for r in commissions) == [
        ('SAR', '0.75', 'for_us'), ('SAR', '3.45', 'for_party')]
    assert provider_claims(value)['salla']['confirmed'] == '80.00'


@pytest.mark.parametrize('currency', ['AED', 'KWD', 'BHD', 'OMR', 'QAR'])
def test_supported_foreign_currencies_keep_statement_halalas(currency):
    inputs, _ = foreign_inputs(currency=currency, native='10.00', sar='123.47', fee='0.03')
    value = calculate(state(), inputs)
    assert provider_claims(value)['salla']['currency'] == currency
    assert provider_row(value, 'salla')['known_net'] == '123.44'


@pytest.mark.parametrize('field,bad', [
    ('owner_id', 'foreign-owner'), ('order_id', 'another-order'), ('order_number', '9999'),
    ('provider', 'tabby'), ('currency', 'SAR'), ('statement_currency', 'AED'),
    ('basis', 'market_rate'), ('native_paid', '0.00'), ('sar_paid', 'NaN'),
])
def test_resealed_proof_with_invalid_fx_binding_cannot_be_consumed(field, bad):
    from operational_statement_payment import PREFIX, proof_hash
    inputs, _ = foreign_inputs()
    value = calculate(state(), inputs)
    proof = value['engine']['facts'][PREFIX + 'order-one:salla']
    proof['statement_fx'][field] = bad
    proof['proof_hash'] = proof_hash(proof)
    assert statement_record(value, 'order-one', 'salla') is None
    assert commission_entries(value) == []
    assert provider_claims(value)['salla']['confirmed'] == '100.00'


@pytest.mark.parametrize('field,bad', [
    ('owner_id', 'foreign-owner'), ('order_id', 'another-order'), ('provider', 'tabby'),
    ('native_paid', '200.00'), ('sar_paid', '400.00'), ('basis', 'market_rate'),
])
def test_changed_fx_fee_event_cannot_charge_the_original_payment(field, bad):
    from operational_provider_statement_fees import statement_event_issue
    inputs, _ = foreign_inputs()
    value = calculate(state(), inputs)
    event = value['engine']['provider_fee_inputs']['statement_events'][0]
    event['statement_fx'][field] = bad
    assert statement_event_issue(value, event) is not None
    assert commission_entries(value) == []
    assert provider_claims(value)['salla']['confirmed'] == '100.00'


def test_verified_list_payment_stays_stronger_than_a_later_rate_only_observation():
    inputs, _ = foreign_inputs()
    inputs['orders'][0]['customer_payment_sar']['basis'] = 'salla_list_paid'
    first = calculate(state(), inputs)
    saved = deepcopy(statement_record(first, 'order-one', 'salla'))
    later = deepcopy(inputs)
    later['orders'][0]['customer_payment_sar'].update(
        basis='salla_order_fx', shares={'salla': '370.00'}, paid='370.00')
    second = calculate(first, later)
    assert statement_record(second, 'order-one', 'salla') == saved
    assert provider_row(second, 'salla')['known_net'] == '371.55'


def test_first_statement_cannot_reprice_an_existing_native_payment_fx_basis():
    inputs, _ = foreign_inputs()
    empty = deepcopy(inputs)
    empty['provider_statements'] = []
    first = calculate(state(), empty)
    later = deepcopy(inputs)
    later['orders'][0]['customer_payment_sar'].update(shares={'salla': '400.00'}, paid='400.00')
    second = calculate(first, later)
    assert statement_record(second, 'order-one', 'salla') is None
    assert commission_entries(second) == []
    assert provider_claims(second) == provider_claims(first)
    assert any(row['code'] == 'provider_statement_fx_conflict' for row in second['engine']['issues'])


def test_foreign_statement_prices_only_the_external_share_beside_a_wallet():
    document = statement(principal='225.00')
    inputs = sources([document], total='100.00', wallet='40.00')
    order = inputs['orders'][0]
    order.update(currency='AED', payment={'provider': 'salla', 'gross': '100.00'},
        customer_payment_sar={'currency': 'AED', 'native': {'salla': '60.00', 'wallet': '40.00'},
                              'shares': {'salla': '225.00', 'wallet': '150.00'},
                              'paid': '375.00', 'basis': 'salla_order_fx'})
    value = calculate(state(), inputs)
    assert provider_claims(value)['salla']['confirmed'] == '60.00'
    assert provider_row(value, 'salla')['known_net'] == '221.55'
    assert statement_record(value, 'order-one', 'salla')['wallet_amount'] == '40.00'
    assert value['movements'] == []


def test_one_foreign_order_keeps_distinct_native_provider_shares_and_sar_fees():
    documents = [statement('salla', '225.00', '3.45'), statement('tabby', '150.00', '4.00')]
    inputs = sources(documents, total='100.00')
    inputs['orders'][0].update(currency='AED', payment={'provider': 'salla', 'gross': '100.00'},
        customer_payment_sar={'currency': 'AED', 'native': {'salla': '60.00', 'tabby': '40.00'},
                              'shares': {'salla': '225.00', 'tabby': '150.00'},
                              'paid': '375.00', 'basis': 'salla_order_fx'})
    value = calculate(state(), inputs)
    assert {p: c['confirmed'] for p, c in provider_claims(value).items()} == {'salla': '60.00', 'tabby': '40.00'}
    assert provider_row(value, 'salla')['known_net'] == '221.55'
    assert provider_row(value, 'tabby')['known_net'] == '146.00'
    assert sorted((r['party_id'], r['currency'], r['amount']) for r in commission_entries(value)) == [
        ('salla', 'SAR', '3.45'), ('tabby', 'SAR', '4.00')]
    assert value['movements'] == []


def test_later_native_payment_keeps_original_receipt_and_sar_commission():
    from operational_order_payment_events import entries
    inputs, _ = foreign_inputs()
    first = calculate(state(), inputs)
    receipt, = deepcopy(entries(first, 'order-one'))
    later = deepcopy(inputs)
    later['provider_statements'] = []
    order = later['orders'][0]
    order['statement_order_total'] = order['payment']['gross'] = '125.00'
    order['payment']['order_page_balance'].update(paid='125.00', gross='125.00')
    order['customer_payment_sar'].update(native={'salla': '125.00'}, shares={'salla': '468.75'}, paid='468.75')
    second = calculate(first, later)
    assert entries(second, 'order-one')[0] == receipt
    assert [r['amount'] for r in entries(second, 'order-one')] == ['100.00', '25.00']
    assert provider_claims(second)['salla']['confirmed'] == '125.00'
    assert provider_row(second, 'salla')['known_net'] == '465.30'
    assert len(commission_entries(second)) == 1


def test_native_currency_reexport_cannot_replace_a_frozen_sar_fee_proof():
    from operational_provider_statement_intake import normalize_statement
    from operational_provider_statement_reconciliation import statement_document
    from tests.test_operational_balance_statement_intake import content, sale, workbook
    inputs, _ = foreign_inputs('tabby', currency='AED')
    first = calculate(state(), inputs)
    saved = deepcopy(statement_record(first, 'order-one', 'tabby'))
    book = workbook('tabby', [sale(**{'Currency': 'AED', 'Order Amount': 100,
        'Sale/Refund Date': '2026-11-03', 'Refundable Commission': 1, 'Non Refundable Commission': 0,
        'Fixed Fee': 0, 'Total Fee': 1, 'VAT Amount': 0, 'VAT Rate': 0,
        'Total Deduction': 1, 'Transferred amount': 99})])
    replacement = statement_document('owner', 'owner', 'synthetic-native-export.xlsx',
        normalize_statement(content(book)), FILE_AT)
    later = deepcopy(inputs)
    later['provider_statements'] = [replacement]
    second = calculate(first, later)
    assert statement_record(second, 'order-one', 'tabby') == saved
    assert [(r['currency'], r['amount']) for r in commission_entries(second)] == [('SAR', '3.45')]
