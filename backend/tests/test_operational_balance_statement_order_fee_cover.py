"""An actual order-total fee does not revalue an already booked foreign payment."""
from copy import deepcopy

import pytest

from operational_provider_statement_fees import commission_entries
from operational_provider_statement_reconciliation import build_review
from tests.test_operational_balance_statement_fx import foreign_inputs, provider_row
from tests.test_operational_statement_payment import calculate, provider_claims, state


def paid_before_statement(*, statement_total='151.00', historical_sar='149.00'):
    inputs, document = foreign_inputs(native='12.50', sar=historical_sar,
        statement_principal=statement_total, fee='4.15', currency='KWD')
    without_file = deepcopy(inputs)
    without_file['provider_statements'] = []
    booked = calculate(state(), without_file)
    assert provider_claims(booked)['salla']['confirmed'] == '12.50'
    return booked, inputs, document


def test_original_salla_order_total_prices_fee_without_revaluing_booked_principal():
    booked, inputs, document = paid_before_statement()
    before = deepcopy((booked, inputs))
    result = calculate(booked, inputs)

    assert provider_claims(result) == provider_claims(booked)
    assert all(result['engine']['facts'].get(key) == value
               for key, value in booked['engine']['facts'].items())
    assert result['engine']['provider_sar_basis'] == booked['engine']['provider_sar_basis']
    assert result['movements'] == booked['movements']
    commission, = commission_entries(result)
    assert (commission['currency'], commission['amount']) == ('SAR', '4.15')
    assert provider_row(result, 'salla')['known_gross'] == '149.00'
    assert provider_row(result, 'salla')['actual_statement_fees'] == '4.15'
    assert provider_row(result, 'salla')['known_net'] == '144.85'
    review = build_review(result, document, 'owner')
    assert review['rows'][0]['reason_code'] == 'statement_order_total_fee_only'
    assert review['rows'][0]['fee_evidence_applied'] is True
    assert review['rows'][0]['can_confirm'] is False
    assert not any(row['code'] == 'provider_statement_order_total_conflict'
                   for row in result['engine']['issues'])
    assert (booked, inputs) == before


def test_fee_only_cover_survives_replay_and_missing_source_without_duplicate_expense():
    booked, inputs, _ = paid_before_statement()
    first = calculate(booked, inputs)
    commission, = commission_entries(first)
    absent = deepcopy(inputs)
    absent['provider_statements'] = []
    second = calculate(first, absent)
    assert commission_entries(second) == [commission]
    assert provider_claims(second) == provider_claims(booked)
    assert second['movements'] == booked['movements']


def test_actual_fee_keeps_sar_precision_when_statement_total_is_below_old_valuation():
    booked, inputs, _ = paid_before_statement(statement_total='147.00')
    result = calculate(booked, inputs)
    commission, = commission_entries(result)
    assert (commission['currency'], commission['amount']) == ('SAR', '4.15')
    assert provider_claims(result) == provider_claims(booked)
    assert result['engine']['provider_sar_basis'] == booked['engine']['provider_sar_basis']


def test_unbooked_payment_cannot_use_statement_total_to_establish_a_new_native_amount():
    _, inputs, _ = paid_before_statement()
    result = calculate(state(), inputs)
    assert commission_entries(result) == []
    assert provider_claims(result)['salla']['confirmed'] == '12.50'


def test_reexport_does_not_register_the_same_actual_sar_commission_twice():
    from tests.test_operational_statement_payment import statement
    booked, inputs, _ = paid_before_statement()
    duplicate = statement(principal='151.00', fee='4.15', reference='998877')
    inputs['provider_statements'].append(duplicate)
    first = calculate(booked, inputs)
    commission, = commission_entries(first)
    replayed = calculate(first, inputs)
    assert commission_entries(replayed) == [commission]
    assert provider_claims(replayed) == provider_claims(booked)


def test_later_rate_changes_do_not_revalue_original_payment_or_actual_sar_commission():
    booked, inputs, _ = paid_before_statement()
    first = calculate(booked, inputs)
    changed = deepcopy(inputs)
    changed['orders'][0]['customer_payment_sar'].update(shares={'salla': '153.00'}, paid='153.00')
    result = calculate(first, changed)
    assert commission_entries(result) == commission_entries(first)
    assert provider_claims(result) == provider_claims(booked)
    before = booked['engine']['provider_sar_basis']['provider:order-one']
    after = result['engine']['provider_sar_basis']['provider:order-one']
    assert {key: after[key] for key in before} == before
    assert after['conflict'] is True
    assert any(row['code'] == 'provider_sar_basis_conflict' for row in result['engine']['issues'])


@pytest.mark.parametrize('field,value', [
    ('receipt_fingerprint', '0' * 64), ('receipt_id', 'nonexistent-receipt'),
    ('source_file_hash', '0' * 64), ('source_row_fingerprint', '0' * 64),
    ('owner_id', 'another-owner'), ('provider', 'tabby'),
    ('principal_semantics', 'unknown'),
])
def test_resealed_fee_cover_cannot_change_its_receipt_owner_or_original_source(field, value):
    from operational_statement_payment import PREFIX, proof_hash
    booked, inputs, _ = paid_before_statement()
    result = calculate(booked, inputs)
    proof = result['engine']['facts'][PREFIX + 'order-one:salla']
    proof['statement_fx'][field] = value
    proof['proof_hash'] = proof_hash(proof)
    assert commission_entries(result) == []
    assert provider_claims(result) == provider_claims(booked)


def test_added_payment_keeps_its_receipt_separate_and_original_commission_intact():
    from operational_order_payment_events import entries
    booked, inputs, _ = paid_before_statement()
    first = calculate(booked, inputs)
    original_receipt, = entries(first, 'order-one')
    later = deepcopy(inputs)
    order = later['orders'][0]
    order['statement_order_total'] = order['payment']['gross'] = '14.50'
    order['payment']['order_page_balance'].update(gross='14.50', paid='14.50')
    order['customer_payment_sar'].update(native={'salla': '14.50'},
        shares={'salla': '172.84'}, paid='172.84')
    result = calculate(first, later)
    receipts = entries(result, 'order-one')
    assert len(receipts) == 2 and receipts[0] == original_receipt
    assert receipts[1]['amount'] == '2.00'
    assert commission_entries(result) == commission_entries(first)
    assert provider_claims(result)['salla']['confirmed'] == '14.50'


def test_tabby_transaction_amount_does_not_inherit_salla_order_total_semantics():
    inputs, _ = foreign_inputs('tabby', native='12.50', sar='149.00',
        statement_principal='151.00', fee='4.15', currency='KWD')
    prior = deepcopy(inputs)
    prior['provider_statements'] = []
    booked = calculate(state(), prior)
    result = calculate(booked, inputs)
    assert commission_entries(result) == []
    assert provider_claims(result) == provider_claims(booked)


@pytest.mark.parametrize('ambiguity', ['wallet', 'split', 'refund', 'unapproved_file'])
def test_fee_only_order_total_does_not_admit_ambiguous_or_unapproved_sources(ambiguity):
    booked, inputs, document = paid_before_statement()
    order = inputs['orders'][0]
    if ambiguity == 'wallet':
        order['statement_wallet'] = {'amount': '1.00', 'source': 'canonical_customer_wallet'}
    elif ambiguity == 'split':
        order['payment']['split'] = {'tenders': [
            {'provider': 'salla', 'amount': '11.50'}, {'provider': 'tabby', 'amount': '1.00'}]}
    elif ambiguity == 'refund':
        order['payment']['refunds'] = [{'id': 'native-refund', 'amount': '1.00',
            'status': 'executed', 'refunded_at': '2026-11-04T12:00:00+00:00'}]
    else:
        document['uploaded_by'] = 'unapproved-staff'
    result = calculate(booked, inputs)
    assert commission_entries(result) == []
    assert result['movements'] == booked['movements']


def test_actual_sar_fee_does_not_require_a_new_fx_rate_when_native_receipt_is_known():
    inputs, _ = foreign_inputs(native='12.50', sar='151.00', fee='4.15',
        currency='KWD', with_fx=False)
    prior = deepcopy(inputs)
    prior['provider_statements'] = []
    booked = calculate(state(), prior)
    result = calculate(booked, inputs)
    commission, = commission_entries(result)
    assert (commission['currency'], commission['amount']) == ('SAR', '4.15')
    assert provider_claims(result) == provider_claims(booked)
    assert result['engine'].get('provider_sar_basis') == booked['engine'].get('provider_sar_basis')


def test_new_order_total_cannot_replace_a_previously_frozen_historical_fee():
    inputs, _ = foreign_inputs(native='12.50', sar='149.00', fee='4.15', currency='KWD')
    first = calculate(state(), inputs)
    replacement, _ = foreign_inputs(native='12.50', sar='149.00',
        statement_principal='151.00', fee='4.30', currency='KWD')
    result = calculate(first, replacement)
    assert commission_entries(result) == commission_entries(first)
    assert provider_claims(result) == provider_claims(first)


def test_real_mongo_late_actual_fee_survives_source_refresh_storage_reload_and_replay():
    from operational_balance_service import refresh
    from operational_balance_store import STATES, read
    from operational_statement_payment_sources import COLLECTION
    from tests.test_operational_balance_integration import run
    from tests.test_operational_balance_statement_fx import foreign_source_document
    from tests.test_operational_statement_payment import NOW, statement

    async def scenario(db):
        await db[STATES].insert_one(state())
        source = foreign_source_document()
        await db.unified_orders.insert_one(source)
        booked = await refresh(db, 'owner', clock=NOW)
        original_claims = deepcopy(provider_claims(booked))
        original_facts = deepcopy(booked['engine']['facts'])
        original_valuation = deepcopy(booked['engine']['provider_sar_basis'])
        document = statement(principal='376.00')
        await db[COLLECTION].insert_one(document)

        await refresh(db, 'owner', clock=NOW)
        loaded = await read(db, 'owner')
        from operational_statement_payment import statement_record
        assert statement_record(loaded, str(source['salla_order_id']), 'salla') is not None
        commission, = commission_entries(loaded)
        assert (commission['currency'], commission['amount']) == ('SAR', '3.45')
        assert provider_claims(loaded) == original_claims
        assert all(loaded['engine']['facts'].get(key) == value for key, value in original_facts.items())
        assert loaded['engine']['provider_sar_basis'] == original_valuation
        assert provider_row(loaded, 'salla')['known_gross'] == '375.00'
        assert provider_row(loaded, 'salla')['known_net'] == '371.55'
        assert build_review(loaded, document, 'owner')['rows'][0]['fee_evidence_applied'] is True

        replayed = await refresh(db, 'owner', clock='2026-11-12T13:00:00+00:00')
        assert commission_entries(replayed) == [commission]
        assert provider_claims(replayed) == original_claims
        assert replayed['movements'] == booked['movements']

    run(scenario)


@pytest.mark.parametrize('indexed', [False, True])
def test_native_ledger_preserves_original_payment_row_and_adds_only_the_sar_commission(indexed):
    from operational_balance_access import AccessPolicy
    from operational_balance_service import report
    from operational_balance_workspace import ledger_items, _index_ledger_sources
    booked, inputs, _ = paid_before_statement()
    result = calculate(booked, inputs)
    resource = {'kind': 'provider', 'id': 'salla', 'currency': 'SAR', 'name': 'salla',
        'access': {'movements': 'all', 'balance': True}}
    policy = AccessPolicy({'id': 'owner'}, 'owner', True, True, 1, (), [])

    def journal(value):
        computed = report(value, provider_balances_net=True, provider_balances_sar=True)
        source = _index_ledger_sources(value, computed, [resource])['provider', 'salla', 'SAR'] if indexed else None
        return ledger_items(value, computed, resource, policy, sources=source)

    before = journal(booked)
    after = journal(result)
    assert len(before) == 1 and before[0]['reason'] == 'provider_payment'
    principal, = [row for row in after if row['reason'] == 'provider_payment']
    assert principal == before[0]
    fee, = [row for row in after if row['reason'] == 'provider_commission']
    assert (fee['amount'], fee['currency'], fee['side']) == ('4.15', 'SAR', 'for_party')
    assert len(after) == 2
