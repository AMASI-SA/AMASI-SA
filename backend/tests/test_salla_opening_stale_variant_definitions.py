"""Regression of stale full-detail definitions on AMS11889.

The fixtures reproduce exact provider identifiers and observed quantities; all
checks and writes are isolated in an ephemeral database. Provider GET is mocked.
"""
from copy import deepcopy
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI

from operational_balance_routes import make_operational_balance_router
from operational_opening_inventory import RECEIPTS
from product_v2_routes import normalize_salla_product
from salla_stock_opening import cached_counts, stock_option_source, normalize_variants
from standalone_inventory_entry import ENTRIES, set_control
from test_operational_balance_cached_opening_acceptance import run, NO_FINANCIAL
from test_salla_customized_stock_acceptance import form

PID = 'mpv2_1008190362'
GOLD, SILVER = '292927507', '1666369308'
COLOR, GOLD_VALUE, SILVER_VALUE = '1027022594', '12115861', '1384513174'


def provider(silver_quantity):
    return {
        'id': 1008190362, 'sku': 'AMS11889', 'name': 'قلادة روز بالاسم حسب الطلب',
        'type': 'service', 'status': 'sale', 'quantity': 118 + silver_quantity,
        'cost_price': 10, 'managed_by_branches': False, 'customized_sku_quantity': True,
        'unlimited_quantity': False, 'skus': [
            {'id': int(variant), 'stock_quantity': quantity,
             'cost_price': {'amount': 6, 'currency': 'SAR'},
             'related_options': [int(COLOR)], 'related_option_values': [int(value)]}
            for variant, value, quantity in [(GOLD, GOLD_VALUE, 118), (SILVER, SILVER_VALUE, silver_quantity)]
        ],
        'options': [
            {**form(int(COLOR), 'الون', 'radio', True, values=[
                {'id': int(GOLD_VALUE), 'name': 'ذهبي'}, {'id': int(SILVER_VALUE), 'name': 'فضي'}]),
                'purpose': 'variants'},
            form(410353505, 'الاسم', required=True),
            form(1783864930, 'إضافة كرت إهداء', 'radio', True, values=[
                {'id': 1840239318, 'name': 'نعم'}, {'id': 1064628695, 'name': 'لا'}]),
            form(1144569187, 'الكتابة على الكرت', required=True, visibility='on_condition',
                 visibility_condition_type='=', visibility_condition_option=1783864930,
                 visibility_condition_value=1840239318),
            form(369482860, 'ملاحظات'),
        ],
    }


def cached(silver_quantity):
    raw = provider(silver_quantity)
    product = normalize_salla_product(raw, user_id='owner', synced_at=datetime.now(timezone.utc))
    # Full detail fetch before a provider option migration left this stale field.
    product['options'] = deepcopy(raw['options'])
    for option in product['options']:
        option['id'] = str(option['id'])
        for value in option['values']:
            value['id'] = str(value['id'])
    color = product['options'][0]
    color['id'] = '1364727498'
    color['values'][0]['id'] = '539022719'
    color['values'][1]['id'] = '1448851070'
    return product


@pytest.mark.parametrize('alter', ['provider-id', 'shared', 'missing-sku', 'different-sku', 'value-conflict',
                                   'missing-stored-evidence', 'duplicate-value', 'option-count'])
def test_does_not_guess_from_display_names_or_incomplete_variant_evidence(alter):
    product = cached(27)
    if alter == 'provider-id':
        product['raw_salla']['id'] = 1008190363
    elif alter == 'shared':
        product['raw_salla']['customized_sku_quantity'] = False
    elif alter == 'missing-sku':
        product['raw_salla']['skus'] = product['raw_salla']['skus'][:1]
    elif alter == 'different-sku':
        product['raw_salla']['skus'][0]['id'] = 999
        product['variants'] = deepcopy(provider(27)['skus'])
    elif alter == 'value-conflict':
        product['raw_salla']['skus'][0]['related_option_values'] = [int(SILVER_VALUE)]
        product['variants'] = deepcopy(provider(27)['skus'])
    elif alter == 'missing-stored-evidence':
        product['variants'] = deepcopy(product['variants'])
        product['variants'][0].pop('related_option_values')
    elif alter == 'duplicate-value':
        product['raw_salla']['options'][2]['values'][0]['id'] = int(GOLD_VALUE)
    else:
        product['options_count'] += 1
    assert stock_option_source(product) is product
    if alter != 'shared':
        assert all(not row['choices'] for row in cached_counts(product))


@pytest.mark.parametrize('silver_cached', [27, 26])
def test_exact_variant_review_accepts_unchanged_gold_rejects_stale_silver_and_saves_each_once(silver_cached, monkeypatch):
    source = cached(silver_cached)
    live = provider(26)
    snapshot = deepcopy(source)
    assert normalize_variants(source, stock_options=True)['options'][0]['id'] == COLOR
    assert source == snapshot
    assert [r['label'] for r in cached_counts(source)] == ['ذهبي', 'فضي']

    async def provider_read(db, owner, method, path, **kwargs):
        assert owner == 'owner' and method == 'GET' and path == '/products/1008190362'
        return {'data': deepcopy(live)}

    monkeypatch.setattr('salla_integration.service.call_salla', provider_read)

    async def scenario(db):
        owner = {'id': 'owner'}
        await db.users.insert_one({'id': 'owner', 'role': 'owner', 'is_active': True})
        await db.mezan_products_v2.insert_one(deepcopy(source))
        await db.warehouse_locations_warehouses.insert_one({'user_id': 'owner', 'id': 'test-wh',
            'name': 'Synthetic warehouse', 'status': 'active', 'inventory_scope': 'standalone'})
        await db.warehouse_locations.insert_one({'user_id': 'owner', 'id': 'test-shelf',
            'warehouse_id': 'test-wh', 'name': 'Synthetic location', 'state': 'empty',
            'max_items': 300, 'occupancy': None})
        await set_control(db, owner, {'revision': 0, 'paused': False})

        app = FastAPI()
        async def principal():
            return owner
        app.include_router(make_operational_balance_router(db, principal))
        prefix = '/operational-balances'
        base = prefix + '/standalone-inventory'
        role_url = prefix + '/inventory-products/' + PID + '/option-roles'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            async def post(path, body):
                response = await client.post(path, json=body)
                assert response.status_code == 200, response.text
                return response.json()
            read = await client.get(base + '/salla')
            assert read.status_code == 200, read.text
            product = read.json()['products'][0]
            assert product['id'] == PID
            counts = {r['variant']: r for r in product['salla_counts']}
            assert (counts[GOLD]['label'], counts[SILVER]['label']) == ('ذهبي', 'فضي')
            assert counts[GOLD]['choices'] == {COLOR: GOLD_VALUE}
            assert counts[SILVER]['choices'] == {COLOR: SILVER_VALUE}
            assert product['selection_combinations'] == [
                [{'option_id': COLOR, 'value_id': GOLD_VALUE}],
                [{'option_id': COLOR, 'value_id': SILVER_VALUE}]]
            gold_check = await client.post(base + '/salla/check', params={'product': PID, 'opening': counts[GOLD]['opening']})
            assert gold_check.status_code == 200, gold_check.text
            assert gold_check.json()['initial'] == 118 and float(gold_check.json()['cost']) == 6
            silver_check = await client.post(base + '/salla/check', params={'product': PID, 'opening': counts[SILVER]['opening']})
            if silver_cached == 27:
                assert silver_check.status_code == 409
                assert silver_check.json()['detail']['code'] == 'opening_source_changed'
            else:
                assert silver_check.status_code == 200, silver_check.text
                assert silver_check.json()['initial'] == 26 and float(silver_check.json()['cost']) == 6
            await post(base + '/salla/decision', {'product': PID, 'provider_id': '1008190362',
                                                  'physical': True, 'revision': 0})
            view = (await client.get(role_url)).json()
            roles = {COLOR: 'physical', '410353505': 'customization', '1783864930': 'informational',
                     '1144569187': 'informational', '369482860': 'informational'}
            assert set(view['roles']) == set(roles)
            assert next(o for o in view['options'] if o['id'] == COLOR)['role_locked'] is True
            updated = await client.put(role_url, json={'expected_revision': view['revision'],
                'catalog_fingerprint': view['catalog_fingerprint'], 'roles': roles})
            assert updated.status_code == 200, updated.text
            for vid, value, qty in [(GOLD, GOLD_VALUE, 118), (SILVER, SILVER_VALUE, silver_cached)]:
                body = {'request_id': counts[vid]['opening'], 'lines': [{
                    'kind': 'product', 'item_id': PID,
                    'location_id': 'test-shelf', 'quantity': qty, 'unit_cost': '6.00',
                    'inventory_option_policy_revision': 1,
                    'purchase_configuration': {'state': 'raw', 'inputs': [],
                        'selections': [{'option_id': COLOR, 'value_id': value}],
                        'deferred_option_ids': ['410353505']}}]}
                if vid == SILVER and silver_cached == 27:
                    blocked = await client.post(base + '/preview', json=body)
                    assert blocked.status_code == 409, blocked.text
                    assert blocked.json()['detail']['code'] == 'salla_opening_changed'
                    continue
                wrong = deepcopy(body)
                wrong['lines'][0]['purchase_configuration']['selections'][0]['value_id'] = SILVER_VALUE if vid == GOLD else GOLD_VALUE
                assert (await client.post(base + '/preview', json=wrong)).status_code == 409
                result = await post(base + '/preview', body)
                assert result['total_quantity'] == qty
                assert result['total_cost'] == f'{6 * qty}.00'
                assert result['financial_effect'] == 'none'
                command = {**body, 'preview_hash': result['preview_hash']}
                saved = await post(base + '/save', command)
                assert await post(base + '/save', command) == saved
                assert (await client.post(base + '/preview', json=body)).status_code == 409

        expected = 1 if silver_cached == 27 else 2
        assert await db[ENTRIES].count_documents({}) == expected
        receipts = await db[RECEIPTS].find({}).to_list(3)
        assert len(receipts) == expected
        assert len({r['configuration_key'] for r in receipts}) == expected
        assert sorted(r['quantity'] for r in receipts) == ([118] if expected == 1 else [26, 118])
        assert all(r['financial_effect'] == 'none' for r in receipts)
        stored = await db.mezan_products_v2.find_one({'mezan_product_id': PID})
        assert stored['options'] == snapshot['options'] and stored['raw_salla'] == snapshot['raw_salla']
        for collection in NO_FINANCIAL:
            assert await db[collection].count_documents({}) == 0, collection

    run(scenario)
