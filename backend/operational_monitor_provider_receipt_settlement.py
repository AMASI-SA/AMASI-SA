"""Reconcile a saved provider receipt with one original statement and sealed MZ2 journal.

Reproduce imported totals from original lines and corroborate refunds separately.
Never infer an order allocation from a bank amount.
"""
import asyncio
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from io import BytesIO

from openpyxl import load_workbook

from accounting_ledger_v2 import (
    GROUPS_COLLECTION, OPERATION_ID, has_bounded_journal_reversal_v2, read_bounded_verified_journal_v2,
)
from accounting_recognition_native import _exact
from accounting_settlement_import_guard import detect_workbook_currency
from accounting_settlement_service import (
    amounts_from_settlement_file, build_journal_preview, period_from_file,
    settlement_idempotency_key, statement_reference_from_file,
)
from excel_upload_security import validate_xlsx_archive
from operational_balance_store import digest
from operational_monitor_provider_receipt_common import RIYADH, _one, _require, _Review
from operational_monitor_provider_receipt_refunds import refund_evidence
from operational_payment_evidence import _amount, _instant
from operational_provider_statement_intake import MAX_FILE_BYTES, normalize_statement
from settlements_import.registry import detect_provider, parse

MAX_ORDERS = 256


def _money(value):
    return _amount(value, "SAR")


def _signed(value):
    # Apply the same precision and range rules to signed source/metadata fields.
    _require(isinstance(value, (str, int, float, Decimal)) and not isinstance(value, bool))
    number = Decimal(str(value))
    _money(number.copy_abs())
    return number


def _lines(rows, entries, provider, reference, day):
    sales, refunds, provider_orders, order_ids = {}, set(), {}, {}
    refund_totals = {}
    amounts = dict(refund_full=0, refund_partial=0, commission_credit=0, commission_vat_credit=0)
    for row, entry in zip(rows, entries, strict=True):
        number, kind = row["order_number"], row["event_type"]
        _require(not row["blockers"] and row["native_currency"] == "SAR"
                 and number and number == entry["order_number"] and kind == entry["event_type"]
                 and row["event_date"] and date.fromisoformat(row["event_date"]) <= day
                 and entry["settlement_reference"] == reference and entry["provider"] == provider
                 and all(_signed(row[k]) == _signed(entry[e]) for k, e in (
                     ("transferred_amount", "actual_net_amount"),
                     ("fee_net", "actual_payment_fee"), ("fee_vat", "actual_payment_vat"))),
                 "statement_lines_review")
        if provider in ("tabby", "tamara"):
            _require(row["event_date"] == entry.get("event_date", entry["settlement_date"]))
        identity = row["provider_order_id"]
        if identity:
            _require(provider_orders.setdefault(identity, number) == number
                     and order_ids.setdefault(number, identity) == identity)
        full = _money(entry["actual_refund_amount"])
        partial = _money(entry["actual_partial_refund_amount"])
        amount = _money(row["principal_amount"])
        if kind == "sale":
            _require(number not in sales and full == partial == 0 and amount == _money(entry["actual_gross_amount"])
                     and _signed(row["transferred_amount"]) >= 0, "statement_lines_review")
            sales[number] = row["principal_amount"]
            continue
        _require(kind == "refund" and provider in ("tamara", "tabby") and row["id"] not in refunds
                 and (full > 0) != (partial > 0) and amount == full + partial
                 and _signed(row["transferred_amount"]) < 0
                 and (provider != "tamara" or identity and identity == entry["tamara_order_id"]),
                 "statement_refund_line_conflict")
        # The normalized source-row locator is unique within this workbook;
        # it is NOT a refund event identity. The independent normalizer rejects
        # indistinguishable source rows using their economic fingerprints.
        refunds.add(row["id"])
        refund_totals[number] = refund_totals.get(number, Decimal("0")) + amount
        if provider == "tamara":
            # Tamara carries original order gross on each refund row. Tabby
            # carries zero here and is bounded against the native original sale
            # in refund_evidence, not against a fabricated statement gross.
            _require(0 < refund_totals[number] <= _money(entry["actual_gross_amount"]),
                     "statement_refund_line_conflict")
        amounts["refund_full"] += full
        amounts["refund_partial"] += partial
        amounts["commission_credit"] += min(_signed(row["fee_net"]), 0)
        amounts["commission_vat_credit"] += min(_signed(row["fee_vat"]), 0)
    if refunds and provider == "tabby":
        # Compare transfer dates within the same file. The accountant's
        # receipt date can be later than the provider's transfer.
        dates = {entry["settlement_date"] for entry in entries}
        _require(len(dates) == 1 and day <= date.fromisoformat(next(iter(dates))) <= datetime.now(RIYADH).date(),
                 "statement_transfer_conflict")
    return sales, amounts


def _workbook(data):
    """Compare the operational event reader and the native importer, without importing."""
    validate_xlsx_archive(data)
    book = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.active
        _require(len(book.worksheets) == 1 and 0 < sheet.max_row <= MAX_ORDERS + 32
                 and 0 < sheet.max_column <= 60, "statement_format_review")
        # A dimension declaration must not silently omit rows from either reader.
        sheet.reset_dimensions()
        for n, cells in enumerate(sheet.iter_rows(), 1):
            _require(n <= MAX_ORDERS + 32 and len(cells) <= 60
                     and all(c.data_type not in ("f", "e") for c in cells), "statement_format_review")
        provider = detect_provider(book)
        currency, source = detect_workbook_currency(book, provider)
        parsed = parse(provider, book)
    finally:
        book.close()
    normalized = normalize_statement(data)
    rows = normalized["rows"]
    _require(currency == normalized["currency"] == "SAR" and provider == normalized["provider"] == parsed["provider"]
             and 0 < len(rows) == len(parsed["entries"]) <= MAX_ORDERS)
    parsed["header"].update(currency=currency, currency_source=source)
    reference = normalized["statement_reference"]
    _require(reference and reference == statement_reference_from_file(parsed)
             and normalized["statement_date"] and normalized["statement_date"] == period_from_file(parsed)[2])
    day = date.fromisoformat(normalized["statement_date"])
    _require(day <= datetime.now(RIYADH).date(), "statement_future")
    shares, expected = _lines(rows, parsed["entries"], provider, reference, day)
    totals = normalized["totals"]
    amounts = amounts_from_settlement_file(parsed)
    expected.update(gross_sales=_money(totals["capture_principal"]), commission=_signed(totals["fee_net"]),
                    commission_vat=_signed(totals["fee_vat"]), reported_net=_money(totals["transferred_amount"]))
    refunds = _money(totals["refund_principal"])
    # Commissions here are already net of fee credits. The credit fields
    # document journal direction only and must not increase the payout twice.
    _require(all(_signed(value) == expected.get(key, 0) for key, value in amounts.items())
             and refunds == expected["refund_full"] + expected["refund_partial"]
             and expected["gross_sales"] - refunds > 0
             and expected["gross_sales"] - refunds - _signed(totals["fee_total"]) == expected["reported_net"])
    merchant = normalized["merchant_account"]
    if provider == "tabby" and any(r["merchant_account"] != merchant for r in rows):
        merchant = None
    return parsed, totals, shares, amounts, merchant


async def _statement(db, owner, draft, cache):
    fid, hashed = draft["source_file_id"], draft["source_file_hash"]
    _require(isinstance(fid, str) and fid and isinstance(hashed, str) and len(hashed) == 64)
    file = await _one(db.settlement_files, {"user_id": owner, "$or": [{"id": fid}, {"file_hash": hashed}]})
    blob = await _one(db.accounting_source_files, {"user_id": owner, "file_id": fid})
    data = blob["content"]
    _require(blob["user_id"] == file["user_id"] == owner and file["id"] == blob["file_id"] == fid
             and blob["_id"] == sha256((owner + ":" + fid).encode()).hexdigest()
             and isinstance(data, bytes) and 0 < len(data) <= MAX_FILE_BYTES
             and len(data) == blob["size"] == file["file_size"]
             and hashed == blob["sha256"] == file["file_hash"] == sha256(data).hexdigest(),
             "statement_original_invalid")
    if hashed not in cache:
        try:
            cache[hashed] = await asyncio.to_thread(_workbook, data)
        except _Review:
            raise
        except Exception:
            raise _Review("statement_format_review") from None
    parsed, totals, shares, amounts, merchant = cache[hashed]
    provider = draft["provider"]
    count = len(parsed["entries"])
    snapshot = draft["source_snapshot"]
    _require(file["provider"] == parsed["provider"] == provider and file["currency"] == "SAR"
             and file["header"] == parsed["header"] == snapshot["header"]
             and file["totals"] == parsed["totals"] == snapshot["totals"]
             and file["rows"] == count
             and file["matched"] == snapshot["matched"] == len({e["order_number"] for e in parsed["entries"]})
             and file["unmatched"] == snapshot["unmatched"] == draft["source_review_count"] == 0
             and not file["unmatched_orders"] and not snapshot["unmatched_orders"] and not snapshot["unmatched_entries"]
             and snapshot["file_hash"] == hashed and draft["amounts"] == amounts
             and draft["statement_reference"] == statement_reference_from_file(file)
             and period_from_file(file) == (draft["period_from"], draft["period_to"], draft["statement_date"])
             and draft["idempotency_key"] == settlement_idempotency_key(user_id=owner, provider=provider,
                 statement_reference=draft["statement_reference"], source_hash=hashed),
             "statement_source_conflict")
    entries = await db.settlement_entries.find({"user_id": owner, "file_id": fid},
        max_time_ms=1500).limit(count + 1).to_list(count + 1)
    # Imported rows carry generated per-entry IDs; the provider parser does not.
    # Match by *every* source field, not merely (order, event type), because an
    # order may contain several distinct partial refunds in one original file.
    # Indistinguishable matches are unresolved, never arbitrarily paired.
    _require(len(entries) == len({e["id"] for e in entries}) == count, "statement_entry_conflict")
    ordered = []
    used = set()
    for expected in parsed["entries"]:
        candidates = [e for e in entries if e["id"] not in used
                      and e["order_number"] == expected["order_number"]
                      and e["event_type"] == expected["event_type"]
                      and all(e[k] == v for k, v in expected.items())]
        _require(len(candidates) == 1, "statement_entry_conflict")
        row = candidates[0]
        _require(row["user_id"] == owner and row["file_id"] == fid and row["matched"] is True
                 and isinstance(row["id"], str) and row["id"].strip()
                 and not row.get("review_required"), "statement_entry_conflict")
        used.add(row["id"])
        ordered.append(row)
    _require(len(used) == count, "statement_entry_conflict")
    credits = [{k: row.get(k) for k in ("id", "order_number", "event_date", "settlement_date",
                "source_event_type", "actual_payment_fee", "actual_payment_vat", "settlement_reference")}
               for row in ordered if _signed(row["actual_payment_fee"]) < 0 or _signed(row["actual_payment_vat"]) < 0]
    return totals, shares, ordered, credits, merchant, digest([file, ordered])


async def _journal(db, owner, receipt, draft, group, credits):
    gid = receipt["ledger_txn_group_id"]
    _require(isinstance(gid, str) and gid and gid == draft["ledger_txn_group_id"]
             and group and group["_id"] == gid, "receipt_journal_link_invalid")
    journal = await read_bounded_verified_journal_v2(db, user_id=owner, txn_group_id=gid)
    head = journal["group"]
    _require(not head.get("reversal_of_txn_group_id")
             and not await has_bounded_journal_reversal_v2(db, user_id=owner, txn_group_id=gid),
             "receipt_journal_reversed")
    meta = head["metadata"]
    bank = draft["bank_snapshot"]
    _require(bank["id"] == receipt["bank_account_id"] and bank["account_type"] == "bank"
             and head["status"] == "posted" and head["txn_type"] == "provider_settlement_v2"
             and head["posted_by"] == draft["posted_by"] and head["currency"] == "SAR"
             and head["source"] == "mz2_existing_financial_cutover" and meta["source"] == "accounting_settlement_p01"
             and meta["business_event_key"] == head["idempotency_key"] == draft["idempotency_key"]
             and meta["settlement_draft_id"] == draft["id"] and meta["bank_receipt_id"] == receipt["id"]
             and all(meta[k] == draft[k] for k in ("statement_reference", "statement_date", "period_from",
                 "period_to", "source_file_id", "source_file_hash", "provider", "bank_snapshot"))
             and _instant(meta["accounting_at"]) == _instant(head["effective_at"]) == datetime.combine(
                 date.fromisoformat(draft["statement_date"]), time.min, tzinfo=RIYADH),
             "receipt_journal_scope_conflict")
    preview = build_journal_preview(provider=draft["provider"], amounts=draft["amounts"],
                                    bank_account_id=bank["id"], bank_account_name=bank["name"])
    _require(preview["balanced"] and preview == draft["posted_preview"]
             and preview["amounts"]["equation_difference"] == 0
             and meta["refunds_are_statement_evidence_only"] is True
             and sorted(meta["fee_credit_evidence"], key=lambda item: item["id"]) ==
                 sorted(_exact(credits), key=lambda item: item["id"])
             and set(preview["amounts"]) == set(meta["amounts"])
             and all(_signed(meta["amounts"][k]) == _signed(v) for k, v in preview["amounts"].items())
             and len(journal["entries"]) == len(preview["entries"]), "receipt_journal_totals_conflict")
    for leg, expected in zip(journal["entries"], preview["entries"], strict=True):
        _require(all(leg[k] == expected[k] for k in ("entity_type", "entity_id", "sub_account", "side", "entry_type"))
                 and leg["metadata"].get("source_signed_amount") == _exact(expected.get("source_signed_amount"))
                 and leg["metadata"]["role"] == expected["role"]
                 and _money(leg["amount"]) == _money(expected["amount"]) and _money(leg["amount"]) * 100 == leg["amount_minor"],
                 "receipt_journal_leg_conflict")
    return head["content_hash"]


@dataclass(frozen=True)
class _Statement:
    draft_id: str
    merchant: str | None
    entries: list
    shares: dict
    details: dict
    stamp: str


async def _one_statement(db, owner, receipt, cache, source=None):
    """A posted marker, preview, or equal net alone is never evidence of a posted journal."""
    rid, sid, gid = receipt["id"], receipt["settlement_id"], receipt["ledger_txn_group_id"]
    _require(all(v is None or isinstance(v, str) and v.strip() for v in (sid, gid)))
    choices = [{"bank_receipt_id": rid}]
    if sid:
        choices.append({"id": sid})
    if gid:
        choices.append({"ledger_txn_group_id": gid})
    draft = await _one(db.accounting_settlements_v2, {"user_id": owner, "$or": choices}, optional=True)
    links = [{"metadata.bank_receipt_id": rid}]
    if sid:
        links.append({"metadata.settlement_draft_id": sid})
    if gid:
        links.append({"txn_group_id": gid})
    if draft:
        for key in ("source_file_id", "source_file_hash", "idempotency_key"):
            _require(isinstance(draft[key], str) and draft[key].strip())
        links.extend([{"metadata.source_file_id": draft["source_file_id"]},
                      {"metadata.source_file_hash": draft["source_file_hash"]},
                      {"idempotency_key": draft["idempotency_key"]}])
    group = await _one(db[GROUPS_COLLECTION], {"user_id": owner, "operation_id": OPERATION_ID,
                       "$or": links}, optional=True, projection={"_id": 1})
    if receipt["status"] == "waiting_statement":
        _require(not sid and not gid and not draft and not group, "receipt_link_conflict")
        return None
    _require(draft and draft["user_id"] == owner and sid and draft["id"] == sid and draft["bank_receipt_id"] == rid
             and not draft.get("bank_transaction_id") and draft["operation_id"] == OPERATION_ID
             and draft["receipt_workflow_version"] == 2 and draft["source_kind"] == "provider_statement"
             and not draft.get("manual_override_reason") and not draft.get("review_reasons")
             and receipt["linked_at"] == draft["receipt_linked_at"]
             and all(receipt[k] == draft[k] for k in ("provider", "currency", "bank_account_id"))
             and _money(draft["amounts"]["reported_net"]) == _money(receipt["amount"]),
             "receipt_link_conflict")
    totals, shares, entries, credits, merchant, stamp = await _statement(db, owner, draft, cache)
    # Prevent reusing the same file or voucher under a second draft or journal.
    _require(not await db.accounting_settlements_v2.find_one({"user_id": owner, "_id": {"$ne": draft["_id"]},
        "$or": [{k: draft[k]} for k in ("source_file_id", "source_file_hash", "idempotency_key")]},
        {"_id": 1}, max_time_ms=1500), "statement_reused")
    details = {"statement_verified": True, "gross": totals["capture_principal"],
               "fees_including_vat": totals["fee_total"]}
    if _money(totals["refund_principal"]):
        returned = -sum(_signed(draft["amounts"][k]) for k in ("commission_credit", "commission_vat_credit"))
        details.update(refunds_total=totals["refund_principal"],
                       fees_returned_including_vat=format(abs(returned), ".2f"),
                       charged_fees_including_vat=format(_signed(totals["fee_total"]) + returned, ".2f"))
    seal = None
    if receipt["status"] == "linked":
        _require(not gid and not group and not draft["ledger_txn_group_id"]
                 and draft["status"] in ("draft", "ready_for_review", "reviewed"), "receipt_link_conflict")
        details["status"] = "linked"
    else:
        _require(receipt["status"] == draft["status"] == "posted" and draft.get("workflow_state") == "posted")
        # The posted label is not a journal. A missing exact committed group is
        # a specific monitor exception, never permission to create a new entry.
        # An incomplete DB read remains source-unavailable in the caller.
        _require(group is not None, "posted_receipt_journal_evidence_absent")
        seal = await _journal(db, owner, receipt, draft, group, credits)
        details.update(status="posted", journal_verified=True)
    return _Statement(sid, merchant, entries, shares, details, digest([source, stamp, draft, seal]))


async def settlement_evidence(db, owner, receipt, cache, recorded_receipt):
    """Gather proofs across statements without folding other deposits into this one."""
    current = await _one_statement(db, owner, receipt, cache)
    if current is None:
        return {"status": "waiting_statement"}, {}, None

    async def related_statement(sid):
        match = await _one(db.mz2_bank_receipts, {"user_id": owner, "settlement_id": sid}, projection={"id": 1})
        other, source = await recorded_receipt(db, owner, match["id"])
        _require(other["settlement_id"] == sid and other["provider"] == receipt["provider"]
                 and other["status"] == receipt["status"] == "posted", "refund_statement_unposted")
        statement = await _one_statement(db, owner, other, cache, source)
        _require(current.merchant and current.merchant == statement.merchant, "refund_merchant_conflict")
        return statement

    payments, proof = await refund_evidence(db, owner, current, related_statement)
    details = dict(current.details)
    if payments:
        details["verified_refund_payments"] = payments
    # A combined proof of refund execution gives no gross per-order allocation.
    return details, None if payments else current.shares, digest([current.stamp, proof])
