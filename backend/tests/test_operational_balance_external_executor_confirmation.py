"""An explicit owner confirmation can resolve only an unpriced inferred executor."""
from copy import deepcopy

from operational_balance_store import digest
from operational_driver_delivery_adoption import assignment_binding
from operational_delivery_register import PREFIX as REGISTER
from test_operational_balance_driver_original_assignment_adoption import assigned_fixture
from test_operational_courier_dispatch import calculate, OBSERVED, LATER, PARTY

SCHEMA = 'store_delivery_owner_executor_confirmation_v1'


def released_fixture(*, confirmed):
    state, data, source, driver, assignment = assigned_fixture()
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
