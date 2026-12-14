"""Synthetic source tests: advances are NOT salary arrears or unposted GL."""
import asyncio
import pytest

from operational_monitor_saved_employee_advances import (
    CATEGORY, COLLECTION, MAX_ROWS, FIELDS, SOURCE_KIND,
    prepared_saved_employee_advance_review,
    collect_saved_employee_advance_review,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"


def advance(**changes):
    value = {
        "id": "advance-001", "user_id": OWNER,
        "kind": "salary_advance", "employee_salary_id": "employee-fixture",
        "status": "paid", "advance_status": "open",
        "expected_amount": 1000.00, "paid_amount": 1000.00,
        "consumed_amount": 0.00,
        "due_date": "2026-01-01",  # source issue date, NOT repayment deadline
        "notes": "PRIVATE_EMPLOYEE_NOTES",
        "description": "PRIVATE_EMPLOYEE_NAME",
        "bank_account": "PRIVATE_BANK_ACCOUNT",
    }
    value.update(changes)
    return value


def project(rows=None, owner_id=OWNER):
    return prepared_saved_employee_advance_review(
        [advance()] if rows is None else rows, owner_id=owner_id
    )


def test_normal_open_advance_is_not_overdue_or_unposted_journal():
    out = project()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 0 and out["findings"] == []
    assert out["financial_posting_performed"] is False


def test_normal_partially_consumed_advance_is_not_a_second_payment():
    out = project([advance(consumed_amount=600.00)])
    assert out["findings"] == [] and out["count"] is None


def test_normal_fully_consumed_advance_is_not_an_accounting_gap():
    out = project([advance(advance_status="fully_consumed",
                           consumed_amount=1000.00)])
    assert out["findings"] == [] and out["count"] is None


@pytest.mark.parametrize("case,reason", [
    ({"paid_amount": 2000.00},
     "employee_advance_payment_or_consumption_conflict"),
    ({"paid_amount": 800.00},
     "employee_advance_payment_or_consumption_conflict"),
    ({"consumed_amount": 1200.00},
     "employee_advance_payment_or_consumption_conflict"),
    ({"status": "unpaid"},
     "employee_advance_payment_status_conflict"),
    ({"advance_status": "fully_consumed", "consumed_amount": 100.00},
     "employee_advance_consumption_state_conflict"),
    ({"advance_status": "open", "consumed_amount": 1000.00},
     "employee_advance_consumption_state_conflict"),
])
def test_saved_advance_state_conflict_needs_human_review_never_repayment(case, reason):
    out = project([advance(**case)])
    assert out["observed_count"] == 1
    row = out["findings"][0]
    assert row["reason_code"] == reason
    assert row["status"] == "needs_review"
    assert "amount" not in row and "expected_effect" not in row
    assert out["financial_posting_performed"] is False


def test_unrecognized_advance_state_is_unavailable_not_assumed_paid():
    row = project([advance(advance_status="unknown")])["findings"][0]
    assert row["status"] == "source_unavailable"
    assert row["reason_code"] == "employee_advance_saved_state_unverified"


def test_open_advance_due_date_is_not_treated_as_overdue_salary():
    a = project([advance(due_date="2025-01-01")])
    b = project([advance(due_date="2026-12-31")])
    assert a["findings"] == b["findings"] == []


def test_empty_saved_advance_source_is_partial_unknown_not_certified_zero():
    out = project(rows=[])
    assert out["count"] is None and out["observed_count"] == 0


@pytest.mark.parametrize("invalid", [
    {"user_id": "foreign-owner"},
    {"kind": "salary"},
    {"employee_salary_id": ""},
    {"id": ""},
    {"id": "bad\nidentity"},
    {"expected_amount": 0.0},
    {"expected_amount": "-2.00"},
    {"expected_amount": True},
    {"paid_amount": "Infinity"},
    {"consumed_amount": "NaN"},
    {"consumed_amount": 2.001},
])
def test_invalid_source_identity_or_money_is_rejected_or_reviewed(invalid):
    # An invalid *amount* is a source scan failure; a structurally valid
    # zero advance is a review-worthy source inconsistency.
    if invalid.get("expected_amount") == 0.0 and type(invalid.get("expected_amount")) is float:
        out = project([advance(**invalid)])
        assert out["findings"][0]["status"] == "needs_review"
    else:
        with pytest.raises(ValueError):
            project([advance(**invalid)])


def test_duplicate_advance_id_or_wrong_owner_fail_closed():
    with pytest.raises(ValueError):
        project([advance(), advance()])
    with pytest.raises(ValueError):
        project(owner_id="other")


def test_large_source_aborts_not_truncates_to_false_empty():
    with pytest.raises(ValueError, match="scope"):
        project([advance(id=f"advance-{n}") for n in range(MAX_ROWS + 1)])


def test_employee_bank_notes_and_salary_amounts_never_leak():
    out = repr(project([advance(advance_status="fully_consumed", consumed_amount=200.00)]))
    for private in ("PRIVATE_EMPLOYEE_NAME", "PRIVATE_BANK_ACCOUNT",
                    "PRIVATE_EMPLOYEE_NOTES", "employee-fixture", "1000.0"):
        assert private not in out


def test_monitor_bridge_only_accepts_partial_never_posting():
    out = project([advance(advance_status="fully_consumed", consumed_amount=200.00)])
    proof, rows = candidate_proof(
        OWNER, out, observed_at="2026-12-14T10:00:00+00:00"
    )
    assert proof["category"] == CATEGORY
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["owner_id"] == OWNER


class Cursor:
    def __init__(self, docs):
        self.docs = docs
        self.order = self.limit_rows = None
    def sort(self, spec):
        self.order = spec
        return self
    def limit(self, count):
        self.limit_rows = count
        return self
    async def to_list(self, count):
        assert count == self.limit_rows
        return self.docs[:count]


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
        self.coll = Collection(docs)
        self.calls = []
    def __getitem__(self, name):
        assert name == COLLECTION
        self.calls.append(name)
        return self.coll


def test_collector_is_tenant_bound_bounded_and_cannot_write_bank_or_gl():
    db = Database([advance()])
    out = asyncio.run(collect_saved_employee_advance_review(db, OWNER))
    assert out["category"] == CATEGORY
    assert out["financial_posting_performed"] is False
    assert db.calls == [COLLECTION]
    assert db.coll.query == {"user_id": OWNER, "kind": SOURCE_KIND}
    assert db.coll.fields == FIELDS
    assert db.coll.timeout == 1500
    assert db.coll.cursor.order == [("id", 1)]
    assert db.coll.cursor.limit_rows == MAX_ROWS + 1
    for secret in ("notes", "bank_account", "description",
                   "account_id", "receipt_attachment", "due_date"):
        assert secret not in FIELDS


def test_truncated_advances_are_unavailable_not_false_empty():
    db = Database([advance(id=f"advance-{i}") for i in range(MAX_ROWS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_employee_advance_review(db, OWNER))


def test_invalid_owner_prevents_database_contact():
    db = Database([advance()])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_employee_advance_review(db, " "))
    assert db.calls == []
