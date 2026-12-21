"""A reviewed native release may resolve an unpriced inferred delivery executor.

No fee, cash or original native record is written here. The default retained
executor is immutable; only a bound owner confirmation permits this metadata
correction. Established financial evidence always requires separate review.
"""
from copy import deepcopy
from datetime import datetime
import re

from operational_balance_store import digest
from operational_delivery_evidence import _courier, _instant, _text
from operational_delivery_register import PREFIX as REGISTER, order_status
from operational_driver_delivery_adoption import assignment_binding, _native_claim
from operational_financial_activity_runtime import checked_rows
from store_delivery_domain import normalize_text

SCHEMA = 'store_delivery_owner_executor_confirmation_v1'
FIELD = 'owner_executor_confirmation'
PREFIX = 'owner_executor_confirmation:'
APPLIED = 'owner_executor_confirmation_applied:'
FIELDS = frozenset(('schema', 'owner_id', 'confirmed_by', 'confirmed_at', 'request_id', 'request_hash',
    'order_id', 'order_number', 'order_created_at', 'source_hash', 'source_carrier', 'source_status',
    'courier_party_id', 'courier_party_name',
    'original_assignment', 'previous_register', 'physical_external_delivery_confirmed',
    'actual_delivery_at', 'physical_return_confirmed', 'reason', 'id', 'seal'))
FORBIDDEN = ('delivered_at', 'collection_method', 'collection_amount', 'delivered_by_driver_id',
    'delivery_proof_reference', 'physical_cash_amount', 'physical_cash_confirmed', 'receipt_reference',
    'financial_handoff_status', 'noncash_delivery_attempt')
RELEASE_FIELDS = (*assignment_binding({}), *FORBIDDEN, 'unassigned_at', 'unassigned_by',
    'unassignment_reason', 'prior_assignment_status', 'cancel_approval_state')


def validate(value, *, owner, as_of):
    try:
        if (not isinstance(value, dict) or set(value) != FIELDS or value['schema'] != SCHEMA
                or value['owner_id'] != owner or value['confirmed_by'] != owner
                or value['physical_external_delivery_confirmed'] is not True
                or value['actual_delivery_at'] is not None or value['physical_return_confirmed'] is not False
                or any(not isinstance(value[k], str) or not 1 <= len(value[k]) <= 300 for k in ('courier_party_id', 'courier_party_name'))
                or value['source_status'] != 'delivered' or not isinstance(value['original_assignment'], dict)
                or not isinstance(value['source_carrier'], dict) or not any(value['source_carrier'].values())
                or set(value['source_carrier']) - {'company_code', 'company_name'}
                or not isinstance(value['request_id'], str) or not 8 <= len(value['request_id']) <= 120
                or not isinstance(value['reason'], str) or not 3 <= len(value['reason']) <= 500
                or any(not re.fullmatch('[a-f0-9]{64}', str(value[k])) for k in ('id', 'seal', 'request_hash', 'source_hash'))
                or value['seal'] != digest({k: v for k, v in value.items() if k != 'seal'})):
            raise ValueError()
        original = value['original_assignment']
        if (set(original) != set(assignment_binding({})) or original.get('user_id') != owner
                or original.get('active') is not True or original.get('status') not in {'assigned', 'out_for_delivery'}
                or original.get('delivered_at') not in (None, '')
                or any(not _text(original.get(k)) for k in ('id', 'driver_id', 'order_id', 'order_number'))
                or _text(original['order_id']) != value['order_id'] or _text(original['order_number']) != value['order_number']
                or value['id'] != digest([owner, original['id'], value['request_id'], SCHEMA])):
            raise ValueError()
        if not isinstance(value['confirmed_at'], str) or datetime.fromisoformat(value['confirmed_at'].replace('Z', '+00:00')).utcoffset() is None:
            raise ValueError()
        created, stamp = _instant(value['order_created_at']), _instant(value['confirmed_at'])
        if not created <= stamp <= _instant(as_of):
            raise ValueError()
        if original.get('assigned_at') and not created <= _instant(original['assigned_at']) <= stamp:
            raise ValueError()
        previous = value['previous_register']
        if previous is not None and (not isinstance(previous, dict) or previous.get('order_id') != value['order_id']
                or previous.get('order_number') != value['order_number']):
            raise ValueError()
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise ValueError('executor_confirmation_invalid') from None
    return value


def validate_release(row, value):
    original = value['original_assignment']
    if (row.get('user_id') != value['owner_id'] or row.get('active') is not False or row.get('status') != 'unassigned'
            or row.get('prior_assignment_status') != original['status']
            or row.get('unassigned_by') != value['confirmed_by'] or row.get('unassignment_reason') != value['reason']
            or _instant(row.get('unassigned_at')) != _instant(value['confirmed_at'])
            or assignment_binding({**row, 'active': True, 'status': original['status']}) != original
            or any(normalize_text(row.get(k)) for k in FORBIDDEN)
            or row.get('cancel_approval_state') in {'reserved', 'completed'}):
        raise ValueError('executor_confirmation_release_conflict')


def _register_basis(row):
    return {k: v for k, v in (row or {}).items() if k not in {'current_status', 'current_status_name'}}


def no_money(state, oid, number):
    engine = state.get('engine', {})
    roots = [prefix + oid for prefix in ('shipping:', 'shipping_fee:', 'delivery_event:', 'native_driver_earning:',
        'cod:', 'cod_collection:', 'completed_shipping:', 'dispatch_shipping:', 'prepaid_shipping:',
        'historical_base_fee:', 'owner_driver_delivery_adoption:', 'owner_driver_cash_adoption:')]
    relevant = lambda key: any(str(key) == root or str(key).startswith(root + ':') for root in roots)
    if any(relevant(key) for key in checked_rows(engine.get('facts', {}))):
        raise ValueError('executor_confirmation_financial_review_required')
    for key, row in checked_rows(engine.get('obligations', {}).items()):
        if relevant(key) or row.get('kind') in {'shipping', 'cod'} and str(row.get('order_id') or '') == oid:
            raise ValueError('executor_confirmation_financial_review_required')
    for row in checked_rows(state.get('movements', [])):
        if (row.get('party_type') in {'store_driver', 'courier'} and
                (str(row.get('order_id') or '') == oid or str(row.get('order_number') or '') == number)
                or any(relevant(a.get('obligation_id')) for a in row.get('allocations', []))):
            raise ValueError('executor_confirmation_financial_review_required')


def build_index(assignments):
    by_id, by_number = {}, {}
    for position, row in enumerate(checked_rows(assignments)):
        if FIELD in row:
            by_id.setdefault(str(row.get('order_id') or ''), []).append((position, row))
            by_number.setdefault(str(row.get('order_number') or ''), []).append((position, row))
    return by_id, by_number


def _bound(value, base, party_id):
    result = deepcopy(base or value['previous_register'] or {})
    result.pop('assignment_id', None)
    result.update(order_id=value['order_id'], order_number=value['order_number'], order_created_at=value['order_created_at'],
        recorded_at=result.get('recorded_at') or value['confirmed_at'], party_type='courier', party_id=party_id,
        party_name=value['courier_party_name'],
        source_carrier_key=value['source_carrier'].get('company_code') or value['source_carrier'].get('company_name'),
        owner_executor_confirmation_id=value['id'], previous_executor=deepcopy(value['previous_register']))
    return result


def source_record(state, source, register, setup, data, index, *, as_of):
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid, number = _text(raw.get('id')), _text(raw.get('reference_id') or raw.get('order_number'))
    matches = dict((*index[0].get(oid, ()), *index[1].get(number, ())))
    if not matches:
        return register, None
    if len(matches) != 1:
        raise ValueError('executor_confirmation_ambiguous')
    row = next(iter(matches.values()))
    value = validate(row.get(FIELD), owner=state['owner_id'], as_of=as_of)
    validate_release(row, value)
    if (source.get('user_id') != state['owner_id'] or value['order_id'] != oid or value['order_number'] != number
            or _instant(raw.get('date') or raw.get('created_at') or raw.get('order_date')) != _instant(value['order_created_at'])):
        raise ValueError('executor_confirmation_source_changed')
    if _instant(value['order_created_at']) <= _instant(state['started_at']):
        return register, None
    for name in ('store_delivery_driver_earnings', 'store_delivery_collections', 'store_delivery_payment_reviews', 'store_delivery_driver_settlements'):
        for claim in checked_rows(data.get(name, [])):
            if (_native_claim(claim, oid, number) or claim.get('assignment_id') == row['id']
                    or isinstance(claim.get('assignment_ids'), list) and row['id'] in claim['assignment_ids']):
                raise ValueError('executor_confirmation_native_evidence_appeared')
    engine = state.get('engine', {})
    facts = engine.get('facts', {})
    previous = engine.get('delivery_register', {}).get(REGISTER + oid)
    marker = facts.get(APPLIED + oid)
    if APPLIED + oid in facts:
        if (not isinstance(marker, dict) or marker != {'confirmation_id': value['id'], 'confirmation_seal': value['seal'],
                'courier_party_id': value['courier_party_id']}
                or facts.get(PREFIX + oid) != value or not previous
                or previous.get('party_type') != 'courier' or previous.get('party_id') != marker['courier_party_id']
                or previous.get('owner_executor_confirmation_id') != value['id']):
            raise ValueError('executor_confirmation_saved_conflict')
        return _bound(value, register, marker['courier_party_id']), None
    if PREFIX + oid in facts:
        raise ValueError('executor_confirmation_saved_conflict')
    no_money(state, oid, number)
    if digest(_register_basis(previous)) != digest(_register_basis(value['previous_register'])):
        raise ValueError('executor_confirmation_registry_changed')
    party, _ = _courier(setup, state['owner_id'], value['source_carrier'])
    if party != value['courier_party_id']:
        raise ValueError('executor_confirmation_mapping_changed')
    if previous and (previous.get('party_type') != 'store_driver' or previous.get('party_id') not in (None, row['driver_id'])):
        raise ValueError('executor_confirmation_registry_changed')
    bound = _bound(value, register, party)
    key, label = order_status(raw)
    bound.update(current_status=key, current_status_name=label)
    return bound, {'order_id': oid, 'confirmation': deepcopy(value), 'courier_party_id': party,
        'native_release': {key: deepcopy(row.get(key)) for key in RELEASE_FIELDS},
        'before_hash': digest(_register_basis(previous)), 'record': bound}


def apply_events(state, events, *, as_of):
    if not events:
        return
    engine = state.setdefault('engine', {})
    facts, registers = engine.setdefault('facts', {}), engine.setdefault('delivery_register', {})
    for event in checked_rows(events):
        value = validate(event.get('confirmation'), owner=state['owner_id'], as_of=as_of)
        validate_release(event.get('native_release') or {}, value)
        oid, party = value['order_id'], event.get('courier_party_id')
        marker = {'confirmation_id': value['id'], 'confirmation_seal': value['seal'], 'courier_party_id': party}
        if not _text(party) or party != value['courier_party_id'] or event.get('order_id') != oid:
            raise ValueError('executor_confirmation_event_invalid')
        if APPLIED + oid in facts:
            if facts[APPLIED + oid] != marker or facts.get(PREFIX + oid) != value:
                raise ValueError('executor_confirmation_saved_conflict')
            continue
        no_money(state, oid, value['order_number'])
        previous = registers.get(REGISTER + oid)
        if (event.get('before_hash') != digest(_register_basis(previous))
                or digest(_register_basis(previous)) != digest(_register_basis(value['previous_register']))):
            raise ValueError('executor_confirmation_registry_changed')
        expected = _bound(value, previous, party)
        incoming = event.get('record') or {}
        expected.update(current_status=incoming.get('current_status'), current_status_name=incoming.get('current_status_name'))
        if incoming != expected:
            raise ValueError('executor_confirmation_event_invalid')
        registers[REGISTER + oid] = deepcopy(incoming)
        facts[PREFIX + oid], facts[APPLIED + oid] = deepcopy(value), marker
