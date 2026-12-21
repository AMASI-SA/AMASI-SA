"""Owner-confirmed native release; financial facts remain for normal reconciliation."""
import asyncio

from fastapi import HTTPException
from pymongo import ReadPreference
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from operational_balance_archive import ArchiveError, SNAPSHOT, unpack_financial_snapshot
from operational_balance_service import active_gate
from operational_balance_store import STATES, check_authorization, digest, fail, now
from operational_completed_shipping_sources import _values
from operational_courier_tariffs import with_tariffs
from operational_delivery_confirmation_service import _owner, _scope
from operational_delivery_confirmation_sources import ORDER_FIELDS
from operational_delivery_evidence import _courier
from operational_delivery_executor_confirmation import SCHEMA
from operational_delivery_executor_review import proposal
from operational_delivery_register import carrier_fields
from operational_financial_activity_runtime import prepare_in_thread
from operational_state_pages import read_view
from operational_supplier_invoice_preview import SnapshotReads
from store_courier_domain import WORKFLOWS
from store_delivery_handover_routes import EVENTS
from store_delivery_reassignment_routes import (UnassignPayload, _UNASSIGN_EVIDENCE_COLLECTIONS,
    _UNASSIGN_ORDER_FIELDS, _assert_unassignment_safe, _require_operator)
from store_delivery_unassignment import revoke_in_transaction

MESSAGE = 'تغير الإسناد أو مصدر التوصيل أو توجد أدلة مالية؛ أعد المطابقة والمعاينة.'
NATIVE = tuple(dict.fromkeys((*_UNASSIGN_EVIDENCE_COLLECTIONS,)))
SOURCE_FIELDS = {**ORDER_FIELDS, **{k: 1 for k in (*_UNASSIGN_ORDER_FIELDS, 'store_delivery_status')}, '_id': 0}


async def _rows(db, owner, name, query, session, *, projection=None, limit=100):
    await check_authorization()
    rows = await db[name].find({'user_id': owner, **query}, projection or {'_id': 0},
                               session=session).limit(limit + 1).to_list(limit + 1)
    if len(rows) > limit or any(row.get('user_id') != owner for row in rows):
        raise ValueError('executor_confirmation_source_scope_invalid')
    await check_authorization()
    return rows


async def _load(db, owner, actor, payload, session, stamp):
    scoped = SnapshotReads(db, owner, session)
    stored = await read_view(scoped, {'_id': owner, 'owner_id': owner}, {
        'owner_id': 1, 'revision': 1, 'status': 1, 'started_at': 1, 'movements': 1,
        'courier_tariffs': 1, 'engine.facts': 1, 'engine.obligations': 1,
        'engine.delivery_register': 1, SNAPSHOT: 1})
    if not stored:
        raise ValueError('executor_confirmation_state_missing')
    state = await prepare_in_thread(unpack_financial_snapshot, stored,
                                    selected={'facts', 'obligations', 'delivery_register'})
    await active_gate(scoped, owner, state)
    numbers = _values(payload['order_number'])
    sources = await _rows(db, owner, 'unified_orders', {'$or': [
        {key: {'$in': numbers}} for key in ('order_number', 'raw_by_source.salla_direct.reference_id',
                                            'raw_by_source.salla_direct.order_number')]},
        session, projection=SOURCE_FIELDS, limit=2)
    if len(sources) != 1:
        raise ValueError('executor_confirmation_order_identity_conflict')
    source = sources[0]
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid = str(raw.get('id') or '')
    if not oid or str(raw.get('reference_id') or raw.get('order_number') or '') != payload['order_number']:
        raise ValueError('executor_confirmation_order_identity_conflict')
    same_id = await _rows(db, owner, 'unified_orders',
        {'raw_by_source.salla_direct.id': {'$in': _values(oid)}}, session,
        projection=SOURCE_FIELDS, limit=2)
    if len(same_id) != 1 or same_id[0] != source:
        raise ValueError('executor_confirmation_order_identity_conflict')
    related = {'$or': [{'order_id': {'$in': _values(oid)}}, {'order_number': {'$in': numbers}}]}
    assignments = await _rows(db, owner, 'store_delivery_assignments', related, session)
    active = [r for r in assignments if r.get('active') is True]
    if len(active) != 1:
        raise ValueError('executor_confirmation_assignment_changed')
    assignment = active[0]
    identity = await _rows(db, owner, 'store_delivery_assignments', {'id': assignment['id']}, session, limit=2)
    if identity != [assignment]:
        raise ValueError('executor_confirmation_assignment_changed')
    workflows = await _rows(db, owner, WORKFLOWS, {'order_number': payload['order_number'],
        'store_delivery_assignment_id': assignment['id']}, session, limit=2)
    if len(workflows) != 1:
        raise ValueError('executor_confirmation_assignment_changed')
    _assert_unassignment_safe(assignment, source, workflows[0], expected_driver_id=assignment['driver_id'])
    setups = await _rows(db, owner, 'mz2_shipping_setup_v2', {}, session, limit=2)
    if len(setups) > 1:
        raise ValueError('executor_confirmation_mapping_changed')
    setup, conflicts = with_tariffs(setups[0] if setups else {}, owner, state)
    courier, _ = _courier(setup, owner, carrier_fields(raw, source.get('salla_shipping_current')))
    if courier in conflicts:
        raise ValueError('executor_confirmation_mapping_changed')
    data = {'store_delivery_assignments': assignments, 'mz2_shipping_setup_v2': setups,
            WORKFLOWS: workflows}
    evidence = {'$or': [*related['$or'], {'assignment_id': assignment['id']},
                         {'assignment_ids': assignment['id']}]}
    for name in NATIVE:
        data[name] = await _rows(db, owner, name, evidence, session)
        if data[name]:
            raise ValueError('executor_confirmation_native_evidence_appeared')
    enriched = {**payload, 'order_id': oid, 'assignment_id': assignment['id'], 'courier_party_id': courier}
    result, value = await prepare_in_thread(proposal, state, source, data, assignment, enriched,
        owner=owner, actor=actor, stamp=stamp, request_payload=payload)
    return state, result, value, assignment


def _issue(error):
    code = str(error)
    return code if code.startswith('executor_confirmation_') and all(c.islower() or c == '_' for c in code) else 'executor_confirmation_source_invalid'


async def preview(db, owner, actor, payload, *, clock=None):
    _scope(owner, actor, payload)
    _require_operator(await _owner(db, owner, actor))
    async def read():
        async with await db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern('snapshot')):
                _, result, _, _ = await _load(db, owner, actor, payload, session, clock or now())
                await _owner(db, owner, actor)
                return result
    try:
        return await asyncio.wait_for(read(), timeout=30)
    except asyncio.TimeoutError:
        fail('executor_confirmation_snapshot_timeout', MESSAGE, 503)
    except (PyMongoError, ArchiveError):
        fail('executor_confirmation_snapshot_unavailable', MESSAGE, 503)
    except (ValueError, TypeError, KeyError, ArithmeticError) as error:
        fail(_issue(error), MESSAGE)


def _key(owner, actor, request):
    return digest([SCHEMA, owner, actor, request])


async def confirm(db, owner, actor, payload, *, clock=None):
    _scope(owner, actor, payload)
    await _owner(db, owner, actor)
    if payload.get('physical_external_delivery_confirmed') is not True:
        fail('executor_confirmation_explicit_confirmation_required', MESSAGE, 422)
    stamp = clock or now()
    key = _key(owner, actor, payload['request_id'])
    fingerprint = digest(payload)

    async def commit(session):
        fresh = await _owner(db, owner, actor)
        previous = await db[EVENTS].find_one({'_id': key, 'user_id': owner}, session=session)
        if previous:
            if previous.get('request_hash') != fingerprint or previous.get('actor_id') != actor:
                fail('executor_confirmation_request_conflict', MESSAGE)
            return previous['result']
        state, proposed, value, assignment = await _load(db, owner, actor, payload, session, stamp)
        if proposed['preview_hash'] != payload['expected_preview_hash']:
            fail('executor_confirmation_preview_stale', MESSAGE)
        # Serialize against normal reconciliation and financial-mode activation.
        # Revision is an inline header for both legacy and paged state formats;
        # every immutable financial packet and page remains byte-for-byte intact.
        from inventory_write_gate import fence
        await fence(db, owner, session)
        await db['mz2_atomic_owners'].update_one({'_id': owner}, {'$inc': {'revision': 1}},
                                               upsert=True, session=session)
        await active_gate(SnapshotReads(db, owner, session), owner, state)
        await _owner(db, owner, actor)
        await check_authorization()
        changed = await db[STATES].update_one({'_id': owner, 'owner_id': owner, 'revision': state['revision']},
                                              {'$inc': {'revision': 1}}, session=session)
        if changed.matched_count != 1:
            fail('executor_confirmation_revision_changed', MESSAGE)
        await revoke_in_transaction(db, assignment['id'], UnassignPayload(
            expected_driver_id=assignment['driver_id'], reason=payload['reason']),
            actor={**fresh, 'id': actor}, tx=session, now=stamp, confirmation=value)
        response = {'ok': True, 'session_scope': proposed['session_scope'],
            'order_id': value['order_id'], 'order_number': value['order_number'],
            'assignment_id': assignment['id'], 'confirmation_id': value['id'],
            'financial_effect': 'no_fee_cash_or_posting', 'pending_reconciliation': True}
        await check_authorization()
        await db[EVENTS].insert_one({'_id': key, 'id': value['id'], 'user_id': owner,
            'event_type': 'store_delivery_owner_executor_confirmed', 'assignment_id': assignment['id'],
            'order_id': value['order_id'], 'order_number': value['order_number'],
            'actor_id': actor, 'occurred_at': stamp, 'request_hash': fingerprint,
            'owner_executor_confirmation': value, 'result': response}, session=session)
        return response
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(commit, read_concern=ReadConcern('snapshot'),
                write_concern=WriteConcern('majority', j=True), read_preference=ReadPreference.PRIMARY)
    except HTTPException:
        raise
    except (PyMongoError, ArchiveError):
        fail('executor_confirmation_atomicity_unavailable', 'تعذر تأكيد نتيجة الحفظ؛ تحقق بنفس رقم العملية.', 503)
    except (ValueError, TypeError, KeyError, ArithmeticError) as error:
        fail(_issue(error), MESSAGE)
