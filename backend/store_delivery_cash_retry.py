"""Durable physical-cash delivery intent before provider IO; no finance writer."""
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4
from fastapi import HTTPException

from store_delivery_domain import collection_requirements, driver_earning, money, normalize_text
from store_delivery_cash_evidence import validate_cash_confirmation
from store_delivery_noncash_retry import (ATTEMPT, LEASE_SECONDS, _conflict, _current, _fingerprint,
    _now, _order_scope, _pending, _phase, _request_fields, _workflow_binding, _workflow_scope)

KIND = 'physical_cash_delivery_v1'
PROFILE = 'driver_cash_attempt'


def request_fields(payload):
    value = _request_fields(payload)
    if (value['payment_method'] != 'cash' or value['physical_cash_confirmed'] is not True
            or not value['delivery_proof_reference'] or value['receipt_reference'] or value['bank_account_id']):
        _conflict()
    value['physical_cash_amount'] = format(money(value['physical_cash_amount']), '.2f')
    return value


def saved_request(attempt):
    try:
        value = attempt.get('request_payload')
        if (attempt.get('kind') != KIND or not isinstance(value, dict) or value != request_fields(value)
                or _fingerprint(value) != attempt.get('fingerprint')):
            return None
        validate_cash_confirmation(collection_requirements(outstanding_amount=attempt['collection']['amount'],
            payment_method='cash'), value['physical_cash_amount'], value['physical_cash_confirmed'])
        return value
    except (HTTPException, KeyError, ValueError, TypeError, ArithmeticError):
        return None


def pending_completion(assignment, *, owner, driver_id):
    """Expose only the bound original request, never internal claim tokens."""
    from store_delivery_cash_attempt_contract import valid_attempt
    attempt = assignment.get(ATTEMPT)
    query = {'id': assignment.get('id'), 'driver_id': driver_id}
    if (not driver_id or assignment.get('user_id', owner) != owner or assignment.get('driver_id') != driver_id
            or assignment.get('active') is not True or not isinstance(attempt, dict)
            or not valid_attempt(attempt, owner, query)
            or assignment.get('status') != ('assigned' if _phase(attempt) == 'pickup' else 'out_for_delivery')
            or normalize_text(assignment.get('order_id')) != attempt['order_basis']['order_id']
            or normalize_text(assignment.get('order_number')) != attempt['order_basis']['order_number']):
        return None
    try:
        if money(assignment.get('delivery_fee_snapshot')) != money(attempt['earning']['amount']):
            return None
    except (ValueError, ArithmeticError, TypeError):
        return None
    payload = {key: value or None for key, value in attempt['request_payload'].items()
        if key not in {'physical_cash_amount', 'physical_cash_confirmed'}}
    payload.update(barcode=normalize_text(assignment['order_number']), target_status='delivered',
        physical_cash_amount=attempt['request_payload']['physical_cash_amount'], physical_cash_confirmed=True)
    return {'version': 2, 'assignment_id': assignment['id'], 'order_number': normalize_text(assignment['order_number']),
        'collection_amount': format(money(attempt['collection']['amount']), '.2f'), 'bank_name_snapshot': None, 'payload': payload}


def order_basis(order):
    raw = (order.get('raw_by_source') or {}).get('salla_direct') or {}
    current = order.get('salla_shipping_current') or {}
    return {'order_id': normalize_text(order.get('order_id') or raw.get('id')),
        'order_number': normalize_text(order.get('order_number') or raw.get('reference_id')),
        'currency': order.get('currency', 'SAR'), 'total': str(order.get('total_amount')),
        'payment_method': order.get('payment_method'), 'shipping_company': order.get('shipping_company'),
        'shipping_company_code': order.get('shipping_company_code'),
        'current_carrier': {k: current.get(k) for k in ('company_code', 'company_name', 'shipment_id')}}


async def _completed(db, *, owner, actor, driver, assignment, payload):
    from store_delivery_delivery_commit import cash_delivery_retry
    fields = request_fields(payload)
    return await cash_delivery_retry(db, owner=owner, actor=actor, driver=driver, assignment=assignment,
        payment_method='cash', actual_amount=fields['physical_cash_amount'], confirmed=True,
        proof_reference=fields['delivery_proof_reference'], receipt_reference=None, bank_account_id=None,
        conversation_reference=fields['conversation_evidence_reference'])


async def reserve(db, *, owner, actor, driver, assignment, payload):
    from operational_atomic import operational_owner
    from store_delivery_payment_evidence_routes import (canonical_order_for_assignment,
        authoritative_outstanding_amount, validate_delivery_proof_reference, validate_customer_conversation_reference)
    fields = request_fields(payload)
    fingerprint = _fingerprint(fields)
    async def operation(scoped):
        current = await _current(scoped, owner, actor, driver, assignment)
        if current.get('status') == 'delivered':
            return {'replay': await _completed(scoped, owner=owner, actor=actor, driver=driver,
                assignment=current, payload=payload)}
        if current.get('status') not in {'assigned', 'out_for_delivery'}:
            _conflict('driver_delivery_status_conflict')
        order = await canonical_order_for_assignment(scoped, user_id=owner, assignment=current)
        _order_scope(order, owner, current)
        await validate_delivery_proof_reference(scoped, user_id=owner, driver_id=driver['id'],
            assignment_id=current['id'], proof_reference=fields['delivery_proof_reference'])
        if fields['conversation_evidence_reference']:
            await validate_customer_conversation_reference(scoped, user_id=owner, driver_id=driver['id'],
                assignment_id=current['id'], evidence_reference=fields['conversation_evidence_reference'])
        attempt = current.get(ATTEMPT)
        if attempt:
            if (saved_request(attempt) is None or attempt['fingerprint'] != fingerprint
                    or attempt.get('actor_id') != actor['id'] or attempt.get('owner_id') != owner
                    or attempt.get('driver_id') != driver['id'] or attempt.get('assignment_id') != current['id']):
                _conflict()
            await _workflow_scope(scoped, owner, current, attempt)
            if current['status'] != ('assigned' if _phase(attempt) == 'pickup' else 'out_for_delivery'):
                _conflict('driver_delivery_status_conflict')
            if (attempt['order_basis'] != order_basis(order)
                    or money(attempt['earning']['amount']) != money(current.get('delivery_fee_snapshot'))):
                _conflict('driver_delivery_order_changed')
            if attempt['state'] == 'confirmed':
                return {'attempt': attempt, 'order': order, 'dispatch': False}
            if attempt.get('lease_until', '') > _now().isoformat():
                _pending()
            attempt = {**attempt, 'token': uuid4().hex, 'state': 'reconciling'}
            dispatch = False
        else:
            for name in ('store_delivery_collections', 'store_delivery_driver_earnings', 'store_delivery_payment_reviews'):
                if await scoped[name].find_one({'user_id': owner, 'assignment_id': current['id']}):
                    _conflict('driver_delivery_capture_already_exists')
            requirements = collection_requirements(outstanding_amount=authoritative_outstanding_amount(order), payment_method='cash')
            actual = validate_cash_confirmation(requirements, fields['physical_cash_amount'], True)
            if actual is None:
                _conflict('driver_physical_cash_not_applicable')
            proof = fields['delivery_proof_reference']
            await validate_delivery_proof_reference(scoped, user_id=owner, driver_id=driver['id'],
                assignment_id=current['id'], proof_reference=proof)
            stamp = _now().isoformat()
            common = {'user_id': owner, 'assignment_id': current['id'], 'order_id': current['order_id'],
                'order_number': current['order_number'], 'driver_id': driver['id'],
                'accounting_status': 'operational_only', 'ledger_txn_group_id': None,
                'accounting_operation_id': None, 'financial_handoff_status': 'pending_mz2_driver_balance_link',
                'financial_source': 'store_delivery_operational'}
            collection = {**common, 'id': str(uuid4()), 'amount': requirements['amount'],
                'amount_source': 'unified_orders.remaining_amount', 'payment_method': 'cash',
                'cod_custody_amount': requirements['cod_custody_amount'], 'receipt_reference': None, 'receipt_url': None,
                'delivery_proof_reference': proof, 'delivery_proof_url': '/api/store-delivery/evidence/delivery-proof/' + proof,
                'bank_account_id': None, 'bank_name_snapshot': None, 'review_status': requirements['review_status'], 'collected_at': stamp}
            earning = {**common, 'id': str(uuid4()), 'driver_name_snapshot': current.get('driver_name_snapshot'),
                'amount': driver_earning(assignment=current, delivered=True), 'status': 'due', 'earned_at': stamp}
            attempt = {'kind': KIND, 'owner_id': owner, 'actor_id': actor['id'], 'driver_id': driver['id'],
                'assignment_id': current['id'], 'token': uuid4().hex, 'fingerprint': fingerprint, 'state': 'dispatching',
                'phase': 'pickup' if current['status'] == 'assigned' else 'delivery', 'started_at': stamp,
                'collection': collection, 'earning': earning, 'request_payload': fields,
                'order_basis': order_basis(order), 'workflow_binding': await _workflow_binding(scoped, owner, current)}
            dispatch = True
        attempt['lease_until'] = (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat()
        changed = await scoped.store_delivery_assignments.update_one({'user_id': owner, 'id': current['id'],
            'driver_id': driver['id'], 'active': True, 'status': current['status']}, {'$set': {ATTEMPT: attempt}})
        if changed.matched_count != 1:
            _conflict('driver_delivery_status_conflict')
        return {'attempt': attempt, 'order': order, 'dispatch': dispatch}
    return await operational_owner(db, owner, operation, profile=PROFILE)


async def save_provider(db, *, owner, actor, driver, assignment, attempt, confirmed, stamp=None, status=None):
    from operational_atomic import operational_owner
    async def operation(scoped):
        current = await _current(scoped, owner, actor, driver, assignment)
        if current.get('status') == 'delivered':
            return
        stored = current.get(ATTEMPT) or {}
        if (stored.get('token') != attempt['token'] or saved_request(stored) is None
                or stored.get('actor_id') != actor['id'] or stored.get('owner_id') != owner):
            _pending()
        if current.get('status') != ('assigned' if _phase(stored) == 'pickup' else 'out_for_delivery'):
            _conflict('driver_delivery_status_conflict')
        updated = {**stored, 'state': 'confirmed' if confirmed else 'uncertain', 'lease_until': ''}
        if confirmed:
            updated.update(confirmed_at=stamp or _now().isoformat(), provider_status=status)
        changed = await scoped.store_delivery_assignments.update_one({'user_id': owner, 'id': current['id'],
            'driver_id': driver['id'], 'active': True, 'status': current['status'], f'{ATTEMPT}.token': attempt['token']},
            {'$set': {ATTEMPT: updated}})
        if changed.matched_count != 1:
            _conflict('driver_delivery_status_conflict')
    await operational_owner(db, owner, operation, profile=PROFILE)


async def complete_cash_delivery(db, *, owner, actor, driver, assignment, payload, sync_status, read_status, clock):
    from operational_atomic import operational_owner
    from store_delivery_noncash_retry import _persist_pickup
    from store_delivery_delivery_commit import commit_cash_delivery
    reserved = await reserve(db, owner=owner, actor=actor, driver=driver, assignment=assignment, payload=payload)
    while True:
        if 'replay' in reserved:
            return {**reserved['replay'], '_cash_capture_replayed': True}
        attempt = reserved['attempt']
        phase = _phase(attempt)
        if attempt['state'] != 'confirmed':
            try:
                observed = await (sync_status(reserved['order'], phase) if reserved['dispatch']
                    else read_status(reserved['order'], phase))
                status = observed.get('verified_slug') or observed.get('slug')
                if status not in ({'delivering', 'delivered'} if phase == 'pickup' else {'delivered'}):
                    _pending('driver_delivery_provider_confirmation_pending')
            except Exception:
                await save_provider(db, owner=owner, actor=actor, driver=driver, assignment=assignment,
                    attempt=attempt, confirmed=False)
                _pending('driver_delivery_provider_confirmation_pending')
            await save_provider(db, owner=owner, actor=actor, driver=driver, assignment=assignment,
                attempt=attempt, confirmed=True, stamp=clock(), status=status)
            reserved = await reserve(db, owner=owner, actor=actor, driver=driver, assignment=assignment, payload=payload)
            if 'replay' in reserved:
                continue
            attempt = reserved['attempt']
        if phase == 'delivery':
            break
        async def pickup(scoped):
            from store_delivery_payment_evidence_routes import canonical_order_for_assignment
            current = await _current(scoped, owner, actor, driver, assignment)
            order = await canonical_order_for_assignment(scoped, user_id=owner, assignment=current)
            if (order_basis(order) != attempt['order_basis']
                    or money(current.get('delivery_fee_snapshot')) != money(attempt['earning']['amount'])):
                _conflict('driver_delivery_order_changed')
            return await _persist_pickup(scoped, owner=owner, actor=actor, driver=driver, assignment=assignment,
                payload=payload, attempt=attempt, request_fingerprint=lambda p: _fingerprint(request_fields(p)), replay=_completed)
        reserved = await operational_owner(db, owner, pickup, profile=PROFILE)
    fields = request_fields(payload)
    return await commit_cash_delivery(db, owner=owner, actor=actor, driver=driver, assignment=assignment,
        collection=deepcopy(attempt['collection']), earning=deepcopy(attempt['earning']),
        actual_amount=fields['physical_cash_amount'], confirmed_at=attempt['confirmed_at'], salla_slug='delivered', attempt=attempt)
