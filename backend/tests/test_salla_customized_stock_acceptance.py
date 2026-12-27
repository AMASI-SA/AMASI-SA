"""Local isolated acceptance for the two observed Salla necklace shapes.
Provider GET is stubbed; no live inventory, payments or accounting access.
"""
from copy import deepcopy
from datetime import datetime, timezone
import pytest
from fastapi import FastAPI
import httpx
from operational_balance_routes import make_operational_balance_router
from product_v2_routes import normalize_salla_product
from standalone_inventory_entry import ENTRIES, REVIEWS, set_control
from operational_opening_inventory import RECEIPTS
from operational_inventory_projection import projection
from test_operational_balance_cached_opening_acceptance import run, NO_FINANCIAL


def form(oid, name, kind='text', required=False, **extra):
    return {'id': oid, 'name': name, 'type': kind, 'required': required,
            'purpose': 'form', 'visibility': 'always', 'values': [], **extra}


def fixture(sku):
    if sku == 'AMS10001':
        sid, quantity = 47674106, 27
        name, gift, yes, no, card, note = 611903043, 1984234828, 1417241604, 642220805, 1075979341, 302990158
        engraving = []
    else:
        sid, quantity = 1501842963, 135
        name, gift, yes, no, card, note = 282735710, 1655133023, 589317988, 2098030181, 1015837272, 241865049
        engraving = [form(208992697, 'لون حفر', 'radio', True,
                          values=[{'id': 71709724, 'name': 'اسود'}, {'id': 1445155613, 'name': 'ابيض'}])]
    raw = {'id': sid, 'sku': sku, 'name': 'سلسال الأقحوان – اختبار محلي', 'type': 'service',
           'status': 'sale', 'quantity': quantity, 'cost_price': '10', 'require_shipping': True,
           'managed_by_branches': False, 'customized_sku_quantity': False,
           'unlimited_quantity': False, 'skus': [], 'options': [
               form(name, 'الاسم'), *engraving,
               form(gift, 'هل تريد اضافه كرت اهداء', 'radio', True,
                    values=[{'id': yes, 'name': 'نعم'}, {'id': no, 'name': 'لا'}]),
               form(card, 'الكتابه على الكرت', visibility='on_condition',
                    visibility_condition_type='=', visibility_condition_option=gift, visibility_condition_value=yes),
               form(note, 'ملاحظات')]}
    roles = {str(o['id']): ('customization' if o['id'] == name or o in engraving else 'informational')
             for o in raw['options']}
    return raw, roles


@pytest.mark.parametrize('sku', ['AMS10001', 'AMS10002'])
def test_local_service_classification_then_option_roles_and_opening_exactly_once(sku, monkeypatch):
    raw, roles = fixture(sku)
    pid = f"mpv2_{raw['id']}"
    provider_calls = []

    async def provider_read(db, owner, method, path, **kwargs):
        assert owner == 'owner' and method == 'GET' and path == f"/products/{raw['id']}"
        provider_calls.append(path)
        return {'data': deepcopy(raw)}

    monkeypatch.setattr('salla_integration.service.call_salla', provider_read)

    async def scenario(db):
        owner = {'id': 'owner'}
        await db.users.insert_one({'id': 'owner', 'role': 'owner', 'is_active': True})
        await db.mezan_products_v2.insert_one(normalize_salla_product(raw, user_id='owner',
                                               synced_at=datetime.now(timezone.utc)))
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
        role_url = prefix + '/inventory-products/' + pid + '/option-roles'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            async def post(path, body):
                response = await client.post(path, json=body)
                assert response.status_code == 200, response.text
                return response.json()
            read = await client.get(base + '/salla')
            assert read.status_code == 200, read.text
            product = read.json()['products'][0]
            assert product['id'] == pid and product['classification']['physical'] is False
            count, = product['salla_counts']
            token = count['opening']
            assert count['variant'] == '' and count['quantity'] == raw['quantity']
            assert not count['initial']
            params = {'product': pid, 'opening': token}
            check = await client.post(base + '/salla/check', params=params)
            assert check.status_code == 200, check.text
            assert check.json()['initial'] == raw['quantity'] and float(check.json()['cost']) == 10
            deferred = sorted(oid for oid, role in roles.items() if role == 'customization')
            body = {'request_id': token, 'lines': [{'kind': 'product', 'item_id': pid,
                'location_id': 'test-shelf', 'quantity': raw['quantity'], 'unit_cost': '10.00',
                'inventory_option_policy_revision': 0, 'purchase_configuration': {
                    'state': 'raw', 'inputs': [], 'selections': [], 'deferred_option_ids': deferred}}]}
            blocked = await client.post(base + '/preview', json=body)
            assert blocked.status_code == 422 and blocked.json()['detail']['code'] == 'opening_inventory_nonphysical_product'
            classified = await post(base + '/salla/decision', {
                'product': pid, 'provider_id': str(raw['id']), 'physical': True, 'revision': 0})
            assert classified['revision'] == 1
            assert await db[ENTRIES].count_documents({}) == 0 and await db[RECEIPTS].count_documents({}) == 0
            read = await client.get(base + '/salla')
            assert read.json()['products'][0]['classification']['physical'] is True
            view = (await client.get(role_url)).json()
            assert set(view['roles']) == set(roles)
            if sku == 'AMS10002':
                assert view['roles']['208992697'] == 'physical'  # previously unclassified form choice
            updated = await client.put(role_url, json={'expected_revision': view['revision'],
                'catalog_fingerprint': view['catalog_fingerprint'], 'roles': roles})
            assert updated.status_code == 200, updated.text
            assert updated.json()['revision'] == 1 and updated.json()['roles'] == roles
            stale = await client.post(base + '/preview', json=body)
            assert stale.status_code == 409 and stale.json()['detail']['code'] == 'inventory_option_policy_changed'
            body['lines'][0]['inventory_option_policy_revision'] = 1
            result = await post(base + '/preview', body)
            assert result['total_quantity'] == raw['quantity']
            assert result['total_cost'] == f"{raw['quantity'] * 10}.00"
            assert result['financial_effect'] == 'none' and result['fulfillment_eligible'] is False
            assert result['lines'][0]['preparation_state'] == 'requires_preparation'
            assert result['lines'][0]['purchase_configuration'] == {
                'state': 'raw', 'selections': [], 'inputs': [], 'deferred_option_ids': deferred}
            assert await db[RECEIPTS].count_documents({}) == 0
            assert (await client.post(base + '/salla/check', params=params)).status_code == 200
            command = {**body, 'preview_hash': result['preview_hash']}
            saved = await post(base + '/save', command)
            assert await post(base + '/save', command) == saved
            assert (await client.post(base + '/preview', json=body)).status_code == 409
            read = await client.get(base + '/salla')
            assert read.status_code == 200, read.text
            approved_count, = read.json()['products'][0]['salla_counts']
            assert approved_count['approved'] is True and approved_count['approved_quantity'] == raw['quantity']
        assert len(provider_calls) == 2
        assert await db[ENTRIES].count_documents({}) == 1
        assert await db[RECEIPTS].count_documents({}) == 1
        receipt = await db[RECEIPTS].find_one({})
        assert receipt['quantity'] == raw['quantity'] and receipt['location_id'] == 'test-shelf'
        assert receipt['financial_effect'] == 'none'
        assert (await db.warehouse_locations.find_one({'id': 'test-shelf'}))['occupancy']['total_quantity'] == raw['quantity']
        stored = await db.mezan_products_v2.find_one({'mezan_product_id': pid})
        assert stored['raw_salla'] == raw and stored['product_type'] == 'service'
        assert await db[REVIEWS].count_documents({}) == 1
        stock = await projection(db, 'owner')
        assert sum(item['physical'] for item in stock['items']) == raw['quantity']
        for collection in NO_FINANCIAL:
            assert await db[collection].count_documents({}) == 0, collection
    run(scenario)
