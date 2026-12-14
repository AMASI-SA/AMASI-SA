"""Synthetic-only review of supplier native purchase INPUT_VAT source metadata.

No original evidence files, accounting journals, VAT filing, Salla/ERP
orders, bank records or production services are contacted by these tests.
"""
import asyncio
from datetime import datetime, timezone
import pytest

from operational_monitor_saved_input_vat import (
    CATEGORY, COLLECTION, CONTRACT, FIELDS, MAX_ROWS,
    collect_saved_purchase_input_vat_review,
    prepared_saved_purchase_input_vat_review,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"


def invoice(**patch):
    row = {
        "user_id": OWNER, "id": "supplier-invoice-vat-1",
        "status": "payable_posted", "currency": "SAR",
        "experiment_mode": False,
        "purchase_tax": {
            "treatment": "INPUT_VAT", "amount_halalas": 1500,
            "entity_id": "tax-input-vat-1", "evidence_file_id": "file-1",
            "evidence_sha256": "a" * 64, "confirmed": True,
        },
        "subtotal_halalas": 10000, "total_halalas": 11500,
        "approved_at": datetime(2026, 12, 14, tzinfo=timezone.utc),
        "mz2_financial_contract": CONTRACT,
        "mz2_txn_group_id": "journal-group-1",
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
        "payment_reference": "PRIVATE_BANK_REFERENCE",
        "source_original_bytes": b"PRIVATE_INVOICE_EVIDENCE",
    }
    row.update(patch)
    return row


def project(rows=None, owner=OWNER):
    return prepared_saved_purchase_input_vat_review(
        [invoice()] if rows is None else rows, owner_id=owner,
    )


def test_valid_native_posted_tax_source_not_certified_gl_ledger():
    out = project()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["findings"] == [] and out["observed_count"] == 0
    assert out["source_reads_performed"] is True
    assert out["financial_posting_performed"] is False


def test_missing_posted_group_marker_needs_review_not_a_new_vat_entry():
    out = project([invoice(mz2_txn_group_id=None)])
    item = out["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "supplier_input_vat_posted_group_link_unverified"
    assert "amount" not in item and "expected_effect" not in item
    assert out["financial_posting_performed"] is False


def test_wrong_invoice_subtotal_plus_vat_is_source_arithmetic_review():
    out = project([invoice(total_halalas=11600)])
    assert out["findings"][0]["reason_code"] == "supplier_input_vat_invoice_arithmetic_conflict"
    assert out["findings"][0]["status"] == "needs_review"


def test_pending_native_tax_invoice_is_work_queue_not_unposted_journal():
    for status in ("pending", "draft"):
        out = project([invoice(status=status, mz2_txn_group_id=None)])
        assert out["findings"][0]["status"] == "awaiting_execution"
        assert out["findings"][0]["reason_code"] == "supplier_input_vat_invoice_not_finalized"


def test_unknown_tax_approval_status_is_unavailable():
    out = project([invoice(status="cancelled")])
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == "supplier_input_vat_approval_state_unknown"


@pytest.mark.parametrize("bad", [
    {"currency": "USD"},
    {"currency": ""},
    {"subtotal_halalas": None},
    {"subtotal_halalas": True},
    {"total_halalas": float("nan")},
    {"purchase_tax": {"treatment": "INPUT_VAT", "amount_halalas": True}},
    {"purchase_tax": {"treatment": "OUTPUT_VAT", "amount_halalas": 1500}},
    {"purchase_tax": {"treatment": "INPUT_VAT", "amount_halalas": 1500,
                      "entity_id": "tax-1", "evidence_file_id": "file-1",
                      "evidence_sha256": "not_sha256", "confirmed": True}},
    {"purchase_tax": {"treatment": "INPUT_VAT", "amount_halalas": 1500,
                      "entity_id": "tax-1", "evidence_file_id": "file-1",
                      "evidence_sha256": "a" * 64, "confirmed": False}},
])
def test_source_tax_identity_money_or_currency_invalid_is_unavailable(bad):
    out = project([invoice(**bad)])
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == "supplier_input_vat_evidence_unverified"


def test_missing_tax_object_is_not_silently_considered_zero():
    with pytest.raises(ValueError):
        project([invoice(purchase_tax=None)])


def test_missing_approved_at_requires_original_source_review():
    out = project([invoice(approved_at=None)])
    assert out["findings"][0]["reason_code"] == "supplier_input_vat_posted_group_link_unverified"


def test_no_source_records_never_certifies_tax_liability_complete():
    out = project(rows=[])
    assert out["observed_count"] == 0
    assert out["count"] is None and out["coverage"] == "partial"


def test_original_supplier_bank_tax_entity_and_amounts_never_leave_report():
    out = project([invoice(mz2_txn_group_id=None)])
    exposed = repr(out)
    for marker in ("PRIVATE_SUPPLIER_NAME", "PRIVATE_BANK_REFERENCE",
                   "PRIVATE_INVOICE_EVIDENCE", "tax-input-vat-1",
                   "1500", "10000", "11500", "journal-group-1"):
        assert marker not in exposed


def test_foreign_invoice_duplicate_and_experimental_rows_fail_closed():
    with pytest.raises(ValueError):
        project([invoice(user_id="foreign")])
    with pytest.raises(ValueError):
        project([invoice(), invoice()])
    with pytest.raises(ValueError):
        project([invoice(experiment_mode=True)])
    with pytest.raises(ValueError):
        project(owner="foreign")


def test_over_limit_source_cannot_be_truncated_and_called_zero():
    with pytest.raises(ValueError, match="scope"):
        project(rows=[invoice(id=f"invoice-{i}") for i in range(MAX_ROWS + 1)])


def test_monitor_publisher_only_sees_partial_unverified_source():
    out = project([invoice(mz2_txn_group_id=None)])
    proof, rows = candidate_proof(
        OWNER, out, observed_at="2026-12-14T13:30:00+00:00",
    )
    assert proof["category"] == CATEGORY
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["owner_id"] == OWNER
    assert "purchase_tax" not in rows[0]


class Cursor:
    def __init__(self, docs):
        self.docs = docs
        self.order = self.bound = None
    def sort(self, order):
        self.order = order
        return self
    def limit(self, bound):
        self.bound = bound
        return self
    async def to_list(self, size):
        assert size == self.bound
        return self.docs[:size]


class Collection:
    def __init__(self, docs):
        self.docs = docs
        self.query = self.fields = self.timeout = self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        self.cursor = Cursor(self.docs)
        return self.cursor


class Database:
    def __init__(self, docs):
        self.collection = Collection(docs)
        self.reads = []
    def __getitem__(self, key):
        assert key == COLLECTION
        self.reads.append(key)
        return self.collection


def test_owner_bound_query_only_reads_source_metadata_and_has_no_writes():
    db = Database([invoice()])
    out = asyncio.run(collect_saved_purchase_input_vat_review(db, OWNER))
    assert out["financial_posting_performed"] is False
    assert db.reads == [COLLECTION]
    assert db.collection.query == {
        "user_id": OWNER, "experiment_mode": False,
        "purchase_tax.treatment": "INPUT_VAT",
    }
    assert db.collection.fields == FIELDS
    assert db.collection.timeout == 1500
    assert db.collection.cursor.order == [("id", 1)]
    assert db.collection.cursor.bound == MAX_ROWS + 1
    for blocked in ("source_original_bytes", "supplier_name",
                    "payment_reference", "lines", "source_file.content"):
        assert blocked not in FIELDS


def test_truncated_source_errors_without_writing_tax_or_posting():
    db = Database([invoice(id=f"inv-{i}") for i in range(MAX_ROWS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_purchase_input_vat_review(db, OWNER))


def test_bad_owner_refused_before_any_source_read():
    db = Database([invoice()])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_purchase_input_vat_review(db, " "))
    assert db.reads == []
