"""Only an explicit no-attempt owner review can refute a false status witness."""
from copy import deepcopy
from datetime import datetime, timedelta
import pytest

from operational_balance_engine import reconcile
from operational_balance_sources import collect_sources
from operational_balance_store import STATES, digest, read
from test_operational_balance_driver_adoption_integration import seed
from test_operational_balance_delivery_confirmation_integration import client_for
from test_operational_balance_integration import run
from test_operational_courier_dispatch import LATER

BASE = '/api/operational-balances/cancelled-delivery-reviews'
AUTHORITY = 'owner_cancelled_non_delivery:'
REGISTER = 'salla_delivered_order:'


def request():
    return {'order_number': '10', 'reason': 'Owner verified false completion; no delivery attempt',
        'expected_session_scope': digest(['owner', 'owner']), 'visible': True}


async def cancelled(db, status='canceled'):
    state = await seed(db)
    await db.unified_orders.update_one({'user_id': 'owner'}, {'$set': {
        'raw_by_source.salla_direct.status': status,
        'raw_by_source.salla_direct.updated_at': LATER,
        'salla_shipping_current.status': 'canceled'}})
    return state


@pytest.mark.parametrize('status', ['canceled', 'cancelled', 'ملغي',
    {'customized': {'slug': 'canceled', 'name_ar': 'ملغي'}}])
def test_owner_preview_and_confirmation_preserve_provider_history_and_zero_money(status):
    async def scenario(db):
        before = await cancelled(db, status)
        archive = {'_id': 'unchanged-closed-month', 'owner_id': 'owner',
            'model': {'status': 'closed', 'month': '2026-10', 'delivery_count': 0}}
        await db.operational_driver_monthly_archives_v1.insert_one(deepcopy(archive))
        originals = await db.unified_orders.find({}, {'_id': 0}).to_list(None)
        previous_register = deepcopy(before['engine']['delivery_register'][REGISTER + '100'])
        assert previous_register['party_type'] == 'store_driver' and not previous_register.get('party_id')
        async with client_for(db) as client:
            response = await client.post(BASE + '/preview', json=request())
            assert response.status_code == 200, response.text
            preview = response.json()
            assert preview['can_confirm'] and preview['financial_effect'] == 'none'
            assert await read(db, 'owner') == before
            consent = {**request(), 'expected_preview_hash': preview['preview_hash'],
                'request_id': 'owner-no-attempt-once', 'no_attempt_fee_cash_or_remittance': True}
            saved = await client.post(BASE + '/confirm', json=consent)
            assert saved.status_code == 200, saved.text
            assert (await client.post(BASE + '/confirm', json=consent)).json() == saved.json()
        approved = await read(db, 'owner')
        proof = approved['engine']['facts'][AUTHORITY + '100']
        assert proof['previous_register'] == previous_register
        for key in ('delivery_attempt_started', 'delivery_completed', 'fee_due',
                    'customer_cash_received', 'institutional_remittance_received'):
            assert proof[key] is False
        assert approved['movements'] == before['movements']
        assert approved['openings'] == before['openings']
        assert approved['engine']['obligations'] == before['engine']['obligations']
        assert approved['engine']['delivery_register'] == before['engine']['delivery_register']
        as_of = (datetime.fromisoformat(proof['confirmed_at']) + timedelta(seconds=1)).isoformat()
        sources = await collect_sources(db, 'owner', approved['started_at'], as_of,
            operational_state=approved)
        result = reconcile(approved, sources, as_of)
        assert REGISTER + '100' not in result['engine']['delivery_register']
        assert result['engine']['facts'][AUTHORITY + '100'] == proof
        assert not any(i.get('order_id') == '100' and i.get('component') == 'shipping_fee'
            for i in sources['issues']), sources['issues']
        assert result['movements'] == before['movements']
        assert result['engine']['obligations'] == before['engine']['obligations']
        again = reconcile(result, await collect_sources(db, 'owner', result['started_at'],
            as_of, operational_state=result), as_of)
        assert again['engine']['delivery_register'] == result['engine']['delivery_register']
        assert await db.unified_orders.find({}, {'_id': 0}).to_list(None) == originals
        assert await db.store_delivery_assignments.count_documents({}) == 0
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.operational_driver_monthly_archives_v1.find_one({'_id': archive['_id']}) == archive
    run(scenario)


@pytest.mark.parametrize('change', ['native', 'money', 'source', 'missing', 'tampered'])
def test_reconciliation_rechecks_original_evidence_after_authority_save(change):
    async def scenario(db):
        await cancelled(db)
        async with client_for(db) as client:
            proposal = (await client.post(BASE + '/preview', json=request())).json()
            saved = await client.post(BASE + '/confirm', json={**request(),
                'expected_preview_hash': proposal['preview_hash'], 'request_id': 'save-before-source-change',
                'no_attempt_fee_cash_or_remittance': True})
            assert saved.status_code == 200, saved.text
        state = await read(db, 'owner')
        proof = state['engine']['facts'][AUTHORITY + '100']
        as_of = (datetime.fromisoformat(proof['confirmed_at']) + timedelta(seconds=1)).isoformat()
        if change == 'native':
            await db.store_delivery_receipts.insert_one({'user_id': 'owner', 'order_number': '10'})
        elif change == 'money':
            state['engine']['facts']['cod:100'] = {'preserve': 'original financial claim'}
        elif change == 'source':
            await db.unified_orders.update_one({}, {'$set': {'raw_by_source.salla_direct.updated_at': as_of}})
        elif change == 'missing':
            await db.unified_orders.delete_many({})
        elif change == 'tampered':
            proof['delivery_attempt_started'] = True
        original = deepcopy(state)
        sources = await collect_sources(db, 'owner', state['started_at'], as_of, operational_state=state)
        assert not sources['cancelled_non_delivery_events']
        assert any(i['code'].startswith('non_delivery_review_') for i in sources['issues'])
        result = reconcile(state, sources, as_of)
        assert REGISTER + '100' in result['engine']['delivery_register']
        assert result['movements'] == original['movements']
        assert result['engine']['obligations'] == original['engine']['obligations']
        if change == 'money':
            assert result['engine']['facts']['cod:100'] == original['engine']['facts']['cod:100']
    run(scenario)


def test_applied_marker_without_its_authority_never_looks_like_a_valid_zero():
    from operational_cancelled_delivery_review import authorities, APPLIED
    with pytest.raises(ValueError, match='non_delivery_review_saved_conflict'):
        authorities({'engine': {'facts': {APPLIED + '100': {'authority_seal': 'a' * 64}}}})


def test_more_than_fifty_saved_reviews_keep_bounded_reads_and_report_missing_sources(monkeypatch):
    import operational_cancelled_delivery_review as review
    original_read = review.read_evidence
    batches = []

    async def observed_read(db, owner, targets):
        batches.append(deepcopy(targets))
        return await original_read(db, owner, targets)

    monkeypatch.setattr(review, 'read_evidence', observed_read)

    async def scenario(db):
        await cancelled(db)
        async with client_for(db) as client:
            proposal = (await client.post(BASE + '/preview', json=request())).json()
            saved = await client.post(BASE + '/confirm', json={**request(),
                'expected_preview_hash': proposal['preview_hash'], 'request_id': 'save-for-bounded-census',
                'no_attempt_fee_cash_or_remittance': True})
            assert saved.status_code == 200, saved.text
        state = await read(db, 'owner')
        original = state['engine']['facts'][AUTHORITY + '100']
        for i in range(50):
            oid, number = 'missing-source-' + str(i), str(900 + i)
            value = deepcopy(original)
            value.update(order_id=oid, order_number=number)
            value['previous_register'].update(order_id=oid, order_number=number)
            value['seal'] = digest({k: v for k, v in value.items() if k != 'seal'})
            state['engine']['facts'][AUTHORITY + oid] = value
        batches.clear()
        as_of = (datetime.fromisoformat(original['confirmed_at']) + timedelta(seconds=1)).isoformat()
        sources = await collect_sources(db, 'owner', state['started_at'], as_of, operational_state=state)
        assert sum(len(batch) for batch in batches) == 51 and max(map(len, batches)) <= 50
        assert len(sources['cancelled_non_delivery_events']) == 1
        assert sum(i['code'] == 'non_delivery_review_source_missing' for i in sources['issues']) == 50
    run(scenario)


def test_cancellation_alone_preserves_the_original_retained_delivery():
    async def scenario(db):
        before = await cancelled(db)
        sources = await collect_sources(db, 'owner', before['started_at'], LATER,
            operational_state=before)
        result = reconcile(before, sources, LATER)
        assert REGISTER + '100' in result['engine']['delivery_register']
        assert sources['cancelled_non_delivery_events'] == []
        assert any(i.get('code') == 'operational_delivery_driver_assignment_required'
            for i in sources['issues'])
    run(scenario)


@pytest.mark.parametrize('name', ['store_delivery_assignments', 'store_delivery_collections',
    'store_delivery_driver_earnings', 'store_delivery_payment_reviews',
    'store_delivery_driver_settlements', 'store_delivery_receipts', 'store_delivery_delivery_proofs',
    'store_delivery_customer_conversation_evidence', 'store_delivery_events',
    'mz2_shipping_accounting_events', 'mz2_shipping_native_events_v2'])
def test_any_original_selected_native_claim_prevents_zero_attempt_correction(name):
    async def scenario(db):
        before = await cancelled(db)
        row = {'user_id': 'owner', 'id': 'original-native-claim', 'order_id': '100', 'order_number': '10'}
        if name == 'mz2_shipping_accounting_events':
            row = {'user_id': 'owner', 'kind': 'courier_fee', 'facts': {'order_number': '10'}}
        await db[name].insert_one(row)
        async with client_for(db) as client:
            denied = await client.post(BASE + '/preview', json=request())
            assert denied.status_code == 409, denied.text
        assert await read(db, 'owner') == before
        assert await db[name].count_documents({}) == 1
    run(scenario)


@pytest.mark.parametrize('change', ['fact', 'obligation', 'movement', 'assigned_register',
    'not_cancelled', 'missing_date', 'ambiguous_id', 'stale_source', 'frozen'])
def test_existing_money_identity_or_state_contradictions_never_become_zero(change):
    async def scenario(db):
        await cancelled(db)
        if change == 'fact':
            await db[STATES].update_one({'_id': 'owner'}, {'$set': {'engine.facts.delivery_event:100': {'preserve': True}}})
        elif change == 'obligation':
            await db[STATES].update_one({'_id': 'owner'}, {'$set': {'engine.obligations.shipping:100':
                {'id': 'shipping:100', 'kind': 'shipping', 'confirmed': '20.00'}}})
        elif change == 'movement':
            await db[STATES].update_one({'_id': 'owner'}, {'$set': {'movements': [
                {'id': 'original-payment', 'party_type': 'store_driver', 'order_number': '10',
                 'kind': 'payment', 'direction': 'outgoing', 'allocations': []}]}})
        elif change == 'assigned_register':
            await db[STATES].update_one({'_id': 'owner'}, {'$set': {
                'engine.delivery_register.salla_delivered_order:100.party_id': 'original-driver'}})
        elif change == 'not_cancelled':
            await db.unified_orders.update_one({}, {'$set': {'raw_by_source.salla_direct.status': 'delivered'}})
        elif change == 'missing_date':
            await db.unified_orders.update_one({}, {'$unset': {'raw_by_source.salla_direct.created_at': '',
                'raw_by_source.salla_direct.date': '', 'raw_by_source.salla_direct.order_date': ''}})
        elif change == 'ambiguous_id':
            source = await db.unified_orders.find_one({}, {'_id': 0})
            source['order_number'] = '11'
            source['raw_by_source']['salla_direct']['reference_id'] = '11'
            await db.unified_orders.insert_one(source)
        elif change == 'stale_source':
            await db.unified_orders.update_one({}, {'$set': {'g47_salla_snapshot.requires_authoritative_refresh': True}})
        elif change == 'frozen':
            await db[STATES].update_one({'_id': 'owner'}, {'$set': {'status': 'frozen'}})
        before = await read(db, 'owner')
        async with client_for(db) as client:
            denied = await client.post(BASE + '/preview', json=request())
            assert denied.status_code in (409, 423), denied.text
        assert await read(db, 'owner') == before
    run(scenario)


@pytest.mark.parametrize('headers', [{'x-test-user': 'staff'}, {'x-test-user': 'viewer'},
    {'x-test-user': 'other'}, {'x-test-mobile': 'staff_principal'}])
def test_page_grants_or_subject_owner_do_not_delegate_correction(headers):
    async def scenario(db):
        before = await cancelled(db)
        async with client_for(db) as client:
            denied = await client.post(BASE + '/preview', json=request(), headers=headers)
            assert denied.status_code in (403, 409), denied.text
        assert await read(db, 'owner') == before
    run(scenario)


@pytest.mark.parametrize('change', ['source', 'native', 'money', 'role'])
def test_final_confirmation_rereads_source_and_money_before_saving(change):
    async def scenario(db):
        await cancelled(db)
        async with client_for(db) as client:
            response = await client.post(BASE + '/preview', json=request())
            assert response.status_code == 200, response.text
            if change == 'source':
                await db.unified_orders.update_one({}, {'$set': {'raw_by_source.salla_direct.updated_at':
                    '2026-12-01T00:00:00+00:00'}})
            elif change == 'native':
                await db.store_delivery_delivery_proofs.insert_one({'user_id': 'owner', 'order_number': '10'})
            elif change == 'money':
                await db[STATES].update_one({'_id': 'owner'}, {'$set': {'engine.facts.cod:100': {'amount': '300.00'}}})
            else:
                await db.users.update_one({'id': 'owner'}, {'$set': {'role': 'employee'}})
            before = await read(db, 'owner')
            denied = await client.post(BASE + '/confirm', json={**request(),
                'expected_preview_hash': response.json()['preview_hash'],
                'request_id': 'stale-zero-attempt', 'no_attempt_fee_cash_or_remittance': True})
            assert denied.status_code in (403, 409), denied.text
            assert await read(db, 'owner') == before
    run(scenario)
