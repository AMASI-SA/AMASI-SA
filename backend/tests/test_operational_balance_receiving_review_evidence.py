"""Invoice evidence is a read-only explanation, never a payment allocation."""
from copy import deepcopy

from test_operational_balance_receiving_correction import fixture


def review(state, invoice, coverage, **kwargs):
    from operational_receiving_review_evidence import review_evidence
    return review_evidence(state, invoice, coverage, **kwargs)


def test_supplier_payment_is_not_reported_as_payment_of_this_invoice():
    state, invoice, key, coverage = fixture()
    state['movements'] = [
        {'id': 'supplier-payment', 'party_type': 'supplier', 'party_id': invoice['supplier_id'],
         'kind': 'payment', 'direction': 'outgoing', 'currency': 'SAR', 'amount': '100.00', 'date': '2026-09-05', 'allocations': [],
         'notes': 'private detail that must not enter this explanation'},
        {'id': 'other-payment', 'party_type': 'supplier', 'party_id': 'another-supplier',
         'currency': 'SAR', 'amount': '17.50', 'allocations': []},
    ]
    before = deepcopy(state)
    evidence = review(state, invoice, coverage)
    assert evidence['read_only'] is True and evidence['posting_allowed'] is False
    assert evidence['invoice']['id'] == invoice['id']
    assert evidence['operational']['movements'] == [{
        'id': 'supplier-payment', 'kind': 'payment', 'direction': 'outgoing', 'currency': 'SAR', 'amount': '100.00',
        'date': '2026-09-05', 'invoice_allocations': [], 'other_allocations': [],
        'allocation_coverage': 'unallocated', 'unallocated_amount': '100.00',
    }]
    assert 'private detail' not in repr(evidence) and 'other-payment' not in repr(evidence)
    assert state == before


def test_exact_invoice_allocation_is_kept_separate_from_another_invoice():
    state, invoice, key, coverage = fixture()
    state['engine']['obligations']['other-debt'] = {
        'id': 'other-debt', 'kind': 'supplier', 'party_type': 'supplier',
        'party_id': invoice['supplier_id'], 'source_invoice_id': 'another-invoice', 'currency': 'SAR',
    }
    state['movements'] = [{
        'id': 'mixed', 'party_type': 'supplier', 'party_id': invoice['supplier_id'],
        'kind': 'payment', 'direction': 'outgoing', 'currency': 'SAR', 'amount': '20.00',
        'allocations': [{'obligation_id': key, 'amount': '5.00'},
                        {'obligation_id': 'other-debt', 'amount': '10.00'}],
    }]
    evidence = review(state, invoice, coverage)
    movement = evidence['operational']['movements'][0]
    assert movement['invoice_allocations'] == [{'obligation_id': key, 'amount': '5.00'}]
    assert movement['other_allocations'] == [{'obligation_id': 'other-debt', 'amount': '10.00',
                                             'invoice_id': 'another-invoice'}]
    # The current invoice leg is in a different currency in this fixture.
    assert movement['allocation_coverage'] == 'requires_review'
    assert movement['unallocated_amount'] is None


def test_opening_remains_an_opening_and_does_not_assert_invoice_coverage():
    state, invoice, key, coverage = fixture()
    state['openings'] = {
        'supplier-opening': {'id': 'supplier-opening', 'party_type': 'supplier',
            'party_id': invoice['supplier_id'], 'currency': 'SAR', 'amount': '400.00',
            'direction': 'for_party', 'approved_at': state['started_at']},
        'other-opening': {'id': 'other-opening', 'party_type': 'supplier',
            'party_id': 'other', 'currency': 'SAR', 'amount': '17.50'},
    }
    evidence = review(state, invoice, coverage)
    assert evidence['operational']['openings'] == [{
        'id': 'supplier-opening', 'currency': 'SAR', 'amount': '400.00',
        'direction': 'for_party', 'approved_at': state['started_at'],
    }]
    assert evidence['opening_invoice_coverage_verified'] is False
    assert evidence['invoice']['source_currency'] == 'SAR'
    assert evidence['current_invoice_obligations'][0]['currency'] == 'QAR'
    assert evidence['unmatched_components'][0]['source_amount_sar'] == '17.50'


def test_invalid_or_dangling_allocations_never_become_known_unallocated_money():
    state, invoice, key, coverage = fixture()
    for allocation in ({'obligation_id': 'missing-debt', 'amount': '1.00'},
                       {'obligation_id': key, 'amount': '30.00'}):
        state['movements'] = [{'id': 'unclear', 'party_type': 'supplier',
            'party_id': invoice['supplier_id'], 'kind': 'payment', 'direction': 'outgoing', 'currency': 'SAR', 'amount': '20.00',
            'allocations': [allocation]}]
        row = review(state, invoice, coverage)['operational']['movements'][0]
        assert row['allocation_coverage'] == 'requires_review'
        assert row['unallocated_amount'] is None


def test_owner_and_invoice_mismatch_refuse_explanation():
    import pytest
    state, invoice, key, coverage = fixture()
    before = deepcopy(state)
    for changed in ({**invoice, 'user_id': 'another-owner'},
                    {**invoice, 'id': 'another-invoice'}):
        with pytest.raises(ValueError, match='supplier_review_evidence_scope_invalid'):
            review(state, changed, coverage)
    assert state == before


def test_large_evidence_fails_explicitly_instead_of_truncating_payments():
    import pytest
    state, invoice, key, coverage = fixture()
    state['movements'] = [{
        'id': str(index) + ('x' * 200), 'party_type': 'supplier', 'party_id': invoice['supplier_id'],
        'kind': 'payment', 'direction': 'outgoing', 'currency': 'SAR', 'amount': '10.00', 'allocations': [],
    } for index in range(3000)]
    with pytest.raises(ValueError, match='supplier_review_evidence_capacity_exceeded'):
        review(state, invoice, coverage)


def test_foreign_owner_record_cannot_be_disclosed_under_matching_supplier_id():
    import pytest
    state, invoice, key, coverage = fixture()
    row = {'id': 'private-other-owner', 'user_id': 'other-owner',
        'party_type': 'supplier', 'party_id': invoice['supplier_id'], 'currency': 'SAR',
        'amount': '100.00', 'allocations': []}
    for field, value in [('movements', [row]), ('openings', {'foreign': row})]:
        changed = {**state, field: value}
        with pytest.raises(ValueError, match='supplier_review_evidence_scope_invalid'):
            review(changed, invoice, coverage)


def test_only_outgoing_payments_have_a_known_payment_allocation_remainder():
    state, invoice, key, coverage = fixture()
    state['engine']['obligations'][key]['currency'] = 'SAR'
    payment = {'id': 'part-paid', 'party_type': 'supplier', 'party_id': invoice['supplier_id'],
        'kind': 'payment', 'direction': 'outgoing', 'currency': 'SAR', 'amount': '20.00',
        'allocations': [{'obligation_id': key, 'amount': '5.00'}]}
    state['movements'] = [payment]
    row = review(state, invoice, coverage)['operational']['movements'][0]
    assert row['allocation_coverage'] == 'partly_allocated'
    assert row['unallocated_amount'] == '15.00'
    for changes in ({'kind': 'adjustment'}, {'kind': 'reversal'}, {'direction': 'incoming'}):
        state['movements'] = [{**payment, **changes}]
        row = review(state, invoice, coverage)['operational']['movements'][0]
        assert row['allocation_coverage'] == 'requires_review'
        assert row['unallocated_amount'] is None
