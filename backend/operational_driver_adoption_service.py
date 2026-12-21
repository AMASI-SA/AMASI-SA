"""Bounded owner review of missing historical driver identities and fees.

Confirmation saves a separate evidence fact only. It cannot write native driver
actions, customer cash, openings or fees. Normal reconciliation revalidates it.
"""
import asyncio
from collections import Counter
from decimal import Decimal

from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern

from operational_balance_archive import ArchiveError, SNAPSHOT, unpack_financial_snapshot
from operational_balance_service import active_gate
from operational_balance_store import audit, check_authorization, digest, fail, initial, mutate, now, remember, replay
from operational_completed_shipping_admission import build_review_index
from operational_completed_shipping_sources import _values
from operational_delivery_confirmation_service import _owner, _scope
from operational_delivery_confirmation_sources import ORDER_FIELDS, _read
from operational_driver_delivery_adoption import PREFIX, APPLIED, candidate, record, validated
from operational_driver_cash_adoption import (PREFIX as CASH_PREFIX, APPLIED as CASH_APPLIED, SCHEMA as CASH_SCHEMA,
    candidate as cash_candidate, record as cash_record, validated as validated_cash)
from operational_financial_activity_runtime import prepare_in_thread
from operational_state_pages import read_view
from operational_supplier_invoice_preview import SnapshotReads

MESSAGE = 'تغيرت أدلة التوصيل أو الإسناد أو السداد؛ طابق المصدر وأعد المعاينة.'


def _proposal(state, sources, drivers, assignments, earnings, collections, payload, owner, actor, stamp):
    numbers = payload['order_numbers']
    if (not isinstance(numbers, list) or not 1 <= len(numbers) <= 50
            or len(set(numbers)) != len(numbers)):
        raise ValueError('driver_adoption_order_selection_invalid')
    if len(drivers) != 1 or drivers[0].get('id') != payload['driver_id']:
        raise ValueError('driver_adoption_driver_unavailable')
    cash_requests = payload.get('cash_collections') or []
    kind = payload.get('adoption_kind', 'missing_driver')
    if kind == 'existing_assignment' and cash_requests:
        raise ValueError('driver_adoption_cash_existing_assignment_review_required')
    if (not isinstance(cash_requests, list) or len(cash_requests) > 10
            or any(not isinstance(r, dict) for r in cash_requests)
            or len({r.get('order_number') for r in cash_requests}) != len(cash_requests)
            or any(r.get('order_number') not in numbers or r.get('physical_collection_confirmed') is not True
                or r.get('not_remitted') is not True for r in cash_requests)):
        raise ValueError('driver_adoption_cash_selection_invalid')
    raw_rows = [(row, (row.get('raw_by_source') or {}).get('salla_direct') or {}) for row in sources]
    id_counts = Counter(str(raw.get('id') or '') for _, raw in raw_rows)
    number_counts = Counter(str(raw.get('reference_id') or raw.get('order_number') or '') for _, raw in raw_rows)
    index = build_review_index(state)
    event = {'party_type': 'store_driver', 'party_id': payload['driver_id'], 'currency': 'SAR'}
    openings, payouts, _, _ = index.party_view(event)
    items, issues, values, contexts = [], [], [], {}
    for number in numbers:
        matches = [(row, raw) for row, raw in raw_rows
            if str(raw.get('reference_id') or raw.get('order_number') or '') == number]
        try:
            if len(matches) != 1:
                raise ValueError('driver_adoption_order_identity_mismatch')
            source, raw = matches[0]
            oid = str(raw.get('id') or '')
            if id_counts[oid] != 1 or number_counts[number] != 1:
                raise ValueError('driver_adoption_order_identity_mismatch')
            saved = state.get('engine', {}).get('facts', {}).get(PREFIX + oid)
            if saved is not None:
                saved = validated(saved, owner=owner, started_at=state['started_at'])
                if (saved['driver_id'], saved['amount'], saved['created_from'], saved.get('adoption_kind', 'missing_driver')) != (
                        payload['driver_id'], payload['amount'], payload['created_from'], kind):
                    raise ValueError('driver_adoption_saved_conflict')
                # A saved authority is immutable. Source divergence after saving
                # is shown by the ordinary collector, never silently reapproved.
                items.append({'order_id': oid, 'order_number': number, 'amount': saved['amount'],
                    'state': 'applied' if APPLIED + oid in state.get('engine', {}).get('facts', {}) else 'pending_reconciliation',
                    'order_created_at': saved['order_created_at'],
                    **({'assignment_id': saved['assignment_id']} if kind == 'existing_assignment' else {})})
                contexts[number] = (source, saved)
                continue
            value = candidate(state, source, drivers[0], amount=payload['amount'],
                created_from=payload['created_from'], as_of=stamp, assignments=assignments,
                earnings=earnings, collections=collections, review_index=index, adoption_kind=kind)
            values.append(value)
            contexts[number] = (source, value)
            payment = raw.get('payment') or {}
            method = payment.get('method') if isinstance(payment, dict) else None
            method = str(method or raw.get('payment_method') or '').lower()
            items.append({'order_id': oid, 'order_number': number, 'amount': value['amount'],
                'order_created_at': value['order_created_at'], 'state': 'available',
                **({'assignment_id': value['assignment_id']} if kind == 'existing_assignment' else {}),
                'payment_method': method, 'collection_review': 'independent_original_evidence_required'})
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            code = str(error)
            issues.append({'order_number': number, 'code': code if code.startswith('driver_adoption_') else 'driver_adoption_source_invalid',
                'message': MESSAGE})
    fee_count = len(values)
    fee_total = format(sum((Decimal(v['amount']) for v in values), Decimal(0)), '.2f')
    cash_items, cash_values = [], []
    for request in cash_requests:
        number = request['order_number']
        try:
            if number not in contexts:
                raise ValueError('driver_adoption_cash_delivery_conflict')
            source, delivery = contexts[number]
            oid = delivery['order_id']
            saved = state.get('engine', {}).get('facts', {}).get(CASH_PREFIX + oid)
            if saved is not None:
                saved = validated_cash(saved, owner=owner, started_at=state['started_at'])
                if (saved['driver_id'], saved['order_number'], saved['amount']) != (payload['driver_id'], number, request['amount']):
                    raise ValueError('driver_adoption_cash_saved_conflict')
                cash_items.append({'order_id': oid, 'order_number': number, 'amount': saved['amount'],
                    'confirmed_at': saved['confirmed_at'],
                    'state': 'applied' if CASH_APPLIED + oid in state.get('engine', {}).get('facts', {}) else 'pending_reconciliation'})
                continue
            value = cash_candidate(state, source, drivers[0], delivery, amount=request['amount'],
                assignments=assignments, earnings=earnings, collections=collections, review_index=index)
            cash_values.append(value)
            cash_items.append({'order_id': oid, 'order_number': number, 'amount': value['amount'], 'state': 'available'})
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            code = str(error)
            issues.append({'order_number': number,
                'code': code if code.startswith('driver_adoption_') else 'driver_adoption_cash_source_invalid', 'message': MESSAGE})
    values.extend(cash_values)
    result = {'session_scope': digest([owner, actor]), 'revision': state['revision'],
        'driver_id': drivers[0]['id'], 'driver_name': drivers[0]['name'],
        'created_from': payload['created_from'], 'amount': payload['amount'], 'currency': 'SAR',
        'adoption_kind': kind,
        'items': items, 'issues': issues, 'openings': openings, 'payouts': payouts,
        'new_count': fee_count, 'fee_total': fee_total,
        'can_confirm': bool(values and not issues), 'already_saved': not values and not issues,
        'cash_items': cash_items, 'cash_count': len(cash_values),
        'cash_effect': format(sum((Decimal(v['amount']) for v in cash_values), Decimal(0)), '.2f'),
        'cashbox_effect': '0.00', 'opening_change': '0.00',
        'collection_note': ('التحصيل الجديد يسجل عهدة على الموصل. يسجل توريده عند الاستلام الفعلي.' if cash_values else
            'هذه تحصيلات معتمدة سابقًا؛ رصيد حساب الموصل يخصم التوريدات المسجلة بعد اعتمادها.' if cash_requests else
            'اعتماد التوصيل والأجرة مستقل عن تحصيل العميل وتوريده. طابق أصل التوريد دون إنشاء إيصال مكرر.')}
    result['preview_hash'] = digest([result, values, drivers, assignments, earnings, collections])
    return result, values


async def _snapshot(db, owner, actor, payload, stamp):
    async with await db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern('snapshot')):
            scoped = SnapshotReads(db, owner, session)
            stored = await read_view(scoped, {'_id': owner, 'owner_id': owner},
                {'owner_id': 1, 'revision': 1, 'status': 1, 'started_at': 1, 'openings': 1,
                 'movements': 1, 'engine.facts': 1, 'engine.obligations': 1, SNAPSHOT: 1}) or initial(owner)
            state = await prepare_in_thread(unpack_financial_snapshot, stored, selected={'facts', 'obligations'})
            await active_gate(scoped, owner, state)
            numbers = [v for n in payload['order_numbers'] for v in _values(n)]
            sources = await _read(scoped, owner, 'unified_orders', {'$or': [
                {key: {'$in': numbers}} for key in ('order_number',
                    'raw_by_source.salla_direct.reference_id', 'raw_by_source.salla_direct.order_number')]}, ORDER_FIELDS, 100)
            ids = [v for r in sources for v in _values(str((r.get('raw_by_source') or {}).get('salla_direct', {}).get('id') or ''))]
            # Detect canonical identity collisions even outside selected numbers.
            if ids:
                by_id = await _read(scoped, owner, 'unified_orders',
                    {'raw_by_source.salla_direct.id': {'$in': ids}}, ORDER_FIELDS, 100)
                if len(by_id) != len(sources) or sorted(digest(r) for r in by_id) != sorted(digest(r) for r in sources):
                    raise ValueError('driver_adoption_order_identity_mismatch')
            drivers = await _read(scoped, owner, 'store_drivers', {'id': payload['driver_id']}, {'_id': 0}, 2)
            query = {'$or': [{'order_number': {'$in': numbers}}, {'order_id': {'$in': ids}}]}
            assignments = await _read(scoped, owner, 'store_delivery_assignments', query, {'_id': 0}, 5000)
            earnings = await _read(scoped, owner, 'store_delivery_driver_earnings', query, {'_id': 0}, 5000)
            collections = await _read(scoped, owner, 'store_delivery_collections', query, {'_id': 0}, 5000)
            result, values = await prepare_in_thread(_proposal, state, sources, drivers, assignments,
                earnings, collections, payload, owner, actor, stamp)
            return state, result, values


async def _preview(db, owner, actor, payload, stamp):
    try:
        return await asyncio.wait_for(_snapshot(db, owner, actor, payload, stamp), timeout=30)
    except asyncio.TimeoutError:
        fail('driver_adoption_snapshot_timeout', 'تعذرت معاينة التواصيل في الوقت المتاح؛ أعد المحاولة.', 503)
    except (PyMongoError, ArchiveError):
        fail('driver_adoption_snapshot_unavailable', 'تعذرت قراءة أدلة التواصيل من لقطة متسقة.', 503)
    except (ValueError, TypeError, KeyError, ArithmeticError) as error:
        code = str(error)
        fail(code if code.startswith('driver_adoption_') else 'driver_adoption_source_invalid', MESSAGE)


async def preview(db, owner, actor, payload, *, clock=None):
    _scope(owner, actor, payload)
    await _owner(db, owner, actor)
    state, result, _ = await _preview(db, owner, actor, payload, clock or now())
    await active_gate(db, owner, state)
    await _owner(db, owner, actor)
    return result


async def confirm(db, owner, actor, payload, *, clock=None):
    _scope(owner, actor, payload)
    await _owner(db, owner, actor)
    if payload.get('confirm_delivery_fee_and_previous_payments') is not True:
        fail('driver_adoption_confirmation_required', 'أكد الموصل الفعلي والأجرة ومطابقة الافتتاح والسدادات السابقة.', 422)
    stamp, action = clock or now(), 'owner_driver_delivery_adoption:' + actor

    async def apply(state):
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        old = replay(state, action, payload)
        if old is not None:
            return old
        snapshot, proposal, values = await _preview(db, owner, actor, payload, stamp)
        if snapshot['revision'] != state['revision']:
            fail('driver_adoption_preview_stale', MESSAGE)
        if proposal['already_saved']:
            return {'ok': True, 'session_scope': proposal['session_scope'], 'saved_count': len(proposal['items']),
                'pending_reconciliation': any(r['state'] != 'applied' for r in [*proposal['items'], *proposal['cash_items']])}
        if not proposal['can_confirm'] or proposal['preview_hash'] != payload['expected_preview_hash']:
            fail('driver_adoption_preview_stale', MESSAGE)
        for value in values:
            is_cash = value.get('schema') == CASH_SCHEMA
            if is_cash:
                saved = cash_record(state, value, state['engine']['facts'].get(PREFIX + value['order_id']),
                    actor=actor, confirmed_at=stamp, preview_hash=proposal['preview_hash'])
            else:
                saved = record(state, value, actor=actor, confirmed_at=stamp, preview_hash=proposal['preview_hash'])
            key = (CASH_PREFIX if is_cash else PREFIX) + value['order_id']
            if key in state.setdefault('engine', {}).setdefault('facts', {}):
                fail('driver_adoption_saved_conflict', MESSAGE)
            state['engine']['facts'][key] = saved
            audit_kind = 'owner_driver_cash_adoption' if is_cash else 'owner_driver_delivery_adoption'
            audit(state, actor, audit_kind, None, saved, payload['evidence_ref'], audit_kind, stamp)
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        response = {'ok': True, 'session_scope': proposal['session_scope'], 'saved_count': len(values),
            'cash_saved_count': proposal['cash_count'], 'delivery_saved_count': proposal['new_count'],
            'pending_reconciliation': True}
        remember(state, action, payload, response)
        return response

    # The save changes evidence only. A later source/native write is rechecked
    # by the ordinary collector before it can admit a fee or bind the register.
    return await mutate(db, owner, apply)
