"""Metadata/pickup-only cash-attempt capability; cannot insert money rows."""
import re
from datetime import datetime

from fastapi import HTTPException


def valid_attempt(value, owner, query):
    from operational_atomic import _DRIVER_CASH_INSERTS
    from store_delivery_cash_retry import KIND, saved_request
    if (not isinstance(value, dict) or value.get('kind') != KIND
            or value.get('owner_id') != owner or value.get('driver_id') != query.get('driver_id')
            or value.get('assignment_id') != query.get('id') or not value.get('actor_id')
            or set(value) - {'kind', 'owner_id', 'actor_id', 'driver_id', 'assignment_id', 'token', 'fingerprint', 'state', 'phase', 'started_at', 'lease_until',
                'collection', 'earning', 'request_payload', 'order_basis', 'workflow_binding', 'confirmed_at', 'provider_status'}
            or not re.fullmatch(r'[a-f0-9]{32}', str(value.get('token', '')))
            or not re.fullmatch(r'[a-f0-9]{64}', str(value.get('fingerprint', '')))
            or value.get('phase') not in {'pickup', 'delivery'}
            or value.get('state') not in {'dispatching', 'reconciling', 'uncertain', 'confirmed'}
            or value.get('provider_status') is not None and value['provider_status'] not in {'delivering', 'delivered'}):
        return False
    for field, name in (('collection', 'store_delivery_collections'), ('earning', 'store_delivery_driver_earnings')):
        row = value.get(field)
        if (not isinstance(row, dict) or set(row) - _DRIVER_CASH_INSERTS[name]
                or row.get('user_id') != owner or row.get('assignment_id') != query.get('id')
                or row.get('driver_id') != query.get('driver_id') or row.get('accounting_status') != 'operational_only'
                or row.get('ledger_txn_group_id') is not None or row.get('accounting_operation_id') is not None):
            return False
    collection, earning = value['collection'], value['earning']
    if (collection.get('payment_method') != 'cash' or collection.get('amount_source') != 'unified_orders.remaining_amount'
            or collection.get('receipt_reference') or collection.get('bank_account_id')
            or earning.get('status') != 'due' or collection.get('order_id') != earning.get('order_id')
            or collection.get('order_number') != earning.get('order_number')):
        return False
    for key in ('started_at', 'lease_until', 'confirmed_at'):
        stamp = value.get(key)
        if key == 'started_at' or stamp:
            try:
                if not isinstance(stamp, str) or datetime.fromisoformat(stamp).utcoffset() is None:
                    return False
            except (TypeError, ValueError):
                return False
    if value['state'] == 'confirmed' and (not value.get('confirmed_at') or
            value.get('provider_status') not in ({'delivering', 'delivered'} if value['phase'] == 'pickup' else {'delivered'})):
        return False
    binding = value.get('workflow_binding')
    if (not isinstance(binding, dict) or type(binding.get('present')) is not bool
            or set(binding) - {'present', 'row_id', 'row_id_type', 'order_number', 'assignment_id', 'driver_profile_id'}
            or binding['present'] and binding.get('assignment_id') != query.get('id')):
        return False
    basis = value.get('order_basis')
    if (not isinstance(basis, dict) or set(basis) != {'order_id', 'order_number', 'currency', 'total',
            'payment_method', 'shipping_company', 'shipping_company_code', 'current_carrier'}
            or str(collection.get('order_id')) != basis.get('order_id')
            or str(collection.get('order_number')) != basis.get('order_number')):
        return False
    try:
        return saved_request(value) is not None
    except (HTTPException, ValueError, TypeError, KeyError, ArithmeticError):
        return False


def valid_insert(name, doc, owner):
    return (name == 'store_delivery_events' and isinstance(doc, dict) and doc.get('user_id') == owner
        and set(doc) == {'id', 'user_id', 'event_type', 'assignment_id', 'driver_id', 'order_id',
            'order_number', 'salla_status_slug', 'occurred_at', 'actor_account_user_id'}
        and doc.get('event_type') == 'store_delivery_out_for_delivery'
        and doc.get('salla_status_slug') in {'delivering', 'delivered'})


def valid_update(name, query, update, owner, kwargs):
    from operational_atomic import _DRIVER_CASH_UNSETS
    from store_delivery_noncash_retry import ATTEMPT
    if (kwargs.get('upsert') or not isinstance(update, dict) or not set(update) <= {'$set', '$unset'}
            or not isinstance(update.get('$set'), dict) or not isinstance(update.get('$unset', {}), dict)
            or not set(update.get('$unset', {})) <= _DRIVER_CASH_UNSETS.get(name, set())):
        return False
    values = update['$set']
    if name == 'store_delivery_assignments':
        if (query.get('status') not in {'assigned', 'out_for_delivery'} or query.get('active') is not True
                or not query.get('id') or not query.get('driver_id') or ATTEMPT not in values
                or not valid_attempt(values[ATTEMPT], owner, query)):
            return False
        if set(values) == {ATTEMPT}:
            return not update.get('$unset')
        return (query['status'] == 'assigned' and values.get('status') == 'out_for_delivery'
            and bool(re.fullmatch(r'[a-f0-9]{32}', str(query.get(ATTEMPT + '.token', ''))))
            and set(values) == {'status', 'out_for_delivery_at', 'updated_at', 'salla_status_slug',
                'salla_status_updated_at', ATTEMPT})
    if name == 'unified_orders':
        return (set(values) == {'store_delivery_status', 'store_delivery_updated_at',
            'store_delivery_salla_status_slug', 'store_delivery_salla_status_updated_at'}
            and values.get('store_delivery_status') == 'out_for_delivery'
            and values.get('store_delivery_salla_status_slug') in {'delivering', 'delivered'})
    if name == 'order_review_workflows':
        return (set(values) == {'stage', 'store_courier_assignment_state', 'store_courier_picked_up_at',
            'store_courier_picked_up_by_id', 'updated_at'} and values.get('stage') == 'delivering'
            and values.get('store_courier_assignment_state') == 'delivering')
    return False


def valid_completion_insert(name, doc, owner):
    return (name == 'store_delivery_events' and doc.get('user_id') == owner
        and set(doc) == {'id', 'user_id', 'event_type', 'assignment_id', 'driver_id', 'order_id',
            'order_number', 'target_status', 'evidence_reference', 'evidence_url', 'occurred_at', 'actor_account_user_id'}
        and doc.get('event_type') == 'store_delivery_status_evidence' and doc.get('target_status') == 'delivered')


def completion_fields(name, query, update):
    """Only the fenced final capture may consume an attempt or bind its photo."""
    from store_delivery_noncash_retry import ATTEMPT
    values = update.get('$set', {})
    empty = frozenset()
    if name == 'store_delivery_assignments':
        if (query.get('active') is not True or not query.get('id') or not query.get('driver_id')
                or query.get('status') != 'out_for_delivery' or values.get('status') != 'delivered'
                or not re.fullmatch(r'[a-f0-9]{32}', str(query.get(ATTEMPT + '.token', '')))
                or not re.fullmatch(r'[a-f0-9]{64}', str(values.get('cash_delivery_request_fingerprint', '')))
                or ATTEMPT not in update.get('$unset', {})):
            return empty, empty
        return frozenset({'cash_delivery_request_fingerprint', 'delivery_status_evidence_reference',
            'delivery_status_evidence_url', 'delivery_status_evidence_at'}), frozenset({ATTEMPT})
    if name == 'unified_orders' and values.get('store_delivery_status') == 'delivered':
        return frozenset({'store_delivery_status_evidence_reference', 'store_delivery_status_evidence_url',
            'store_delivery_status_evidence_at'}), empty
    if name == 'store_delivery_customer_conversation_evidence' and (
            query.get('status') == 'uploaded' and query.get('token') and query.get('driver_id')
            and query.get('assignment_id') and values.get('status') == 'bound'
            and values.get('bound_at') and values.get('bound_event_id')):
        return frozenset({'status', 'bound_at', 'bound_event_id'}), empty
    return empty, empty
