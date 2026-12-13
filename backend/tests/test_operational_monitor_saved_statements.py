"""Source-native provider statement reviews are partial monitoring, not fee postings."""
import asyncio
import hashlib
import sys
import types

import pytest

from operational_monitor_saved_statements import (
    COLLECTION, MAX_STATEMENTS, FIELDS, _digest,
    prepared_saved_statement_reviews, collect_saved_statement_review_candidates,
)

SID = hashlib.sha256(b"provider-statement").hexdigest()
COUNTS = {"matched": 1, "missing": 1, "different": 0, "blocked": 0, "confirmed": 0}


def stored():
    return {"_id": "owner", "owner_id": "owner", "status": "active",
            "started_at": "2026-12-01T00:00:00+03:00",
            "provider_statement_reconciliation": {
                "statement_summaries": {SID: {"counts": dict(COUNTS)}}}}


def statement(**patch):
    meta = {
        "id": SID, "provider": "tamara", "row_count": 2,
        "uploaded_at": "2026-12-13T01:00:00Z",
        "filename": "DO-NOT-LEAK-CUSTOMER-123.xlsx",
    }
    doc = {
        "_id": SID, "id": SID, "owner_id": "owner",
        "metadata": meta, "metadata_hash": _digest(meta),
        "uploaded_at": meta["uploaded_at"],
        "statement": {"raw_rows": ["SECRET-BANK-DATA"]},
    }
    doc.update(patch)
    return doc


def scan(rows=None, state=None):
    return prepared_saved_statement_reviews(
        stored() if state is None else state,
        [statement()] if rows is None else rows, owner_id="owner")


def test_statement_with_missing_accounting_match_is_a_review_not_cash_posting():
    data = scan()
    assert data["category"] == "settlements"
    assert data["coverage"] == "partial" and data["count"] is None
    assert data["findings"][0]["status"] == "needs_review"
    assert data["findings"][0]["reason_code"] == "provider_statement_unresolved_rows"
    assert "amount" not in data["findings"][0]
    assert "DO-NOT-LEAK" not in repr(data)
    assert "SECRET-BANK-DATA" not in repr(data)
    assert data["financial_posting_performed"] is False


def test_statement_not_reviewed_is_not_missing_journal():
    state = stored()
    state["provider_statement_reconciliation"]["statement_summaries"] = {}
    data = scan(state=state)
    assert data["findings"][0]["reason_code"] == "provider_statement_not_reviewed"


def test_fully_reviewed_statement_disappears_without_certifying_platform_total():
    state = stored()
    state["provider_statement_reconciliation"]["statement_summaries"][SID]["counts"] = {
        "matched": 2, "missing": 0, "different": 0,
        "blocked": 0, "confirmed": 0}
    data = scan(state=state)
    assert data["observed_count"] == 0
    assert data["count"] is None and data["coverage"] == "partial"


def test_conflicting_metadata_or_mismatched_owner_rejected():
    with pytest.raises(ValueError, match="identity"):
        scan(rows=[statement(metadata_hash="bad")])
    with pytest.raises(ValueError, match="tenant"):
        scan(rows=[statement(owner_id="another")])
    with pytest.raises(ValueError, match="identity"):
        scan(rows=[statement(), statement()])


def test_inconsistent_statement_summary_is_unknown_not_zero():
    state = stored()
    state["provider_statement_reconciliation"]["statement_summaries"][SID]["counts"] = {
        "matched": 1, "missing": 0, "different": 0,
        "blocked": 0, "confirmed": 0}
    data = scan(state=state)
    assert data["findings"][0]["status"] == "source_unavailable"
    assert data["count"] is None


def test_saved_statement_listing_over_capacity_never_claims_complete():
    with pytest.raises(ValueError, match="bounded"):
        scan(rows=[statement() for i in range(MAX_STATEMENTS + 1)])


class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def sort(self, *args):
        return self
    def limit(self, limit):
        self.rows = self.rows[:limit]
        return self
    async def to_list(self, count):
        return self.rows[:count]

class Collection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
    def find(self, query, fields):
        self.calls.append((query, fields))
        return Cursor([row for row in self.rows if row["owner_id"] == query["owner_id"]])
    def __getattr__(self, name):
        if name.startswith(("update", "replace", "delete", "insert")):
            raise AssertionError("monitor may not modify financial data")
        raise AttributeError(name)


def test_saved_statement_worker_queries_owner_projection_only(monkeypatch):
    async def read_view(db, query, projection):
        assert query == {"_id": "owner", "owner_id": "owner"}
        assert "provider_statement_reconciliation.statement_summaries" in projection
        return stored()
    monkeypatch.setitem(sys.modules, "operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    db = {COLLECTION: Collection([statement()])}
    result = asyncio.run(collect_saved_statement_review_candidates(db, "owner"))
    assert result["observed_count"] == 1
    assert result["financial_posting_performed"] is False
    assert db[COLLECTION].calls[0][0]["owner_id"] == "owner"
    assert "statement" not in FIELDS
    assert "original_file_id" not in FIELDS


def test_source_counter_can_omit_zero_status_keys_without_false_error():
    value = stored()
    value["provider_statement_reconciliation"]["statement_summaries"][SID]["counts"] = {
        "matched": 1, "blocked": 1}
    result = scan(state=value)
    assert result["observed_count"] == 1
    assert result["findings"][0]["status"] == "needs_review"
    assert "currency" not in result["findings"][0]
