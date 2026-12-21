"""Verified recipient destinations reach real city pricing, never buyer profiles."""
from copy import deepcopy

import pytest

from operational_balance_sources import REFRESH_ORDER_FIELDS
from operational_shipping_destination import with_verified_destination
from courier_shipping_policy import destination
from test_operational_courier_dispatch import scenario, calculate, OBSERVED


def saved_destination(data):
    source = data['unified_orders'][0]
    raw = source['raw_by_source']['salla_direct']
    raw['shipping'].pop('address', None)
    raw['customer'] = {'city': 'جدة', 'country': 'SA'}
    source.update(shipping_address_raw={'city': 'الرياض', 'country_code': 'SA'},
        shipping_address_source_path='webhook.shipping.address',
        salla_address_verified_at='2026-11-26T20:30:00+00:00',
        salla_address_provider_updated_at='2026-11-26T20:29:00+00:00')
    return source, raw


def test_financial_projection_preserves_the_whole_verified_destination_evidence():
    assert {'shipping_address_raw', 'shipping_address_source_path', 'salla_address_verified_at',
            'salla_address_provider_updated_at'} <= set(REFRESH_ORDER_FIELDS)


def test_actual_dispatch_prices_the_verified_city_without_changing_source_or_cash():
    state, data = scenario()
    saved_destination(data)
    before = deepcopy((state, data))

    result, sources = calculate(state, data)

    assert len(sources['dispatch_shipping_events']) == 1
    assert sources['dispatch_shipping_events'][0]['destination'] == {'city': 'الرياض', 'country': 'SA'}
    assert result['engine']['obligations']['shipping:100:base_shipping']['confirmed'] == '11.50'
    assert result['movements'] == state['movements']
    assert (state, data) == before


@pytest.mark.parametrize('change', ['unverified', 'future_verified', 'future_provider', 'naive_text',
    'buyer_path', 'missing_path', 'malformed_address', 'missing_city', 'missing_country'])
def test_unproven_root_destination_never_supplies_a_city_or_a_zero_fee(change):
    state, data = scenario()
    source, raw = saved_destination(data)
    if change == 'unverified': source.pop('salla_address_verified_at')
    elif change == 'future_verified': source['salla_address_verified_at'] = '2026-11-28T00:00:00+00:00'
    elif change == 'future_provider': source['salla_address_provider_updated_at'] = '2026-11-28T00:00:00+00:00'
    elif change == 'naive_text': source['salla_address_verified_at'] = '2026-11-26T20:30:00'
    elif change == 'buyer_path': source['shipping_address_source_path'] = 'webhook.customer.address'
    elif change == 'missing_path': source.pop('shipping_address_source_path')
    elif change == 'malformed_address': source['shipping_address_raw'] = ['الرياض', 'SA']
    elif change == 'missing_city': source['shipping_address_raw'].pop('city')
    elif change == 'missing_country': source['shipping_address_raw'].pop('country_code')

    projected = with_verified_destination(raw, source, owner='owner', as_of=OBSERVED)
    assert destination(projected, source) is None
    result, sources = calculate(state, data)
    assert not sources['dispatch_shipping_events']
    assert 'dispatch_shipping:100' not in result['engine']['facts']
    assert result['movements'] == state['movements']


def test_newer_explicit_recipient_address_wins_over_an_older_saved_destination():
    _, data = scenario()
    source, raw = saved_destination(data)
    raw['shipping']['address'] = {'city': 'جدة', 'country': 'SA'}
    raw['updated_at'] = OBSERVED
    projected = with_verified_destination(raw, source, owner='owner', as_of=OBSERVED)
    assert destination(projected, source) == {'city': 'جدة', 'country': 'SA'}


def test_newer_verified_recipient_destination_keeps_old_issued_shipments_unchanged():
    _, data = scenario()
    source, raw = saved_destination(data)
    raw['updated_at'] = '2026-11-26T20:00:00+00:00'
    raw['shipping']['address'] = {'city': 'جدة', 'country': 'SA'}
    raw['shipments'] = [{'id': 'old-label', 'ship_to': {'city': 'جدة', 'country': 'SA'}}]
    before = deepcopy((raw, source))
    projected = with_verified_destination(raw, source, owner='owner', as_of=OBSERVED)
    assert destination(projected, source) == {'city': 'الرياض', 'country': 'SA'}
    assert projected['shipments'] == before[0]['shipments']
    assert (raw, source) == before


def test_equal_version_conflicting_recipient_destinations_remain_unproven():
    _, data = scenario()
    source, raw = saved_destination(data)
    raw['updated_at'] = source['salla_address_provider_updated_at']
    raw['shipping']['address'] = {'city': 'جدة', 'country': 'SA'}
    with pytest.raises(ValueError, match='shipping_destination_ambiguous'):
        with_verified_destination(raw, source, owner='owner', as_of=OBSERVED)


@pytest.mark.parametrize('change', ['owner', 'order'])
def test_verified_destination_cannot_cross_owner_or_order(change):
    _, data = scenario()
    source, raw = saved_destination(data)
    if change == 'owner': source['user_id'] = 'other'
    else: source['order_id'] = 'other-order'
    with pytest.raises(ValueError, match='shipping_destination_.*mismatch'):
        with_verified_destination(raw, source, owner='owner', as_of=OBSERVED)
