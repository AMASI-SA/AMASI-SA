import asyncio
from salla_stock_opening import capture_openings, cached_counts, comparison, valid_opening


def product(**extra):
    extra.setdefault('raw_salla', {}).setdefault('sold_quantity', 0)
    return dict(user_id='owner', salla_product_id='p', mezan_product_id='m',
                source_revision='revision', last_synced_at='2026-12-17', **extra)


class Catalog:
    def __init__(self):
        self.saved = {}

    async def update_one(self, query, update):
        path, value = next(iter(update['$set'].items()))
        assert query[path + '.quantity'] == {'$exists': False}
        assert query['user_id'] == 'owner'
        self.saved.setdefault(path.split('.')[1], value)


def capture(store, p, previous=None):
    asyncio.run(capture_openings(store, p, previous))
    return dict(p, salla_openings_v1=store.saved.copy())


def test_first_positive_even_after_empty_sync_and_stale_retry():
    store = Catalog()
    for q in (None, 0, -1, 2.5, True):
        capture(store, product(quantity=q))
    capture(store, product(quantity=17, unlimited_quantity=True))
    assert not store.saved
    before = capture(store, product(quantity=37.0))
    capture(store, product(quantity=29), before)
    after = capture(store, product(quantity=12))
    assert cached_counts(after)[0]['initial'] == 37
    assert not valid_opening(after, None, {'quantity': 37}, next(iter(store.saved)), [])


def colors(a, b):
    return product(variants_count=2, quantity=37, raw_salla={'options': [
        {'id': 1, 'values': [{'id': 2, 'name': 'ذهبي'}, {'id': 3, 'name': 'فضي'}]}]},
        variants=[{'id': n, 'related_options': [1], 'related_option_values': [n], 'stock_quantity': q}
                  for n, q in [(2, a), (3, b)]])


def test_late_variant_and_physical_comparison():
    store = Catalog()
    p = capture(store, colors(17, 0))
    assert len(store.saved) == 1
    p = capture(store, colors(12, 20), p)
    lots = [dict(kind='product', product_id='m', variant_id='2', physical=6, reserved=1, available=5)] * 2
    a, b = comparison({'m': p}, lots)
    assert (a['option'], a['initial'], a['salla'], a['physical'], a['reserved'], a['available']) == ('ذهبي', 17, 12, 12, 2, 10)
    assert b['initial'] == 20 and b['physical'] is None and b['option'] == 'فضي'
    assert len(store.saved) == 2


def test_duplicate_and_mismatched_import():
    p = capture(Catalog(), colors(17, 20))
    token = cached_counts(p)[0]['opening']
    line = {'quantity': 17}
    assert valid_opening(p, 2, line, token, [])
    assert not valid_opening(p, 3, line, token, [])
    assert not valid_opening(p, 2, line, token, [{'occupancy': {'items': [{'product_id': 'm', 'salla_variant_id': '2'}]}}])


def test_partial_variants_never_create_parent():
    store = Catalog()
    capture(store, product(quantity=37, variants_count=2))
    capture(store, product(quantity=37), colors(17, 20))
    capture(store, product(quantity=37, raw_salla={'customized_sku_quantity': True}))
    assert not store.saved


def test_new_product_is_independent_and_parent_is_not_counted_twice():
    first = Catalog()
    p = capture(first, product(quantity=37))
    capture(first, colors(17, 20), p)
    assert len(first.saved) == 1
    other = Catalog()
    capture(other, dict(product(quantity=8), salla_product_id='p2'))
    assert len(other.saved) == 1 and set(other.saved).isdisjoint(first.saved)


def test_return_from_zero_before_opening_is_recorded_once():
    store = Catalog()
    before = capture(store, product(quantity=0))
    p = product(quantity=1)
    asyncio.run(capture_openings(store, p, before))
    after = capture(store, p)
    row, = cached_counts(after)
    assert row['initial'] == 1 and len(store.saved) == 1
    assert valid_opening(after, None, {'quantity': 1}, row['opening'], [])


def test_return_20_to_21_is_only_a_remote_change():
    store = Catalog()
    before = capture(store, product(quantity=20))
    p = product(quantity=21, raw_salla={'sold_quantity': 1})
    asyncio.run(capture_openings(store, p, before))
    after = dict(p, salla_openings_v1=store.saved)
    item = dict(kind='product', product_id='m', physical=20, reserved=0, available=20)
    row, = comparison({'m': after}, [item])
    assert (row['initial'], row['salla'], row['physical'], row['available']) == (20, 21, 20, 20)
    assert valid_opening(after, None, {'quantity': 20}, row['id'], [])
    assert not valid_opening(after, None, {'quantity': 21}, row['id'], [])


def test_first_observation_includes_possible_return():
    for sales in (1, None, 0):
        store = Catalog()
        p = product(quantity=21, raw_salla={'sold_quantity': sales})
        asyncio.run(capture_openings(store, p, None))
        row, = cached_counts(dict(p, salla_openings_v1=store.saved))
        assert row['initial'] == 21


def test_return_does_not_raise_existing_variant_or_change_sibling():
    store = Catalog()
    previous = capture(store, colors(20, 15))
    current = capture(store, colors(21, 15), previous)
    assert [(r['initial'], r['quantity']) for r in cached_counts(current)] == [(20, 21), (15, 15)]


def test_increase_before_first_adoption_imports_21():
    p = capture(Catalog(), product(quantity=21), product(quantity=20))
    row, = cached_counts(p)
    assert row['initial'] == 21


def test_return_after_stockout_does_not_reopen():
    store = Catalog()
    before = capture(store, product(quantity=20))
    empty = capture(store, product(quantity=0), before)
    after = capture(store, product(quantity=1), empty)
    row, = cached_counts(after)
    assert (row['initial'], row['quantity']) == (20, 1)


def test_independent_opening_dates_for_colors():
    store = Catalog()
    before = capture(store, colors(20, 0))
    after = capture(store, colors(21, 1), before)
    assert [r['initial'] for r in cached_counts(after)] == [20, 1]


def test_option_cost_is_independent_and_never_borrowed_from_parent():
    p = colors(2, 1)
    p['cost_price_from_salla'] = 99
    p['variants'][0]['cost_price'] = {'amount': 20, 'currency': 'SAR'}
    pink, white = cached_counts(p)
    assert (pink['cost'], white['cost']) == (20, None)
    assert pink['opening'] != white['opening']
    p['variants'][0]['cost_price']['currency'] = 'USD'
    assert cached_counts(p)[0]['cost'] is None


def test_shared_quantity_never_repeats_across_descriptive_options():
    p = colors(2, 1)
    p['raw_salla']['customized_sku_quantity'] = False
    p.update(quantity=3, cost_price_from_salla=18)
    row, = cached_counts(p)
    assert (row['variant'], row['quantity'], row['cost']) == ('', 3, 18)


def test_hidden_opening_keeps_options_and_identity_without_publication():
    from operational_purchase_metadata import _products
    from copy import deepcopy
    p = colors(2, 1)
    p.update(status='inactive', name='Bag')
    p['raw_salla']['options'][0].update(name='Color', required=True, type='select')
    p = capture(Catalog(), p)
    before = deepcopy(p)
    assert not _products([p], opening_cached_options=True)
    row, = _products([p], opening_cached_options=True, salla_review=True)
    assert row['salla_hidden'] and len(row['selection_combinations']) == 2
    assert [c['quantity'] for c in row['salla_counts']] == [2, 1]
    assert p == before
    first = row['salla_counts'][0]
    assert valid_opening(p, '2', {'quantity': 2}, first['opening'], [])
    assert not valid_opening(p, '3', {'quantity': 2}, first['opening'], [])
    visible = dict(p, status='sale')
    assert cached_counts(visible)[0]['opening'] == first['opening']
    occupied = [{'occupancy': {'items': [{'mezan_product_id': 'm', 'salla_variant_id': '2'}]}}]
    assert not valid_opening(visible, '2', {'quantity': 2}, first['opening'], occupied)


def test_hidden_opening_rejects_invalid_records():
    from operational_purchase_metadata import _products
    p = product(status='hidden', name='Bag', quantity=2)
    def review(*rows):
        return _products(rows, opening_cached_options=True, salla_review=True)
    assert review(p) and not review(p, p)
    for change in (dict(deleted=True), dict(deleted_at='today'), dict(is_archived=True),
                   dict(active=False), dict(is_active=False), dict(salla_product_id=None),
                   dict(status='suspended'), dict(status='archived')):
        assert not review(dict(p, **change))


def test_service_requires_local_owner_policy_per_product():
    from salla_stock_opening import physical_allowed, physical_key, service_candidate
    bag = colors(2, 1)
    bag.update(product_type='service', status='inactive')
    decision = dict(product='m', provider_id='p', revision=1, physical=True)
    assert service_candidate(bag)
    assert not physical_allowed(bag, None, {})
    assert physical_allowed(bag, None, decision)
    assert not physical_allowed(bag, None, dict(decision, physical=False))
    assert not physical_allowed(bag, None, dict(decision, product='another'))
    assert not physical_allowed(bag, None, dict(decision, provider_id='another'))
    assert physical_key('a', bag) != physical_key('b', bag)
    assert physical_key('a', bag) == physical_key('a', dict(bag, status='sale', quantity=8))
    assert bag['status'] == 'inactive' and bag['product_type'] == 'service'
    for kind in ('digital', 'composite', 'bundle'):
        assert not physical_allowed(bag, dict(product_type=kind), decision)
        assert not physical_allowed(dict(bag, type=kind), None, decision)
        assert not physical_allowed(dict(bag, raw_salla={'type': kind}), None, decision)
    assert not physical_allowed(dict(bag, archived=True), None, decision)

def real_colors():
    return product(name='Bracelet', variants_count=2, raw_salla={
        'customized_sku_quantity': True,
        'options': [{'id': 951533713, 'name': 'لون الاسواره', 'type': 'color', 'required': True,
            'values': [{'id': 746273154, 'name': 'فضي'}, {'id': 2118146179, 'name': 'ذهبي'}]},
            {'id': 1118185688, 'name': 'كرت إهداء', 'type': 'textarea', 'required': False, 'values': []}],
        'skus': [{'id': 1667313558, 'related_option_values': [746273154]},
                 {'id': 1028542103, 'related_option_values': [2118146179]}]},
        variants=[{'id': '1667313558', 'selections': [], 'quantity': 41},
                  {'id': '1028542103', 'selections': [], 'quantity': 44}])
def test_real_color_variant_value_only_and_legacy_empty_selection():
    p = real_colors()
    silver, gold = cached_counts(p)
    assert (silver['label'], silver['quantity'], silver['choices']) == ('فضي', 41, {'951533713': '746273154'})
    assert (gold['label'], gold['quantity'], gold['choices']) == ('ذهبي', 44, {'951533713': '2118146179'})
    assert p['variants'][0]['selections'] == []
    p['raw_salla']['skus'][0]['related_options'] = [1118185688]
    assert not cached_counts(p)[0]['choices']


def test_stock_count_variant_metadata_keeps_gift_card_independent():
    from operational_purchase_metadata import _products
    p = real_colors()
    row, = _products([p], opening_cached_options=True, salla_review=True)
    assert row['options'][0]['stock_count_variant'] is True
    assert not row['options'][1].get('stock_count_variant')
    assert row['selection_combinations'] == [
        [{'option_id': '951533713', 'value_id': '746273154'}],
        [{'option_id': '951533713', 'value_id': '2118146179'}]]


def test_value_ids_not_position_and_ambiguous_identity_not_selected():
    p = colors(2, 1)
    p['raw_salla']['options'].append({'id': 7, 'values': [{'id': 8, 'name': 'كبير'}]})
    p['variants'][0].update(related_options=[7, 1], related_option_values=[2, 8])
    row = cached_counts(p)[0]
    assert row['label'] == 'ذهبي / كبير' and row['choices'] == {'1': '2', '7': '8'}
    p['raw_salla']['options'][1]['values'].append({'id': 2, 'name': 'ملتبس'})
    assert not cached_counts(p)[0]['choices']
