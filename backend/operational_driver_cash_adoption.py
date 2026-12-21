"""Independent owner-attested historical cash; no native capture or receipt writer."""
from datetime import datetime
from decimal import Decimal
import re

from operational_balance_store import digest
from operational_completed_shipping_admission import build_review_index
from operational_delivery_evidence import _instant, _text
from operational_driver_delivery_adoption import (
    PREFIX as DELIVERY, APPLIED as DELIVERY_APPLIED, SCHEMA as DELIVERY_SCHEMA,
    driver_binding, source_binding, validated as delivery_record, RIYADH, _native_claim,
)

PREFIX = 'owner_driver_cash_adoption:'
APPLIED = 'owner_driver_cash_adoption_applied:'
SCHEMA = 'operational_owner_driver_cash_adoption_v1'


def cash_amount(value):
    try:
        number = Decimal(str(value))
        if (isinstance(value, bool) or not number.is_finite() or number <= 0 or number > 1000000
                or number != number.quantize(Decimal('.01'))):
            raise ValueError()
        return format(number, '.2f')
    except (ValueError, TypeError, ArithmeticError):
        raise ValueError('driver_adoption_cash_amount_invalid') from None


def _prior(state, driver_id, index=None):
    _, _, value, invalid = (index or build_review_index(state)).party_view(
        {'party_type': 'store_driver', 'party_id': driver_id, 'currency': 'SAR'})
    if invalid:
        raise ValueError('driver_adoption_cash_prior_payout_review_required')
    return value


def _unclaimed(state, oid, number, assignments, earnings, collections):
    owner = state['owner_id']
    for row in (*assignments, *earnings, *collections):
        if row.get('user_id') != owner:
            raise ValueError('driver_adoption_cash_owner_mismatch')
        if _native_claim(row, oid, number):
            raise ValueError('driver_adoption_cash_native_evidence_exists')
    facts = state.get('engine', {}).get('facts', {})
    if ('cod:' + oid in state.get('engine', {}).get('obligations', {})
            or 'cod_collection:' + oid in facts):
        raise ValueError('driver_adoption_cash_responsibility_exists')


def candidate(state, source, driver, delivery, *, amount, assignments=(), earnings=(), collections=(), review_index=None):
    owner = state['owner_id']
    raw = (source.get('raw_by_source') or {}).get('salla_direct') or {}
    oid, number = _text(raw.get('id')), _text(raw.get('reference_id') or raw.get('order_number'))
    if (source.get('user_id') != owner or not oid or not number
            or source.get('order_id') is not None and _text(source['order_id']) != oid
            or source.get('order_number') is not None and _text(source['order_number']) != number
            or delivery.get('order_id') != oid or delivery.get('order_number') != number
            or delivery.get('driver_id') != driver.get('id') or driver.get('user_id') != owner
            or driver.get('status') not in (None, 'active') or driver.get('is_active') is False
            or driver.get('active') is False or driver.get('currency', 'SAR') != 'SAR' or not _text(driver.get('name'))
            or any(driver.get(k) for k in ('deleted', 'is_deleted', 'archived', 'is_archived', 'deleted_at'))):
        raise ValueError('driver_adoption_cash_identity_conflict')
    payment = raw.get('payment') or {}
    method = payment.get('method') if isinstance(payment, dict) else None
    if str(method or raw.get('payment_method') or '').lower() not in {'cod', 'cash_on_delivery'}:
        raise ValueError('driver_adoption_cash_original_cod_required')
    total = (raw.get('amounts') or {}).get('total') or raw.get('total')
    currency = total.get('currency', raw.get('currency')) if isinstance(total, dict) else raw.get('currency')
    total = total.get('amount') if isinstance(total, dict) else total
    if currency != 'SAR' or cash_amount(amount) != cash_amount(total):
        raise ValueError('driver_adoption_cash_original_amount_mismatch')
    if delivery.get('schema') == DELIVERY_SCHEMA:
        delivery = delivery_record(delivery, owner=owner, started_at=state['started_at'])
        facts = state.get('engine', {}).get('facts', {})
        if DELIVERY_APPLIED + oid not in facts:
            if (delivery['source_hash'] != digest(source_binding(source))
                    or delivery['driver_hash'] != digest(driver_binding(driver))):
                raise ValueError('driver_adoption_cash_delivery_conflict')
        else:
            from operational_driver_delivery_adoption import _require_saved_fee
            _require_saved_fee(state, delivery)
    _unclaimed(state, oid, number, assignments, earnings, collections)
    return {'schema': SCHEMA, 'order_id': oid, 'order_number': number, 'driver_id': driver['id'],
        'driver_name': driver['name'], 'amount': cash_amount(amount), 'currency': 'SAR',
        'source_hash': digest(source_binding(source)), 'driver_hash': digest(driver_binding(driver)),
        'opening_payout_hash': _prior(state, driver['id'], review_index),
        'delivery_adoption_id': digest([owner, state['started_at'], oid, DELIVERY_SCHEMA]),
        'collection_attested': True, 'remittance_status_at_confirmation': 'not_remitted', 'actual_collection_at': None}


def record(state, value, delivery, *, actor, confirmed_at, preview_hash):
    delivery = delivery_record(delivery, owner=state['owner_id'], started_at=state['started_at'])
    if (actor != state['owner_id'] or delivery['id'] != value['delivery_adoption_id']
            or delivery['driver_id'] != value['driver_id'] or delivery['order_id'] != value['order_id']
            or delivery['order_number'] != value['order_number'] or _instant(confirmed_at) < _instant(delivery['confirmed_at'])):
        raise ValueError('driver_adoption_cash_owner_required')
    result = {**value, 'owner_id': state['owner_id'], 'started_at': state['started_at'],
        'id': digest([state['owner_id'], state['started_at'], value['order_id'], SCHEMA]),
        'confirmed_by': actor, 'confirmed_at': _instant(confirmed_at).isoformat(),
        'preview_hash': preview_hash, 'delivery_adoption_seal': delivery['seal']}
    result['seal'] = digest(result)
    return validated(result, owner=state['owner_id'], started_at=state['started_at'])


def validated(value, *, owner, started_at):
    fields = {'schema', 'owner_id', 'started_at', 'order_id', 'order_number', 'driver_id', 'driver_name',
        'amount', 'currency', 'source_hash', 'driver_hash', 'opening_payout_hash', 'delivery_adoption_id',
        'delivery_adoption_seal', 'collection_attested', 'remittance_status_at_confirmation', 'actual_collection_at',
        'confirmed_by', 'confirmed_at', 'preview_hash', 'id', 'seal'}
    if (not isinstance(value, dict) or set(value) != fields or value.get('schema') != SCHEMA
            or value.get('owner_id') != owner or value.get('confirmed_by') != owner or value.get('started_at') != started_at
            or value.get('collection_attested') is not True or value.get('actual_collection_at') is not None
            or value.get('remittance_status_at_confirmation') != 'not_remitted' or value.get('currency') != 'SAR'
            or not isinstance(value.get('confirmed_at'), str)
            or any(not _text(value.get(key)) for key in ('order_id', 'order_number', 'driver_id', 'driver_name'))
            or any(not re.fullmatch(r'[a-f0-9]{64}', str(value.get(key, ''))) for key in
                ('source_hash', 'driver_hash', 'opening_payout_hash', 'delivery_adoption_id', 'delivery_adoption_seal', 'preview_hash', 'id', 'seal'))
            or value['seal'] != digest({k: v for k, v in value.items() if k != 'seal'})
            or value['id'] != digest([owner, started_at, value['order_id'], SCHEMA])
            or cash_amount(value['amount']) != value['amount']
            or datetime.fromisoformat(value['confirmed_at'].replace('Z', '+00:00')).utcoffset() is None
            or _instant(value['confirmed_at']) < _instant(started_at)):
        raise ValueError('driver_adoption_cash_record_invalid')
    return value


def _saved(state, value):
    row = state.get('engine', {}).get('obligations', {}).get('cod:' + value['order_id']) or {}
    if (row.get('kind') != 'cod' or row.get('party_type') != 'store_driver' or row.get('party_id') != value['driver_id']
            or row.get('currency') != 'SAR' or row.get('direction') != 'receivable'
            or row.get('confirmed') != value['amount'] or row.get('owner_cash_adoption_id') != value['id']):
        raise ValueError('driver_adoption_cash_saved_conflict')


def approved(state, source, register, *, as_of, drivers, assignments, earnings, collections, fee_valid):
    oid = _text((source.get('raw_by_source') or {}).get('salla_direct', {}).get('id'))
    facts = state.get('engine', {}).get('facts', {})
    value = validated(facts[PREFIX + oid], owner=state['owner_id'], started_at=state['started_at'])
    delivery = delivery_record(facts.get(DELIVERY + oid), owner=state['owner_id'], started_at=state['started_at'])
    if (not fee_valid or not register or register.get('party_id') != value['driver_id']
            or delivery['id'] != value['delivery_adoption_id'] or delivery['seal'] != value['delivery_adoption_seal']
            or delivery['driver_id'] != value['driver_id'] or delivery['order_number'] != value['order_number']
            or _instant(value['confirmed_at']) < _instant(delivery['confirmed_at'])
            or _instant(value['confirmed_at']) > _instant(as_of)):
        raise ValueError('driver_adoption_cash_delivery_conflict')
    marker = {'adoption_id': value['id'], 'adoption_seal': value['seal']}
    if APPLIED + oid in facts:
        if facts[APPLIED + oid] != marker:
            raise ValueError('driver_adoption_cash_saved_conflict')
        _saved(state, value)
        return None
    matches = [d for d in drivers if d.get('id') == value['driver_id'] and d.get('user_id') == state['owner_id']]
    if len(matches) != 1:
        raise ValueError('driver_adoption_cash_identity_conflict')
    checked = candidate(state, source, matches[0], delivery, amount=value['amount'], assignments=assignments,
        earnings=earnings, collections=collections)
    if any(checked[k] != value[k] for k in checked):
        raise ValueError('driver_adoption_cash_source_changed')
    return {'order_id': oid, **marker}


def apply_cash(state, events, put, fact, issue, *, as_of):
    facts = state['engine']['facts']
    for event in events:
        oid = str(event.get('order_id') or '')
        value = facts.get(PREFIX + oid)
        try:
            value = validated(value, owner=state['owner_id'], started_at=state['started_at'])
            marker = {'adoption_id': value['id'], 'adoption_seal': value['seal']}
            if event != {'order_id': oid, **marker} or _instant(value['confirmed_at']) > _instant(as_of):
                raise ValueError('driver_adoption_cash_event_invalid')
            if facts.get(DELIVERY_APPLIED + oid) != {'adoption_id': value['delivery_adoption_id'],
                    'adoption_seal': value['delivery_adoption_seal']}:
                raise ValueError('driver_adoption_cash_delivery_conflict')
            if APPLIED + oid in facts:
                if facts[APPLIED + oid] != marker:
                    raise ValueError('driver_adoption_cash_saved_conflict')
                _saved(state, value)
                continue
            _unclaimed(state, oid, value['order_number'], (), (), ())
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            issue(str(exc), oid, party_type='store_driver', party_id=value.get('driver_id') if isinstance(value, dict) else None)
            continue
        put('cod:' + oid, 'cod', value['driver_id'], 'store_driver', 'SAR', confirmed=Decimal(value['amount']),
            direction='receivable', business_date=_instant(value['confirmed_at']).astimezone(RIYADH).date().isoformat(),
            business_date_basis='owner_driver_cash_adoption', owner_cash_adoption_id=value['id'],
            order_id=oid, order_number=value['order_number'], party_name=value['driver_name'],
            custody_amount=value['amount'], collection_amount=value['amount'], payment_method='cash',
            actual_collection_at=None, recorded_at=value['confirmed_at'],
            evidence_ids=[value['id']], recognition_event='owner_driver_cash_adoption')
        fact(APPLIED + oid, marker)
