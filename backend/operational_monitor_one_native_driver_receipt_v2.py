"""One original approved NATIVE V2 courier receipt -> canonical sealed journal.

Strictly default OFF and unmounted. Reads only original owner-scoped review,
bound receipt metadata, original sealed shipping decision, and one canonically
verified V2 journal/reversal. For native bank receipts, checks the originally
accounting-posted imported bank row. NEVER posts, approves, replays, refreshes,
starts workers or infers bank clearance from receipt images.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re

FLAG = "MEZAN_MONITOR_ONE_NATIVE_DRIVER_RECEIPT_V2_READ_ENABLED"
REVIEWS = "store_delivery_payment_reviews"
RECEIPTS = "store_delivery_receipts"
EVENTS = "mz2_shipping_native_events_v2"
BANK = "mz2_daily_movements"
SOURCE = "mz2_shipping_native_v1"
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
MAX_BYTES = 262144
REVIEW_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "assignment_id": 1,
    "driver_id": 1, "order_id": 1, "order_number": 1,
    "status": 1, "revision": 1, "payment_method": 1,
    "amount": 1, "currency": 1, "receipt_reference": 1,
    "financial_event_id": 1, "financial_txn_group_id": 1,
    "financial_handoff_status": 1, "manual_approval_event_id": 1,
}
RECEIPT_FIELDS = {
    "_id": 0, "user_id": 1, "assignment_id": 1,
    "driver_id": 1, "token": 1, "status": 1, "sha256": 1,
    "review_status": 1, "financial_txn_group_id": 1,
}
BANK_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "status": 1,
    "bank_account_id": 1, "direction": 1, "currency": 1,
    "amount": 1, "accounting_event_id": 1,
    "accounting_txn_group_id": 1, "accounting_action": 1,
}


def enabled():
    return os.environ.get(FLAG) == "1"


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _money(value):
    if type(value) not in (str, int, float, Decimal):
        return None
    try:
        d = Decimal(str(value))
        if d.is_finite() and d > 0 and d == d.quantize(Decimal(".01")):
            return int(d * 100)
    except (InvalidOperation, ValueError, OverflowError, ArithmeticError):
        pass
    return None


def _utc(value):
    if type(value) is not str:
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if d.tzinfo is not None and d.utcoffset() is not None:
            return d.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        pass
    return None


def _digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str,
                     separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("native courier proof source over read bound")
    return sha256(raw).hexdigest()


def _result(owner, rid, status, reason, *, matched=False, method=None):
    opaque = sha256(("native-v2-driver-review\0" + owner + "\0" + rid).encode()).hexdigest()
    return {
        "enabled": True, "category": "driver_receipts",
        "scope": "one_native_driver_approved_receipt_v2",
        "source_id": "native-driver-seal:" + opaque,
        "status": status, "reason_code": reason,
        "coverage": "partial", "count": None,
        "one_native_v2_journal_verified": bool(matched),
        "one_original_review_and_receipt_linked": bool(matched),
        "effect_kind": (("native_bank_receivable_debit" if method == "bank_transfer"
                         else "native_pos_receivable_debit") if matched else None),
        "original_receipt_bytes_verified": False,
        "external_bank_or_pos_settlement_verified": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "source_reads_performed": True,
        "financial_posting_performed": False, "writes_performed": False,
    }


def _proof(owner, review, receipt, event, journal, bank=None, *, _test_trace=None):
    """Pure check after the canonical V2 reader has VERIFIED the journal seal."""
    from accounting_shipping_native_contract import digest

    def reject(code):
        # Test-only categorical mismatch names: no private source values.
        if type(_test_trace) is dict:
            _test_trace["failed_stage"] = code
        return False

    try:
        if not all(type(x) is dict for x in (review, receipt, event, journal)):
            return reject("invalid_shapes")
        group, legs = journal.get("group"), journal.get("entries")
        if type(group) is not dict or type(legs) is not list or len(legs) != 2:
            return reject("journal_shape")
        rid, assignment, driver = (review.get(k) for k in ("id", "assignment_id", "driver_id"))
        event_id, gid = review.get("financial_event_id"), review.get("financial_txn_group_id")
        method = review.get("payment_method")
        value = _money(review.get("amount"))
        revision = review.get("revision", 1)
        if (not all(_id(x) for x in (rid, assignment, driver, event_id, gid))
                or value is None or type(revision) is not int or revision < 1
                or review.get("user_id") != owner
                or review.get("status") != "approved"
                or review.get("financial_handoff_status") != "posted"
                or review.get("manual_approval_event_id") is not None
                or review.get("currency", "SAR") != "SAR"
                or method not in ("bank_transfer", "card_terminal")
                or event_id != digest([owner, "driver-review", rid, revision])
                or not _id(review.get("receipt_reference"))):
            return reject("review_identity")
        if (receipt.get("user_id") != owner
                or receipt.get("assignment_id") != assignment
                or receipt.get("driver_id") != driver
                or receipt.get("token") != review["receipt_reference"]
                or receipt.get("status") != "bound"
                or receipt.get("review_status") != "approved"
                or receipt.get("financial_txn_group_id") != gid
                or type(receipt.get("sha256")) is not str
                or not HEX64.fullmatch(receipt["sha256"])):
            return reject("receipt_link")
        if (event.get("_id") != event_id or event.get("user_id") != owner
                or event.get("kind") != "driver_payment_review"
                or event.get("decision") != "approved"
                or event.get("review_id") != rid
                or event.get("review_revision") != revision
                or event.get("assignment_id") != assignment
                or event.get("party_type") != "store_driver"
                or event.get("party_id") != driver
                or str(event.get("order_id")) != str(review.get("order_id"))
                or str(event.get("order_number")) != str(review.get("order_number"))
                or event.get("payment_method") != method
                or event.get("receipt_reference") != review["receipt_reference"]
                or _money(event.get("amount")) != value
                or event.get("txn_group_id") != gid
                or event.get("review_idempotency_key") != event_id
                or event.get("settlement_origin") != "driver_payment_review"
                or event.get("seal") != digest({k: v for k, v in event.items() if k not in ("_id", "seal")})):
            return reject("signed_event")
        destination = event.get("destination")
        metadata = group.get("metadata")
        if type(destination) is not dict or type(metadata) is not dict:
            return reject("destination_shape")
        dest_type = "bank" if method == "bank_transfer" else "pos_receivable"
        if (destination.get("destination_kind") != dest_type
                or destination.get("status") != "verified"
                or destination.get("currency") != "SAR"
                or destination.get("user_id") != owner
                or _money(destination.get("amount")) != value
                or destination.get("receipt_hash") != receipt.get("sha256")
                or not _id(destination.get("financial_account_id"))
                or not all(_id(destination.get(k)) for k in ("entity_type", "entity_id", "sub_account"))
                or (method == "bank_transfer" and destination.get("entity_type") != "bank")
                or (method == "card_terminal" and destination.get("entity_type")
                    in ("bank", "cash", "store_driver", "courier", "revenue", "expense", "tax"))):
            return reject("destination_account")
        if (group.get("user_id") != owner or group.get("txn_group_id") != gid
                or group.get("idempotency_key") != event_id
                or group.get("txn_type") != "driver_payment_review_settlement"
                or group.get("source") != SOURCE or group.get("status") != "posted"
                or group.get("currency") != "SAR"
                or group.get("reversal_of_txn_group_id")
                or metadata.get("destination") != destination
                or metadata.get("review_id") != rid
                or metadata.get("review_revision") != revision
                or metadata.get("assignment_id") != assignment
                or metadata.get("review_idempotency_key") != event_id
                or metadata.get("decision") != "approved"
                or metadata.get("payment_method") != method
                or metadata.get("party_id") != driver
                or metadata.get("party_type") != "store_driver"
                or metadata.get("receipt_reference") != review["receipt_reference"]
                or _money(metadata.get("amount")) != value
                or _utc(group.get("effective_at")) != _utc(event.get("approval_at"))
                or _utc(event.get("approval_at")) is None):
            return reject("journal_header")
        required = {
            "destination": (destination["entity_type"], destination["entity_id"],
                            destination.get("sub_account"), "debit"),
            "driver": ("store_driver", driver, "cod_receivable", "credit"),
        }
        seen = set()
        for leg in legs:
            if type(leg) is not dict or leg.get("leg_key") not in required:
                return reject("leg_key")
            k = leg["leg_key"]
            if k in seen:
                return reject("leg_duplicate")
            seen.add(k)
            typ, ent, sub, side = required[k]
            if (leg.get("user_id") != owner or leg.get("txn_group_id") != gid
                    or leg.get("status") != "posted"
                    or leg.get("currency") != "SAR"
                    or leg.get("entry_type") != "driver_payment_settlement"
                    or (leg.get("entity_type"), leg.get("entity_id"),
                        leg.get("sub_account"), leg.get("side")) != (typ, ent, sub, side)
                    # Native Mongo persists exact halalas as bson.Int64,
                    # an int subclass. Reject bool/float/str without falsely
                    # rejecting the ledger writer's own verified integer.
                    or not isinstance(leg.get("amount_minor"), int)
                    or type(leg.get("amount_minor")) is bool
                    or leg["amount_minor"] != value):
                return reject("leg_exact_amount_identity")
        if seen != set(required):
            return reject("leg_set")
        if method == "bank_transfer":
            if (type(bank) is not dict
                    or bank.get("user_id") != owner
                    or bank.get("id") != destination.get("bank_movement_id")
                    or bank.get("status") != "accounting_posted"
                    or bank.get("accounting_event_id") != event_id
                    or bank.get("accounting_txn_group_id") != gid
                    or bank.get("accounting_action") != "driver_payment_review"
                    or bank.get("direction") != "in"
                    or bank.get("currency") != "SAR"
                    or bank.get("bank_account_id") != destination["financial_account_id"]
                    or _money(bank.get("amount")) != value):
                return reject("bank_posting_link")
        elif bank is not None:
            return reject("unexpected_bank")
        return True
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError) as exc:
        return reject("source_exception_" + type(exc).__name__)


async def read_one_native_approved_courier_receipt_v2(
    db, *, owner_id, bound_owner_id, authorize_owner, review_id,
):
    """One owner-authorized readback; never invokes the original reviewer."""
    if not enabled():
        return {"enabled": False, "source_reads_performed": False,
                "financial_posting_performed": False, "writes_performed": False}
    if (not _id(owner_id) or owner_id != bound_owner_id
            or not _id(review_id) or not callable(authorize_owner)):
        raise ValueError("native driver receipt owner binding invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("native driver receipt owner authorization denied")

    async def authorized_result(*args, **kwargs):
        # No source-derived result may outlive owner permission, including early exits.
        if await authorize_owner() != owner_id:
            raise ValueError("native driver receipt owner authorization revoked")
        return _result(*args, **kwargs)

    async def one(collection, query, fields=None):
        cursor = db[collection].find(
            query, fields, max_time_ms=1500,
        ).limit(2)
        rows = await cursor.to_list(2)
        if type(rows) is not list or len(rows) > 1:
            raise ValueError("native driver receipt source identity ambiguous")
        return rows[0] if rows else None

    async def source():
        return await one(REVIEWS, {"user_id": owner_id, "id": review_id}, REVIEW_FIELDS)

    original = await source()
    if original is None:
        return await authorized_result(owner_id, review_id, "source_unavailable",
                       "native_driver_receipt_source_unavailable")
    if original.get("user_id") != owner_id or original.get("id") != review_id:
        raise ValueError("native driver receipt owner/source identity conflict")
    if (original.get("status") != "approved"
            or original.get("financial_handoff_status") != "posted"
            or original.get("manual_approval_event_id") is not None):
        return await authorized_result(owner_id, review_id, "needs_review",
                       "native_driver_approved_effect_not_finalized")
    gid, event_id = original.get("financial_txn_group_id"), original.get("financial_event_id")
    if not _id(gid) or not _id(event_id):
        return await authorized_result(owner_id, review_id, "needs_review",
                       "native_driver_saved_journal_link_unverified")

    async def source_proofs(review):
        # The ORIGINAL full event is necessary to recompute its seal.
        # It is never returned to users or placed in monitor projections.
        event = await one(EVENTS, {
            "user_id": owner_id, "_id": event_id, "kind": "driver_payment_review",
        })
        receipt = await one(RECEIPTS, {
            "user_id": owner_id, "driver_id": review.get("driver_id"),
            "assignment_id": review.get("assignment_id"),
            "token": review.get("receipt_reference"), "status": "bound",
        }, RECEIPT_FIELDS)
        bank = None
        if type(event) is dict and review.get("payment_method") == "bank_transfer":
            destination = event.get("destination")
            bank_id = destination.get("bank_movement_id") if type(destination) is dict else None
            if _id(bank_id):
                bank = await one(BANK, {
                    "user_id": owner_id, "id": bank_id,
                }, BANK_FIELDS)
        return event, receipt, bank

    from accounting_ledger_v2 import (
        read_bounded_verified_journal_v2,
        has_bounded_journal_reversal_v2,
    )

    async def source_and_journal():
        event, receipt, bank = await source_proofs(original)
        if any(type(x) is not dict for x in (event, receipt)):
            return event, receipt, bank, None, False
        try:
            journal = await read_bounded_verified_journal_v2(
                db, user_id=owner_id, txn_group_id=gid,
            )
            reversal = await has_bounded_journal_reversal_v2(
                db, user_id=owner_id, txn_group_id=gid,
            )
            return event, receipt, bank, journal, not reversal and _proof(
                owner_id, original, receipt, event, journal, bank,
            )
        except Exception:
            return event, receipt, bank, None, False

    before_review = _digest(original)
    event, receipt, bank, journal, matched = await source_and_journal()
    # Changed source during a bounded observation invalidates the result.
    before_parts = tuple(_digest(x) if type(x) is dict else None
                         for x in (event, receipt, bank, journal))
    if await authorize_owner() != owner_id:
        raise ValueError("native driver receipt owner authorization revoked")
    current = await source()
    event2, receipt2, bank2, journal2, matched2 = await source_and_journal()
    after_parts = tuple(_digest(x) if type(x) is dict else None
                        for x in (event2, receipt2, bank2, journal2))
    if _digest(current) != before_review or after_parts != before_parts:
        raise ValueError("native driver receipt original source or journal changed during read")
    return await authorized_result(
        owner_id, review_id, "verified_partial" if matched and matched2 else "needs_review",
        "native_driver_one_original_sealed_v2_journal_matched" if matched and matched2
        else "native_driver_original_committed_effect_unverified",
        matched=matched and matched2, method=original.get("payment_method"),
    )
