"""Bounded readback of explicitly linked, provider-executed customer refunds.

A statement is evidence for reconciliation only. It cannot originate either
the liability to the customer or its payment, or select the funding account.
"""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import re

from accounting_ledger_v2 import (
    GROUPS_COLLECTION, OPERATION_ID, has_bounded_journal_reversal_v2, read_bounded_verified_journal_v2,
)
from accounting_receivable_service import digest
from accounting_recognition_evidence import REFUNDED, canonical_identity
from operational_monitor_provider_receipt_common import RIYADH, _one, _require
from operational_payment_evidence import _amount, _instant

MAX_PAYMENTS = 12
MAX_STATEMENTS = 4


@dataclass(frozen=True)
class _RefundLine:
    row: dict
    payments: list
    links: list

    @property
    def amount(self):
        return _money(self.row["actual_refund_amount"]) + _money(self.row["actual_partial_refund_amount"])


def _money(value):
    return _amount(value, "SAR")


def _identity(value):
    _require(isinstance(value, str) and value == canonical_identity(value), "refund_identity_conflict")
    return value


async def _journal(db, owner, gid, kind, key, actor, when, metadata, legs):
    # A valid seal on one group cannot disprove another use of the same event.
    _identity(gid)
    field = {"bnpl_sale": "recognition_event_key", "customer_refund_due": "refund_case_id",
             "customer_refund_payment": "refund_payment_id"}[kind]
    identity = {"metadata." + field: metadata[field]}
    if kind == "customer_refund_due":
        # The payment also carries the case ID, with its own economic event.
        identity["txn_type"] = kind
    group = await _one(db[GROUPS_COLLECTION], {"user_id": owner, "operation_id": OPERATION_ID,
        "$or": [{"txn_group_id": gid}, {"idempotency_key": key}, identity]}, projection={"_id": 1})
    _require(group["_id"] == gid, "refund_journal_conflict")
    journal = await read_bounded_verified_journal_v2(db, user_id=owner, txn_group_id=gid)
    head = journal["group"]
    meta = head["metadata"]
    _require(head["status"] == "posted" and head["txn_type"] == kind and head["currency"] == "SAR"
             and head["source"] == "mz2_existing_financial_cutover" and head["posted_by"] == actor
             and head["idempotency_key"] == meta["business_event_key"] == key
             and _instant(head["effective_at"]) == _instant(when)
             and not head.get("reversal_of_txn_group_id")
             and not await has_bounded_journal_reversal_v2(db, user_id=owner, txn_group_id=gid)
             and all(meta[k] == v for k, v in metadata.items())
             and len(legs) == len(journal["entries"]), "refund_journal_conflict")
    for leg, expected in zip(journal["entries"], legs, strict=True):
        _require(leg["entry_type"] == kind and _money(leg["amount"]) * 100 == leg["amount_minor"]
                 and (leg["entity_type"], leg["entity_id"], leg["sub_account"],
                      leg["side"], _money(leg["amount"])) == expected, "refund_journal_conflict")
    return head["content_hash"]


def _tax_legs(tax, gross, side):
    net, vat = _money(tax["net"]), _money(tax["tax"])
    _require(net + vat == _money(tax["gross"]) == gross, "refund_tax_conflict")
    return [(entity, account, None, side, value) for entity, account, value in (
        ("revenue", "bnpl_sales", net), ("tax", "sales_vat_payable", vat)) if value]


async def _sale(db, owner, lines, case, shares, amount):
    provider, number = case["original_provider"], case["order_number"]
    pid = _identity(case["original_payment_id"])
    key = f"bnpl_sale:{provider}:{pid}"
    original = digest([owner, key])
    sale = await _one(db.mz2_recognition_events, {"user_id": owner, "$or": [
        {"_id": original}, {"status": "posted", "proposal.event.kind": "sale",
                            "proposal.event.order_number": number}]})
    proposal = sale["proposal"]
    event, tax = proposal["event"], proposal["tax"]
    gross = _money(event["amount"])
    _require(case["original_key"] == sale["_id"] == proposal["event_key"] == original
             and sale["status"] == "posted" and event["kind"] == "sale" and event["provider"] == provider
             and event["provider_payment_id"] == event["canonical_event_id"] == pid
             and event["order_number"] == number and event["idempotency_key"] == key and event["currency"] == "SAR"
             and _instant(event["recognized_at"]) <= _instant(case["recognized_at"])
             and amount <= gross == _money(event["sale_amount"]) == _money(shares.get(number, gross)),
             "refund_original_conflict")
    for line in lines:
        row = line.row
        _require(row["order_number"] == number and row["provider"] == provider
                 and (provider != "tamara" or row["tamara_order_id"] == pid
                      and _money(row["actual_gross_amount"]) == gross)
                 and bool(_money(row["actual_refund_amount"])) == (line.amount == gross),
                 "refund_original_conflict")
    economic = {k: event[k] for k in ("kind", "provider", "provider_payment_id", "canonical_event_id",
                "order_number", "amount", "sale_amount", "currency", "recognized_at")}
    _require(proposal["preview_hash"] == digest({k: v for k, v in proposal.items() if k != "preview_hash"})
             and sale["economic_hash"] == proposal["economic_hash"] == digest(economic), "refund_original_conflict")
    seal = await _journal(db, owner, sale["txn_group_id"], "bnpl_sale", key, sale["actor_id"],
        event["recognized_at"], dict(recognition_event_key=original, provider=provider, provider_id=pid,
            order_reference_id=number, recognized_at=event["recognized_at"], sales_tax=tax,
            recognition_source=event["source"]),
        [("payment_gateway", provider, "receivable", "debit", gross), *_tax_legs(tax, gross, "credit")])
    return gross, digest([sale, seal])


async def _entitlement(db, owner, lines, shares):
    payments = [p for line in lines for p in line.payments]
    first = payments[0]
    amount = sum(line.amount for line in lines)
    cid = digest([owner, "customer_refund_case", _identity(first["case_reference"])])
    original = _identity(first["original_key"])
    # All linked portions must belong to one confirmed case for this sale.
    case = await _one(db.mz2_customer_refunds, {"user_id": owner, "$or": [
        {"id": cid}, {"original_key": original, "recognized": True}]})
    confirmation = case["confirmation"]
    due, remaining = _money(case["amount"]), _money(case["remaining"])
    _require(case["_id"] == case["id"] == cid and case["original_key"] == original
             and case["case_reference"] == first["case_reference"] and case["original_provider"] == lines[0].row["provider"]
             and case["order_number"] == lines[0].row["order_number"] and case["recognized"] is True
             and case["accounting_version"] == 2 and confirmation["amount"] == case["amount"]
             and case["recognized_at"] == confirmation["recognized_at"] and confirmation["reason"].strip()
             and _money(case["paid"]) == amount and amount + remaining == due
             and case["state"] == ("partially_paid" if remaining else "paid")
             and all(p["case_id"] == cid and p["original_key"] == original
                     and p["case_reference"] == case["case_reference"] for p in payments),
             "refund_case_conflict")
    gross, sale_stamp = await _sale(db, owner, lines, case, shares, amount)
    _require(due <= gross and not await db.mz2_recognition_events.find_one(
        {"user_id": owner, "original_key": original}, {"_id": 1}, max_time_ms=1500), "refund_history_conflict")
    ref = _identity(confirmation["evidence_ref"])
    eid = digest([owner, original, "refund_entitlement", ref])
    due_id = _identity(case["due_txn_group_id"])
    proof = await _one(db.mz2_refund_entitlements, {"user_id": owner, "$or": [
        {"_id": eid}, {"case_id": cid}, {"txn_group_id": due_id}]})
    _require(proof["_id"] == eid and proof["case_id"] == cid and proof["original_key"] == original
             and proof["txn_group_id"] == due_id and proof["approved_by"] == case["confirmed_by"]
             and proof["confirmation"] == confirmation, "refund_entitlement_conflict")
    seal = await _journal(db, owner, due_id, "customer_refund_due", "refund_entitlement:" + eid,
        proof["approved_by"], case["recognized_at"], dict(refund_case_id=cid, original_recognition_key=original,
            recognized_at=case["recognized_at"], evidence_ref=ref, sales_tax=case["tax"], refund_accounting_version=2),
        [*_tax_legs(case["tax"], due, "debit"), ("liability", cid, "customer_refund_payable", "credit", due)])
    return case, digest([case, proof, seal, sale_stamp])


async def _execution(db, owner, row, case, payment, link):
    provider = row["provider"]
    rid = _identity(payment["provider_refund_id"])
    proof = payment["proof_bytes"]
    identity = _identity(payment["bank_reference"] or payment["proof_sha256"])
    pid = digest([owner, provider, "customer_refund_payment", identity.upper()])
    gid = _identity(payment["txn_group_id"])
    paid = _instant(payment["paid_at"])
    amount = _money(payment["amount"])
    _require(payment["_id"] == payment["id"] == pid and link["event_key"] == "daily-refund:" + pid
             and link["refund_id"] in (rid, pid) and link["txn_group_id"] == gid
             and payment["status"] == "posted" and payment["accounting_version"] == 2
             and payment["execution_channel"] == payment["original_provider"] == provider
             and payment["order_number"] == row["order_number"] and not payment.get("bank_account_id")
             and payment["entitlement_txn_group_id"] == case["due_txn_group_id"]
             and 0 < amount == _money(link["amount"])
             and isinstance(proof, bytes) and len(proof) <= 1024 * 1024
             and sha256(proof).hexdigest() == payment["proof_sha256"]
             and _instant(case["recognized_at"]) <= paid <= datetime.now(RIYADH)
             and paid.astimezone(RIYADH).date().isoformat() == row.get("event_date", row["settlement_date"]),
             "refund_execution_conflict")
    alias = {"$regex": r"^\s*" + re.escape(rid) + r"\s*$"}
    scope = {"user_id": owner, "status": "posted"}
    execution = {**scope, "execution_channel": provider, "provider_refund_id": alias}
    _require(not await db.mz2_customer_refund_payments.find_one(
                 {**execution, "_id": {"$ne": pid}}, {"_id": 1}, max_time_ms=1500)
             and not await db.mz2_customer_advance_payments.find_one(execution, {"_id": 1}, max_time_ms=1500)
             and not await db.mz2_recognition_events.find_one({**scope, "proposal.event.provider": provider,
                 "proposal.event.canonical_event_id": alias}, {"_id": 1}, max_time_ms=1500),
             "refund_execution_reused")
    source = await _one(db.payment_refunds, {"user_id": owner, "provider": provider, "provider_refund_id": alias},
        optional=True, projection={k: 1 for k in ("provider_payment_id", "provider_refund_id", "status", "currency",
            "amount", "refunded_at", "synthesised", "raw._fetch_error", "source", "status_source")})
    if source is not None:
        _require(source["provider_payment_id"] == case["original_payment_id"] and source["provider_refund_id"] == rid
                 and source["status"] in REFUNDED and not source.get("synthesised")
                 and (source.get("source") or source.get("status_source")) and not (source.get("raw") or {}).get("_fetch_error")
                 and source["currency"] == "SAR" and _money(source["amount"]) == amount
                 and _instant(source["refunded_at"]) == paid, "refund_provider_conflict")
    meta = {k: payment[k] for k in ("bank_reference", "original_provider", "execution_channel",
            "proof_sha256", "provider_refund_id", "paid_at", "entitlement_txn_group_id")}
    seal = await _journal(db, owner, gid, "customer_refund_payment", "customer_refund_payment:" + pid,
        payment["approved_by"], payment["paid_at"], dict(meta, refund_payment_id=pid, refund_case_id=case["id"],
            refund_accounting_version=2, execution_evidence_basis="existing_execution_contract"),
        [("liability", case["id"], "customer_refund_payable", "debit", amount),
         ("payment_gateway", provider, "receivable", "credit", amount)])
    return digest([link, {k: v for k, v in payment.items() if k != "proof_bytes"}, source, seal])


async def _linked_lines(db, owner, statement, remaining):
    entries = statement.entries
    refunds = {row["id"]: row for row in entries if row["event_type"] == "refund"}
    query = {"user_id": owner, "$or": [{"draft_id": statement.draft_id},
                                       {"entry_id": {"$in": [e["id"] for e in entries]}}]}
    links = await db.mz2_statement_refund_links.find(
        query, max_time_ms=1500).limit(remaining + 1).to_list(remaining + 1)
    if not refunds and not links:
        return []
    _require(0 < len(refunds) <= len(links) <= remaining
             and {x["entry_id"] for x in links} == set(refunds), "refund_links_incomplete")
    lines = []
    for link in links:
        _require(link["draft_id"] == statement.draft_id and link["provider"] == refunds[link["entry_id"]]["provider"]
                 and _identity(link["event_key"]).startswith("daily-refund:") and _identity(link["linked_by"])
                 and link["_id"] == digest([owner, link["event_key"]]), "refund_link_conflict")
    for eid, row in refunds.items():
        selected = sorted((x for x in links if x["entry_id"] == eid), key=lambda x: x["event_key"])
        ids = [x["event_key"].removeprefix("daily-refund:") for x in selected]
        payments = await db.mz2_customer_refund_payments.find({"user_id": owner, "id": {"$in": ids}},
            max_time_ms=1500).limit(len(ids) + 1).to_list(len(ids) + 1)
        payments.sort(key=lambda p: p["id"])
        line = _RefundLine(row, payments, selected)
        _require([p["id"] for p in payments] == ids and sum(_money(p["amount"]) for p in payments) == line.amount
                 and len({_identity(p["case_id"]) for p in payments}) == 1,
                 "refund_amount_conflict")
        lines.append(line)
    return lines


async def _case_links(db, owner, payment, remaining):
    """Discover the other statements only via approved payments and explicit links."""
    history = await db.mz2_customer_refund_payments.find({"user_id": owner, "status": "posted",
        "$or": [{"case_id": payment["case_id"]}, {"original_key": _identity(payment["original_key"])}]},
        {"id": 1}, max_time_ms=1500).limit(remaining + 1).to_list(remaining + 1)
    keys = {"daily-refund:" + _identity(p["id"]) for p in history}
    _require(0 < len(keys) == len(history) <= remaining and all(p["_id"] == p["id"] for p in history),
             "refund_history_conflict")
    links = await db.mz2_statement_refund_links.find({"user_id": owner, "event_key": {"$in": sorted(keys)}},
        max_time_ms=1500).limit(len(keys) + 1).to_list(len(keys) + 1)
    _require(len(links) == len(keys) and {x["event_key"] for x in links} == keys
             and all(x["_id"] == digest([owner, x["event_key"]]) for x in links), "refund_links_incomplete")
    return sorted(links, key=lambda link: link["_id"])


async def _verify_case(db, owner, lines, shares):
    """Check a single entitlement and all of its posted executions together."""
    payments = [p for line in lines for p in line.payments]
    selected = [link for line in lines for link in line.links]
    ids = [p["id"] for p in payments]
    case, stamp = await _entitlement(db, owner, lines, shares)
    stamps = [stamp]
    for line in lines:
        for payment, link in zip(line.payments, line.links, strict=True):
            stamps.append(await _execution(db, owner, line.row, case, payment, link))
    provider = case["original_provider"]
    # Confirmed provider rows can also arrive under a different refund ID.
    # Checking only the selected IDs would miss a second execution.
    refs = [p["provider_refund_id"] for p in payments]
    _require(not await db.payment_refunds.find_one({"user_id": owner, "provider": provider,
        "provider_payment_id": case["original_payment_id"], "status": {"$in": list(REFUNDED)},
        "provider_refund_id": {"$nin": refs}}, {"_id": 1}, max_time_ms=1500), "refund_provider_conflict")
    _require(not await db.mz2_customer_refund_payments.find_one({"user_id": owner, "status": "posted",
        "_id": {"$nin": ids}, "$or": [{"case_id": case["id"]}, {"original_key": case["original_key"]},
            {"txn_group_id": {"$in": [p["txn_group_id"] for p in payments]}}]}, {"_id": 1}, max_time_ms=1500),
        "refund_history_conflict")
    _require(not await db.mz2_statement_refund_links.find_one({"user_id": owner,
        "_id": {"$nin": [x["_id"] for x in selected]}, "$or": [
            {"event_key": {"$in": [x["event_key"] for x in selected]}},
            {"txn_group_id": {"$in": [p["txn_group_id"] for p in payments]}},
            {"provider": provider, "refund_id": {"$in": ids + refs}}]},
        {"_id": 1}, max_time_ms=1500), "refund_execution_reused")
    return digest(stamps)


async def refund_evidence(db, owner, current, related_statement):
    """Verify all connected lines once, keeping the requested receipt's amounts local."""
    statements = {current.draft_id: current}
    pending = [current]
    cases, shares = {}, {}
    # Traverse both ways. The links required by the payment history must
    # exactly equal the links attached to the independently checked files.
    expected, observed = {}, {}
    count = 0
    while pending:
        statement = pending.pop()
        _require(shares.keys().isdisjoint(statement.shares), "refund_capture_reused")
        shares.update(statement.shares)
        lines = await _linked_lines(db, owner, statement, MAX_PAYMENTS - len(observed))
        for line in lines:
            if statement is current:
                count += len(line.payments)
            for link in line.links:
                _require(link["_id"] not in observed, "refund_execution_reused")
                observed[link["_id"]] = link
            first = line.payments[0]
            cid = first["case_id"]
            if cid not in cases:
                cases[cid] = []
                history = await _case_links(db, owner, first, MAX_PAYMENTS - len(expected))
                for link in history:
                    _require(link["_id"] not in expected, "refund_execution_reused")
                    expected[link["_id"]] = link
                    sid = _identity(link["draft_id"])
                    if sid not in statements:
                        _require(len(statements) < MAX_STATEMENTS, "refund_statement_limit")
                        statements[sid] = await related_statement(sid)
                        pending.append(statements[sid])
            cases[cid].append(line)
    _require(observed == expected, "refund_links_incomplete")
    stamps = [statements[sid].stamp for sid in sorted(statements)]
    for cid in sorted(cases):
        stamps.append(await _verify_case(db, owner, cases[cid], shares))
    return count, digest(stamps)
