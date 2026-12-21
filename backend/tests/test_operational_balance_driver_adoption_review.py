"""Actual bounded proposal/model behavior; no incidental customer data."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from operational_balance_store import digest
from operational_driver_adoption_service import _proposal
from operational_driver_adoption_routes import PreviewInput, ConfirmInput
from operational_web_page_policy import enforce_operational_web_pages
from test_operational_balance_driver_delivery_adoption import fixture
from test_operational_courier_dispatch import OBSERVED


def payload():
    return {'order_numbers': ['10'], 'driver_id': 'synthetic-driver', 'amount': '20.00',
        'created_from': '2026-11-01', 'expected_session_scope': digest(['owner', 'owner']), 'visible': True}


def test_bounded_actual_proposal_exposes_prior_money_and_no_cash_effect():
    state, data, source, driver = fixture()
    before = deepcopy((state, data))
    body = payload()
    result, values = _proposal(state, [source], [driver], [], [], [], body, 'owner', 'owner', OBSERVED)
    assert result['can_confirm'] is True and result['new_count'] == 1
    assert result['fee_total'] == '20.00' and result['cash_effect'] == result['opening_change'] == '0.00'
    assert result['items'][0]['collection_review'] == 'independent_original_evidence_required'
    assert len(values) == 1 and values[0]['collection_attested'] is False
    assert (state, data) == before
    changed = deepcopy(source)
    changed['raw_by_source']['salla_direct']['updated_at'] = '2026-11-27T10:00:00+00:00'
    later, _ = _proposal(state, [changed], [driver], [], [], [], body, 'owner', 'owner', '2026-11-28T00:00:00+00:00')
    assert later['preview_hash'] != result['preview_hash']


@pytest.mark.parametrize('change', ['duplicate', 'missing', 'assignment', 'earning', 'collection', 'driver', 'payout'])
def test_one_invalid_order_blocks_whole_cohort_confirmation(change):
    state, data, source, driver = fixture()
    sources, drivers, assignments, earnings, collections = [source], [driver], [], [], []
    if change == 'duplicate': sources.append(deepcopy(source))
    elif change == 'missing': sources.clear()
    elif change == 'assignment': assignments.append({'user_id': 'owner', 'order_id': '100', 'active': True})
    elif change == 'earning': earnings.append({'user_id': 'owner', 'order_id': '100'})
    elif change == 'collection': collections.append({'user_id': 'owner', 'order_number': '10'})
    elif change == 'driver': driver['status'] = 'inactive'
    else:
        state['movements'].append({'id': 'unmatched-payout', 'party_type': 'store_driver',
            'party_id': driver['id'], 'direction': 'outgoing', 'kind': 'payment', 'amount': '15.00',
            'currency': 'SAR', 'allocations': []})
    before = deepcopy(state)
    result, _ = _proposal(state, sources, drivers, assignments, earnings, collections,
        payload(), 'owner', 'owner', OBSERVED)
    assert result['can_confirm'] is False and result['issues']
    assert state == before


@pytest.mark.parametrize('overrides', [{'order_numbers': ['10','10']}, {'order_numbers': []},
    {'order_numbers': ['10'] * 51}, {'amount': True}, {'amount': '0'}, {'amount': '20.001'},
    {'visible': 1}, {'created_from': '2026-11-31'}, {'order_numbers': ['a10']}, {'extra_field': True}])
def test_public_input_rejects_ambiguous_or_coerced_owner_intent(overrides):
    with pytest.raises(ValidationError):
        PreviewInput(**{**payload(), **overrides})


def test_confirm_requires_literal_confirmation_and_employee_page_grants_cannot_access():
    fields = {**payload(), 'request_id': 'synthetic-request', 'expected_preview_hash': 'a' * 64,
        'evidence_ref': 'owner delivery and fee review'}
    for value in (False, 1, 'true', None):
        with pytest.raises(ValidationError):
            ConfirmInput(**fields, confirm_delivery_fee_and_previous_payments=value)
    assert ConfirmInput(**fields, confirm_delivery_fee_and_previous_payments=True).amount == '20.00'
    for suffix in ('preview', 'confirm'):
        with pytest.raises(Exception) as error:
            enforce_operational_web_pages({'balances.reports': 'write'},
                '/api/operational-balances/driver-delivery-adoptions/' + suffix, 'POST')
        assert error.value.status_code == 403
