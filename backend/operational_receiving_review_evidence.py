"""Bounded evidence explaining an invoice hold; never allocates or posts money."""
from collections import Counter
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json

from operational_financial_activity_runtime import checked_rows, preparation_checkpoint
from operational_supplier_reconciliation import _components, _money, _time


def _fields(row, names):
    return {name: deepcopy(row[name]) for name in names.split() if name in row}


def _same_owner(row, owner):
    if any(field in row and row[field] != owner for field in ('owner_id', 'user_id')):
        raise ValueError('supplier_review_evidence_scope_invalid')


def review_evidence(state, invoice, coverage, *, events=(), orders=(), order_proofs=None,
                    native_clear=None, cross_claim=None):
    """A supplier payment is not proof that this particular invoice was paid.

    Preserve source values and explicit allocation identities. Missing, dangling,
    duplicate or cross-currency allocations never become available money. An
    opening is shown without claiming which invoice it covers. Free text and
    unrelated suppliers are excluded from this authenticated owner-only view.
    """
    preparation_checkpoint()
    iid, sid = invoice.get('id'), invoice.get('supplier_id')
    if (not iid or not sid or state.get('owner_id') != invoice.get('user_id')
            or (coverage.get('invoice_id'), coverage.get('supplier_id')) != (iid, sid)
            or not isinstance(state.get('movements'), list) or not isinstance(state.get('openings'), dict)):
        raise ValueError('supplier_review_evidence_scope_invalid')
    receipts = _components(invoice)
    obligations = state.get('engine', {}).get('obligations', {})
    keys = {key for key, row in checked_rows(obligations.items())
            if row.get('source_invoice_id') == iid or receipts.intersection(row.get('evidence_ids', []))}
    original_rows = []
    for key in sorted(keys):
        row = obligations[key]
        _same_owner(row, invoice['user_id'])
        if (row.get('kind'), row.get('party_type'), row.get('party_id')) != ('supplier', 'supplier', sid):
            raise ValueError('supplier_review_evidence_scope_invalid')
        original_rows.append({'id': key, **_fields(row,
            'currency confirmed expected gross_amount returned_amount evidence_ids source_invoice_id superseded')})

    openings = []
    for _, row in checked_rows(sorted(state['openings'].items())):
        if (row.get('party_type'), row.get('party_id')) == ('supplier', sid):
            _same_owner(row, invoice['user_id'])
            openings.append(_fields(row, 'id currency amount direction approved_at created_at'))
    movements = []
    counts = Counter(row.get('id') for row in state['movements'])
    for source in checked_rows(state['movements']):
        allocations = source.get('allocations', [])
        if not isinstance(allocations, list):
            allocations = None
        target = [a for a in allocations or [] if isinstance(a, dict) and a.get('obligation_id') in keys]
        if (source.get('party_type'), source.get('party_id')) != ('supplier', sid) and not target:
            continue
        _same_owner(source, invoice['user_id'])
        row = _fields(source, 'id kind type currency amount date business_date occurred_at created_at direction')
        row.update(invoice_allocations=[], other_allocations=[],
                   allocation_coverage='requires_review', unallocated_amount=None)
        valid = allocations is not None and bool(source.get('id')) and counts[source['id']] == 1
        valid = valid and (source.get('party_type'), source.get('party_id')) == ('supplier', sid)
        valid = valid and source.get('kind') == 'payment' and source.get('direction') == 'outgoing'
        total, seen = Decimal(0), set()
        for allocation in allocations or []:
            if not isinstance(allocation, dict):
                valid = False
                continue
            key = allocation.get('obligation_id')
            entry = _fields(allocation, 'obligation_id amount')
            debt = obligations.get(key, {})
            if key in keys:
                row['invoice_allocations'].append(entry)
            else:
                row['other_allocations'].append({**entry, 'invoice_id': debt.get('source_invoice_id')})
            if (not key or key in seen or not debt or
                    (debt.get('party_type'), debt.get('party_id'), debt.get('currency')) !=
                    ('supplier', sid, source.get('currency'))):
                valid = False
            seen.add(key)
            try:
                total += _money(allocation.get('amount'))
            except (ValueError, InvalidOperation):
                valid = False
        try:
            amount = _money(source.get('amount'))
            if not isinstance(source.get('currency'), str) or len(source['currency']) != 3 or total > amount:
                valid = False
            if valid:
                row['unallocated_amount'] = format(amount - total, '.2f')
                row['allocation_coverage'] = ('unallocated' if not allocations else
                    'fully_allocated' if total == amount else 'partly_allocated')
        except (ValueError, InvalidOperation):
            pass
        movements.append(row)

    proofs = order_proofs or {}
    candidates_by_number = {}
    for order in checked_rows(orders):
        if order.get('user_id') != invoice['user_id']:
            continue
        raw = (order.get('raw_by_source') or {}).get('salla_direct') or {}
        number = str(raw.get('reference_id') or raw.get('order_number') or '')
        candidates_by_number.setdefault(number, []).append({'order_id': raw.get('id'), 'order_number': number,
            'requires_authoritative_refresh': bool((order.get('g47_salla_snapshot') or {}).get('requires_authoritative_refresh')),
            'order_lines': [_fields(line, 'id item_id order_item_id quantity')
                            for line in checked_rows(raw.get('items', [])) if isinstance(line, dict)]})
    pieces = sorted({part['piece_id'] for part in coverage.get('differences', [])})
    proof_rows = []
    for piece in checked_rows(pieces):
        scans = [event for event in checked_rows(events) if event.get('piece_id') == piece
                 and event.get('user_id') == invoice['user_id'] and event.get('supplier_invoice_id') == iid]
        references = {str(event.get('order_number')) for event in scans if event.get('order_number') is not None}
        candidates = [candidate for number in sorted(references)
                      for candidate in candidates_by_number.get(number, [])]
        proof_rows.append({'piece_id': piece, 'canonical_order_verified': piece in proofs,
            'accepted_proof': _fields(proofs.get(piece, {}), 'event_id order_id order_number order_item_id unit_index'),
            'receiving_events': [_fields(event,
                'id order_number order_item_id unit_index session_id supplier_invoice_id finalized_at event_type financial_invoice_created experiment_mode')
                for event in scans], 'order_candidates': candidates})
    result = {'schema': 'receiving_invoice_evidence_review_v1', 'read_only': True, 'posting_allowed': False,
        'invoice': {'id': iid, 'supplier_id': sid, 'number': invoice.get('invoice_number'),
            'approved_at': invoice.get('approved_at'), 'source_currency': invoice.get('currency', 'SAR'),
            'source_gross_sar': coverage.get('invoice_gross_sar')},
        'saved_balance_as_of': _time(state.get('engine', {}).get('as_of')).isoformat(),
        'operational': {'openings': openings, 'movements': movements},
        'opening_invoice_coverage_verified': False,
        'current_invoice_obligations': original_rows,
        'unmatched_components': deepcopy(coverage.get('differences', [])),
        'source_checks': {'native_settlement_clear': native_clear, 'other_document_conflict': cross_claim,
            'has_native_invoice_contract': invoice.get('mz2_financial_contract') == 'mz2_supplier_invoice_v1',
            'has_native_journal_reference': bool(invoice.get('mz2_txn_group_id'))},
        'piece_proofs': proof_rows}
    preparation_checkpoint()
    if len(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False).encode()) > 1024 * 1024:
        raise ValueError('supplier_review_evidence_capacity_exceeded')
    return result
