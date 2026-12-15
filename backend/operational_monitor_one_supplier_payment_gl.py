"""Default-off, one succeeded native V2 supplier payment -> sealed journal readback.

The original supplier_payment_service exclusively owns payment/journal writes.
This independent, unscheduled and unmounted diagnostic verifies ONE recorded
payment operation against the canonical bounded V2 journal reader plus reversal
search. This is not a full supplier/payment inventory or proof of bank clearing.
No source mutation, retry, payment, financial writer, scheduler, or API route.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from hashlib import sha256
import json
import os
import re

FLAG = "MEZAN_MONITOR_ONE_SUPPLIER_PAYMENT_GL_READ_ENABLED"
OPERATIONS = "mz2_supplier_payment_operations"
OP_PATTERN = re.compile(r"supplier-payment:[0-9a-f]{64}\Z")
MAX_SOURCE_BYTES = 262144
MAX_LEGS = 2
SOURCE_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "supplier_entity_id": 1,
    "status": 1, "txn_group_id": 1,
    "request.amount": 1, "request.paid_from_account_id": 1,
    "request.payment_date": 1,
    "result.txn_group_id": 1, "result.ledger_backend": 1,
    "result.supplier_entity_id": 1,
    "result.operation.id": 1, "result.operation.status": 1,
}


def enabled():
    return os.environ.get(FLAG, "") == "1"


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _cents(value):
    if type(value) not in (int, float, str, Decimal):
        raise ValueError("supplier payment amount not exact money")
    try:
        amount = Decimal(str(value))
        cents = amount * 100
        if amount.is_finite() and 0 < cents <= 2**63 - 1 and cents == cents.to_integral_value():
            return int(cents)
    except (ValueError, InvalidOperation, ArithmeticError, OverflowError):
        pass
    raise ValueError("supplier payment amount not exact cents")


def _expected_utc_payment_instant(value):
    """Exact original supplier-payment writer rule: Riyadh midnight -> UTC.

    Supplier-payment requests use a business date, not a UTC date. The
    canonical V2 header stores fixed-width UTC; never compare date strings
    directly or reinterpret naive datetimes in the server's own timezone.
    """
    if type(value) is not str or len(value) != 10:
        return None
    try:
        business_date = date.fromisoformat(value)
        if business_date.isoformat() != value:
            return None
        instant = datetime.combine(
            business_date, time.min, ZoneInfo("Asia/Riyadh"),
        ).astimezone(timezone.utc)
        return instant.isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def _utc_text(value):
    """Normalize the writer's offset-aware original metadata timestamp."""
    if type(value) is not str:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc).isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def _hash(value):
    if type(value) is not dict:
        raise ValueError("supplier payment original source unavailable")
    raw = json.dumps(value, sort_keys=True, default=str,
                     ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError("supplier payment source over read bound")
    return sha256(raw).hexdigest()


def _result(owner, operation, status, reason, *, matched=False):
    digest = sha256(("one-native-supplier-payment-v2\0" + owner + "\0" + operation).encode()).hexdigest()
    return {
        "enabled": True, "category": "supplier_payments",
        "scope": "one_native_supplier_payment_v2",
        "source_id": "supplier-payment-proof:" + digest,
        "status": status, "reason_code": reason,
        "coverage": "partial", "count": None,
        "source_reads_performed": True, "writes_performed": False,
        "financial_posting_performed": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "one_sealed_journal_verified": bool(matched),
        "bank_statement_or_balance_verified": False,
    }


def _matches(operation, journal):
    """Only a canonical-V2-verified, source-linked and exact two-leg payment."""
    try:
        if (type(operation) is not dict or type(journal) is not dict
                or type(journal.get("group")) is not dict
                or type(journal.get("entries")) is not list
                or len(journal["entries"]) != MAX_LEGS):
            return False
        group = journal["group"]
        req, result = operation.get("request"), operation.get("result")
        if type(req) is not dict or type(result) is not dict:
            return False
        opid = operation.get("id")
        supplier = operation.get("supplier_entity_id")
        bank = req.get("paid_from_account_id")
        gid = operation.get("txn_group_id")
        amount = _cents(req.get("amount"))
        expected_effective_at = _expected_utc_payment_instant(
            req.get("payment_date")
        )
        original_metadata = group.get("metadata")
        if (expected_effective_at is None
                or type(original_metadata) is not dict
                or group.get("effective_at") != expected_effective_at
                or _utc_text(original_metadata.get("accounting_at"))
                    != expected_effective_at):
            return False
        if (not _id(opid) or not _id(supplier) or not _id(bank) or not _id(gid)
                or operation.get("status") != "succeeded"
                or group.get("user_id") != operation.get("user_id")
                or group.get("txn_group_id") != gid
                or group.get("idempotency_key") != opid
                or group.get("txn_type") != "supplier_payment"
                or group.get("source") != "supplier_payment"
                or group.get("status") != "posted"
                or group.get("currency") != "SAR"
                or group.get("reversal_of_txn_group_id")
                or type(group.get("metadata")) is not dict
                or group["metadata"].get("payment_operation_id") != opid
                or group["metadata"].get("supplier_entity_id") != supplier
                or result.get("txn_group_id") != gid
                or result.get("supplier_entity_id") != supplier
                or result.get("ledger_backend") != "v2"
                or type(result.get("operation")) is not dict
                or result["operation"].get("id") != opid
                or result["operation"].get("status") != "succeeded"):
            return False
        expected = {
            "supplier": ("supplier", supplier, "payable", "debit"),
            "bank": ("bank", bank, "main", "credit"),
        }
        seen = set()
        for leg in journal["entries"]:
            if type(leg) is not dict or leg.get("leg_key") not in expected:
                return False
            k = leg["leg_key"]
            if k in seen:
                return False
            seen.add(k)
            typ, ent, sub, side = expected[k]
            meta = leg.get("metadata")
            if (leg.get("user_id") != operation.get("user_id")
                    or leg.get("txn_group_id") != gid
                    or (leg.get("entity_type"), leg.get("entity_id"),
                        leg.get("sub_account"), leg.get("side")) != (typ, ent, sub, side)
                    or leg.get("entry_type") != "supplier_payment"
                    or leg.get("currency") != "SAR"
                    or leg.get("status") != "posted"
                    or type(leg.get("amount_minor")) is bool
                    or not isinstance(leg.get("amount_minor"), int)
                    or leg.get("amount_minor") != amount
                    or type(meta) is not dict
                    or meta.get("payment_operation_id") != opid
                    or meta.get("supplier_entity_id") != supplier):
                return False
        return seen == set(expected)
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        return False


async def read_one_native_supplier_payment_gl(
    db, *, owner_id, bound_owner_id, authorize_owner, operation_id,
):
    """One owner-authenticated read; no payment, correction or source scanning."""
    if not enabled():
        return {"enabled": False, "source_reads_performed": False,
                "financial_posting_performed": False, "writes_performed": False}
    if (not _id(owner_id) or owner_id != bound_owner_id
            or type(operation_id) is not str or not OP_PATTERN.fullmatch(operation_id)
            or not callable(authorize_owner)):
        raise ValueError("one supplier payment owner/operation binding invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("one supplier payment owner authorization denied")

    async def authorized_result(*args, **kwargs):
        # No source-derived result may outlive owner permission, including early exits.
        if await authorize_owner() != owner_id:
            raise ValueError("one supplier payment owner authorization revoked")
        return _result(*args, **kwargs)

    async def read_operation():
        return await db[OPERATIONS].find_one(
            {"user_id": owner_id, "id": operation_id},
            SOURCE_FIELDS, max_time_ms=1500,
        )

    saved = await read_operation()
    if saved is None:
        return await authorized_result(owner_id, operation_id, "source_unavailable", "supplier_payment_source_unavailable")
    if saved.get("user_id") != owner_id or saved.get("id") != operation_id:
        raise ValueError("supplier payment source owner mismatch")
    before = _hash(saved)
    if saved.get("status") != "succeeded":
        return await authorized_result(owner_id, operation_id, "needs_review", "supplier_payment_source_not_finalized")
    gid = saved.get("txn_group_id")
    if not _id(gid):
        return await authorized_result(owner_id, operation_id, "needs_review", "supplier_payment_group_link_unverified")

    from accounting_ledger_v2 import (
        read_bounded_verified_journal_v2,
        has_bounded_journal_reversal_v2,
    )

    async def read_proof():
        try:
            one = await read_bounded_verified_journal_v2(
                db, user_id=owner_id, txn_group_id=gid,
            )
            reversed_out = await has_bounded_journal_reversal_v2(
                db, user_id=owner_id, txn_group_id=gid,
            )
            if reversed_out or not _matches(saved, one):
                return False, None
            # only store a local digest; never publish original journal bytes
            return True, sha256(json.dumps(one, sort_keys=True, default=str,
                ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        except Exception:
            # A missed/failed journal read is NOT proof of absent posting.
            return False, None

    matched, original_digest = await read_proof()
    if await authorize_owner() != owner_id:
        raise ValueError("one supplier payment owner authorization revoked")
    after = await read_operation()
    if _hash(after) != before:
        raise ValueError("supplier payment source changed during proof")
    if matched:
        matched_second, digest_after = await read_proof()
        if not matched_second or digest_after != original_digest:
            raise ValueError("supplier payment journal changed during proof")
    return await authorized_result(owner_id, operation_id,
                   "verified" if matched else "needs_review",
                   "supplier_payment_one_sealed_journal_matched" if matched
                   else "supplier_payment_committed_effect_unverified",
                   matched=matched)
