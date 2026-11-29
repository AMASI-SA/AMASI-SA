"""Owner approval of uploaded statement evidence, without posting principal."""
from datetime import datetime
import re

from operational_balance_store import digest
from operational_statement_payment import PROVIDERS


APPROVALS = 'payment_proof_approvals'
RECONCILIATION = 'provider_statement_reconciliation'
APPROVAL_HASH_SCHEMA = 'operational_statement_payment_approval_v1'


def _instant(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result if result.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _document_binding(state, document):
    owner = state.get('owner_id')
    data = document.get('statement') if isinstance(document, dict) else None
    if (not isinstance(owner, str) or not owner or not isinstance(data, dict) or data.get('provider') not in PROVIDERS
            or document.get('owner_id') != owner or document.get('id') != document.get('_id')
            or not all(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value)
                       for value in (document.get('id'), document.get('content_hash'), data.get('file_hash')))
            or document['content_hash'] != digest(data) or _instant(document.get('uploaded_at')) is None):
        return None
    return {'statement_id': document['id'], 'owner_id': owner,
            'content_hash': document['content_hash'], 'file_hash': data['file_hash']}


def _approval_hash(state, document, actor, binding):
    """Bind source consent without depending on a financial review snapshot."""
    if (binding is None or not isinstance(actor, str) or not actor
            or _instant(state.get('started_at')) is None):
        return None
    return digest({'schema': APPROVAL_HASH_SCHEMA, 'document': binding,
        'uploaded_by': document.get('uploaded_by'), 'uploaded_at': document['uploaded_at'],
        'actor_id': actor, 'session_scope': digest([binding['owner_id'], actor]),
        'started_at': state['started_at']})


def payment_proof_approval(state, document, actor):
    """Validate source authority for the current owner and operational period.

    Calculation callers must also require approved_at <= their as_of. This
    read-only capability view does not backdate a later owner decision.
    """
    owner = state.get('owner_id')
    binding = _document_binding(state, document)
    approval_hash = _approval_hash(state, document, actor, binding)
    required = not isinstance(document, dict) or document.get('uploaded_by') != owner
    approved = False
    if binding is not None:
        approved = not required
        reconciliation = state.get(RECONCILIATION)
        approvals = reconciliation.get(APPROVALS, {}) if isinstance(reconciliation, dict) else {}
        record = approvals.get(binding['statement_id']) if isinstance(approvals, dict) else None
        if required and isinstance(record, dict):
            at = _instant(record.get('approved_at'))
            started = _instant(state.get('started_at'))
            approved = (all(record.get(key) == value for key, value in binding.items())
                and record.get('approved_by') == owner
                and bool(state.get('started_at')) and record.get('started_at') == state['started_at']
                and started is not None and at is not None and at >= max(started, _instant(document['uploaded_at']))
                # Existing approvals predate the source token. New approvals
                # also retain it so later uploader/date changes cannot replay.
                and ('approval_hash' not in record
                     or record['approval_hash'] == _approval_hash(state, document, owner, binding)))
    return {'required': required, 'approved': bool(approved),
            'allowed': bool(binding is not None and actor == owner),
            'document_hash': binding['content_hash'] if binding is not None else None,
            'approval_hash': approval_hash}


async def _owner_access(db, owner, actor):
    from operational_balance_access import fresh_identity
    from operational_balance_store import fail
    from operational_provider_statement_reconciliation import _access

    fresh, fresh_owner = await fresh_identity(db, {'id': actor}, owner)
    if actor != owner or fresh_owner != owner or fresh.get('role') != 'owner':
        fail('provider_statement_payment_proof_owner_required', 'اعتماد إثبات أصل المدفوع متاح للمالك فقط', 403)
    _, _, confirmable = await _access(db, owner, actor)
    return confirmable


async def approve_payment_proof(db, owner, actor, statement_id, payload, *, clock=None):
    """Save the owner's source approval in the ordinary CAS, never calculate balances."""
    from operational_balance_service import active_gate
    from operational_balance_store import audit, fail, mutate, now, remember, replay
    from operational_provider_statement_reconciliation import (
        _bind_provider, _document, review,
    )

    confirmable = await _owner_access(db, owner, actor)
    if payload.get('expected_session_scope') != digest([owner, actor]):
        fail('operational_actor_scope_changed', 'تغير الحساب؛ أعد قراءة المطابقة', 409)
    document = await _document(db, owner, statement_id, confirmable)
    await _bind_provider(db, owner, actor, document['statement']['provider'])
    action = 'provider_statement_payment_proof_approval:' + actor
    request = {**payload, 'statement_id': statement_id}
    stamp = clock or now()
    expected = {}

    async def apply(current):
        allowed = await _owner_access(db, owner, actor)
        await active_gate(db, owner, current)
        if current.get('started_at') != payload.get('expected_started_at'):
            fail('provider_statement_period_changed', 'تغيرت فترة الأرصدة؛ أعد قراءة الكشف', 409)
        fresh = await _document(db, owner, statement_id, allowed)
        binding = _document_binding(current, fresh)
        if binding is None:
            fail('provider_statement_evidence_invalid', 'تعذر التحقق من أصل الكشف المحفوظ', 409)
        authority = payment_proof_approval(current, fresh, actor)
        prior = replay(current, action, request)
        if prior is not None:
            if (any(prior.get(key) != value for key, value in binding.items())
                    or prior.get('started_at') != current['started_at']
                    or ('approval_hash' in prior and prior['approval_hash'] != authority['approval_hash'])
                    or not authority['approved']):
                fail('provider_statement_payment_proof_changed', 'تغير الكشف أو اعتماده؛ أعد قراءة المطابقة', 409)
            return {**prior, 'replayed': True}
        if authority['approval_hash'] is None or authority['approval_hash'] != payload.get('preview_hash'):
            fail('provider_statement_preview_stale', 'تغير أصل الكشف أو جلسة اعتماده؛ أعد قراءة الكشف', 409)
        approved_at = _instant(stamp)
        if approved_at is None or approved_at < _instant(fresh['uploaded_at']):
            fail('provider_statement_payment_proof_date_invalid', 'تاريخ اعتماد الكشف غير صالح', 422)
        expected.update(binding=binding, approval_hash=authority['approval_hash'])
        record = {**binding, 'approved_by': actor, 'approved_at': stamp,
                  'started_at': current['started_at'], 'approval_hash': authority['approval_hash']}
        current.setdefault(RECONCILIATION, {}).setdefault(APPROVALS, {})[statement_id] = record
        audit(current, actor, 'provider_statement_payment_proof_approved', None, record,
            'اعتماد أصل الكشف لإثبات حصة المنصة في احتساب لاحق؛ لا قيد دفع أو تحويل بنكي',
            'provider_statement', stamp)
        remember(current, action, request, record)
        return {**record, 'replayed': False}

    async def verify_sources(before, after):
        allowed = await _owner_access(db, owner, actor)
        fresh = await _document(db, owner, statement_id, allowed)
        if (_document_binding(before, fresh) != expected.get('binding')
                or payment_proof_approval(before, fresh, actor)['approval_hash'] != expected.get('approval_hash')):
            fail('provider_statement_payment_proof_changed', 'تغير أصل الكشف قبل الاعتماد؛ أعد المراجعة', 409)

    receipt = await mutate(db, owner, apply, before_commit=verify_sources)
    result = await review(db, owner, actor, statement_id)
    await _owner_access(db, owner, actor)
    result['replayed'] = receipt['replayed']
    return result
