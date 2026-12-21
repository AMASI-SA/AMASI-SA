"""A named owner-attested service is separate from native delivery/cash actions."""
from copy import deepcopy

import pytest

from operational_driver_delivery_adoption import PREFIX, candidate, record, validated
from operational_delivery_register import PREFIX as DELIVERY_PREFIX
from test_operational_courier_dispatch import scenario, calculate, OBSERVED, LATER


def fixture():
    state, data = scenario(status='delivered')
    source = data['unified_orders'][0]
    raw = source['raw_by_source']['salla_direct']
    raw['shipping'].update(company='مندوب الرياض', company_code='mandoob_riyadh')
    source['salla_shipping_current'].update(company_name='مندوب الرياض', company_code='mandoob_riyadh')
    driver = {'user_id': 'owner', 'id': 'synthetic-driver', 'name': 'موصل اختبار', 'status': 'active'}
    data['store_drivers'] = [driver]
    return state, data, source, driver


def approve_fixture(state, source, driver):
    value = candidate(state, source, driver, amount='20.00', created_from='2026-11-01', as_of=OBSERVED)
    approved = record(state, value, actor='owner', confirmed_at=OBSERVED, preview_hash='a' * 64)
    state['engine'].setdefault('facts', {})[PREFIX + value['order_id']] = approved
    return approved


def test_actual_source_and_reducer_adopt_one_named_service_fee_without_native_or_cash_fabrication():
    state, data, source, driver = fixture()
    approved = approve_fixture(state, source, driver)
    before = deepcopy((state, data))
    result, sources = calculate(state, data)

    registered = result['engine']['delivery_register'][DELIVERY_PREFIX + '100']
    assert registered.get('party_id') == driver['id']
    assert registered.get('owner_driver_adoption_id') == approved['id']
    fee = result['engine']['obligations']['shipping:100:base_shipping']
    assert (fee['party_id'], fee['confirmed'], fee['currency']) == (driver['id'], '20.00', 'SAR')
    assert fee['business_date_basis'] == 'owner_driver_delivery_adoption'
    assert fee['actual_delivery_at'] is None
    assert result['movements'] == state['movements']
    assert not data.get('store_delivery_assignments') and not data.get('store_delivery_driver_earnings')
    assert not any(key.startswith(('native_driver_earning:', 'cod_collection:')) for key in result['engine']['facts'])
    assert (state, data) == before
    assert not any(i['code'] == 'operational_delivery_driver_assignment_required' for i in sources['issues'])

    again, _ = calculate(result, data, LATER)
    assert again['engine']['obligations']['shipping:100:base_shipping'] == fee
    source['raw_by_source']['salla_direct'].update(status='canceled', updated_at=LATER)
    canceled, _ = calculate(again, data, LATER)
    assert canceled['engine']['obligations']['shipping:100:base_shipping'] == fee
    assert canceled['engine']['delivery_register'][DELIVERY_PREFIX + '100']['party_id'] == driver['id']


@pytest.mark.parametrize('change', ['owner', 'driver_owner', 'status', 'carrier', 'old', 'assignment',
    'earning', 'collection', 'recorded_fee', 'fee_bool', 'fee_zero', 'fee_precision'])
def test_a_preview_cannot_replace_another_claim_or_an_ineligible_source(change):
    state, data, source, driver = fixture()
    kwargs = {'amount': '20.00', 'created_from': '2026-11-01', 'as_of': OBSERVED}
    if change == 'owner': source['user_id'] = 'other'
    elif change == 'driver_owner': driver['user_id'] = 'other'
    elif change == 'status': source['raw_by_source']['salla_direct']['status'] = 'out_for_delivery'
    elif change == 'carrier': source['salla_shipping_current'].update(company_code='carrier-test', company_name='External')
    elif change == 'old': source['raw_by_source']['salla_direct']['created_at'] = '2026-10-31T20:59:59+00:00'
    elif change == 'assignment': kwargs['assignments'] = [{'user_id': 'owner', 'order_id': '100', 'order_number': '10', 'active': True, 'driver_id': 'existing'}]
    elif change == 'earning': kwargs['earnings'] = [{'user_id': 'owner', 'order_id': '100', 'driver_id': 'existing'}]
    elif change == 'collection': kwargs['collections'] = [{'user_id': 'owner', 'order_number': '10', 'driver_id': 'existing'}]
    elif change == 'recorded_fee': state['engine']['facts'] = {'shipping:100': {'cost': '0.00'}}
    elif change == 'fee_bool': kwargs['amount'] = True
    elif change == 'fee_zero': kwargs['amount'] = '0.00'
    elif change == 'fee_precision': kwargs['amount'] = '20.001'
    before = deepcopy((state, data))
    with pytest.raises(ValueError, match='driver_adoption_'):
        candidate(state, source, driver, **kwargs)
    assert (state, data) == before


def test_only_owner_can_attest_and_tampered_stored_records_remain_invalid():
    state, _, source, driver = fixture()
    value = candidate(state, source, driver, amount='20', created_from='2026-11-01', as_of=OBSERVED)
    with pytest.raises(ValueError, match='driver_adoption_owner_required'):
        record(state, value, actor='staff', confirmed_at=OBSERVED, preview_hash='a' * 64)
    saved = record(state, value, actor='owner', confirmed_at=OBSERVED, preview_hash='a' * 64)
    assert saved['collection_attested'] is False
    with pytest.raises(ValueError, match='driver_adoption_record_invalid'):
        validated({**saved, 'amount': '25.00'}, owner='owner', started_at=state['started_at'])


def test_duplicate_canonical_orders_cannot_admit_an_adopted_fee():
    state, data, source, driver = fixture()
    approve_fixture(state, source, driver)
    data['unified_orders'].append(deepcopy(source))
    result, sources = calculate(state, data)
    assert not sources['driver_delivery_adoption_events']
    assert 'shipping:100:base_shipping' not in result['engine']['obligations']


def test_a_new_native_claim_after_approval_preserves_money_and_requests_matching():
    state, data, source, driver = fixture()
    approve_fixture(state, source, driver)
    first, _ = calculate(state, data)
    previous_fee = deepcopy(first['engine']['obligations']['shipping:100:base_shipping'])
    data['store_delivery_assignments'] = [{'user_id': 'owner', 'id': 'late-assignment',
        'order_id': '100', 'order_number': '10', 'driver_id': 'other-driver', 'active': True,
        'status': 'out_for_delivery', 'delivery_fee_snapshot': 25}]
    later, sources = calculate(first, data, LATER)
    assert later['engine']['obligations']['shipping:100:base_shipping'] == previous_fee
    assert any(i['code'] == 'driver_adoption_native_evidence_appeared' for i in sources['issues'])


@pytest.mark.parametrize('change', ['source', 'driver', 'payout'])
def test_pending_adoption_rechecks_source_driver_and_previous_payouts(change):
    state, data, source, driver = fixture()
    approve_fixture(state, source, driver)
    if change == 'source':
        source['raw_by_source']['salla_direct']['updated_at'] = LATER
    elif change == 'driver':
        driver['status'] = 'inactive'
    else:
        state['movements'].append({'id': 'new-payout', 'party_type': 'store_driver',
            'party_id': driver['id'], 'direction': 'outgoing', 'kind': 'payment',
            'amount': '20.00', 'currency': 'SAR', 'allocations': []})
    result, sources = calculate(state, data, LATER)
    assert 'shipping:100:base_shipping' not in result['engine']['obligations']
    assert any(i['code'].startswith('driver_adoption_') for i in sources['issues'])


def test_cod_delivery_and_fee_do_not_invent_collection_or_cashbox_remittance():
    state, data, source, driver = fixture()
    source['raw_by_source']['salla_direct']['payment'] = {'method': 'cod'}
    approve_fixture(state, source, driver)
    result, sources = calculate(state, data)
    assert result['engine']['obligations']['shipping:100:base_shipping']['confirmed'] == '20.00'
    assert not any(key.startswith('cod:') for key in result['engine']['obligations'])
    assert not any(key.startswith('cod_collection:') for key in result['engine']['facts'])
    assert result['movements'] == state['movements']
    assert any(i['code'] == 'driver_adoption_cash_source_review_required' and
        i['party_id'] == driver['id'] for i in sources['issues'])


def test_missing_original_order_cannot_make_the_saved_owner_evidence_look_complete():
    state, data, source, driver = fixture()
    approve_fixture(state, source, driver)
    data['unified_orders'] = []
    result, sources = calculate(state, data)
    assert 'shipping:100:base_shipping' not in result['engine']['obligations']
    assert any(i['code'] == 'driver_adoption_source_unavailable' and
        i['party_id'] == driver['id'] for i in sources['issues'])


def test_inclusive_owner_calendar_cutoff_survives_repeat_even_before_original_activation_time():
    from operational_balance_sources import collect_sources
    from operational_balance_engine import reconcile
    from test_operational_balance_sources import HardBoundaryDB, run
    state, data, source, driver = fixture()
    state['started_at'] = '2026-10-31T21:30:01+00:00'
    source['raw_by_source']['salla_direct']['created_at'] = '2026-10-31T21:10:00+00:00'
    approve_fixture(state, source, driver)
    sources = run(collect_sources(HardBoundaryDB(data), 'owner', state['started_at'], OBSERVED, operational_state=state))
    first = reconcile(state, sources, OBSERVED)
    sources = run(collect_sources(HardBoundaryDB(data), 'owner', first['started_at'], LATER, operational_state=first))
    again = reconcile(first, sources, LATER)
    assert sources['delivery_register']['100']['party_id'] == driver['id']
    assert again['engine']['delivery_register'][DELIVERY_PREFIX + '100']['party_id'] == driver['id']
    assert again['engine']['obligations']['shipping:100:base_shipping']['confirmed'] == '20.00'


@pytest.mark.parametrize('change', ['missing', 'wrong_driver', 'wrong_amount'])
def test_applied_marker_cannot_hide_a_missing_or_conflicting_saved_fee(change):
    state, data, source, driver = fixture()
    approve_fixture(state, source, driver)
    first, _ = calculate(state, data)
    if change == 'missing': del first['engine']['obligations']['shipping:100:base_shipping']
    elif change == 'wrong_driver': first['engine']['obligations']['shipping:100:base_shipping']['party_id'] = 'other'
    else: first['engine']['obligations']['shipping:100:base_shipping']['confirmed'] = '10.00'
    _, sources = calculate(first, data, LATER)
    assert any(i['code'] == 'driver_adoption_saved_fee_conflict' for i in sources['issues'])


def test_a_future_canonical_observation_cannot_authorize_a_current_fee():
    state, data, source, driver = fixture()
    source['raw_by_source']['salla_direct']['updated_at'] = LATER
    with pytest.raises(ValueError, match='driver_adoption_source_in_future'):
        candidate(state, source, driver, amount='20', created_from='2026-11-01', as_of=OBSERVED)
