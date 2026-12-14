"""Exact native Emkan invoice fees; never a customer-payment or bank authority."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json
import re


SCHEMA = 'emkan_native_sale_precision_v1'
CENT = Decimal('.01')
LIMIT = Decimal('999999999999.99')
LABELS = {
    'merchant_invoice_number': 'invoice number', 'provider_order_id': 'order id',
    'order_date': 'order creation date', 'merchant_code': 'merchant code',
    'refund_status': 'refund status', 'po_reference': 'po',
    'original_amount': 'original bill amount', 'refund_amount': 'refunded amount',
    'net_bill_amount': 'net bill amount', 'commission_rate': 'commission rate',
    'commission_amount': 'commission amount', 'refundable_rate': 'refundable commission rate',
    'refundable_amount': 'refundable commission amount',
    'non_refundable_rate': 'non-refundable commission rate',
    'non_refundable_amount': 'non-refundable commission amount', 'fixed_fee': 'fixed fee',
    'total_fee': 'total fee', 'vat_rate': 'vat rate', 'vat_amount': 'vat amount',
    'total_deduction': 'total deduction for emkan', 'settlement_amount': 'settelment',
}
NUMBERS = tuple(k for k in LABELS if k not in {
    'merchant_invoice_number', 'provider_order_id', 'order_date', 'merchant_code',
    'refund_status', 'po_reference'})


def native_invoice_columns(header):
    """Only the explicit native invoice layout enters this narrower contract."""
    stems = [re.split(r'\s*[:(]', re.sub(r'\s+', ' ', str(v or '').strip()).lower(), maxsplit=1)[0].strip()
             for v in header]
    if 'invoice number' not in stems:
        return None  # Existing reference-less pilot evidence stays unchanged.
    columns = {}
    for field, label in LABELS.items():
        hits = [i for i, stem in enumerate(stems) if stem == label]
        if len(hits) > 1:
            raise ValueError('statement_header_ambiguous')
        if hits:
            columns[field] = hits[0]
    return columns


def _text(value, *, limit=256, required=False):
    if value is None:
        if required:
            raise ValueError('statement_order_reference_missing')
        return None
    if isinstance(value, bool):
        raise ValueError('statement_order_reference_invalid')
    text = str(value).strip()
    if not text:
        if required:
            raise ValueError('statement_order_reference_missing')
        return None
    if len(text) > limit or any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError('statement_order_reference_invalid')
    return text


def _number(value):
    if value is None or value == '':
        raise ValueError('statement_amount_missing')
    try:
        if isinstance(value, bool):
            raise ValueError()
        text = str(value).strip()
        if not re.fullmatch(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', text):
            raise ValueError()
        number = Decimal(text)
        if (not number.is_finite() or abs(number) > LIMIT
                or number.as_tuple().exponent < -12 or number < 0):
            raise ValueError()
        return number
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('statement_amount_invalid') from None


def _canonical(number):
    return format(number, 'f').rstrip('0').rstrip('.') if number and '.' in format(number, 'f') else str(number or 0)


def _money(number):
    value = number.quantize(CENT, rounding=ROUND_HALF_UP)
    return format(value if value else Decimal(0), '.2f')


def emkan_sale_terms(source):
    """Re-derive every admitted cent from exact, complete no-refund evidence."""
    try:
        if not isinstance(source, dict) or source.get('schema_version') != SCHEMA:
            raise ValueError('statement_emkan_source_invalid')
        invoice = _text(source.get('invoice_number'), limit=32, required=True)
        if not re.fullmatch(r'[1-9]\d{0,31}', invoice):
            raise ValueError('statement_order_reference_invalid')
        _text(source.get('provider_order_id'), limit=160, required=True)
        _text(source.get('po_reference'))  # Preserved, never treated as a capture reference.
        try:
            day = date.fromisoformat(source['order_date'])
        except (ValueError, TypeError):
            raise ValueError('statement_event_date_invalid') from None
        if source.get('refund_status') != 'NO REFUND':
            raise ValueError('statement_event_unsupported')
        raw = source.get('raw')
        if not isinstance(raw, dict) or set(raw) != set(NUMBERS):
            raise ValueError('statement_emkan_source_invalid')
        values = {key: _number(raw[key]) for key in NUMBERS}
        gross, fee, vat, deduction, net = (values[k] for k in (
            'original_amount', 'total_fee', 'vat_amount', 'total_deduction', 'settlement_amount'))
        if (gross <= 0 or gross != gross.quantize(CENT)
                or values['refund_amount'] or values['refundable_amount']
                or values['net_bill_amount'] != gross):
            raise ValueError('statement_event_unsupported')
        if any(values[k] > 100 for k in ('commission_rate', 'refundable_rate', 'non_refundable_rate', 'vat_rate')):
            raise ValueError('statement_amount_invalid')
        if fee != values['commission_amount'] + values['non_refundable_amount'] + values['fixed_fee']:
            raise ValueError('statement_fee_component_mismatch')
        if vat != fee * values['vat_rate'] / 100:
            raise ValueError('statement_emkan_source_tax_mismatch')
        if deduction != fee + vat or gross != net + deduction:
            raise ValueError('statement_transfer_mismatch')
        # Fixed fees are declared cent amounts in this format. An unknown
        # fractional fixed price needs its own reviewed source contract.
        if values['fixed_fee'] != values['fixed_fee'].quantize(CENT):
            raise ValueError('statement_fee_component_mismatch')
        total, tax, reported = map(lambda n: Decimal(_money(n)), (deduction, vat, fee))
        booked_net = total - tax
        adjustment = booked_net - reported
        if abs(adjustment) > CENT or Decimal(_money(net)) + total != gross:
            raise ValueError('statement_emkan_source_rounding_conflict')
        return {
            'order_number': invoice, 'event_date': day.isoformat(), 'principal_amount': _money(gross),
            'fee_net': _money(booked_net), 'fee_vat': _money(tax), 'fee_total': _money(total),
            'reported_fee_net': _money(reported), 'source_rounding_adjustment': _money(adjustment),
            'transferred_amount': _money(net),
            'fee_variable_net': _money(values['commission_amount'] + values['non_refundable_amount']),
            'fee_fixed_net': _money(values['fixed_fee']), 'fee_vat_rate': format(values['vat_rate'] / 100, 'f'),
        }
    except (KeyError, TypeError, InvalidOperation, OverflowError):
        raise ValueError('statement_emkan_source_invalid') from None


def normalize_native_sale(raw, columns, position, statement_ref):
    def get(field):
        index = columns.get(field)
        return raw[index] if index is not None and index < len(raw) else None
    if all(get(k) in (None, '') for k in ('merchant_invoice_number', 'provider_order_id', 'original_amount', 'net_bill_amount')):
        return None
    source = {'schema_version': SCHEMA, 'invoice_number': None, 'provider_order_id': None,
              'po_reference': None, 'order_date': None, 'refund_status': None, 'raw': {}}
    row = {'id': f'row:{position}', 'source_row': position, 'provider': 'emkan',
        'order_number': None, 'provider_order_id': None, 'event_type': 'unsupported',
        'event_reference': None, 'event_date': None, 'date_precision': None, 'native_currency': 'SAR',
        **{key: None for key in ('principal_amount', 'fee_net', 'fee_vat', 'fee_total', 'transferred_amount',
            'fee_variable_net', 'fee_fixed_net', 'fee_vat_rate', 'reported_fee_net', 'source_rounding_adjustment')},
        'fee_component_issues': [], 'payment_method': 'emkan', 'plan_id': None,
        'installments': None, 'merchant_account': None, 'statement_reference': statement_ref, 'blockers': []}
    try:
        invoice = _text(get('merchant_invoice_number'), limit=32, required=True)
        source['invoice_number'] = re.sub(r'\.0+$', '', invoice)
        source['provider_order_id'] = _text(get('provider_order_id'), limit=160, required=True)
        source['po_reference'] = _text(get('po_reference'))
        stamp = get('order_date')
        source['order_date'] = (stamp.date().isoformat() if isinstance(stamp, datetime)
            else stamp.isoformat() if isinstance(stamp, date) else _text(stamp, required=True))
        source['refund_status'] = (_text(get('refund_status')) or '').upper()
        row['order_number'] = source['invoice_number']
        row['provider_order_id'] = source['provider_order_id']
        row['merchant_account'] = _text(get('merchant_code'), limit=160)
        for key in NUMBERS:
            source['raw'][key] = _canonical(_number(get(key)))
        row.update(emkan_sale_terms(source), event_type='sale', date_precision='day')
    except ValueError as exc:
        row['blockers'] = sorted({str(exc), 'statement_event_unsupported'})
    row['emkan_source'] = source
    return row


def check_emkan_event(event, order):
    """Fee projection requires this source and an existing same-currency fact."""
    event_source = event.get('source') or {}
    source = event_source.get('emkan_source')
    terms = emkan_sale_terms(source)
    context = event_source.get('emkan_row_context')
    if not isinstance(context, dict) or set(context) != {'merchant_account', 'statement_reference'}:
        raise ValueError('provider_statement_fee_emkan_source_invalid')
    if (_text(context['merchant_account'], limit=160) != context['merchant_account']
            or _text(context['statement_reference']) != context['statement_reference']):
        raise ValueError('provider_statement_fee_emkan_source_invalid')
    # The original intake fingerprint excludes only the source locator and
    # blockers. Rebuild that exact accepted row instead of trusting copied
    # decimal evidence or newly supplied metadata on a later balance read.
    row = {'provider': 'emkan', 'provider_order_id': source['provider_order_id'],
        'event_type': 'sale', 'event_reference': None, 'date_precision': 'day',
        'native_currency': 'SAR', 'fee_component_issues': [], 'payment_method': 'emkan',
        'plan_id': None, 'installments': None, **context, **terms, 'emkan_source': source}
    fingerprint = sha256(json.dumps(row, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode()).hexdigest()
    if (event.get('kind') != 'capture' or event.get('native_currency') != 'SAR'
            or order.get('currency') != 'SAR' or 'statement_fx' in event
            or event_source.get('payment_method') != 'emkan'
            or event_source.get('row_fingerprint') != fingerprint
            or str(order.get('order_number')) != terms['order_number']
            or event.get('event_date') != terms['event_date']
            or event.get('date_precision') != 'day'
            or (event.get('covered_event') or {}).get('kind') != 'fact'
            or (event.get('covered_event') or {}).get('financial_effect') != 'fee_only'
            or any(event.get(k) != terms[k] for k in (
                'principal_amount', 'fee_net', 'fee_vat', 'fee_total', 'reported_fee_net', 'source_rounding_adjustment'))):
        raise ValueError('provider_statement_fee_emkan_source_invalid')
    return terms
