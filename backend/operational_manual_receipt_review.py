"""Employee-authorized manual receipt decisions over the existing owner state.

Business evidence checks are advisory for this workflow. Authorization, tenant
isolation, an atomic audit trail and exactly-once saved money remain mandatory.
An unavailable monetary source is recorded as pending accounting, never guessed.
"""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from operational_balance_access import fresh_identity, normalized_policy, AccessPolicy, POLICY_FIELD
from operational_balance_store import STATES, digest, fail, logical_state, audit
from operational_driver_review_store import EVENTS, transact
from operational_salary_start import instant, RIYADH

POLICY = 'employee_manual_receipt_approval_v1'
REVIEWS = 'store_delivery_payment_reviews'
REVIEW_FIELDS = ('id', 'user_id', 'assignment_id', 'driver_id', 'order_id', 'order_number', 'amount', 'currency',
    'payment_method', 'bank_account_id', 'bank_name_snapshot', 'receipt_reference', 'receipt_url', 'status', 'revision',
    'submitted_at', 'financial_source', 'operational_event_id', 'manual_approval_event_id', 'accounting_posting_status',
    'accounting_posting_note', 'reviewed_by', 'reviewed_at', 'review_note', 'driver_name_snapshot', 'bank_financial_source')


class ReceiptDecisionInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    decision: Literal['approved', 'rejected']
    note: str = Field(default='', max_length=1000)
    destination_financial_id: str | None = Field(default=None, max_length=256)
    settlement_reference: str | None = Field(default=None, max_length=256)
    pos_reviewed_amount: str | None = Field(default=None, max_length=64)
    expected_financial_source: Any = None
    expected_review_revision: Any = None
    expected_session_scope: Any = None


async def access(db, principal, *, expected_owner=None, assignment_id=None, **ignored):
    try:
        actor, owner = await fresh_identity(db, principal, expected_owner)
    except HTTPException as error:
        if not isinstance(error.detail, dict) or error.detail.get('code') != 'operational_owner_missing':
            raise
        identity = principal.get('_mobile_actor_id') or principal.get('id')
        actor = await db.users.find_one({'id': identity}, {'_id': 0})
        query = {'account_user_id': identity}
        hint = expected_owner or principal.get('_mobile_owner_id')
        if hint:
            query['user_id'] = hint
        employee = await db['mezan_employees_v2'].find_one(query, {'_id': 0, 'user_id': 1}) or {}
        owner = employee.get('user_id')
        if not owner or expected_owner is not None and owner != expected_owner:
            raise error
        owner_user = await db.users.find_one({'id': owner}, {'_id': 0})
        if (not owner_user or owner_user.get('role') != 'owner' or owner_user.get('disabled')
                or owner_user.get('is_active') is False or owner_user.get('deleted_at')):
            fail('operational_owner_inactive', status=403)
    saved_policy = normalized_policy(actor.get(POLICY_FIELD), owner=owner)
    denied = set(actor.get('denied_permissions') or [])
    extras = set(actor.get('extra_permissions') or [])
    permitted = (saved_policy['enabled'] and 'courier.review' in saved_policy['operations']
        or actor.get('role') in {'owner', 'admin', 'accountant'}
        or 'store_delivery.payments.review' in extras or 'app.action.couriers.payment_review' in extras)
    if not permitted and principal.get('_mobile_actor_id') == actor['id']:
        from mobile_app_permissions import find_mobile_app_access, effective_mobile_app_permissions
        current = await find_mobile_app_access(db, owner_user_id=owner, user_id=actor['id'])
        permitted = 'app.action.couriers.payment_review' in effective_mobile_app_permissions(current)
    if not permitted or denied.intersection({'store_delivery.payments.review', 'app.action.couriers.payment_review'}):
        fail('accountant_permission_required', 'ليست لديك صلاحية اعتماد إيصالات الموصلين', 403)
    policy = AccessPolicy(actor=actor, owner_id=owner, owner_override=actor.get('role') == 'owner',
        enabled=True, version=saved_policy['version'], operations=('courier.review',), resources=[])
    review = None
    if assignment_id:
        review = await db[REVIEWS].find_one({'user_id': owner, 'assignment_id': assignment_id},
                                          {key: 1 for key in REVIEW_FIELDS})
        if not review:
            fail('driver_payment_review_required', 'الإيصال غير موجود ضمن هذه المؤسسة', 404)
    return actor, owner, policy, review


async def uses_manual_workflow(db, *, principal, assignment_id):
    """Select operational receipt handling without reading the monetary body.

    A receipt already bound to operational accounting keeps its manual path
    through a phase/setup change. Unrelated native-v2 receipts retain their
    established atomic journal and decision history.
    """
    _, owner, _, review = await access(db, principal, assignment_id=assignment_id)
    if (review.get('bank_financial_source') == 'operational' or review.get('financial_source') == 'operational'
            or review.get('manual_approval_event_id')):
        return True
    state = await db[STATES].find_one({'_id': owner, 'owner_id': owner}, {'_id': 0, 'status': 1}) or {}
    control = await db.mz2_atomic_owners.find_one({'_id': owner}, {'_id': 0, 'ledger_backend_state': 1}) or {}
    settings = await db.settings.find_one({'user_id': owner}, {'_id': 0, 'mezan2_financial_cutover.status': 1}) or {}
    if (control.get('ledger_backend_state') == 'v2_active'
            or (settings.get('mezan2_financial_cutover') or {}).get('status') == 'active'):
        return False
    return state.get('status') == 'active'


def pos_identity(owner, state):
    binding = state.get('pos_receivable_binding') or {}
    if isinstance(binding, dict) and binding.get('owner_id') == owner and binding.get('id') and binding.get('currency') == 'SAR':
        return binding['id'], binding.get('name') or 'ذمة الشبكة'
    return digest([owner, 'operational-pos-receivable-v1']), 'ذمة الشبكة'


async def options(db, *, principal, assignment_id):
    actor, owner, policy, review = await access(db, principal, assignment_id=assignment_id)
    from operational_state_pages import read_view
    state = {}
    if review.get('payment_method') == 'card_terminal':
        try:
            state = await read_view(db, {'_id': owner, 'owner_id': owner},
                                    {'started_at': 1, 'pos_receivable_binding': 1}) or {}
        except HTTPException:
            # Setup/storage diagnostics are not business approval gates.
            state = {}
    bank = review.get('bank_account_id')
    name = review.get('bank_name_snapshot') or bank or 'البنك المسجل في الإيصال'
    pos, pos_name = pos_identity(owner, state)
    choice = {'id': 'receipt-confirmation:' + digest([owner, actor['id'], review.get('id'),
                assignment_id, review.get('revision', 1)]), 'option_type': 'receipt_confirmation',
        'amount': review.get('amount'), 'bank_account_id': bank, 'movement_date': None,
        'reference': 'اعتماد الإيصال بصلاحية الموظف دون مطابقة كشف البنك',
        'source_namespace': 'employee_manual_receipt_confirmation'}
    result = {'assignment_id': assignment_id, 'payment_method': review.get('payment_method'),
        'amount': review.get('amount'), 'financial_source': 'operational', 'approval_policy': POLICY,
        'manual_approval': True, 'can_approve': True, 'can_reject': True, 'blocker': None,
        'expected_review_revision': review.get('revision', 1), 'session_scope': digest([owner, actor['id']]),
        'started_at': state.get('started_at'), 'bank_match_required': False,
        'bank_account_id': bank, 'bank_name_snapshot': name,
        'banks': [{'id': bank, 'name': name, 'account_type': 'bank', 'currency': 'SAR', 'status': 'active'}] if bank else [],
        'pos_receivables': [{'id': pos, 'display_name': pos_name, 'is_default': True}],
        'bank_movements': [choice] if review.get('payment_method') == 'bank_transfer' else [],
        'receipt_confirmation_option': choice if review.get('payment_method') == 'bank_transfer' else None,
        'can_configure_pos': False, 'can_select_bank_movement': False,
        'note': 'اعتماد يدوي بصلاحية الموظف. مطابقة كشف البنك وإعدادات حساب الشبكة ليست شرطًا للاعتماد.'}
    # Decisions do not inherit access to a bank statement or other account.
    await access(db, principal, expected_owner=owner, assignment_id=assignment_id)
    return result


def _money(value):
    try:
        if value is None or isinstance(value, bool):
            return None
        number = Decimal(str(value))
        if not number.is_finite() or number <= 0 or number != number.quantize(Decimal('.01')):
            return None
        return format(number, '.2f')
    except (ValueError, TypeError, ArithmeticError):
        return None


def _release(state, review, fact):
    from operational_driver_responsibility import PREFIX, seal, release_for_approval
    key = PREFIX + review['assignment_id']
    row = state.get('engine', {}).get('obligations', {}).get(key)
    if not isinstance(row, dict) or row.get('party_type') != 'store_driver' or row.get('party_id') != review.get('driver_id'):
        return
    try:
        release_for_approval(state, key, fact)
        return
    except HTTPException:
        # A manual employee decision does not wait for legacy source proof.
        # Preserve that original source; record the explicit override instead.
        pass
    source = row.get('responsibility_source') or {}
    if source.get('owner_id') != state.get('owner_id') or source.get('assignment_id') != review['assignment_id']:
        return
    try:
        before = Decimal(str(row['confirmed']))
        if not before.is_finite() or before < 0 or row.get('currency') != 'SAR':
            return
        allocated = sum((Decimal(a['amount']) for m in state.get('movements', []) for a in m.get('allocations', [])
                         if a.get('obligation_id') == key), Decimal(0))
        released = min(Decimal(fact['amount']), max(before - allocated, Decimal(0)))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return
    after = before - released
    release = {'policy': POLICY, 'event_id': fact['id'], 'approved_by': fact['approved_by'],
        'approved_at': fact['approved_at'], 'before_confirmed': format(before, '.2f'),
        'released_amount': format(released, '.2f'), 'after_confirmed': format(after, '.2f'),
        'prior_record_hash': digest(row)}
    row.update(confirmed=release['after_confirmed'], responsibility_status='released' if after <= allocated else 'pending',
               manual_review_release=release)
    row['responsibility_seal'] = seal(row)
    fact['responsibility_id'] = key


def release_valid(state, fact):
    if fact.get('approval_policy') != POLICY:
        return False
    key = fact.get('responsibility_id')
    if key is None:
        return True
    from operational_driver_responsibility import seal
    row = state.get('engine', {}).get('obligations', {}).get(key) or {}
    release = row.get('manual_review_release') or {}
    if not release:
        from operational_driver_responsibility import approval_release_valid
        original = {k: v for k, v in fact.items() if k != 'approval_policy'}
        return approval_release_valid(state, original)
    try:
        amounts_match = (Decimal(release['before_confirmed']) == Decimal(release['released_amount']) + Decimal(release['after_confirmed'])
            and Decimal('0.00') <= Decimal(release['released_amount']) <= Decimal(fact['amount'])
            and Decimal(release['after_confirmed']) >= 0)
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False
    return (row.get('responsibility_seal') == seal(row) and release.get('policy') == POLICY
        and amounts_match and row.get('party_id') == fact.get('driver_id') and row.get('currency') == fact.get('currency')
        and release.get('event_id') == fact['id'] and release.get('approved_by') == fact.get('approved_by')
        and release.get('approved_at') == fact.get('approved_at') and row.get('confirmed') == release.get('after_confirmed'))


async def _post(scoped, owner, actor, review, collection, assignment, receipt, key, stamp):
    from operational_driver_payment_review import financial_source, _encode_review_state
    from operational_state_pages import PAGED, prepare as prepare_paged
    from operational_balance_archive import unpack_financial_snapshot
    from operational_balance_store import MAX_STATE_BYTES
    if await financial_source(scoped, owner) != 'operational':
        return None, 'financial_phase_unavailable'
    original = await scoped[STATES].find_one({'_id': owner, 'owner_id': owner})
    if not original or original.get('status') != 'active':
        return None, 'operational_state_unavailable'
    value = _money(review.get('amount'))
    method = review.get('payment_method')
    if not value or review.get('currency', 'SAR') != 'SAR' or method not in {'bank_transfer', 'card_terminal'}:
        return None, 'saved_amount_or_method_requires_accounting'
    if not review.get('driver_id') or not (review.get('order_id') or assignment.get('order_id')):
        return None, 'saved_financial_identity_requires_accounting'
    before = await logical_state(scoped, owner, original)
    # Validate history without embedding an archived audit back into the owner
    # head. Keep the existing compact representation just like the strict writer.
    state = deepcopy(before if PAGED in original else unpack_financial_snapshot(original))
    oid = str(review.get('order_id') or assignment['order_id'])
    if any(row.get('order_id') == oid for row in state.get('driver_payment_review_facts', {}).values()) or any(
            row.get('direction') == 'incoming' and str(row.get('order_id')) == oid for row in state.get('movements', [])):
        return None, 'existing_order_effect_requires_accounting'
    bank = review.get('bank_account_id') or collection.get('bank_account_id')
    if method == 'bank_transfer' and not bank:
        return None, 'saved_receiving_bank_requires_accounting'
    target, name = (bank, review.get('bank_name_snapshot') or collection.get('bank_name_snapshot') or bank) if method == 'bank_transfer' else pos_identity(owner, state)
    revision = review.get('revision', 1)
    content = bytes(receipt.get('content') or b'')
    receipt_hash = sha256(content).hexdigest() if content else None
    fact = {'id': key, 'approval_policy': POLICY, 'financial_source': 'operational',
        'review_id': review.get('id') or review['assignment_id'], 'review_revision': revision,
        'assignment_id': review['assignment_id'], 'order_id': oid,
        'order_number': review.get('order_number') or assignment.get('order_number') or oid,
        'driver_id': review['driver_id'], 'source_collection_id': collection.get('id'), 'payment_method': method,
        'amount': value, 'currency': 'SAR', 'destination_id': target,
        'destination_type': 'bank' if method == 'bank_transfer' else 'pos_receivable', 'destination_name': name,
        'receipt_reference': review.get('receipt_reference'), 'receipt_hash': receipt_hash,
        'collection_at': collection.get('collected_at') or review.get('submitted_at'),
        'delivered_at': assignment.get('delivered_at') or collection.get('collected_at') or review.get('submitted_at'),
        'approved_at': stamp, 'approved_by': actor, 'movement_id': None, 'obligation_id': None,
        'bank_movement_id': None, 'bank_movement_date': None, 'transaction_reference': None,
        'approval_basis': 'employee_manual_attestation', 'bank_reconciliation_status': 'unmatched',
        'source_namespace': 'store_delivery_payment_reviews', 'source_record_id': review.get('id') or review['assignment_id'],
        'source_revision': digest([owner, POLICY, review.get('id'), revision, review.get('amount'), receipt_hash])}
    day = instant(stamp).astimezone(RIYADH).date().isoformat()
    if method == 'bank_transfer':
        fact['movement_id'] = 'driver-review:' + key
        state.setdefault('movements', []).append({'id': fact['movement_id'], 'request_id': fact['movement_id'],
            'party_type': 'bank', 'party_id': target, 'bank_kind': 'bank', 'bank_id': target, 'bank_name': name,
            'name': name, 'currency': 'SAR', 'amount': value, 'direction': 'incoming', 'kind': 'collection',
            'allocations': [], 'actual_fee_amount': '0.00', 'actor_id': actor, 'occurred_at': stamp,
            'business_date': day, 'source': 'operational_driver_review', 'order_id': oid,
            'order_number': fact['order_number'], 'reference': None, 'receipt_hash': receipt_hash,
            'driver_review_event_id': key, 'approval_policy': POLICY, 'bank_reconciliation_status': 'unmatched'})
    else:
        fact['obligation_id'] = 'pos:driver-review:' + key
        state.setdefault('engine', {}).setdefault('obligations', {})[fact['obligation_id']] = {
            'id': fact['obligation_id'], 'kind': 'driver_payment_review', 'party_type': 'pos_receivable',
            'party_id': target, 'name': name, 'currency': 'SAR', 'direction': 'receivable', 'expected': '0.00',
            'confirmed': value, 'business_date': day, 'order_id': oid, 'order_number': fact['order_number'],
            'driver_review_event_id': key}
    _release(state, review, fact)
    fact['seal'] = digest(fact)
    state.setdefault('driver_payment_review_facts', {})[key] = fact
    audit(state, actor, POLICY, None, fact, 'اعتماد يدوي بصلاحية الموظف', 'operational_driver_review', stamp)
    old_revision = original['revision']
    state['revision'] = old_revision + 1
    if PAGED in original:
        encoded, pages = prepare_paged(owner, original, before, state, MAX_STATE_BYTES)
        await scoped.stage_storage_pages(pages)
    else:
        encoded = _encode_review_state(original, state)
    changed = await scoped[STATES].replace_one({'_id': owner, 'owner_id': owner, 'revision': old_revision}, encoded)
    if changed.matched_count != 1:
        fail('operational_concurrent_change')
    return fact, None


async def approve(db, *, principal, assignment_id, note='', clock=None):
    actor, owner, _, saved_review = await access(db, principal, assignment_id=assignment_id)
    if saved_review.get('status') == 'pending' and saved_review.get('saved_correction'):
        fail('driver_payment_saved_correction_finalize_required',
             'احفظ وراجع تصحيح طريقة الدفع من نافذته المخصصة لتسجيل الأثر مرة واحدة', 409)
    if saved_review.get('status') == 'approved':
        # An acknowledgement retry is a fresh authorized read, not another
        # monetary owner lock or archive scan after a lost mobile response.
        key = saved_review.get('manual_approval_event_id')
        prior = await db[EVENTS].find_one({'user_id': owner, '_id': key}) if key else None
        if prior and prior.get('seal') == decision_seal(prior):
            return deepcopy(prior['result'])
        return {'decision': 'approved', 'state': 'already_approved',
            'financial_source': saved_review.get('financial_source'),
            'event_id': saved_review.get('operational_event_id'), 'review_id': saved_review.get('id')}
    from operational_driver_payment_review import now
    stamp = clock or now()
    async def authorize(database):
        await access(database, principal, expected_owner=owner, assignment_id=assignment_id)

    async def commit(scoped):
        _, _, _, review = await access(scoped, principal, expected_owner=owner, assignment_id=assignment_id)
        revision = review.get('revision', 1)
        key = digest([owner, POLICY, review.get('id') or assignment_id, revision])
        prior = await scoped[EVENTS].find_one({'user_id': owner, '_id': key})
        if prior:
            return deepcopy(prior['result'])
        if review.get('status') == 'approved':
            return {'decision': 'approved', 'state': 'already_approved', 'financial_source': review.get('financial_source'),
                'event_id': review.get('operational_event_id') or review.get('manual_approval_event_id'),
                'review_id': review.get('id'), 'accounting_posting_status': review.get('accounting_posting_status', 'previously_recorded')}
        assignment = await scoped.store_delivery_assignments.find_one({'user_id': owner, 'id': assignment_id}, {'_id': 1}) or {}
        collection = await scoped.store_delivery_collections.find_one({'user_id': owner, 'assignment_id': assignment_id}, {'_id': 1}) or {}
        receipt = await scoped.store_delivery_receipts.find_one({'user_id': owner, 'assignment_id': assignment_id,
                                                               'token': review.get('receipt_reference')}, {'_id': 1}) or {}
        # The acknowledgement capability cannot read/replace the financial
        # state or receipt bytes. The durable job is committed with the decision
        # before replying; no fire-and-forget-only monetary work is accepted.
        meta = {'financial_source': 'manual', 'operational_event_id': None,
            'operational_review_revision': revision, 'operational_approval_status': 'approved',
            'reviewed_at': stamp, 'reviewed_by': actor['id'], 'manual_approval_policy': POLICY,
            'manual_approval_event_id': key, 'accounting_posting_status': 'queued', 'accounting_posting_note': None}
        for name, row, extra in [
            (REVIEWS, review, {'status': 'approved', 'review_note': 'اعتماد يدوي بصلاحية الموظف.' +
                (' ' + note if note and note not in {'تمت المطابقة', 'تمت مطابقة إيصال التحويل مع حركة البنك الواردة.'} else '')}),
            ('store_delivery_collections', collection, {'review_status': 'approved', 'payment_confirmed': True, 'payment_status': 'paid'}),
            ('store_delivery_assignments', assignment, {'payment_review_status': 'approved', 'payment_confirmed': True,
                'payment_status': 'paid', 'payment_reviewed_at': stamp, 'payment_reviewed_by': actor['id']}),
            ('store_delivery_receipts', receipt, {'review_status': 'approved'}),
        ]:
            if row.get('_id') is not None:
                await scoped[name].update_one({'_id': row['_id'], 'user_id': owner}, {'$set': {**meta, **extra}})
        if review.get('order_number'):
            order = await scoped.unified_orders.find_one({'user_id': owner, 'order_number': review['order_number']}, {'_id': 1})
            if order:
                await scoped.unified_orders.update_one({'_id': order['_id'], 'user_id': owner}, {'$set': {
                    'store_delivery_payment_review_status': 'approved', 'store_delivery_payment_confirmed': True,
                    'store_delivery_payment_status': 'paid', 'store_delivery_operational_event_id': None}})
        result = {'decision': 'approved', 'state': 'manually_approved',
            'financial_source': 'manual', 'event_id': key, 'review_id': review.get('id')}
        decision = {'_id': key, 'user_id': owner, 'kind': 'decision', 'decision': 'approved', 'approval_policy': POLICY,
            'actor_id': actor['id'], 'at': stamp, 'note': note, 'review_snapshot': review,
            'fact': None, 'posting_status': 'queued', 'result': result}
        decision['seal'] = decision_seal(decision)
        await scoped[EVENTS].insert_one(decision)
        return result
    return await transact(db, owner, commit, authorize, operation='manual_review')


def decision_seal(row):
    return digest({k: v for k, v in row.items() if k not in
        {'_id', 'seal', 'fact', 'posting_status', 'posting_note', 'posting_result', 'posted_at'}})


async def process_one(db, *, owner, event_id):
    """Resume one saved decision, with the same owner transaction and CAS."""
    async def authorized(database):
        row = await database[EVENTS].find_one({'user_id': owner, '_id': event_id})
        if (not row or row.get('approval_policy') != POLICY or row.get('decision') != 'approved'
                or row.get('seal') != decision_seal(row)):
            fail('manual_receipt_job_invalid')

    async def commit(scoped):
        job = await scoped[EVENTS].find_one({'user_id': owner, '_id': event_id})
        if job.get('posting_status') != 'queued':
            return job.get('posting_result') or {'status': job.get('posting_status')}
        review = await scoped[REVIEWS].find_one({'user_id': owner, 'assignment_id': job['review_snapshot']['assignment_id']})
        snapshot = job['review_snapshot']
        # Post the immutable decision-time amount and destination, not a later
        # mutable request or a different employee's current assignment.
        assignment = await scoped.store_delivery_assignments.find_one({'user_id': owner, 'id': snapshot['assignment_id']}) or {}
        collection = await scoped.store_delivery_collections.find_one({'user_id': owner, 'assignment_id': snapshot['assignment_id']}) or {}
        receipt = await scoped.store_delivery_receipts.find_one({'user_id': owner, 'assignment_id': snapshot['assignment_id'],
                                                               'token': snapshot.get('receipt_reference')}) or {}
        try:
            fact, issue = await _post(scoped, owner, job['actor_id'], snapshot, collection, assignment, receipt, event_id, job['at'])
        except HTTPException as error:
            if not isinstance(error.detail, dict) or error.detail.get('code') in {
                    'operational_driver_review_capability_denied', 'operational_concurrent_change'}:
                raise
            fact, issue = None, error.detail.get('code') or 'accounting_processing_pending'
        status = 'posted' if fact else 'pending_accounting'
        result = {'status': status, 'event_id': event_id,
            'movement_id': fact.get('movement_id') if fact else None,
            'obligation_id': fact.get('obligation_id') if fact else None}
        meta = {'financial_source': 'operational' if fact else 'manual', 'operational_event_id': event_id if fact else None,
            'accounting_posting_status': status, 'accounting_posting_note': issue}
        for name, row in ((REVIEWS, review or {}), ('store_delivery_collections', collection),
                          ('store_delivery_assignments', assignment), ('store_delivery_receipts', receipt)):
            if row.get('_id') is not None:
                await scoped[name].update_one({'user_id': owner, '_id': row['_id']}, {'$set': meta})
        if snapshot.get('order_number') and fact:
            order = await scoped.unified_orders.find_one({'user_id': owner, 'order_number': snapshot['order_number']}, {'_id': 1})
            if order:
                await scoped.unified_orders.update_one({'user_id': owner, '_id': order['_id']},
                    {'$set': {'store_delivery_operational_event_id': event_id}})
        await scoped[EVENTS].update_one({'user_id': owner, '_id': event_id}, {'$set': {
            'posting_status': status, 'posting_note': issue, 'posting_result': result, 'fact': fact,
            'posted_at': __import__('operational_driver_payment_review').now()}})
        return result
    return await transact(db, owner, commit, authorized, operation='manual_post')
