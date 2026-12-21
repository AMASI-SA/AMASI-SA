"""An explicit owner confirmation can resolve only an unpriced inferred executor."""
from copy import deepcopy

import pytest

from operational_balance_store import digest
from operational_driver_delivery_adoption import assignment_binding
from operational_delivery_register import PREFIX as REGISTER
from test_operational_balance_driver_original_assignment_adoption import assigned_fixture
from test_operational_courier_dispatch import calculate, OBSERVED, LATER, PARTY

SCHEMA = 'store_delivery_owner_executor_confirmation_v1'


def released_fixture(*, confirmed, booked=False):
    state, data, source, driver, assignment = assigned_fixture()
    if booked:
        from test_operational_balance_driver_original_assignment_adoption import approve
        approve(state, data, source, driver)
    state, _ = calculate(state, data)
    original = deepcopy(assignment_binding(assignment))
    previous = deepcopy(state['engine']['delivery_register'][REGISTER + '100'])
    carrier = {'company_code': 'carrier-test', 'company_name': 'Synthetic City Courier'}
    source['salla_shipping_current'].update(**carrier)
    source['raw_by_source']['salla_direct']['shipping'].update(company=carrier['company_name'], company_code='carrier-test')
    source['raw_by_source']['salla_direct']['updated_at'] = LATER
    assignment.update(active=False, status='unassigned', prior_assignment_status='out_for_delivery',
        unassigned_at=LATER, unassigned_by='owner', unassignment_reason='owner confirmed actual external delivery')
    if confirmed:
        value = {'schema': SCHEMA, 'owner_id': 'owner', 'confirmed_by': 'owner', 'confirmed_at': LATER,
            'request_id': 'owner-external-review-1', 'request_hash': 'a' * 64,
            'order_id': '100', 'order_number': '10', 'order_created_at': previous['order_created_at'],
            'source_hash': 'b' * 64, 'source_carrier': carrier, 'source_status': 'delivered',
            'courier_party_id': PARTY, 'courier_party_name': carrier['company_name'],
            'original_assignment': original, 'previous_register': previous,
            'physical_external_delivery_confirmed': True, 'actual_delivery_at': None,
            'physical_return_confirmed': False, 'reason': assignment['unassignment_reason']}
        value['id'] = digest(['owner', assignment['id'], value['request_id'], SCHEMA])
        value['seal'] = digest(value)
        assignment['owner_executor_confirmation'] = value
    return state, data, source, driver, assignment


def test_actual_source_and_reducer_resolve_only_the_owner_confirmed_unpriced_executor():
    state, data, _, driver, assignment = released_fixture(confirmed=True)
    originals = deepcopy(data)
    result, sources = calculate(state, data, LATER)
    current = result['engine']['delivery_register'][REGISTER + '100']
    assert (current['party_type'], current['party_id']) == ('courier', PARTY)
    assert current['owner_executor_confirmation_id'] == assignment['owner_executor_confirmation']['id']
    assert current['previous_executor']['party_id'] == driver['id']
    assert data == originals and result['movements'] == state['movements']
    assert not any(v.get('party_type') == 'store_driver' and v.get('order_id') == '100'
        for v in result['engine']['obligations'].values())
    assert not any(i['code'].startswith('executor_confirmation_') for i in sources['issues'])


def test_an_ordinary_unassignment_and_new_carrier_cannot_transfer_a_historical_executor():
    state, data, _, driver, _ = released_fixture(confirmed=False)
    result, _ = calculate(state, data, LATER)
    assert result['engine']['delivery_register'][REGISTER + '100']['party_id'] == driver['id']


@pytest.mark.parametrize('change', ['actor', 'seal', 'active', 'driver', 'fee', 'release_clock',
    'naive_confirmation', 'original_status', 'order_number', 'created', 'mapping'])
def test_invalid_owner_source_release_or_mapping_cannot_resolve_an_executor(change):
    state, data, source, driver, assignment = released_fixture(confirmed=True)
    value = assignment['owner_executor_confirmation']
    if change == 'actor': value['confirmed_by'] = 'staff'
    elif change == 'seal': value['seal'] = '0' * 64
    elif change == 'active': assignment['active'] = True
    elif change == 'driver': assignment['driver_id'] = 'other'
    elif change == 'fee': assignment['delivery_fee_snapshot'] = 25
    elif change == 'release_clock': assignment['unassigned_at'] = OBSERVED
    elif change == 'naive_confirmation': value['confirmed_at'] = '2026-11-27T02:00:00'
    elif change == 'original_status': value['original_assignment']['status'] = 'delivered'
    elif change == 'order_number': value['order_number'] = 'foreign'
    elif change == 'created': source['raw_by_source']['salla_direct']['created_at'] = '2026-11-22T10:00:00+00:00'
    elif change == 'mapping': value['courier_party_id'] = 'other-courier'
    if change != 'seal': value['seal'] = digest({k: v for k, v in value.items() if k != 'seal'})
    result, sources = calculate(state, data, LATER)
    assert result['engine']['delivery_register'][REGISTER + '100']['party_id'] == driver['id']
    assert not sources['executor_confirmation_events']
    assert any(row['code'].startswith('executor_confirmation_') for row in sources['issues'])
    assert result['movements'] == state['movements']


def test_recorded_original_driver_fee_is_preserved_and_never_transferred_by_this_metadata_review():
    state, data, _, driver, _ = released_fixture(confirmed=True, booked=True)
    fee = deepcopy(state['engine']['obligations']['shipping:100:base_shipping'])
    result, sources = calculate(state, data, LATER)
    assert result['engine']['delivery_register'][REGISTER + '100']['party_id'] == driver['id']
    assert result['engine']['obligations']['shipping:100:base_shipping'] == fee
    assert not sources['executor_confirmation_events']
    assert any(row['code'] == 'executor_confirmation_financial_review_required' for row in sources['issues'])


def test_later_carrier_and_sale_status_changes_keep_the_reviewed_original_external_executor():
    state, data, source, _, _ = released_fixture(confirmed=True)
    first, _ = calculate(state, data, LATER)
    proof = deepcopy(first['engine']['facts']['owner_executor_confirmation:100'])
    source['salla_shipping_current'].update(company_code='new-after-delivery', company_name='Later carrier')
    source['raw_by_source']['salla_direct']['status'] = 'canceled'
    again, _ = calculate(first, data, LATER)
    assert again['engine']['delivery_register'][REGISTER + '100']['party_id'] == PARTY
    assert again['engine']['facts']['owner_executor_confirmation:100'] == proof
    assert again['movements'] == state['movements']


def test_tampered_normalized_event_cannot_choose_another_counterparty_or_mutate_the_input():
    from operational_balance_engine import reconcile
    state, data, _, _, _ = released_fixture(confirmed=True)
    _, sources = calculate(state, data, LATER)
    sources['executor_confirmation_events'][0]['courier_party_id'] = 'other'
    before = deepcopy(state)
    with pytest.raises(ValueError, match='executor_confirmation_event_invalid'):
        reconcile(state, sources, LATER)
    assert state == before
