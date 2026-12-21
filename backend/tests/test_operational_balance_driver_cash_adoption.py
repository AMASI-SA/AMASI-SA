"""Independent owner cash authority; never infer a receipt from a service fee."""
from copy import deepcopy
import pytest

from operational_balance_store import digest
from test_operational_balance_driver_delivery_adoption import fixture, approve_fixture
from test_operational_courier_dispatch import calculate, OBSERVED, LATER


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


def test_canonical_driver_header_and_repeated_source_changes_preserve_the_proved_original_custody():
    from operational_driver_account_read import project_accounts
    state, data, source, driver, _ = owner_cash_fixture()
    first, _ = calculate(state, data)
    account = project_accounts(first)['drivers'][driver['id']]
    assert account['cod_cash_collected'] == account['cod_cash_custody'] == 300
    assert account['cod_cash_remitted'] == 0
    assert account['delivery_earnings_total'] == 20 and account['net_due_from_driver'] == 280
    cash, fee = deepcopy(first['engine']['obligations']['cod:100']), deepcopy(first['engine']['obligations']['shipping:100:base_shipping'])
    raw = source['raw_by_source']['salla_direct']
    raw.update(paid_amount='300', remaining_amount='0', updated_at=LATER)
    again, _ = calculate(first, data, LATER)
    assert again['engine']['obligations']['cod:100'] == cash
    assert again['engine']['obligations']['shipping:100:base_shipping'] == fee
    assert again['movements'] == state['movements']
    raw['status'] = 'canceled'
    source['salla_shipping_current'].update(company_name='Other Carrier', company_code='other')
    canceled, _ = calculate(again, data, LATER)
    assert canceled['engine']['obligations']['cod:100'] == cash
    assert canceled['engine']['obligations']['shipping:100:base_shipping'] == fee


def test_independent_valid_cash_proof_completes_the_selected_driver_without_weakening_the_month_guard():
    from operational_balance_service import report
    from operational_driver_monthly_routes import _require_complete
    state, data, _, driver, _ = owner_cash_fixture()
    result, _ = calculate(state, data)
    _require_complete(result, report(result), {'id': driver['id'], 'name': driver['name']})


def test_a_later_real_remittance_reduces_custody_once_without_rewriting_the_original_confirmation():
    from operational_driver_account_read import project_accounts
    from test_operational_balance_driver_account_payments import payment
    state, data, _, driver, value = owner_cash_fixture()
    first, _ = calculate(state, data)
    original = deepcopy(first['engine']['facts'][PREFIX + '100'])
    first['movements'] = [payment(id='synthetic-real-later-remittance', party_id=driver['id'], kind='collection',
        direction='incoming', amount='300.00', bank_id='synthetic-cashbox', bank_kind='cash', occurred_at=LATER)]
    later, _ = calculate(first, data, LATER)
    account = project_accounts(later)['drivers'][driver['id']]
    assert account['cod_cash_remitted'] == 300 and account['cod_cash_custody'] == 0
    assert account['net_due_to_driver'] == 20
    assert later['engine']['facts'][PREFIX + '100'] == original == value
    assert len(later['movements']) == 1 and later['movements'] == first['movements']


@pytest.mark.parametrize('field,value', [
    ('amount', '301.00'), ('amount', '0.00'), ('confirmed_by', 'staff'), ('owner_id', 'other'),
    ('driver_id', 'other'), ('collection_attested', False), ('remittance_status_at_confirmation', 'remitted'),
    ('actual_collection_at', OBSERVED), ('confirmed_at', LATER), ('delivery_adoption_seal', 'f' * 64),
])
def test_bad_or_conflicting_owner_cash_proof_cannot_admit_custody(field, value):
    state, data, _, _, proof = owner_cash_fixture()
    proof[field] = value
    # Even a structurally consistent content seal cannot create actor authority,
    # alter original identity/amount, or backdate a missing physical clock.
    proof['seal'] = digest({k: v for k, v in proof.items() if k != 'seal'})
    result, sources = calculate(state, data)
    assert 'cod:100' not in result['engine']['obligations']
    assert any(i['code'].startswith('driver_adoption_cash_') for i in sources['issues'])
    assert result['movements'] == state['movements']


@pytest.mark.parametrize('surface', ['assignment', 'earning', 'collection', 'cod_claim', 'source_total', 'driver_disabled', 'payout'])
def test_cash_pending_approval_rechecks_the_source_claims_and_current_account(surface):
    state, data, source, driver, _ = owner_cash_fixture()
    native = {'user_id': 'owner', 'id': 'original-native', 'order_id': '100', 'order_number': '10',
        'driver_id': driver['id'], 'active': True, 'status': 'delivered'}
    if surface in {'assignment', 'earning', 'collection'}:
        name = {'assignment': 'store_delivery_assignments', 'earning': 'store_delivery_driver_earnings',
            'collection': 'store_delivery_collections'}[surface]
        data[name] = [native]
    elif surface == 'cod_claim':
        state['engine']['obligations'] = {'cod:100': {'id': 'cod:100', 'kind': 'cod', 'party_type': 'store_driver',
            'party_id': 'other', 'confirmed': '300.00', 'expected': '0.00', 'currency': 'SAR', 'direction': 'receivable'}}
    elif surface == 'source_total': source['raw_by_source']['salla_direct']['total']['amount'] = '301.00'
    elif surface == 'driver_disabled': driver['status'] = 'inactive'
    else:
        from test_operational_balance_driver_account_payments import payment
        state['movements'] = [payment(party_id=driver['id'], amount='1.00', occurred_at=OBSERVED)]
    before = deepcopy((state, data))
    result, sources = calculate(state, data)
    assert not sources['driver_cash_adoption_events']
    if surface != 'cod_claim': assert 'cod:100' not in result['engine']['obligations']
    else: assert result['engine']['obligations']['cod:100'] == state['engine']['obligations']['cod:100']
    assert result['movements'] == state['movements']
    assert (state, data) == before
