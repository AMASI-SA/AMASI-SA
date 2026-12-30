"""Explicit owner evidence refuting an unassigned, financially untouched status witness.

Cancellation by itself never revokes a retained delivery. This narrow authority
has no native-assignment, fee, customer-payment, remittance or stock effects.
"""
from copy import deepcopy
import re

from operational_balance_store import digest
from operational_completed_shipping_sources import _values
from operational_delivery_evidence import _instant
from operational_delivery_executor_confirmation import no_money
from operational_delivery_register import PREFIX as REGISTER, notice_category, order_status
from operational_driver_delivery_adoption import source_binding
from operational_financial_activity_runtime import checked_rows

PREFIX = 'owner_cancelled_non_delivery:'
APPLIED = 'owner_cancelled_non_delivery_applied:'
SCHEMA = 'operational_owner_cancelled_non_delivery_v1'
NEGATIVE = ('delivery_attempt_started', 'delivery_completed', 'fee_due',
            'customer_cash_received', 'institutional_remittance_received')
NATIVE = frozenset(('store_delivery_assignments', 'store_delivery_collections',
    'store_delivery_driver_earnings', 'store_delivery_payment_reviews',
    'store_delivery_driver_settlements', 'store_delivery_receipts',
    'store_delivery_delivery_proofs', 'store_delivery_customer_conversation_evidence',
    'store_delivery_events', 'mz2_shipping_accounting_events', 'mz2_shipping_native_events_v2'))
FIELDS = frozenset(('schema', 'owner_id', 'order_id', 'order_number', 'source_hash',
    'previous_register', 'confirmed_by', 'confirmed_at', 'reason', 'seal', *NEGATIVE))


def authorities(state):
    facts = (state or {}).get('engine', {}).get('facts', {})
    values = {key[len(PREFIX):]: value for key, value in facts.items() if key.startswith(PREFIX)}
    if any(key.startswith(APPLIED) and key[len(APPLIED):] not in values for key in facts):
        raise ValueError('non_delivery_review_saved_conflict')
    return values


async def read_evidence(db, owner, targets):
    """Exact selected order references only; never an additional global scan."""
    if not targets:
        return {}
    if len(targets) > 50:
        raise ValueError('non_delivery_review_scope_exceeded')
    ids = [v for row in targets for v in _values(row['order_id'])]
    numbers = [v for row in targets for v in _values(row['order_number'])]
    query = {'$or': [{key: {'$in': values}} for key, values in (
        ('order_id', ids), ('order_number', numbers), ('facts.order_id', ids),
        ('facts.order_number', numbers))]}
    result = {}
    for name in sorted(NATIVE):
        rows = await db[name].find({'user_id': owner, **query}, {'_id': 0}).to_list(501)
        if len(rows) > 500 or any(row.get('user_id') != owner for row in rows):
            raise ValueError('non_delivery_review_native_scope_invalid')
        result[name] = rows
    return result


def evidence_for(evidence, target):
    oid, number = target['order_id'], target['order_number']
    return {name: [row for row in rows if any(str(container.get(key) or '') == identity
        for container in (row, row.get('facts') or {})
        for key, identity in (('order_id', oid), ('order_number', number)))]
        for name, rows in evidence.items()}


def _basis(row):
    return {key: value for key, value in row.items()
            if key not in {'current_status', 'current_status_name'}}


def _source_hash(source):
    return digest([source_binding(source), source.get('salla_first_delivered')])


def validate(value, owner, as_of):
    try:
        if (not isinstance(value, dict) or set(value) != FIELDS or value['schema'] != SCHEMA
                or value['owner_id'] != owner or value['confirmed_by'] != owner
                or any(value[key] is not False for key in NEGATIVE)
                or not isinstance(value['reason'], str) or not 3 <= len(value['reason']) <= 500
                or not isinstance(value['confirmed_at'], str)
                or not all(isinstance(value[k], str) and value[k] for k in ('order_id', 'order_number'))
                or not re.fullmatch('[a-f0-9]{64}', str(value['source_hash']))
                or value['seal'] != digest({k: v for k, v in value.items() if k != 'seal'})
                or _instant(value['confirmed_at']) > _instant(as_of)):
            raise ValueError()
        previous = value['previous_register']
        if (not isinstance(previous, dict) or previous.get('order_id') != value['order_id']
                or previous.get('order_number') != value['order_number']
                or previous.get('party_type') != 'store_driver' or previous.get('party_id')
                or previous.get('assignment_id')
                or _instant(previous['order_created_at']) > _instant(value['confirmed_at'])
                or _instant(previous['recorded_at']) > _instant(value['confirmed_at'])):
            raise ValueError()
    except (ValueError, KeyError, TypeError, ArithmeticError):
        raise ValueError('non_delivery_review_authority_invalid') from None
    return value


def check(state, source, evidence, *, as_of, saved=None):
    owner = state.get('owner_id')
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid, number = str(raw.get('id') or ''), str(raw.get('reference_id') or raw.get('order_number') or '')
    if (not owner or state.get('status') != 'active' or source.get('user_id') != owner
            or not oid or not number or notice_category(*order_status(raw)) != 'canceled'
            or (source.get('g47_salla_snapshot') or {}).get('requires_authoritative_refresh')):
        raise ValueError('non_delivery_review_source_changed')
    created = _instant(raw.get('date') or raw.get('created_at') or raw.get('order_date'))
    if not _instant(state['started_at']) < created <= _instant(as_of):
        raise ValueError('non_delivery_review_creation_ineligible')
    engine = state.get('engine', {})
    previous = engine.get('delivery_register', {}).get(REGISTER + oid)
    applied = engine.get('facts', {}).get(APPLIED + oid)
    if saved is not None:
        validate(saved, owner, as_of)
        if ((saved['order_id'], saved['order_number'], saved['source_hash']) !=
                (oid, number, _source_hash(source))):
            raise ValueError('non_delivery_review_source_changed')
        if applied is not None:
            if applied != {'authority_seal': saved['seal']} or previous is not None:
                raise ValueError('non_delivery_review_saved_conflict')
        elif not previous or _basis(previous) != _basis(saved['previous_register']):
            raise ValueError('non_delivery_review_registry_changed')
        previous = saved['previous_register']
    if (not previous or previous.get('party_type') != 'store_driver'
            or previous.get('party_id') or previous.get('assignment_id')
            or (previous.get('order_id'), previous.get('order_number')) != (oid, number)
            or _instant(previous['order_created_at']) != created):
        raise ValueError('non_delivery_review_unassigned_witness_required')
    if set(evidence) != NATIVE:
        raise ValueError('non_delivery_review_native_coverage_missing')
    for rows in evidence.values():
        for row in checked_rows(rows):
            facts = row.get('facts') or {}
            if any(str(container.get(key) or '') == identity for container in (row, facts)
                    for key, identity in (('order_id', oid), ('order_number', number))):
                raise ValueError('non_delivery_review_native_evidence_present')
    try:
        no_money(state, oid, number)
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise ValueError('non_delivery_review_financial_evidence_present') from None
    return {'order_id': oid, 'order_number': number, 'source_hash': _source_hash(source),
            'previous_register': deepcopy(previous)}


def record(state, value, *, actor, stamp, reason):
    if actor != state.get('owner_id'):
        raise ValueError('non_delivery_review_owner_required')
    result = {**deepcopy(value), 'schema': SCHEMA, 'owner_id': actor,
        'confirmed_by': actor, 'confirmed_at': stamp, 'reason': reason,
        **{key: False for key in NEGATIVE}}
    result['seal'] = digest(result)
    return validate(result, actor, stamp)


def apply_events(state, events, *, as_of):
    engine = state.setdefault('engine', {})
    facts, registers = engine.setdefault('facts', {}), engine.setdefault('delivery_register', {})
    for value in checked_rows(events):
        validate(value, state['owner_id'], as_of)
        oid = value['order_id']
        if facts.get(PREFIX + oid) != value:
            raise ValueError('non_delivery_review_saved_conflict')
        marker = {'authority_seal': value['seal']}
        if APPLIED + oid in facts:
            if facts[APPLIED + oid] != marker or REGISTER + oid in registers:
                raise ValueError('non_delivery_review_saved_conflict')
            continue
        previous = registers.get(REGISTER + oid)
        if not previous or _basis(previous) != _basis(value['previous_register']):
            raise ValueError('non_delivery_review_registry_changed')
        no_money(state, oid, value['order_number'])
        registers.pop(REGISTER + oid)
        facts[APPLIED + oid] = marker
