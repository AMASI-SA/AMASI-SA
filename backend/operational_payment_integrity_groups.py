"""Counts of canonical receipts in one saved snapshot. No FX or ledger effects."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from operational_payment_direct_provider import PROVIDERS
from operational_balance_store import digest

# Operational monetary records support these currencies. Unknown precision is
# never rounded or aggregated under SAR.
PRECISION = {'SAR': 2, 'QAR': 2, 'AED': 2, 'USD': 2, 'EUR': 2, 'GBP': 2,
             'KWD': 3, 'BHD': 3, 'OMR': 3}


def identifier(value, limit=256):
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()


def amount(value, precision):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)) or len(str(value)) > 32:
        return None
    try:
        v = Decimal(str(value))
        if (not v.is_finite() or v <= 0
                or v != v.quantize(Decimal(1).scaleb(-precision))):
            return None
        return v
    except (InvalidOperation, ValueError, OverflowError):
        return None


_INVALID_TIME = object()


def original_time(value):
    if value is None:
        return None  # Some legacy observations do not carry the original time.
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return _INVALID_TIME


class CaptureGroups:
    def __init__(self, state, record):
        self.owner, self.record = state.get('owner_id'), record
        self.claims = state.get('engine', {}).get('obligations', {})
        if not isinstance(self.claims, dict):
            raise ValueError('operational_payment_claim_scope_invalid')
        self.seen, self.ambiguous, self.recognized = {}, set(), {}
        self.orders, self.groups, self.unclassified = set(), {}, 0

    def evidence(self, key, row):
        # Payment evidence and canonical facts are two representations of a
        # receipt. Only the facts contribute to totals, exactly once.
        if row.get('kind') in ('refund', 'cod'):
            return
        if row.get('kind') != 'payment':
            self.record('payment_receipt_invalid')
            return
        ref, provider, order, currency = (row.get(k) for k in ('native_ref','provider','order_id','currency'))
        if not identifier(ref) or not identifier(provider) or provider not in PROVIDERS:
            self.record('payment_receipt_invalid')
            return
        token = (provider, ref)
        precision = PRECISION.get(currency) if isinstance(currency, str) else None
        value = amount(row.get('amount'), precision) if precision is not None else None
        stamp = original_time(row.get("captured_at"))
        signature = (order, currency, value, stamp)
        if token in self.seen:
            self.record('payment_receipt_duplicate' if self.seen[token] == signature else 'payment_receipt_conflict')
            self.ambiguous.add(token)
        else:
            self.seen[token] = signature
        expected = 'payment|' + provider + '|' + ref
        if (stamp is _INVALID_TIME or not identifier(order) or value is None or currency != 'SAR'  # current evidence writer is SAR-only
                or not identifier(self.owner) or row.get('transaction_key') != expected
                or row.get('key') != key or key != digest([self.owner, expected])):
            self.record('payment_receipt_invalid')
            self.ambiguous.add(token)
        elif row.get('status') == 'already_recognized':
            self.recognized[token] = signature
        elif row.get('status') != 'evidence_received':
            self.ambiguous.add(token)

    def capture(self, ref, fact):
        if not isinstance(fact, dict):
            self.record('capture_fact_invalid')
            self.unclassified += 1
            return
        order, provider = fact.get('order_id'), fact.get('provider')
        if (not identifier(ref) or not identifier(order) or not identifier(provider)
                or provider not in PROVIDERS or amount(fact.get('amount'), 3) is None):
            self.record('capture_fact_invalid')
            self.unclassified += 1
            return
        self.orders.add(order)
        token = (provider, ref)
        proof = self.recognized.pop(token, None)
        if token in self.ambiguous:
            self.unclassified += 1
            return
        units = set()
        if proof:
            if (proof[0], proof[2]) != (order, amount(fact.get('amount'), 3)):
                self.record('payment_receipt_fact_conflict')
                self.unclassified += 1
                return
            units.add(proof[1])
        # A fact usually has no currency. Only use a matching canonical claim
        # for this provider and order, or an exact recognized payment proof.
        matched_claims = 0
        for cid in ('provider:' + order, 'provider:' + order + ':' + provider):
            claim = self.claims.get(cid)
            if isinstance(claim, dict) and (claim.get('id'), claim.get('kind'), claim.get('party_type'),
                                             claim.get('party_id')) == (cid, 'provider', 'provider', provider):
                matched_claims += 1
                unit = claim.get('currency')
                units.add(unit if isinstance(unit, str) else None)
        if matched_claims > 1:
            self.record('capture_claim_ambiguous')
            self.unclassified += 1
            return
        # Legacy capture facts have no independent currency column. Any
        # additional stored currency can contradict a proven unit but cannot
        # establish a currency on its own.
        if units and 'currency' in fact:
            unit = fact['currency']
            units.add(unit if isinstance(unit, str) else None)
        if len(units) != 1 or next(iter(units)) not in PRECISION:
            self.record('capture_currency_conflict' if len(units) > 1 else 'capture_currency_unverified')
            self.unclassified += 1
            return
        unit = units.pop()
        value = amount(fact['amount'], PRECISION[unit])
        if value is None:
            self.record('capture_fact_invalid')
            self.unclassified += 1
            return
        part = self.groups.setdefault((provider, unit), [0, set(), 0])
        part[0] += 1
        part[1].add(order)
        part[2] += int(value.scaleb(PRECISION[unit]))

    def result(self):
        for _ in self.recognized:
            self.record('payment_receipt_without_capture')

        def formatted(minor, unit):
            places = PRECISION[unit]
            whole, fraction = divmod(minor, 10 ** places)
            return f'{whole}.{fraction:0{places}d}'
        return {'unique_capture_orders_with_valid_identity': len(self.orders), 'unclassified_captures': self.unclassified,
                'currency_grouping_complete': not self.unclassified,
                'groups': [{'provider': p, 'currency': u, 'captures': n, 'orders': len(orders),
                            'amount': formatted(value, u)}
                           for (p, u), (n, orders, value) in sorted(self.groups.items())]}
