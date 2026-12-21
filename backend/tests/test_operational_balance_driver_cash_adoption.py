"""Independent owner cash authority; never infer a receipt from a service fee."""
from copy import deepcopy

from operational_balance_store import digest
from test_operational_balance_driver_delivery_adoption import fixture, approve_fixture
from test_operational_courier_dispatch import calculate, OBSERVED


PREFIX = 'owner_driver_cash_adoption:'
SCHEMA = 'operational_owner_driver_cash_adoption_v1'


def owner_cash_fixture():
    state, data, source, driver = fixture()
    source['raw_by_source']['salla_direct']['payment'] = {'method': 'cod'}
    delivery = approve_fixture(state, source, driver)
    # Explicit owner confirmation of this synthetic order's original 300 SAR,
    # separate from its 20 SAR fee. No native capture or cashbox document exists.
    value = {'schema': SCHEMA, 'owner_id': state['owner_id'], 'started_at': state['started_at'],
        'order_id': '100', 'order_number': '10', 'driver_id': driver['id'], 'driver_name': driver['name'],
        'amount': '300.00', 'currency': 'SAR', 'source_hash': delivery['source_hash'],
        'driver_hash': delivery['driver_hash'], 'opening_payout_hash': delivery['opening_payout_hash'],
        'delivery_adoption_id': delivery['id'], 'delivery_adoption_seal': delivery['seal'],
        'collection_attested': True, 'remittance_status_at_confirmation': 'not_remitted',
        'actual_collection_at': None, 'confirmed_by': 'owner', 'confirmed_at': OBSERVED,
        'preview_hash': 'b' * 64,
        'id': digest(['owner', state['started_at'], '100', SCHEMA])}
    value['seal'] = digest(value)
    state['engine']['facts'][PREFIX + '100'] = value
    return state, data, source, driver, value


def test_explicit_owner_original_cash_admits_custody_once_without_a_native_capture_or_cashbox_receipt():
    state, data, _, driver, value = owner_cash_fixture()
    before = deepcopy((state, data))
    result, sources = calculate(state, data)
    cash = result['engine']['obligations'].get('cod:100')
    assert cash is not None, 'An explicit independent owner cash source is currently ignored'
    assert (cash['party_type'], cash['party_id'], cash['confirmed']) == ('store_driver', driver['id'], '300.00')
    assert cash['owner_cash_adoption_id'] == value['id']
    assert cash['actual_collection_at'] is None
    assert result['movements'] == state['movements']
    assert not data.get('store_delivery_collections')
    assert not any(key.startswith('cod_collection:') for key in result['engine']['facts'])
    assert not any(i['code'] == 'driver_adoption_cash_source_review_required' for i in sources['issues'])
    assert (state, data) == before
