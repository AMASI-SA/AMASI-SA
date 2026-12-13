"""Receipt approval must not delegate general use of the receiving bank."""
from copy import deepcopy

import pytest

from fastapi import HTTPException
from operational_balance_access import guard_access, load_access, normalized_policy
from test_operational_balance_workspace import BASE, grant, resource, run
from test_operational_balance_reviews import seed, STAFF


async def receipt_only(db, *, version=1, banks=None):
    await grant(db, operations=['courier.review', 'accounts.transfer', 'employee.payment'],
                resources=[resource('store_driver', 'driver', use=False, movements='all')], version=version)
    await db.users.update_one({'id': 'staff'}, {'$set': {
        'operational_balance_access.receipt_review_banks': ['bank'] if banks is None else banks}})


def test_owner_can_delegate_receipts_without_general_bank_access_and_old_editor_preserves_it():
    async def scenario(db, http):
        await seed(db)
        body = {'expected_version': 0, 'enabled': True, 'operations': ['courier.review'],
                'resources': [resource('store_driver', 'driver', use=False, movements='all')],
                'receipt_review_banks': ['bank']}
        path = '/api/operational-balances/access/users/staff'
        saved = await http.put(path, json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()['access']['receipt_review_banks'] == ['bank']
        policy = await load_access(db, {'id': 'staff'}, 'owner')
        assert not policy.can_reference('bank', 'bank')
        assert not policy.resource('bank', 'bank')['use']
        legacy_body = {key: value for key, value in body.items() if key != 'receipt_review_banks'}
        legacy_body['expected_version'] = 1
        legacy = await http.put(path, json=legacy_body)
        assert legacy.status_code == 200, legacy.text
        assert legacy.json()['access']['receipt_review_banks'] == ['bank']
        assert (await http.put(path, json={**body, 'expected_version': 2,
                                          'receipt_review_banks': ['foreign']})).status_code == 422
        assert (await http.put(path, json={**body, 'expected_version': 2,
                                          'receipt_review_banks': ['bank', 'bank']})).status_code == 422
        assert (await http.put(path, json={**body, 'expected_version': 2,
                                          'receipt_review_banks': []}, headers=STAFF)).status_code == 403
        revoked = await http.put(path, json={**body, 'expected_version': 2, 'receipt_review_banks': []})
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()['access']['receipt_review_banks'] == []
    run(scenario)


def test_receipt_only_queue_detail_and_exact_bank_candidates_do_not_open_ledger():
    async def scenario(db, http):
        await seed(db)
        await receipt_only(db)
        queue = await http.get(BASE + '/reviews', headers=STAFF)
        assert queue.status_code == 200, queue.text
        assert queue.json()['total'] == 7
        assert (await http.get(BASE + '/reviews/assignment-0', headers=STAFF)).status_code == 200
        await db.mz2_daily_movements.insert_many([
            {'user_id': 'owner', 'id': key, 'bank_account_id': bank, 'amount': amount,
             'currency': 'SAR', 'status': 'unclassified', 'source': 'bank_statement_import',
             'direction': 'in', 'movement_date': '2026-11-10'}
            for key, bank, amount in [('match', 'bank', '100.00'), ('other-amount', 'bank', '500.00'),
                                      ('other-bank', 'foreign', '100.00')]])
        candidates = await http.get(BASE + '/reviews/assignment-0/bank-movements', headers=STAFF)
        assert candidates.status_code == 200, candidates.text
        assert [row['id'] for row in candidates.json()['items']] == ['match']
        assert (await http.get(BASE + '/ledger/bank/bank', headers=STAFF)).status_code == 404
        with pytest.raises(HTTPException):
            async with guard_access(db, {'id': 'staff'}, 'owner', 'accounts.transfer', [('bank', 'bank')]):
                pytest.fail('receipt approval granted general bank transfers')
        assert (await http.get(BASE + '/reviews/hidden', headers=STAFF)).status_code == 404
        assert (await http.get(BASE + '/reviews/foreign', headers=STAFF)).status_code == 404
    run(scenario)


def test_receipt_options_enable_only_the_authorized_receiving_bank(monkeypatch):
    import operational_driver_payment_review as service
    import store_delivery_bank_identity as banks

    async def options(db, *, authorize_review, **kwargs):
        await authorize_review(db)
        return {'bank_account_id': 'bank', 'pos_receivables': []}

    async def bank_choices(*args, **kwargs):
        return {'items': [{'id': 'bank', 'name': 'Receiving bank'}, {'id': 'foreign', 'name': 'Other bank'}]}

    monkeypatch.setattr(service, 'options', options)
    monkeypatch.setattr(banks, 'collection_bank_accounts', bank_choices)

    async def scenario(db, http):
        await seed(db)
        await receipt_only(db)
        result = await http.get(BASE + '/reviews/assignment-0/options', headers=STAFF)
        assert result.status_code == 200, result.text
        assert result.json()['banks'] == [{'id': 'bank', 'name': 'Receiving bank'}]
        assert result.json()['can_select_bank_movement'] is True
    run(scenario)


def test_receipt_bank_picker_is_separate_from_general_payment_picker():
    from dataclasses import replace
    from operational_workspace_read_builders import _options, permission_fingerprint
    from operational_balance_store import STATES

    async def scenario(db, http):
        await seed(db)
        await receipt_only(db)
        policy = await load_access(db, {'id': 'staff'}, 'owner')
        assert permission_fingerprint(policy.actor, policy) != permission_fingerprint(
            policy.actor, replace(policy, receipt_review_banks=()))
        reviewed = await _options(db, 'owner', policy, {},
                                 {'kind': 'bank', 'operation': 'courier.review', 'role': 'source'})
        assert [row['id'] for row in reviewed['rows']] == ['bank']
        assert reviewed['rows'][0]['access']['use'] is False
        state = await db[STATES].find_one({'_id': 'owner'})
        general = await _options(db, 'owner', policy, state,
                                {'kind': 'bank', 'operation': 'accounts.transfer', 'role': 'source'})
        assert general['rows'] == []
    run(scenario)


@pytest.mark.parametrize('native_action', [True, False])
def test_native_employee_options_use_receipt_scope_and_keep_native_action_required(monkeypatch, native_action):
    from fastapi import FastAPI
    import httpx
    from backend.tests.test_store_delivery_noncash_review import seed as complete_review, NOW
    import operational_driver_payment_review as service
    from operational_balance_store import STATES
    from store_delivery_payment_review_routes import make_store_delivery_payment_review_router

    monkeypatch.setattr(service, 'now', lambda: NOW)

    async def scenario(db, http):
        await db[STATES].delete_many({})
        assignment, _ = await complete_review(db, 'bank_transfer')
        await receipt_only(db)
        before = await db[STATES].find_one({})
        principal = {'id': 'owner', 'role': 'owner', '_mobile_actor_id': 'staff',
                     '_mobile_owner_id': 'owner', '_mobile_app_permissions': ['app.page.couriers']}
        if native_action:
            principal['_mobile_app_permissions'].append('app.action.couriers.payment_review')
        app = FastAPI()
        app.include_router(make_store_delivery_payment_review_router(db, lambda: principal))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as mobile:
            result = await mobile.get('/store-delivery/payment-review/' + assignment + '/approval-options')
            assert result.status_code == (200 if native_action else 403), result.text
            if native_action:
                assert result.json()['can_approve'] is True
                assert [row['id'] for row in result.json()['bank_movements']] == ['bank-movement-1']
        assert await db[STATES].find_one({}) == before
    run(scenario)


def test_receipt_approval_is_bound_to_saved_bank_and_grant_revocation(monkeypatch):
    import operational_driver_payment_review as service
    calls = []

    async def writer(db, *, owner, actor, assignment_id, payload, authorize_review):
        await authorize_review(db)
        calls.append((actor, payload.destination_financial_id))
        return {'decision': payload.decision, 'financial_source': 'operational'}

    monkeypatch.setattr(service, 'review_payment', writer)

    async def scenario(db, http):
        await seed(db)
        await receipt_only(db)
        payload = {'decision': 'approved', 'destination_financial_id': 'bank',
                   'settlement_reference': 'matching-bank-fact', 'expected_financial_source': 'operational',
                   'expected_review_revision': 1, 'expected_session_scope': 'scope'}
        wrong = await http.post(BASE + '/reviews/assignment-0', json={**payload,
                                'destination_financial_id': 'foreign'}, headers=STAFF)
        assert wrong.status_code == 403 and not calls
        approved = await http.post(BASE + '/reviews/assignment-0', json=payload, headers=STAFF)
        assert approved.status_code == 200, approved.text
        assert calls == [('staff', 'bank')]
        await receipt_only(db, version=2, banks=[])
        assert (await http.get(BASE + '/reviews/assignment-0', headers=STAFF)).status_code == 404
        assert (await http.post(BASE + '/reviews/assignment-0', json=payload, headers=STAFF)).status_code == 404
        assert calls == [('staff', 'bank')]
    run(scenario)


@pytest.mark.parametrize('banks', ['bank', [True], ['bank', 'bank'], [''], [' bank']])
def test_invalid_stored_receipt_scope_fails_closed(banks):
    value = {'owner_id': 'owner', 'version': 1, 'enabled': True, 'operations': ['courier.review'],
             'resources': [], 'receipt_review_banks': deepcopy(banks)}
    assert normalized_policy(value, owner='owner')['enabled'] is False
