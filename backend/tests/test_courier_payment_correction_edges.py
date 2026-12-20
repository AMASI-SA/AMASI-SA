"""Independent edge verification at correction HTTP + real-Mongo boundaries."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from .test_courier_payment_corrections import correction_seed
from .test_operational_driver_review_mongo import run
from .test_store_delivery_noncash_review import NOW
from operational_balance_store import STATES, digest, read
from operational_balance_service import report
from operational_driver_review_store import EVENTS


@asynccontextmanager
async def client_for(db, assignment, *, actor='owner', raise_errors=True):
    from store_delivery_payment_review_routes import make_store_delivery_payment_review_router
    async def principal(): return {'id': actor, 'role': 'owner'}
    app = FastAPI()
    app.include_router(make_store_delivery_payment_review_router(db, principal))
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=raise_errors), base_url='http://synthetic') as client:
        yield client, '/store-delivery/payment-review/' + assignment


async def context(client, path):
    response = await client.get(path + '/correction-options')
    assert response.status_code == 200, response.text
    option = response.json()
    return option, {'request_id': str(uuid4()), 'expected_review_revision': option['expected_review_revision'],
        'expected_source_hash': option['expected_source_hash'], 'expected_financial_source': 'operational',
        'expected_session_scope': option['session_scope']}


async def save_choice(client, path, method='bank_transfer', location=None):
    option, payload = await context(client, path)
    destination = ('bank' if method == 'bank_transfer' else 'cash' if location == 'company'
                   else option['pos_accounts'][0]['id'] if method == 'card_terminal' else None)
    payload.update(payment_method=method, cash_location=location, destination_id=destination,
        cash_received_confirmed=location == 'company', reason='Synthetic independently verified correction')
    response = await client.post(path + '/correction', json=payload)
    assert response.status_code == 200, response.text
    return payload, response.json()


def set_clock(monkeypatch):
    import operational_driver_payment_correction as service
    monkeypatch.setattr(service, 'now', lambda: NOW)


@pytest.mark.parametrize('method,location', [('bank_transfer', None), ('cash', 'company'), ('card_terminal', None)])
def test_existing_company_cash_collection_cannot_be_posted_again_as_another_receipt(method, location, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        state = await read(db, 'owner')
        state['movements'].append({'id': 'already-received-cash', 'request_id': 'already-received-cash',
            'party_type': 'cash', 'party_id': 'cash', 'bank_kind': 'cash', 'bank_id': 'cash',
            'name': 'Synthetic cashbox', 'currency': 'SAR', 'amount': '200.00', 'kind': 'collection',
            'direction': 'incoming', 'allocations': [], 'actual_fee_amount': '0.00', 'actor_id': 'owner',
            'order_id': 'order-1', 'order_number': '1', 'occurred_at': NOW, 'business_date': '2026-10-07'})
        await db[STATES].replace_one({'_id': 'owner'}, state)
        assert report(state)['summary']['actual_liquidity'] == '1200.00'
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, method, location)
            _, finalize = await context(client, path)
            finalize['record_new_receipt'] = method == 'bank_transfer'
            before = await read(db, 'owner')
            outcome = await client.post(path + '/finalize', json=finalize)
            assert outcome.status_code == 409, ('A source-bound receipt is already company cash; '
                'finalization must require reconciliation rather than add another asset: ' + outcome.text)
            assert await read(db, 'owner') == before
    run(scenario)


async def grant_accountant(db):
    def resource(kind, identity):
        return {'kind': kind, 'id': identity, 'use': True, 'movements': 'all',
                'balance': True, 'report': False, 'print': False}
    policy = {'owner_id': 'owner', 'version': 1, 'enabled': True, 'operations': ['courier.review', 'courier.receive'],
        'resources': [resource('store_driver', 'driver'), resource('bank', 'bank'), resource('cash', 'cash')],
        'receipt_review_banks': ['bank']}
    await db.users.update_one({'id': 'accountant'}, {'$set': {'operational_balance_access': policy}})
    return policy


def test_revoked_cashbox_use_before_commit_aborts_receipt(monkeypatch):
    set_clock(monkeypatch)
    import operational_driver_payment_correction as service
    original = service.write_state
    async def scenario(db):
        assignment = await correction_seed(db)
        policy = await grant_accountant(db)
        async with client_for(db, assignment, actor='accountant') as (client, path):
            await save_choice(client, path, 'cash', 'company')
            _, finalize = await context(client, path)
            before = await read(db, 'owner')

            async def revoke_then_write(*args, **kwargs):
                revoked = deepcopy(policy)
                revoked['version'] = 2
                revoked['resources'][2]['use'] = False
                await db.users.update_one({'id': 'accountant'}, {'$set': {'operational_balance_access': revoked}})
                return await original(*args, **kwargs)
            monkeypatch.setattr(service, 'write_state', revoke_then_write)
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code in {403, 409, 422}, ('Destination use was revoked before commit: ' + response.text)
            assert await read(db, 'owner') == before
            assert (await db.store_delivery_payment_reviews.find_one({}))['status'] == 'pending'
    run(scenario)


@pytest.mark.parametrize('method,location,target', [('bank_transfer', None, 'bank'), ('cash', 'company', 'cash')])
def test_deactivated_destination_before_commit_cannot_receive_new_money(method, location, target, monkeypatch):
    set_clock(monkeypatch)
    import operational_driver_payment_correction as service
    original = service.write_state
    async def scenario(db):
        assignment = await correction_seed(db)
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, method, location)
            _, finalize = await context(client, path)
            finalize['record_new_receipt'] = method == 'bank_transfer'
            before = await read(db, 'owner')

            async def deactivate_then_write(*args, **kwargs):
                await db.mz2_financial_accounts.update_one({'user_id': 'owner', 'id': target}, {'$set': {'status': 'inactive'}})
                return await original(*args, **kwargs)
            monkeypatch.setattr(service, 'write_state', deactivate_then_write)
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code in {403, 409, 422}, 'Deactivated account received a new economic entry: ' + response.text
            assert await read(db, 'owner') == before
    run(scenario)


@pytest.mark.parametrize('change', ['source_amount', 'review_revision', 'session_scope', 'phase', 'receipt_bytes'])
def test_changed_context_refuses_finalization_without_economic_writes(change, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, 'cash', 'courier')
            _, finalize = await context(client, path)
            if change == 'source_amount':
                await db.unified_orders.update_one({}, {'$set': {'remaining_amount': 199}})
            elif change == 'review_revision':
                await db.store_delivery_payment_reviews.update_one({}, {'$inc': {'revision': 1}})
            elif change == 'session_scope':
                finalize['expected_session_scope'] = '0' * 64
            elif change == 'phase':
                await db.mz2_atomic_owners.update_one({'_id': 'owner'}, {'$set': {'ledger_backend_state': 'v2_active'}}, upsert=True)
            else:
                await db.store_delivery_receipts.update_one({}, {'$set': {'content': b'altered source image'}})
            before = await read(db, 'owner')
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code in {403, 409, 422}, response.text
            assert await read(db, 'owner') == before
            assert (await db.store_delivery_payment_reviews.find_one({}))['status'] == 'pending'
    run(scenario)


@pytest.mark.parametrize('stage', ['correction', 'finalize'])
def test_same_request_uuid_with_changed_payload_is_a_conflict(stage, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        async with client_for(db, assignment) as (client, path):
            saved, _ = await save_choice(client, path, 'bank_transfer')
            if stage == 'correction':
                payload = {**saved, 'reason': 'different explicit correction intent'}
            else:
                _, payload = await context(client, path)
                payload['record_new_receipt'] = True
                first = await client.post(path + '/finalize', json=payload)
                assert first.status_code == 200, first.text
                payload['note'] = 'different final approval intent'
            before = await read(db, 'owner')
            response = await client.post(path + '/' + stage, json=payload)
            assert response.status_code == 409, response.text
            assert await read(db, 'owner') == before
    run(scenario)


@pytest.mark.parametrize('same_uuid', [True, False])
def test_concurrent_finalization_has_only_one_economic_effect(same_uuid, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, 'cash', 'company')
            _, first = await context(client, path)
            second = deepcopy(first)
            if not same_uuid: second['request_id'] = str(uuid4())
            before = await read(db, 'owner')
            a, b = await asyncio.gather(client.post(path + '/finalize', json=first), client.post(path + '/finalize', json=second))
            if same_uuid:
                assert a.status_code == b.status_code == 200, (a.text, b.text)
                assert a.json() == b.json()
            else:
                assert sorted([a.status_code, b.status_code]) == [200, 409], (a.text, b.text)
            state = await read(db, 'owner')
            assert state['revision'] == before['revision'] + 1
            assert len(state['movements']) == len(before['movements']) + 1
            assert len(state['driver_payment_review_facts']) == 1
            assert report(state)['summary']['actual_liquidity'] == '1200.00'
            assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


async def financial_snapshot(db):
    names = [STATES, EVENTS, 'store_delivery_payment_reviews', 'store_delivery_collections',
        'store_delivery_assignments', 'store_delivery_receipts', 'unified_orders', 'mz2_daily_movements']
    return {name: await db[name].find({}).sort('_id', 1).to_list(None) for name in names}


def test_failure_after_state_and_bank_updates_rolls_back_every_economic_write(monkeypatch):
    set_clock(monkeypatch)
    import operational_driver_payment_correction as service
    original = service.record
    async def scenario(db):
        assignment = await correction_seed(db)
        async with client_for(db, assignment, raise_errors=False) as (client, path):
            await save_choice(client, path, 'bank_transfer')
            option, finalize = await context(client, path)
            assert option['bank_movements']
            finalize['bank_movement_id'] = option['bank_movements'][0]['id']
            before = await financial_snapshot(db)

            async def fail_final_record(*args, **kwargs):
                if args[4] == 'review': raise RuntimeError('synthetic failure after aggregate replace')
                return await original(*args, **kwargs)
            monkeypatch.setattr(service, 'record', fail_final_record)
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code == 500, response.text
            assert await financial_snapshot(db) == before
            status = await client.get(path + '/operation-status', params={'request_id': finalize['request_id']})
            assert status.status_code == 200 and status.json()['status'] == 'not_found'
    run(scenario)


@pytest.mark.parametrize('patch', [{'disabled': True}, {'is_active': False}, {'operational_balance_access': {}},
    {'denied_permissions': ['store_delivery.payments.review']}])
def test_revoked_actor_cannot_finalize_or_reconcile_saved_operation(patch, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        await grant_accountant(db)
        async with client_for(db, assignment, actor='accountant') as (client, path):
            saved, _ = await save_choice(client, path, 'cash', 'company')
            _, finalize = await context(client, path)
            await db.users.update_one({'id': 'accountant'}, {'$set': patch})
            before = await read(db, 'owner')
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code == 403, response.text
            status = await client.get(path + '/operation-status', params={'request_id': saved['request_id']})
            assert status.status_code == 403, status.text
            assert await read(db, 'owner') == before
    run(scenario)


@pytest.mark.parametrize('mode', ['imported', 'existing', 'receipt_hash'])
def test_bank_matching_credits_or_reuses_the_economic_receipt_once(mode, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        if mode != 'imported':
            state = await read(db, 'owner')
            state['movements'].append({'id': 'existing-bank-receipt', 'request_id': 'existing-bank-receipt',
                'party_type': 'bank', 'party_id': 'bank', 'bank_kind': 'bank', 'bank_id': 'bank',
                'name': 'Synthetic bank', 'currency': 'SAR', 'amount': '200.00', 'kind': 'collection',
                'direction': 'incoming', 'allocations': [], 'actual_fee_amount': '0.00', 'actor_id': 'owner',
                'order_id': 'order-1', 'order_number': '1', 'occurred_at': NOW, 'business_date': '2026-10-07',
                'reference': 'REAL-SYNTHETIC-VOUCHER'})
            if mode == 'receipt_hash':
                from hashlib import sha256
                existing = state['movements'][-1]
                existing.pop('order_id'); existing.pop('order_number')
                original_receipt = await db.store_delivery_receipts.find_one({})
                existing['receipt_hash'] = sha256(bytes(original_receipt['content'])).hexdigest()
            await db[STATES].replace_one({'_id': 'owner'}, state)
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, 'bank_transfer')
            option, finalize = await context(client, path)
            finalize['bank_movement_id' if mode == 'imported' else 'existing_movement_id'] = (
                option['bank_movements'][0]['id'] if mode == 'imported' else option['existing_movements'][0]['id'])
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code == 200, response.text
            assert (await client.post(path + '/finalize', json=finalize)).json() == response.json()
        state = await read(db, 'owner')
        assert len(state['movements']) == 1
        assert report(state)['summary']['actual_liquidity'] == '1200.00'
        if mode == 'imported':
            assert (await db.mz2_daily_movements.find_one({}))['status'] == 'operational_consumed'
        else:
            assert state['movements'][0]['id'] == 'existing-bank-receipt'
            assert (await db.mz2_daily_movements.find_one({}))['status'] == 'unclassified'
    run(scenario)


@pytest.mark.parametrize('method,location', [('bank_transfer', None), ('cash', 'courier'), ('cash', 'company'), ('card_terminal', None)])
def test_source_refresh_retains_original_correction_provenance_and_effect(method, location, monkeypatch):
    set_clock(monkeypatch)
    from operational_balance_sources import collect_sources
    from operational_balance_engine import reconcile
    from operational_driver_review_report import validated_review_facts
    async def scenario(db):
        assignment = await correction_seed(db)
        # Exercise an actual native financial source, not only an empty refresh.
        native = {'financial_source': 'store_delivery_operational', 'accounting_status': 'operational_only',
                  'financial_handoff_status': 'pending_mz2_driver_balance_link'}
        await db.store_delivery_assignments.update_one({'id': assignment}, {'$set': {
            **native, 'delivery_fee_snapshot': 20, 'collection_method': 'bank_transfer', 'collection_amount': '200.00'}})
        await db.store_delivery_collections.update_one({'assignment_id': assignment}, {'$set': native})
        await db.store_delivery_driver_earnings.insert_one({**native, 'id': 'original-native-earning', 'user_id': 'owner',
            'driver_id': 'driver', 'assignment_id': assignment, 'order_id': 'order-1', 'order_number': '1',
            'status': 'due', 'amount': '20.00', 'earned_at': '2026-10-06T10:00:00+00:00'})
        initial = await read(db, 'owner')
        initial['engine']['obligations'].pop('shipping:order-1')
        initial_sources = await collect_sources(db, 'owner', initial['started_at'], NOW, operational_state=initial)
        assert any(order.get('id') == 'order-1' for order in initial_sources['orders'])
        initial = reconcile(initial, initial_sources, NOW)
        assert initial['engine']['obligations']['shipping:order-1:base_shipping']['confirmed'] == '20.00'
        await db[STATES].replace_one({'_id': 'owner'}, initial)
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, method, location)
            _, finalize = await context(client, path)
            finalize['record_new_receipt'] = method == 'bank_transfer'
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code == 200, response.text
        state = await read(db, 'owner')
        before = deepcopy(state)
        sources = await collect_sources(db, 'owner', state['started_at'], NOW, operational_state=state)
        refreshed = reconcile(state, sources, NOW)
        assert refreshed['movements'] == before['movements']
        assert refreshed['driver_payment_review_facts'] == before['driver_payment_review_facts']
        assert refreshed['openings'] == before['openings']
        if method == 'cash':
            obligation_id = next(iter(before['driver_payment_review_facts'].values()))['obligation_id']
            assert refreshed['engine']['obligations'][obligation_id] == before['engine']['obligations'][obligation_id]
        from operational_driver_account_read import project_accounts
        old_account = project_accounts(before)['drivers']['driver']
        new_account = project_accounts(refreshed)['drivers']['driver']
        for key in ('net_due_from_driver', 'net_due_to_driver', 'cod_cash_custody', 'pending_noncash_responsibility'):
            assert new_account[key] == old_account[key], (key, old_account, new_account)
        approved, problems = validated_review_facts(refreshed)
        assert len(approved) == 1 and not problems, problems
        assert approved[0]['original_payment_method'] == 'bank_transfer'
        assert approved[0]['original_amount'] == '200.00'
        assert report(refreshed)['summary']['actual_liquidity'] == report(before)['summary']['actual_liquidity']
        for _ in range(2):
            again = reconcile(refreshed, sources, NOW)
            assert again['movements'] == refreshed['movements']
            assert again['driver_payment_review_facts'] == refreshed['driver_payment_review_facts']
            refreshed = again
    run(scenario)


@pytest.mark.parametrize('corruption', ['release_removed', 'cash_approval_tag_removed'])
def test_reconciliation_does_not_call_a_broken_cash_effect_completed(corruption, monkeypatch):
    set_clock(monkeypatch)
    async def scenario(db):
        assignment = await correction_seed(db)
        async with client_for(db, assignment) as (client, path):
            await save_choice(client, path, 'cash', 'courier')
            _, finalize = await context(client, path)
            response = await client.post(path + '/finalize', json=finalize)
            assert response.status_code == 200, response.text
            state = await read(db, 'owner')
            fact = next(iter(state['driver_payment_review_facts'].values()))
            if corruption == 'release_removed':
                state['engine']['obligations'].pop(fact['responsibility_id'])
                fact.pop('responsibility_id')
                fact.pop('responsibility_source_seal')
                fact['seal'] = digest({k: v for k, v in fact.items() if k != 'seal'})
            else:
                state['engine']['obligations'][fact['obligation_id']].pop('driver_review_event_id')
            await db[STATES].replace_one({'_id': 'owner'}, state)
            status = await client.get(path + '/operation-status', params={'request_id': finalize['request_id']})
            assert status.status_code == 409, 'Broken cash responsibility/effect linkage was called completed: ' + status.text
            assert status.json()['detail']['code'] == 'operational_driver_review_effect_conflict'
    run(scenario)


def test_same_bank_reference_reimport_across_namespaces_cannot_pay_another_order(monkeypatch):
    """Re-saved XLSX bytes and a different receipt never make a second transfer."""
    set_clock(monkeypatch)
    from io import BytesIO
    from openpyxl import load_workbook
    from .test_store_delivery_noncash_review import seed, START, DELIVERED
    from operational_driver_responsibility import register_pending
    from operational_driver_bank_store import MOVEMENTS
    import operational_driver_bank_statements as statements
    monkeypatch.setattr(statements, 'now', lambda: NOW)
    async def scenario(db):
        first_assignment = await correction_seed(db)
        original_bytes = bytes((await db.accounting_source_files.find_one({'file_id': 'file-1'}))['content'])
        async with client_for(db, first_assignment) as (client, path):
            await save_choice(client, path, 'bank_transfer')
            _, finalize = await context(client, path)
            finalize['bank_movement_id'] = 'bank-movement-1'
            first = await client.post(path + '/finalize', json=finalize)
            assert first.status_code == 200, first.text
        second_assignment, _ = await seed(db, 'bank_transfer', suffix='2', setup=False)
        await db.unified_orders.update_one({'order_number': '2'}, {'$set': {
            'remaining_amount': 200, 'currency': 'SAR',
            'raw_by_source.salla_direct.created_at': '2026-10-05T10:00:00+00:00',
            'raw_by_source.salla_direct.payment.paid_amount': '100.00'}})
        review = await db.store_delivery_payment_reviews.find_one({'assignment_id': second_assignment})
        collection = await db.store_delivery_collections.find_one({'assignment_id': second_assignment})
        state = await read(db, 'owner')
        register_pending(state, {'schema': 'operational_delivery_event_v1', 'assignment_id': second_assignment,
            'order_id': 'order-2', 'order_number': '2', 'party_id': 'driver', 'party_type': 'store_driver',
            'currency': 'SAR', 'delivered_at': DELIVERED, 'order_created_at': '2026-10-05T10:00:00+00:00'},
            review, collection, event_id='delivery-event-2', cutoff=START, as_of=NOW)
        state['revision'] += 1
        await db[STATES].replace_one({'_id': 'owner'}, state)
        original_receipt = await db.store_delivery_receipts.find_one({'assignment_id': first_assignment})
        second_receipt = await db.store_delivery_receipts.find_one({'assignment_id': second_assignment})
        assert original_receipt['sha256'] != second_receipt['sha256']
        workbook = load_workbook(BytesIO(original_bytes))
        workbook.properties.title = 'Same bank transfer in a re-saved XLSX container'
        output = BytesIO(); workbook.save(output); workbook.close()
        resaved = output.getvalue()
        assert resaved != original_bytes
        async with client_for(db, second_assignment) as (client, path):
            imported = await client.post('/store-delivery/payment-review/bank-statements/upload',
                data={'assignment_id': second_assignment, 'bank_account_id': 'bank', 'request_id': str(uuid4()),
                    'expected_started_at': START, 'expected_session_scope': digest(['owner', 'owner'])},
                files={'file': ('same-transfer-resaved.xlsx', resaved, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})
            assert imported.status_code == 200, imported.text
            duplicate_id = imported.json()['items'][0]['id']
            assert duplicate_id.startswith('operational-bank-movement:')
            duplicate = await db[MOVEMENTS].find_one({'id': duplicate_id})
            first_source = await db.mz2_daily_movements.find_one({'id': 'bank-movement-1'})
            assert duplicate['reference'] == first_source['reference'] == 'BANK-REF-1'
            assert duplicate['bank_account_id'] == first_source['bank_account_id'] == 'bank'
            await save_choice(client, path, 'bank_transfer')
            _, finalize = await context(client, path)
            finalize['bank_movement_id'] = duplicate_id
            before = await financial_snapshot(db)
            second = await client.post(path + '/finalize', json=finalize)
            assert second.status_code == 409, 'Reimported transfer credited a second order: ' + second.text
            assert await financial_snapshot(db) == before
            assert (await db[MOVEMENTS].find_one({'id': duplicate_id}))['status'] == 'unclassified'
        state = await read(db, 'owner')
        assert len(state['movements']) == 1
        assert report(state)['summary']['actual_liquidity'] == '1200.00'
        assert (await db.store_delivery_payment_reviews.find_one({'assignment_id': second_assignment}))['status'] == 'pending'
    run(scenario)
