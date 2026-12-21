"""A planned owner review must not transfer historical money or native proof."""
from copy import deepcopy

import pytest

from operational_balance_store import digest
from test_operational_balance_external_executor_confirmation import released_fixture
from test_operational_courier_dispatch import LATER, PARTY


def fixture():
    state, data, source, driver, row = released_fixture(confirmed=False)
    row.update(active=True, status=row.pop('prior_assignment_status'))
    for key in ('unassigned_at', 'unassigned_by', 'unassignment_reason'):
        row.pop(key, None)
    payload = {'assignment_id': row['id'], 'order_id': '100', 'order_number': '10',
               'courier_party_id': PARTY, 'reason': 'Owner reviewed actual external delivery',
               'expected_session_scope': digest(['owner', 'owner']), 'visible': True}
    return state, data, source, row, payload


def test_planned_external_review_reuses_actual_source_admission_without_writing():
    from operational_delivery_executor_review import proposal
    state, data, source, row, payload = fixture()
    before = deepcopy((state, data))
    result, candidate = proposal(state, source, data, row, payload, owner='owner', actor='owner', stamp=LATER)
    assert result['can_confirm'] is True
    assert result['before']['driver_id'] == row['driver_id']
    assert result['after']['courier_party_id'] == PARTY
    assert result['financial_effect'] == 'no_fee_cash_or_posting'
    assert candidate['original_assignment']['id'] == row['id']
    assert (state, data) == before


@pytest.mark.parametrize('change', ['actor', 'money', 'source_status', 'assignment', 'courier', 'created'])
def test_invalid_or_financial_review_is_held(change):
    from operational_delivery_executor_review import proposal
    state, data, source, row, payload = fixture()
    actor = 'owner'
    if change == 'actor': actor = 'employee'
    elif change == 'money': state['engine']['facts']['shipping:100:base_shipping'] = {'amount': '20.00'}
    elif change == 'source_status': source['raw_by_source']['salla_direct']['status'] = 'canceled'
    elif change == 'assignment': row['active'] = False
    elif change == 'courier': payload['courier_party_id'] = 'not-the-approved-courier'
    elif change == 'created': source['raw_by_source']['salla_direct']['created_at'] = '2026-10-01T00:00:00+00:00'
    before = deepcopy((state, data))
    with pytest.raises(ValueError, match='executor_confirmation_'):
        proposal(state, source, data, row, payload, owner='owner', actor=actor, stamp=LATER)
    assert (state, data) == before
