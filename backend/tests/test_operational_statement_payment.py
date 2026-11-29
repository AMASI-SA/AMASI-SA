"""Statement presence proves the platform share, never bank cash or capture time."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_balance_engine import reconcile
from operational_balance_service import report
from operational_balance_store import initial
from operational_provider_statement_intake import normalize_statement
from operational_provider_statement_reconciliation import statement_document
from test_operational_balance_statement_intake import content, workbook, sale


START = '2026-11-01T00:00:00+00:00'
CREATED = '2026-11-02T22:30:00+00:00'
FILE_AT = '2026-11-10T12:00:00+00:00'
NOW = '2026-11-12T12:00:00+00:00'


def state():
    value = initial('owner')
    value.update(status='active', revision=1, started_at=START)
    return value


def statement(provider='salla', principal='100.00', fee='3.45', *, owner='owner'):
    principal, fee = Decimal(principal), Decimal(fee)
    if provider == 'salla':
        rows = [['1001', float(principal), 'مدى', float(fee), float(principal-fee), 0, float(principal-fee)]]
    else:
        rows = [sale(**{'Order Amount': float(principal), 'Sale/Refund Date': '2026-11-03',
            'Refundable Commission': float(fee), 'Non Refundable Commission': 0, 'Fixed Fee': 0,
            'Total Fee': float(fee), 'VAT Amount': 0, 'VAT Rate': 0,
            'Total Deduction': float(fee), 'Transferred amount': float(principal-fee)})]
    normalized = normalize_statement(content(workbook(provider, rows)))
    return statement_document(owner, owner, 'synthetic.xlsx', normalized, FILE_AT)


def sources(documents, *, total='100.00', wallet=None, created=CREATED):
    order = {'id': 'order-one', 'order_number': '1001', 'currency': 'SAR',
        'created_at': created, 'updated_at': NOW, 'items': [], 'items_complete': False,
        'statement_order_total': total,
        'payment': {'provider': 'salla', 'gross': total, 'order_page_balance': {
            'owner_id': 'owner', 'order_id': 'order-one', 'order_number': '1001',
            'provider': 'salla', 'currency': 'SAR', 'gross': total, 'paid': total,
            'remaining': '0.00', 'source': 'canonical_salla_order_page', 'source_updated_at': NOW}}}
    if wallet is not None:
        order['statement_wallet'] = {'amount': wallet, 'source': 'canonical_customer_wallet'}
    return {'orders': [order], 'provider_statements': documents, 'provider_fee_settings': {},
        'fee_policies': [], 'provider_fee_source_mode': 'versioned_policies', 'issues': []}


def provider_claims(value):
    return {row['party_id']: row for row in value['engine']['obligations'].values()
        if row['kind'] == 'provider' and not row.get('superseded')}


def calculate(original, inputs):
    value = reconcile(original, inputs, NOW)
    # The real refresh service stamps this after the pure engine succeeds.
    value['engine']['as_of'] = NOW
    return value


@pytest.mark.parametrize('shares,wallet,total', [
    ([('salla', '100.00', '3.45')], None, '100.00'),
    ([('salla', '60.00', '2.00'), ('tabby', '40.00', '4.00')], None, '100.00'),
    ([('salla', '60.00', '2.00')], '40.00', '100.00'),
    ([('salla', '50.00', '2.00'), ('tabby', '30.00', '3.00')], '20.00', '100.00'),
    ([('salla', '60.00', '2.00')], None, '100.00'),
])
def test_statement_proves_each_share_and_actual_fee_without_capture_timestamp(shares, wallet, total):
    original = state()
    documents = [statement(*share) for share in shares]
    inputs = sources(documents, total=total, wallet=wallet)
    before = deepcopy((original, inputs))
    result = calculate(original, inputs)
    claims = provider_claims(result)
    assert {p: row['confirmed'] for p, row in claims.items()} == {p: amount for p, amount, _ in shares}
    assert {row['business_date'] for row in claims.values()} == {'2026-11-03'}
    assert {row['recognition_basis'] for row in claims.values()} == {'statement_order_created_at'}
    assert not any('captured_at' in value for value in result['engine']['facts'].values())
    assert result['movements'] == original['movements'] and result['openings'] == original['openings']
    view = {row['provider']: row for row in report(result, provider_balances_net=True)['details']['provider_balances']['SAR']}
    for provider, principal, fee in shares:
        row = view[provider]
        assert Decimal(row['known_gross']) == Decimal(principal)
        assert Decimal(row['actual_statement_fees']) == Decimal(fee)
        assert Decimal(row['known_net']) == Decimal(principal) - Decimal(fee)
        assert row['pending_orders'] == 0
    replay = calculate(result, inputs)
    assert replay['engine']['facts'] == result['engine']['facts']
    assert provider_claims(replay) == claims
    assert (original, inputs) == before


@pytest.mark.parametrize('created', ['2026-10-31T00:00:00+00:00', START])
def test_later_statement_file_cannot_move_preopening_orders_into_active_principal(created):
    result = calculate(state(), sources([statement()], created=created))
    assert provider_claims(result) == {}


def test_foreign_owner_statement_never_proves_this_merchant_payment():
    result = calculate(state(), sources([statement(owner='other-owner')]))
    assert provider_claims(result) == {}


def test_overlapping_identical_statement_documents_do_not_duplicate_principal_or_fees():
    document = statement()
    result = calculate(state(), sources([document, deepcopy(document)]))
    assert [r['confirmed'] for r in provider_claims(result).values()] == ['100.00']
    row = next(row for row in report(result, provider_balances_net=True)['details']['provider_balances']['SAR'] if row['provider'] == 'salla')
    assert Decimal(row['actual_statement_fees']) == Decimal('3.45')


def test_frozen_proof_reuses_the_same_claim_when_later_batch_contains_only_native_capture():
    original_inputs = sources([statement()])
    first = calculate(state(), original_inputs)
    later = sources([])
    later['orders'][0]['payment'] = {'provider': 'salla', 'gross': '100.00',
        'captures': [{'id': 'native-capture', 'amount': '100.00', 'captured_at': '2026-11-03T12:00:00+00:00'}]}
    second = calculate(first, later)
    assert {key: row['confirmed'] for key, row in second['engine']['obligations'].items()
            if row['kind'] == 'provider'} == {'provider:order-one:salla': '100.00'}
    assert second['engine']['facts'] == first['engine']['facts']


def test_new_native_refund_is_not_lost_behind_statement_principal():
    first = calculate(state(), sources([statement()]))
    later = sources([statement()])
    later['orders'][0]['payment']['refunds'] = [
        {'id': 'native-refund', 'amount': '20.00', 'status': 'executed'}]
    second = calculate(first, later)
    assert provider_claims(second)['salla']['confirmed'] == '80.00'
    assert second['engine']['facts']['refund:salla:native-refund'] == {'order_id': 'order-one', 'amount': '20.00'}
    replay = calculate(second, later)
    assert provider_claims(replay)['salla']['confirmed'] == '80.00'


def test_native_capture_for_another_provider_cannot_be_silently_discarded():
    inputs = sources([statement('tabby', '60.00', '4.00')])
    inputs['orders'][0]['payment'] = {'provider': 'salla', 'gross': '100.00',
        'captures': [{'id': 'native-capture', 'amount': '100.00', 'captured_at': '2026-11-03T12:00:00+00:00'}]}
    result = calculate(state(), inputs)
    assert provider_claims(result) == {}
    assert any(row['code'] == 'provider_statement_native_tender_review' for row in result['engine']['issues'])


@pytest.mark.parametrize('shares,wallet', [
    ([('salla', '100.00', '3.45')], None),
    ([('salla', '60.00', '2.00'), ('tabby', '40.00', '4.00')], None),
    ([('salla', '60.00', '2.00')], '40.00'),
])
def test_opening_the_statement_review_after_calculation_shows_proved_rows(shares, wallet):
    from operational_provider_statement_reconciliation import build_review
    documents = [statement(*share) for share in shares]
    result = calculate(state(), sources(documents, wallet=wallet))
    for document in documents:
        review = build_review(result, document, 'owner')
        row = review['rows'][0]
        assert row['status'] == 'matched' and row['reason_code'] == 'statement_payment_proved'
        assert row['fee_evidence_applied'] is True
        assert row['can_confirm'] is False and row['allowed_actions'] == []


def test_saved_owner_statement_source_reaches_the_real_source_engine_and_report_chain():
    import asyncio
    from mongomock_motor import AsyncMongoMockClient
    from operational_balance_sources import collect_sources
    from operational_statement_payment_sources import COLLECTION
    from test_operational_balance_order_page_payment_flow import order_document

    async def scenario():
        db = AsyncMongoMockClient()['statement_source_test']
        document = statement()
        await db[COLLECTION].insert_many([document, statement(owner='other-owner')])
        native = order_document('mada', '100.00', None, created=CREATED, number='1001')
        native['raw_by_source']['salla_direct']['amounts'] = {'total': {'amount': '100.00', 'currency': 'SAR'}}
        await db.unified_orders.insert_one(native)
        original = state()
        inputs = await collect_sources(db, 'owner', START, NOW, operational_state=original)
        assert len(inputs['provider_statements']) == 1
        assert 'uploaded_by' not in inputs['provider_statements'][0]
        result = calculate(original, inputs)
        assert provider_claims(result)['salla']['confirmed'] == '100.00'
        row = next(row for row in report(result, provider_balances_net=True)['details']['provider_balances']['SAR']
                   if row['provider'] == 'salla')
        assert Decimal(row['actual_statement_fees']) == Decimal('3.45')
        assert await db[COLLECTION].count_documents({}) == 2
        assert await db.unified_orders.count_documents({}) == 1
    asyncio.run(scenario())
