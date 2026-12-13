"""Strict, read-only XLSX evidence for the operational statement workflow.

The legacy importer intentionally has permissive display defaults. Those defaults
are not payment proof: this adapter reads original cells, retains missing values,
and checks signed fee/tax/net arithmetic before a row can be reconciled. Nothing
here writes orders, balances, payments or bank transfers.
"""
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO, StringIO
import json
import csv
import re

import openpyxl

from settlements_import.parsers import salla, tabby, tamara, emkan
from settlements_import.utils import normalize_payment_method

SCHEMA = 'operational_statement_v1'
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ROWS = 10000
MAX_SHEETS = 20
MAX_EVIDENCE_BYTES = 8 * 1024 * 1024
CENT = Decimal('.01')
ZERO = Decimal(0)


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(',', ':')).encode()).hexdigest()


def _text(value):
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _reference(value):
    text = _text(value)
    return re.sub(r'\.0+$', '', text) if text else None


def _amount(value, blocks):
    if value is None or value == '':
        blocks.append('statement_amount_missing')
        return None
    try:
        if isinstance(value, bool):
            raise ValueError()
        text = str(value).strip().replace('\u200e', '').replace('\u200f', '')
        if ',' in text and not re.fullmatch(r'-?\d{1,3}(,\d{3})+(\.\d+)?', text):
            raise ValueError()
        number = Decimal(text.replace(',', ''))
        if not number.is_finite() or abs(number) > Decimal('999999999999.99'):
            raise ValueError()
        rounded = number.quantize(CENT)
        # Excel numeric cells can retain sub-cent binary noise. Do not round
        # source decimal strings or genuinely fractional minor units silently.
        if number != rounded and not (isinstance(value, float) and abs(number - rounded) < Decimal('.000000001')):
            raise ValueError()
        return format(rounded if rounded else ZERO, '.2f')
    except (ValueError, TypeError, InvalidOperation):
        blocks.append('statement_amount_invalid')
        return None


def _currency(value):
    value = _text(value)
    if value and re.fullmatch(r'[A-Za-z]{3}', value):
        return value.upper()
    return None


def _vat_fraction(value, issues):
    """Retain a declared fractional or explicit-percent rate, not an inferred tax."""
    if value in (None, ''):
        issues.append('statement_tax_rate_missing')
        return None
    try:
        if isinstance(value, bool):
            raise ValueError()
        raw = str(value).strip()
        percentage = raw.endswith('%')
        number = Decimal(raw[:-1] if percentage else raw)
        if percentage:
            number /= 100
        if not number.is_finite() or not ZERO <= number <= 1:
            raise ValueError()
        return format(number, 'f')
    except (ValueError, InvalidOperation):
        issues.append('statement_tax_rate_invalid')
        return None


def _day(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _text(value)
    if not text:
        return None
    for form in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.strptime(text, form).date().isoformat()
        except ValueError:
            continue
    return None


def _cell(row, cols, field):
    index = cols.get(field)
    return row[index] if index is not None and index < len(row) else None


def _unique_headers(row, cols):
    # Legacy maps select the first matching display column. Financial evidence
    # cannot silently choose between two copies of the same source column.
    labels = [salla._normalize_ar(re.sub(r'\s+', ' ', str(value or '').strip())).lower() for value in row]
    counts = Counter(label for label in labels if label)
    if any(counts[labels[index]] != 1 for index in cols.values()):
        raise ValueError('statement_header_ambiguous')


def _sniff(workbook):
    found = []
    if len(workbook.worksheets) > MAX_SHEETS:
        raise ValueError('statement_sheet_limit')
    for sheet in workbook.worksheets:
        if sheet.calculate_dimension() in {'A1', 'A1:A1'} and hasattr(sheet, 'reset_dimensions'):
            sheet.reset_dimensions()
        preview = list(sheet.iter_rows(values_only=True, max_row=30, max_col=60))
        providers = set()
        for row in preview:
            cells = {str(v).strip().lower() for v in row if v is not None}
            if {'order number', 'refundable commission', 'transferred amount'} <= cells:
                providers.add('tabby')
            if {'tamara order id', 'merchant order id', 'event amount'} <= cells:
                providers.add('tamara')
            if 'رقم الطلب' in cells and any('إجمالي الطلب' in v for v in cells) and any('الرسوم' in v for v in cells):
                providers.add('salla')
            # Native Emkan headers append descriptions after ':' or ' ('.
            if 'order id' in cells and {'total deduction for emkan', 'net bill amount'} <= {
                re.split(r'\s*[:(]', label, maxsplit=1)[0].rstrip() for label in cells
            }:
                providers.add('emkan')
        found.extend((provider, sheet) for provider in providers)
    if not found:
        raise ValueError('statement_provider_unknown')
    if len(found) != 1:
        raise ValueError('statement_provider_ambiguous')
    return found[0]


def _normalize_row(provider, raw, cols, position, *, statement_ref, salla_currency=None):
    if provider == 'emkan' and 'merchant_invoice_number' in cols:
        from operational_emkan_statement import normalize_native_sale
        return normalize_native_sale(raw, cols, position, statement_ref)
    get = lambda field: _cell(raw, cols, field)
    blocks = []
    installments = None
    variable_net = fixed_net = vat_rate = None
    component_issues = []
    if provider == 'tabby':
        order = _reference(get('order_number'))
        payout = any(str(v or '').strip().lower().startswith('payout fee') for v in raw[:10])
        source_type = str(get('event_type') or '').strip().lower()
        # Native exports end with a single-cell explanatory note. Skip only
        # that non-financial footer; a note beside any event/amount stays visible.
        if (not payout and not source_type and order and order.lower().startswith('note:')
                and sum(_text(value) is not None for value in raw) == 1):
            return None
        if not payout and not source_type and (not order or order.lower() in {'total', 'grand total', 'subtotal'}):
            return None
        kind = ('settlement_fee' if payout else 'sale' if source_type == 'sale'
                else 'refund' if source_type in {'refund', 'partial refund'} else 'unsupported')
        principal = '0.00' if payout else _amount(get('order_amount'), blocks)
        fee, tax, net = (_amount(get(k), blocks) for k in ('total_fee', 'vat_amount', 'transferred_amount'))
        ccy, stamp = _currency(get('currency')), _day(get('event_date'))
        plan = _text(get('product_type')) if not payout else None
        method, provider_order, event_reference = 'tabby', None, None
        account = _text(get('merchant_code'))
        if not payout:
            components = [_amount(get(k), blocks) for k in ('refundable_commission', 'non_refundable_commission', 'fixed_fee')]
            fixed_net = components[2]
            if all(value is not None for value in components[:2]):
                variable_net = format(sum(map(Decimal, components[:2]), ZERO), '.2f')
            vat_rate = _vat_fraction(get('vat_rate'), component_issues)
            if fee is not None and all(v is not None for v in components) and sum(map(Decimal, components), ZERO) != Decimal(fee):
                blocks.append('statement_fee_component_mismatch')
        deduction = _amount(get('total_deduction'), blocks) if get('total_deduction') is not None else None
        if not payout and get('total_deduction') is None:
            blocks.append('statement_deduction_missing')
    elif provider == 'tamara':
        order = _reference(get('merchant_order_id'))
        if order and order.lower() in {'total', 'credit total', 'subtotal'}:
            return None
        source_type = str(get('event') or '').strip().lower()
        if not order and not source_type and not get('tamara_order_id'):
            return None
        kind = ('sale' if source_type in {'captured', 'capture'} else 'refund' if source_type in {'refunded', 'refund'}
                else 'canceled_fee' if source_type in {'canceled', 'cancelled', 'cancel'} else 'unsupported')
        principal = '0.00' if kind == 'canceled_fee' else _amount(get('event_amount'), blocks)
        fee, tax, net = (_amount(get(k), blocks) for k in ('total_fees', 'vat', 'total_payable'))
        variable_net = _amount(get('variable_fees'), component_issues)
        fixed_net = _amount(get('fixed_fees'), component_issues)
        # This native format gives VAT money, but no explicit VAT rate.
        component_issues.append('statement_tax_rate_missing')
        if (fee is not None and variable_net is not None and fixed_net is not None
                and Decimal(variable_net) + Decimal(fixed_net) != Decimal(fee)):
            blocks.append('statement_fee_component_mismatch')
        ccy = _currency(get('currency'))
        stamp = _day(get('event_date'))
        provider_order = _reference(get('tamara_order_id'))
        # Tamara Order ID identifies the order, not each capture/refund event.
        event_reference = None
        plan, method, account = _text(get('payment_type')), 'tamara', None
        count = get('installments')
        if count not in (None, '') and not isinstance(count, bool):
            try:
                value = Decimal(str(count))
                if value.is_finite() and 0 < value <= 120 and value == int(value):
                    installments = int(value)
            except (ValueError, InvalidOperation, OverflowError):
                pass
        deduction = None
    elif provider == 'emkan':
        # An original Emkan file can mix a paid sale and its refund within one
        # source row. Preserve the evidence for human review rather than
        # fabricating separate capture/refund journals from the net amount.
        order = _reference(get('provider_order_id'))
        if not order and get('original_amount') in (None, '') and get('net_bill_amount') in (None, ''):
            return None
        kind = 'unsupported'  # no financial effects from this intake pilot
        principal = _amount(get('net_bill_amount'), blocks)
        fee, tax, net = (_amount(get(k), blocks) for k in ('total_fee', 'vat_amount', 'settlement_amount'))
        deduction = _amount(get('total_deduction'), blocks) if get('total_deduction') is not None else None
        ccy = 'SAR'  # Verified original Emkan merchant XLSX is SAR-denominated.
        stamp = _day(get('order_date'))
        provider_order = order
        event_reference = _reference(get('po_reference'))
        method, plan, account = 'emkan', None, _text(get('merchant_code'))
        component_issues.append('statement_fee_components_unavailable')
        blocks.append('statement_event_unsupported')
    else:
        order = _reference(get('order_number'))
        if order and order.lower() in {'total', 'الإجمالي', 'المجموع'}:
            return None
        if not order and get('gross_amount') is None and get('net_amount') is None:
            return None
        principal = _amount(get('gross_amount'), blocks)
        fee, tax, net = (_amount(get(k), blocks) for k in ('payment_fee', 'payment_vat', 'net_amount'))
        source_method = _text(get('payment_method')) or ''
        wallet = salla._is_wallet_recharge(source_method, 0, 0)
        kind = 'salla_purchase' if wallet else ('refund' if principal is not None and Decimal(principal) < 0 else 'sale')
        ccy, stamp = salla_currency, None
        method = 'wallet_recharge' if wallet else normalize_payment_method(source_method)
        plan, account, provider_order, event_reference, deduction = None, None, None, None, None
        component_issues.append('statement_fee_components_unavailable')

    if not ccy and kind != 'settlement_fee':
        blocks.append('statement_currency_missing')
    if kind in {'sale', 'refund'}:
        if not order:
            blocks.append('statement_order_reference_missing')
        elif len(order) > 160 or any(ord(ch) < 32 or ord(ch) == 127 for ch in order):
            blocks.append('statement_order_reference_invalid')
        if provider != 'salla' and stamp is None:
            blocks.append('statement_event_date_invalid' if get('event_date') not in (None, '') else 'statement_event_date_missing')
    if kind == 'unsupported':
        blocks.append('statement_event_unsupported')
    if principal is not None:
        signed_principal = Decimal(principal)
        if kind == 'sale' and signed_principal <= 0 or kind == 'refund' and signed_principal >= 0:
            blocks.append('statement_principal_sign_invalid')
        if kind in {'sale', 'refund'} and not method:
            blocks.append('statement_payment_method_missing')
    else:
        signed_principal = None
    total = format(Decimal(fee) + Decimal(tax), '.2f') if fee is not None and tax is not None else None
    if total is not None and net is not None and signed_principal is not None:
        if signed_principal - Decimal(total) != Decimal(net):
            blocks.append('statement_transfer_mismatch')
        if deduction is not None and Decimal(deduction) != Decimal(total):
            blocks.append('statement_deduction_mismatch')
        if kind == 'sale' and (Decimal(fee) < 0 or Decimal(tax) < 0):
            blocks.append('statement_fee_sign_invalid')
    if kind == 'sale' and any(value is not None and Decimal(value) < 0 for value in (variable_net, fixed_net)):
        blocks.append('statement_fee_sign_invalid')
    result = {
        'id': f'row:{position}', 'source_row': position, 'provider': provider,
        'order_number': None if kind == 'settlement_fee' else order,
        'provider_order_id': provider_order, 'event_type': kind,
        'event_reference': event_reference, 'event_date': stamp,
        'date_precision': 'day' if stamp else None, 'native_currency': ccy,
        'principal_amount': format(abs(signed_principal), '.2f') if signed_principal is not None else None,
        'fee_net': fee, 'fee_vat': tax, 'fee_total': total, 'transferred_amount': net,
        'fee_variable_net': variable_net, 'fee_fixed_net': fixed_net, 'fee_vat_rate': vat_rate,
        'fee_component_issues': sorted(set(component_issues)),
        'payment_method': method, 'plan_id': plan, 'installments': installments, 'merchant_account': account,
        'statement_reference': statement_ref, 'blockers': sorted(set(blocks)),
    }
    return result


def normalize_statement(content: bytes) -> dict:
    """Return typed source evidence; row blockers prevent automatic acceptance."""
    if not isinstance(content, bytes) or not content or len(content) > MAX_FILE_BYTES:
        raise ValueError('statement_file_invalid')
    # PayPal's official Activity Download is UTF-8 CSV, not XLSX. It is
    # normalized as evidence only, never a synthetic customer capture.
    if not content.startswith(b'PK'):
        try:
            header = next(csv.reader(StringIO(content[:8192].decode('utf-8-sig')), strict=True))
        except (UnicodeError, ValueError, StopIteration, csv.Error):
            header = []
        if {'Date', 'Type', 'Status', 'Currency', 'Gross', 'Fee', 'Net', 'Transaction ID'} <= set(header):
            from operational_paypal_activity_csv import normalize_paypal_csv
            return normalize_paypal_csv(content)
        if {'Date', 'Transaction ID'} <= set(header):
            raise ValueError('statement_provider_unknown')
    try:
        workbook = openpyxl.load_workbook(BytesIO(content), data_only=True, read_only=True, keep_links=False)
    except Exception:
        raise ValueError('statement_file_invalid') from None
    try:
        provider, sheet = _sniff(workbook)
        # Bound source rows before materializing a workbook into memory. Blank
        # tail rows do not permit silently truncating a financial statement.
        raw_rows = list(sheet.iter_rows(values_only=True, max_row=MAX_ROWS + 32, max_col=60))
        if len(raw_rows) >= MAX_ROWS + 32:
            raise ValueError('statement_row_limit')
        if provider == 'salla':
            header_index = next(i for i, row in enumerate(raw_rows[:30]) if 'رقم الطلب' in row)
            cols = salla._find_column_indices(list(raw_rows[header_index]))
            ref = salla._extract_invoice_number(sheet.title) or None
            preamble = {}
            money_headers = [str(_cell(raw_rows[header_index], cols, k) or '') for k in ('gross_amount', 'payment_fee', 'net_amount')]
            source_ccy = 'SAR' if all(re.search(r'ر\.?\s*س|\bSAR\b', v, re.IGNORECASE) for v in money_headers) else None
        else:
            parser = tabby if provider == 'tabby' else tamara if provider == 'tamara' else emkan
            header_index, cols = parser._find_header_row(raw_rows)
            if provider == 'tamara':
                # The native percentage header precedes the money header;
                # a substring match would read 7% as a fee of 7 currency units.
                cols = dict(cols)
                cols.pop('variable_fees', None)
                for index, label in enumerate(raw_rows[header_index]):
                    if str(label or '').strip().lower() == 'tamara variable fees':
                        cols['variable_fees'] = index
                        break
            preamble = parser._read_preamble(raw_rows, header_index)
            ref, source_ccy = preamble.get('statement_id') or None, 'SAR' if provider == 'emkan' else None
            if provider == 'emkan':
                from operational_emkan_statement import native_invoice_columns
                native_columns = native_invoice_columns(raw_rows[header_index])
                if native_columns is not None:
                    cols = native_columns
        _unique_headers(raw_rows[header_index], cols)
        rows = []
        for index, raw in enumerate(raw_rows[header_index + 1:], start=header_index + 2):
            if not any(value not in (None, '') for value in raw):
                continue
            row = _normalize_row(provider, raw, cols, index, statement_ref=ref, salla_currency=source_ccy)
            if row is not None:
                rows.append(row)
        if not rows:
            raise ValueError('statement_rows_missing')
        if len(rows) > MAX_ROWS:
            raise ValueError('statement_row_limit')
        currencies = {r['native_currency'] for r in rows if r['native_currency']}
        currency = next(iter(currencies)) if len(currencies) == 1 else None
        accounts = {r['merchant_account'] for r in rows if r['merchant_account']}
        if preamble.get('tamara_merchant_id'):
            accounts.add(preamble['tamara_merchant_id'])
        merchant = next(iter(accounts)) if len(accounts) == 1 else None
        for row in rows:
            if row['event_type'] == 'settlement_fee' and not row['native_currency']:
                row['native_currency'] = currency
                if not currency:
                    row['blockers'].append('statement_currency_missing')
            if len(currencies) > 1:
                row['blockers'].append('statement_currency_conflict')
            if len(accounts) > 1:
                row['blockers'].append('statement_merchant_conflict')
            # Source position is a locator, not an economic event identity.
            row['row_fingerprint'] = _digest({k: v for k, v in row.items() if k not in {'id', 'source_row', 'blockers'}})
        counts = Counter(r['row_fingerprint'] for r in rows)
        for row in rows:
            if counts[row['row_fingerprint']] > 1:
                row['blockers'].append('statement_duplicate_row_ambiguous')
        totals = {k: ZERO for k in ('capture_principal', 'refund_principal', 'fee_net', 'fee_vat', 'fee_total',
                                   'transferred_amount', 'payout_fee_total', 'wallet_deductions')}
        unavailable = set()
        for row in rows:
            kind = row['event_type']
            fields = {'transferred_amount': 'transferred_amount'}
            if kind == 'settlement_fee':
                fields['payout_fee_total'] = 'fee_total'
            elif kind == 'salla_purchase':
                fields['wallet_deductions'] = 'principal_amount'
            else:
                fields.update({k: k for k in ('fee_net', 'fee_vat', 'fee_total')})
                if kind in {'sale', 'refund'}:
                    fields['capture_principal' if kind == 'sale' else 'refund_principal'] = 'principal_amount'
            for dest, source in fields.items():
                value = row[source]
                if value is None or len(currencies) > 1:
                    unavailable.add(dest)
                else:
                    totals[dest] += Decimal(value)
        result = {'schema_version': SCHEMA, 'provider': provider, 'statement_reference': ref,
                  'merchant_account': merchant, 'currency': currency,
                  'statement_date': _day(preamble.get('statement_date_raw') or preamble.get('statement_date')),
                  'rows': rows, 'totals': {k: None if k in unavailable else format(v, '.2f') for k, v in totals.items()}}
        result['fingerprint'] = _digest({**{k: result[k] for k in ('schema_version', 'provider', 'statement_reference', 'merchant_account', 'currency', 'statement_date')},
                                        'rows': sorted(row['row_fingerprint'] for row in rows)})
        result['file_hash'] = sha256(content).hexdigest()
        if len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()) > MAX_EVIDENCE_BYTES:
            raise ValueError('statement_evidence_size_limit')
        return result
    finally:
        workbook.close()
