"""Consistent read-only preview and CAS-save of owner no-attempt evidence."""
import asyncio

from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern

from operational_balance_archive import ArchiveError, SNAPSHOT, unpack_financial_snapshot
from operational_balance_service import active_gate
from operational_balance_store import audit, digest, fail, initial, mutate, now, remember, replay
from operational_cancelled_delivery_review import PREFIX, APPLIED, check, read_evidence, record
from operational_completed_shipping_sources import _values
from operational_delivery_confirmation_service import _owner, _scope
from operational_delivery_confirmation_sources import ORDER_FIELDS, _read
from operational_financial_activity_runtime import prepare_in_thread
from operational_state_pages import read_view
from operational_supplier_invoice_preview import SnapshotReads

MESSAGE = 'تغير مصدر الطلب أو توجد أدلة إسناد أو توصيل أو مبالغ؛ طابقها قبل تصحيح الحالة.'


def _proposal(state, source, evidence, payload, owner, actor, stamp):
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid = str(raw.get('id') or '')
    saved = state.get('engine', {}).get('facts', {}).get(PREFIX + oid)
    basis = check(state, source, evidence, as_of=stamp, saved=saved)
    result = {'session_scope': digest([owner, actor]), 'revision': state['revision'],
        'order_id': basis['order_id'], 'order_number': basis['order_number'],
        'can_confirm': saved is None, 'already_saved': saved is not None,
        'financial_effect': 'none', 'native_history_preserved': True,
        'pending_reconciliation': APPLIED + oid not in state.get('engine', {}).get('facts', {})}
    result['preview_hash'] = digest([owner, actor, state['revision'], basis, evidence, payload['reason'], result])
    return result, basis


async def _snapshot(db, owner, actor, payload, stamp):
    async with await db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern('snapshot')):
            scoped = SnapshotReads(db, owner, session)
            stored = await read_view(scoped, {'_id': owner, 'owner_id': owner}, {
                'owner_id': 1, 'revision': 1, 'status': 1, 'started_at': 1,
                'movements': 1, 'engine.facts': 1, 'engine.obligations': 1,
                'engine.delivery_register': 1, SNAPSHOT: 1}) or initial(owner)
            state = await prepare_in_thread(unpack_financial_snapshot, stored,
                selected={'facts', 'obligations', 'delivery_register'})
            await active_gate(scoped, owner, state)
            numbers = _values(payload['order_number'])
            fields = {**ORDER_FIELDS, '_id': 0, 'salla_first_delivered': 1}
            sources = await _read(scoped, owner, 'unified_orders', {'$or': [
                {key: {'$in': numbers}} for key in ('order_number',
                    'raw_by_source.salla_direct.reference_id', 'raw_by_source.salla_direct.order_number')]}, fields, 2)
            if len(sources) != 1:
                raise ValueError('non_delivery_review_order_identity_invalid')
            source = sources[0]
            raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
            oid = str(raw.get('id') or '')
            if not oid or str(raw.get('reference_id') or raw.get('order_number') or '') != payload['order_number']:
                raise ValueError('non_delivery_review_order_identity_invalid')
            matches = await _read(scoped, owner, 'unified_orders',
                {'raw_by_source.salla_direct.id': {'$in': _values(oid)}}, fields, 2)
            if matches != [source]:
                raise ValueError('non_delivery_review_order_identity_invalid')
            evidence = await read_evidence(scoped, owner, [{'order_id': oid, 'order_number': payload['order_number']}])
            proposal, basis = await prepare_in_thread(_proposal, state, source, evidence,
                payload, owner, actor, stamp)
            return state, proposal, basis


async def _preview(db, owner, actor, payload, stamp):
    try:
        return await asyncio.wait_for(_snapshot(db, owner, actor, payload, stamp), timeout=30)
    except (asyncio.TimeoutError, PyMongoError, ArchiveError):
        fail('non_delivery_review_snapshot_unavailable', 'تعذرت قراءة لقطة متسقة للطلب؛ أعد المحاولة.', 503)
    except (ValueError, KeyError, TypeError, ArithmeticError) as error:
        code = str(error)
        fail(code if code.startswith('non_delivery_review_') else 'non_delivery_review_source_invalid', MESSAGE)


async def preview(db, owner, actor, payload, *, clock=None):
    _scope(owner, actor, payload)
    await _owner(db, owner, actor)
    state, proposal, _ = await _preview(db, owner, actor, payload, clock or now())
    await active_gate(db, owner, state)
    await _owner(db, owner, actor)
    return proposal


async def confirm(db, owner, actor, payload, *, clock=None):
    _scope(owner, actor, payload)
    await _owner(db, owner, actor)
    if payload.get('no_attempt_fee_cash_or_remittance') is not True:
        fail('non_delivery_review_explicit_confirmation_required', 'أكد عدم بدء التوصيل وعدم استحقاق أجرة أو تحصيل أو توريد.', 422)
    stamp, action = clock or now(), 'owner_cancelled_non_delivery:' + actor

    async def apply(state):
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        old = replay(state, action, payload)
        if old is not None:
            return old
        snapshot, proposal, basis = await _preview(db, owner, actor, payload, stamp)
        if snapshot['revision'] != state['revision']:
            fail('non_delivery_review_preview_stale', MESSAGE)
        if proposal['already_saved']:
            return {'ok': True, 'session_scope': proposal['session_scope'],
                'order_id': basis['order_id'], 'order_number': basis['order_number'], 'financial_effect': 'none',
                'already_saved': True, 'pending_reconciliation': proposal['pending_reconciliation']}
        if not proposal['can_confirm'] or proposal['preview_hash'] != payload['expected_preview_hash']:
            fail('non_delivery_review_preview_stale', MESSAGE)
        value = await prepare_in_thread(record, state, basis,
            actor=actor, stamp=stamp, reason=payload['reason'])
        facts = state.setdefault('engine', {}).setdefault('facts', {})
        if PREFIX + value['order_id'] in facts:
            fail('non_delivery_review_saved_conflict', MESSAGE)
        facts[PREFIX + value['order_id']] = value
        audit(state, actor, 'owner_cancelled_non_delivery', None, value,
            payload['reason'], 'owner_cancelled_non_delivery', stamp)
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        response = {'ok': True, 'session_scope': proposal['session_scope'],
            'order_id': basis['order_id'], 'order_number': basis['order_number'],
            'financial_effect': 'none', 'pending_reconciliation': True}
        remember(state, action, payload, response)
        return response

    return await mutate(db, owner, apply)
