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
    require(token(line.get('product_id')), 'unproven_product_mapping')
    return dict(owner=owner, invoice_id=iid, session_id=sid, supplier_id=supplier,
                line_number=n, piece_id=pid, quantity=1, product_id=line['product_id'],
                variant_id=line.get('variant_id'), product_unit_price_halalas=cost,
                approved_by=inv['approved_by'], received_by=history[0]['received_by_id'],
                writer='v2' if native else 'legacy', txn_group_id=gid, ledger_entry_ids=list(entries),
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


def valid_binding(doc):
    """Restrict the additional field in the physical-receipt write capability."""
    b = doc.get("supplier_custody")
    if not isinstance(b, dict) or set(b) != {
        "owner", "invoice_id", "session_id", "supplier_id", "line_number", "piece_id",
        "quantity", "product_id", "variant_id", "product_unit_price_halalas", "approved_by",
        "received_by", "writer", "txn_group_id", "ledger_entry_ids", "erp_payable_allowed",
        "available_for_sale", "credit_proven", "order_number", "order_item_id", "unit_index",
        "source_product_id", "component_id", "net_amount", "tax_amount", "gross_amount",
    }:
        return False
    try:
        match_receipt(b, doc, dict(user_id=b["owner"], id=doc["location_id"],
                                   warehouse_id=doc["warehouse_id"]))
        return (b["writer"] in ("legacy", "v2") and b["quantity"] == 1
                and b["erp_payable_allowed"] is b["available_for_sale"] is b["credit_proven"] is False
                and all(token(b[k]) for k in ("txn_group_id", "invoice_id", "supplier_id", "piece_id",
                                              "session_id", "approved_by", "received_by", "product_id"))
                and b["invoice_id"].startswith("msiv2_") and b["ledger_entry_ids"]
                and all(map(token, b["ledger_entry_ids"]))
                and b["component_id"] == b["invoice_id"] + ":" + b["piece_id"] + ":product"
                and Decimal(b["net_amount"]) == Decimal(b["product_unit_price_halalas"])/100
                and Decimal(b["net_amount"]) + Decimal(b["tax_amount"]) == Decimal(b["gross_amount"]))
    except (ValueError, TypeError, ArithmeticError, KeyError):
        return False


async def verified_source(db, owner, invoice, pid):
    from supplier_invoice_integrity import verify_persisted_supplier_invoice
    from preparation_piece_barcode import preparation_piece_id
    from operational_balance_sources import invoice_component_amounts
    from operational_physical_receipts import helpers
    invoice = await verify_persisted_supplier_invoice(
        db, user_id=owner, invoice_id=invoice["id"], session_id=invoice["session_id"],
        supplier_id=invoice["supplier_id"])
    require(invoice.get("approved_by") == invoice.get("supplier_approved_by"), "approval_mismatch")
    pieces = await db["mezan_preparation_pieces_v1"].find(
        {"user_id": owner, "piece_id": pid}).limit(2).to_list(2)
    require(len(pieces) == 1, "piece_missing_or_duplicate")
    piece = pieces[0]
    b = approved_piece(invoice, piece)
    require(not piece.get("bundle_supplier_reference") and not piece.get("experiment_archived_at")
            and b["received_by"] == b["approved_by"], "custody_actor_or_bundle")
    if b["writer"] == "v2":
        from accounting_ledger_v2 import get_journal_v2
        journal = await get_journal_v2(db, user_id=owner, txn_group_id=b["txn_group_id"])
        require(sorted(r["id"] for r in journal["entries"]) == sorted(b["ledger_entry_ids"]), "entry_mismatch")
    order = {k: piece.get(k) for k in ("order_number", "order_item_id", "unit_index")}
    require(token(order["order_number"]) and token(order["order_item_id"])
            and type(order["unit_index"]) is int and order["unit_index"] > 0
            and preparation_piece_id(user_id=owner, **order) == pid, "piece_identity")
    source = b["product_id"]
    require(str(piece.get("product_id")) == source
            and (str(piece.get("variant_id") or piece.get("salla_variant_id") or "") or None)
            == b["variant_id"], "piece_product_changed")
    products = await db[helpers().PRODUCTS].find({
        "user_id": owner, "archived": {"$ne": True},
        "$or": [{key: source} for key in ("mezan_product_id", "salla_product_id", "id")],
    }).limit(2).to_list(2)
    require(len(products) == 1 and token(products[0].get("mezan_product_id")), "unproven_product_mapping")
    product = products[0]
    variants = product.get("variants") or []
    require((not variants and not product.get("variants_count") and not b["variant_id"]) or
            (token(b["variant_id"]) and sum(str(v.get("id")) == b["variant_id"] for v in variants) == 1),
            "unproven_variant")
    amounts = invoice_component_amounts(invoice)[(pid, "product")]
    b.update(order, source_product_id=source, product_id=product["mezan_product_id"],
             component_id=f"{invoice['id']}:{pid}:product",
             **{k: amounts[k] for k in ("net_amount", "tax_amount", "gross_amount")})
    return b, piece


def exit_ids(stable, owner, rid, action):
    operation = stable("supplier-custody", owner, rid, action)
    kind = "physical-issue" if action == "issue_to_order" else "physical-return"
    return operation, stable(kind, owner, rid, operation)


async def movement(db, owner, proof):
    """A counter or a calculated key alone is never evidence of exit."""
    from operational_physical_receipts import EVENTS, helpers
    rid = proof["receipt_id"]
    issued = proof.get("issued_quantity", 0)
    returned = proof["returned_quantity"]
    require((issued, returned) in ((0, 0), (1, 0), (0, 1)), "invalid_custody_balance")
    rows = await db[EVENTS].find({"user_id": owner, "receipt_id": rid,
        "event_type": {"$in": ["physical_order_issue", "physical_supplier_return"]}}).limit(2).to_list(2)
    require(len(rows) == issued + returned, "unproven_exit")
    if not rows:
        return "held", None
    action = "issue_to_order" if issued else "supplier_return"
    operation, eid = exit_ids(helpers().stable_id, owner, rid, action)
    event = rows[0]
    require(event["id"] == event["_id"] == eid and event.get("source_operation_id") == operation
            and event["event_type"] == ("physical_order_issue" if issued else "physical_supplier_return")
            and event.get("quantity") == 1 and token(event.get("recorded_by"))
            and token(event.get("occurred_at")), "exit_mismatch")
    return ("issued" if issued else "returned"), event


async def require_handoff(db, owner, piece):
    """Owner serialization makes issue, return and preparation receipt mutually exclusive."""
    from fastapi import HTTPException
    from operational_physical_receipts import RECEIPTS, LOCATIONS, helpers
    for row in piece.get("supplier_receiving_history") or []:
        iid = row.get("invoice_id")
        if not str(iid).startswith("msiv2_"):
            continue
        rid = helpers().stable_id("physical-receipt", owner, row.get("supplier_id"), iid, piece["piece_id"])
        proof = await db[RECEIPTS].find_one({"user_id": owner, "_id": rid})
        if proof:
            try:
                b = proof["supplier_custody"]
                require(proof["receipt_id"] == rid and b["piece_id"] == piece["piece_id"]
                        and b["invoice_id"] == iid and b["order_number"] == piece["order_number"]
                        and b["order_item_id"] == piece["order_item_id"] and b["unit_index"] == piece["unit_index"],
                        "order_mismatch")
                state, _ = await movement(db, owner, proof)
                require(state == "issued", "supplier_custody_" + state)
                loc = await db[LOCATIONS].find_one({"user_id": owner, "id": proof["location_id"]})
                require(loc, "location_missing")
                match_receipt(b, proof, loc)
                require(not any(item["quantity"] for item in (loc.get("occupancy") or {}).get("items", [])
                                if item.get("receipt_id") == rid), "unreleased_quantity")
            except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
                raise HTTPException(409, detail={"code": "supplier_custody_order_issue_required"}) from exc
