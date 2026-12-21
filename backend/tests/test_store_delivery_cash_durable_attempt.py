"""Provider success followed by local failure must remain resumable once.

All records are synthetic on an isolated real Mongo replica set. The provider
and an unavailable local transaction boundary are the only injected faults.
"""
from fastapi import HTTPException
import pytest
from unittest.mock import AsyncMock

import store_delivery_delivery_commit as capture
import store_delivery_driver_app_routes as delivery
from .test_store_delivery_bank_transfer_completion import fixture, upload


@pytest.mark.asyncio
async def test_cash_provider_success_then_storage_failure_recovers_original_capture_without_reposting(monkeypatch):
    async with fixture(monkeypatch) as (db, client, provider):
        proof = await upload(client, 'delivery-proof', 'proof_reference')
        payload = {'barcode': '101', 'target_status': 'delivered', 'payment_method': 'cash',
            'delivery_proof_reference': proof, 'physical_cash_amount': '70.00', 'physical_cash_confirmed': True}
        original_transaction = capture.operational_owner
        failed = False
        async def unavailable_once(*args, **kwargs):
            nonlocal failed
            if not failed:
                failed = True
                raise HTTPException(503, detail={'code': 'synthetic_storage_unavailable'})
            return await original_transaction(*args, **kwargs)
        monkeypatch.setattr(capture, 'operational_owner', unavailable_once)
        readback = AsyncMock(return_value={'slug': 'delivered', 'verified_slug': 'delivered'})
        monkeypatch.setattr(delivery, '_read_salla_delivered_status', readback)
        first = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert first.status_code == 503, first.text
        provider.assert_awaited_once()
        assert (await db.store_delivery_assignments.find_one({}))['status'] == 'out_for_delivery'
        assert await db.store_delivery_driver_earnings.count_documents({}) == 0
        assert await db.store_delivery_collections.count_documents({}) == 0

        # A source update after successful delivery can arrive before the app
        # resumes. It cannot erase the physical cash observed in that attempt.
        await db.unified_orders.update_one({}, {'$set': {'order_status_slug': 'delivered',
            'remaining_amount': 0, 'paid_amount': 70, 'payment_status': 'paid'}})
        recovered = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()['status'] == 'delivered'
        provider.assert_awaited_once()
        assert readback.await_count >= 1
        assert await db.store_delivery_driver_earnings.count_documents({}) == 1
        assert await db.store_delivery_collections.count_documents({}) == 1
        fee = await db.store_delivery_driver_earnings.find_one({})
        cash = await db.store_delivery_collections.find_one({})
        assert fee['amount'] == 20 and cash['amount'] == cash['cod_custody_amount'] == 70
        assert cash['physical_cash_evidence']['physical_cash_amount'] == '70.00'
        again = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert again.status_code == 200, again.text
        assert await db.store_delivery_driver_earnings.count_documents({}) == 1
        assert await db.store_delivery_collections.count_documents({}) == 1
        provider.assert_awaited_once()
        assert await db.general_ledger.count_documents({}) == 0
