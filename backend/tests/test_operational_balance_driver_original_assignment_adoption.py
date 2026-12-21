"""Recover one owner-confirmed service fee against its unchanged native assignment."""
from copy import deepcopy

import pytest

from operational_balance_store import digest
from operational_driver_delivery_adoption import PREFIX, candidate, record, validated
from test_operational_balance_driver_delivery_adoption import fixture, approve_fixture
from test_operational_courier_dispatch import calculate, OBSERVED, LATER


def assigned_fixture():
    state, data, source, driver = fixture()
    assignment = {'user_id': 'owner', 'id': 'original-assignment', 'order_id': '100',
        'order_number': '10', 'driver_id': driver['id'], 'driver_name_snapshot': driver['name'],
        'active': True, 'status': 'out_for_delivery', 'assigned_at': '2026-11-22T09:00:00+00:00',
        'delivered_at': None, 'delivery_fee_snapshot': 20, 'currency': 'SAR'}
    data['store_delivery_assignments'] = [assignment]
    return state, data, source, driver, assignment


def approve(state, data, source, driver):
    value = candidate(state, source, driver, amount='20.00', created_from='2026-11-01',
        as_of=OBSERVED, adoption_kind='existing_assignment', assignments=data['store_delivery_assignments'])
    saved = record(state, value, actor='owner', confirmed_at=OBSERVED, preview_hash='a' * 64)
    state['engine'].setdefault('facts', {})[PREFIX + '100'] = saved
    return saved


def test_actual_reducer_recovers_one_fee_without_inventing_native_completion_or_cash():
    state, data, source, driver, assignment = assigned_fixture()
    original = deepcopy(data)
    saved = approve(state, data, source, driver)
    assert saved['assignment_id'] == assignment['id']
    result, sources = calculate(state, data)
    charge = result['engine']['obligations']['shipping:100:base_shipping']
    assert (charge['party_id'], charge['confirmed'], charge['assignment_id']) == (driver['id'], '20.00', assignment['id'])
    assert charge['actual_delivery_at'] is None
    assert not any(k.startswith(('native_driver_earning:', 'cod_collection:')) for k in result['engine']['facts'])
    assert data == original and result['movements'] == state['movements']
    assert not any(i['code'].startswith('driver_adoption_') for i in sources['issues'])
    source['raw_by_source']['salla_direct'].update(status='canceled', updated_at=LATER)
    source['salla_shipping_current'].update(company_code='external-later', company_name='Later carrier')
    later, _ = calculate(result, data, LATER)
    assert later['engine']['obligations']['shipping:100:base_shipping'] == charge


def test_old_missing_driver_records_still_validate_and_reconcile_without_new_fields():
    state, data, source, driver = fixture()
    saved = approve_fixture(state, source, driver)
    assert 'adoption_kind' not in saved and 'assignment_id' not in saved
    assert validated(saved, owner='owner', started_at=state['started_at']) == saved
    result, _ = calculate(state, data)
    assert result['engine']['obligations']['shipping:100:base_shipping']['confirmed'] == '20.00'


def test_legacy_adoption_does_not_ignore_a_later_claim_without_an_assignment_id():
    state, data, source, driver = fixture()
    approve_fixture(state, source, driver)
    first, _ = calculate(state, data)
    data['store_delivery_assignments'] = [{'user_id': 'owner', 'order_id': '100',
        'order_number': '10', 'active': True, 'status': 'out_for_delivery', 'driver_id': driver['id']}]
    result, sources = calculate(first, data, LATER)
    assert result['engine']['obligations']['shipping:100:base_shipping'] == first['engine']['obligations']['shipping:100:base_shipping']
    assert any(i['code'] == 'driver_adoption_native_evidence_appeared' for i in sources['issues'])


@pytest.mark.parametrize('change', ['driver', 'fee', 'fee_bool', 'inactive', 'owner', 'number',
    'order_id', 'duplicate_id', 'ambiguous', 'missing_id', 'future', 'currency', 'earning', 'collection',
    'future_delivery', 'early_delivery', 'status'])
def test_original_assignment_conflicts_never_authorize_a_fee(change):
    state, data, source, driver, assignment = assigned_fixture()
    kwargs = {'assignments': data['store_delivery_assignments']}
    if change == 'driver': assignment['driver_id'] = 'other'
    elif change == 'fee': assignment['delivery_fee_snapshot'] = 25
    elif change == 'fee_bool': assignment['delivery_fee_snapshot'] = True
    elif change == 'inactive': assignment['active'] = False
    elif change == 'owner': assignment['user_id'] = 'foreign'
    elif change == 'number': assignment['order_number'] = 'foreign'
    elif change == 'order_id': assignment['order_id'] = 'foreign'
    elif change == 'duplicate_id': data['store_delivery_assignments'].append({**assignment, 'order_id': 'foreign', 'order_number': 'foreign'})
    elif change == 'ambiguous': data['store_delivery_assignments'].append({**assignment, 'id': 'second'})
    elif change == 'missing_id': assignment.pop('id')
    elif change == 'future': assignment['assigned_at'] = '2099-01-01T00:00:00+00:00'
    elif change == 'currency': assignment['currency'] = 'USD'
    elif change == 'earning': kwargs['earnings'] = [{'user_id': 'owner', 'order_id': '100'}]
    elif change == 'collection': kwargs['collections'] = [{'user_id': 'owner', 'order_number': '10'}]
    elif change == 'future_delivery': assignment.update(status='delivered', delivered_at='2099-01-01T00:00:00+00:00')
    elif change == 'early_delivery': assignment.update(status='delivered', delivered_at='2026-11-01T00:00:00+00:00')
    elif change == 'status': assignment['status'] = 'canceled'
    with pytest.raises(ValueError, match='driver_adoption_'):
        candidate(state, source, driver, amount='20.00', created_from='2026-11-01', as_of=OBSERVED,
            adoption_kind='existing_assignment', **kwargs)


@pytest.mark.parametrize('change', ['fee', 'driver', 'completed', 'earning'])
def test_later_native_change_preserves_one_original_fee_and_requires_matching(change):
    state, data, source, driver, assignment = assigned_fixture()
    approve(state, data, source, driver)
    first, _ = calculate(state, data)
    fee = deepcopy(first['engine']['obligations']['shipping:100:base_shipping'])
    if change == 'fee': assignment['delivery_fee_snapshot'] = 25
    elif change == 'driver': assignment['driver_id'] = 'other'
    elif change == 'completed': assignment.update(status='delivered', delivered_at=LATER)
    else: data['store_delivery_driver_earnings'] = [{'user_id': 'owner', 'order_id': '100', 'order_number': '10'}]
    result, sources = calculate(first, data, LATER)
    assert result['engine']['obligations']['shipping:100:base_shipping'] == fee
    assert any(i['code'].startswith('driver_adoption_') for i in sources['issues'])
    assert sum(v['confirmed'] == '20.00' and v.get('order_id') == '100'
        for v in result['engine']['obligations'].values()) == 1


def test_resealing_cannot_convert_a_missing_driver_authority_into_an_original_assignment():
    state, _, source, driver = fixture()
    saved = approve_fixture(state, source, driver)
    value = {**saved, 'adoption_kind': 'existing_assignment'}
    value['seal'] = digest({k: v for k, v in value.items() if k != 'seal'})
    with pytest.raises(ValueError, match='driver_adoption_record_invalid'):
        validated(value, owner='owner', started_at=state['started_at'])
