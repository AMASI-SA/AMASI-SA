"""Audited denomination repair of an existing legacy supplier receipt, never FX or cash."""
from copy import deepcopy

from operational_balance_store import digest
from operational_balance_sources import invoice_component_amounts
from operational_financial_activity_runtime import checked_rows, preparation_checkpoint
from operational_supplier_reconciliation import _money

PREFIX = 'receipt_currency_repair:'
FOREIGN = {'QAR', 'AED', 'KWD', 'BHD', 'OMR', 'USD'}


def proposal(state, invoice, coverage, *, proofs, cross_claim, native_conflict):
    """A separate, narrower contract from historical missing-debt admission.

    Existing SAR account payments remain untouched. An opening, allocation,
    foreign payment, return, overlapping document or changed amount withholds
    the entire invoice. No paid/unpaid attestation is inferred.
    """
    preparation_checkpoint()
    reasons, legs = [], []
    iid, sid = invoice['id'], invoice['supplier_id']
    facts, obligations = state.get('engine', {}).get('facts', {}), state.get('engine', {}).get('obligations', {})
    def refuse(code):
        if code not in reasons: reasons.append(code)
    if (state.get('owner_id') != invoice.get('user_id') or invoice.get('currency', 'SAR') != 'SAR'
            or coverage.get('source_issue') or coverage.get('extra_saved_count')
            or (coverage.get('invoice_id'), coverage.get('supplier_id')) != (iid, sid)
            or not isinstance(state.get('movements'), list) or not isinstance(state.get('openings'), dict)):
        refuse('invoice_evidence_incomplete')
    if cross_claim or native_conflict: refuse('other_document_may_cover_receipt')
    differences = coverage.get('differences') or []
    if not differences or any(d.get('status') != 'wrong_currency' for d in differences):
        refuse('unsupported_receipt_discrepancy')
    original, original_facts = {}, {}
    try:
        amounts = invoice_component_amounts(invoice)
        for d in checked_rows(differences):
            piece, component = d['piece_id'], d['component']
            proof = proofs.get(piece)
            if not proof:
                refuse('missing_finalized_receipt_or_unique_order_line')
                continue
            rid = f'receipt:{iid}:{piece}:{component}'
            item = piece if component == 'product' else piece + ':' + component
            key = f"supplier:{proof['order_id']}:{item}:{rid}"
            row, fact = obligations.get(key, {}), facts.get(rid, {})
            value, currency = d['source_amount_sar'], d.get('saved_currency')
            declared = amounts[piece, component]
            breakdown_conflict = any(field in saved and _money(saved[field]) != _money(declared[field])
                for saved in (row, fact) for field in ('net_amount', 'tax_amount', 'gross_amount'))
            if (currency not in FOREIGN or row.get('currency') != currency
                    or row.get('confirmed') != value or d.get('saved_gross') != value
                    or fact.get('amount') != value or _money(row.get('expected', '0'))
                    or _money(row.get('returned_amount', '0')) or row.get('derived_credit') or row.get('superseded')
                    or row.get('id') != key or row.get('evidence_ids') != [rid]
                    or row.get('party_id') != sid or row.get('party_type') != 'supplier'
                    or row.get('kind') != 'supplier' or row.get('direction') != 'payable'
                    or row.get('source_invoice_id') not in (None, '', iid)
                    or fact.get('order_id') != proof['order_id'] or fact.get('item_id') != item
                    or fact.get('supplier_id') != sid or 'credit:' + key in obligations or breakdown_conflict
                    or any(k.startswith('receipt:') and k != rid and f.get('item_id') == item
                           for k, f in checked_rows(facts.items()))):
                refuse('saved_amount_or_currency_requires_review')
                continue
            if any(k.startswith('return:') and f.get('receipt_id') == rid for k, f in checked_rows(facts.items())):
                refuse('supplier_return_or_adjustment')
            legs.append(dict(obligation_id=key, receipt_id=rid, piece_id=piece, component=component,
                             amount=value, before_currency=currency, after_currency='SAR'))
            original[key], original_facts[rid] = deepcopy(row), deepcopy(fact)
        for opening in checked_rows(state.get('openings', {}).values()):
            if (opening.get('party_type'), opening.get('party_id')) == ('supplier', sid) and _money(opening['amount']):
                refuse('supplier_opening_requires_allocation_review')
        old_currencies = {leg['before_currency'] for leg in legs}
        for movement in checked_rows(state.get('movements', [])):
            if any(a.get('obligation_id') in original for a in movement.get('allocations', [])):
                refuse('receipt_has_saved_allocation')
            if ((movement.get('party_type'), movement.get('party_id')) == ('supplier', sid)
                    and (movement.get('currency') in old_currencies or not movement.get('currency'))):
                refuse('foreign_supplier_movement_requires_review')
        if any('receipt:' + str(r.get('receipt_id')) in original_facts for r in state.get('supplier_returns', [])):
            refuse('supplier_return_or_adjustment')
        if any(r.get('invoice_id') == iid or r.get('supplier_id') == sid for r in state.get('supplier_adjustments', [])):
            refuse('supplier_return_or_adjustment')
        if any(link.get('supplier_id') == sid for link in state.get('native_purchase_links', {}).values()):
            refuse('native_purchase_link_requires_review')
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        refuse('invoice_evidence_incomplete')
    result = dict(schema='supplier_receipt_currency_repair_v1', invoice_id=iid,
                  can_correct=not reasons and bool(legs), reasons=sorted(reasons),
                  legs=[] if reasons else legs, bank_movements_created=0, allocations_changed=False,
                  openings_changed=False)
    if result['can_correct']:
        result['source_hash'] = digest([invoice, coverage, proofs, original, original_facts])
        result['before_hash'] = digest([original, original_facts])
        result['preview_hash'] = digest([state.get('revision'), state['owner_id'], result])
    return result


def apply_correction(state, plan, *, actor, stamp):
    """Apply an already freshly revalidated plan inside the existing owner CAS."""
    if not plan.get('can_correct') or not plan.get('legs') or actor != state.get('owner_id'):
        raise ValueError('supplier_currency_repair_unavailable')
    facts, obligations = state['engine']['facts'], state['engine']['obligations']
    identity = PREFIX + plan['invoice_id']
    prior = facts.get(identity)
    if prior:
        if prior.get('preview_hash') != plan['preview_hash']:
            raise ValueError('supplier_currency_repair_conflict')
        return prior
    before = {leg['obligation_id']: deepcopy(obligations[leg['obligation_id']]) for leg in plan['legs']}
    receipts = {leg['receipt_id']: facts[leg['receipt_id']] for leg in plan['legs']}
    if digest([before, receipts]) != plan['before_hash']:
        raise ValueError('supplier_currency_repair_stale')
    after = {key: dict(row, currency='SAR', source_invoice_id=plan['invoice_id']) for key, row in before.items()}
    record = dict(schema='supplier_receipt_currency_repair_v1', invoice_id=plan['invoice_id'],
        approved_by=actor, approved_at=stamp, preview_hash=plan['preview_hash'], source_hash=plan['source_hash'],
        before=before, after=deepcopy(after), original_receipt_hash=digest(receipts))
    obligations.update(after)
    facts[identity] = record
    return record
