"""Public owner review keeps original-assignment fee authority distinct from cash."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from operational_balance_store import digest
from operational_driver_adoption_routes import PreviewInput, _request_body
from operational_driver_adoption_service import _proposal
from test_operational_balance_driver_original_assignment_adoption import assigned_fixture, approve
from test_operational_courier_dispatch import OBSERVED


def payload(driver):
    return {'order_numbers': ['10'], 'driver_id': driver['id'], 'amount': '20.00',
        'created_from': '2026-11-01', 'expected_session_scope': digest(['owner', 'owner']),
        'visible': True, 'adoption_kind': 'existing_assignment'}


def proposal(state, data, body):
    return _proposal(state, data['unified_orders'], data['store_drivers'],
        data['store_delivery_assignments'], [], [], body, 'owner', 'owner', OBSERVED)


def test_public_preview_identifies_original_assignment_and_one_fee_without_cash_authority():
    state, data, _, driver, assignment = assigned_fixture()
    before = deepcopy((state, data))
    review, values = proposal(state, data, PreviewInput(**payload(driver)).model_dump())
    assert review['adoption_kind'] == 'existing_assignment' and review['can_confirm']
    assert review['items'][0]['assignment_id'] == assignment['id']
    assert (review['new_count'], review['fee_total'], review['cash_effect'], review['cashbox_effect']) == (1, '20.00', '0.00', '0.00')
    assert len(values) == 1 and values[0]['assignment_id'] == assignment['id']
    assert (state, data) == before


def test_an_original_assignment_review_cannot_inherit_independent_missing_driver_cash_authority():
    _, _, _, driver, _ = assigned_fixture()
    body = {**payload(driver), 'cash_collections': [{'order_number': '10', 'amount': '300.00',
        'physical_collection_confirmed': True, 'not_remitted': True}]}
    with pytest.raises(ValidationError):
        PreviewInput(**body)


def test_an_existing_assignment_fee_cannot_be_represented_as_a_missing_driver_review():
    state, data, source, driver, _ = assigned_fixture()
    approve(state, data, source, driver)
    body = payload(driver)
    body.pop('adoption_kind')
    review, values = proposal(state, data, PreviewInput(**body).model_dump())
    assert not review['can_confirm'] and not values
    assert any(row['code'] == 'driver_adoption_saved_conflict' for row in review['issues'])


def test_legacy_default_request_shape_retains_its_pre_existing_replay_fingerprint():
    _, _, _, driver, _ = assigned_fixture()
    body = payload(driver)
    body.pop('adoption_kind')
    parsed = _request_body(PreviewInput(**body))
    assert parsed == {**body, 'cash_collections': []}


def test_a_changed_original_assignment_fee_blocks_the_public_preview():
    state, data, _, driver, assignment = assigned_fixture()
    assignment['delivery_fee_snapshot'] = 25
    review, values = proposal(state, data, PreviewInput(**payload(driver)).model_dump())
    assert not review['can_confirm'] and not values
    assert any(row['code'] == 'driver_adoption_original_assignment_conflict' for row in review['issues'])
