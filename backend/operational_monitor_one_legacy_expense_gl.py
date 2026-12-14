"""Isolated, default-OFF, one-general-expense to legacy GL shape diagnostic.

This is deliberately NOT the sealed accounting_ledger_v2 journal verifier:
financial_movements_routes posts general expenses to the legacy general_ledger.
A balanced, source-linked legacy group can be checked, but cannot certify a
cryptographically sealed journal, complete GL inventory or missing postings.
No route, worker, scheduler or financial writer invokes this module.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os

FLAG = "MEZAN_MONITOR_ONE_LEGACY_EXPENSE_GL_READ_ENABLED"
SOURCE = "financial_movements"
GL = "general_ledger"
MAX_LEGS = 10
MAX_BYTES = 262144
SOURCE_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "movement_type": 1, "status": 1,
    "total_amount": 1, "paid_amount": 1, "remaining_amount": 1,
    "category_id": 1, "supplier_id": 1, "paid_from_account_id": 1,
    "custody_employee_id": 1, "pay_source": 1,
    "ledger_txn_group_id": 1, "ledger_idempotency_key": 1,
}
LEG_FIELDS = {
    "_id": 0, "id": 1, "user_id": 1, "txn_group_id": 1,
    "entry_type": 1, "entity_type": 1, "entity_id": 1,
    "side": 1, "amount": 1, "sub_account": 1, "currency": 1,
    "status": 1, "reverses_entry_id": 1, "reversed_by_entry_id": 1,
    "metadata.iter": 1, "metadata.txn_type": 1,
    "metadata.movement_id": 1, "metadata.movement_type": 1,
    "metadata.idempotency_key": 1, "metadata.leg": 1,
    "metadata.source": 1, "metadata.pay_source": 1,
}


def enabled():
    return os.environ.get(FLAG) == "1"


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _cents(value):
    if type(value) not in (int, float, str, Decimal):
        raise ValueError("invalid money type")
    try:
        amount = Decimal(str(value))
        cents = amount * 100
        if amount.is_finite() and 0 <= cents <= 2**63 - 1 and cents == cents.to_integral_value():
            return int(cents)
    except (InvalidOperation, ValueError, OverflowError, ArithmeticError):
        pass
    raise ValueError("invalid exact cents")


def _fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      default=str, separators=(",", ":"), allow_nan=False).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("expense monitor read bound exceeded")
    return sha256(data).hexdigest()


def _report(owner, movement, status, reason, *, matched=False):
    digest = sha256(("legacy-expense-gl-v1\0" + owner + "\0" + movement).encode()).hexdigest()
    return {
        "enabled": True, "scope": "one_legacy_general_expense_group",
        "category": "expenses", "coverage": "partial", "count": None,
        "status": status, "reason_code": reason,
        "source_id": "legacy-expense-effect:" + digest,
        "source_reads_performed": True, "writes_performed": False,
        "financial_posting_performed": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "sealed_journal_verified": False,
        "one_legacy_group_shape_matched": bool(matched),
    }


def _matches(source, rows):
    """Strict legacy Iter-246d debit/credit group cross-check, no seal claim."""
    try:
        if type(source) is not dict or type(rows) is not list or not 2 <= len(rows) <= MAX_LEGS:
            return False
        movement = source["id"]
        group = source["ledger_txn_group_id"]
        idem = "iter245:" + movement
        if (source.get("movement_type") != "general_expense"
                or source.get("status") != "posted"
                or source.get("ledger_idempotency_key") != idem
                or not _id(group) or not _id(source.get("category_id"))):
            return False
        total, paid, remaining = (
            _cents(source.get("total_amount")), _cents(source.get("paid_amount")),
            _cents(source.get("remaining_amount")),
        )
        if total <= 0 or total != paid + remaining:
            return False
        expectations = {
            "expense": ("debit", "expense_category", source["category_id"], None, total),
        }
        if paid:
            if source.get("pay_source") == "custody":
                if not _id(source.get("custody_employee_id")):
                    return False
                expectations["custody"] = (
                    "credit", "employee", source["custody_employee_id"], "custody", paid,
                )
            elif source.get("pay_source") == "bank":
                if not _id(source.get("paid_from_account_id")):
                    return False
                expectations["cash"] = (
                    "credit", "bank", source["paid_from_account_id"], "main", paid,
                )
            else:
                return False
        if remaining:
            supplier = source.get("supplier_id")
            if supplier:
                if not _id(supplier):
                    return False
                expectations["payable"] = ("credit", "supplier", supplier, "payable", remaining)
            else:
                expectations["payable"] = (
                    "credit", "other_payable", "uncategorised_payable", None, remaining,
                )
        if len(expectations) != len(rows):
            return False
        ids, observed, debit, credit = set(), set(), 0, 0
        for row in rows:
            if type(row) is not dict or not _id(row.get("id")) or row["id"] in ids:
                return False
            ids.add(row["id"])
            meta = row.get("metadata")
            if (row.get("user_id") != source["user_id"]
                    or row.get("txn_group_id") != group
                    or row.get("status") != "posted"
                    or row.get("currency") != "SAR"
                    or row.get("entry_type") != "expense_record"
                    or row.get("reversed_by_entry_id")
                    or row.get("reverses_entry_id")
                    or type(meta) is not dict
                    or meta.get("iter") != "iter246d"
                    or meta.get("movement_id") != movement
                    or meta.get("movement_type") != "general_expense"
                    or meta.get("txn_type") != "general_expense"
                    or meta.get("idempotency_key") != idem):
                return False
            role = meta.get("leg")
            if role not in expectations or role in observed:
                return False
            observed.add(role)
            side, entity_type, entity_id, sub, amount = expectations[role]
            if (row.get("side"), row.get("entity_type"), row.get("entity_id"),
                    row.get("sub_account"), _cents(row.get("amount"))) != (
                    side, entity_type, entity_id, sub, amount
            ):
                return False
            if role == "cash" and meta.get("source") != "account_transaction_double_write":
                return False
            if role == "custody" and meta.get("pay_source") != "custody":
                return False
            if side == "debit":
                debit += amount
            else:
                credit += amount
        return observed == set(expectations) and debit == credit == total
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


async def read_one_legacy_general_expense_gl(
    db, *, owner_id, bound_owner_id, authorize_owner, movement_id,
):
    """One explicitly invoked owner-bound read; never a worker or writer."""
    if not enabled():
        return {"enabled": False, "source_reads_performed": False,
                "writes_performed": False, "financial_posting_performed": False}
    if (not _id(owner_id) or bound_owner_id != owner_id
            or not _id(movement_id) or not callable(authorize_owner)):
        raise ValueError("expense proof owner binding invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("expense proof owner authorization denied")

    async def read_source():
        return await db[SOURCE].find_one(
            {"user_id": owner_id, "id": movement_id, "movement_type": "general_expense"},
            SOURCE_FIELDS, max_time_ms=1500,
        )

    source = await read_source()
    if source is None:
        return _report(owner_id, movement_id, "source_unavailable", "expense_source_unavailable")
    if (source.get("user_id") != owner_id or source.get("id") != movement_id
            or source.get("movement_type") != "general_expense"):
        raise ValueError("expense proof source identity mismatch")
    before_source = _fingerprint(source)
    if source.get("status") != "posted":
        return _report(owner_id, movement_id, "needs_review", "expense_source_not_confirmed_posted")
    group = source.get("ledger_txn_group_id")
    if not _id(group):
        return _report(owner_id, movement_id, "needs_review", "expense_group_reference_unverified")

    async def read_gl():
        cursor = db[GL].find(
            {"user_id": owner_id, "txn_group_id": group},
            LEG_FIELDS, max_time_ms=1500,
        ).limit(MAX_LEGS + 1)
        rows = await cursor.to_list(MAX_LEGS + 1)
        if not isinstance(rows, list) or len(rows) > MAX_LEGS:
            raise ValueError("expense proof GL group outside bounded range")
        return rows

    rows = await read_gl()
    # Do not infer absence of a posting from an empty/unbalanced snapshot.
    matched = _matches(source, rows)
    if await authorize_owner() != owner_id:
        raise ValueError("expense proof authorization revoked")
    after_source = await read_source()
    after_rows = await read_gl()
    def normalized(records):
        return sorted(records, key=lambda item: str(item.get("id", "")))
    if (_fingerprint(after_source) != before_source
            or _fingerprint(normalized(rows)) != _fingerprint(normalized(after_rows))):
        raise ValueError("expense proof source or GL changed during read")
    return _report(
        owner_id, movement_id,
        "verified_partial" if matched else "needs_review",
        "legacy_expense_group_shape_matched" if matched else "legacy_expense_group_unverified",
        matched=matched,
    )
