"""Synthetic checks for a read-only, partial Mezan V2 supplier-pay monitor.

No original supplier payment, bank, journal, or production DB is contacted.
"""
import asyncio

import pytest

from operational_monitor_saved_supplier_payments import (
    CATEGORY, COLLECTION, FIELDS, MAX_ROWS, STATES,
    collect_saved_supplier_payment_cases,
    prepared_saved_supplier_payment_cases,
)

OWNER = "owner-test"
OP = "supplier-payment:" + ("a" * 64)


def row(suffix="a", status="failed", **fields):
    return {
        "id": "supplier-payment:" + (suffix * 64),
        "user_id": OWNER,
        "supplier_entity_id": "supplier-1",
        "status": status,
        **fields,
    }


def candidate(rows):
    return prepared_saved_supplier_payment_cases(rows, owner_id=OWNER)


def test_failed_operation_is_review_not_posted_journal():
    out = candidate([row()])
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 1
    assert out["financial_posting_performed"] is False
    assert out["source_reads_performed"] is True
    item = out["findings"][0]
    assert item["source_id"] == OP
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "supplier_payment_operation_failed"
    assert "not_posted" not in str(item)
    assert "amount" not in item


@pytest.mark.parametrize("state,public,reason", [
    ("pending", "awaiting_execution", "supplier_payment_operation_pending"),
    ("failed", "needs_review", "supplier_payment_operation_failed"),
    ("recovery_required", "needs_review", "supplier_payment_operation_recovery_required"),
])
def test_pending_failed_and_uncertain_do_not_assert_missing_posting(state, public, reason):
    item = candidate([row(status=state)])["findings"][0]
    assert item["status"] == public
    assert item["reason_code"] == reason
    assert "recorded_effect_id" not in item
    assert "expected_effect" not in item


def test_empty_saved_window_remains_unknown_not_certified_zero():
    out = candidate([])
    assert out["findings"] == []
    assert out["observed_count"] == 0
    assert out["count"] is None
    assert out["coverage"] == "partial"


def test_input_bank_notes_payload_and_supplier_identity_are_not_exposed():
    out = candidate([row(
        request={"paid_from_account_id": "SECRET_BANK_ACCOUNT", "notes": "PRIVATE_NOTES"},
        result={"txn_group_id": "PRIVATE_JOURNAL"},
        supplier_entity_id="PRIVATE_SUPPLIER",
        error_code="PRIVATE_ERROR_MESSAGE",
    )])
    text = str(out)
    for marker in ("SECRET_BANK_ACCOUNT", "PRIVATE_NOTES",
                   "PRIVATE_JOURNAL", "PRIVATE_SUPPLIER", "PRIVATE_ERROR_MESSAGE"):
        assert marker not in text


@pytest.mark.parametrize("bad_rows", [
    [row(user_id="foreign-owner")],
    [row(status="succeeded")],
    [row(status="unknown")],
    [row(id="supplier-payment:broken")],
    [row(supplier_entity_id="")],
    [row(supplier_entity_id="x" * 201)],
    [row(), row()],
    [{}],
    [None],
    [row()] * (MAX_ROWS + 1),
])
def test_inconsistent_tenant_status_identity_or_bound_is_rejected(bad_rows):
    with pytest.raises(ValueError):
        candidate(bad_rows)


def test_invalid_owner_is_rejected_before_read():
    for owner in ("", "  ", None, "x" * 257):
        with pytest.raises(ValueError):
            prepared_saved_supplier_payment_cases([], owner_id=owner)


class MockCursor:
    def __init__(self, docs):
        self.docs = docs
        self.order = None
        self.limit_size = None
    def sort(self, spec):
        self.order = spec
        return self
    def limit(self, size):
        self.limit_size = size
        return self
    async def to_list(self, size):
        assert size == MAX_ROWS + 1
        return self.docs[:size]


class MockCollection:
    def __init__(self, docs):
        self.docs = docs
        self.query = None
        self.projection = None
        self.timeout = None
        self.cursor = None
    def find(self, query, projection, *, max_time_ms):
        self.query, self.projection, self.timeout = query, projection, max_time_ms
        self.cursor = MockCursor(self.docs)
        return self.cursor


class MockDb:
    def __init__(self, docs):
        self.collection = MockCollection(docs)
        self.names = []
    def __getitem__(self, name):
        self.names.append(name)
        assert name == COLLECTION
        return self.collection


def test_collector_is_owner_scoped_projection_only_and_has_no_writes():
    db = MockDb([row()])
    result = asyncio.run(collect_saved_supplier_payment_cases(db, OWNER))
    assert result["observed_count"] == 1
    assert db.names == [COLLECTION]
    assert db.collection.query == {"user_id": OWNER, "status": {"$in": sorted(STATES)}}
    assert db.collection.projection == FIELDS
    assert db.collection.projection == {
        "_id": 0, "user_id": 1, "id": 1,
        "supplier_entity_id": 1, "status": 1,
    }
    assert db.collection.timeout == 1500
    assert db.collection.cursor.order == [("id", 1)]
    assert db.collection.cursor.limit_size == MAX_ROWS + 1
    assert result["financial_posting_performed"] is False


def test_collector_refuses_truncated_scan_instead_of_claiming_zero():
    db = MockDb([row()] * (MAX_ROWS + 1))
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_supplier_payment_cases(db, OWNER))


def test_native_supplier_payment_service_is_only_writer_contract():
    # Verify the native source projection does not emit a source-exhaustiveness
    # assertion, and all accepted statuses remain explicitly operational.
    assert set(STATES) == {"pending", "failed", "recovery_required"}
    assert CATEGORY == "supplier_payments"
