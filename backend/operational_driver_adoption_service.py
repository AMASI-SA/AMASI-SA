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
    raw_rows = [(row, (row.get('raw_by_source') or {}).get('salla_direct') or {}) for row in sources]
    id_counts = Counter(str(raw.get('id') or '') for _, raw in raw_rows)
    number_counts = Counter(str(raw.get('reference_id') or raw.get('order_number') or '') for _, raw in raw_rows)
    index = build_review_index(state)
    event = {'party_type': 'store_driver', 'party_id': payload['driver_id'], 'currency': 'SAR'}
    openings, payouts, _, _ = index.party_view(event)
    items, issues, values = [], [], []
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
                if (saved['driver_id'], saved['amount'], saved['created_from']) != (
                        payload['driver_id'], payload['amount'], payload['created_from']):
                    raise ValueError('driver_adoption_saved_conflict')
                # A saved authority is immutable. Source divergence after saving
                # is shown by the ordinary collector, never silently reapproved.
                items.append({'order_id': oid, 'order_number': number, 'amount': saved['amount'],
                    'state': 'applied' if APPLIED + oid in state.get('engine', {}).get('facts', {}) else 'pending_reconciliation',
                    'order_created_at': saved['order_created_at']})
                continue
            value = candidate(state, source, drivers[0], amount=payload['amount'],
                created_from=payload['created_from'], as_of=stamp, assignments=assignments,
                earnings=earnings, collections=collections, review_index=index)
            values.append(value)
            payment = raw.get('payment') or {}
            method = payment.get('method') if isinstance(payment, dict) else None
            method = str(method or raw.get('payment_method') or '').lower()
            items.append({'order_id': oid, 'order_number': number, 'amount': value['amount'],
                'order_created_at': value['order_created_at'], 'state': 'available',
                'payment_method': method, 'collection_review': 'independent_original_evidence_required'})
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            code = str(error)
            issues.append({'order_number': number, 'code': code if code.startswith('driver_adoption_') else 'driver_adoption_source_invalid',
                'message': MESSAGE})
    result = {'session_scope': digest([owner, actor]), 'revision': state['revision'],
        'driver_id': drivers[0]['id'], 'driver_name': drivers[0]['name'],
        'created_from': payload['created_from'], 'amount': payload['amount'], 'currency': 'SAR',
        'items': items, 'issues': issues, 'openings': openings, 'payouts': payouts,
        'new_count': len(values), 'fee_total': format(sum((Decimal(v['amount']) for v in values), Decimal(0)), '.2f'),
        'can_confirm': bool(values and not issues), 'already_saved': not values and not issues,
        'cash_effect': '0.00', 'opening_change': '0.00',
        'collection_note': 'اعتماد التوصيل والأجرة مستقل عن تحصيل العميل وتوريده. طابق أصل التوريد دون إنشاء إيصال مكرر.'}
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
                'pending_reconciliation': any(r['state'] != 'applied' for r in proposal['items'])}
        if not proposal['can_confirm'] or proposal['preview_hash'] != payload['expected_preview_hash']:
            fail('driver_adoption_preview_stale', MESSAGE)
        for value in values:
            saved = record(state, value, actor=actor, confirmed_at=stamp, preview_hash=proposal['preview_hash'])
            key = PREFIX + value['order_id']
            if key in state.setdefault('engine', {}).setdefault('facts', {}):
                fail('driver_adoption_saved_conflict', MESSAGE)
            state['engine']['facts'][key] = saved
            audit(state, actor, 'owner_driver_delivery_adoption', None, saved,
                payload['evidence_ref'], 'owner_driver_delivery_adoption', stamp)
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        response = {'ok': True, 'session_scope': proposal['session_scope'], 'saved_count': len(values),
            'pending_reconciliation': True}
        remember(state, action, payload, response)
        return response

    # The save changes evidence only. A later source/native write is rechecked
    # by the ordinary collector before it can admit a fee or bind the register.
    return await mutate(db, owner, apply)
