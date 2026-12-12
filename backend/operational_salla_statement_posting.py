"""Post bounded, approved Salla statement captures into the operational CAS."""
from collections import defaultdict
from copy import deepcopy
from functools import partial

from operational_balance_engine import set_obligation
from operational_balance_store import audit, digest, fail, mutate, now, remember, replay
from operational_statement_payment import (
    RESOLVED_PAYMENT_ISSUES, cash, stamp, statement_record, statement_records, with_statement_payments,
)
from operational_statement_payment_approval import _owner_access, payment_proof_approval
from operational_statement_payment_engine import apply_statement_payment, context
from operational_statement_payment_sources import load_statement_documents, wallet_observation


BATCH_SIZE = 25
PROVIDER = 'salla'
SAFE_PAYMENT_GAPS = frozenset({
    'provider_capture_evidence_incomplete', 'provider_capture_evidence_missing',
    'provider_payment_reference_missing', 'provider_original_capture_date_unproven',
})


def statement_numbers(document):
    return sorted({row['order_number'] for row in document['statement']['rows']
                   if row.get('event_type') == 'sale' and isinstance(row.get('order_number'), str)
                   and row['order_number'].isascii() and row['order_number'].isdecimal()
                   and len(row['order_number']) <= 32})


def _order(source, number, owner, as_of):
    from operational_payment_evidence import _instant, provider_for
    from operational_provider_capture_batches import PENDING_FIELD
    from operational_provider_transaction_evidence import normalize_operational_payment
    from salla_payment_collection import order_page_display_source_current, provider_order_page_current

    raw = (source.get('raw_by_source') or {}).get('salla_direct')
    if not isinstance(raw, dict) or not raw.get('id'):
        raise ValueError('statement_order_missing')
    oid = str(raw['id'])
    if (not provider_order_page_current(source, raw, owner=owner, order_number=number, provider_order_id=oid)
            or not order_page_display_source_current(source, raw) or source.get(PENDING_FIELD) is not None):
        raise ValueError('provider_statement_identity_conflict')
    status = raw.get('status')
    if isinstance(status, dict):
        status = status.get('slug') or status.get('code')
    if (str(status or '').lower() in {'cancelled', 'canceled', 'restored', 'restoring', 'refunded', 'ملغي', 'ملغى', 'مسترجع'}
            or raw.get('is_pending_payment')):
        raise ValueError('provider_statement_payment_status_review')
    payment_data = raw.get('payment') or {}
    if not isinstance(payment_data, dict) or provider_for(raw.get('payment_method') or payment_data.get('method')) != PROVIDER:
        raise ValueError('statement_provider_or_currency_conflict')
    total_source = (raw.get('amounts') or {}).get('total', raw.get('total'))
    from order_currency import SUPPORTED_ORDER_CURRENCIES
    currency = total_source.get('currency') if isinstance(total_source, dict) else None
    if currency not in SUPPORTED_ORDER_CURRENCIES or raw.get('currency', currency) != currency:
        raise ValueError('statement_provider_or_currency_conflict')
    total = cash(total_source.get('amount'))
    created = _instant(raw.get('created_at') or raw.get('date') or raw.get('order_date'))
    updated = _instant(raw.get('updated_at') or raw.get('date_updated'))
    if total <= 0 or not created <= updated <= stamp(as_of):
        raise ValueError('provider_statement_date_invalid')
    payment, issues = normalize_operational_payment(raw, currency, total, created.isoformat(), as_of,
        owner=owner, order_number=number, provider_order_id=oid, rows=[], source=source, read_only=True)
    if any(row.get('code') not in SAFE_PAYMENT_GAPS for row in issues):
        raise ValueError('provider_statement_payment_status_review')
    payment = payment or {'provider': PROVIDER, 'gross': format(total, '.2f')}
    if (payment.get('provider') != PROVIDER or payment.get('cancelled') not in (None, '0', '0.00')
            or any(payment.get(key) for key in ('refunds', 'cancellations', 'refund_allocation_unresolved'))):
        raise ValueError('provider_statement_existing_principal_conflict')
    result = {'id': oid, 'order_number': number, 'currency': currency, 'created_at': created.isoformat(),
            'updated_at': updated.isoformat(), 'statement_order_total': format(total, '.2f'),
            'statement_wallet': wallet_observation(raw, currency), 'payment': payment}
    if currency != 'SAR':
        from operational_customer_payment_sar import value_customer_payment
        wallet = cash((result['statement_wallet'] or {}).get('amount', '0'))
        # The posting reducer below separately requires the complete statement
        # plus the canonical wallet to cover the order. This is a valuation of
        # that native amount, never proof that the customer paid it.
        native = {PROVIDER: total - wallet}
        if wallet:
            native['wallet'] = wallet
        quote = value_customer_payment(raw, source, owner, currency, native)
        if quote is not None:
            result['customer_payment_sar'] = quote
    return result


def apply_statement_batch(state, document, documents, orders, existing_numbers, *, as_of):
    """Use the canonical statement reducer; publish only first, exact receivables."""
    from operational_provider_statement_fees import freeze_statement_fee_events, statement_event_issues

    engine = state['engine']
    if not engine.get('as_of') or not isinstance(engine.get('provider_fee_inputs', {}).get('orders'), dict):
        fail('prior_source_snapshot_required', 'يلزم احتساب تشغيلي أول قبل تسجيل مدفوعات الكشف')
    base_orders = list(orders.values())
    projected = with_statement_payments(state, {'orders': base_orders, 'provider_statements': documents}, as_of)
    refund_numbers = {row.get('order_number') for item in documents
                      if payment_proof_approval(state, item, state['owner_id'])['approved']
                      for row in item['statement']['rows'] if row.get('event_type') == 'refund'}
    indexed = context(state)
    occupied = set(indexed['gross_by_order']) | indexed['manual'] | indexed['nonplatform']
    occupied.update(str(row.get('order_id') or '') for row in state.get('customer_returns', []))
    occupied.update(oid for oid, _ in indexed['refunds'].keys() | indexed['collections'].keys())
    # Include legacy provider obligations that did not carry an explicit order_id.
    occupied.update(indexed['claims_by_order'])
    by_order = engine['provider_fee_inputs']['orders']
    put = partial(set_obligation, engine['obligations'])
    verified, outcomes = [], {}
    stored_proofs = {(row['order_id'], row['provider']): row for row in statement_records(state)}
    target_hash = document['statement']['file_hash']
    for order in projected['orders']:
        number, oid = order['order_number'], order['id']
        existing = stored_proofs.get((oid, PROVIDER))
        if existing is not None:
            covered = any(item['file_hash'] == target_hash for item in existing['sources'])
            if covered:
                outcomes[number] = {'status': 'already_recorded', 'amount': existing['amount']}
                continue
        if number in existing_numbers or number in refund_numbers or oid in occupied or 'provider_split:' + oid in engine['facts']:
            outcomes[number] = {'status': 'review', 'reason': 'statement_native_duplicate_review'}
            continue
        basis = order['payment'].get('statement_basis') or {}
        shares = basis.get('shares', [])
        if (basis.get('review_code') or len(shares) != 1 or shares[0]['provider'] != PROVIDER
                or not any(row['file_hash'] == target_hash for row in shares[0]['sources'])
                or cash(shares[0]['principal_amount']) + cash(basis['wallet_amount']) != cash(basis['order_total'])):
            outcomes[number] = {'status': 'review', 'reason': basis.get('review_code') or 'statement_full_principal_not_proved'}
            continue
        rejected = []
        apply_statement_payment(state, order, stamp(as_of), put, lambda reason, *_a, **_kw: rejected.append(reason), indexed)
        proof = statement_record(state, oid, PROVIDER)
        if rejected or proof is None:
            outcomes[number] = {'status': 'review', 'reason': rejected[0] if rejected else 'statement_payment_not_proved'}
            continue
        by_order[oid] = {**by_order.get(oid, {}), **{key: deepcopy(order[key]) for key in (
            'order_number', 'currency', 'created_at', 'updated_at', 'payment', 'customer_payment_sar') if key in order}}
        verified.append(proof)
        occupied.add(oid)
        outcomes[number] = {'status': 'posted', 'amount': proof['amount'], 'currency': proof['currency']}
    if verified:
        from operational_provider_balance_sar import refresh_basis
        refresh_basis(state, projected['orders'], engine['issues'])
        freeze_statement_fee_events(state)
        proof_hashes = {record['proof_hash'] for record in verified}
        events = [row for row in engine['provider_fee_inputs']['statement_events']
                  if row.get('source', {}).get('statement_payment_proof') in proof_hashes]
        if len(events) != len(verified) or any(statement_event_issues(state, events)):
            fail('provider_statement_fee_coverage_incomplete', 'تعذر تثبيت رسوم الكشف؛ لم يُسجّل أي قيد من هذه الدفعة')
        posted = {record['order_id'] for record in verified}
        issue_keys = posted | {'provider:' + oid for oid in posted} | {'provider:' + oid + ':' + PROVIDER for oid in posted}
        engine['issues'] = [row for row in engine.get('issues', [])
                            if not (str(row.get('source_id', '')) in issue_keys and row.get('provider') in (None, PROVIDER)
                                    and row.get('code') in RESOLVED_PAYMENT_ISSUES)]
    return outcomes


async def _read_evidence(db, owner, document, numbers, state):
    from operational_provider_capture_batches import PENDING_FIELD
    from operational_provider_statement_reconciliation import _external_evidence
    from operational_read_runtime import load_collections, read_source_cursor

    selected = set(numbers)
    subset = {**document, 'statement': {**document['statement'], 'rows': [
        row for row in document['statement']['rows'] if row.get('order_number') in selected]}}
    external = await _external_evidence(db, owner, subset, state, all_providers=True)
    if not external['available']:
        fail('provider_statement_duplicate_source_unavailable', 'تعذر التحقق من سجلات الدفع السابقة', 503)
    sources = {
        'unified_orders': {'_id': 1, 'user_id': 1, 'order_number': 1, 'order_id': 1, 'salla_order_id': 1,
                           'raw_by_source.salla_direct': 1, 'g47_salla_snapshot': 1, 'order_status_slug': 1,
                           'last_salla_direct_status_source_updated_at': 1, 'salla_paid_sar_evidence': 1, PENDING_FIELD: 1},
        'order_payment_transactions_v2': {'_id': 1, 'user_id': 1, 'order_number': 1, 'provider_order_id': 1},
    }

    async def read(source_db, source_owner, collection):
        return await read_source_cursor(source_db[collection].find(
            {'user_id': source_owner, 'order_number': {'$in': numbers}}, sources[collection]), BATCH_SIZE * 4 + 1)

    result = await load_collections(db, owner, sources, reader=read, per_read_timeout=10)
    if any(len(rows) > BATCH_SIZE * 4 or any(row.get('user_id') != owner for row in rows) for rows in result.values()):
        fail('provider_statement_duplicate_source_incomplete', 'تعذر حصر سجلات الطلبات لهذه الدفعة')
    canonical = result['unified_orders']
    ids = [str(((row.get('raw_by_source') or {}).get('salla_direct') or {}).get('id') or '') for row in canonical]
    ids = [value for value in ids if value.isascii() and value.isdecimal() and len(value) <= 18]
    reverse = await read_source_cursor(db.unified_orders.find(
        {'user_id': owner, 'raw_by_source.salla_direct.id': {'$in': ids + [int(value) for value in ids]}},
        {'_id': 1, 'user_id': 1, 'order_number': 1, 'raw_by_source.salla_direct.id': 1}), BATCH_SIZE * 4 + 1)
    if len(reverse) > BATCH_SIZE * 4 or any(row.get('user_id') != owner for row in reverse):
        fail('provider_statement_duplicate_source_incomplete', 'تعذر حصر هويات طلبات سلة لهذه الدفعة')
    existing = {str(row['order_number']) for row in result['order_payment_transactions_v2']}
    existing.update(number for number, rows in external['by_number'].items()
                    if any(row['collection'] != 'unified_orders' for row in rows))
    return canonical, reverse, existing, digest([external['fingerprint'],
        {key: sorted(value, key=digest) for key, value in result.items()}, sorted(reverse, key=digest)])


def _prepare_batch(state, document, documents, numbers, evidence, as_of):
    canonical, reverse, existing, _ = evidence
    by_number, by_identity = defaultdict(list), defaultdict(list)
    for source in canonical:
        by_number[str(source.get('order_number'))].append(source)
    for source in reverse:
        by_identity[str(source['raw_by_source']['salla_direct']['id'])].append(source['_id'])
    orders, outcomes = {}, {}
    for number in numbers:
        try:
            if len(by_number[number]) != 1:
                raise ValueError('statement_order_missing_or_ambiguous')
            source = by_number[number][0]
            order = _order(source, number, state['owner_id'], as_of)
            if by_identity[order['id']] != [source['_id']]:
                raise ValueError('statement_order_missing_or_ambiguous')
            orders[number] = order
        except (ValueError, TypeError, KeyError) as error:
            reason = str(error) if str(error).startswith(('statement_', 'provider_statement_')) else 'statement_order_review'
            outcomes[number] = {'status': 'review', 'reason': reason}
    outcomes.update(apply_statement_batch(state, document, documents, orders, existing, as_of=as_of))
    return [{'order_number': number, **outcomes[number]} for number in numbers]


async def post_approved_salla_statement(db, owner, actor, statement_id, payload, *, clock=None):
    from operational_balance_service import active_gate
    from operational_financial_activity_runtime import prepare_in_thread
    from operational_provider_statement_reconciliation import _bind_provider, _document

    if payload['expected_session_scope'] != digest([owner, actor]):
        fail('operational_actor_scope_changed', 'تغير الحساب؛ أعد فتح الكشف', 409)
    action = 'salla_statement_posting:' + actor
    request = {**payload, 'statement_id': statement_id}
    as_of = clock or now()
    accepted = None

    async def authorized(state):
        allowed = await _owner_access(db, owner, actor)
        await active_gate(db, owner, state)
        await _bind_provider(db, owner, actor, PROVIDER)
        document = await _document(db, owner, statement_id, allowed)
        authority = payment_proof_approval(state, document, actor)
        if (document['statement']['provider'] != PROVIDER or not authority['approved']
                or authority['document_hash'] != payload['expected_document_hash']
                or state['started_at'] != payload['expected_started_at']):
            fail('provider_statement_posting_source_changed', 'يلزم اعتماد نفس كشف سلة وفترة الأرصدة قبل التسجيل')
        return document

    async def apply(current):
        nonlocal accepted
        accepted = None
        document = await authorized(current)
        previous = replay(current, action, request)
        if previous is not None:
            return {**previous, 'replayed': True}
        numbers = statement_numbers(document)
        offset = payload['offset']
        batch = numbers[offset:offset + BATCH_SIZE]
        if not batch:
            fail('provider_statement_posting_batch_empty', 'لا توجد دفعة أخرى من طلبات هذا الكشف', 422)
        documents = await load_statement_documents(db, owner, current)
        evidence = await _read_evidence(db, owner, document, batch, current)
        rows = await prepare_in_thread(_prepare_batch, current, document, documents, batch, evidence, as_of)
        accepted = batch, sorted(map(digest, documents)), evidence[-1]
        next_offset = offset + len(batch)
        result = {'statement_id': statement_id, 'document_hash': document['content_hash'], 'offset': offset,
                  'next_offset': next_offset if next_offset < len(numbers) else None, 'rows': rows, 'replayed': False}
        posted = [row for row in rows if row['status'] == 'posted']
        if posted:
            audit(current, actor, 'salla_statement_capture_posted', None,
                  {'statement_id': statement_id, 'rows': posted}, 'تسجيل دفعات مطابقة في ذمة سلة من الكشف المعتمد',
                  'provider_statement', as_of)
        remember(current, action, request, result)
        return result

    async def verify(before, _after):
        document = await authorized(before)
        if accepted is None:
            return
        batch, documents, fingerprint = accepted
        fresh_documents = await load_statement_documents(db, owner, before)
        fresh_evidence = await _read_evidence(db, owner, document, batch, before)
        if sorted(map(digest, fresh_documents)) != documents or fresh_evidence[-1] != fingerprint:
            fail('provider_statement_posting_source_changed', 'تغير الكشف أو دليل الطلب قبل التسجيل؛ أعد قراءة المطابقة')

    return await mutate(db, owner, apply, threaded_preparation=True, before_commit=verify)
