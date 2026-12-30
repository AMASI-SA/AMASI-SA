"""Historical fee review must preserve independently recorded account cash."""
from copy import deepcopy

import pytest

from operational_balance_engine import reconcile
from operational_balance_sources import collect_sources
from operational_balance_store import STATES, read
from operational_historical_shipping_service import preview as historical_preview
from operational_historical_shipping_fee import review as historical_review
from operational_driver_adoption_service import _proposal
from operational_completed_shipping_admission import build_review_index
from test_operational_balance_driver_account_payments import payment
from test_operational_balance_driver_adoption_integration import BASE, body, seed
from test_operational_balance_delivery_confirmation_integration import client_for
from test_operational_balance_historical_shipping_fee import prepare
from test_operational_balance_integration import run
from test_operational_courier_dispatch import OBSERVED, LATER
from test_operational_balance_driver_delivery_adoption import fixture


@pytest.mark.parametrize('kind', ['missing_driver', 'existing_assignment'])
def test_public_owner_review_keeps_account_payment_and_admits_one_unpaid_gross_fee(monkeypatch, kind):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)

    async def scenario(db):
        state = await seed(db)
        state['movements'] = [payment(party_id='synthetic-driver', amount='15.00',
            bank_id='bank', occurred_at=OBSERVED)]
        await db[STATES].replace_one({'_id': state['_id']}, state)
        if kind == 'existing_assignment':
            await db.store_delivery_assignments.insert_one({
                'user_id': 'owner', 'id': 'original-assignment', 'order_id': '100',
                'order_number': '10', 'driver_id': 'synthetic-driver',
                'active': True, 'status': 'out_for_delivery',
                'assigned_at': '2026-11-22T09:00:00+00:00',
                'delivery_fee_snapshot': 20, 'currency': 'SAR'})
        before = await read(db, 'owner')
        native_before = {name: await db[name].find({}, {'_id': 0}).to_list(None)
            for name in ('unified_orders', 'store_delivery_assignments',
                         'store_delivery_driver_earnings', 'store_delivery_collections')}
        request = {**body(), 'adoption_kind': kind}
        async with client_for(db) as client:
            response = await client.post(BASE + '/preview', json=request)
            assert response.status_code == 200, response.text
            proposal = response.json()
            assert proposal['can_confirm'], proposal['issues']
            assert proposal['fee_total'] == '20.00'
            assert proposal['cash_effect'] == proposal['cashbox_effect'] == '0.00'
            assert proposal['payouts'] == [{
                'id': 'synthetic-account-payment', 'amount': '15.00', 'currency': 'SAR',
                'kind': 'payment', 'allocations': [], 'settlement_scope': 'account'}]
            assert await read(db, 'owner') == before
            consent = {**request, 'expected_preview_hash': proposal['preview_hash'],
                'request_id': 'account-review-once',
                'evidence_ref': 'owner verified gross fee unpaid and independent account cash',
                'confirm_delivery_fee_and_previous_payments': True}
            saved = await client.post(BASE + '/confirm', json=consent)
            assert saved.status_code == 200, saved.text
            assert (await client.post(BASE + '/confirm', json=consent)).json() == saved.json()
        approved = await read(db, 'owner')
        assert approved['movements'] == before['movements']
        assert approved['openings'] == before['openings']
        assert approved['engine']['obligations'] == before['engine']['obligations']
        sources = await collect_sources(db, 'owner', approved['started_at'], LATER,
            operational_state=approved)
        result = reconcile(approved, sources, LATER)
        charge = result['engine']['obligations']['shipping:100:base_shipping']
        assert (charge['confirmed'], charge['party_id']) == ('20.00', 'synthetic-driver')
        assert result['movements'] == before['movements']
        assert result['openings'] == before['openings']
        again = reconcile(result, await collect_sources(db, 'owner', result['started_at'],
            LATER, operational_state=result), LATER)
        assert again['engine']['obligations'] == result['engine']['obligations']
        for name, rows in native_before.items():
            assert await db[name].find({}, {'_id': 0}).to_list(None) == rows
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize('patch', [
    {'settlement_scope': None}, {'settlement_scope': 'payable'},
    {'order_id': '100'}, {'order_number': '10'}, {'shipment_id': 'shipment'},
    {'waybill': 'waybill'}, {'obligation_id': 'shipping:100:base_shipping'},
    {'ledger_txn_group_id': 'posted'}, {'accounting_operation_id': 'posted'},
    {'kind': 'refund'}, {'amount': '0.00'}, {'amount': True},
    {'amount': '-1.00'}, {'amount': 'NaN'}, {'amount': '1.001'},
    {'actual_fee_amount': '1.00'}, {'allocations': None},
    {'allocations': [{'obligation_id': 'unknown', 'amount': '15.00'}]},
])
def test_ambiguous_or_claim_linked_cash_still_blocks_both_fee_review_paths(patch):
    state, _, source, driver = fixture()
    state['movements'] = [payment(party_id=driver['id'], **{'amount': '15.00', **patch})]
    before = deepcopy(state)
    if patch.get('allocations', []) is None:
        # A malformed saved allocation root is rejected, never normalized to
        # legitimate independent account cash.
        with pytest.raises(TypeError):
            _proposal(state, [source], [driver], [], [], [], body(), 'owner', 'owner', OBSERVED)
    else:
        result, _ = _proposal(state, [source], [driver], [], [], [], body(), 'owner', 'owner', OBSERVED)
        assert not result['can_confirm']
        assert result['issues'][0]['code'] == 'driver_adoption_prior_payout_review_required'
    candidate = {'order_id': '100', 'party_id': driver['id'], 'party_type': 'store_driver',
        'currency': 'SAR', 'obligation_id': 'shipping:100:base_shipping',
        'delivery_hash': 'unchanged-source', 'delivered_at': OBSERVED}
    if patch.get('allocations', []) is None:
        with pytest.raises(TypeError):
            historical_review(state, candidate)
    else:
        assert historical_review(state, candidate)[2]
    assert state == before


def test_valid_legacy_allocated_payout_keeps_its_exact_review_context_and_hash():
    from operational_balance_store import digest

    state, _, _, driver = fixture()
    movement = payment(party_id=driver['id'], allocations=[{'obligation_id': 'opening', 'amount': '3.00'}])
    state['movements'] = [movement]
    state['openings']['opening'] = {'id': 'opening', 'name': 'prior opening',
        'party_type': 'store_driver', 'party_id': driver['id'], 'currency': 'SAR',
        'amount': '30.00', 'direction': 'for_party'}
    openings, payouts, fingerprint, invalid = build_review_index(state).party_view(movement)
    expected = [{key: movement.get(key) for key in ('id', 'amount', 'currency', 'kind', 'allocations')}]
    assert payouts == expected and not invalid
    assert fingerprint == digest([openings, expected])


@pytest.mark.parametrize('patch', [{'amount': '16.00'}, {'settlement_scope': None},
    {'order_number': '10'}, {'actual_fee_amount': '1.00'}])
def test_owner_consent_cannot_be_reused_after_account_cash_changes(monkeypatch, patch):
    import operational_driver_adoption_service as service
    monkeypatch.setattr(service, 'now', lambda: OBSERVED)

    async def scenario(db):
        state = await seed(db)
        state['movements'] = [payment(party_id='synthetic-driver', bank_id='bank')]
        await db[STATES].replace_one({'_id': state['_id']}, state)
        async with client_for(db) as client:
            response = await client.post(BASE + '/preview', json=body())
            assert response.status_code == 200 and response.json()['can_confirm'], response.text
            # Even without a revision increment, a changed original cash basis
            # cannot pass the independently recomputed confirmation hash.
            await db[STATES].update_one({'_id': state['_id']},
                {'$set': {'movements.0.' + key: value for key, value in patch.items()}})
            before = await read(db, 'owner')
            denied = await client.post(BASE + '/confirm', json={**body(),
                'expected_preview_hash': response.json()['preview_hash'],
                'request_id': 'stale-account-review', 'evidence_ref': 'previous cash basis',
                'confirm_delivery_fee_and_previous_payments': True})
            assert denied.status_code == 409, denied.text
            assert await read(db, 'owner') == before
    run(scenario)


def test_public_historical_fee_preview_distinguishes_account_cash_from_a_paid_delivery():
    from test_operational_balance_delivery_cutover import NOW

    async def scenario(db):
        state = await prepare(db, 'store_driver')
        state['movements'] = [payment(bank_id='bank')]
        await db[STATES].replace_one({'_id': state['_id']}, state)
        before = await read(db, 'owner')
        proposal = await historical_preview(db, 'owner', 'owner', '10', clock=NOW)
        assert proposal['can_approve'], proposal['issues']
        assert proposal['candidate']['amount'] == '10.00'
        assert proposal['payouts'][0]['settlement_scope'] == 'account'
        assert proposal['payouts'][0]['allocations'] == []
        assert await read(db, 'owner') == before
    run(scenario)
