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
        assert query[path] == {'$exists': False}
        assert query['user_id'] == 'owner'
        self.saved.setdefault(path.split('.')[1], value)


def capture(store, p, previous=None):
    asyncio.run(capture_openings(store, p, previous, (set(), set())))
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


def test_return_from_zero_is_not_an_opening_even_after_retry():
    store = Catalog()
    before = capture(store, product(quantity=0))
    p = product(quantity=1)
    asyncio.run(capture_openings(store, p, before, ({'p'}, set())))
    after = capture(store, p)
    row, = cached_counts(after)
    assert row['review'] == 'return' and row['initial'] is None
    assert not valid_opening(after, None, {'quantity': 1}, row['opening'], [])


def test_return_20_to_21_is_only_a_remote_change():
    store = Catalog()
    before = capture(store, product(quantity=20))
    p = product(quantity=21, raw_salla={'sold_quantity': 1})
    asyncio.run(capture_openings(store, p, before, ({'p'}, set())))
    after = dict(p, salla_openings_v1=store.saved)
    item = dict(kind='product', product_id='m', physical=20, reserved=0, available=20)
    row, = comparison({'m': after}, [item])
    assert (row['initial'], row['salla'], row['physical'], row['available']) == (20, 21, 20, 20)
    assert not valid_opening(after, None, {'quantity': 21}, row['id'], [])


def test_first_observation_includes_possible_return():
    for sales, evidence in [(1, (set(), set())), (None, (set(), set())), (0, None)]:
        store = Catalog()
        p = product(quantity=21, raw_salla={'sold_quantity': sales})
        asyncio.run(capture_openings(store, p, None, evidence))
        row, = cached_counts(dict(p, salla_openings_v1=store.saved))
        assert row['initial'] is None and row['review']


def test_return_does_not_raise_existing_variant_or_change_sibling():
    store = Catalog()
    previous = capture(store, colors(20, 15))
    current = capture(store, colors(21, 15), previous)
    assert [(r['initial'], r['quantity']) for r in cached_counts(current)] == [(20, 21), (15, 15)]


def test_increase_before_first_adoption_does_not_import_21():
    p = capture(Catalog(), product(quantity=21), product(quantity=20))
    row, = cached_counts(p)
    assert row['initial'] is None and row['review'] == 'unverified'
