"""Internal read-only reconciliation. Never authorizes availability, AP or ERP writes."""
from decimal import Decimal


class EvidenceGap(ValueError):
    pass


def require(value, code):
    if not value:
        raise EvidenceGap(code)


def token(x):
    return isinstance(x, str) and bool(x.strip()) and x.strip() == x


def approved_piece(inv, piece):
    """Only call on an invoice verified by verify_persisted_supplier_invoice."""
    owner, iid, sid, supplier = (inv.get(k) for k in ('user_id','id','session_id','supplier_id'))
    pid = piece.get('piece_id')
    require(all(map(token,(owner,iid,sid,supplier,pid))) and iid.startswith('msiv2_')
            and piece.get('user_id') == owner, 'scope')
    require(inv.get('status') == 'payable_posted' and inv.get('experiment_mode') is False
            and inv.get('currency') == 'SAR' and token(inv.get('approved_by')), 'approval')
    entries = inv.get('ledger_entry_ids')
    gid = inv.get('ledger_txn_group_id')
    require(token(gid) and isinstance(entries,list) and entries and all(map(token,entries))
            and len(set(entries)) == len(entries), 'ledger')
    native = inv.get('mz2_financial_contract')
    require((native is None and not inv.get('mz2_txn_group_id')) or
            (native == 'mz2_supplier_invoice_v1' and gid == inv.get('mz2_txn_group_id')), 'writer')
    hits = [l for l in inv['lines'] if pid in l['piece_ids']]
    require(len(hits) == 1, 'ambiguous_piece')
    line = hits[0]
    ids = line['piece_ids']
    n = line.get('line_number')
    require(type(n) is int and sum(l.get('line_number') == n for l in inv['lines']) == 1
            and isinstance(ids,list) and all(map(token,ids)) and len(set(ids)) == len(ids)
            and type(line.get('quantity')) is int and line['quantity'] == len(ids), 'line')
    require(line.get('product_charge_eligible') is True and not piece.get('stock_service_only'), 'service_only')
    cost = line.get('product_unit_price_halalas')
    require(type(cost) is int and cost > 0 and line['product_total_halalas'] == cost*len(ids), 'product_cost')
    history = [r for r in piece.get('supplier_receiving_history',[]) if r.get('invoice_id') == iid]
    require(len(history) == 1 and history[0].get('session_id') == sid and
            history[0].get('supplier_id') == supplier and token(history[0].get('received_by_id')), 'custody')
    require(token(line.get('product_v2_id')), 'unproven_product_mapping')
    return dict(owner=owner, invoice_id=iid, session_id=sid, supplier_id=supplier,
                line_number=n, piece_id=pid, quantity=1, product_id=line['product_v2_id'],
                variant_id=line.get('variant_id'), product_unit_price_halalas=cost,
                approved_by=inv['approved_by'], received_by=history[0]['received_by_id'],
                writer='v2' if native else 'legacy', txn_group_id=gid, ledger_entry_ids=tuple(entries),
                erp_payable_allowed=False, available_for_sale=False, credit_proven=False)


def match_receipt(binding, proof, location, event=None):
    """Compare only. Caller must independently verify pending occupancy and event identity."""
    rid = proof.get('receipt_id')
    require(token(rid) and proof.get('id') == rid and proof.get('_id') == rid
            and proof.get('source_type') == 'operational_physical_receipt'
            and proof.get('schema_version') == 'physical-receipt-v1'
            and proof.get('status') == 'posted' and token(proof.get('recorded_by')), 'receipt')
    require(proof.get('user_id') == location.get('user_id') == binding['owner']
            and proof.get('source_document_id') == proof.get('source_id') == binding['invoice_id']
            and proof.get('source_line_id') == binding['piece_id']
            and proof.get('supplier_id') == binding['supplier_id'], 'receipt_reference')
    require(token(location.get('id')) and token(location.get('warehouse_id'))
            and proof.get('location_id') == location['id']
            and proof.get('warehouse_id') == location['warehouse_id'], 'location')
    identity = proof['inventory_identity']
    require(identity.get('item_type') == 'product' and identity.get('product_id') == binding['product_id']
            and identity.get('variant_id') == binding['variant_id'] and proof.get('unit') == 'piece'
            and Decimal(str(proof['quantity'])) == 1 and proof.get('adopted_quantity') == 0
            and Decimal(proof['operational_unit_cost']) == Decimal(binding['product_unit_price_halalas'])/100,
            'identity_or_cost')
    returned = Decimal(str(proof['returned_quantity']))
    require(returned == (1 if event is not None else 0), 'return_evidence_missing')
    if event is not None:
        require(event.get('event_type') == 'physical_supplier_return' and event.get('receipt_id') == rid
                and event.get('user_id') == binding['owner'] and token(event.get('recorded_by'))
                and token(event.get('id')) and event.get('_id') == event['id']
                and Decimal(str(event['quantity'])) == returned, 'return_reference')
    return dict(binding, receipt_id=rid, warehouse_id=location['warehouse_id'], location_id=location['id'],
                placed_by=proof['recorded_by'], physical_return_event_id=event['id'] if event else None,
                returned_by=event['recorded_by'] if event else None)


async def inspect_existing(db, *, owner, invoice_id, session_id, supplier_id, piece_id, source_return_id=None):
    """Caller supplies authorized merchant-scoped snapshot. No new routes or mutations."""
    from supplier_invoice_integrity import verify_persisted_supplier_invoice
    from preparation_piece_operations import PIECES
    from operational_physical_receipts import RECEIPTS, LOCATIONS, EVENTS, verified_pending, helpers
    require(all(map(token,(owner,invoice_id,session_id,supplier_id,piece_id))), 'scope')
    invoice = await verify_persisted_supplier_invoice(db,user_id=owner,invoice_id=invoice_id,
                                                      session_id=session_id,supplier_id=supplier_id)
    rows = await db[PIECES].find({'user_id':owner,'piece_id':piece_id}).limit(2).to_list(length=2)
    require(len(rows) == 1, 'piece_missing_or_duplicate')
    binding = approved_piece(invoice, rows[0])
    if binding['writer'] == 'v2':
        from accounting_ledger_v2 import get_journal_v2
        journal = await get_journal_v2(db,user_id=owner,txn_group_id=binding['txn_group_id'])
        require(sorted(r['id'] for r in journal['entries']) == sorted(binding['ledger_entry_ids']), 'entry_mismatch')
    stable = helpers().stable_id
    rid = stable('physical-receipt',owner,supplier_id,invoice_id,piece_id)
    proof = await db[RECEIPTS].find_one({'user_id':owner,'_id':rid})
    require(proof, 'no_physical_receipt')
    location = await db[LOCATIONS].find_one({'user_id':owner,'id':proof['location_id']})
    require(location and location['id'] == proof['location_id'], 'location_missing')
    items = [i for i in location['occupancy']['items'] if i.get('receipt_id') == rid]
    require(len(items) == 1 and await verified_pending(db,owner,location,items[0]), 'unproven_pending')
    event = None
    if source_return_id is not None:
        require(token(source_return_id), 'return_id_missing')
        eid = stable('physical-return',owner,rid,source_return_id)
        event = await db[EVENTS].find_one({'user_id':owner,'_id':eid})
        require(event, 'return_missing')
    return match_receipt(binding,proof,location,event)
