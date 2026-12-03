from copy import deepcopy
import asyncio

import pytest
from fastapi import HTTPException

from operational_balance_service import report
from operational_salla_statement_posting import apply_statement_batch
from tests.test_operational_statement_payment import NOW, START, calculate, provider_claims, sources, state, statement


def older_snapshot():
    previous = calculate(state(), {'orders': [], 'issues': [], 'provider_fee_settings': {},
        'fee_policies': [], 'provider_fee_source_mode': 'versioned_policies'})
    previous['engine']['as_of'] = '2026-11-09T12:00:00+00:00'
    return previous


def apply(value, document, *, documents=None, order=None, prior=()):
    order = order or sources([document])['orders'][0]
    return apply_statement_batch(value, document, documents or [document],
        {order['order_number']: order}, set(prior), as_of=NOW)[order['order_number']]


def test_approved_statement_posts_principal_and_fee_without_refreshing_or_creating_bank_cash():
    original = older_snapshot()
    document = statement()
    value = deepcopy(original)
    assert apply(value, document) == {'status': 'posted', 'amount': '100.00', 'currency': 'SAR'}
    assert provider_claims(value) == provider_claims(calculate(state(), sources([document])))
    provider = next(row for row in report(value, provider_balances_net=True)['details']['provider_balances']['SAR']
                    if row['provider'] == 'salla')
    assert provider['known_gross'] == '100.00'
    assert provider['actual_statement_fees'] == '3.45'
    assert provider['known_net'] == '96.55'
    assert value['engine']['as_of'] == original['engine']['as_of']
    assert value['openings'] == original['openings'] and value['movements'] == original['movements']
    first = deepcopy(value)
    assert apply(value, document) == {'status': 'already_recorded', 'amount': '100.00'}
    assert value == first
    assert provider_claims(calculate(value, sources([document]))) == provider_claims(value)


def test_report_does_not_price_a_retained_historical_page_twice_after_statement_posting():
    value = older_snapshot()
    document = statement()
    assert apply(value, document)['status'] == 'posted'
    proof, = [row for key, row in value['engine']['facts'].items()
              if key.startswith('provider_statement_payment:')]
    oid = proof['order_id']
    value['engine']['issues'].append({
        'code': 'provider_historical_capture_review_required', 'source_id': 'provider:' + oid,
        'provider': 'salla', 'scope': 'provider_payment',
        'order_page_balance_review': {'order_id': oid, 'provider': 'salla', 'currency': 'SAR',
                                      'paid': proof['amount'], 'order_number': proof['order_number']},
    })
    before = deepcopy(value)

    def summarize():
        return next(row for row in report(value, provider_balances_net=True)['details']['provider_balances']['SAR']
                    if row['provider'] == 'salla')

    provider = summarize()
    assert provider['known_gross'] == '100.00'
    assert provider['actual_statement_fees'] == '3.45'
    assert provider['known_net'] == '96.55'
    assert {r['code'] for r in provider['pending_reasons']} == {'provider_historical_capture_review_required'}
    assert value == before

    value['engine']['issues'][-1]['order_page_balance_review']['paid'] = '120.00'
    assert 'provider_fee_estimate_unavailable' in {r['code'] for r in summarize()['pending_reasons']}


def test_overlap_wrong_period_existing_transaction_and_unapproved_file_require_review():
    saved = older_snapshot()
    document = statement()
    conflicting = statement(principal='90.00', reference='9999')
    unapproved = {**document, 'uploaded_by': 'staff'}
    for result in (
        apply(saved, document, documents=[document, conflicting]),
        apply(saved, document, order=sources([document], created=START)['orders'][0]),
        apply(saved, document, prior=['1001']),
        apply(saved, unapproved),
    ):
        assert result['status'] == 'review'
        assert provider_claims(saved) == {}
    assert saved == older_snapshot()


def test_partial_statement_with_no_proven_remaining_tender_is_not_full_payment():
    saved = older_snapshot()
    document = statement(principal='60.00')
    assert apply(saved, document)['status'] == 'review'
    assert apply(saved, document, order=sources([document], wallet='40.00')['orders'][0]) == {
        'status': 'posted', 'amount': '60.00', 'currency': 'SAR'}
    assert provider_claims(saved)['salla']['confirmed'] == '60.00'


def test_real_mongo_posts_once_with_concurrent_batches_and_rolls_back_failure(monkeypatch):
    from tests.test_operational_balance_integration import run

    run(lambda db: posting_scenario(db, monkeypatch))


@pytest.mark.asyncio
async def test_posting_read_and_cas_contract_on_synthetic_storage(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient

    db = AsyncMongoMockClient()['salla_statement_posting']
    await db.users.insert_one({'id': 'owner', 'role': 'owner', 'is_active': True})
    await posting_scenario(db, monkeypatch)


async def posting_scenario(db, monkeypatch):
    from operational_balance_store import STATES, digest, read
    from operational_provider_statement_reconciliation import STATEMENTS
    from operational_salla_statement_posting import post_approved_salla_statement
    from tests.test_operational_balance_order_page_payment_flow import order_document

    document = statement()
    await db[STATES].insert_one(older_snapshot())
    await db[STATEMENTS].insert_one(document)
    await db.unified_orders.insert_one(order_document('mada', '100.00', None,
        number='1001', created=sources([document])['orders'][0]['created_at']))
    request = {'request_id': 'statement-post-1', 'expected_session_scope': digest(['owner', 'owner']),
               'expected_started_at': START, 'expected_document_hash': document['content_hash'], 'offset': 0}

    async def post(payload):
        return await post_approved_salla_statement(db, 'owner', 'owner', document['id'], payload, clock=NOW)

    before = await read(db, 'owner')
    with monkeypatch.context() as patch:
        patch.setattr('operational_provider_statement_fees.statement_event_issues',
                      lambda *_: ['provider_statement_fee_conflict'])
        with pytest.raises(HTTPException) as rejected:
            await post(request)
    assert rejected.value.detail['code'] == 'provider_statement_fee_coverage_incomplete'
    assert await read(db, 'owner') == before

    receipts = await asyncio.gather(post(request), post({**request, 'request_id': 'statement-post-2'}))
    assert sorted(row['status'] for receipt in receipts for row in receipt['rows']) == ['already_recorded', 'posted']
    replayed = await post(request)
    assert replayed['replayed'] is True
    after = await read(db, 'owner')
    assert provider_claims(after)['salla']['confirmed'] == '100.00'
    assert after['engine']['statement_payment_fee_event_count'] == 1
    assert after['engine']['as_of'] == before['engine']['as_of']
    assert after['movements'] == before['movements'] and after['openings'] == before['openings']
    assert [row['action'] for row in after['audit']] == ['salla_statement_capture_posted']
