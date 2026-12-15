"""Synthetic-only one-invoice native tax-to-sealed-GL verification drilldown.

Native journal APIs are *mocked* here to assert read-only call contracts.
The canonical native verification implementation is not modified or replaced
in production; full native/Mongo journal acceptance remains independent.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import sys
import types

import pytest

import operational_monitor_one_native_input_vat_journal as probe

OWNER = "owner-fixture"
INVOICE_ID = "supplier-vat-invoice-1"
SESSION_ID = "supplier-receiving-session-1"
GROUP_ID = "mz2j-sealed-group-1"
HASH = "ORIGINAL_INVOICE_DIGEST"
CONTENT_HASH = "sealed-ledger-content-hash"


def tax_invoice(**changes):
    doc = {
        "id": INVOICE_ID, "user_id": OWNER, "session_id": SESSION_ID,
        "supplier_id": "supplier-1", "status": "payable_posted",
        "experiment_mode": False, "approved_at": datetime(
            2026, 12, 14, 12, 0, tzinfo=timezone.utc,
        ),
        "approved_by": "owner-actor",
        "currency": "SAR", "lines": [{"piece_ids": ["piece-1"]}],
        "subtotal_halalas": 10000, "total_halalas": 11500,
        "piece_count": 1, "line_count": 1,
        "purchase_tax": {
            "treatment": "INPUT_VAT", "amount_halalas": 1500,
            "entity_id": "input-vat-entity", "evidence_file_id": "private-file",
            "evidence_sha256": "a" * 64, "confirmed": True,
        },
        "mz2_effective_at": "2026-12-14T00:00:00+00:00",
        "mz2_close_payload_hash": "b" * 64,
        "mz2_debit_mapping_snapshots": [
            {"leg_key": "input-vat", "amount_halalas": 1500},
        ],
        "mz2_financial_contract": probe.CONTRACT,
        "mz2_txn_group_id": GROUP_ID,
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
        "customer_phone": "PRIVATE_CUSTOMER_PHONE",
        "source_file_contents": b"PRIVATE_SOURCE_PDF",
    }
    doc.update(changes)
    return doc


def session(**changes):
    doc = {
        "user_id": OWNER, "id": SESSION_ID, "status": "closed",
        "supplier_id": "supplier-1", "supplier_invoice_id": INVOICE_ID,
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
        "financial_notes": "PRIVATE_BANK_INFORMATION",
    }
    doc.update(changes)
    return doc


def journal(**changes):
    group = {
        "txn_group_id": GROUP_ID,
        "idempotency_key": "supplier-native-invoice:" + INVOICE_ID,
        "txn_type": "supplier_invoice",
        "source": probe.CONTRACT,
        "content_hash": CONTENT_HASH,
        "metadata": {
            "supplier_invoice_id": INVOICE_ID,
            "invoice_contract": probe.CONTRACT,
            "invoice_digest": HASH,
        },
    }
    entry = {
        "txn_group_id": GROUP_ID,
        "leg_key": "input-vat",
        "entity_type": "tax", "entity_id": "input-vat-entity",
        "sub_account": "input_vat", "entry_type": "supplier_invoice",
        "side": "debit", "amount_minor": 1500,
        "account_id": "PRIVATE_SOURCE_BANK_ACCOUNT",
    }
    result = {"group": group, "entries": [entry]}
    result.update(changes)
    return result


class Source:
    def __init__(self, collection, doc):
        self.collection = collection
        self.doc = doc
        self.queries = []
    async def find_one(self, query, fields, *, max_time_ms):
        self.queries.append((deepcopy(query), deepcopy(fields), max_time_ms))
        return deepcopy(self.doc)


class DB:
    def __init__(self, invoice=None, receiving=None):
        self.invoice = Source(probe.INVOICES, tax_invoice()
                              if invoice is None else invoice)
        self.receiving = Source(probe.SESSIONS, session()
                                if receiving is None else receiving)
        self.names = []
    def __getitem__(self, name):
        self.names.append(name)
        if name == probe.INVOICES:
            return self.invoice
        if name == probe.SESSIONS:
            return self.receiving
        raise AssertionError("unreviewed original source was opened")


def native_stubs(monkeypatch, *, entry_journal=None,
                 verification=None, fail=False):
    history = []
    sample = journal() if entry_journal is None else entry_journal
    verdict = {"verified": True, "content_hash": CONTENT_HASH
               } if verification is None else verification

    native = types.ModuleType("supplier_native_invoice_v2")
    async def verify_invoice(db, *, invoice, session, mongo_session):
        history.append(("native_invoice_verify", invoice["id"],
                        session["id"], mongo_session))
        if fail:
            raise ValueError("PRIVATE_NATIVE_LEDGER_FAILURE")
    native.verify_native_invoice = verify_invoice
    native.invoice_digest = lambda invoice: HASH
    monkeypatch.setitem(sys.modules, "supplier_native_invoice_v2", native)

    core = types.ModuleType("accounting_ledger_v2")
    async def get_journal(db, *, user_id, txn_group_id):
        history.append(("get_committed_journal", user_id, txn_group_id))
        return deepcopy(sample)
    async def verify_journal(db, *, user_id, txn_group_id):
        history.append(("verify_committed_journal", user_id, txn_group_id))
        return deepcopy(verdict)
    core.get_journal_v2 = get_journal
    core.verify_journal_v2 = verify_journal
    monkeypatch.setitem(sys.modules, "accounting_ledger_v2", core)
    return history


async def invoke(db, *, owner=OWNER, bound=OWNER,
                 invoice_id=INVOICE_ID, values=None):
    if values is None:
        values = [OWNER, OWNER, OWNER]
    responses = iter(values)
    calls = []
    async def authorize():
        calls.append("authorize")
        return next(responses)
    result = await probe.read_one_native_input_vat_journal(
        db, owner_id=owner, bound_owner_id=bound,
        authorize_owner=authorize, invoice_id=invoice_id,
    )
    return result, calls


def test_default_off_has_zero_source_queries(monkeypatch):
    monkeypatch.delenv(probe.FLAG, raising=False)
    db = DB()
    result, calls = asyncio.run(invoke(db))
    assert result == {
        "enabled": False, "source_reads_performed": False,
        "financial_posting_performed": False, "writes_performed": False,
    }
    assert db.names == [] and calls == []


def test_one_owner_native_invoice_and_tax_leg_verified_read_only(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    ledger = native_stubs(monkeypatch)
    db = DB()
    result, auth = asyncio.run(invoke(db))
    assert result["enabled"] is True
    assert result["status"] == "verified"
    assert result["one_journal_verified"] is True
    assert result["reason_code"] == "native_vat_one_journal_tax_leg_matched"
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["original_source_full_inventory_verified"] is False
    assert result["committed_gl_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert auth == ["authorize", "authorize", "authorize"]
    assert ledger == [
        ("native_invoice_verify", INVOICE_ID, SESSION_ID, None),
        ("get_committed_journal", OWNER, GROUP_ID),
        ("verify_committed_journal", OWNER, GROUP_ID),
    ]
    assert db.names == [probe.INVOICES, probe.SESSIONS,
                        probe.INVOICES, probe.SESSIONS]
    assert db.invoice.queries == [
        ({"user_id": OWNER, "id": INVOICE_ID},
         probe.SOURCE_FIELDS, 1500),
    ] * 2
    assert db.receiving.queries == [
        ({"user_id": OWNER, "id": SESSION_ID},
         probe.SESSION_FIELDS, 1500),
    ] * 2


@pytest.mark.parametrize("change", [
    {"group": {"txn_group_id": "other-group"}},
    {"entries": []},
    {"entries": [{
        "leg_key": "input-vat", "txn_group_id": GROUP_ID,
        "entity_type": "tax", "entity_id": "different-tax",
        "sub_account": "input_vat", "side": "debit",
        "entry_type": "supplier_invoice", "amount_minor": 1500,
    }]},
    {"entries": [{
        "leg_key": "input-vat", "txn_group_id": GROUP_ID,
        "entity_type": "tax", "entity_id": "input-vat-entity",
        "sub_account": "input_vat", "side": "credit",
        "entry_type": "supplier_invoice", "amount_minor": 1500,
    }]},
    {"entries": [{
        "leg_key": "input-vat", "txn_group_id": GROUP_ID,
        "entity_type": "tax", "entity_id": "input-vat-entity",
        "sub_account": "input_vat", "side": "debit",
        "entry_type": "supplier_invoice", "amount_minor": 1400,
    }]},
])
def test_corrupted_or_missing_tax_journal_leg_is_review_not_missing_claim(monkeypatch, change):
    monkeypatch.setenv(probe.FLAG, "1")
    bad = journal(**change)
    native_stubs(monkeypatch, entry_journal=bad)
    out, _ = asyncio.run(invoke(DB()))
    assert out["status"] == "needs_review"
    assert out["one_journal_verified"] is False
    assert out["reason_code"] == "native_vat_committed_effect_unverified"
    assert out["count"] is None
    assert "not_posted" not in repr(out)


def test_native_integrity_or_reversal_failure_is_review_only(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    native_stubs(monkeypatch, fail=True)
    out, _ = asyncio.run(invoke(DB()))
    assert out["status"] == "needs_review"
    assert out["one_journal_verified"] is False
    assert "PRIVATE_NATIVE_LEDGER_FAILURE" not in repr(out)


def test_unverified_journal_core_does_not_claim_match(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    native_stubs(monkeypatch, verification={
        "verified": False, "content_hash": CONTENT_HASH,
        "errors": ["PRIVATE_JOURNAL_HASH_FAILURE"],
    })
    out, _ = asyncio.run(invoke(DB()))
    assert out["status"] == "needs_review"
    assert "PRIVATE_JOURNAL_HASH_FAILURE" not in repr(out)


def test_missing_saved_group_does_not_trigger_native_financial_reader(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    journal_calls = native_stubs(monkeypatch)
    out, _ = asyncio.run(invoke(DB(invoice=tax_invoice(
        mz2_txn_group_id=None,
    ))))
    assert out["status"] == "needs_review"
    assert out["reason_code"] == "native_vat_group_link_unverified"
    assert journal_calls == []


def test_pending_source_invoice_does_not_run_native_verifier(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    journal_calls = native_stubs(monkeypatch)
    out, _ = asyncio.run(invoke(DB(invoice=tax_invoice(
        status="pending",
    ))))
    assert out["status"] == "awaiting_approval"
    assert journal_calls == []


def test_missing_invoice_source_is_unavailable_not_zero(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    ledger_calls = native_stubs(monkeypatch)
    db = DB()
    db.invoice.doc = None
    out, _ = asyncio.run(invoke(db))
    assert out["status"] == "source_unavailable"
    assert out["count"] is None
    assert ledger_calls == []
    assert db.names == [probe.INVOICES]


def test_missing_saved_session_returns_unknown_not_payment_claim(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    native_stubs(monkeypatch)
    db = DB()
    db.receiving.doc = None
    out, _ = asyncio.run(invoke(db))
    assert out["status"] == "source_unavailable"
    assert out["reason_code"] == "native_vat_receiving_session_unavailable"


@pytest.mark.parametrize("bad_owner,bad_bound,bad_invoice", [
    ("owner-fixture", "foreign", INVOICE_ID),
    ("", "owner-fixture", INVOICE_ID),
    ("owner-fixture", "owner-fixture", ""),
    ("owner-fixture", "owner-fixture", "unsafe\ninvoice"),
])
def test_foreign_owner_or_unbound_invoice_rejected_before_db(
    monkeypatch, bad_owner, bad_bound, bad_invoice,
):
    monkeypatch.setenv(probe.FLAG, "1")
    db = DB()
    with pytest.raises(ValueError):
        asyncio.run(invoke(
            db, owner=bad_owner, bound=bad_bound, invoice_id=bad_invoice,
        ))
    assert db.names == []


def test_authorization_revocation_aborts_even_if_journal_was_valid(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    native_stubs(monkeypatch)
    with pytest.raises(ValueError, match="revoked"):
        asyncio.run(invoke(DB(), values=[OWNER, "revoked"]))


def test_source_changes_during_native_journal_check_aborts(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    native_stubs(monkeypatch)
    db = DB()
    original = db.invoice.find_one
    count = []
    async def changing_invoice(*args, **kwargs):
        count.append(True)
        doc = await original(*args, **kwargs)
        if len(count) == 2:
            doc["total_halalas"] = 99999
        return doc
    db.invoice.find_one = changing_invoice
    with pytest.raises(ValueError, match="source changed"):
        asyncio.run(invoke(db))


def test_original_invoice_customer_bank_and_tax_values_never_return(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    native_stubs(monkeypatch, entry_journal=journal(
        entries=[{
            "leg_key": "input-vat", "txn_group_id": GROUP_ID,
            "entity_type": "tax", "entity_id": "another-tax",
            "sub_account": "input_vat", "entry_type": "supplier_invoice",
            "side": "debit", "amount_minor": 1500,
        }],
    ))
    result, _ = asyncio.run(invoke(DB()))
    response = repr(result)
    for secret in (
        "PRIVATE_SUPPLIER_NAME", "PRIVATE_CUSTOMER_PHONE", "PRIVATE_SOURCE_PDF",
        "input-vat-entity", "private-file", "supplier-1", "1500",
        "PRIVATE_BANK_INFORMATION", GROUP_ID, INVOICE_ID,
    ):
        assert secret not in response


def test_oversized_original_invoice_is_rejected_before_ledger(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    source = tax_invoice(source_file_contents="S" * (probe.MAX_SOURCE_BYTES + 1))
    with pytest.raises(ValueError, match="over bound"):
        asyncio.run(invoke(DB(invoice=source)))
