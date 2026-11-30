"""Prospective, atomic operational posting for a newly finalized supplier receipt.

Called only from the fresh receiving-close transaction, after the existing
document/ledger/physical-component verification. Never replay historical
invoices, launch a global reconciliation, or advance its freshness watermark.
The owner aggregate CAS and invoice marker commit in the receiving transaction.
Immutable archive pages are staged using the existing majority-write contract;
a rollback can leave unreferenced pages, never a published financial change.
"""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import os

from operational_balance_engine import RIYADH, amount, money, fingerprint
from operational_balance_sources import (
    instant, invoice_component_amounts, physical_order_item_id, physical_unit_index,
)
from operational_balance_store import STATES, MAX_STATE_BYTES, fail, logical_state
from operational_balance_archive import ArchiveError, CapacityError, prepare, stage_pages
from operational_financial_activity_runtime import prepare_in_thread
from operational_native_purchase_link import collision_with_saved_link
from operational_invoice_numbers import supplier_reference
from operational_receiving_coverage import _validate_native_line_totals

FLAG = "OPERATIONAL_NEW_SUPPLIER_POST_ENABLED"
MARKER = "operational_balance_posting"
INVOICES = "mezan_supplier_invoices_v2"


def enabled():
    return os.environ.get(FLAG) == "1"


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _identity(value):
    _require(isinstance(value, str) and bool(value.strip()) and value == value.strip(),
             "supplier_direct_identity_invalid")
    return value


def _canonical_orders(documents, numbers, owner, approved):
    result, seen = {}, set()
    for doc in documents:
        raw = (doc.get("raw_by_source") or {}).get("salla_direct")
        _require(doc.get("user_id") == owner and isinstance(raw, dict),
                 "supplier_direct_canonical_order_missing")
        number = str(raw.get("reference_id") or raw.get("order_number") or "")
        oid = str(raw.get("id") or "")
        _require(number in numbers and str(doc.get("order_number")) == number
                 and bool(oid) and number not in result and oid not in seen,
                 "supplier_direct_canonical_order_ambiguous")
        created = instant(raw.get("date") or raw.get("created_at") or raw.get("order_date"))
        _require(created <= approved, "supplier_direct_order_date_invalid")
        _require(not (doc.get("g47_salla_snapshot") or {}).get("requires_authoritative_refresh"),
                 "supplier_direct_canonical_order_stale")
        result[number] = oid
        seen.add(oid)
    _require(set(result) == numbers, "supplier_direct_canonical_order_missing")
    return result


def _receipt_plan(state, invoice, pieces, order_ids):
    """Build exactly the fact/obligation identities used by the full reducer."""
    owner = _identity(invoice.get("user_id"))
    iid = _identity(invoice.get("id"))
    sid = _identity(invoice.get("supplier_id"))
    ref = _identity(invoice.get("invoice_number"))
    approved = instant(invoice["approved_at"])
    _require(state.get("owner_id") == owner and state.get("status") == "active"
             and instant(state["started_at"]) <= approved,
             "supplier_direct_state_or_cutoff_invalid")
    _require(invoice.get("status") == "payable_posted"
             and invoice.get("financial_integrity_verified") is True
             and invoice.get("liability_created") is True
             and not invoice.get("experiment_mode") and not invoice.get("experiment_run_id")
             and invoice.get("currency") == "SAR",
             "supplier_direct_invoice_not_eligible")
    _require(type(invoice.get("total_halalas")) is int and invoice["total_halalas"] > 0,
             "supplier_direct_invoice_amount_invalid")
    if collision_with_saved_link(state, sid, ref, iid):
        raise ValueError("supplier_direct_document_collision")
    other = list(state.get("inventory_purchases", []))
    other.extend(p for case in state.get("customer_exchanges", []) for p in case.get("purchases", []))
    _require(not any(p.get("supplier_id") == sid and supplier_reference(p) == ref for p in other),
             "supplier_direct_document_collision")
    by_piece = {}
    for piece in pieces:
        pid = _identity(piece.get("piece_id"))
        _require(piece.get("user_id") == owner and piece.get("id") == pid
                 and pid not in by_piece and piece.get("supplier_id") == sid
                 and physical_order_item_id(piece) and physical_unit_index(piece) is not None,
                 "supplier_direct_piece_identity_invalid")
        by_piece[pid] = piece
    covered = set()
    amounts = invoice_component_amounts(invoice)
    _validate_native_line_totals(invoice, amounts)
    plan = {}
    for line in invoice["lines"]:
        ids = line["piece_ids"]
        services = line.get("services") or []
        service_ids = [_identity(s.get("service_id")) for s in services]
        _require(line.get("product_price_authority") == "mezan_v2"
                 and bool(ids) and line.get("quantity") == len(ids)
                 and len(set(service_ids)) == len(service_ids),
                 "supplier_direct_line_invalid")
        for pid in ids:
            _require(pid in by_piece and pid not in covered, "supplier_direct_piece_coverage_invalid")
            covered.add(pid)
            order_id = _identity(order_ids.get(str(by_piece[pid].get("order_number"))))
            # Match operational_balance_sources' service-only product rule.
            has_product = (line.get("product_charge_eligible") is not False
                           and (money(line.get("product_unit_price_halalas")) > 0 or not services))
            components = ["product"] if has_product else []
            components += ["service:" + service_id for service_id in service_ids]
            _require(bool(components), "supplier_direct_component_missing")
            for component in components:
                item = pid if component == "product" else pid + ":" + component
                rid = "receipt:" + iid + ":" + pid + ":" + component
                estimate = "supplier:" + order_id + ":" + item
                key = estimate + ":" + rid
                part = amounts[(pid, component)]
                gross, net, tax = (money(part[k]) for k in ("gross_amount", "net_amount", "tax_amount"))
                _require(gross == net + tax and gross == money(part["amount"])
                         and gross * 100 == (gross * 100).to_integral_value(),
                         "supplier_direct_component_amount_invalid")
                fact = {"order_id": order_id, "item_id": item, "supplier_id": sid,
                        "amount": amount(gross), "gross_amount": amount(gross),
                        "net_amount": amount(net), "tax_amount": amount(tax),
                        "tax_evidence": deepcopy(part.get("tax_evidence")),
                        "accepted_at": approved.isoformat()}
                row = {"id": key, "kind": "supplier", "party_id": sid,
                       "party_type": "supplier", "currency": "SAR", "direction": "payable",
                       "expected": "0.00", "confirmed": fact["amount"],
                       "business_date": approved.astimezone(RIYADH).date().isoformat(),
                       "evidence_ids": [rid], "net_amount": fact["net_amount"],
                       "tax_amount": fact["tax_amount"], "gross_amount": fact["gross_amount"],
                       "returned_amount": "0.00", "tax_evidence": deepcopy(fact["tax_evidence"]),
                       "source_invoice_id": iid, "source_invoice_number": ref,
                       "source_component_fully_invoiced": True,
                       "source_invoice_approved_at": approved.isoformat()}
                plan[rid] = (key, estimate, fact, row)
    _require(covered == set(by_piece) and bool(plan) and
             sum((money(v[2]["amount"]) for v in plan.values()), Decimal(0)) * 100 == invoice["total_halalas"],
             "supplier_direct_invoice_total_conflict")
    return plan


def apply_new_invoice(state, invoice, pieces, order_ids):
    """Pure, all-or-nothing invoice projection; the caller owns transaction/CAS.

    Existing facts, returns and payments are never rewritten. Only a proven
    estimate for the same component is retired. The full refresh will observe
    the same immutable receipt identities, so it cannot charge them twice.
    """
    plan = _receipt_plan(state, invoice, pieces, order_ids)
    iid, sid, ref = (invoice[k] for k in ("id", "supplier_id", "invoice_number"))
    engine = state.get("engine", {})
    facts, rows = engine.get("facts", {}), engine.get("obligations", {})
    targets = {v[0] for v in plan.values()}
    items = {v[2]["item_id"] for v in plan.values()}
    for rid, saved in facts.items():
        if rid.startswith("receipt:") and rid not in plan:
            _require(saved.get("item_id") not in items and not rid.startswith("receipt:" + iid + ":"),
                     "supplier_direct_existing_component_conflict")
    for key, row in rows.items():
        if key not in targets and not row.get("derived_credit"):
            _require(row.get("source_invoice_id") != iid and not (
                row.get("party_type") == "supplier" and row.get("party_id") == sid
                and row.get("source_invoice_number") == ref),
                "supplier_direct_existing_invoice_conflict")
    present = []
    for rid, (key, estimate, fact, row) in plan.items():
        if rid in facts or key in rows:
            saved = rows.get(key, {})
            _require(facts.get(rid) == fact and all(saved.get(k) == v for k, v in row.items()),
                     "supplier_direct_existing_evidence_conflict")
            present.append(rid)
    if present:
        _require(len(present) == len(plan), "supplier_direct_partial_posting")
        return state, "already_posted"
    allocated = {a.get("obligation_id") for m in state.get("movements", [])
                 for a in m.get("allocations", [])}
    _require(not (allocated & targets), "supplier_direct_existing_allocation_conflict")
    after = deepcopy(state)
    dest = after.setdefault("engine", {})
    new_facts = dest.setdefault("facts", {})
    new_rows = dest.setdefault("obligations", {})
    history = dest.setdefault("audit", [])
    actor = _identity(invoice.get("approved_by"))
    stamp = instant(invoice["approved_at"]).isoformat()
    def record(key, before, current):
        event = {"action": "operational_reconciled", "obligation_id": key,
                 "actor_id": actor, "source": "supplier_receiving_v2",
                 "reason": "تسجيل فاتورة استلام المورد عند اعتمادها",
                 "before": deepcopy(before), "after": deepcopy(current), "at": stamp}
        event["id"] = fingerprint({**event, "sequence": len(history)})
        history.append(event)
    for rid, (key, estimate, fact, row) in plan.items():
        if estimate in new_rows:
            prior = new_rows[estimate]
            _require(prior.get("kind") == "supplier" and prior.get("party_type") == "supplier"
                     and prior.get("direction") == "payable" and estimate not in allocated
                     and money(prior.get("confirmed", "0")) == 0
                     and not prior.get("evidence_ids") and not prior.get("derived_credit"),
                     "supplier_direct_estimate_conflict")
            if money(prior.get("expected", "0")):
                new_rows[estimate] = {**prior, "expected": "0.00"}
                record(estimate, prior, new_rows[estimate])
        new_facts[rid] = fact
        new_rows[key] = row
        record(key, None, row)
    from operational_workspace_supplier_invoices import invoice_actor
    actor_id, name = invoice_actor(invoice)
    if actor_id:
        dest.setdefault("supplier_invoice_actors", {})[iid] = {
            "supplier_id": sid, "id": actor_id, "name": name}
    return after, "posted"


async def post_new_invoice(db, *, owner, invoice, pieces, session):
    """Only fresh receiving close calls this, while its transaction is open."""
    if not enabled():
        return None
    if not getattr(session, "in_transaction", False):
        fail("supplier_direct_transaction_required", "يلزم اعتماد الفاتورة والقيد في معاملة واحدة", 503)
    if invoice.get("user_id") != owner:
        fail("supplier_direct_owner_mismatch", "تعذر التحقق من مالك الفاتورة")
    # Existing read-only adapter binds every state/archive read to this session.
    from operational_supplier_invoice_preview import SnapshotReads
    from operational_balance_service import accounting_inactive
    scoped = SnapshotReads(db, owner, session)
    stored = await scoped[STATES].find_one({"_id": owner, "owner_id": owner})
    if not stored or stored.get("status") != "active":
        return None
    await accounting_inactive(scoped, owner)
    before = await logical_state(scoped, owner, stored)
    try:
        approved = instant(invoice["approved_at"])
        _require(approved <= datetime.now(timezone.utc), "supplier_direct_approval_future")
        numbers = {str(p.get("order_number") or "") for p in pieces}
        _require(bool(numbers) and "" not in numbers, "supplier_direct_order_number_missing")
        documents = []
        ordered = sorted(numbers)
        for offset in range(0, len(ordered), 100):
            batch = ordered[offset:offset + 100]
            variants = batch + [int(n) for n in batch if n.isascii() and n.isdecimal()
                                and len(n) <= 18 and str(int(n)) == n]
            docs = await db["unified_orders"].find(
                {"user_id": owner, "order_number": {"$in": variants}},
                {"_id": 0, "user_id": 1, "order_number": 1, "raw_by_source.salla_direct": 1,
                 "g47_salla_snapshot.requires_authoritative_refresh": 1},
                session=session).to_list(2 * len(batch) + 1)
            _require(len(docs) <= len(batch), "supplier_direct_canonical_order_ambiguous")
            documents.extend(docs)
        order_ids = _canonical_orders(documents, numbers, owner, approved)
        after, status = await prepare_in_thread(apply_new_invoice, before, invoice, pieces, order_ids)
        if status == "posted":
            after["revision"] = before["revision"] + 1
            packed, pages = await prepare_in_thread(prepare, owner, stored, before, after, MAX_STATE_BYTES)
            # Pages are immutable and may safely precede the transaction's head.
            # Do not attach a separate write concern to a transactional operation.
            await stage_pages(db, pages)
            result = await db[STATES].replace_one(
                {"_id": owner, "owner_id": owner, "revision": before["revision"]},
                packed, session=session)
            if result.matched_count != 1:
                fail("supplier_direct_state_revision_changed", "تغيرت الأرصدة أثناء الاعتماد؛ أعد المحاولة")
        marker = {"status": "posted", "revision": after["revision"],
                  "approved_at": approved.isoformat(), "invoice_id": invoice["id"]}
        saved = await db[INVOICES].update_one(
            {"user_id": owner, "id": invoice["id"], "status": "payable_posted",
             MARKER: {"$exists": False}}, {"$set": {MARKER: marker}}, session=session)
        if saved.matched_count != 1:
            fail("supplier_direct_invoice_marker_conflict", "تعذر تأكيد ربط القيد بالفاتورة")
        return marker
    except (ArchiveError, CapacityError) as exc:
        fail("supplier_direct_archive_unavailable", "تعذر حفظ الأرصدة كاملة؛ لم تعتمد الفاتورة", 503)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        reason = str(exc)
        if not reason.startswith(("supplier_direct_", "supplier_review_", "supplier_invoice_")):
            reason = "supplier_direct_evidence_invalid"
        fail(reason, "تعذر تسجيل مستحق المورد؛ لم تعتمد الفاتورة. راجع دليل القطعة والطلب.")
