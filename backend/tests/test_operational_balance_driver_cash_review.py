"""Owner preview separates a proved cash responsibility from the service fee."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from operational_balance_store import digest
from operational_driver_adoption_routes import PreviewInput
from operational_driver_adoption_service import _proposal
from operational_driver_cash_adoption import SCHEMA
from test_operational_balance_driver_delivery_adoption import fixture, approve_fixture
from test_operational_courier_dispatch import OBSERVED


def proposal_fixture():
    state, data, source, driver = fixture()
    source['raw_by_source']['salla_direct']['payment'] = {'method': 'cod'}
    payload = {'order_numbers': ['10'], 'driver_id': driver['id'], 'amount': '20.00',
        'created_from': '2026-11-01', 'expected_session_scope': digest(['owner', 'owner']), 'visible': True,
        'cash_collections': [{'order_number': '10', 'amount': '300.00',
            'physical_collection_confirmed': True, 'not_remitted': True}]}
    return state, data, source, driver, payload


def run_proposal(state, data, payload):
    return _proposal(state, data['unified_orders'], data['store_drivers'], [], [], [],
        payload, 'owner', 'owner', OBSERVED)


def test_owner_preview_shows_fee_and_cash_separately_without_a_cashbox_or_native_effect():
    state, data, _, _, payload = proposal_fixture()
    payload = PreviewInput(**payload).model_dump()
    before = deepcopy((state, data))
    result, values = run_proposal(state, data, payload)
    assert result['can_confirm'] and result['issues'] == []
    assert (result['new_count'], result['fee_total']) == (1, '20.00')
    assert (result['cash_count'], result['cash_effect'], result['cashbox_effect']) == (1, '300.00', '0.00')
    assert len(values) == 2 and values[-1]['schema'] == SCHEMA
    assert (state, data) == before


def test_later_cash_review_can_reference_an_existing_fee_without_reapproving_or_duplicating_it():
    state, data, source, driver, payload = proposal_fixture()
    approve_fixture(state, source, driver)
    result, values = run_proposal(state, data, payload)
    assert result['can_confirm'] and result['issues'] == []
    assert result['new_count'] == 0 and result['fee_total'] == '0.00'
    assert result['cash_count'] == 1 and result['cash_effect'] == '300.00'
    assert len(values) == 1 and values[0]['schema'] == SCHEMA


@pytest.mark.parametrize('field,value', [('physical_collection_confirmed', False), ('physical_collection_confirmed', 'true'),
    ('physical_collection_confirmed', 1), ('not_remitted', False), ('not_remitted', 'true'), ('not_remitted', 1)])
def test_cash_api_requires_explicit_strict_boolean_collection_and_unremitted_statements(field, value):
    *_, payload = proposal_fixture()
    payload['cash_collections'][0][field] = value
    with pytest.raises(ValidationError):
        PreviewInput(**payload)


@pytest.mark.parametrize('amount', ['0.00', '299.00', '301.00'])
def test_owner_preview_cannot_invent_or_change_the_original_cash_amount(amount):
    state, data, _, _, payload = proposal_fixture()
    payload['cash_collections'][0]['amount'] = amount
    result, _ = run_proposal(state, data, payload)
    assert not result['can_confirm'] and result['issues']
    assert result['cash_effect'] == '0.00'


def test_cash_selection_is_finite_unique_and_within_the_reviewed_orders():
    state, data, _, _, payload = proposal_fixture()
    payload['cash_collections'][0]['order_number'] = '999'
    with pytest.raises(ValueError, match='cash_selection_invalid'):
        run_proposal(state, data, payload)
    payload['cash_collections'][0]['order_number'] = '10'
    payload['cash_collections'] *= 2
    with pytest.raises(ValidationError):
        PreviewInput(**payload)
