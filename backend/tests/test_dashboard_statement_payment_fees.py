"""Statement-principal fees remain usable without a native capture timestamp."""
from copy import deepcopy
from decimal import Decimal

import pytest
from mongomock_motor import AsyncMongoMockClient

from dashboard_operational_statement_fees import build_operational_statement_fee_index
from dashboard_payment_fees import dashboard_fee_breakdown, load_dashboard_fee_context
from legacy_dashboard_reader import dashboard as canonical_dashboard
from operational_balance_archive import compact_financial_snapshot
from operational_balance_store import STATES, digest
from operational_provider_statement_intake import normalize_statement
from operational_provider_statement_reconciliation import statement_document
from operational_provider_statement_fees import freeze_statement_fee_events
from operational_statement_payment import PREFIX, proof_hash
from tests.test_operational_balance_statement_intake import content, sale, workbook
from tests.test_operational_statement_payment import CREATED, FILE_AT, NOW, START, calculate, sources, state, statement
from tests.test_provider_fee_weekly_sources import ReadOnlyDB


def project(snapshot, *, owner='owner', accepted_as_of=NOW):
    return build_operational_statement_fee_index(owner, snapshot, ['1001'], accepted_as_of=accepted_as_of)


def refreeze_changed_proof(snapshot):
    proof = snapshot['engine']['facts'][PREFIX + 'order-one:salla']
    proof['proof_hash'] = proof_hash(proof)
    inputs = snapshot['engine']['provider_fee_inputs']
    event = next(event for event in inputs['statement_payment_events'].values() if event['provider'] == 'salla')
    event['source']['statement_payment_proof'] = proof['proof_hash']
    event['covered_event']['fingerprint'] = digest(proof)
    freeze_statement_fee_events(snapshot)


@pytest.mark.parametrize('shares,wallet,principal,fee', [
    ([('salla', '100.00', '3.45')], None, '100.00', '3.45'),
    ([('salla', '60.00', '2.00')], '40.00', '60.00', '2.00'),
    ([('salla', '60.00', '2.00'), ('tabby', '40.00', '4.00')], None, '100.00', '6.00'),
    ([('salla', '50.00', '2.00'), ('tabby', '30.00', '3.00')], '20.00', '80.00', '5.00'),
])
def test_statement_payment_projects_only_its_provider_fees_without_inventing_capture_time(shares, wallet, principal, fee):
    snapshot = calculate(state(), sources([statement(*share) for share in shares], wallet=wallet))
    before = deepcopy(snapshot)
    row = project(snapshot)['1001']
    assert row['available'] is True, row
    assert row['fee_total'] == fee and row['principal_amount'] == principal
    assert row['recognition_basis'] == 'statement_order_created_at'
    assert row['order_total'] == '100.00' and row['wallet_amount'] == (wallet or '0.00')
    assert {part['provider']: part['principal_amount'] for part in row['components']} == {
        provider: amount for provider, amount, _ in shares}
    assert {part['provider']: part['fee_total'] for part in row['components']} == {
        provider: amount for provider, _, amount in shares}
    assert row['source_event_count'] == len(shares)
    assert row['capture_references'] == []
    assert not any('captured_at' in fact for fact in snapshot['engine']['facts'].values())
    assert snapshot == before


def test_overlapping_statement_files_and_historical_canonical_acceptance_do_not_duplicate_fee():
    document = statement()
    snapshot = calculate(state(), sources([document, deepcopy(document)]))
    inputs = snapshot['engine']['provider_fee_inputs']
    proof_event = next(iter(inputs['statement_payment_events'].values()))
    # This is an older accepted capture fee, retained for audit after the
    # statement proof replaces that provider's fee coverage in the snapshot.
    historical = deepcopy(proof_event)
    historical['event_key'] = 'historical-capture-acceptance'
    historical['source'].pop('statement_payment_proof')
    snapshot['provider_statement_reconciliation'] = {'events': {historical['event_key']: historical}}
    freeze_statement_fee_events(snapshot)
    before = deepcopy(snapshot)
    row = project(snapshot)['1001']
    assert row['available'] is True, row
    assert row['fee_total'] == '3.45' and row['source_event_count'] == 1
    assert row['source_event_keys'] == [proof_event['event_key']]
    assert snapshot == before


@pytest.mark.parametrize('fault', ['proof_hash', 'proof_owner', 'event_fee', 'frozen_event', 'missing_authority',
                                  'missing_frozen', 'claim_amount', 'proof_currency', 'frozen_total', 'frozen_wallet'])
def test_corrupt_or_foreign_statement_proof_never_supplies_dashboard_actual_fee(fault):
    snapshot = calculate(state(), sources([statement()]))
    inputs = snapshot['engine']['provider_fee_inputs']
    event = next(iter(inputs['statement_payment_events'].values()))
    proof = snapshot['engine']['facts'][PREFIX + 'order-one:salla']
    if fault == 'proof_hash':
        proof['proof_hash'] = 'f' * 64
    elif fault == 'proof_owner':
        proof['owner_id'] = 'other-owner'
    elif fault == 'event_fee':
        event.update(fee_net='9.00', fee_vat='0.00', fee_total='9.00')
        inputs['statement_events'] = [deepcopy(event)]
    elif fault == 'frozen_event':
        inputs['statement_events'][0]['fee_total'] = '9.00'
    elif fault == 'missing_authority':
        inputs['statement_payment_events'] = {}
    elif fault == 'missing_frozen':
        inputs['statement_events'] = []
    elif fault == 'claim_amount':
        snapshot['engine']['obligations'][proof['obligation_id']]['confirmed'] = '99.00'
    elif fault == 'frozen_total':
        inputs['orders']['order-one']['payment']['statement_basis']['order_total'] = '200.00'
    elif fault == 'frozen_wallet':
        inputs['orders']['order-one']['payment']['statement_basis']['wallet_amount'] = '1.00'
    else:
        proof['currency'] = 'USD'
    before = deepcopy(snapshot)
    row = project(snapshot)['1001']
    assert row['available'] is False and 'fee_total' not in row
    assert snapshot == before


def test_statement_fee_knowledge_boundary_excludes_later_receipt():
    snapshot = calculate(state(), sources([statement()]))
    # Older saved fee proofs predate explicit principal-authorization metadata.
    for source in snapshot['engine']['facts'][PREFIX + 'order-one:salla']['sources']:
        source.pop('principal_authorized_by')
        source.pop('principal_authorized_at')
    refreeze_changed_proof(snapshot)
    snapshot['engine']['as_of'] = '2026-11-09T12:00:00+00:00'
    assert project(snapshot, accepted_as_of='2026-11-10T11:59:59+00:00') == {}
    row = project(snapshot)['1001']
    assert row['available'] is True and Decimal(row['fee_total']) == Decimal('3.45')


def test_whole_order_page_reference_is_not_presented_as_a_partial_statement_capture_reference():
    snapshot = calculate(state(), sources([statement('salla', '60.00', '2.00')], wallet='40.00'))
    snapshot['engine']['facts']['provider_order_balance:order-one'] = {
        'owner_id': 'owner', 'order_id': 'order-one', 'provider': 'salla', 'currency': 'SAR',
        'paid': '100.00', 'transaction_reference': 'whole-order-page-reference'}
    row = project(snapshot)['1001']
    assert row['available'] is True and row['principal_amount'] == '60.00'
    assert row['capture_references'] == []


def dashboard_order(shares, wallet=None):
    methods = {'salla': 'mada', 'tabby': 'tabby_installment', 'tamara': 'tamara_installment'}
    tenders = [{'payment_method': methods[provider], 'amount': amount,
        'transaction_reference': 'native-' + provider} for provider, amount, _ in shares]
    if wallet is not None:
        tenders.append({'payment_method': 'customer_wallet', 'amount': wallet,
            'transaction_reference': 'native-wallet'})
    method = methods[shares[0][0]]
    raw = {'id': 'order-one', 'reference_id': '1001', 'currency': 'SAR',
        'created_at': CREATED, 'updated_at': NOW, 'payment_method': method,
        'amounts': {'total': {'amount': '100.00', 'currency': 'SAR'}},
        'payment_methods': tenders, 'status': {'slug': 'completed'},
        'payment_actions': {'refund_action': {'paid_amount': '100.00', 'refund_amount': '0.00'},
            'remaining_action': {'has_remaining_amount': False, 'paid_amount': '100.00', 'remaining_amount': '0.00'}}}
    return {'user_id': 'owner', 'order_id': 'order-one', 'order_number': '1001', 'currency': 'SAR',
        'total_amount': 100, 'payment_method': method, 'order_date': '2026-11-03',
        'order_status': 'completed', 'shipping_company': 'carrier', 'total_product_cost': 10,
        'products': [{'product_id': 'synthetic-product', 'quantity': 1}],
        'raw_by_source': {'salla_direct': raw}}


def fee_source(provider, principal, fee):
    if provider != 'tamara':
        return statement(provider, principal, fee)
    rows = [['03/11/2026', 'tamara-native-reference', '1001', None, 'PAY_BY_INSTALMENTS',
        'fully_captured', 'SAR', float(principal), 'Captured', float(principal), '03/11/2026',
        0, 0, float(fee), float(fee), 0, float(Decimal(principal) - Decimal(fee)), 4]]
    normalized = normalize_statement(content(workbook('tamara', rows)))
    return statement_document('owner', 'owner', 'synthetic.xlsx', normalized, FILE_AT)


@pytest.mark.asyncio
@pytest.mark.parametrize('packed', [False, True])
@pytest.mark.parametrize('shares,wallet,expected', [
    ([('salla', '100.00', '3.45')], None, 3.45),
    ([('tabby', '100.00', '4.00')], None, 4.00),
    ([('tamara', '100.00', '5.00')], None, 5.00),
    ([('salla', '60.00', '2.00')], '40.00', 2.00),
    ([('salla', '60.00', '2.00'), ('tabby', '40.00', '4.00')], None, 6.00),
    ([('salla', '50.00', '2.00'), ('tabby', '30.00', '3.00')], '20.00', 5.00),
])
async def test_dashboard_loads_actual_all_platform_shares_even_when_estimates_are_unavailable(packed, shares, wallet, expected):
    snapshot = calculate(state(), sources([fee_source(*share) for share in shares], wallet=wallet))
    stored = compact_financial_snapshot(snapshot, 12 * 1024 * 1024) if packed else deepcopy(snapshot)
    db = AsyncMongoMockClient().statement_payment_dashboard
    await db[STATES].insert_one(deepcopy(stored))
    order = dashboard_order(shares, wallet)
    before = deepcopy(order)
    readonly = ReadOnlyDB(db)
    context = await load_dashboard_fee_context(readonly, 'owner', [order], as_of=NOW,
        fee_context={'policies': [], 'source_mode': 'mz2_policies', 'complete': False, 'evidence_as_of': NOW},
        resolve_statement_actuals=True)
    assert context['operational_statement_fees']['1001']['available'] is True
    result = await dashboard_fee_breakdown([order], [], context)
    assert result['payment_fees_complete'] is True, result['fee_review_reasons']
    assert result['total_payment_fees'] == expected
    assert result['internal_wallet_paid_sar'] == float(wallet or 0)
    assert result['payment_breakdown'][0]['fee_sources'] == ['actual_statement']
    assert order == before and await db[STATES].find_one({'_id': 'owner'}) == stored
    assert sum(projection == {'requests': 0, 'audit': 0} for _, _, projection in readonly.reads) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['unproved_remainder', 'tender_amount', 'wallet_amount', 'refund_amount',
                                  'currency', 'owner', 'order_identity', 'order_created_at'])
async def test_dashboard_actual_statements_do_not_hide_undocumented_or_changed_payment_basis(fault):
    shares, wallet = [('salla', '60.00', '2.00')], '40.00'
    snapshot = calculate(state(), sources([statement(*shares[0])], wallet=None if fault == 'unproved_remainder' else wallet))
    order = dashboard_order(shares, wallet)
    raw = order['raw_by_source']['salla_direct']
    if fault == 'tender_amount':
        raw['payment_methods'][0]['amount'] = '70.00'
    elif fault == 'wallet_amount':
        raw['payment_methods'][1]['amount'] = '30.00'
    elif fault == 'refund_amount':
        raw['payment_actions']['refund_action']['refund_amount'] = '10.00'
    elif fault == 'currency':
        raw['currency'] = 'USD'
    elif fault == 'owner':
        order['user_id'] = 'other-owner'
    elif fault == 'order_identity':
        raw['id'] = 'another-order'
    elif fault == 'order_created_at':
        raw['created_at'] = '2026-11-04T12:00:00+00:00'
    context = {'owner_id': 'owner', 'as_of': NOW, 'complete': False, 'source_mode': 'mz2_policies',
        'policies': [], 'operational_statement_fees': project(snapshot)}
    result = await dashboard_fee_breakdown([order], [], context)
    assert result['payment_fees_complete'] is False
    assert result['total_payment_fees'] == (2.00 if fault == 'unproved_remainder' else 0)
    if fault == 'unproved_remainder':
        known = next(row for row in result['payment_breakdown'] if row['name'] == 'mada')
        assert known['fee_amount'] == 2.00 and known['fees_complete'] is True
        assert result['internal_wallet_paid_sar'] is None
    assert result['fee_review_reasons']


@pytest.mark.asyncio
@pytest.mark.parametrize('primary', ['salla', 'tabby'])
async def test_canonical_dashboard_profit_uses_statement_fee_once_and_preserves_wallet_principal(primary):
    shares, wallet = [('salla', '50.00', '2.00'), ('tabby', '30.00', '3.00')], '20.00'
    if primary == 'tabby':
        shares.reverse()
    snapshot = calculate(state(), sources([statement(*share) for share in shares], wallet=wallet))
    db = AsyncMongoMockClient().statement_payment_canonical_dashboard
    await db[STATES].insert_one(snapshot)
    await db.settings.insert_one({'user_id': 'owner', 'payment_methods': [],
        'shipping_companies': [{'name': 'carrier', 'cost_per_order': 0}], 'net_sales_config': {}})
    order = dashboard_order(shares, wallet)
    await db.unified_orders.insert_one(deepcopy(order))
    result = await canonical_dashboard(database=db, owner_id='owner', from_date='2026-11-03', to_date='2026-11-03',
        include_legacy_analyses=False, allow_self_heal=False, persist_settings=False,
        fee_context={'policies': [], 'source_mode': 'mz2_policies', 'complete': False, 'evidence_as_of': NOW})
    assert result['totals']['payment_fees_complete'] is True
    assert result['totals']['total_payment_fees'] == 5.00 and result['totals']['net_profit'] == 85.00
    rows = {row['key']: row for row in result['payment_breakdown']}
    assert rows['salla']['fee_amount'] == 2.00 and rows['tabby']['fee_amount'] == 3.00
    assert rows['salla']['total_sales'] == 70.00 and rows['tabby']['total_sales'] == 30.00
    assert result['totals']['tabby_fees'] == 3.00 and result['totals']['other_payment_fees'] == 2.00
    assert result['totals']['electronic_net'] == 48.00 and result['totals']['bnpl_net'] == 27.00
    assert result['totals']['total_orders'] == 1
    assert await db.unified_orders.find_one({'user_id': 'owner'}, {'_id': 0}) == order


@pytest.mark.asyncio
async def test_canonical_dashboard_keeps_partial_actual_fee_known_and_masks_profit_for_unproved_remainder():
    shares = [('salla', '60.00', '2.00')]
    snapshot = calculate(state(), sources([statement(*shares[0])]))
    db = AsyncMongoMockClient().statement_payment_partial_dashboard
    await db[STATES].insert_one(snapshot)
    await db.settings.insert_one({'user_id': 'owner', 'payment_methods': [],
        'shipping_companies': [{'name': 'carrier', 'cost_per_order': 0}], 'net_sales_config': {}})
    await db.unified_orders.insert_one(dashboard_order(shares, '40.00'))
    result = await canonical_dashboard(database=db, owner_id='owner', from_date='2026-11-03', to_date='2026-11-03',
        include_legacy_analyses=False, allow_self_heal=False, persist_settings=False,
        fee_context={'policies': [], 'source_mode': 'mz2_policies', 'complete': False, 'evidence_as_of': NOW})
    assert result['totals']['payment_fees_complete'] is False
    assert result['totals']['total_payment_fees'] is None and result['totals']['net_profit'] is None
    assert result['payment_fee_authority']['known_payment_fees_sar'] == 2.00
    assert result['payment_fee_authority']['review_order_count'] == 1
    assert result['payment_fee_authority']['review_orders'] == [{
        'order_number': '1001', 'payment_method': 'mada',
        'reason_code': 'provider_statement_fee_coverage_incomplete', 'evidence_state': 'review_required'}]
    assert sum(row['total_sales'] for row in result['payment_breakdown']) == 100.00
    salla = next(row for row in result['payment_breakdown'] if row['key'] == 'salla')
    unknown = next(row for row in result['payment_breakdown'] if row['key'] != 'salla')
    assert salla['fee_amount'] == 2.00 and salla['total_sales'] == 60.00
    assert unknown['fee_amount'] is None and unknown['total_sales'] == 40.00


@pytest.mark.asyncio
async def test_foreign_statement_components_and_wallet_are_converted_with_the_verified_order_rate_once():
    row = sale(**{'Currency': 'KWD', 'Order Amount': 60, 'Refundable Commission': 4,
        'Non Refundable Commission': 0, 'Fixed Fee': 0, 'Total Fee': 4, 'VAT Amount': 0,
        'VAT Rate': 0, 'Total Deduction': 4, 'Transferred amount': 56})
    document = statement_document('owner', 'owner', 'synthetic.xlsx',
        normalize_statement(content(workbook('tabby', [row]))), FILE_AT)
    inputs = sources([document], wallet='40.00')
    inputs['orders'][0]['currency'] = 'KWD'
    inputs['orders'][0]['payment']['order_page_balance']['currency'] = 'KWD'
    snapshot = calculate(state(), inputs)
    order = dashboard_order([('tabby', '60.00', '4.00')], '40.00')
    order.update(currency='KWD', original_currency='KWD', original_total_amount=100,
        accounting_currency='SAR', currency_conversion_status='verified', exchange_rate_to_sar='12.2',
        total_amount_sar=1220)
    raw = order['raw_by_source']['salla_direct']
    raw['currency'] = raw['amounts']['total']['currency'] = 'KWD'
    context = {'owner_id': 'owner', 'as_of': NOW, 'complete': False, 'source_mode': 'mz2_policies',
        'policies': [], 'operational_statement_fees': project(snapshot)}
    result = await dashboard_fee_breakdown([order], [], context)
    assert result['payment_fees_complete'] is True, result['fee_review_reasons']
    assert result['total_payment_fees'] == 48.80 and result['internal_wallet_paid_sar'] == 488.00
    assert sum(row['total_sales'] for row in result['payment_breakdown']) == 1220.00


@pytest.mark.asyncio
async def test_cold_native_refresh_retains_the_explicit_saved_wallet_and_actual_statement_fee():
    shares, wallet = [('salla', '60.00', '2.00')], '40.00'
    snapshot = calculate(state(), sources([statement(*shares[0])], wallet=wallet))
    cold = calculate(snapshot, sources([]))
    actual = project(cold)['1001']
    assert actual['available'] is True and actual['payment_coverage_complete'] is True
    assert actual['wallet_amount'] == '40.00' and actual['fee_total'] == '2.00'
    order = dashboard_order(shares, wallet)
    context = {'owner_id': 'owner', 'as_of': NOW, 'complete': False, 'source_mode': 'mz2_policies',
        'policies': [], 'operational_statement_fees': {'1001': actual}}
    result = await dashboard_fee_breakdown([order], [], context)
    assert result['payment_fees_complete'] is True
    assert result['total_payment_fees'] == 2.00 and result['internal_wallet_paid_sar'] == 40.00


@pytest.mark.asyncio
async def test_actual_pricing_owns_the_statement_read_and_shared_collector_reuses_it():
    import asyncio
    db = AsyncMongoMockClient().statement_pricing_read_budget
    snapshot = calculate(state(), sources([statement()]))
    await db[STATES].insert_one(deepcopy(snapshot))
    order = dashboard_order([('salla', '100.00', '3.45')])
    base = {'policies': [], 'source_mode': 'legacy_settings', 'complete': True, 'evidence_as_of': NOW}
    hydration_db = ReadOnlyDB(db)
    hydrated = await load_dashboard_fee_context(hydration_db, 'owner', [order], as_of=NOW, fee_context=base)
    assert hydration_db.reads == []
    assert 'operational_statement_fees' not in hydrated
    solo_db, shared_db = ReadOnlyDB(db), ReadOnlyDB(db)
    solo = await load_dashboard_fee_context(solo_db, 'owner', [order], as_of=NOW, fee_context=base,
        resolve_statement_actuals=True)
    shared = {**base, '_request_fee_reads': {}}
    priced, collected = await asyncio.gather(
        load_dashboard_fee_context(shared_db, 'owner', [order], as_of=NOW, fee_context=shared,
            resolve_statement_actuals=True),
        load_dashboard_fee_context(shared_db, 'owner', [order], as_of=NOW, fee_context=shared),
    )
    assert solo == priced == collected
    assert shared_db.reads == solo_db.reads
    assert collected['operational_statement_fees']['1001']['fee_total'] == '3.45'


@pytest.mark.asyncio
async def test_actual_fixed_fee_can_exceed_a_small_proved_payment_without_losing_coverage():
    snapshot = calculate(state(), sources([statement('salla', '0.50', '1.00')], total='0.50'))
    actual = project(snapshot)['1001']
    assert actual['available'] is True and actual['fee_total'] == '1.00'
    order = dashboard_order([('salla', '0.50', '1.00')])
    order['total_amount'] = .50
    raw = order['raw_by_source']['salla_direct']
    raw['amounts']['total']['amount'] = '0.50'
    for action in raw['payment_actions'].values():
        action['paid_amount'] = '0.50'
    context = {'owner_id': 'owner', 'as_of': NOW, 'complete': False, 'source_mode': 'mz2_policies',
        'policies': [], 'operational_statement_fees': {'1001': actual}}
    result = await dashboard_fee_breakdown([order], [], context)
    assert result['payment_fees_complete'] is True
    assert result['total_payment_fees'] == 1.00
    assert result['payment_breakdown'][0]['net_amount'] == -.50


@pytest.mark.asyncio
@pytest.mark.parametrize('shares,wallet,fee', [
    ([('salla', '100.00', '3.45')], None, 3.45),
    ([('salla', '50.00', '2.00'), ('tabby', '30.00', '3.00')], '20.00', 5.00),
])
async def test_delayed_owner_approval_supplies_the_actual_dashboard_fee_once(shares, wallet, fee):
    documents = [statement(*share) for share in shares]
    for document in documents:
        document['uploaded_by'] = 'staff'
    inputs = sources(documents, wallet=wallet)
    unapproved = calculate(state(), inputs)
    assert project(unapproved) == {}
    original = state()
    approved_at = '2026-11-11T12:00:00+00:00'
    original['provider_statement_reconciliation'] = {'payment_proof_approvals': {document['id']: {
        'statement_id': document['id'], 'owner_id': 'owner', 'approved_by': 'owner',
        'approved_at': approved_at, 'started_at': START,
        'file_hash': document['statement']['file_hash'], 'content_hash': document['content_hash'],
    } for document in documents}}
    snapshot = calculate(original, inputs)
    before = deepcopy(snapshot)
    actual = project(snapshot)['1001']
    assert actual['available'] is True, actual
    assert actual['evidence_as_of'] == approved_at
    assert {row['business_date'] for key, row in snapshot['engine']['facts'].items() if key.startswith(PREFIX)} == {'2026-11-03'}
    earlier = project(snapshot, accepted_as_of='2026-11-11T11:59:59+00:00')['1001']
    assert earlier['available'] is False and 'fee_total' not in earlier
    order = dashboard_order(shares, wallet)
    context = {'owner_id': 'owner', 'as_of': NOW, 'complete': False, 'source_mode': 'mz2_policies',
        'policies': [], 'operational_statement_fees': {'1001': actual}}
    result = await dashboard_fee_breakdown([order], [], context)
    assert result['payment_fees_complete'] is True, result['fee_review_reasons']
    assert result['total_payment_fees'] == fee
    assert result['internal_wallet_paid_sar'] == float(wallet or 0)
    assert snapshot == before


@pytest.mark.parametrize('fault', ['foreign_owner', 'before_file', 'future_authorization', 'missing_owner', 'missing_date'])
def test_changed_principal_authorization_cannot_supply_actual_dashboard_fees(fault):
    snapshot = calculate(state(), sources([statement()]))
    source = snapshot['engine']['facts'][PREFIX + 'order-one:salla']['sources'][0]
    if fault == 'foreign_owner':
        source['principal_authorized_by'] = 'other-owner'
    elif fault == 'before_file':
        source['principal_authorized_at'] = '2026-11-09T12:00:00+00:00'
    elif fault == 'future_authorization':
        source['principal_authorized_at'] = '2026-11-13T12:00:00+00:00'
    elif fault == 'missing_owner':
        source.pop('principal_authorized_by')
    else:
        source.pop('principal_authorized_at')
    refreeze_changed_proof(snapshot)
    before = deepcopy(snapshot)
    actual = project(snapshot)['1001']
    assert actual['available'] is False and 'fee_total' not in actual
    assert snapshot == before



def test_bounded_issue_work_counts_actual_multi_provider_project_calls(monkeypatch):
    import dashboard_operational_statement_fees as fees
    snapshot = calculate(state(), sources([statement("salla", "60.00", "2.00"), statement("tabby", "40.00", "4.00")]))
    before = deepcopy(snapshot)
    legacy = project(snapshot)
    assert legacy["1001"]["available"] is True and legacy["1001"]["fee_total"] == "6.00"
    calls = []
    native = fees._project_order
    def observed(*args, **kwargs):
        calls.append(args[1])
        return native(*args, **kwargs)
    monkeypatch.setattr(fees, "_project_order", observed)
    limit = len(snapshot["engine"].get("issues", [])) + 1
    with pytest.raises(fees._IssueWorkCapacity):
        build_operational_statement_fee_index('owner', snapshot, ['1001'], accepted_as_of=NOW, issue_work_limit=limit)
    assert calls == ['order-one', 'order-one']  # N=1 but Q=2 providers.
    calls.clear()
    actual = build_operational_statement_fee_index('owner', snapshot, ['1001'], accepted_as_of=NOW, issue_work_limit=1000000)
    assert actual == legacy and calls == ['order-one', 'order-one'] and snapshot == before
