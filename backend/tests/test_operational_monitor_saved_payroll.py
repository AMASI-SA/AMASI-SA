"""Synthetic salary liability review; never pays, accrues or posts payroll."""
import asyncio
from copy import deepcopy
import pytest

from operational_monitor_saved_payroll import (
    CATEGORY, SOURCE, FIELDS, STATES, MAX_ROWS,
    prepared_saved_payroll_review, collect_saved_payroll_review,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
DATE = "2026-12-14"
START = "2026-10-31T21:30:01+00:00"  # November 1 in Riyadh.
OPERATIONAL_STATE = "operational_balance_states_v1"


def snapshot(**changes):
    return {"_id": OWNER, "owner_id": OWNER, "status": "active",
            "started_at": START, **changes}


def salary(**changes):
    row = {
        "id": "salary-liab-0001", "user_id": OWNER, "kind": "salary",
        "employee_salary_id": "emp-001",
        "expected_amount": 3000.00, "paid_amount": 0.00,
        "advance_deducted": 0.00, "due_date": "2026-11-30",
        "status": "unpaid",
        "description": "PRIVATE_EMPLOYEE_NAME",
        "bank_account": "PRIVATE_BANK_ACCOUNT",
        "notes": "PRIVATE_SALARY_NOTE",
        "original_receipt": b"PRIVATE_RECEIPT_BYTES",
    }
    row.update(changes)
    return row


def review(rows=None, owner=OWNER, as_of=DATE):
    return prepared_saved_payroll_review(
        [salary()] if rows is None else rows,
        owner_id=owner, as_of_date=as_of, started_at=START,
    )


def test_overdue_salary_is_work_queue_not_missing_journal():
    out = review()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 1
    assert out["financial_posting_performed"] is False
    row = out["findings"][0]
    assert row["status"] == "awaiting_execution"
    assert row["reason_code"] == "salary_liability_overdue_unpaid"
    assert row["source_id"].startswith("salary-liability:")
    assert "amount" not in row and "expected_effect" not in row


def test_current_month_not_due_is_not_wrongly_alerted():
    out = review(rows=[salary(due_date=DATE)])
    assert out["findings"] == [] and out["count"] is None


def test_overdue_partial_salary_is_pending_not_posting_failure():
    out = review(rows=[salary(paid_amount=1000.00, status="partial")])
    assert out["findings"][0]["reason_code"] == "salary_liability_overdue_unpaid"
    assert out["findings"][0]["status"] == "awaiting_execution"


def test_fully_paid_salary_no_alert_but_never_certifies_gl():
    out = review(rows=[salary(status="paid", paid_amount=3000.00)])
    assert out["findings"] == []
    assert out["count"] is None and out["coverage"] == "partial"


def test_advance_deduction_can_be_entire_salary_without_bank_payment():
    out = review(rows=[salary(status="paid", paid_amount=3000.00,
                              advance_deducted=3000.00)])
    assert out["findings"] == [] and out["count"] is None


def test_invalid_salary_state_with_amounts_is_review_not_auto_rewrite():
    out = review(rows=[salary(status="paid", paid_amount=100.00)])
    assert out["findings"][0]["reason_code"] == "salary_liability_status_amount_conflict"
    assert out["findings"][0]["status"] == "needs_review"


@pytest.mark.parametrize("change", [
    {"paid_amount": 3500},
    {"advance_deducted": 2000, "paid_amount": 1500, "status": "partial"},
])
def test_overpayment_or_advance_excess_is_review_not_auto_payment(change):
    out = review(rows=[salary(**change)])
    assert out["findings"][0]["reason_code"] == "salary_liability_paid_or_advance_conflict"
    assert out["financial_posting_performed"] is False


def test_explicit_zero_salary_due_with_paid_status_is_valid_source_only():
    out = review(rows=[salary(expected_amount=0, paid_amount=0,
                              status="paid")])
    assert out["findings"] == [] and out["count"] is None


def test_empty_saved_source_does_not_certify_all_salaries_paid():
    out = review(rows=[])
    assert out["observed_count"] == 0 and out["count"] is None


def test_private_employees_and_bank_details_never_leave_projections():
    s = repr(review())
    for v in ("PRIVATE_EMPLOYEE_NAME", "PRIVATE_BANK_ACCOUNT",
              "PRIVATE_SALARY_NOTE", "PRIVATE_RECEIPT_BYTES",
              "emp-001", "3000.0"):
        assert v not in s


@pytest.mark.parametrize("bad", [
    {"user_id": "foreign-owner"}, {"kind": "salary_advance"},
    {"id": " "}, {"employee_salary_id": ""},
    {"status": "unknown"}, {"expected_amount": None},
    {"paid_amount": -1}, {"paid_amount": True},
    {"advance_deducted": "NaN"},
    {"expected_amount": "Infinity"},
    {"expected_amount": 100.001},
    {"due_date": "2026-11-31"}, {"due_date": "11/30/2026"},
])
def test_foreign_scope_unknown_state_and_broken_money_or_date_rejected(bad):
    with pytest.raises(ValueError):
        review(rows=[salary(**bad)])


def test_duplicate_liability_ids_are_refused():
    with pytest.raises(ValueError):
        review(rows=[salary(), salary()])


def test_unbounded_saved_liability_source_rejected():
    with pytest.raises(ValueError, match="scope"):
        review(rows=[salary(id=f"salary-{i}") for i in range(MAX_ROWS + 1)])


@pytest.mark.parametrize("bad", ["", " ", None, "x" * 257])
def test_invalid_owner_rejected_before_source_reads(bad):
    with pytest.raises(ValueError):
        review(rows=[], owner=bad)


def test_partial_proof_cannot_authorize_financial_posting():
    proof, rows = candidate_proof(
        OWNER, review(), observed_at="2026-12-14T12:00:00+00:00"
    )
    assert proof["category"] == "payroll"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert proof["owner_id"] == OWNER
    assert rows[0]["owner_id"] == OWNER


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.order = self.limit_size = None
    def sort(self, order):
        self.order = order
        return self
    def limit(self, count):
        self.limit_size = count
        return self
    async def to_list(self, count):
        assert count == self.limit_size
        return self.rows[:count]


class Collection:
    def __init__(self, rows):
        self.rows = rows
        self.query = self.fields = self.timeout = self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        self.cursor = Cursor(self.rows)
        return self.cursor


class StateCollection:
    def __init__(self, state):
        self.state = state
        self.reads = []

    async def find_one(self, query, fields, **kwargs):
        self.reads.append((deepcopy(query), deepcopy(fields)))
        return deepcopy(self.state)


class DB:
    def __init__(self, rows, *, state=None):
        self.collection = Collection(rows)
        self.state = StateCollection(snapshot() if state is None else state)
        self.reads = []
    def __getitem__(self, name):
        self.reads.append(name)
        if name == OPERATIONAL_STATE:
            return self.state
        assert name == SOURCE
        return self.collection


@pytest.mark.parametrize("changes", [
    {"due_date": "2026-06-30"},
    {"due_date": "2026-06-13", "status": "paid", "paid_amount": 100},
    {"due_date": "2099-06-30", "status": "paid", "paid_amount": 100},
])
def test_collector_excludes_pre_start_and_future_salary_liabilities(changes):
    db = DB([salary(**changes)])
    original = deepcopy(db.collection.rows)
    out = asyncio.run(collect_saved_payroll_review(db, OWNER))
    assert out["observed_count"] == 0 and out["findings"] == []
    assert out["count"] is None and out["coverage"] == "partial"
    assert out["financial_posting_performed"] is False
    assert db.collection.rows == original


def test_collector_uses_inclusive_riyadh_start_day():
    db = DB([salary(id="before", due_date="2026-10-31"),
             salary(id="first", due_date="2026-11-01")])
    out = asyncio.run(collect_saved_payroll_review(db, OWNER))
    assert out["observed_count"] == 1
    assert out["findings"][0]["reference"].startswith("راتب 2026-11-01")


@pytest.mark.parametrize("changes", [
    {"_id": "foreign"}, {"owner_id": "foreign"}, {"status": "closed"},
    {"started_at": ""}, {"started_at": "2026-11-01"},
    {"started_at": "2026-11-01T00:00:00"},
    {"started_at": "2099-11-01T00:00:00+03:00"},
])
def test_collector_rejects_unknown_or_foreign_operational_period(changes):
    db = DB([salary()], state=snapshot(**changes))
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_payroll_review(db, OWNER))
    assert SOURCE not in db.reads


def test_collector_is_metadata_only_owner_scoped_bounded_and_read_only():
    db = DB([salary()])
    out = asyncio.run(collect_saved_payroll_review(db, OWNER))
    assert out["financial_posting_performed"] is False
    assert out["category"] == CATEGORY
    assert db.reads == [OPERATIONAL_STATE, SOURCE]
    assert db.state.reads == [({"_id": OWNER, "owner_id": OWNER},
                               {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1})]
    assert db.collection.query == {
        "user_id": OWNER, "kind": "salary",
        "status": {"$in": sorted(STATES)}
    }
    assert db.collection.fields == FIELDS
    assert db.collection.timeout == 1500
    assert db.collection.cursor.order == [("due_date", -1), ("id", 1)]
    assert db.collection.cursor.limit_size == MAX_ROWS + 1
    for field in ("description", "notes", "bank_account",
                  "original_receipt", "receipt_url", "account_id"):
        assert field not in FIELDS


def test_truncated_read_is_error_not_certified_zero():
    db = DB([salary(id=f"salary-{i}") for i in range(MAX_ROWS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_payroll_review(db, OWNER))


def test_invalid_owner_makes_zero_database_calls():
    db = DB([salary()])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_payroll_review(db, " "))
    assert db.reads == []
