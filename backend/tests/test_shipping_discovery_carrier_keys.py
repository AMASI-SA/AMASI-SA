"""Exercise the discovery endpoint without starting the production app/workers."""
import ast
from copy import deepcopy
from pathlib import Path

import pytest
from mongomock_motor import AsyncMongoMockClient


def endpoint(db, settings):
    # Compile only the route function: importing server starts unrelated services.
    tree = ast.parse((Path(__file__).parents[1] / 'server.py').read_text(encoding='utf-8'))
    route = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                 and node.name == 'discover_shipping_companies')
    route.decorator_list = []

    async def user_settings(database, owner):
        assert database is db and owner == 'owner'
        return deepcopy(settings)

    scope = {'db': db, 'ensure_user_settings': user_settings,
             'DEFAULT_SHIPPING_COMPANIES': [], 'Depends': lambda value: None,
             'current_user': None}
    exec(compile(ast.Module(body=[route], type_ignores=[]), 'server-discovery', 'exec'), scope)
    return scope['discover_shipping_companies']


@pytest.mark.asyncio
async def test_discovery_returns_exact_carrier_key_without_changing_settings_or_orders():
    db = AsyncMongoMockClient().new_carrier_discovery
    settings = {'shipping_companies': [{'name': 'SMSA', 'cost': 15, 'vat_rate': .15}]}
    original = deepcopy(settings)
    await db.unified_orders.insert_many([
        {'user_id': 'owner', 'shipping_company': 'وتين الامداد',
         'shipping_company_code': '262972013', 'shipping_cost': 24.07},
        {'user_id': 'owner', 'shipping_company': 'وتين الامداد',
         'salla_shipping_current': {'company_code': '262972013'}, 'shipping_cost': 24.07},
        {'user_id': 'other-owner', 'shipping_company': 'Other carrier',
         'shipping_company_code': 'foreign', 'shipping_cost': 100},
    ])
    before = await db.unified_orders.find({}).to_list(None)
    result = await endpoint(db, settings)({'id': 'owner'})
    assert len(result['unconfigured']) == 1
    carrier = result['unconfigured'][0]
    assert carrier['name'] == 'وتين الامداد'
    assert carrier['orders_count'] == 2
    assert carrier['salla_carrier_key'] == '262972013'
    assert carrier['salla_carrier_keys'] == ['262972013']
    assert carrier['avg_shipping_cost'] == 24.07
    assert settings == original
    assert await db.unified_orders.find({}).to_list(None) == before


@pytest.mark.asyncio
async def test_ambiguous_and_missing_codes_are_not_guessed_from_names_or_stale_root_fields():
    db = AsyncMongoMockClient().ambiguous_carriers
    await db.unified_orders.insert_many([
        {'user_id': 'owner', 'shipping_company': 'Shared name', 'shipping_company_code': 11},
        {'user_id': 'owner', 'shipping_company': 'Shared name', 'shipping_company_code': 22},
        {'user_id': 'owner', 'shipping_company': 'Name only'},
        {'user_id': 'owner', 'shipping_company': 'Current carrier',
         'shipping_company_code': 'old-carrier',
         'salla_shipping_current': {'company_name': 'Current carrier', 'company_code': None}},
    ])
    result = await endpoint(db, {'shipping_companies': []})({'id': 'owner'})
    carriers = {row['name']: row for row in result['unconfigured']}
    assert carriers['Shared name']['salla_carrier_keys'] == ['11', '22']
    assert carriers['Shared name']['salla_carrier_key'] is None
    assert carriers['Name only']['salla_carrier_key'] is None
    assert carriers['Current carrier']['salla_carrier_key'] is None
