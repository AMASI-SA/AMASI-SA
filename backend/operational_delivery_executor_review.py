"""Plan an owner review using the existing metadata-only source admission.

Preview builds only an in-memory planned release. Only the private native
transaction adapter may persist an actual owner confirmation.
"""
from copy import deepcopy

from operational_balance_store import digest
from operational_delivery_executor_confirmation import (FIELD, SCHEMA, build_index, source_record, validate)
from operational_delivery_register import PREFIX as REGISTER, carrier_fields, order_status
from operational_driver_delivery_adoption import assignment_binding
from operational_courier_tariffs import with_tariffs


def selection(payload):
    return {key: payload[key] for key in ('assignment_id', 'order_id', 'order_number',
        'courier_party_id', 'reason', 'expected_session_scope', 'visible')}


def proposal(state, source, data, assignment, payload, *, owner, actor, stamp, request_payload=None):
    if (actor != owner or state.get('owner_id') != owner
            or payload.get('expected_session_scope') != digest([owner, actor])):
        raise ValueError('executor_confirmation_owner_required')
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid, number = str(raw.get('id') or ''), str(raw.get('reference_id') or raw.get('order_number') or '')
    if (source.get('user_id') != owner or (oid, number) != (payload['order_id'], payload['order_number'])
            or order_status(raw)[0] != 'delivered'
            or (source.get('g47_salla_snapshot') or {}).get('requires_authoritative_refresh')):
        raise ValueError('executor_confirmation_source_changed')
    if (assignment.get('id') != payload['assignment_id'] or assignment.get('user_id') != owner
            or assignment.get('active') is not True or assignment.get('status') not in {'assigned', 'out_for_delivery'}
            or FIELD in assignment
            or (str(assignment.get('order_id') or ''), str(assignment.get('order_number') or '')) != (oid, number)):
        raise ValueError('executor_confirmation_assignment_changed')
    setups = data.get('mz2_shipping_setup_v2', [])
    if not isinstance(setups, list) or len(setups) > 1:
        raise ValueError('executor_confirmation_mapping_changed')
    setup, conflicts = with_tariffs(setups[0] if setups else {}, owner, state)
    if payload['courier_party_id'] in conflicts:
        raise ValueError('executor_confirmation_mapping_changed')
    previous = state.get('engine', {}).get('delivery_register', {}).get(REGISTER + oid)
    if (not previous or previous.get('party_type') != 'store_driver'
            or previous.get('party_id') != assignment.get('driver_id')):
        raise ValueError('executor_confirmation_registry_changed')
    assignments = data.get('store_delivery_assignments', [])
    matching = [row for row in assignments if row.get('id') == assignment['id']]
    if len(matching) != 1 or matching[0] != assignment:
        raise ValueError('executor_confirmation_assignment_changed')
    others = [row for row in assignments if row.get('id') != assignment['id'] and
              (row.get('active') is True or row.get('status') == 'delivered' or row.get('delivered_at'))]
    if others:
        raise ValueError('executor_confirmation_assignment_changed')
    carrier = carrier_fields(raw, source.get('salla_shipping_current'))
    source_hash = digest([source, data, previous, state['revision']])
    value = {'schema': SCHEMA, 'owner_id': owner, 'confirmed_by': actor, 'confirmed_at': stamp,
        'request_id': payload.get('request_id') or 'preview-without-authority',
        'request_hash': digest(request_payload if request_payload is not None else payload),
        'order_id': oid, 'order_number': number,
        'order_created_at': raw.get('date') or raw.get('created_at') or raw.get('order_date'),
        'source_hash': source_hash, 'source_carrier': carrier, 'source_status': 'delivered',
        'courier_party_id': payload['courier_party_id'], 'courier_party_name': carrier.get('company_name') or carrier.get('company_code'),
        'original_assignment': assignment_binding(assignment), 'previous_register': deepcopy(previous),
        'physical_external_delivery_confirmed': True, 'actual_delivery_at': None,
        'physical_return_confirmed': False, 'reason': payload['reason']}
    value['id'] = digest([owner, assignment['id'], value['request_id'], SCHEMA])
    value['seal'] = digest(value)
    validate(value, owner=owner, as_of=stamp)
    planned = {**assignment, FIELD: value, 'active': False, 'status': 'unassigned',
        'prior_assignment_status': assignment['status'], 'unassigned_at': stamp,
        'unassigned_by': actor, 'unassignment_reason': payload['reason']}
    projected = {**data, 'store_delivery_assignments': [
        planned if row.get('id') == assignment['id'] else row for row in assignments]}
    try:
        _, event = source_record(state, source, previous, setup, projected,
            build_index(projected['store_delivery_assignments']), as_of=stamp)
    except ValueError as exc:
        code = str(exc)
        raise ValueError(code if code.startswith('executor_confirmation_') else 'executor_confirmation_source_changed') from None
    if not event:
        raise ValueError('executor_confirmation_source_changed')
    result = {'can_confirm': True, 'session_scope': digest([owner, actor]), 'revision': state['revision'],
        'order_id': oid, 'order_number': number,
        'before': {'assignment_id': assignment['id'], 'driver_id': assignment['driver_id'],
                   'delivery_fee_snapshot': assignment.get('delivery_fee_snapshot')},
        'after': {'courier_party_id': payload['courier_party_id'], 'courier_name': value['courier_party_name']},
        'financial_effect': 'no_fee_cash_or_posting', 'pending_reconciliation': True}
    result['preview_hash'] = digest([selection(payload), source_hash, result])
    return result, value
