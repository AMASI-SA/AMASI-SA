"""Synthetic legacy invoice currency errors; correction is not a payment or FX."""
from copy import deepcopy

import pytest

from test_operational_balance_receiving_coverage import state as saved_state, invoice as source_invoice, save
from operational_receiving_coverage import compare_receiving
from operational_receipt_currency_repair import proposal, apply_correction


def sample():
    state, invoice = saved_state(), source_invoice(pieces=('piece-one',))
    state.update(openings={}, movements=[], supplier_returns=[], supplier_adjustments=[], native_purchase_links={})
    key = save(state, invoice, 'piece-one', currency='QAR', link=False)
    coverage = compare_receiving(state, [invoice], owner='shop')['rows'][0]
    state.update(revision=7, requests={}, audit=[])
    state['engine']['obligations'][key].update(expected='0.00', returned_amount='0.00',
        business_date='2026-09-03')
    proofs = {'piece-one': {'order_id': 'order', 'event_id': 'scan',
        'order_number': '11', 'order_item_id': 'salla:11:line', 'unit_index': 1}}
    state['movements'] = [dict(id='actual-sar-payment', party_type='supplier', party_id='maker',
        currency='SAR', kind='payment', direction='outgoing', amount='100.00', allocations=[])]
    return state, invoice, key, coverage, proofs


def preview(state, invoice, coverage, proofs, **kwargs):
    return proposal(state, invoice, coverage, proofs=proofs, cross_claim=False,
                    native_conflict=False, **kwargs)


def test_repair_preserves_cash_facts_and_history_and_reconciles_in_source_currency():
    from operational_balance_engine import reconcile
    state, invoice, key, coverage, proofs = sample()
    before = deepcopy(state)
    plan = preview(state, invoice, coverage, proofs)
    assert plan['can_correct'] is True
    assert state == before
    assert plan['legs'] == [dict(obligation_id=key, receipt_id='receipt:test-invoice:piece-one:product',
        piece_id='piece-one', component='product', amount='17.50', before_currency='QAR', after_currency='SAR')]
    apply_correction(state, plan, actor='shop', stamp='2026-09-05T00:00:00Z')
    assert state['engine']['obligations'][key]['currency'] == 'SAR'
    assert state['engine']['obligations'][key]['confirmed'] == '17.50'
    assert state['engine']['obligations'][key]['business_date'] == '2026-09-03'
    assert state['movements'] == before['movements'] and state['openings'] == before['openings']
    original_facts = before['engine']['facts']
    assert all(state['engine']['facts'][k] == v for k, v in original_facts.items())
    proof = next(v for k, v in state['engine']['facts'].items() if k.startswith('receipt_currency_repair:'))
    assert proof['before'][key] == before['engine']['obligations'][key]
    assert proof['after'][key] == state['engine']['obligations'][key]
    assert proof['approved_by'] == 'shop'
    saved = deepcopy(state)
    apply_correction(state, plan, actor='shop', stamp='2026-09-05T00:00:01Z')
    assert state == saved
    result = reconcile(state, {'supplier_receipts': [dict(id='test-invoice:piece-one:product',
        order_id='order', item_id='piece-one', supplier_id='maker', currency='SAR', amount='17.50',
        accepted_at=invoice['approved_at'], invoice_id=invoice['id'], component_fully_invoiced=True)]},
        '2026-09-05T00:00:00Z')
    assert result['engine']['obligations'][key]['currency'] == 'SAR'
    assert result['movements'] == before['movements']
    assert not any(i['code'] == 'supplier_invoice_currency_conflict' for i in result['engine']['issues'])


@pytest.mark.parametrize('change', ['allocation', 'foreign-payment', 'opening', 'gross', 'return',
    'proof', 'source-conflict', 'extra', 'reclassified', 'missing-movements', 'duplicate-unit', 'tax-breakdown'])
def test_uncertain_or_settled_currency_is_not_reinterpreted(change):
    state, invoice, key, coverage, proofs = sample()
    if change == 'allocation':
        state['movements'][0]['allocations'] = [dict(obligation_id=key, amount='1.00')]
    elif change == 'foreign-payment': state['movements'][0]['currency'] = 'QAR'
    elif change == 'opening':
        state['openings'] = {'opening': dict(party_type='supplier', party_id='maker', currency='SAR', amount='1.00')}
    elif change == 'gross': state['engine']['obligations'][key]['confirmed'] = '16.50'
    elif change == 'return': state['supplier_returns'] = [dict(receipt_id='test-invoice:piece-one:product')]
    elif change == 'proof': proofs = {}
    elif change == 'source-conflict': invoice['currency'] = 'QAR'
    elif change == 'extra': coverage['extra_saved_count'] = 1
    elif change == 'reclassified': state['engine']['obligations'][key]['superseded'] = True
    elif change == 'missing-movements': del state['movements']
    elif change == 'duplicate-unit':
        state['engine']['facts']['receipt:another:piece-one:product'] = deepcopy(
            state['engine']['facts']['receipt:test-invoice:piece-one:product'])
    elif change == 'tax-breakdown':
        state['engine']['facts']['receipt:test-invoice:piece-one:product'].update(net_amount='15.00', tax_amount='2.50')
    before = deepcopy(state)
    result = preview(state, invoice, coverage, proofs)
    assert result['can_correct'] is False and result['legs'] == [] and result['reasons']
    assert state == before


def test_review_is_invoice_bound_and_native_conflict_withholds_every_leg():
    state, invoice, key, coverage, proofs = sample()
    before = deepcopy(state)
    for options in ({'cross_claim': True}, {'native_conflict': True}):
        result = proposal(state, invoice, coverage, proofs=proofs,
            **{'cross_claim': False, 'native_conflict': False, **options})
        assert result['can_correct'] is False and result['legs'] == []
    plan = preview(state, invoice, coverage, proofs)
    state['engine']['obligations'][key]['confirmed'] = '16.00'
    changed = deepcopy(state)
    with pytest.raises(ValueError): apply_correction(state, plan, actor='shop', stamp='2026-09-05T00:00:00Z')
    assert state == changed and before != changed
