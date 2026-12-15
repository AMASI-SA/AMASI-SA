"""New external carriers use their official AWB without a settings entry."""
from copy import deepcopy

import pytest

from order_engine import amasi_shipping_compat as compat
from salla_integration.service import SallaError
from salla_shipping import CURRENT_SHIPPING
from test_carrier_shipment_read_fallback import ORDER, SHIPMENT, scenario


@pytest.mark.asyncio
@pytest.mark.parametrize('label_available', [False, True])
async def test_wateen_official_label_uses_current_shipment_and_gets_only(monkeypatch, label_available):
    db, calls = await scenario(monkeypatch)
    await db.unified_orders.update_one({'order_number': '3001'}, {'$set': {
        f'{CURRENT_SHIPPING}.company_name': 'وتين الامداد',
        f'{CURRENT_SHIPPING}.company_code': '987',
    }})
    before = await db.unified_orders.find_one({'order_number': '3001'})
    shipment = {**SHIPMENT, 'courier_name': 'وتين الامداد', 'courier_id': 987,
                'is_international': False, 'status': 'in_progress',
                'tracking_number': 'WTN-SYNTHETIC', 'shipping_number': 'WTN-SYNTHETIC'}
    official_url = 'https://carrier.example/wateen-official.pdf'

    async def provider(database, owner, method, path, **kwargs):
        calls.append((method, path))
        assert method == 'GET'
        if path == '/orders/42':
            return {'data': deepcopy(ORDER)}
        if path == '/orders/42/shipments':
            raise SallaError('Synthetic deprecated endpoint denial', status_code=403)
        if path == '/shipments':
            return {'data': [deepcopy(shipment)]}
        if path == '/shipments/99':
            return {'data': {**shipment, 'label': {'url': official_url} if label_available else None}}
        if path == '/shipments/99/tracking':
            return {'data': deepcopy(shipment)}
        raise AssertionError(path)

    monkeypatch.setattr(compat, 'call_salla', provider)
    result = await compat.carrier_label(db, 'owner', '3001', issue=False, completed_only=True)
    assert result['ready'] is label_available
    assert result['courier_name'] == 'وتين الامداد'
    assert result['tracking_number'] == 'WTN-SYNTHETIC'
    assert result['label_url'] == (official_url if label_available else None)
    assert await db.settings.count_documents({}) == 0
    assert await db.unified_orders.find_one({'order_number': '3001'}) == before
