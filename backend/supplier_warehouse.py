"""Optional, non-sellable storage for an invoiced piece in the existing supplier flow."""
from decimal import Decimal
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import operational_physical_receipts as physical
from preparation_piece_barcode import parse_preparation_piece_barcode
from product_inventory_rules import canonical_specifications
from supplier_custody_evidence import (
    EvidenceGap, exit_ids, match_receipt, movement, require, verified_source,
)


class WarehouseScan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["receive", "issue_to_order", "supplier_return"]
    piece_barcode: str = Field(min_length=1, max_length=100)
    location_barcode: str = Field(min_length=1, max_length=200)
    receipt_id: str | None = Field(default=None, pattern=r"^physical-receipt:[0-9a-f]{64}$")


async def _authorize(db, user, invoice_id):
    from supplier_receiving_routes import (
        _actor_context, _require_permission, _supplier_invoice_for_viewer, RECEIVE_PERMISSION,
    )
    viewer = await _actor_context(db, user)
    _require_permission(viewer, RECEIVE_PERMISSION)
    # Native requests may have an owner principal. Never use it for the warehouse grant.
    subject = {"id": viewer["actor_id"], "_session_client": user.get("_session_client")}
    _, ctx = await physical._context(db, subject)
    if (ctx["merchant_id"] != viewer["merchant_id"] or ctx["actor_id"] != viewer["actor_id"]
            or ctx["is_owner"] != viewer["is_owner"]):
        raise HTTPException(403, detail={"code": "supplier_custody_actor_changed"})
    invoice = await _supplier_invoice_for_viewer(db, context=viewer, invoice_id=invoice_id)
    return subject, ctx, invoice


async def _location(db, owner, ctx, barcode):
    from fulfillment_v2_routes import _warehouse_allowed
    rows = await db[physical.LOCATIONS].find({
        "user_id": owner, "state": {"$ne": "disabled"}, "cabinet_archive": {"$exists": False},
        "$or": [{"barcode_value": barcode}, {"code": barcode}],
    }).limit(2).to_list(2)
    require(len(rows) == 1 and (rows[0].get("barcode_value") or rows[0].get("code")) == barcode,
            "location_barcode_unknown_or_ambiguous")
    if not _warehouse_allowed(ctx, [rows[0]["warehouse_id"]]):
        raise HTTPException(403, detail={"code": "inventory_warehouse_not_assigned"})
    return rows[0]


def _eligible(piece, actor):
    require(piece.get("status") == "received" and piece.get("execution_status") == "received_from_supplier"
            and piece.get("supplier_dispatch_status") == "received" and piece.get("received_at")
            and piece.get("remaining_service_count") == 0 and not piece.get("active_hold_id")
            and not piece.get("supplier_receiving_session_id")
            and piece.get("preparation_receipt_status") != "received"
            and piece.get("assembly_status") != "ready", "piece_not_in_supplier_custody")
    require(actor["is_owner"] or piece.get("responsible_employee_id") == actor["actor_id"],
            "piece_reassigned")


async def _read(db, binding, rid, ctx):
    from fulfillment_v2_routes import _warehouse_allowed
    owner = ctx["merchant_id"]
    proof = await db[physical.RECEIPTS].find_one({"_id": rid, "user_id": owner})
    if not proof:
        return {"state": "not_received", "receipt_id": None}
    require(proof.get("supplier_custody") == binding, "receipt_binding_mismatch")
    if not _warehouse_allowed(ctx, [proof["warehouse_id"]]):
        raise HTTPException(403, detail={"code": "inventory_warehouse_not_assigned"})
    location = await db[physical.LOCATIONS].find_one({"user_id": owner, "id": proof["location_id"]})
    require(location, "location_missing")
    arrival = await db[physical.EVENTS].find_one({
        "_id": rid, "id": rid, "user_id": owner, "receipt_id": rid, "event_type": "physical_receipt",
        "recorded_by": proof["recorded_by"], "occurred_at": proof["occurred_at"], "quantity": 1})
    require(arrival, "receipt_event_missing")
    state, event = await movement(db, owner, proof)
    items = [row for row in (location.get("occupancy") or {}).get("items", []) if row.get("receipt_id") == rid]
    if state == "held" or items:
        require(len(items) == 1 and items[0].get("saleability_status") == "held_for_order"
                and await physical.verified_pending(db, owner, location, items[0]),
                "unproven_occupancy")
    match_receipt(binding, proof, location, event if state == "returned" else None)
    return dict(state=state, receipt_id=rid, location_id=location["id"], warehouse_id=location["warehouse_id"],
                receipt_event_id=arrival["id"], source_type=proof["source_type"],
                source_document_id=proof["source_document_id"], source_line_id=proof["source_line_id"],
                configuration_key=proof["inventory_identity"]["configuration_key"],
                cutover_id=proof["cutover_id"], recorded_by=proof["recorded_by"], occurred_at=proof["occurred_at"],
                exit_event_id=event["id"] if event else None,
                exit_operation_id=event["source_operation_id"] if event else None,
                exit_actor=event["recorded_by"] if event else None,
                exit_at=event["occurred_at"] if event else None)


async def _apply(db, subject, ctx, invoice, pid, scan):
    p = physical.helpers()
    owner = ctx["merchant_id"]
    binding, piece = await verified_source(db, owner, invoice, pid)
    if not ctx["is_owner"] and binding["approved_by"] != ctx["actor_id"]:
        raise HTTPException(403, detail={"code": "supplier_custody_actor_changed"})
    rid = p.stable_id("physical-receipt", owner, invoice["supplier_id"], invoice["id"], pid)
    result = await _read(db, binding, rid, ctx)
    if scan:
        loc = await _location(db, owner, ctx, scan.location_barcode)
        require(not result["receipt_id"] or result["location_id"] == loc["id"], "receipt_location_changed")
        if scan.action == "receive":
            require(scan.receipt_id is None, "unexpected_receipt_id")
            if result["state"] == "not_received":
                _eligible(piece, ctx)
                require(not await db[physical.RECEIPTS].find_one({
                    "user_id": owner, "source_type": physical.SOURCE, "source_line_id": pid,
                    "supplier_custody": {"$exists": True}}), "piece_already_stored")
                payload = dict(supplier_id=binding["supplier_id"], source_document_id=invoice["id"],
                    source_line_id=pid, location_id=loc["id"], scanned_location_barcode=scan.location_barcode,
                    line=dict(item_type="PRODUCT", product_id=binding["product_id"],
                              variant_id=binding["variant_id"], quantity=1),
                    preparation_state="ready_complete", unit="piece",
                    specifications=canonical_specifications(piece.get("specifications_snapshot")),
                    operational_unit_cost=format(Decimal(binding["product_unit_price_halalas"])/100, ".2f"))
                await physical._receive(db, user=subject, payload=payload, supplier_custody=binding)
        else:
            require(result["receipt_id"] == scan.receipt_id == rid, "original_receipt_required")
            wanted = "issued" if scan.action == "issue_to_order" else "returned"
            require(result["state"] in ("held", wanted), "receipt_already_closed")
            if result["state"] == "held":
                _eligible(piece, ctx)
                operation, _ = exit_ids(p.stable_id, owner, rid, scan.action)
                await physical._return_pending(db, user=subject, receipt_id=rid, quantity=1,
                                               source_return_id=operation, custody_action=scan.action)
        result = await _read(db, binding, rid, ctx)
        require(result["state"] != "not_received", "receipt_missing_after_write")
    return {**binding, **result, "contract": "supplier_warehouse_v1", "currency": "SAR", "unit": "piece",
            "financial_writer": "mezan", "erp_mode": "draft_only",
            "erp_credit_allowed": False, "product_name": piece.get("product_name")}


async def warehouse(db, user, invoice_id, barcode, scan=None):
    from inventory_write_gate import admitted
    from operational_atomic import operational_owner
    pid = parse_preparation_piece_barcode(barcode)
    if not pid:
        raise HTTPException(422, detail={"code": "supplier_piece_barcode_invalid"})
    subject, ctx, invoice = await _authorize(db, user, invoice_id)
    owner = ctx["merchant_id"]

    async def commit(scoped):
        _, current = await physical._context(scoped, subject)
        if any(ctx[k] != current[k] for k in ("merchant_id", "actor_id", "is_owner")):
            raise HTTPException(403, detail={"code": "supplier_custody_actor_changed"})
        return await _apply(scoped, subject, current, invoice, pid, scan)

    async def transaction():
        return await operational_owner(db, owner, commit, profile="physical_receipt")

    try:
        if scan is None:
            # GET does not acquire an inventory admission or increment an owner revision.
            from accounting_atomic import SessionDatabase
            from accounting_write_control import AccountingDatabase
            root = db.current() if isinstance(db, AccountingDatabase) else db
            async with await root.client.start_session(snapshot=True) as session:
                view = SessionDatabase(root, session)
                view._owner = owner
                result = await commit(view)
                if result["state"] == "returned" and ctx["is_owner"]:
                    result["operational_acceptances"] = await acceptances(view, result)
                return result
        return await admitted(db, owner, "supplier_custody:" + scan.action, transaction)
    except EvidenceGap as exc:
        raise HTTPException(409, detail={"code": "supplier_custody_" + str(exc)}) from exc
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise HTTPException(409, detail={"code": "supplier_custody_evidence_invalid"}) from exc


def attach_supplier_warehouse(router, db, current_user):
    path = "/invoices/{invoice_id}/warehouse"

    @router.get(path)
    async def inspect_piece(invoice_id: str, piece_barcode: str, user=Depends(current_user)):
        return await warehouse(db, user, invoice_id, piece_barcode)

    @router.post(path)
    async def scan_piece(invoice_id: str, payload: WarehouseScan, user=Depends(current_user)):
        return await warehouse(db, user, invoice_id, payload.piece_barcode, payload)


async def acceptances(db, result):
    """Optional owner readback of component-level acceptance. Never a credit journal."""
    from operational_balance_store import STATES, RECEIPTS, digest
    owner, component = result["owner"], result["component_id"]
    state = await db[STATES].find_one({"_id": owner, "owner_id": owner},
                                      {"supplier_returns": 1, "engine.facts": 1}) or {}
    rows = state.get("supplier_returns") or []
    facts = (state.get("engine") or {}).get("facts") or {}
    total, matched, seen = Decimal(0), [], set()
    for row in rows:
        if row.get("receipt_id") != component:
            continue
        rid, evidence = row["id"], row["evidence_receipt_id"]
        amount = Decimal(row["amount"])
        total += amount
        fact = facts.get("return:" + rid) or {}
        require(row.get("accepted") is True and row.get("actor_id") == owner and row.get("accepted_at")
                and rid == digest([owner, "supplier_return", row["request_id"]]) and rid not in seen
                and fact.get("receipt_id") == "receipt:" + component and Decimal(fact["amount"]) == amount
                and amount > 0 and total <= Decimal(result["gross_amount"])
                and evidence and sum(r.get("evidence_receipt_id") == evidence for r in rows) == 1
                and await db[RECEIPTS].find_one({"_id": evidence, "owner_id": owner}, {"_id": 1}),
                "acceptance_unverified")
        seen.add(rid)
        matched.append({k: row[k] for k in ("id", "amount", "actor_id", "accepted_at", "evidence_receipt_id")})
    return matched
