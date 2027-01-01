"""Provider shape observed in production; all identifiers/text are synthetic."""
from copy import deepcopy

from order_cost_authority import calculate_catalog_line_cost, line_fingerprint
from report_option_recovery import attach_report_option_evidence


def fixture():
    item = {'order_item_id': 'line1', 'product_id': 'product1', 'quantity': 2, 'options': []}
    order = {'order_number': 'order1', 'products': [item]}
    raw = {'order_number': 'order1', 'raw_by_source': {'salla_direct': {
        'reference_id': 'order1', 'items': [{'id': 'line1', 'product_id': 'product1',
            'quantity': 2, 'options': [{'id': 'checkout-row', 'product_option_id': 'emb',
                'name': 'Renamed question', 'value': {'id': 'yes', 'name': 'Renamed answer'}}]}]}}}
    return order, raw


def cost(item, *, current_report=True):
    return calculate_catalog_line_cost(item, current_report=current_report,
        product={'options': [{'id': 'emb', 'name': 'Old question', 'values': [
            {'id': 'yes', 'name': 'Old answer'}, {'id': 'no', 'name': 'No'}]}]},
        profile={'base_cost': 15}, product_bindings=[{'resource_id': 'bag'}],
        option_bindings=[{'id': 'binding', 'option_id': 'emb', 'value_id': 'yes',
                         'mode': 'resource', 'resource_id': 'emb'}],
        resources={'bag': {'unit_cost': 1.2}, 'emb': {'unit_cost': 8}})


def test_exact_raw_line_restores_report_cost_without_changing_historical_identity():
    order, raw = fixture()
    fingerprint = line_fingerprint(order['products'][0])
    attach_report_option_evidence([order], [raw])
    assert line_fingerprint(order['products'][0]) == fingerprint
    assert order['products'][0]['options'] == []
    result = cost(order['products'][0])
    assert result['line_total'] == 48.4
    assert result['mezan_cost_complete'] is True


def test_recovery_never_uses_sku_or_another_order_or_quantity():
    for field, value in [('id', 'different'), ('product_id', 'other'), ('quantity', 3)]:
        order, raw = fixture()
        raw['raw_by_source']['salla_direct']['items'][0][field] = value
        attach_report_option_evidence([order], [raw])
        assert cost(order['products'][0])['mezan_cost_complete'] is False
    order, raw = fixture()
    raw['raw_by_source']['salla_direct']['reference_id'] = 'other-order'
    attach_report_option_evidence([order], [raw])
    assert cost(order['products'][0])['mezan_cost_complete'] is False


def test_duplicate_provider_or_canonical_lines_do_not_guess():
    for side in ['provider', 'canonical']:
        order, raw = fixture()
        rows = raw['raw_by_source']['salla_direct']['items'] if side == 'provider' else order['products']
        rows.append(deepcopy(rows[0]))
        attach_report_option_evidence([order], [raw])
        assert cost(order['products'][0])['mezan_cost_complete'] is False


def test_existing_choices_are_never_overwritten():
    order, raw = fixture()
    order['products'][0]['options'] = [{'option_id': 'emb', 'value_id': 'no'}]
    attach_report_option_evidence([order], [raw])
    assert cost(order['products'][0])['line_total'] == 32.4


import pytest


@pytest.mark.asyncio
async def test_dashboard_and_sold_http_read_provider_choices_without_writes():
    import httpx
    from fastapi import FastAPI
    from mongomock_motor import AsyncMongoMockClient
    from auth import DEFAULT_PAYMENT_METHODS, PAYMENT_FEE_DEFAULTS_VERSION
    from dashboard_v2_routes import _filtered_orders, build_mezan_v2_product_cost, build_mezan_v2_product_cost_cooperative, make_dashboard_v2_router
    from product_fulfillment_rules import PRODUCT_RESOURCE_BINDINGS
    from product_option_cost_routes import BINDINGS, RESOURCES
    from product_v2_details_routes import COST_PROFILES
    from product_v2_routes import PRODUCTS
    from tests.test_dashboard_bundle_cost_authority import ReadOnlyDB

    db = AsyncMongoMockClient().raw_option_reports
    owner = 'synthetic-owner'
    await db.settings.insert_one({'user_id': owner, 'payment_methods': deepcopy(DEFAULT_PAYMENT_METHODS),
        'payment_fee_defaults_version': PAYMENT_FEE_DEFAULTS_VERSION})
    order, raw = fixture()
    order.update(user_id=owner, order_date='2026-11-05', order_status='تم التنفيذ',
                 total_amount=200, currency='SAR', raw_by_source=raw['raw_by_source'])
    order['products'][0].update(total=200, sku='SYNTHETIC')
    await db.unified_orders.insert_one(deepcopy(order))
    # Same order identity in another tenant must never supply recovery evidence.
    await db.unified_orders.insert_one({**deepcopy(order), 'user_id': 'other-owner'})
    await db[PRODUCTS].insert_one({'user_id': owner, 'salla_product_id': 'product1', 'sku': 'SYNTHETIC',
        'options': [{'id': 'emb', 'name': 'Old question', 'values': [{'id': 'yes', 'name': 'Old answer'}, {'id': 'no', 'name': 'No'}]}]})
    await db[COST_PROFILES].insert_one({'user_id': owner, 'salla_product_id': 'product1', 'base_cost': 15})
    await db[PRODUCT_RESOURCE_BINDINGS].insert_one({'user_id': owner, 'salla_product_id': 'product1', 'id': 'bag-binding', 'resource_id': 'bag'})
    await db[BINDINGS].insert_one({'user_id': owner, 'salla_product_id': 'product1', 'id': 'emb-binding', 'option_id': 'emb', 'value_id': 'yes', 'mode': 'resource', 'resource_id': 'emb'})
    await db[RESOURCES].insert_many([{'user_id': owner, 'id': 'bag', 'unit_cost': 1.2}, {'user_id': owner, 'id': 'emb', 'unit_cost': 8}])
    readonly = ReadOnlyDB(db)
    orders = await _filtered_orders(readonly, owner, from_date='2026-11-05', to_date='2026-11-05', payment_methods=None, shipping_companies=None)
    assert len(orders) == 1
    for builder in (build_mezan_v2_product_cost, build_mezan_v2_product_cost_cooperative):
        result = await builder(readonly, owner, orders)
        assert result['total'] == 48.4, result
        assert result['missing_product_cost_count'] == 0
        assert result['product_rows'][0]['total_cost'] == 48.4

    async def user():
        return {'id': owner, 'role': 'owner'}
    async def unused(**kwargs):
        raise AssertionError('Legacy report not needed')
    app = FastAPI()
    app.include_router(make_dashboard_v2_router(readonly, user, unused, lambda current: None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/dashboard-v2/sold-products', params={'from_date': '2026-11-05', 'to_date': '2026-11-05'})
    assert response.status_code == 200, response.text
    assert response.json()['totals']['total_cost'] == 48.4
    assert response.json()['incomplete_count'] == 0
    stored = await db.unified_orders.find_one({'user_id': owner})
    assert stored['products'][0]['options'] == []
    assert '_report_options_raw' not in stored['products'][0]


@pytest.mark.parametrize('alias', ['unknown', 'conflict'])
def test_explicit_provider_identity_cannot_be_replaced_by_matching_text(alias):
    order, raw = fixture()
    option = raw['raw_by_source']['salla_direct']['items'][0]['options'][0]
    option['name'] = 'Old question'
    option['value']['name'] = 'Old answer'
    if alias == 'unknown':
        option['product_option_id'] = 'unknown'
    else:
        option['option_id'] = 'different'
    attach_report_option_evidence([order], [raw])
    assert cost(order['products'][0])['mezan_cost_complete'] is False


def test_current_bundle_estimate_uses_same_recovered_provider_identity():
    from current_bundle_reporting_estimate import _choice_pairs
    order, raw = fixture()
    attach_report_option_evidence([order], [raw])
    product = {'options': [{'id': 'emb', 'name': 'Old question', 'values': [
        {'id': 'yes', 'name': 'Old answer'}, {'id': 'no', 'name': 'No'}]}]}
    assert _choice_pairs(order['products'][0], product) == {('emb', 'yes')}
    raw['raw_by_source']['salla_direct']['items'][0]['options'][0]['product_option_id'] = 'unknown'
    attach_report_option_evidence([order], [raw])
    with pytest.raises(ValueError):
        _choice_pairs(order['products'][0], product)


@pytest.mark.asyncio
async def test_cooperative_recovery_yields_without_changing_result():
    from report_option_recovery import attach_report_option_evidence_cooperative
    order, raw = fixture()
    calls = []
    async def checkpoint():
        calls.append(True)
    await attach_report_option_evidence_cooperative([order], [raw], checkpoint=checkpoint)
    assert len(calls) >= 2
    assert cost(order['products'][0])['line_total'] == 48.4


def test_existing_frozen_cost_authority_remains_unchanged():
    from order_cost_authority import resolve_order_line_cost
    order, raw = fixture()
    item = order['products'][0]
    fingerprint = line_fingerprint(item)
    historical = cost(item)
    authority = {'lines': {('order1', 'line1'): {
        'line_fingerprint': fingerprint, 'quantity': 2, 'product_id': 'product1',
        'cost': historical, 'cost_authority': 'intake_snapshot'}}}
    attach_report_option_evidence([order], [raw])
    resolved = resolve_order_line_cost(item, order_number='order1', catalog_cost=cost(item),
        authority=authority, product_id='product1')
    assert resolved['line_total'] == 32.4
    assert resolved['mezan_cost_complete'] is False


def test_financial_catalog_calculation_does_not_consume_report_evidence():
    order, raw = fixture()
    attach_report_option_evidence([order], [raw])
    assert cost(order['products'][0], current_report=False)['line_total'] == 32.4
    assert cost(order['products'][0], current_report=False)['mezan_cost_complete'] is False


def test_repeated_hydration_cannot_keep_stale_evidence():
    order, raw = fixture()
    attach_report_option_evidence([order], [raw])
    assert cost(order['products'][0])['mezan_cost_complete'] is True
    raw['raw_by_source']['salla_direct']['reference_id'] = 'different'
    attach_report_option_evidence([order], [raw])
    assert cost(order['products'][0])['mezan_cost_complete'] is False


@pytest.mark.parametrize("base_profile,salla_cost,expected", [({"base_cost": 40}, 39, 45.5), ({}, 39, 44.5)])
def test_unbilled_report_uses_catalog_base_and_bag_for_unordered_option(base_profile, salla_cost, expected):
    order, provider = fixture()
    item = order["products"][0]
    item["quantity"] = 1
    source = provider["raw_by_source"]["salla_direct"]["items"][0]
    item["order_item_id"] = "salla:order1:line1"
    source.update(quantity=1, options=[{"product_option_id": "size", "name": "Size", "value": "M"}])
    attach_report_option_evidence([order], [provider])
    kwargs = dict(product={"cost_price_from_salla": salla_cost, "options": [
        {"id":"size", "name":"Size", "values":[{"id":"medium","name":"M"}]},
        {"id":"emb", "name":"Embroidery", "values":[{"id":"yes","name":"Yes"}]}]},
        profile=base_profile, product_bindings=[{"id":"bag", "resource_id":"bag"}],
        option_bindings=[{"id":"rule", "option_id":"emb", "value_id":"yes","mode":"resource","resource_id":"svc"}],
        resources={"bag":{"unit_cost":5.5}, "svc":{"kind":"service","unit_cost":8}})
    result = calculate_catalog_line_cost(item, current_report=True, use_recorded_choices=True, **kwargs)
    assert result["calculation_cost_available"] and result["line_total"] == expected
    assert result["uses_salla_fallback"] == (not base_profile)
    assert result["cost_detail_cells"][-1]["status"] == "not_required"
    assert not calculate_catalog_line_cost(item, **kwargs)["calculation_cost_available"]
    # A present but invalid answer in the provider payload must never be treated as an omission.
    source["options"].append({"name":"Embroidery", "value":"unrecognized"})
    attach_report_option_evidence([order], [provider])
    assert not calculate_catalog_line_cost(item, current_report=True, use_recorded_choices=True, **kwargs)["calculation_cost_available"]


@pytest.mark.parametrize("source_options,complete", [
    ([], True), (None, False), ([{"id": "checkout-id"}], False),
    ([{"name": "Unknown former question", "value": "Yes"}], False),
    ([{"option_id": "unrelated", "product_option_id": "conflicting"}], False),
])
def test_unbilled_estimate_distinguishes_explicit_absence_from_unusable_provider_data(source_options, complete):
    order, raw = fixture()
    item = order["products"][0]
    raw["raw_by_source"]["salla_direct"]["items"][0]["options"] = source_options
    attach_report_option_evidence([order], [raw])
    kwargs = dict(product={"options": [{"id": "emb", "name": "Embroidery",
                                       "values": [{"id": "yes", "name": "Yes"}]}]},
                  profile={"base_cost": 40}, product_bindings=[], resources={},
                  option_bindings=[{"id": "emb-yes", "option_id": "emb", "value_id": "yes",
                                    "mode": "direct", "direct_amount": 8}])
    result = calculate_catalog_line_cost(item, current_report=True, use_recorded_choices=True, **kwargs)
    assert result["calculation_cost_available"] is complete
    if complete:
        assert result["line_total"] == 80
        kwargs["profile"] = {}
        unpriced = calculate_catalog_line_cost(item, current_report=True, use_recorded_choices=True, **kwargs)
        assert unpriced["calculation_cost_available"] is False
        assert "base_cost_or_fx_missing" in unpriced["missing_cost_reasons"]


@pytest.mark.parametrize("kind", ["text", "textarea"])
@pytest.mark.parametrize("binding", ["__option__", "filled"])
@pytest.mark.parametrize("answers,expected", [
    ([], 118),
    ([{"option_id": "name", "value": ""}], 118),
    ([{"option_id": "name", "value": "   "}], 118),
    ([{"option_id": "name", "value": "اسم"}], 128),
    (None, None),
    ([{"id": "ambiguous"}], None),
])
def test_optional_name_cost_on_verified_order_line(kind, binding, answers, expected):
    order, raw = fixture()
    item = order["products"][0]
    source = raw["raw_by_source"]["salla_direct"]["items"][0]
    source["options"] = answers
    attach_report_option_evidence([order], [raw])
    field = {"id": "name", "name": "الاسم على السديري", "type": kind,
             "required": False, "values": []}
    kwargs = dict(product={"options": [field]}, profile={"base_cost": 115},
                  product_bindings=[{"id": "bag-link", "resource_id": "bag"}],
                  resources={"bag": {"unit_cost": 3}, "emb": {"unit_cost": 10}},
                  option_bindings=[{"id": "name-link", "option_id": "name",
                                    "option_name": field["name"], "value_id": binding,
                                    "mode": "resource", "resource_id": "emb"}])

    def calculate():
        return calculate_catalog_line_cost(item, current_report=True,
                                           use_recorded_choices=True, **kwargs)

    result = calculate()
    assert result["calculation_cost_available"] is (expected is not None)
    if expected is not None:
        assert result["line_total"] == 2 * expected
    if answers == []:
        field["required"] = True
        assert not calculate()["calculation_cost_available"]
        field["required"] = False
        field["visibility"] = "on_condition"
        assert not calculate()["calculation_cost_available"]


def test_embroidery_total_across_products_keeps_paid_names_and_packaging():
    total = 0
    for label, base, count, value in (
        ("الاسم على السديري", 65, 1, "اسم"),
        ("اسم الطفل", 115, 5, "اسم"),
        ("الاسم على السديري", 115, 1, None),
    ):
        order, raw = fixture()
        item = order["products"][0]
        source = raw["raw_by_source"]["salla_direct"]["items"][0]
        item["quantity"] = source["quantity"] = count
        if value:
            source["options"].append({"option_id": "name", "value": value})
        attach_report_option_evidence([order], [raw])
        result = calculate_catalog_line_cost(
            item, current_report=True, use_recorded_choices=True,
            product={"options": [{"id": "name", "name": label, "type": "text",
                                  "required": False, "values": []}]},
            profile={"base_cost": base},
            product_bindings=[{"id": "bag-link", "resource_id": "bag"}],
            resources={"bag": {"unit_cost": 3}},
            option_bindings=[{"id": "name-link", "option_id": "name", "option_name": label,
                              "value_id": "__option__", "mode": "direct", "direct_amount": 10}])
        assert result["calculation_cost_available"]
        total += result["line_total"]
    assert total == 836
