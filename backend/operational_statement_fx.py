"""Bind SAR statement money to its own historical native tender valuation.

Principal and allocation identities remain native. Statement fees retain their
actual SAR amounts; they must never round-trip through the order currency.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import re

from operational_statement_payment import cash, stamp


SCHEMA = 'operational_statement_fx_v1'
SOURCES = frozenset({'salla_order_fx', 'salla_list_paid'})
ORDER_FEE_BASIS = 'salla_statement_order_total_fee_only'
FIELDS = ('statement_currency', 'statement_amount', 'fee_currency', 'statement_fx')
CENT = Decimal('.01')


def native_amount(sar, basis):
    value, native, paid = cash(sar), cash(basis['native_paid']), cash(basis['sar_paid'])
    if min(value, native, paid) <= 0 or value > paid:
        raise ValueError('provider_statement_order_total_conflict')
    result = native if value == paid else (value * native / paid).quantize(CENT, rounding=ROUND_HALF_UP)
    if not 0 < result <= native:
        raise ValueError('provider_statement_fx_unproven')
    return result


def sar_amount(native, basis):
    return (cash(native) * cash(basis['sar_paid']) / cash(basis['native_paid'])).quantize(CENT, rounding=ROUND_HALF_UP)


def validate_basis(basis, owner, oid, number, provider, currency):
    if (not isinstance(basis, dict) or basis.get('schema') != SCHEMA
            or (basis.get('owner_id'), basis.get('order_id'), basis.get('order_number'),
                basis.get('provider'), basis.get('currency'), basis.get('statement_currency'))
            != (owner, str(oid), str(number), provider, currency, 'SAR')
            or currency == 'SAR' or basis.get('basis') not in SOURCES | {ORDER_FEE_BASIS}
            or min(cash(basis.get('native_paid')), cash(basis.get('sar_paid'))) <= 0):
        raise ValueError('provider_statement_fx_unproven')
    if basis['basis'] == ORDER_FEE_BASIS and (
            provider != 'salla' or basis.get('principal_semantics') != 'salla_order_total'
            or not isinstance(basis.get('receipt_id'), str) or not basis['receipt_id']
            or any(not isinstance(basis.get(key), str) or not re.fullmatch(r'[a-f0-9]{64}', basis[key])
                   for key in ('receipt_fingerprint', 'source_file_hash', 'source_row_fingerprint'))):
        raise ValueError('provider_statement_fx_unproven')
    return basis


def record_basis(record):
    """A frozen proof must validate both units, even after source files age out."""
    if not any(key in record for key in FIELDS):
        return None
    basis = validate_basis(record.get('statement_fx'), record['owner_id'], record['order_id'],
                           record['order_number'], record['provider'], record['currency'])
    if (record.get('statement_currency') != 'SAR' or record.get('fee_currency') != 'SAR'
            or native_amount(record.get('statement_amount'), basis) != cash(record['amount'])):
        raise ValueError('provider_statement_fx_unproven')
    if basis['basis'] == ORDER_FEE_BASIS and (
            cash(record['amount']) != cash(basis['native_paid'])
            or cash(record['statement_amount']) != cash(basis['sar_paid'])
            or len(record.get('sources', [])) != 1
            or record['sources'][0].get('file_hash') != basis['source_file_hash']
            or record['sources'][0].get('row_fingerprint') != basis['source_row_fingerprint']):
        raise ValueError('provider_statement_fx_unproven')
    return basis


def check_order_fee_receipt(state, basis):
    """A correspondence with a real receipt, never a new FX quote or payment."""
    from operational_statement_payment import digest
    from operational_order_payment_events import entries
    receipt = next((row for row in entries(state, basis['order_id'])
                    if row['id'] == basis['receipt_id']), None)
    if (not receipt or digest(receipt) != basis['receipt_fingerprint']
            or (receipt['owner_id'], receipt['order_number'], receipt['provider'], receipt['currency'])
            != (basis['owner_id'], basis['order_number'], 'salla', basis['currency'])
            or cash(receipt['amount']) != cash(basis['native_paid'])):
        raise ValueError('provider_statement_fee_evidence_changed')


def order_fee_basis(state, order, share, *, retained=None):
    """Price an already booked whole-order receipt from Salla's actual fee row.

    The v1 Salla intake reads gross from its explicit order-total column. A
    single such row can price one independently recorded full native receipt.
    It cannot establish principal, split a payment, replace an accepted fee,
    or change the original SAR valuation. No market/estimated rate is used.
    """
    from operational_order_payment_events import entries, registry
    from operational_statement_payment import digest
    if retained or share['provider'] != 'salla' or share['currency'] != 'SAR':
        return None
    payment = order.get('payment') or {}
    if (payment.get('provider') != 'salla' or payment.get('split')
            or payment.get('refunds') or payment.get('refund_allocation_unresolved')
            or payment.get('cancellations') or cash(payment.get('cancelled') or '0')
            or cash(payment.get('refunded') or '0')
            or cash((order.get('statement_wallet') or {}).get('amount', '0'))):
        return None
    oid, owner = str(order['id']), state['owner_id']
    saved = registry(state, oid)
    if (not saved or len(saved['entries']) != 1 or set(saved['obligation_ids']) != {'salla'}
            or saved.get('currency') != order['currency']
            or saved.get('order_number') != str(order['order_number'])):
        return None
    receipt, = entries(state, oid)
    native = cash(receipt['amount'])
    if (receipt['provider'] != 'salla' or native != cash(payment.get('gross'))
            or native != cash(order.get('statement_order_total', payment.get('gross')))
            or stamp(receipt.get('order_created_at')) != stamp(order.get('created_at'))
            or len(share.get('sources', [])) != 1):
        return None
    source = share['sources'][0]
    if source.get('principal_authorized_by') != owner:
        return None
    claim = state['engine']['obligations'].get(saved['obligation_ids']['salla']) or {}
    original = claim.get('native_balance') or claim
    if (claim.get('incomplete') or claim.get('party_id') != 'salla'
            or original.get('currency') != order['currency']
            or cash(original.get('confirmed', '0')) != native):
        return None
    return {'schema': SCHEMA, 'owner_id': owner, 'order_id': oid,
        'order_number': str(order['order_number']), 'provider': 'salla',
        'currency': order['currency'], 'statement_currency': 'SAR',
        'native_paid': format(native, '.2f'), 'sar_paid': share['principal_amount'],
        'basis': ORDER_FEE_BASIS, 'principal_semantics': 'salla_order_total',
        'receipt_id': receipt['id'], 'receipt_fingerprint': digest(receipt),
        'source_file_hash': source['file_hash'], 'source_row_fingerprint': source['row_fingerprint']}


def order_basis(state, order, provider, *, saved_bases=None, retained=None):
    """Consume canonical normalized evidence, never a market/external FX rate."""
    owner, oid, number, currency = state['owner_id'], str(order['id']), str(order['order_number']), order['currency']
    previous = record_basis(retained) if retained and any(key in retained for key in FIELDS) else None
    if previous is not None and previous['basis'] == ORDER_FEE_BASIS:
        validate_basis(previous, owner, oid, number, provider, currency)
        check_order_fee_receipt(state, previous)
        return deepcopy(previous)
    identities = ('provider:' + oid, 'provider:' + oid + ':' + provider)
    candidates = [saved_bases[key] for key in identities if saved_bases and key in saved_bases
                  and saved_bases[key].get('provider') == provider and saved_bases[key].get('currency') == currency]
    raw_bases = state.get('engine', {}).get('provider_sar_basis', {})
    raw_candidates = [raw_bases[key] for key in identities if key in raw_bases
                      and raw_bases[key].get('provider') == provider and raw_bases[key].get('currency') == currency]
    if any(value.get('conflict') for value in raw_candidates) or raw_candidates and not candidates:
        raise ValueError('provider_statement_fx_conflict')
    quote = order.get('customer_payment_sar')
    current = None
    if quote is not None:
        if (not isinstance(quote, dict) or quote.get('currency') != currency
                or quote.get('basis') not in SOURCES):
            raise ValueError('provider_statement_fx_unproven')
        current = {'native_paid': (quote.get('native') or {}).get(provider),
                   'sar_paid': (quote.get('shares') or {}).get(provider), 'basis': quote['basis']}
    elif saved_bases is not None:
        if len(candidates) == 1:
            current = {key: candidates[0][key] for key in ('native_paid', 'sar_paid', 'basis')}
    if previous is None and len(candidates) == 1:
        previous = {'schema': SCHEMA, 'owner_id': owner, 'order_id': oid, 'order_number': number,
                    'provider': provider, 'currency': currency, 'statement_currency': 'SAR',
                    **{key: candidates[0][key] for key in ('native_paid', 'sar_paid', 'basis')}}
    if current is None:
        if previous is not None:
            return deepcopy(previous)
        raise ValueError('provider_statement_fx_unproven')
    basis = {'schema': SCHEMA, 'owner_id': owner, 'order_id': oid, 'order_number': number,
             'provider': provider, 'currency': currency, 'statement_currency': 'SAR', **current}
    validate_basis(basis, owner, oid, number, provider, currency)
    basis['native_paid'], basis['sar_paid'] = (format(cash(basis[key]), '.2f') for key in ('native_paid', 'sar_paid'))
    if previous:
        if (previous['basis'] == 'salla_list_paid' and basis['basis'] == 'salla_order_fx'
                and previous['native_paid'] == basis['native_paid']):
            return deepcopy(previous)
        # Later extra payments may extend a matching cumulative quote. They
        # cannot reprice the historical payment already covered by this file.
        if (cash(basis['native_paid']) < cash(previous['native_paid'])
                or sar_amount(previous['native_paid'], basis) != cash(previous['sar_paid'])):
            raise ValueError('provider_statement_fx_conflict')
        if all(basis[key] == previous[key] for key in ('native_paid', 'sar_paid')):
            return deepcopy(previous)
    return basis


def normalize_share(state, order, share, *, saved_bases=None, retained=None):
    if share['currency'] == order['currency']:
        if retained and record_basis(retained) is not None and not share.get('statement_fx'):
            # A new native export cannot silently replace an already accepted
            # SAR fee cover for the same payment with different monetary units.
            raise ValueError('provider_statement_currency_conflict')
        return share
    if share['currency'] != 'SAR' or order['currency'] == 'SAR':
        raise ValueError('provider_statement_currency_conflict')
    try:
        basis = order_basis(state, order, share['provider'], saved_bases=saved_bases, retained=retained)
        native = native_amount(share['principal_amount'], basis)
    except ValueError as exc:
        if str(exc) not in {'provider_statement_order_total_conflict', 'provider_statement_fx_unproven'}:
            raise
        basis = order_fee_basis(state, order, share, retained=retained)
        if basis is None:
            raise
        native = cash(basis['native_paid'])
    else:
        actual = order_fee_basis(state, order, share, retained=retained)
        if actual is not None and native != cash(actual['native_paid']):
            basis, native = actual, cash(actual['native_paid'])
    return {**deepcopy(share), 'currency': order['currency'],
            'principal_amount': format(native, '.2f'),
            'statement_currency': 'SAR', 'statement_amount': share['principal_amount'],
            'fee_currency': 'SAR', 'statement_fx': basis}


def check_statement_fee(state, event, context, order):
    """Validate the exact frozen cross-currency cover before comparing money."""
    from operational_statement_payment_engine import _event
    provider, oid = event['provider'], str(event['order_id'])
    proof = context.get('statement_payments', {}).get((oid, provider))
    basis = validate_basis(event.get('statement_fx'), state['owner_id'], oid,
                           order.get('order_number'), provider, order.get('currency'))
    currency = order['currency']
    if event['native_currency'] != 'SAR':
        raise ValueError('provider_statement_fee_currency_conflict')
    cover = event.get('covered_event') or {}
    identity = cover.get('id') or ''
    canonical_statement = proof is not None and identity == 'provider_statement_payment:' + oid + ':' + provider
    if canonical_statement:
        if record_basis(proof) is None or event != _event(proof):
            raise ValueError('provider_statement_fee_evidence_changed')
        if basis['basis'] == ORDER_FEE_BASIS:
            check_order_fee_receipt(state, basis)
        principal = cash(proof['amount'])
        canonical = ('fact', identity)
        receipt_cover = False
    else:
        expected = order_basis(state, {**order, 'id': oid}, provider, retained=proof,
                               saved_bases=context.get('fx_bases', {}))
        if (cash(expected['native_paid']) < cash(basis['native_paid'])
                or sar_amount(basis['native_paid'], expected) != cash(basis['sar_paid'])):
            raise ValueError('provider_statement_fee_currency_conflict')
        principal = native_amount(event['principal_amount'], basis)
        if cover.get('financial_effect') != 'fee_only' or cash(cover.get('amount')) != cash(event['principal_amount']):
            raise ValueError('provider_statement_fee_review_required')
        receipt_cover = identity in context['receipts'][oid, provider]
        if cover.get('kind') == 'fact':
            saved = context['facts'].get(identity) or {}
            if str(saved.get('order_id') or '') != oid or saved.get('currency', currency) != currency:
                raise ValueError('provider_statement_fee_evidence_changed')
            if event['kind'] == 'capture':
                if saved.get('provider') != provider:
                    raise ValueError('provider_statement_fee_evidence_changed')
                if receipt_cover:
                    amount = context['receipts'][oid, provider][identity]
                elif identity.startswith('capture:'):
                    amount = cash(saved.get('amount'))
                elif identity == 'provider_order_balance:' + oid:
                    amount = cash(saved.get('paid'))
                else:
                    raise ValueError('provider_statement_fee_evidence_changed')
            elif identity.startswith('refund:' + provider + ':'):
                amount = cash(saved.get('amount'))
            else:
                raise ValueError('provider_statement_fee_evidence_changed')
            canonical = ('fact', identity)
        elif cover.get('kind') == 'customer_return':
            saved = context['returns'].get(identity) or {}
            if (event['kind'] != 'refund' or saved.get('status') not in {'refunded', 'salla_refund_confirmed'}
                    or str(saved.get('order_id')) != oid or saved.get('currency') != currency
                    or saved.get('refund_source_type') != 'provider' or saved.get('refund_source_id') != provider):
                raise ValueError('provider_statement_fee_evidence_changed')
            amount = cash(saved.get('amount'))
            refund_key = 'refund:' + provider + ':' + str(saved.get('refund_reference') or '')
            if context['refunds'][oid, provider].get(refund_key) != principal:
                raise ValueError('provider_statement_fee_principal_unconfirmed')
            canonical = ('fact', refund_key)
        else:
            raise ValueError('provider_statement_fee_settlement_conflict')
        from operational_statement_payment import digest
        if amount != principal or digest(saved) != cover.get('fingerprint'):
            raise ValueError('provider_statement_fee_evidence_changed')
    from operational_provider_statement_fees import _native_totals
    paid, refunded = _native_totals(context, oid, provider)
    suffix = ':' + provider if (order.get('payment') or {}).get('split') else ''
    claim_id = context['payment_claims'].get((oid, provider)) or (
        proof['obligation_id'] if proof else 'provider:' + oid + suffix)
    claim = state['engine']['obligations'].get(claim_id) or {}
    original = claim.get('native_balance') or claim
    fee = cash(event['fee_total'])
    if (not claim or claim.get('incomplete') or claim.get('party_id') != provider
            or original.get('currency') != currency
            or paid > cash(original.get('confirmed')) + refunded
            or principal > (paid if event['kind'] == 'capture' else refunded)):
        raise ValueError('provider_statement_fee_principal_unconfirmed')
    interval = event.get('date_precision') == 'snapshot_interval' and event.get('event_date') is None
    if interval and not canonical_statement and not receipt_cover and (
            event['kind'] != 'capture' or cover.get('kind') != 'fact'
            or identity != 'provider_order_balance:' + oid or context['captures'][oid, provider]
            or principal != paid):
        raise ValueError('provider_statement_fee_review_required')
    allocation = context['allocations'][claim_id, currency, provider]
    if ((currency, provider) in context['unallocated_fee_scopes']
            or ('SAR', provider) in context['unallocated_fee_scopes']
            or allocation['gross'] and (event['kind'] != 'capture' or refunded or principal != paid or allocation['gross'] != paid
                                       or sar_amount(allocation['fees'], basis) != fee)):
        raise ValueError('provider_statement_fee_settlement_conflict')
    return {'event': event, 'principal': principal, 'fee': fee,
            'cover': canonical, 'operational': False,
            'statement_fx': basis}
