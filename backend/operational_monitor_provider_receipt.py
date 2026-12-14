"""Disabled, owner-bound readback of one accountant-recorded provider inflow.

A receipt is selected by its own ID. Never match by amount, require a bank
upload, infer per-order shares, create another receipt or post a journal.
"""
import os
import re
from datetime import date, datetime, timezone

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from accounting_ledger_v2 import AccountingLedgerV2Error
from accounting_receipt_service import bank_reference, digest as receipt_digest
from accounting_settlement_routes import _verified_binding_bank_id
from operational_balance_store import digest
from operational_bank_catalog import bank_identities
from operational_financial_position_state import read_financial_position_state, require_current_snapshot
from operational_monitor_paid_effect_overlaps import MAX_SAVED_ROWS
from operational_monitor_paid_page_allocations import bank_reference as normalized_reference
from operational_monitor_provider_receipt_common import RIYADH, _authorized, _one, _require, _Review
from operational_monitor_provider_receipt_settlement import settlement_evidence
from operational_movement_reversal import MANUAL_SOURCES
from operational_payment_evidence import _amount, _instant

FLAG = "MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED"
PROVIDERS = ("tamara", "tabby", "salla", "emkan")
UNKNOWN = {"receipt_recorded": None, "journal_verified": None, "statement_verified": None,
           "order_allocation_verified": None, "bank_statement_verified": None}


def _id(value):
    return isinstance(value, str) and 0 < len(value) <= 200 and value.strip() == value


class _VerifiedNativeReceiptOverlap(_Review):
    """A separately found voucher conflicts with an independently verified original."""

    def __init__(self, *, provider, amount):
        super().__init__("receipt_duplicate")
        self.provider = provider
        self.amount = amount


def _ref_pattern(value):
    """Only a reference's normalized whitespace/case may vary in this read."""
    canonical = normalized_reference(value)
    _require(bool(canonical) and len(canonical) <= 200, "receipt_reference_unverified")
    return r"^\s*" + re.escape(canonical).replace(r"\ ", r"\s+") + r"\s*$"


async def _account(db, owner, bank):
    _require(_id(bank))
    matches = await bank_identities(db, owner, selected_ids={bank})
    _require(len(matches) == 1 and matches[0]["id"] == bank and matches[0]["currency"] == "SAR",
             "receipt_bank_unverified")
    return matches[0]


async def _on_account(db, owner, ident):
    state = await read_financial_position_state(db, owner)
    movements = state["movements"]
    _require(state["owner_id"] == owner and state["status"] == "active"
             and isinstance(movements, list) and len(movements) <= MAX_SAVED_ROWS)
    matches = [m for m in movements if m["id"] == ident]
    _require(len(matches) == 1, "receipt_identity_unverified")
    row = matches[0]
    party, bank = row["party_id"], row["bank_id"]
    stamp = _instant(row["occurred_at"])
    amount = _amount(row["amount"], "SAR")
    _require(row["party_type"] == "provider" and party in PROVIDERS and row["bank_kind"] == "bank"
             and row.get("owner_id", owner) == owner and row["currency"] == "SAR"
             and row["direction"] == "incoming" and row["kind"] == "collection"
             and row["source"] in MANUAL_SOURCES and row["actor_id"] not in ("operational_order_worker", "operational_worker")
             and not any(k.startswith("automatic_") and v for k, v in row.items())
             and row.get("settlement_scope") == "account" and row["allocations"] == []
             and _id(row["actor_id"]) and _id(row["request_id"])
             and row["id"] == digest(["movement", row["actor_id"], row["request_id"]])
             and _instant(state["started_at"]) <= stamp <= datetime.now(timezone.utc)
             and amount > 0 and _amount(row["actual_fee_amount"], "SAR") == 0
             and not any(row.get(k) for k in ("order_number", "order_id", "reverse_of", "reversed",
                                              "voided", "cancelled", "reversed_at", "cancelled_at"))
             and row.get("status") in (None, "posted", "confirmed", "completed"), "account_receipt_review")
    day = stamp.astimezone(RIYADH).date()
    if row.get("business_date") is not None:
        _require(_instant(state["started_at"]).astimezone(RIYADH).date()
                 <= date.fromisoformat(row["business_date"]) <= day)
    ref = normalized_reference(row.get("reference") or "")
    for other in movements:
        if other["id"] == ident:
            continue
        _require(other.get("reverse_of") != ident, "account_receipt_reversed")
        _require(not (ref and other.get("bank_id") == bank
                      and normalized_reference(other.get("reference") or "") == ref)
                 and not (row.get("receipt_hash") and other.get("receipt_hash") == row["receipt_hash"]),
                 "account_receipt_duplicate")
    # Two independent accounting views may carry the same bank credit.
    # Never conclude that money was posted twice: preserve both sources and
    # request accountant review instead of treating either as absent or new.
    # The owner and bank scope keeps the optional read bounded by account.
    overlap = None
    if ref:
        ref_pattern = _ref_pattern(ref)
        overlap = await db.mz2_bank_receipts.find_one(
            {"user_id": owner, "bank_account_id": bank,
             "bank_reference": {"$regex": ref_pattern, "$options": "i"}},
            {"_id": 1}, max_time_ms=1500)
    account = await _account(db, owner, bank)
    await require_current_snapshot(db, owner, state)
    result = {"status": "recorded_on_account", "receipt_recorded": True, "provider": party, "currency": "SAR",
              "amount": format(amount, ".2f")}
    if overlap is not None:
        result.update(status="needs_review", reason_code="account_receipt_native_overlap")
    return result, digest([state["revision"], account, row,
                           str(overlap["_id"]) if overlap is not None else None])


async def _daily_evidence(db, owner, receipt):
    # The native receipt writer calls the source bank_statement_import even
    # for a manual movement confirmed by the accountant. Read the movement.
    mid = receipt["source_daily_movement_id"]
    _require(_id(mid))
    row = await _one(db.mz2_daily_movements, {"user_id": owner,
                     "$or": [{"id": mid}, {"receipt_id": receipt["id"]}]})
    ref, bank = row["reference"], row["bank_account_id"]
    message = row["description"] or "Bank statement movement"
    if ref:
        message += " | reference: " + ref
    _require(row["user_id"] == owner and row["id"] == mid and row["receipt_id"] == receipt["id"]
             and row["status"] == "provider_receipt_created" and row["direction"] == "in"
             and row["confirmed_provider"] == receipt["provider"] and row["currency"] == "SAR"
             and row.get("explicit_provider") in (None, receipt["provider"])
             and row.get("suggested_provider") in (None, receipt["provider"])
             and row["movement_date"] == receipt["received_on"] and ref == receipt["bank_reference"]
             and bank == receipt["bank_account_id"] and row["amount"] == receipt["amount"]
             and message == receipt["bank_message"] and not row.get("operational_event_id")
             and not row.get("accounting_event_id"), "receipt_origin_conflict")
    if row["source"] == "bank_statement_import":
        _require(ref and row["_id"] == digest([owner, bank, "reference", ref])
                 and row["file_id"] and row["file_id"] == receipt["source_file_id"]
                 and row["file_hash"] == receipt["source_file_hash"] and row["row_no"] == receipt["source_row_no"])
        return digest(row)
    _require(row["source"] in ("manual_accountant", "manual_reconciled_bank_statement")
             and _id(row["request_id"]) and row.get("classification_reason")
             and row["_id"] == digest([owner, bank, "reference", ref] if ref
                                      else [owner, "manual_movement", row["request_id"]]))
    request = await _one(db.mz2_manual_movement_requests,
        {"user_id": owner, "_id": digest([owner, "manual_movement_request", row["request_id"]])})
    _require(request["movement_id"] == mid and request["created_by"] == row["created_by"]
             and request["facts"] == {**{k: row[k] for k in ("bank_account_id", "amount", "movement_date",
                 "direction", "sender_name", "reference")}, "notes": row["manual_notes"]})
    return digest([row, request])


async def _recorded_receipt(db, owner, ident, *, expected_receipt=None):
    _require(_id(ident))
    receipt = await _one(db.mz2_bank_receipts, {"user_id": owner, "id": ident}, optional=True)
    _require(receipt is not None, "receipt_identity_unverified")
    _require(expected_receipt is None or expected_receipt == receipt)
    party, bank = receipt["provider"], receipt["bank_account_id"]
    message, ref = receipt["bank_message"], receipt["bank_reference"]
    _require(receipt["id"] == ident and receipt["user_id"] == owner and party in PROVIDERS and _id(bank)
             and receipt["currency"] == "SAR" and isinstance(message, str) and message.strip()
             and ref == bank_reference(message) and _id(receipt["created_by"])
             and isinstance(receipt["amount"], str) and _amount(receipt["amount"], "SAR") > 0
             and format(_amount(receipt["amount"], "SAR"), ".2f") == receipt["amount"]
             and date.fromisoformat(receipt["received_on"]) <= datetime.now(RIYADH).date())
    identity = receipt_digest([owner, bank, "reference", ref] if ref else
                              [owner, bank, "message", " ".join(message.split())])
    facts = {k: receipt[k] for k in ("provider", "amount", "bank_message", "received_on", "bank_account_id")}
    _require(receipt["_id"] == identity and receipt["fingerprint"] == receipt_digest(facts),
             "receipt_identity_unverified")
    # Retries may leave multiple request IDs for the same receipt. The
    # request fingerprint must still agree with the immutable inflow.
    request = {"user_id": owner, "receipt_id": ident}
    _require(await db.mz2_bank_receipt_requests.find_one(
        {**request, "fingerprint": receipt["fingerprint"]}, {"_id": 1}, max_time_ms=1500)
        and not await db.mz2_bank_receipt_requests.find_one(
            {**request, "fingerprint": {"$ne": receipt["fingerprint"]}}, {"_id": 1}, max_time_ms=1500),
        "receipt_request_conflict")
    choices = [{"fingerprint": receipt["fingerprint"]}]
    if ref:
        choices.append({"bank_account_id": bank, "bank_reference": ref})
    if receipt.get("source_daily_movement_id"):
        _require(_id(receipt["source_daily_movement_id"]))
        choices.append({"source_daily_movement_id": receipt["source_daily_movement_id"]})
    if receipt.get("ledger_txn_group_id"):
        _require(_id(receipt["ledger_txn_group_id"]))
        choices.append({"ledger_txn_group_id": receipt["ledger_txn_group_id"]})
    if receipt.get("settlement_id"):
        _require(_id(receipt["settlement_id"]))
        choices.append({"settlement_id": receipt["settlement_id"]})
    duplicate = await db.mz2_bank_receipts.find_one(
        {"user_id": owner, "_id": {"$ne": identity}, "$or": choices},
        {"_id": 1}, max_time_ms=1500)
    # A second native receipt may spell the same bank reference with differing
    # spaces or case. That is a review case even if its amount is different.
    if ref and duplicate is None:
        duplicate = await db.mz2_bank_receipts.find_one(
            {"user_id": owner, "bank_account_id": bank, "_id": {"$ne": identity},
             "bank_reference": {"$regex": _ref_pattern(ref), "$options": "i"}},
            {"_id": 1}, max_time_ms=1500)
    account = await _account(db, owner, bank)
    binding = await _one(db.accounting_provider_bank_bindings_v2, {"user_id": owner, "provider": party})
    _require(binding["bank_account_id"] == bank and await _verified_binding_bank_id(db, owner, party) == bank,
             "receipt_bank_unverified")
    if receipt["source"] == "manual_bank_message":
        _require(not receipt.get("source_daily_movement_id"))
        origin = None
    else:
        _require(receipt["source"] == "bank_statement_import")
        origin = await _daily_evidence(db, owner, receipt)
    if duplicate is not None:
        # The original has been verified as a recorded receipt, but competing
        # evidence must prevent a positive journal/settlement match.
        raise _VerifiedNativeReceiptOverlap(provider=party, amount=receipt["amount"])
    return receipt, digest([receipt, account, binding, origin])


async def checked_native_receipt(db, owner, ident, cache, *, expected_receipt=None, expected_shares=None):
    receipt, source = await _recorded_receipt(db, owner, ident, expected_receipt=expected_receipt)
    base = {"receipt_recorded": True, "provider": receipt["provider"], "amount": receipt["amount"], "currency": "SAR"}
    try:
        result, shares, stamp = await settlement_evidence(db, owner, receipt, cache, _recorded_receipt)
        if expected_shares is not None and result["status"] != "waiting_statement":
            _require(shares == expected_shares, "receipt_allocation_conflict")
    except _Review as exc:
        result, stamp = {"status": "needs_review", "reason_code": str(exc)}, None
    except (AccountingLedgerV2Error, ValueError, KeyError, TypeError, AttributeError, ArithmeticError, OverflowError):
        result, stamp = {"status": "needs_review", "reason_code": "settlement_unverified"}, None
    return {**base, **result}, digest([source, stamp])


async def read_one_provider_receipt(db, *, owner_id, bound_owner_id, authorize_owner,
                                    receipt_id=None, movement_id=None):
    """Read exactly one source. Unknowns cannot become missing-money findings."""
    base = {**UNKNOWN, "enabled": False, "financial_posting_performed": False, "count": None, "coverage": "partial"}
    if os.environ.get(FLAG) != "1":
        return base
    if (not _id(owner_id) or bound_owner_id != owner_id or not callable(authorize_owner)
            or (receipt_id is None) == (movement_id is None)
            or not _id(receipt_id if receipt_id is not None else movement_id)):
        raise ValueError("invalid receipt monitor scope")
    base["enabled"] = True
    cache = {}

    async def read():
        if os.environ.get(FLAG) != "1" or await authorize_owner() != owner_id:
            raise PermissionError
        await _authorized(db, owner_id, journal=receipt_id is not None)
        if movement_id is not None:
            return await _on_account(db, owner_id, movement_id)
        return await checked_native_receipt(db, owner_id, receipt_id, cache)

    try:
        result, token = await read()
        if (result, token) != await read():
            raise _Review("receipt_changed_during_read")
        await _authorized(db, owner_id, journal=receipt_id is not None)
        return {**base, **result}
    except _VerifiedNativeReceiptOverlap as exc:
        return {**base, "status": "needs_review", "receipt_recorded": True,
                "provider": exc.provider, "amount": exc.amount, "currency": "SAR",
                "reason_code": str(exc)}
    except _Review as exc:
        return {**base, "status": "needs_review", "reason_code": str(exc)}
    except (HTTPException, PermissionError, PyMongoError):
        return {**base, "status": "source_unavailable", "reason_code": "receipt_read_unavailable"}
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, OverflowError):
        return {**base, "status": "needs_review", "reason_code": "receipt_unverified"}
