"""Disposable real-Mongo legacy expense group acceptance (no operational writes).

Only the upstream native_env fixture creates temporary local Mongo databases.
All inserts and deliberate ledger tampering are isolated test fixture setup;
the owner-only diagnostic under test performs reads only.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os

import pytest

from test_supplier_native_invoice_v2 import env as native_env
from operational_monitor_one_legacy_expense_gl import (
    FLAG, CASH_FLAG, read_one_legacy_general_expense_gl,
)

URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"
OWNER = "synthetic-expense-owner"
MOVEMENT = "expense-proof-local-001"
GROUP = "legacy-expense-local-group-001"
CATS = (
    "financial_movements", "general_ledger", "account_transactions",
    "accounts", "accounting_audit_log", "operational_monitor_headers",
    "operational_monitor_items",
)


@pytest.fixture(autouse=True)
def require_only_disposable_loopback_mongo():
    assert os.environ.get("MZ2_TEST_MONGO_URI") == URI, "no remote Mongo permitted"


async def fingerprints(db):
    hashes = {}
    for name in CATS:
        rows = await db[name].find({}, {"_id": 0}).to_list(100)
        raw = json.dumps(rows, sort_keys=True, ensure_ascii=False,
                         default=str, separators=(",", ":")).encode()
        hashes[name] = sha256(raw).hexdigest()
    return hashes


async def setup_expense(db):
    source = {
        "user_id": OWNER, "id": MOVEMENT, "movement_type": "general_expense",
        "status": "posted", "ledger_txn_group_id": GROUP,
        "ledger_idempotency_key": "iter245:" + MOVEMENT,
        "total_amount": 125.55, "paid_amount": 25.55,
        "remaining_amount": 100.0, "category_id": "rent-category",
        "supplier_id": "supplier-local", "paid_from_account_id": "bank-local",
        "pay_source": "bank", "custody_employee_id": None,
        "doc_date": "2026-12-14",
    }
    await db.financial_movements.insert_one(source)
    common = {
        "iter": "iter246d", "txn_type": "general_expense",
        "movement_type": "general_expense", "movement_id": MOVEMENT,
        "idempotency_key": "iter245:" + MOVEMENT,
    }
    legs = [
        ("gl-expense", "debit", "expense_category", "rent-category", None, 125.55, "expense", {}),
        ("gl-bank", "credit", "bank", "bank-local", "main", 25.55, "cash",
         {"source": "account_transaction_double_write"}),
        ("gl-supplier", "credit", "supplier", "supplier-local", "payable", 100.0,
         "payable", {}),
    ]
    for ident, side, kind, entity, sub, amount, role, extras in legs:
        await db.general_ledger.insert_one({
            "id": ident, "user_id": OWNER, "txn_group_id": GROUP,
            "status": "posted", "currency": "SAR", "entry_type": "expense_record",
            "reverses_entry_id": None, "reversed_by_entry_id": None,
            "side": side, "entity_type": kind, "entity_id": entity,
            "sub_account": sub, "amount": amount,
            "metadata": {**common, "leg": role, **extras},
        })
    await db.account_transactions.insert_one({
        "id": "cash-original-001", "user_id": OWNER,
        "peer_movement_id": MOVEMENT, "account_id": "bank-local",
        "amount": 25.55, "direction": "out",
        "transaction_type": "general_expense",
        "transaction_date": "2026-12-14",
        "description": "PRIVATE_BANK_TRANSACTION_DESCRIPTION",
    })


@pytest.mark.asyncio
async def test_real_mongo_one_legacy_expense_group_matches_without_mutating_any_collection(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_expense(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER

    result = await read_one_legacy_general_expense_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, movement_id=MOVEMENT,
    )
    assert len(calls) == 2
    assert result["status"] == "verified_partial"
    assert result["one_legacy_group_shape_matched"] is True
    assert result["sealed_journal_verified"] is False
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert await fingerprints(db) == before
    for secret in (MOVEMENT, GROUP, "rent-category", "supplier-local", "bank-local", "125.55"):
        assert secret not in repr(result)


@pytest.mark.asyncio
async def test_real_mongo_tampered_legacy_credit_is_needs_review_not_missing(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_expense(db)
    await db.general_ledger.update_one(
        {"user_id": OWNER, "id": "gl-bank"}, {"$set": {"amount": 24.55}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    result = await read_one_legacy_general_expense_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, movement_id=MOVEMENT,
    )
    assert result["status"] == "needs_review"
    assert result["one_legacy_group_shape_matched"] is False
    assert "not_posted" not in repr(result)
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_mongo_foreign_owner_cannot_read_legacy_expense_group(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_expense(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    foreign = "different-expense-owner"

    async def authorize():
        return foreign

    result = await read_one_legacy_general_expense_gl(
        db, owner_id=foreign, bound_owner_id=foreign,
        authorize_owner=authorize, movement_id=MOVEMENT,
    )
    assert result["status"] == "source_unavailable"
    assert result["one_legacy_group_shape_matched"] is False
    assert result["sealed_journal_verified"] is False
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_mongo_revocation_after_read_aborts_without_mutating(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_expense(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    checks = []

    async def authorize():
        checks.append(True)
        return OWNER if len(checks) == 1 else "revoked"

    with pytest.raises(ValueError, match="revoked"):
        await read_one_legacy_general_expense_gl(
            db, owner_id=OWNER, bound_owner_id=OWNER,
            authorize_owner=authorize, movement_id=MOVEMENT,
        )
    assert len(checks) == 2
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_mongo_expense_GL_and_original_cash_transaction_match_read_only(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_expense(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(CASH_FLAG, "1")

    async def authorize():
        return OWNER

    result = await read_one_legacy_general_expense_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, movement_id=MOVEMENT,
    )
    assert result["status"] == "verified_partial"
    assert result["one_legacy_group_shape_matched"] is True
    assert result["one_bank_cash_mirror_checked"] is True
    assert result["one_bank_cash_mirror_matched"] is True
    assert result["bank_statement_or_balance_verified"] is False
    assert result["sealed_journal_verified"] is False
    assert result["committed_gl_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert await fingerprints(db) == before
    for secret in (
        MOVEMENT, GROUP, "bank-local", "supplier-local",
        "cash-original-001", "25.55", "PRIVATE_BANK_TRANSACTION_DESCRIPTION",
    ):
        assert secret not in repr(result)


@pytest.mark.asyncio
async def test_real_mongo_original_cash_mirror_tamper_is_review_only_no_writes(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_expense(db)
    await db.account_transactions.update_one(
        {"user_id": OWNER, "id": "cash-original-001"},
        {"$set": {"amount": 1.55}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(CASH_FLAG, "1")

    async def authorize():
        return OWNER

    result = await read_one_legacy_general_expense_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, movement_id=MOVEMENT,
    )
    assert result["status"] == "needs_review"
    assert result["reason_code"] == "legacy_expense_cash_mirror_unverified"
    assert result["one_legacy_group_shape_matched"] is True
    assert result["one_bank_cash_mirror_matched"] is False
    assert result["committed_gl_full_inventory_verified"] is False
    assert "not_posted" not in repr(result)
    assert await fingerprints(db) == before
