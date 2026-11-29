"""Actual projected canonical reads must preserve payment proof, without writes.

Included by the standard operational-balance CI test glob.

All identities, amounts and XLSX rows are existing synthetic fixture values.
No production orders, API calls or match confirmations are involved.
"""
from copy import deepcopy

from mongomock_motor import AsyncMongoMockClient
import pytest

from operational_provider_statement_reconciliation import _external_evidence, build_review
from test_operational_balance_statement_reconciliation import document, saved_state, with_policy


async def projected_review(*, nested_method=None, root_method='mada', remaining=None,
                           native_duplicate=False, currency='SAR', remove_payment_field=None):
    state = with_policy(saved_state('salla'))
    state['engine']['facts'].clear()
    state['engine']['obligations'].clear()
    order = state['engine']['provider_fee_inputs']['orders']['order-one']
    order['currency'] = currency
    order['payment'].update(currency=currency, payment_method='mada')
    state['engine']['provider_fee_inputs']['policies'][0].update(
        provider='salla', currency=currency, payment_method='mada')
    raw = {
        'id': 'order-one', 'reference_id': '1001', 'currency': currency,
        'payment_method': root_method, 'date': order['created_at'], 'updated_at': order['updated_at'],
        'payment': {'status': 'captured', 'reference': 'paid-one', 'paid_amount': '100.00',
                    'paid_at': order['payment']['captures'][0]['captured_at']},
        'customer': {'email': 'unneeded-synthetic@example.invalid'},
        'payment_actions': {'cancel_action': {'token': 'unneeded-synthetic-token'}},
    }
    if nested_method is not None:
        raw['payment']['method'] = nested_method
    if remaining is not None:
        raw['payment_actions']['remaining_action'] = remaining
    if remove_payment_field is not None:
        raw['payment'].pop(remove_payment_field)
    db = AsyncMongoMockClient()['synthetic_canonical_payment_projection']
    await db.unified_orders.insert_one({
        'user_id': 'owner', 'order_number': '1001', 'raw_by_source': {'salla_direct': deepcopy(raw)}})
    # Another owner's contradictory source must never affect this review.
    await db.unified_orders.insert_one({
        'user_id': 'other', 'order_number': '1001',
        'raw_by_source': {'salla_direct': {'id': 'another-order', 'payment_method': 'tabby'}}})
    if native_duplicate:
        await db.payment_transactions.insert_one({
            'user_id': 'owner', 'provider': 'salla', 'order_reference_id': '1001',
            'provider_id': 'independent-native-payment', 'status': 'captured',
            'amount': '100.00', 'currency': currency})
    statement = document('salla')
    collections = ('unified_orders', 'payment_transactions', 'payment_refunds',
                   'mz2_customer_refund_payments')
    before_db = {name: await db[name].find({}).to_list(length=None) for name in collections}
    before_inputs = deepcopy((state, statement, raw))
    external = await _external_evidence(db, 'owner', statement, state)
    view = build_review(state, statement, 'owner', external)
    assert view['bank_posting_allowed'] is False
    assert (state, statement, raw) == before_inputs
    assert {name: await db[name].find({}).to_list(length=None) for name in collections} == before_db
    return view['rows'][0], external


@pytest.mark.asyncio
async def test_root_routed_salla_capture_survives_actual_projected_read():
    row, _ = await projected_review()
    assert row['can_confirm'] is True, row
    assert row['allowed_actions'] == ['record_missing_capture']
    assert row['reason_code'] == 'statement_missing_capture_ready'
    assert row['proposed_effect']['remaining_before'] == '0.00'
    assert row['proposed_effect']['remaining_after'] == '100.00'
    assert row['proposed_effect']['bank_posting_allowed'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'root_method': 'tabby'},
    {'remaining': {'paid_amount': '90.00'}},
    {'remaining': {'remaining_amount': '10.00'}},
])
async def test_current_canonical_contradiction_cannot_be_dropped_before_missing_capture_review(changes):
    row, _ = await projected_review(nested_method='mada', **changes)
    assert row['can_confirm'] is False, row
    assert row['allowed_actions'] == []
    assert 'proposed_effect' not in row


@pytest.mark.asyncio
async def test_consistent_remaining_proof_is_retained_without_unrelated_raw_fields():
    remaining = {'paid_amount': '100.00', 'remaining_amount': '0.00'}
    row, external = await projected_review(nested_method='mada', remaining=remaining)
    assert row['can_confirm'] is True
    raw = external['by_number']['1001'][0]['record']['raw_by_source']['salla_direct']
    assert raw['payment_actions']['remaining_action'] == remaining
    assert 'customer' not in raw
    assert 'cancel_action' not in raw.get('payment_actions', {})


@pytest.mark.asyncio
async def test_independent_native_payment_still_blocks_a_second_capture():
    row, _ = await projected_review(nested_method='mada', native_duplicate=True)
    assert row['can_confirm'] is False
    assert row['reason_code'] == 'statement_native_duplicate_review'
    assert row['allowed_actions'] == []


@pytest.mark.asyncio
async def test_foreign_order_currency_is_not_matched_to_sar_settlement_by_period_or_amount():
    row, _ = await projected_review(nested_method='mada', currency='USD')
    assert row['can_confirm'] is False
    assert row['reason_code'] == 'statement_provider_or_currency_conflict'
    assert row['allowed_actions'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['reference', 'paid_at', 'paid_amount'])
async def test_incomplete_capture_proof_remains_unconfirmable(field):
    row, _ = await projected_review(nested_method='mada', remove_payment_field=field)
    assert row['can_confirm'] is False
    assert row['allowed_actions'] == []
    assert 'proposed_effect' not in row
