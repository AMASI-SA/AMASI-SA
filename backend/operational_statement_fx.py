"""Bind SAR statement money to its own historical native tender valuation.

Principal and allocation identities remain native. Statement fees retain their
actual SAR amounts; they must never round-trip through the order currency.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from operational_statement_payment import cash


SCHEMA = 'operational_statement_fx_v1'
SOURCES = frozenset({'salla_order_fx', 'salla_list_paid'})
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
            or currency == 'SAR' or basis.get('basis') not in SOURCES
            or min(cash(basis.get('native_paid')), cash(basis.get('sar_paid'))) <= 0):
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
    return basis


def order_basis(state, order, provider, *, saved_bases=None, retained=None):
    """Consume canonical normalized evidence, never a market/external FX rate."""
    owner, oid, number, currency = state['owner_id'], str(order['id']), str(order['order_number']), order['currency']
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
    previous = record_basis(retained) if retained and any(key in retained for key in FIELDS) else None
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
    basis = order_basis(state, order, share['provider'], saved_bases=saved_bases, retained=retained)
    return {**deepcopy(share), 'currency': order['currency'],
            'principal_amount': format(native_amount(share['principal_amount'], basis), '.2f'),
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
