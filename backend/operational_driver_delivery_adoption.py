"""Owner-attested missing delivery identity/fee; never a cash receipt.

Original native assignments, earnings and collections are read-only. The saved
record is a separate authority, and normal reconciliation alone admits its fee.
"""
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from operational_balance_store import digest
from operational_completed_shipping_admission import build_review_index, recorded_base_fee
from operational_delivery_evidence import _instant, _text, is_store_delivery_carrier
from operational_delivery_register import carrier_fields, order_status

PREFIX = 'owner_driver_delivery_adoption:'
APPLIED = 'owner_driver_delivery_adoption_applied:'
SCHEMA = 'operational_owner_driver_delivery_adoption_v1'
RIYADH = ZoneInfo('Asia/Riyadh')


def source_binding(source):
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    return {**{k: source.get(k) for k in ('user_id', 'order_id', 'order_number', 'order_status',
        'order_status_slug', 'salla_shipping_current', 'g47_salla_snapshot')},
        'raw': {k: raw.get(k) for k in ('id', 'reference_id', 'order_number', 'status', 'date',
            'created_at', 'order_date', 'updated_at', 'date_updated', 'currency', 'payment',
            'payment_method', 'amounts', 'total', 'shipping', 'salla_shipping_current')}}


def driver_binding(driver):
    return {k: driver.get(k) for k in ('user_id', 'id', 'name', 'currency', 'status',
        'active', 'is_active', 'deleted', 'is_deleted', 'archived', 'is_archived', 'deleted_at')}


def fee_amount(value):
    try:
        number = Decimal(str(value))
        if (isinstance(value, bool) or not number.is_finite() or number <= 0
                or number > 10000 or number != number.quantize(Decimal('.01'))):
            raise ValueError
        return format(number, '.2f')
    except (ValueError, TypeError, InvalidOperation, ArithmeticError):
        raise ValueError('driver_adoption_fee_invalid') from None


def created_boundary(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return datetime.combine(day, time.min, RIYADH)
    except (ValueError, TypeError):
        raise ValueError('driver_adoption_created_from_invalid') from None


def _native_claim(row, oid, number):
    return str(row.get('order_id') or '') == oid or str(row.get('order_number') or '') == number


def assignment_binding(row):
    return {key: row.get(key) for key in ('user_id', 'id', 'order_id', 'order_number', 'driver_id',
        'active', 'status', 'assigned_at', 'delivered_at', 'delivery_fee_snapshot', 'currency')}


def _original_assignment(assignments, *, oid, number, driver_id, amount, created, as_of):
    claims = [row for row in assignments if _native_claim(row, oid, number)
        and (row.get('active') is True or row.get('status') == 'delivered' or row.get('delivered_at'))]
    if len(claims) != 1:
        raise ValueError('driver_adoption_original_assignment_conflict')
    row = claims[0]
    try:
        assigned_at = _instant(row.get('assigned_at'))
        valid = (bool(_text(row.get('id'))) and row.get('active') is True
            and str(row.get('order_id') or '') == oid and str(row.get('order_number') or '') == number
            and row.get('driver_id') == driver_id and row.get('currency', 'SAR') == 'SAR'
            and row.get('status') in {'assigned', 'out_for_delivery', 'delivered'}
            and fee_amount(row.get('delivery_fee_snapshot')) == fee_amount(amount)
            and created <= assigned_at <= as_of
            and (not row.get('delivered_at') or row.get('status') == 'delivered'
                and assigned_at <= _instant(row['delivered_at']) <= as_of)
            and sum(item.get('id') == row['id'] for item in assignments) == 1)
    except (ValueError, TypeError, KeyError, ArithmeticError):
        valid = False
    if not valid:
        raise ValueError('driver_adoption_original_assignment_conflict')
    return {'adoption_kind': 'existing_assignment', 'assignment_id': row['id'],
        'assignment_hash': digest(assignment_binding(row))}


def candidate(state, source, driver, *, amount, created_from, as_of,
              assignments=(), earnings=(), collections=(), review_index=None, adoption_kind='missing_driver'):
    owner = state['owner_id']
    raw = (source.get('raw_by_source') or {}).get('salla_direct')
    if source.get('user_id') != owner or not isinstance(raw, dict):
        raise ValueError('driver_adoption_owner_source_mismatch')
    oid, number = _text(raw.get('id')), _text(raw.get('reference_id') or raw.get('order_number'))
    if (not oid or not number or source.get('order_id') is not None and str(source['order_id']) != oid
            or source.get('order_number') is not None and str(source['order_number']) != number):
        raise ValueError('driver_adoption_order_identity_mismatch')
    if (driver.get('user_id') != owner or not _text(driver.get('id')) or not _text(driver.get('name'))
            or driver.get('status') not in (None, 'active') or driver.get('is_active') is False
            or driver.get('active') is False or any(driver.get(k) for k in
                ('deleted', 'is_deleted', 'archived', 'is_archived', 'deleted_at'))
            or driver.get('currency', 'SAR') != 'SAR'):
        raise ValueError('driver_adoption_driver_unavailable')
    watermark = source.get('g47_salla_snapshot') or {}
    if not isinstance(watermark, dict) or watermark.get('requires_authoritative_refresh'):
        raise ValueError('driver_adoption_source_stale')
    if order_status(raw)[0] not in {'delivered', 'تم التوصيل'}:
        raise ValueError('driver_adoption_delivered_required')
    for field in ('order_status', 'order_status_slug'):
        if source.get(field) is not None and order_status({'status': source[field]})[0] not in {'delivered', 'تم التوصيل'}:
            raise ValueError('driver_adoption_status_conflict')
    created = _instant(raw.get('date') or raw.get('created_at') or raw.get('order_date'))
    end = _instant(as_of)
    if not created_boundary(created_from) <= created <= end:
        raise ValueError('driver_adoption_order_outside_period')
    for field in ('updated_at', 'date_updated'):
        if raw.get(field) and _instant(raw[field]) > end:
            raise ValueError('driver_adoption_source_in_future')
    current = carrier_fields(raw, source.get('salla_shipping_current') or {})
    from shipping_companies import normalize_shipping_company
    if (not is_store_delivery_carrier(current)
            or any(normalize_shipping_company(str(current.get(k) or ''))[0] == 'pickup'
                   for k in ('company_code', 'company_name'))):
        raise ValueError('driver_adoption_internal_courier_required')
    for row in (*assignments, *earnings, *collections):
        if row.get('user_id') != owner:
            raise ValueError('driver_adoption_owner_source_mismatch')
    original = {}
    if adoption_kind == 'existing_assignment':
        original = _original_assignment(assignments, oid=oid, number=number, driver_id=driver['id'],
            amount=amount, created=created, as_of=end)
    elif adoption_kind != 'missing_driver':
        raise ValueError('driver_adoption_kind_invalid')
    elif any(_native_claim(a, oid, number) and (a.get('active') is True or a.get('status') == 'delivered'
            or a.get('delivered_at')) for a in assignments):
        raise ValueError('driver_adoption_existing_assignment')
    if any(_native_claim(row, oid, number) for row in (*earnings, *collections)):
        raise ValueError('driver_adoption_existing_native_evidence')
    if recorded_base_fee(state, oid, review_index=review_index):
        raise ValueError('driver_adoption_fee_already_recorded')
    index = review_index or build_review_index(state)
    event = {'party_type': 'store_driver', 'party_id': str(driver['id']), 'currency': 'SAR'}
    _, _, prior_hash, invalid = index.party_view(event)
    if invalid:
        raise ValueError('driver_adoption_prior_payout_review_required')
    return {'order_id': oid, 'order_number': number, 'order_created_at': created.isoformat(),
        'created_from': created_from, 'driver_id': str(driver['id']), 'driver_name': str(driver['name']),
        'amount': fee_amount(amount), 'currency': 'SAR', 'source_hash': digest(source_binding(source)),
        'driver_hash': digest(driver_binding(driver)), 'opening_payout_hash': prior_hash,
        'source_carrier': current, 'source_status': 'delivered', 'collection_attested': False, **original}


def record(state, value, *, actor, confirmed_at, preview_hash):
    if actor != state['owner_id']:
        raise ValueError('driver_adoption_owner_required')
    stamp = _instant(confirmed_at)
    if stamp < _instant(state['started_at']) or stamp < _instant(value['order_created_at']):
        raise ValueError('driver_adoption_confirmation_time_invalid')
    result = {**value, 'schema': SCHEMA, 'owner_id': state['owner_id'], 'started_at': state['started_at'],
        'id': digest([state['owner_id'], state['started_at'], value['order_id'], SCHEMA]),
        'confirmed_by': actor, 'confirmed_at': stamp.isoformat(), 'preview_hash': preview_hash,
        'delivery_attested': True, 'fee_attested': True}
    result['seal'] = digest(result)
    return validated(result, owner=state['owner_id'], started_at=state['started_at'])


def validated(value, *, owner, started_at):
    if (not isinstance(value, dict) or value.get('schema') != SCHEMA or value.get('owner_id') != owner
            or value.get('confirmed_by') != owner or value.get('started_at') != started_at
            or value.get('delivery_attested') is not True or value.get('fee_attested') is not True
            or value.get('collection_attested') is not False or value.get('currency') != 'SAR'
            or value.get('adoption_kind', 'missing_driver') not in {'missing_driver', 'existing_assignment'}
            or (value.get('adoption_kind', 'missing_driver') == 'existing_assignment'
                and (not _text(value.get('assignment_id')) or not isinstance(value.get('assignment_hash'), str)
                    or len(value['assignment_hash']) != 64
                    or any(c not in '0123456789abcdef' for c in value['assignment_hash'])))
            or (value.get('adoption_kind', 'missing_driver') == 'missing_driver'
                and ('assignment_id' in value or 'assignment_hash' in value))
            or any(not _text(value.get(key)) for key in ('id', 'order_id', 'order_number', 'driver_id', 'driver_name', 'source_hash', 'preview_hash', 'driver_hash', 'opening_payout_hash'))
            or value.get('seal') != digest({key: item for key, item in value.items() if key != 'seal'})
            or value.get('id') != digest([owner, started_at, value.get('order_id'), SCHEMA])
            or fee_amount(value.get('amount')) != value.get('amount')
            or not created_boundary(value.get('created_from')) <= _instant(value.get('order_created_at'))
            or not _instant(started_at) <= _instant(value.get('confirmed_at'))
            or _instant(value.get('confirmed_at')) < _instant(value.get('order_created_at'))):
        raise ValueError('driver_adoption_record_invalid')
    return value


def _bound_register(value, register, raw):
    key, label = order_status(raw)
    return {**(register or {}), 'order_id': value['order_id'], 'order_number': value['order_number'],
        'order_created_at': value['order_created_at'], 'recorded_at': (register or {}).get('recorded_at') or value['confirmed_at'],
        'party_type': 'store_driver', 'party_id': value['driver_id'], 'party_name': value['driver_name'],
        'current_status': key, 'current_status_name': label, 'owner_driver_adoption_id': value['id'],
        **({'assignment_id': value['assignment_id']} if value.get('adoption_kind') == 'existing_assignment' else {})}


def _require_saved_fee(state, value):
    key = 'shipping:' + value['order_id'] + ':base_shipping'
    engine = state.get('engine', {})
    charge, proof = engine.get('obligations', {}).get(key) or {}, engine.get('facts', {}).get(key) or {}
    if (charge.get('id') != key or charge.get('kind') != 'shipping' or charge.get('direction') != 'payable'
            or charge.get('party_type') != 'store_driver' or charge.get('party_id') != value['driver_id']
            or charge.get('currency') != 'SAR' or charge.get('confirmed') != value['amount']
            or charge.get('adoption_id') != value['id'] or charge.get('actual_delivery_at') is not None
            or (value.get('adoption_kind') == 'existing_assignment' and charge.get('assignment_id') != value['assignment_id'])
            or charge.get('business_date_basis') != 'owner_driver_delivery_adoption'
            or charge.get('business_date') != _instant(value['confirmed_at']).astimezone(RIYADH).date().isoformat()
            or proof != {'cost': value['amount'], 'currency': 'SAR'}):
        raise ValueError('driver_adoption_saved_fee_conflict')


def approved_for_source(state, source, register, *, as_of, drivers=(), assignments=(), earnings=(), collections=(), review_index=None):
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid = str(raw.get('id') or '')
    value = state.get('engine', {}).get('facts', {}).get(PREFIX + oid)
    if value is None:
        return register, None
    value = validated(value, owner=state['owner_id'], started_at=state['started_at'])
    if _instant(value['confirmed_at']) > _instant(as_of):
        raise ValueError('driver_adoption_confirmation_in_future')
    applied = state.get('engine', {}).get('facts', {}).get(APPLIED + oid)
    if APPLIED + oid in state.get('engine', {}).get('facts', {}):
        # The already recorded service/fee survives later sale cancellation.
        # Source changes cannot silently transfer it to a different driver.
        if applied != {'adoption_id': value['id'], 'adoption_seal': value['seal']}:
            raise ValueError('driver_adoption_saved_conflict')
        _require_saved_fee(state, value)
        if register and register.get('party_id') not in (None, value['driver_id']):
            raise ValueError('driver_adoption_saved_conflict')
        original = {}
        if value.get('adoption_kind') == 'existing_assignment':
            original = _original_assignment(assignments, oid=oid, number=value['order_number'],
                driver_id=value['driver_id'], amount=value['amount'], created=_instant(value['order_created_at']),
                as_of=_instant(as_of))
            if any(original[key] != value[key] for key in ('assignment_id', 'assignment_hash')):
                raise ValueError('driver_adoption_original_assignment_conflict')
        if (any(_native_claim(a, oid, value['order_number']) and (not original or a.get('id') != original['assignment_id'])
                and (a.get('active') is True or a.get('status') == 'delivered' or a.get('delivered_at')) for a in assignments)
                or any(_native_claim(row, oid, value['order_number']) for row in (*earnings, *collections))):
            raise ValueError('driver_adoption_native_evidence_appeared')
        return _bound_register(value, register, raw), None
    # Recheck native claims and all money keys before admitting a pending fee.
    matches = [d for d in drivers if d.get('id') == value['driver_id'] and d.get('user_id') == state['owner_id']]
    if len(matches) != 1:
        raise ValueError('driver_adoption_driver_unavailable')
    checked = candidate(state, source, matches[0],
        amount=value['amount'], created_from=value['created_from'], as_of=as_of,
        assignments=assignments, earnings=earnings, collections=collections, review_index=review_index,
        adoption_kind=value.get('adoption_kind', 'missing_driver'))
    if any(checked[key] != value[key] for key in ('order_id', 'order_number', 'order_created_at',
            'source_hash', 'driver_hash', 'opening_payout_hash')) or any(
                checked.get(key) != value.get(key) for key in ('adoption_kind', 'assignment_id', 'assignment_hash')):
        raise ValueError('driver_adoption_source_changed')
    if register and register.get('party_id') not in (None, value['driver_id']):
        raise ValueError('driver_adoption_existing_assignment')
    bound = _bound_register(value, register, raw)
    return bound, {'order_id': oid, 'adoption_id': value['id'], 'adoption_seal': value['seal']}


def apply_fees(state, events, put, fact, issue, *, as_of):
    for event in events:
        oid = str(event.get('order_id') or '')
        facts = state['engine']['facts']
        value = facts.get(PREFIX + oid)
        try:
            value = validated(value, owner=state['owner_id'], started_at=state['started_at'])
            if _instant(value['confirmed_at']) > _instant(as_of):
                raise ValueError('driver_adoption_confirmation_in_future')
            marker = {'adoption_id': value['id'], 'adoption_seal': value['seal']}
            if event != {'order_id': oid, **marker}:
                raise ValueError('driver_adoption_event_invalid')
            if APPLIED + oid in facts:
                if facts[APPLIED + oid] != marker:
                    raise ValueError('driver_adoption_saved_conflict')
                continue
            if recorded_base_fee(state, oid):
                raise ValueError('driver_adoption_fee_already_recorded')
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            issue(str(exc), oid, party_type='store_driver',
                  party_id=value.get('driver_id') if isinstance(value, dict) else None)
            continue
        key = 'shipping:' + oid + ':base_shipping'
        put(key, 'shipping', value['driver_id'], 'store_driver', 'SAR', confirmed=Decimal(value['amount']),
            business_date=_instant(value['confirmed_at']).astimezone(RIYADH).date().isoformat(),
            business_date_basis='owner_driver_delivery_adoption', fee_component='base_shipping',
            order_id=oid, order_number=value['order_number'], party_name=value['driver_name'],
            recognition_event='owner_driver_delivery_adoption', adoption_id=value['id'],
            actual_delivery_at=None, recorded_at=value['confirmed_at'],
            **({'assignment_id': value['assignment_id']} if value.get('adoption_kind') == 'existing_assignment' else {}))
        fact(key, {'cost': value['amount'], 'currency': 'SAR'})
        fact(APPLIED + oid, marker)
