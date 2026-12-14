"""Synthetic-only partial fixed asset source review, no financial writes."""
import asyncio
import pytest

from operational_monitor_saved_fixed_assets import (
    CATEGORY, COLLECTION, FIELDS, MAX_ROWS, SOURCE_TYPE, VALID_STATES,
    collect_saved_fixed_asset_review, prepared_saved_fixed_asset_review,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
ASSET_ID = "asset-purchase-01"


def asset(**extra):
    value = {
        "user_id": OWNER, "id": ASSET_ID, "movement_type": SOURCE_TYPE,
        "status": "ledger_failed", "ledger_txn_group_id": None,
        "created_at": "2026-12-14T12:10:00Z",
        "total_amount": 9000.0,
        "paid_from_account_id": "PRIVATE_BANK",
        "supplier_snapshot": {"name": "PRIVATE_SUPPLIER"},
        "receipt_attachment": b"PRIVATE_ASSET_INVOICE",
        "description": "PRIVATE_ASSET_DESCRIPTION",
    }
    value.update(extra)
    return value


def review(rows=None, *, owner=OWNER):
    return prepared_saved_fixed_asset_review(
        [asset()] if rows is None else rows, owner_id=owner,
    )


def test_reported_asset_writer_failure_needs_review_not_new_gl():
    out = review()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 1
    assert out["financial_posting_performed"] is False
    row = out["findings"][0]
    assert row["status"] == "needs_review"
    assert row["reason_code"] == "fixed_asset_source_reported_journal_failure"
    assert row["source_id"].startswith("fixed-asset:")
    assert "amount" not in row and "expected_effect" not in row


def test_asset_writer_failure_with_group_id_still_needs_effect_review():
    out = review([asset(ledger_txn_group_id="txn-group-001")])
    assert out["findings"][0]["reason_code"] == "fixed_asset_source_reported_journal_failure"


def test_posted_source_without_saved_group_needs_review_not_reposting():
    out = review([asset(status="posted")])
    assert out["findings"][0]["reason_code"] == "fixed_asset_posted_source_without_group"


def test_posted_and_linked_saved_asset_not_certified_as_complete_gl():
    out = review([asset(status="posted", ledger_txn_group_id="txn-group-001")])
    assert out["findings"] == [] and out["observed_count"] == 0
    assert out["count"] is None


def test_empty_saved_source_is_unknown_not_financial_zero():
    out = review(rows=[])
    assert out["observed_count"] == 0
    assert out["count"] is None and out["coverage"] == "partial"


def test_asset_supplier_bank_and_amounts_never_leave_review_result():
    out = repr(review())
    for secret in ("PRIVATE_BANK", "PRIVATE_SUPPLIER",
                   "PRIVATE_ASSET_INVOICE", "PRIVATE_ASSET_DESCRIPTION",
                   "9000.0", ASSET_ID):
        assert secret not in out


@pytest.mark.parametrize("invalid", [
    {"user_id": "other-owner"},
    {"movement_type": "general_expense"},
    {"movement_type": "supplier_invoice"},
    {"status": "pending"},
    {"status": "unknown"},
    {"id": ""},
    {"id": "invalid\nnewline"},
    {"ledger_txn_group_id": 42},
    {"ledger_txn_group_id": "bad\nreference"},
])
def test_mismatched_source_owner_or_corrupt_identity_is_rejected(invalid):
    with pytest.raises(ValueError):
        review([asset(**invalid)])


def test_duplicate_original_asset_id_is_rejected():
    with pytest.raises(ValueError):
        review([asset(), asset()])


def test_source_count_bound_fails_closed():
    with pytest.raises(ValueError, match="bound"):
        review([asset(id=f"asset-{i}") for i in range(MAX_ROWS + 1)])


def test_monitor_publisher_does_not_elevate_source_to_gl_evidence():
    report = review()
    proof, rows = candidate_proof(
        OWNER, report, observed_at="2026-12-14T13:00:00+00:00"
    )
    assert proof["category"] == CATEGORY
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["owner_id"] == OWNER
    assert "total_amount" not in rows[0]
    assert "paid_from_account_id" not in rows[0]


class Cursor:
    def __init__(self, docs):
        self.docs = docs
        self.keys = self.bound = None
    def sort(self, keys):
        self.keys = keys
        return self
    def limit(self, n):
        self.bound = n
        return self
    async def to_list(self, n):
        assert self.bound == n
        return self.docs[:n]


class Collection:
    def __init__(self, docs):
        self.docs = docs
        self.query = self.fields = self.timeout = self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        self.cursor = Cursor(self.docs)
        return self.cursor


class DB:
    def __init__(self, docs):
        self.collection = Collection(docs)
        self.names = []
    def __getitem__(self, name):
        assert name == COLLECTION
        self.names.append(name)
        return self.collection


def test_collector_reads_only_owner_scoped_bounded_fixed_asset_metadata():
    db = DB([asset()])
    out = asyncio.run(collect_saved_fixed_asset_review(db, OWNER))
    assert out["category"] == CATEGORY
    assert out["financial_posting_performed"] is False
    assert db.names == [COLLECTION]
    assert db.collection.query == {
        "user_id": OWNER, "movement_type": SOURCE_TYPE,
        "status": {"$in": sorted(VALID_STATES)},
    }
    assert db.collection.fields == FIELDS
    assert db.collection.timeout == 1500
    assert db.collection.cursor.keys == [("created_at", -1), ("id", 1)]
    assert db.collection.cursor.bound == MAX_ROWS + 1
    for key in ("total_amount", "paid_from_account_id",
                "supplier_snapshot", "receipt_attachment", "line_items"):
        assert key not in FIELDS


def test_truncated_fixed_asset_source_cannot_certify_missing_count():
    db = DB([asset(id=f"asset-{i}") for i in range(MAX_ROWS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_fixed_asset_review(db, OWNER))


def test_invalid_owner_rejected_before_any_database_call():
    db = DB([asset()])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_fixed_asset_review(db, " "))
    assert db.names == []
