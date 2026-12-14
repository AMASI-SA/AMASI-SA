"""One V2 supplier payment recorded-source proof on DISPOSABLE loopback Mongo.

Synthetic fixture creates its own genuine native accounting V2 sealed journal
and source operation in a random throwaway database. The probe performs only
reads; no production, payment, finance writer or owner DB is contacted.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os

import pytest

from test_supplier_native_invoice_v2 import env as native_env, OWNER
from accounting_atomic import atomic_owner
from accounting_ledger_v2 import (
    post_journal_v2, bounded_order_evidence_indexes_v2,
)
from operational_monitor_one_supplier_payment_gl import (
    FLAG, read_one_native_supplier_payment_gl,
)

URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"
OP = "supplier-payment:" + "a" * 64
AMOUNT = "120.50"
SOURCE = "mz2_supplier_payment_operations"
PROTECTED = (
    SOURCE, "accounting_journal_groups_v2", "accounting_general_ledger_v2",
    "accounting_audit_log_v2", "accounts", "account_transactions",
    "operational_balance_states_v1",
    "operational_accounting_monitor_headers_v1",
    "operational_accounting_monitor_items_v1",
)


@pytest.fixture(autouse=True)
def require_disposable_loopback_mongo():
    assert os.environ.get("MZ2_TEST_MONGO_URI") == URI, "only isolated localhost Mongo permitted"


async def fingerprints(db):
    values = {}
    for name in PROTECTED:
        rows = await db[name].find({}, {"_id": 0}).to_list(200)
        raw = json.dumps(rows, sort_keys=True, default=str,
                         ensure_ascii=False, separators=(",", ":")).encode()
        values[name] = sha256(raw).hexdigest()
    return values


async def setup_payment(db):
    # These fixture writes happen only to the uuid disposable local database.
    await bounded_order_evidence_indexes_v2(db, install=True)
    entries = [
        {"leg_key": "supplier", "entity_type": "supplier",
         "entity_id": "supplier", "sub_account": "payable",
         "entry_type": "supplier_payment", "side": "debit",
         "amount": AMOUNT,
         "metadata": {"payment_operation_id": OP, "supplier_entity_id": "supplier"}},
        {"leg_key": "bank", "entity_type": "bank",
         "entity_id": "bank", "sub_account": "main",
         "entry_type": "supplier_payment", "side": "credit",
         "amount": AMOUNT,
         "metadata": {"payment_operation_id": OP, "supplier_entity_id": "supplier"}},
    ]
    async def post(scoped):
        return await post_journal_v2(
            scoped._db, user_id=OWNER, actor_id=OWNER,
            actor_name=OWNER, idempotency_key=OP,
            txn_type="supplier_payment", source="supplier_payment",
            effective_at="2026-09-29T21:00:00Z", entries=entries,
            metadata={"payment_operation_id": OP, "supplier_entity_id": "supplier",
                      "accounting_at": "2026-09-29T21:00:00+00:00"},
            mongo_session=scoped._session,
        )
    journal = await atomic_owner(db, OWNER, post)
    group = journal["group"]["txn_group_id"]
    await db[SOURCE].insert_one({
        "user_id": OWNER, "id": OP, "supplier_entity_id": "supplier",
        "status": "succeeded", "txn_group_id": group,
        "request": {"amount": AMOUNT, "paid_from_account_id": "bank",
                    "payment_date": "2026-09-30"},
        "result": {"txn_group_id": group, "supplier_entity_id": "supplier",
                   "ledger_backend": "v2",
                   "operation": {"id": OP, "status": "succeeded"}},
    })
    return group


@pytest.mark.asyncio
async def test_real_native_supplier_payment_two_leg_seal_matches_original_source_no_writes(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_payment(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER

    out = await read_one_native_supplier_payment_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, operation_id=OP,
    )
    assert out["status"] == "verified"
    assert out["one_sealed_journal_verified"] is True
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["original_source_full_inventory_verified"] is False
    assert out["committed_gl_full_inventory_verified"] is False
    assert out["bank_statement_or_balance_verified"] is False
    assert out["financial_posting_performed"] is False
    assert out["writes_performed"] is False
    assert len(calls) == 2
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_supplier_payment_tampered_bank_credit_needs_review(
    native_env, monkeypatch,
):
    db, _ = native_env
    group = await setup_payment(db)
    await db.accounting_general_ledger_v2.update_one(
        {"user_id": OWNER, "txn_group_id": group, "leg_key": "bank"},
        {"$set": {"amount_minor": 1}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    out = await read_one_native_supplier_payment_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, operation_id=OP,
    )
    assert out["status"] == "needs_review"
    assert out["one_sealed_journal_verified"] is False
    assert "not_posted" not in repr(out)
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_supplier_payment_other_owner_cannot_see_source(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_payment(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    foreign = "other-synthetic-owner"

    async def authorize():
        return foreign

    out = await read_one_native_supplier_payment_gl(
        db, owner_id=foreign, bound_owner_id=foreign,
        authorize_owner=authorize, operation_id=OP,
    )
    assert out["status"] == "source_unavailable"
    assert out["one_sealed_journal_verified"] is False
    assert OP not in repr(out)
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_supplier_payment_revocation_aborts_without_writes(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_payment(db)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER if len(calls) == 1 else "revoked"

    with pytest.raises(ValueError, match="revoked"):
        await read_one_native_supplier_payment_gl(
            db, owner_id=OWNER, bound_owner_id=OWNER,
            authorize_owner=authorize, operation_id=OP,
        )
    assert len(calls) == 2
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_supplier_payment_switch_off_prevents_any_proof_read(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_payment(db)
    before = await fingerprints(db)
    monkeypatch.delenv(FLAG, raising=False)
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER

    out = await read_one_native_supplier_payment_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, operation_id=OP,
    )
    assert out["enabled"] is False
    assert out["source_reads_performed"] is False
    assert calls == []
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_supplier_payment_wrong_saved_business_date_needs_review(
    native_env, monkeypatch,
):
    db, _ = native_env
    await setup_payment(db)
    await db[SOURCE].update_one(
        {"user_id": OWNER, "id": OP},
        {"$set": {"request.payment_date": "2026-10-01"}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    out = await read_one_native_supplier_payment_gl(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, operation_id=OP,
    )
    assert out["status"] == "needs_review"
    assert out["one_sealed_journal_verified"] is False
    assert out["committed_gl_full_inventory_verified"] is False
    assert out["financial_posting_performed"] is False
    assert await fingerprints(db) == before
