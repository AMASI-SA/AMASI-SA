"""Synthetic, source-scoped general expense monitoring tests.

Tests inspect only saved metadata; they never query real finance, post
journals, retry source movements, or create account transactions.
"""
import asyncio

import pytest

from operational_monitor_saved_general_expenses import (
    CATEGORY, COLLECTION, FIELDS, MAX_ROWS, SOURCE, STATUSES,
    collect_saved_general_expense_candidates,
    prepared_saved_general_expense_candidates,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
EXPENSE_ID = "expense-fixture-001"


def movement(**changes):
    row = {
        "user_id": OWNER, "id": EXPENSE_ID,
        "movement_type": SOURCE, "status": "ledger_failed",
        "ledger_txn_group_id": None,
        "doc_number": "PRIVATE_INVOICE_NO",
        "paid_from_account_id": "PRIVATE_ACCOUNT_ID",
        "total_amount": 420.25,
        "receipt_attachment": b"PRIVATE_RECEIPT_BYTES",
        "notes": "PRIVATE_EMPLOYEE_NOTE",
        "created_at": "2026-12-14T07:00:00+00:00",
    }
    row.update(changes)
    return row


def project(rows=None, owner_id=OWNER):
    return prepared_saved_general_expense_candidates(
        [movement()] if rows is None else rows, owner_id=owner_id
    )


def test_native_writer_reported_failure_does_not_assert_missing_gl():
    result = project()
    assert result["category"] == CATEGORY
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["observed_count"] == 1
    assert result["financial_posting_performed"] is False
    assert result["source_reads_performed"] is True
    item = result["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "general_expense_writer_reported_failure"
    assert item["source_id"] == EXPENSE_ID
    assert "amount" not in item and "expected_effect" not in item
    assert "not_posted" not in str(item)


def test_failed_write_with_group_still_needs_independent_effect_review():
    item = project([movement(ledger_txn_group_id="g-txn-1")])["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "general_expense_writer_reported_failure"


def test_posted_without_journal_reference_is_review_not_reposting():
    item = project([movement(status="posted")])["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "general_expense_posted_marker_without_group"


def test_posted_with_group_not_flagged_but_never_certified_complete():
    out = project([movement(status="posted", ledger_txn_group_id="g-txn-1")])
    assert out["findings"] == []
    assert out["observed_count"] == 0 and out["count"] is None
    assert out["coverage"] == "partial"


def test_no_known_expenses_stays_unknown_not_zero():
    out = project([])
    assert out["findings"] == []
    assert out["count"] is None and out["observed_count"] == 0


def test_private_document_details_and_money_never_enter_results():
    s = repr(project())
    for marker in ("PRIVATE_INVOICE_NO", "PRIVATE_ACCOUNT_ID",
                   "PRIVATE_RECEIPT_BYTES", "PRIVATE_EMPLOYEE_NOTE", "420.25"):
        assert marker not in s


@pytest.mark.parametrize("bad", [
    {"user_id": "another-owner"},
    {"movement_type": "supplier_invoice"},
    {"movement_type": "fixed_asset"},
    {"status": "pending"},
    {"status": "unknown"},
    {"id": ""},
    {"id": "bad\nidentifier"},
    {"ledger_txn_group_id": 1234},
    {"ledger_txn_group_id": "bad\nmarker"},
])
def test_cross_tenant_nonexpense_unknown_status_and_invalid_id_rejected(bad):
    with pytest.raises(ValueError):
        project([movement(**bad)])


def test_repeated_expense_id_is_rejected():
    with pytest.raises(ValueError):
        project([movement(), movement()])


def test_large_saved_source_fails_closed():
    with pytest.raises(ValueError, match="unbounded"):
        project([movement(id=f"expense-{i}") for i in range(MAX_ROWS + 1)])


def test_only_monitor_publisher_receives_partial_unverified_proof():
    val = project()
    proof, rows = candidate_proof(
        OWNER, val, observed_at="2026-12-14T07:15:00+00:00"
    )
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert proof["category"] == CATEGORY
    assert rows[0]["source_id"] == EXPENSE_ID
    assert rows[0]["owner_id"] == OWNER
    assert "total_amount" not in rows[0]


class Cursor:
    def __init__(self, records):
        self.records = list(records)
        self.sort_order = None
        self.limit_size = None
    def sort(self, order):
        self.sort_order = order
        return self
    def limit(self, size):
        self.limit_size = size
        return self
    async def to_list(self, count):
        assert self.limit_size == count
        return self.records[:count]


class Collection:
    def __init__(self, records):
        self.records = records
        self.query = None
        self.projection = None
        self.max_time_ms = None
        self.cursor = None
    def find(self, query, projection, *, max_time_ms):
        self.query = query
        self.projection = projection
        self.max_time_ms = max_time_ms
        self.cursor = Cursor(self.records)
        return self.cursor


class Db:
    def __init__(self, rows):
        self.collection = Collection(rows)
        self.reads = []
    def __getitem__(self, name):
        assert name == COLLECTION
        self.reads.append(name)
        return self.collection


def test_owner_scoped_bounded_query_only_reads_expense_metadata():
    db = Db([movement()])
    out = asyncio.run(collect_saved_general_expense_candidates(db, OWNER))
    assert out["category"] == CATEGORY
    assert out["observed_count"] == 1
    assert db.reads == [COLLECTION]
    assert db.collection.query == {
        "user_id": OWNER, "movement_type": SOURCE,
        "status": {"$in": sorted(STATUSES)},
    }
    assert db.collection.projection == FIELDS
    assert db.collection.max_time_ms == 1500
    assert db.collection.cursor.sort_order == [("created_at", -1), ("id", 1)]
    assert db.collection.cursor.limit_size == MAX_ROWS + 1
    for private in ("notes", "paid_from_account_id", "receipt_attachment",
                    "total_amount", "doc_number", "line_items"):
        assert private not in FIELDS
    assert out["financial_posting_performed"] is False


def test_collector_aborts_unbounded_source_without_fabricating_zero():
    db = Db([movement(id=f"expense-{i}") for i in range(MAX_ROWS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_general_expense_candidates(db, OWNER))


def test_invalid_owner_never_queries_database():
    for owner in ("", " ", None, "x" * 257):
        db = Db([movement()])
        with pytest.raises(ValueError):
            asyncio.run(collect_saved_general_expense_candidates(db, owner))
        assert db.reads == []
