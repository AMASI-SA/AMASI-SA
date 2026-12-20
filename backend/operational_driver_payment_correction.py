"""Saved pending corrections and a separate atomic, source-bound final review.

The saved original collection remains the source until finalization. A method
label never credits cash, releases custody, or recreates delivery earnings.
"""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from operational_balance_store import STATES, MAX_STATE_BYTES, audit, digest, fail, logical_state, now, read
from operational_driver_payment_review import (
    COLLECTIONS, FACTS, RECEIPTS, REVIEWS, _bank_proof, _encode_review_state,
    _evidence, _receipt, exact_money, financial_source, single,
)
from operational_driver_review_store import EVENTS, transact
from operational_salary_start import instant, RIYADH

POLICY = 'operational_driver_payment_correction_v1'


class ContextInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    expected_review_revision: StrictInt = Field(ge=1)
    expected_source_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_financial_source: Literal['operational']
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')


class CorrectionInput(ContextInput):
    payment_method: Literal['cash', 'bank_transfer', 'card_terminal']
    destination_id: str | None = Field(default=None, max_length=200)
    cash_location: Literal['courier', 'company'] | None = None
    cash_received_confirmed: bool = False
    reason: str = Field(min_length=1, max_length=1000)


class FinalizeInput(ContextInput):
    note: str = Field(default='', max_length=1000)
    bank_movement_id: str | None = Field(default=None, max_length=256)
    existing_movement_id: str | None = Field(default=None, max_length=256)
    record_new_receipt: bool = False


def operation_key(owner, actor, assignment, request_id):
    return digest([owner, POLICY, actor, assignment, str(request_id)])


def sealed(value):
    return isinstance(value, dict) and value.get('seal') == digest({k: v for k, v in value.items() if k not in {'_id', 'seal'}})


async def access(db, principal, assignment_id, *, expected_owner=None):
    from operational_balance_reviews import review_access
    return await review_access(db, principal, expected_owner=expected_owner, assignment_id=assignment_id)


def require_destination_grant(policy, method, location, destination):
    if method == 'cash' and location == 'courier':
        return
    kind = 'cash' if method == 'cash' else 'bank' if method == 'bank_transfer' else 'pos_receivable'
    if kind == 'cash':
        policy.require_operation('courier.receive')
    if kind != 'bank' or not policy.can_review_bank_receipts(destination):
        policy.require_use(kind, destination)


async def require_current_destination(db, owner, policy, method, location, destination):
    require_destination_grant(policy, method, location, destination)
    if method == 'cash' and location == 'courier':
        return
    from operational_balance_sources import entities
    from operational_balance_service import prepaid_shipping_cash
    from operational_state_pages import read_view
    kind = 'cash' if method == 'cash' else 'bank' if method == 'bank_transfer' else 'pos_receivable'
    current_state = await read_view(db, {'_id': owner, 'owner_id': owner},
        {'courier_tariffs': 1, 'pos_receivable_binding': 1}) or {}
    rows = await entities(db, owner, kind, operational_state=current_state, selected_ids={destination})
    if not any(r['id'] == destination and r.get('currency') == 'SAR' and r.get('ready') is not False for r in rows):
        fail('driver_payment_correction_destination_changed', 'الحساب المستلم لم يعد نشطًا؛ اختر حسابًا متاحًا وأعد حفظ التعديل', 409)
    if kind == 'cash' and prepaid_shipping_cash(current_state, destination):
        fail('driver_payment_correction_destination_changed', 'الصندوق مخصص للشحن المدفوع مقدمًا؛ اختر صندوقًا آخر', 409)


async def source(db, owner, assignment_id, stamp):
    original = await single(db, STATES, {'_id': owner, 'owner_id': owner}, 'operational_not_active')
    if await financial_source(db, owner) != 'operational':
        fail('operational_driver_review_phase_changed', 'تغير المسار المالي؛ أعد فتح الحساب', 409)
    from operational_state_pages import PAGED
    from operational_balance_archive import unpack_financial_snapshot
    logical = await logical_state(db, owner, original)
    state = deepcopy(logical if PAGED in original else unpack_financial_snapshot(original))
    if state.get('status') != 'active':
        fail('operational_not_active')
    review = await single(db, REVIEWS, {'user_id': owner, 'assignment_id': assignment_id}, 'driver_payment_review_required')
    if review.get('status') != 'pending':
        fail('driver_payment_correction_not_pending', 'لا يمكن تعديل تحصيل سبق اعتماده أو رفضه بهذا المسار', 409)
    # Existing receipts may be matched explicitly, but never ignored or posted
    # again. Retain them in state; omit them only from the old no-prior-effect
    # validator, then require their exact economic identity at finalization.
    saved_receipt = await single(db, RECEIPTS, {'user_id': owner, 'assignment_id': assignment_id,
        'driver_id': review.get('driver_id'), 'token': review.get('receipt_reference')}, 'driver_payment_receipt_required')
    saved_hash = sha256(bytes(saved_receipt.get('content') or b'')).hexdigest()
    def deferred_effect(m):
        if m.get('direction') != 'incoming':
            return False
        if m.get('order_id') == review.get('order_id') or m.get('order_number') == review.get('order_number'):
            return True
        return (m.get('party_type') == m.get('bank_kind') == 'bank' and m.get('allocations') == []
            and m.get('receipt_hash') == saved_hash and m.get('order_id') in {None, '', review.get('order_id')}
            and m.get('order_number') in {None, '', review.get('order_number')})
    evidence_state = {**state, 'movements': [m for m in state.get('movements', []) if not deferred_effect(m)]}
    review, assignment, collection, order, event, _ = await _evidence(db, owner, assignment_id, evidence_state, stamp)
    receipt, receipt_hash = await _receipt(db, owner, review, collection, event, evidence_state, stamp)
    from store_delivery_payment_evidence_routes import authoritative_outstanding_amount
    from store_delivery_domain import StoreDeliveryRuleError
    try:
        amount = exact_money(authoritative_outstanding_amount(order))
    except (StoreDeliveryRuleError, ValueError, TypeError, ArithmeticError):
        fail('driver_payment_source_amount_unavailable', 'تعذر تثبيت كامل المتبقي من أصل الطلب؛ راجع بيانات الطلب', 409)
    fields = ('id', 'assignment_id', 'order_id', 'order_number', 'driver_id', 'amount', 'currency',
              'payment_method', 'receipt_reference', 'bank_account_id', 'collected_at', 'submitted_at')
    basis = {'started_at': state['started_at'], 'amount': amount,
        'review': {k: review.get(k) for k in fields}, 'collection': {k: collection.get(k) for k in fields},
        'delivery': event, 'receipt_hash': receipt_hash,
        'order': {k: order.get(k) for k in ('order_id', 'order_number', 'remaining_amount', 'total_amount',
                  'paid_amount', 'payment_status', 'currency', 'raw_by_source')}}
    return original, logical, state, review, assignment, collection, order, event, receipt, amount, digest(basis)


async def choices(db, owner, policy, state):
    from operational_balance_sources import entities
    from operational_balance_service import prepaid_shipping_cash
    result = {}
    for kind, key in (('bank', 'banks'), ('cash', 'cashboxes'), ('pos_receivable', 'pos_accounts')):
        rows = await entities(db, owner, kind, operational_state=state)
        result[key] = [{**r, 'account_type': kind, 'display_name': r['name']} for r in rows
            if r.get('currency') == 'SAR' and r.get('ready') is not False
            and (policy.resource(kind, r['id'])['use'] or kind == 'bank' and policy.can_review_bank_receipts(r['id']))
            and not (kind == 'cash' and prepaid_shipping_cash(state, r['id']))]
        if kind == 'cash' and not policy.can_operation('courier.receive'):
            result[key] = []
    return result


def existing_matches(state, review, correction, receipt_hash):
    target, amount = correction.get('destination_id'), correction.get('amount')
    return [m for m in state.get('movements', []) if m.get('direction') == 'incoming'
        and m.get('party_type') == m.get('bank_kind') == 'bank' and m.get('bank_id') == m.get('party_id') == target
        and m.get('amount') == amount and m.get('currency') == 'SAR' and m.get('allocations') == []
        and not m.get('driver_review_event_id') and not m.get('reverse_of')
        and (m.get('order_id') == review.get('order_id') or m.get('receipt_hash') == receipt_hash)
        and m.get('order_id') in {None, '', review.get('order_id')}
        and not any(r.get('reverse_of') == m.get('id') for r in state.get('movements', []))]


async def options(db, *, principal, assignment_id):
    actor, owner, policy, _ = await access(db, principal, assignment_id)
    _, _, state, review, _, _, _, _, receipt, amount, source_hash = await source(db, owner, assignment_id, now())
    result = {'assignment_id': assignment_id, 'driver_id': review['driver_id'], 'amount': amount, 'currency': 'SAR',
        'current_method': review['payment_method'], 'expected_review_revision': review.get('revision', 1),
        'expected_source_hash': source_hash, 'expected_financial_source': 'operational',
        'session_scope': digest([owner, actor['id']]), 'saved_correction': review.get('saved_correction'),
        'bank_movements': [], 'existing_movements': [], **await choices(db, owner, policy, state)}
    correction = review.get('saved_correction') or {}
    if correction.get('payment_method') == 'bank_transfer' and sealed(correction):
        from operational_balance_reviews import require_bank_movements
        target = correction['destination_id']
        require_bank_movements(policy, target)
        result['existing_movements'] = [{'id': m['id'], 'business_date': m.get('business_date'),
            'amount': m['amount'], 'reference': m.get('reference'), 'bank_account_id': target}
            for m in existing_matches(state, review, correction, sha256(bytes(receipt['content'])).hexdigest())]
        # An imported statement row is a candidate, not money already received
        # in the operational aggregate. The final writer verifies original bytes.
        from operational_driver_bank_store import MOVEMENTS, SOURCE
        query = {'user_id': owner, 'bank_account_id': target, 'status': 'unclassified', 'direction': 'in', 'currency': 'SAR'}
        rows = []
        for name, source_filter in (('mz2_daily_movements', {'$in': ['bank_statement_import', 'manual_reconciled_bank_statement']}), (MOVEMENTS, SOURCE)):
            found = await db[name].find({**query, 'source': source_filter}).sort([('movement_date', -1), ('id', -1)]).limit(201).to_list(201)
            if len(found) > 200:
                fail('operational_driver_bank_candidate_scope_too_large')
            rows.extend({**r, 'source_namespace': name} for r in found if str(r.get('amount')) in {amount, str(Decimal(amount).normalize())}
                and not any(r.get(k) for k in ('receipt_id', 'accounting_event_id', 'operational_event_id', 'confirmed_provider', 'explicit_provider', 'suggested_provider')))
        result['bank_movements'] = [{k: r.get(k) for k in ('id', 'movement_date', 'amount', 'reference', 'bank_account_id', 'source_namespace')} for r in rows]
    await access(db, principal, assignment_id, expected_owner=owner)
    return result


def require_context(payload, owner, actor, review, source_hash):
    if (payload.expected_session_scope != digest([owner, actor]) or payload.expected_financial_source != 'operational'
            or payload.expected_review_revision != review.get('revision', 1) or payload.expected_source_hash != source_hash):
        fail('driver_payment_correction_context_changed', 'تغير الطلب أو التحصيل؛ أعد فتح التعديل قبل الحفظ', 409)


def select_destination(payload, choices, driver):
    method, target = payload.payment_method, payload.destination_id
    if method == 'cash' and payload.cash_location == 'courier':
        if target or payload.cash_received_confirmed:
            fail('driver_payment_cash_location_conflict', status=422)
        return {'destination_type': 'store_driver', 'destination_id': driver, 'destination_name': 'مع الموصل'}
    if method == 'cash':
        if payload.cash_location != 'company' or payload.cash_received_confirmed is not True:
            fail('driver_payment_cash_receipt_confirmation_required', 'أكد استلام النقد فعليًا واختر الصندوق المستلم', 422)
        key, kind = 'cashboxes', 'cash'
    else:
        if payload.cash_location is not None or payload.cash_received_confirmed:
            fail('driver_payment_cash_location_conflict', status=422)
        key, kind = ('banks', 'bank') if method == 'bank_transfer' else ('pos_accounts', 'pos_receivable')
    row = next((r for r in choices[key] if r['id'] == target), None)
    if row is None:
        fail('driver_payment_correction_destination_invalid', 'اختر حسابًا فعليًا نشطًا ومصرحًا لك باستخدامه', 422)
    return {'destination_type': kind, 'destination_id': row['id'], 'destination_name': row['name']}


async def replay(db, owner, key, fingerprint=None):
    prior = await db[EVENTS].find_one({'user_id': owner, '_id': key})
    if prior:
        if not sealed(prior) or fingerprint is not None and prior.get('request_hash') != fingerprint:
            fail('driver_payment_correction_request_conflict', 'تعارضت هوية العملية؛ لا تعِد استخدامها لبيانات مختلفة', 409)
        return deepcopy(prior['result'])
    return None


async def record(db, owner, key, actor, operation, payload, result, stamp, *, fact=None):
    row = {'_id': key, 'user_id': owner, 'assignment_id': result['assignment_id'], 'actor_id': actor,
        'request_id': str(payload.request_id), 'kind': operation, 'approval_policy': POLICY,
        'request_hash': digest(payload.model_dump(mode='json')), 'result': result, 'at': stamp, 'fact': fact}
    row['seal'] = digest({k: v for k, v in row.items() if k != '_id'})
    await db[EVENTS].insert_one(row)


async def save(db, *, principal, assignment_id, payload):
    actor, owner, _, _ = await access(db, principal, assignment_id)
    key = operation_key(owner, actor['id'], assignment_id, payload.request_id)
    fingerprint = digest(payload.model_dump(mode='json'))
    async def authorize(database):
        _, _, current_policy, _ = await access(database, principal, assignment_id, expected_owner=owner)
        await require_current_destination(database, owner, current_policy,
            payload.payment_method, payload.cash_location, payload.destination_id)
    async def commit(scoped):
        prior = await replay(scoped, owner, key, fingerprint)
        if prior is not None: return prior
        stamp = now()
        _, _, state, review, _, _, _, _, _, amount, source_hash = await source(scoped, owner, assignment_id, stamp)
        _, _, policy, _ = await access(scoped, principal, assignment_id, expected_owner=owner)
        require_context(payload, owner, actor['id'], review, source_hash)
        if not payload.reason.strip():
            fail('driver_payment_correction_reason_required', status=422)
        destination = select_destination(payload, await choices(scoped, owner, policy, state), review['driver_id'])
        revision = review.get('revision', 1)
        correction = {'request_id': str(payload.request_id), 'payment_method': payload.payment_method,
            'original_payment_method': review['payment_method'], 'original_amount': exact_money(review['amount']),
            'amount': amount, 'currency': 'SAR', **destination, 'cash_location': payload.cash_location,
            'cash_received_confirmed': payload.cash_received_confirmed, 'reason': payload.reason.strip(),
            'saved_at': stamp, 'saved_by': actor['id'], 'source_hash': source_hash, 'review_revision': revision + 1}
        correction.update(correction_event_id=key,
            original_bank_account_id=review.get('bank_account_id'), original_bank_name_snapshot=review.get('bank_name_snapshot'),
            original_bank_snapshot={k: review.get(k) for k in ('bank_identity_source', 'bank_identity_version',
                'bank_financial_source', 'bank_operational_started_at')})
        correction['seal'] = digest(correction)
        changed = await scoped[REVIEWS].update_one({'_id': review['_id'], 'user_id': owner, 'status': 'pending',
            'revision': revision if 'revision' in review else {'$exists': False}},
            {'$set': {'saved_correction': correction, 'revision': revision + 1}})
        if changed.matched_count != 1: fail('driver_payment_review_changed')
        result = {'state': 'correction_saved', 'status': 'pending', 'request_id': str(payload.request_id),
            'assignment_id': assignment_id, 'saved_correction': correction, 'expected_review_revision': revision + 1}
        await record(scoped, owner, key, actor['id'], 'correction', payload, result, stamp)
        return result
    return await transact(db, owner, commit, authorize, operation='payment_correction')


async def write_state(scoped, owner, original, logical, state):
    from operational_state_pages import PAGED, prepare
    previous = original['revision']
    state['revision'] = previous + 1
    if PAGED in original:
        encoded, pages = prepare(owner, original, logical, state, MAX_STATE_BYTES)
        await scoped.stage_storage_pages(pages)
    else:
        encoded = _encode_review_state(original, state)
    changed = await scoped[STATES].replace_one({'_id': owner, 'owner_id': owner, 'revision': previous}, encoded)
    if changed.matched_count != 1: fail('operational_concurrent_change')


async def finalize(db, *, principal, assignment_id, payload):
    actor, owner, _, initial_review = await access(db, principal, assignment_id)
    bound_target = initial_review.get('saved_correction') or {}
    key = operation_key(owner, actor['id'], assignment_id, payload.request_id)
    fingerprint = digest(payload.model_dump(mode='json'))
    async def authorize(database):
        _, _, current_policy, _ = await access(database, principal, assignment_id, expected_owner=owner)
        if bound_target:
            await require_current_destination(database, owner, current_policy, bound_target.get('payment_method'),
                bound_target.get('cash_location'), bound_target.get('destination_id'))
        if await database[EVENTS].find_one({'user_id': owner, '_id': key}) is None and await financial_source(database, owner) != 'operational':
            fail('operational_driver_review_phase_changed')
    async def commit(scoped):
        prior = await replay(scoped, owner, key, fingerprint)
        if prior is not None:
            from operational_driver_review_report import validated_review_facts
            facts, _ = validated_review_facts(await read(scoped, owner))
            if not any(f['id'] == prior.get('event_id') for f in facts):
                fail('operational_driver_review_effect_conflict')
            return prior
        stamp = now()
        original, logical, state, review, assignment, collection, order, event, receipt, amount, source_hash = await source(scoped, owner, assignment_id, stamp)
        require_context(payload, owner, actor['id'], review, source_hash)
        correction = review.get('saved_correction')
        if (not sealed(correction) or correction['source_hash'] != source_hash or correction['amount'] != amount
                or correction['review_revision'] != review.get('revision', 1)):
            fail('driver_payment_saved_correction_required', 'احفظ التعديل الحالي أولًا ثم راجعه في خطوة مستقلة', 409)
        _, _, policy, _ = await access(scoped, principal, assignment_id, expected_owner=owner)
        effective = CorrectionInput(**payload.model_dump(exclude={'note', 'bank_movement_id', 'existing_movement_id', 'record_new_receipt'}),
            **{k: correction[k] for k in ('payment_method', 'cash_location', 'cash_received_confirmed', 'reason')},
            destination_id=None if correction['destination_type'] == 'store_driver' else correction['destination_id'])
        destination = select_destination(effective, await choices(scoped, owner, policy, state), review['driver_id'])
        from operational_driver_responsibility import pending_for_review, release_for_approval
        pending = pending_for_review(state, event, review, collection)
        if pending is None:
            fail('driver_payment_original_responsibility_required', 'يلزم ربط عهدة هذا الإيصال برصيد الموصل قبل اعتماد التصحيح', 409)
        hashed = sha256(bytes(receipt['content'])).hexdigest()
        fact_id = digest([owner, POLICY, review['id'], review.get('revision', 1)])
        claim = digest([owner, 'operational-driver-review-claim', 'receipt', hashed])
        if await scoped[EVENTS].find_one({'user_id': owner, '_id': claim}):
            fail('driver_payment_reference_already_consumed')
        if await scoped.mz2_shipping_native_events_v2.find_one({'user_id': owner, 'receipt_hash': hashed}):
            fail('operational_driver_native_effect_already_exists')
        fact = {'id': fact_id, 'approval_policy': POLICY, 'financial_source': 'operational',
            'review_id': review['id'], 'review_revision': review.get('revision', 1), 'assignment_id': assignment_id,
            'order_id': event['order_id'], 'order_number': event['order_number'], 'driver_id': event['party_id'],
            'source_collection_id': collection['id'], 'payment_method': correction['payment_method'],
            'original_payment_method': review['payment_method'], 'original_amount': exact_money(review['amount']),
            'amount': amount, 'currency': 'SAR', **destination, 'cash_location': correction.get('cash_location'),
            'receipt_reference': review['receipt_reference'], 'receipt_hash': hashed,
            'collection_at': collection['collected_at'], 'delivered_at': event['delivered_at'],
            'approved_at': stamp, 'approved_by': actor['id'], 'movement_id': None, 'obligation_id': None,
            'source_namespace': REVIEWS, 'source_record_id': review['id'], 'source_revision': source_hash,
            'correction_request_id': correction['request_id'], 'request_id': str(payload.request_id),
            'correction_event_id': correction.get('correction_event_id'),
            'original_bank_account_id': correction.get('original_bank_account_id'),
            'original_bank_snapshot': correction.get('original_bank_snapshot'),
            'cash_received_confirmed': correction.get('cash_received_confirmed', False),
            'reason': correction['reason'], 'transaction_reference': None}
        day = instant(stamp).astimezone(RIYADH).date().isoformat()
        method, target = fact['payment_method'], fact['destination_id']
        # The original validator's prior-effect check was deferred solely to
        # permit an explicit match. Every other already-recorded cash/POS/
        # customer effect still blocks a second economic receipt.
        related = [m for m in state.get('movements', []) if m.get('direction') == 'incoming'
            and (m.get('order_id') == fact['order_id'] or m.get('order_number') == fact['order_number']
                 or m.get('receipt_hash') == hashed)]
        matching = existing_matches(state, review, correction, hashed) if method == 'bank_transfer' else []
        if (any(m not in matching for m in related) or len(matching) > 1
                or any(r.get('status') == 'confirmed' and (r.get('order_id') == fact['order_id']
                    or r.get('order_number') == fact['order_number']) for r in state.get('customer_collections', []))
                or any(r.get('party_type') == 'pos_receivable' and r.get('order_id') == fact['order_id']
                    and Decimal(r.get('confirmed', '0')) > 0 for r in state.get('engine', {}).get('obligations', {}).values())):
            fail('operational_driver_prior_payment_reconciliation_required',
                 'يوجد تحصيل سابق لهذا الطلب؛ يلزم مطابقته أو تصحيحه قبل تسجيل أثر آخر', 409)
        movement = proof = None
        if method == 'bank_transfer':
            if sum(bool(v) for v in (payload.bank_movement_id, payload.existing_movement_id, payload.record_new_receipt)) != 1:
                fail('driver_payment_receipt_effect_choice_required', 'اختر مطابقة التحصيل الموجود أو أكد تسجيل إيصال بنكي جديد', 422)
            matches = matching
            if payload.existing_movement_id:
                existing = next((m for m in matches if m['id'] == payload.existing_movement_id), None)
                if existing is None: fail('driver_payment_existing_receipt_invalid')
                fact.update(movement_id=existing['id'], matched_existing=True, matched_movement_hash=digest(existing),
                    transaction_reference=existing.get('reference'))
            else:
                if matches:
                    fail('driver_payment_existing_receipt_must_be_matched', 'يوجد تحصيل مسجل لهذا الطلب؛ طابقه دون تسجيله مرة أخرى', 409)
                if payload.bank_movement_id:
                    from operational_balance_reviews import require_bank_movements
                    require_bank_movements(policy, target)
                    _, movement, proof = await _bank_proof(scoped, owner, target, payload.bank_movement_id, amount, state, stamp)
                    fact.update(transaction_reference=movement.get('reference'), bank_movement_id=movement['id'])
                    # Keep the established cross-import claims even if a source
                    # container is later archived. A new receipt photo does not
                    # make the same original bank fact new money.
                    claims = [('reference', [proof['source_namespace'], proof['source_record_id']])]
                    if proof.get('statement_row_fingerprint'):
                        claims.append(('statement_row', proof['statement_row_fingerprint']))
                    if proof.get('bank_fact_fingerprint'):
                        claims.append((proof['bank_fact_namespace'], proof['bank_fact_fingerprint']))
                    for namespace, identity in claims:
                        claim_id = digest([owner, 'operational-driver-review-claim', namespace, identity])
                        if await scoped[EVENTS].find_one({'user_id': owner, '_id': claim_id}):
                            fail('driver_payment_reference_already_consumed')
                        await scoped[EVENTS].insert_one({'_id': claim_id, 'user_id': owner,
                            'kind': 'claim', 'event_id': fact_id})
                    if await scoped.mz2_shipping_native_events_v2.find_one({'user_id': owner,
                            'destination.source_namespace': proof['source_namespace'],
                            'destination.source_record_id': proof['source_record_id']}):
                        fail('operational_driver_native_effect_already_exists')
                    fact['bank_match_proof'] = deepcopy(proof)
                fact['movement_id'] = 'driver-review:' + fact_id
                state['movements'].append({'id': fact['movement_id'], 'request_id': fact['movement_id'],
                    'party_type': 'bank', 'party_id': target, 'bank_kind': 'bank', 'bank_id': target,
                    'name': fact['destination_name'], 'bank_name': fact['destination_name'], 'currency': 'SAR',
                    'amount': amount, 'direction': 'incoming', 'kind': 'collection', 'allocations': [],
                    'actual_fee_amount': '0.00', 'actor_id': actor['id'], 'occurred_at': stamp, 'business_date': day,
                    'order_id': fact['order_id'], 'order_number': fact['order_number'], 'receipt_hash': hashed,
                    'reference': fact['transaction_reference'], 'driver_review_event_id': fact_id,
                    'source': POLICY, 'bank_movement_id': (movement or {}).get('id')})
                if movement:
                    consumed = await scoped[proof['source_namespace']].update_one({'_id': movement['_id'], 'user_id': owner,
                        'status': 'unclassified'}, {'$set': {'status': 'operational_consumed',
                            'operational_event_id': fact_id, 'operational_consumed_at': stamp}})
                    if consumed.matched_count != 1: fail('shipping_movement_changed')
        elif payload.bank_movement_id or payload.existing_movement_id or payload.record_new_receipt:
            fail('driver_payment_receipt_effect_choice_invalid', status=422)
        if method in {'card_terminal', 'cash'}:
            oid = 'pos:driver-review:' + fact_id if method == 'card_terminal' else 'cod:' + fact['order_id']
            previous = state['engine']['obligations'].get(oid, {})
            if Decimal(previous.get('confirmed', '0')) != 0:
                fail('operational_driver_prior_payment_reconciliation_required')
            fact['obligation_id'] = oid
            state['engine']['obligations'][oid] = {**previous, 'id': oid,
                'kind': 'driver_payment_review' if method == 'card_terminal' else 'cod',
                'party_type': 'pos_receivable' if method == 'card_terminal' else 'store_driver',
                'party_id': target if method == 'card_terminal' else fact['driver_id'],
                'name': fact['destination_name'], 'currency': 'SAR', 'direction': 'receivable',
                'expected': '0.00', 'confirmed': amount, 'business_date': day,
                'order_id': fact['order_id'], 'order_number': fact['order_number'], 'delivered_at': fact['delivered_at'],
                'driver_review_event_id': fact_id}
            if method == 'cash' and fact['cash_location'] == 'company':
                fact['movement_id'] = 'driver-review:' + fact_id + ':cash-remittance'
                state['movements'].append({'id': fact['movement_id'], 'request_id': fact['movement_id'],
                    'party_type': 'store_driver', 'party_id': fact['driver_id'], 'bank_kind': 'cash', 'bank_id': target,
                    'bank_name': fact['destination_name'], 'currency': 'SAR', 'amount': amount, 'kind': 'collection',
                    'direction': 'incoming', 'settlement_scope': 'account', 'allocations': [], 'actual_fee_amount': '0.00',
                    'actor_id': actor['id'], 'occurred_at': stamp, 'business_date': day, 'order_id': fact['order_id'],
                    'order_number': fact['order_number'], 'receipt_hash': hashed, 'source': POLICY,
                    'driver_review_event_id': fact_id, 'reference': fact_id})
        release_for_approval(state, pending, fact)
        fact['seal'] = digest(fact)
        state.setdefault(FACTS, {})[fact_id] = fact
        meta = {'financial_source': 'operational', 'operational_event_id': fact_id,
            'operational_review_revision': review.get('revision', 1), 'operational_approval_status': 'approved',
            'reviewed_at': stamp, 'reviewed_by': actor['id']}
        for name, row, patch in (
            (REVIEWS, review, {'status': 'approved', 'review_note': payload.note, 'payment_method': method,
                'amount': amount, 'bank_account_id': target if method == 'bank_transfer' else '',
                'bank_name_snapshot': fact['destination_name'] if method == 'bank_transfer' else ''}),
            (COLLECTIONS, collection, {'review_status': 'approved', 'payment_confirmed': True, 'payment_status': 'paid',
                'payment_method': method, 'amount': amount, 'cod_custody_amount': amount if method == 'cash' else '0.00',
                'bank_account_id': target if method == 'bank_transfer' else '', 'bank_name_snapshot': fact['destination_name'] if method == 'bank_transfer' else ''}),
            ('store_delivery_assignments', assignment, {'payment_review_status': 'approved', 'payment_confirmed': True,
                'payment_status': 'paid', 'collection_method': method, 'collection_amount': amount}),
            (RECEIPTS, receipt, {'review_status': 'approved'}),
        ):
            changed = await scoped[name].update_one({'_id': row['_id'], 'user_id': owner,
                **({'status': 'pending', 'revision': review.get('revision', 1)} if name == REVIEWS else {})},
                {'$set': {**meta, **patch}})
            if changed.matched_count != 1: fail('driver_payment_review_changed')
        await scoped.unified_orders.update_one({'_id': order['_id'], 'user_id': owner}, {'$set': {
            'store_delivery_payment_review_status': 'approved', 'store_delivery_payment_confirmed': True,
            'store_delivery_payment_status': 'paid', 'store_delivery_operational_event_id': fact_id}})
        audit(state, actor['id'], 'driver_payment_review_approved', None, fact, correction['reason'], POLICY, stamp)
        await write_state(scoped, owner, original, logical, state)
        result = {'state': 'operational_recorded', 'decision': 'approved', 'financial_source': 'operational',
            'assignment_id': assignment_id, 'request_id': str(payload.request_id), 'event_id': fact_id,
            'movement_id': fact['movement_id'], 'obligation_id': fact['obligation_id'], 'payment_method': method,
            'cash_location': fact['cash_location'], 'amount': amount, 'destination_name': fact['destination_name']}
        await scoped[EVENTS].insert_one({'_id': claim, 'user_id': owner, 'kind': 'claim', 'event_id': fact_id})
        await record(scoped, owner, key, actor['id'], 'review', payload, result, stamp, fact=fact)
        return result
    return await transact(db, owner, commit, authorize, operation='payment_finalization')


def install_correction_routes(router, db, current_user):
    @router.get('/{assignment_id}/correction-options')
    async def correction_options(assignment_id: str, user=Depends(current_user)):
        return await options(db, principal=user, assignment_id=assignment_id)

    @router.post('/{assignment_id}/correction')
    async def correct(assignment_id: str, payload: CorrectionInput, user=Depends(current_user)):
        return await save(db, principal=user, assignment_id=assignment_id, payload=payload)

    @router.post('/{assignment_id}/finalize')
    async def decide(assignment_id: str, payload: FinalizeInput, user=Depends(current_user)):
        return await finalize(db, principal=user, assignment_id=assignment_id, payload=payload)

    @router.get('/{assignment_id}/operation-status')
    async def operation_status(assignment_id: str, request_id: UUID, user=Depends(current_user)):
        actor, owner, _, _ = await access(db, user, assignment_id)
        key = operation_key(owner, actor['id'], assignment_id, request_id)
        result = await replay(db, owner, key)
        if result and result.get('event_id'):
            from operational_driver_review_report import validated_review_facts
            facts, _ = validated_review_facts(await read(db, owner))
            if not any(f['id'] == result['event_id'] for f in facts):
                fail('operational_driver_review_effect_conflict')
        return {'status': 'completed' if result else 'not_found',
            'operation': 'review' if result and result.get('decision') else 'correction',
            'request_id': str(request_id), 'assignment_id': assignment_id, 'result': result,
            'saved_correction': result.get('saved_correction') if result else None,
            'decision': result.get('decision') if result else None}
