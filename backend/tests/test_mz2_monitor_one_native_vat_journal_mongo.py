"""Real native INPUT_VAT journal proof against DISPOSABLE LOOPBACK Mongo ONLY.

The imported accounting fixture creates a synthetic opening and original
tax invoice/journal in a random temporary database. The probe itself must
make ZERO inserts/updates/deletes and cannot contact production. This is
never an operational migration or financial correction.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import os

import pytest

from test_supplier_native_invoice_v2 import (
    env as native_env, OWNER, identities, mapping, invoice, post,
)
from accounting_source_files import preserve_original
from operational_monitor_one_native_input_vat_journal import (
    FLAG, read_one_native_input_vat_journal,
)

LOCAL_URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"

@pytest.fixture(autouse=True)
def require_exact_disposable_loopback_mongo():
    assert os.environ.get("MZ2_TEST_MONGO_URI") == LOCAL_URI, (
        "Only the named disposable loopback acceptance Mongo is permitted"
    )


PROTECTED = (
    "mezan_supplier_invoices_v2",
    "mezan_supplier_receiving_sessions_v1",
    "accounting_journal_groups_v2",
    "accounting_general_ledger_v2",
    "accounting_audit_log_v2",
    "account_transactions",
    "accounts",
    "accounting_source_files",
)


async def saved_fingerprints(db):
    fingerprints = {}
    for name in PROTECTED:
        docs = await db[name].find({}, {"_id": 0}).to_list(200)
        serialized = json.dumps(
            docs, sort_keys=True, default=str,
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        fingerprints[name] = sha256(serialized).hexdigest()
    return fingerprints


async def local_tax_fixture(db):
    await identities(db)
    await mapping(db)
    data = b"synthetic purchase tax invoice"
    proof = sha256(data).hexdigest()
    await preserve_original(db, OWNER, "tax-evidence", data)
    row = invoice(tax=1500)
    row["purchase_tax"] = {
        "treatment": "INPUT_VAT", "amount_halalas": 1500,
        "entity_id": "input-tax", "evidence_file_id": "tax-evidence",
        "evidence_sha256": proof, "confirmed": True,
    }
    await post(db, row)  # DISPOSABLE Mongo fixture only.
    await db.mezan_supplier_invoices_v2.update_one(
        {"user_id": OWNER, "id": row["id"]},
        {"$set": {"status": "payable_posted"}},
    )
    await db.mezan_supplier_receiving_sessions_v1.insert_one({
        "user_id": OWNER, "id": row["session_id"],
        "supplier_id": row["supplier_id"],
        "status": "closed",
        "supplier_invoice_id": row["id"],
    })
    return row


@pytest.mark.asyncio
async def test_real_loopback_committed_input_vat_matches_one_original_journal(
    native_env, monkeypatch,
):
    db, _ = native_env
    row = await local_tax_fixture(db)
    before = await saved_fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    calls = []
    async def authorize():
        calls.append(True)
        return OWNER

    result = await read_one_native_input_vat_journal(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, invoice_id=row["id"],
    )
    after = await saved_fingerprints(db)
    assert result["status"] == "verified"
    assert result["one_journal_verified"] is True
    assert result["count"] is None
    assert result["coverage"] == "partial"
    assert result["original_source_full_inventory_verified"] is False
    assert result["committed_gl_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert len(calls) == 3
    assert before == after
    for sensitive in (row["id"], "supplier_id", "input-tax",
                      "tax-evidence", row["mz2_txn_group_id"],
                      "1500", "10000", "11500"):
        assert sensitive not in repr(result)


@pytest.mark.asyncio
async def test_real_loopback_tampered_vat_leg_fails_as_review_without_writes(
    native_env, monkeypatch,
):
    db, _ = native_env
    row = await local_tax_fixture(db)
    # Simulate corrupt ledger storage only in THIS THROWAWAY fixture.
    await db.accounting_general_ledger_v2.update_one(
        {"user_id": OWNER, "txn_group_id": row["mz2_txn_group_id"],
         "leg_key": "input-vat"},
        {"$set": {"amount_minor": 1}},
    )
    before = await saved_fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    result = await read_one_native_input_vat_journal(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, invoice_id=row["id"],
    )
    assert result["status"] == "needs_review"
    assert result["one_journal_verified"] is False
    assert "not_posted" not in repr(result)
    assert result["financial_posting_performed"] is False
    assert await saved_fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_loopback_disabled_probe_does_not_read_or_write(
    native_env, monkeypatch,
):
    db, _ = native_env
    await local_tax_fixture(db)
    before = await saved_fingerprints(db)
    monkeypatch.delenv(FLAG, raising=False)
    auth_calls = []
    async def authorize():
        auth_calls.append(True)
        return OWNER
    result = await read_one_native_input_vat_journal(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, invoice_id="invoice",
    )
    assert result["enabled"] is False
    assert result["source_reads_performed"] is False
    assert auth_calls == []
    assert await saved_fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_loopback_revocation_after_native_journal_aborts_without_writes(
    native_env, monkeypatch,
):
    """An owner losing access at the second check cannot receive a verified result."""
    db, _ = native_env
    row = await local_tax_fixture(db)
    before = await saved_fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    auth_checks = []

    async def authorize():
        auth_checks.append(True)
        return OWNER if len(auth_checks) == 1 else "revoked-owner"

    with pytest.raises(ValueError, match="revoked"):
        await read_one_native_input_vat_journal(
            db, owner_id=OWNER, bound_owner_id=OWNER,
            authorize_owner=authorize, invoice_id=row["id"],
        )
    assert len(auth_checks) == 2
    assert await saved_fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_loopback_foreign_owner_cannot_resolve_other_owner_invoice(
    native_env, monkeypatch,
):
    """Exact owner-scoped Mongo projection must not expose another owner's source."""
    db, _ = native_env
    row = await local_tax_fixture(db)
    before = await saved_fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    foreign = "foreign-owner-synthetic"

    async def authorize():
        return foreign

    result = await read_one_native_input_vat_journal(
        db, owner_id=foreign, bound_owner_id=foreign,
        authorize_owner=authorize, invoice_id=row["id"],
    )
    assert result["status"] == "source_unavailable"
    assert result["one_journal_verified"] is False
    assert result["count"] is None
    assert result["original_source_full_inventory_verified"] is False
    assert result["committed_gl_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    # The disposable fixture uses the generic ID "invoice", which also
    # appears in constant public diagnostic labels. Verify that no actual
    # invoice identity field or sealed group/tax entity is disclosed.
    assert "invoice_id" not in result
    assert "supplier_invoice_id" not in result
    assert "mz2_txn_group_id" not in result
    for sensitive in (row["mz2_txn_group_id"], "input-tax"):
        assert sensitive not in repr(result)
    assert await saved_fingerprints(db) == before
