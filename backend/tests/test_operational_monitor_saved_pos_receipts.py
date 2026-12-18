"""Synthetic POS receipt monitor: the original driver review remains authoritative.

These tests never contact bank/POS APIs or production and cannot post/approve.
"""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_saved_pos_receipts import (
    ACCEPTED, CATEGORY, FIELDS_RECEIPT, FIELDS_REVIEW,
    MAX_RECEIPTS, MAX_REVIEWS, METHOD, RECEIPTS, REVIEWS,
    collect_saved_pos_receipt_candidates, prepared_saved_pos_receipt_candidates,
)
from operational_monitor_partial_candidate_bridge import candidate_proof
from operational_monitor_saved_driver_receipts import OPERATIONAL_STATE, PERIOD_FIELDS


OWNER = "owner-fixture"
START = "2026-10-31T21:30:01.284707Z"
NOW = "2026-12-18T12:00:00Z"


def review(**changes):
    value = {
        "user_id": OWNER, "id": "review-001",
        "assignment_id": "assignment-001", "driver_id": "driver-001",
        "order_number": "2026001", "order_id": "salla-001",
        "status": "pending", "payment_method": METHOD,
        "amount": "200.00", "currency": "SAR",
        "receipt_reference": "private-receipt-token",
        "customer_phone": "PRIVATE-CUSTOMER-PHONE",
        "bank_account": "PRIVATE-BANK-ID",
        "submitted_at": "2026-12-14T12:00:00Z",
        "reviewed_at": "2026-12-15T12:00:00Z",
    }
    value.update(changes)
    return value


def receipt(**changes):
    value = {
        "user_id": OWNER, "assignment_id": "assignment-001",
        "driver_id": "driver-001", "token": "private-receipt-token",
        "sha256": "a" * 64, "status": "bound",
        "content": b"PRIVATE-BINARY-POS-IMAGE",
        "receipt_url": "PRIVATE-RECEIPT-URL",
    }
    value.update(changes)
    return value


def project(reviews=None, receipts=None, *, owner_id=OWNER, started_at=START, as_of=NOW):
    return prepared_saved_pos_receipt_candidates(
        [review()] if reviews is None else reviews,
        [receipt()] if receipts is None else receipts,
        owner_id=owner_id, started_at=started_at, as_of=as_of,
    )


def test_pending_pos_receipt_is_approval_review_not_a_missing_journal():
    result = project()
    assert result["category"] == CATEGORY
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["observed_count"] == 1
    assert result["financial_posting_performed"] is False
    assert result["source_reads_performed"] is False
    item = result["findings"][0]
    assert item["source_id"] == "review-001"
    assert item["reference"] == "2026001"
    assert item["status"] == "awaiting_approval"
    assert item["reason_code"] == "driver_receipt_approval_pending"
    assert item["amount"] == "200.00" and item["currency"] == "SAR"
    assert "expected_effect" not in item and "recorded_effect_id" not in item


def test_approved_pos_receipt_has_no_committed_effect_proof():
    out = project(reviews=[review(status="approved")])
    item = out["findings"][0]
    assert item["status"] == "source_unavailable"
    assert item["reason_code"] == "approved_receipt_effect_not_checked"
    assert "recorded_effect_id" not in item
    assert "expected_effect" not in item


@pytest.mark.parametrize("proof", [
    [],
    [receipt(sha256="invalid")],
    [receipt(driver_id="other-driver")],
    [receipt(), receipt()],
    [receipt(review_status="approved")],
])
def test_missing_or_ambiguous_receipt_proof_needs_review_only(proof):
    out = project(receipts=proof)
    assert out["findings"][0]["status"] == "needs_review"
    assert out["findings"][0]["reason_code"] == "driver_receipt_proof_missing"


def test_bad_amount_or_currency_cannot_be_trusted_as_a_bank_deposit():
    for changes in ({"amount": "NaN"}, {"amount": -3.00},
                    {"currency": "USD"}, {"amount": "200.001"}):
        item = project(reviews=[review(**changes)])["findings"][0]
        assert item["reason_code"] == "driver_collection_amount_unverified"
        assert "amount" not in item


def test_saved_empty_pos_slice_remains_partial_never_certified_zero():
    out = project(reviews=[], receipts=[])
    assert out["observed_count"] == 0 and out["count"] is None
    assert out["coverage"] == "partial"
    assert out["source_reads_performed"] is False


@pytest.mark.parametrize("bad_review", [
    review(user_id="other-tenant"), review(payment_method="bank_transfer"),
    review(payment_method="cash"), review(status="rejected"),
    review(status="cancelled"), review(status="unrecognized"),
])
def test_non_pos_or_foreign_review_cannot_enter_pos_category(bad_review):
    with pytest.raises(ValueError):
        project(reviews=[bad_review])


def test_duplicate_review_id_and_foreign_receipt_rejected():
    with pytest.raises(ValueError, match="duplicated"):
        project(reviews=[review(), review()])
    with pytest.raises(ValueError, match="tenant"):
        project(receipts=[receipt(user_id="another-tenant")])


def test_no_image_customer_phone_bank_or_private_token_in_projection():
    out = project()
    data = repr(out)
    for secret in ("PRIVATE-CUSTOMER-PHONE", "PRIVATE-BANK-ID",
                   "PRIVATE-RECEIPT-URL", "PRIVATE-BINARY-POS-IMAGE",
                   "private-receipt-token"):
        assert secret not in data
    assert out["findings"][0]["source_type"] == "saved_store_driver_card_terminal_receipt"


def test_same_original_review_id_in_pos_and_driver_is_not_new_financial_event():
    from operational_monitor_saved_driver_receipts import prepared_driver_receipt_candidates
    underlying = prepared_driver_receipt_candidates(
        [review()], [receipt()], owner_id=OWNER, started_at=START, as_of=NOW)
    narrowed = project()
    assert narrowed["findings"][0]["source_id"] == underlying["findings"][0]["source_id"]
    assert narrowed["findings"][0]["status"] == underlying["findings"][0]["status"]
    assert narrowed["financial_posting_performed"] is False
    assert narrowed["observed_count"] == 1
    assert "not_posted" not in str(narrowed["findings"])


def test_owner_and_array_limits_are_fail_closed():
    for owner_id in ("", " ", None, "x" * 257):
        with pytest.raises(ValueError):
            project(reviews=[], receipts=[], owner_id=owner_id)
    with pytest.raises(ValueError):
        project(reviews=[review(id=f"review-{n}") for n in range(MAX_REVIEWS + 1)])
    with pytest.raises(ValueError):
        project(receipts=[receipt(token=f"token-{n}") for n in range(MAX_RECEIPTS + 1)])


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.sort_spec = None
        self.limit_spec = None
    def sort(self, spec):
        self.sort_spec = spec
        return self
    def limit(self, value):
        self.limit_spec = value
        return self
    async def to_list(self, size):
        assert size == self.limit_spec
        return self.rows[:size]


class Collection:
    def __init__(self, rows):
        self.rows = list(rows)
        self.query = None
        self.fields = None
        self.timeout = None
        self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        self.cursor = Cursor(self.rows)
        return self.cursor


class PeriodCollection:
    def __init__(self, value):
        self.value, self.reads = value, []
    async def find_one(self, query, fields, *, max_time_ms):
        self.reads.append((query, fields, max_time_ms))
        return deepcopy(self.value)


class Database:
    def __init__(self, reviews, receipts):
        self.reviews = Collection(reviews)
        self.receipts = Collection(receipts)
        self.period = PeriodCollection({"_id": OWNER, "owner_id": OWNER,
                                        "status": "active", "started_at": START})
        self.collections_read = []
    def __getitem__(self, collection):
        self.collections_read.append(collection)
        if collection == OPERATIONAL_STATE:
            return self.period
        if collection == REVIEWS:
            return self.reviews
        if collection == RECEIPTS:
            return self.receipts
        raise AssertionError("unreviewed data source accessed")


def test_collector_queries_only_owner_scoped_card_terminal_metadata():
    db = Database([review()], [receipt()])
    out = asyncio.run(collect_saved_pos_receipt_candidates(db, OWNER, as_of=NOW))
    assert out["category"] == CATEGORY
    assert out["source_reads_performed"] is True
    assert out["financial_posting_performed"] is False
    assert db.collections_read == [OPERATIONAL_STATE, REVIEWS, RECEIPTS]
    assert db.period.reads == [({"_id": OWNER, "owner_id": OWNER}, PERIOD_FIELDS, 1500)]
    assert db.reviews.query == {
        "user_id": OWNER, "payment_method": METHOD,
        "status": {"$in": sorted(ACCEPTED)},
    }
    assert db.reviews.fields == FIELDS_REVIEW
    assert db.receipts.fields == FIELDS_RECEIPT
    assert "content" not in FIELDS_RECEIPT and "receipt_url" not in FIELDS_RECEIPT
    assert db.receipts.query == {
        "user_id": OWNER, "assignment_id": {"$in": ["assignment-001"]},
        "status": "bound",
    }
    assert db.reviews.cursor.sort_spec == [("id", 1)]
    assert db.receipts.cursor.sort_spec == [("assignment_id", 1), ("token", 1)]
    assert db.reviews.cursor.limit_spec == MAX_REVIEWS + 1
    assert db.receipts.cursor.limit_spec == MAX_RECEIPTS + 1
    assert db.reviews.timeout == db.receipts.timeout == 1500


def test_no_pos_reviews_cannot_trigger_receipt_query_or_claim_complete():
    db = Database([], [])
    out = asyncio.run(collect_saved_pos_receipt_candidates(db, OWNER, as_of=NOW))
    assert out["observed_count"] == 0
    assert out["count"] is None
    assert db.collections_read == [OPERATIONAL_STATE, REVIEWS]


def test_truncated_source_refuses_to_show_completeness():
    db = Database([review(id=f"review-{n}") for n in range(MAX_REVIEWS + 1)], [])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_pos_receipt_candidates(db, OWNER, as_of=NOW))
    db = Database([review()], [receipt(token=f"receipt-{n}") for n in range(MAX_RECEIPTS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_pos_receipt_candidates(db, OWNER, as_of=NOW))


def test_partial_monitor_candidate_never_certifies_accounting_effects():
    db = Database([review()], [receipt()])
    out = asyncio.run(collect_saved_pos_receipt_candidates(db, OWNER, as_of=NOW))
    proof, rows = candidate_proof(
        OWNER, out, observed_at="2026-12-14T04:00:00+00:00"
    )
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert proof["category"] == CATEGORY
    assert len(rows) == 1 and rows[0]["source_id"] == "review-001"
    assert rows[0]["owner_id"] == OWNER
    assert "receipt_reference" not in rows[0]


@pytest.mark.parametrize("stage,financial,expected", [
    ("queued", "manual", "awaiting_execution"),
    ("pending_accounting", "manual", "needs_review"),
    ("posted", "operational", "source_unavailable"),
])
def test_shared_pos_view_keeps_original_manual_receipt_accounting_stage(
    stage, financial, expected,
):
    row=review(status="approved",
        manual_approval_policy="employee_manual_receipt_approval_v1",
        manual_approval_event_id="b"*64, financial_source=financial,
        accounting_posting_status=stage)
    pos=project(reviews=[row])
    from operational_monitor_saved_driver_receipts import prepared_driver_receipt_candidates
    driver=prepared_driver_receipt_candidates(
        [row], [receipt()], owner_id=OWNER, started_at=START, as_of=NOW)
    assert pos["findings"][0]["status"]==driver["findings"][0]["status"]==expected
    assert pos["findings"][0]["reason_code"]==driver["findings"][0]["reason_code"]
    assert pos["findings"][0]["source_id"]==driver["findings"][0]["source_id"]
    assert pos["financial_posting_performed"] is False
    assert pos["coverage"]=="partial" and pos["count"] is None
    assert "recorded_effect_id" not in pos["findings"][0]


@pytest.mark.parametrize("action_at", ["2026-06-30T12:00:00Z", "2099-01-01T12:00:00Z"])
def test_pending_pos_outside_operational_period_is_not_current_work(action_at):
    out = project(reviews=[review(submitted_at=action_at)])
    assert out["observed_count"] == 0
    assert out["findings"] == [] and out["count"] is None


def test_current_pos_approval_of_old_submission_is_preserved_in_both_views():
    row = review(status="approved", submitted_at="2026-06-30T12:00:00Z",
                 reviewed_at="2026-12-18T11:00:00Z",
                 manual_approval_policy="employee_manual_receipt_approval_v1",
                 manual_approval_event_id="b" * 64,
                 financial_source="manual", accounting_posting_status="queued")
    out = project(reviews=[row])
    from operational_monitor_saved_driver_receipts import prepared_driver_receipt_candidates
    driver = prepared_driver_receipt_candidates(
        [row], [receipt()], owner_id=OWNER, started_at=START, as_of=NOW)
    assert out["observed_count"] == driver["observed_count"] == 1
    assert out["findings"][0]["status"] == driver["findings"][0]["status"] == "awaiting_execution"
    assert out["findings"][0]["source_id"] == driver["findings"][0]["source_id"]


@pytest.mark.parametrize("status,field", [("pending", "submitted_at"), ("approved", "reviewed_at")])
@pytest.mark.parametrize("bad", [None, "2026-12-14T12:00:00", "invalid"])
def test_unproved_pos_action_date_is_unknown_without_amount_or_reposting(status, field, bad):
    out = project(reviews=[review(status=status, **{field: bad})])
    row = out["findings"][0]
    assert row["status"] == "source_unavailable"
    assert row["reason_code"] == "driver_receipt_action_date_unverified"
    assert "amount" not in row and "expected_effect" not in row
    assert out["count"] is None and out["financial_posting_performed"] is False


@pytest.mark.parametrize("bad", [None, {"_id": OWNER, "owner_id": "foreign", "status": "active", "started_at": START},
                                    {"_id": "foreign", "owner_id": OWNER, "status": "active", "started_at": START},
                                    {"_id": OWNER, "owner_id": OWNER, "status": "closed", "started_at": START},
                                    {"_id": OWNER, "owner_id": OWNER, "status": "active", "started_at": "2026-11-01"}])
def test_pos_requires_exact_active_owner_period_before_source_query(bad):
    db = Database([review()], [receipt()])
    db.period = PeriodCollection(bad)
    with pytest.raises(ValueError, match="period"):
        asyncio.run(collect_saved_pos_receipt_candidates(db, OWNER, as_of=NOW))
    assert db.collections_read == [OPERATIONAL_STATE]
    assert db.reviews.query is None and db.receipts.query is None


def test_pos_requires_aware_period_and_preserves_source_rows():
    rows, evidence = [review()], [receipt()]
    original = deepcopy((rows, evidence))
    with pytest.raises(ValueError, match="period"):
        project(rows, evidence, started_at="2026-11-01")
    with pytest.raises(ValueError, match="period"):
        project(rows, evidence, as_of="2026-12-18T12:00:00")
    project(rows, evidence)
    assert (rows, evidence) == original
