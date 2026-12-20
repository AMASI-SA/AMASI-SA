"""Reconcile correction evidence against its saved economic effect; no writes."""
from decimal import Decimal

from operational_balance_store import digest

POLICY = 'operational_driver_payment_correction_v1'


def valid_correction_fact(state, identity, fact):
    try:
        amount = Decimal(fact['amount'])
        original = Decimal(fact['original_amount'])
        if (identity != fact['id'] or identity != digest([state['owner_id'], POLICY, fact['review_id'], fact['review_revision']])
                or fact.get('seal') != digest({k: v for k, v in fact.items() if k != 'seal'})
                or fact.get('financial_source') != 'operational' or fact.get('approval_policy') != POLICY
                or fact.get('currency') != 'SAR' or not amount.is_finite() or not original.is_finite()
                or amount <= 0 or original <= 0 or amount != amount.quantize(Decimal('.01'))
                or original != original.quantize(Decimal('.01')) or not fact.get('driver_id') or not fact.get('order_id')):
            return False
        if (fact.get('responsibility_id') != 'driver-review-responsibility:' + fact.get('assignment_id', '')
                or not fact.get('responsibility_source_seal')):
            return False
        method, target = fact['payment_method'], fact['destination_id']
        movement = [m for m in state.get('movements', []) if m.get('id') == fact.get('movement_id')]
        if method == 'bank_transfer':
            if len(movement) != 1: return False
            effect = movement[0]
            if (fact['destination_type'] != 'bank' or effect.get('direction') != 'incoming'
                    or effect.get('party_type') != 'bank' or effect.get('bank_kind') != 'bank'
                    or effect.get('party_id') != target or effect.get('bank_id') != target
                    or effect.get('amount') != fact['amount'] or effect.get('currency') != 'SAR'
                    or effect.get('allocations') != [] or effect.get('reverse_of')):
                return False
            if fact.get('matched_existing'):
                if digest(effect) != fact.get('matched_movement_hash'):
                    return False
                if not (effect.get('order_id') == fact['order_id'] or effect.get('receipt_hash') == fact['receipt_hash']):
                    return False
            elif (effect.get('driver_review_event_id') != identity or effect.get('receipt_hash') != fact['receipt_hash']
                    or effect.get('order_id') != fact['order_id']):
                return False
        elif method in {'card_terminal', 'cash'}:
            obligation = state['engine']['obligations'].get(fact.get('obligation_id'), {})
            party_kind = 'pos_receivable' if method == 'card_terminal' else 'store_driver'
            party_id = target if method == 'card_terminal' else fact['driver_id']
            if (obligation.get('party_type') != party_kind or obligation.get('party_id') != party_id
                    or obligation.get('confirmed') != fact['amount'] or obligation.get('currency') != 'SAR'
                    or obligation.get('direction') != 'receivable' or obligation.get('order_id') != fact['order_id']):
                return False
            if obligation.get('driver_review_event_id') != identity:
                return False
            if method == 'card_terminal':
                if fact['destination_type'] != 'pos_receivable' or obligation.get('driver_review_event_id') != identity:
                    return False
            elif fact.get('cash_location') == 'courier':
                if fact['destination_type'] != 'store_driver' or target != fact['driver_id'] or fact.get('movement_id'):
                    return False
            elif fact.get('cash_location') == 'company':
                if len(movement) != 1 or fact['destination_type'] != 'cash': return False
                effect = movement[0]
                if (effect.get('driver_review_event_id') != identity or effect.get('party_type') != 'store_driver'
                        or effect.get('party_id') != fact['driver_id'] or effect.get('bank_kind') != 'cash'
                        or effect.get('bank_id') != target or effect.get('amount') != fact['amount']
                        or effect.get('currency') != 'SAR' or effect.get('direction') != 'incoming'
                        or effect.get('kind') != 'collection' or effect.get('order_id') != fact['order_id']):
                    return False
            else:
                return False
        else:
            return False
        from operational_driver_responsibility import approval_release_valid
        return approval_release_valid(state, fact)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return False
