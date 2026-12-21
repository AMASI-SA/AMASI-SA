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


async def cash_payload(client):
    proof = await upload(client, 'delivery-proof', 'proof_reference')
    return {'barcode': '101', 'target_status': 'delivered', 'payment_method': 'cash',
        'delivery_proof_reference': proof, 'physical_cash_amount': '70.00', 'physical_cash_confirmed': True}


@pytest.mark.asyncio
async def test_cash_provider_success_then_storage_failure_recovers_original_capture_without_reposting(monkeypatch):
    async with fixture(monkeypatch) as (db, client, provider):
        payload = await cash_payload(client)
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
        # The confirmed provider result was durably saved before the injected
        # final transaction failure; a second provider operation is unnecessary.
        readback.assert_not_awaited()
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


@pytest.mark.asyncio
async def test_cash_unknown_provider_response_is_resumed_by_read_only_confirmation(monkeypatch):
    async with fixture(monkeypatch) as (db, client, provider):
        payload = await cash_payload(client)
        provider.side_effect = TimeoutError('synthetic response lost after provider accepted')
        readback = AsyncMock(return_value={'slug': 'delivered', 'verified_slug': 'delivered'})
        monkeypatch.setattr(delivery, '_read_salla_delivered_status', readback)
        first = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert first.status_code == 503, first.text
        saved = (await db.store_delivery_assignments.find_one({}))['noncash_delivery_attempt']
        assert saved['state'] == 'uncertain' and saved['collection']['amount'] == 70
        assert await db.store_delivery_collections.count_documents({}) == 0
        await db.unified_orders.update_one({}, {'$set': {'remaining_amount': 0, 'paid_amount': 70}})
        recovered = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert recovered.status_code == 200, recovered.text
        provider.assert_awaited_once()
        readback.assert_awaited_once()
        assert await db.store_delivery_collections.count_documents({}) == 1
        assert await db.store_delivery_driver_earnings.count_documents({}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    {'physical_cash_amount': '69.00'}, {'delivery_proof_reference': 'changed'},
    {'conversation_evidence_reference': 'changed'}, {'payment_method': 'bank_transfer'},
])
async def test_cash_pending_attempt_cannot_change_original_request(monkeypatch, change):
    async with fixture(monkeypatch) as (db, client, provider):
        payload = await cash_payload(client)
        provider.side_effect = TimeoutError('synthetic unknown result')
        first = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert first.status_code == 503, first.text
        before = await db.store_delivery_assignments.find_one({})
        refused = await client.post('/store-delivery/app/deliveries/status', json={**payload, **change})
        assert refused.status_code in {409, 422}, refused.text
        assert await db.store_delivery_assignments.find_one({}) == before
        provider.assert_awaited_once()
        assert await db.store_delivery_collections.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('assigned', [False, True])
async def test_cash_complete_replay_is_atomic_and_bound_to_original_conversation(monkeypatch, assigned):
    async with fixture(monkeypatch) as (db, client, provider):
        payload = await cash_payload(client)
        if assigned:
            await db.store_delivery_assignments.update_one({}, {'$set': {'status': 'assigned'}})
        conversation = await upload(client, 'customer-conversation', 'evidence_reference')
        payload['conversation_evidence_reference'] = conversation
        result = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert result.status_code == 200, result.text
        assignment = await db.store_delivery_assignments.find_one({})
        assert assignment['status'] == 'delivered' and 'noncash_delivery_attempt' not in assignment
        assert 'cash_delivery_request_fingerprint' not in result.json()
        assert (await db.store_delivery_customer_conversation_evidence.find_one({}))['status'] == 'bound'
        before = await db.store_delivery_events.count_documents({})
        replay = await client.post('/store-delivery/app/deliveries/status', json=payload)
        assert replay.status_code == 200, replay.text
        refused = await client.post('/store-delivery/app/deliveries/status', json={**payload,
            'conversation_evidence_reference': None})
        assert refused.status_code == 409, refused.text
        assert await db.store_delivery_events.count_documents({}) == before
        assert await db.store_delivery_driver_earnings.count_documents({}) == 1
        # A pickup response that already proves delivered must never be regressed.
        provider.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('assigned', [False, True])
async def test_cash_restart_returns_only_the_original_driver_bound_request_without_writes(monkeypatch, assigned):
    from .test_store_delivery_noncash_atomic import capture_snapshot
    async with fixture(monkeypatch) as (db, client, provider):
        if assigned:
            await db.store_delivery_assignments.update_one({}, {'$set': {'status': 'assigned'}})
        original = await cash_payload(client)
        original['physical_cash_amount'] = '65.00'
        provider.side_effect = TimeoutError('synthetic unknown provider response')
        assert (await client.post('/store-delivery/app/deliveries/status', json=original)).status_code == 503
        await db.unified_orders.update_one({}, {'$set': {'order_status_slug': 'delivered', 'remaining_amount': 0, 'paid_amount': 70}})
        before = await capture_snapshot(db)
        journal = (await db.store_delivery_assignments.find_one({}))['noncash_delivery_attempt']
        for path in ('/store-delivery/app/deliveries', '/store-delivery/app/deliveries/home', '/store-delivery/app/deliveries/search/101'):
            response = await client.get(path)
            assert response.status_code == 200, response.text
            item = response.json()['item'] if 'item' in response.json() else response.json()['items'][0]
            pending = item['pending_delivery_completion']
            assert pending['version'] == 2 and pending['collection_amount'] == '70.00'
            assert pending['payload']['physical_cash_amount'] == '65.00'
            assert pending['payload']['physical_cash_confirmed'] is True
            assert pending['payload']['delivery_proof_reference'] == original['delivery_proof_reference']
            assert 'noncash_delivery_attempt' not in item
            assert journal['token'] not in response.text and journal['fingerprint'] not in response.text
        assert await capture_snapshot(db) == before
        readback = AsyncMock(return_value={'slug': 'delivered', 'verified_slug': 'delivered'})
        monkeypatch.setattr(delivery, '_read_salla_delivered_status', readback)
        result = await client.post('/store-delivery/app/deliveries/status', json=pending['payload'])
        assert result.status_code == 200, result.text
        row = await db.store_delivery_collections.find_one({})
        assert row['amount'] == 70 and row['physical_cash_evidence']['physical_cash_amount'] == '65.00'
        provider.assert_awaited_once()
        readback.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('surface', ['collection', 'earning', 'ledger', 'assignment_money'])
async def test_cash_intent_cannot_write_money_or_commit_after_catching_capability_rejection(monkeypatch, surface):
    from operational_atomic import operational_owner
    from .test_store_delivery_noncash_atomic import capture_snapshot
    async with fixture(monkeypatch) as (db, client, provider):
        payload = await cash_payload(client)
        provider.side_effect = TimeoutError('synthetic unknown provider result')
        assert (await client.post('/store-delivery/app/deliveries/status', json=payload)).status_code == 503
        before = await capture_snapshot(db)
        async def forbidden(scoped):
            try:
                if surface == 'assignment_money':
                    await scoped.store_delivery_assignments.update_one({'user_id': 'merchant', 'id': 'assignment',
                        'driver_id': 'driver', 'active': True, 'status': 'out_for_delivery'}, {'$set': {'collection_amount': 0}})
                else:
                    name = {'collection': 'store_delivery_collections', 'earning': 'store_delivery_driver_earnings',
                        'ledger': 'accounting_general_ledger_v2'}[surface]
                    await scoped[name].insert_one({'user_id': 'merchant', 'amount': 999})
            except HTTPException as exc:
                assert exc.status_code == 409
            else:
                pytest.fail('Cash intent obtained a money-writing capability')
        with pytest.raises(HTTPException) as rejected:
            await operational_owner(db, 'merchant', forbidden, profile='driver_cash_attempt')
        assert rejected.value.status_code == 409
        assert await capture_snapshot(db) == before
