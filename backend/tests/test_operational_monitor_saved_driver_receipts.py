"""Synthetic saved courier/driver receipt monitoring, never financial acceptance."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_saved_driver_receipts import (
    MAX_REVIEWS, MAX_RECEIPTS, REVIEWS, RECEIPTS, OPERATIONAL_STATE, PERIOD_FIELDS,
    prepared_driver_receipt_candidates, collect_saved_driver_receipt_candidates,
)

START = "2026-10-31T21:30:01.284707Z"
NOW = "2026-12-18T12:00:00Z"


def review(**patch):
    row = {
        "user_id": "owner", "id": "review-1",
        "assignment_id": "assignment-1", "driver_id": "driver-1",
        "order_id": "salla-1", "order_number": "2026001",
        "status": "pending", "payment_method": "card_terminal",
        "receipt_reference": "token-1", "amount": "200.00", "currency": "SAR",
        "customer_phone": "DO-NOT-LEAK",
        "submitted_at": "2026-12-14T12:00:00Z",
        "reviewed_at": "2026-12-15T12:00:00Z",
    }
    row.update(patch)
    return row


def receipt(**patch):
    row = {
        "user_id": "owner", "assignment_id": "assignment-1",
        "driver_id": "driver-1", "token": "token-1",
        "status": "bound", "sha256": "a"*64,
        "content": b"PRIVATE-IMAGE-DATA", "receipt_url": "SECRET-PATH",
    }
    row.update(patch)
    return row


def scan(reviews=None, receipts=None, *, started_at=START, as_of=NOW):
    return prepared_driver_receipt_candidates(
        [review()] if reviews is None else reviews,
        [receipt()] if receipts is None else receipts,
        owner_id="owner", started_at=started_at, as_of=as_of,
    )


def test_pending_card_terminal_receipt_is_approval_not_missing_ledger():
    result=scan()
    assert result["count"] is None
    assert result["coverage"] == "partial"
    assert result["observed_count"] == 1
    assert result["findings"][0]["status"] == "awaiting_approval"
    assert result["findings"][0]["amount"] == "200.00"
    assert result["findings"][0]["reference"] == "2026001"
    assert result["financial_posting_performed"] is False


def test_same_pending_bank_transfer_receipt_requires_accountant_approval():
    result=scan(reviews=[review(payment_method="bank_transfer")])
    assert result["findings"][0]["status"] == "awaiting_approval"


@pytest.mark.parametrize("bad_receipts", [
    [],
    [receipt(status="superseded")],
    [receipt(sha256="missing")],
    [receipt(driver_id="another-driver")],
    [receipt(), receipt()],
])
def test_missing_superseded_unbound_ambiguous_receipt_requires_proof_not_approval(bad_receipts):
    result=scan(receipts=bad_receipts)
    assert result["findings"][0]["status"] == "needs_review"
    assert result["findings"][0]["reason_code"] == "driver_receipt_proof_missing"


def test_approved_review_missing_effect_proof_is_unknown_not_definite_unposted():
    result=scan(reviews=[review(status="approved")])
    assert result["findings"][0]["status"] == "source_unavailable"
    assert result["findings"][0]["reason_code"] == "approved_receipt_effect_not_checked"
    assert result["count"] is None


def test_rejected_receipts_are_excluded_without_false_zero_certification():
    result=scan(reviews=[review(status="rejected")])
    assert result["findings"] == []
    assert result["count"] is None
    assert result["coverage"] == "partial"


def test_wrong_owner_amount_currency_and_duplicate_review_fail_closed():
    with pytest.raises(ValueError, match="tenant"):
        scan(reviews=[review(user_id="other")])
    with pytest.raises(ValueError, match="tenant"):
        scan(receipts=[receipt(user_id="other")])
    with pytest.raises(ValueError, match="duplicated"):
        scan(reviews=[review(), review()])
    result=scan(reviews=[review(amount="abc")])
    assert result["findings"][0]["reason_code"] == "driver_collection_amount_unverified"


def test_receipt_bytes_customer_text_and_secret_url_never_escape_to_monitor_result():
    result=scan()
    assert "DO-NOT-LEAK" not in repr(result)
    assert "PRIVATE-IMAGE-DATA" not in repr(result)
    assert "SECRET-PATH" not in repr(result)
    assert "token-1" not in repr(result)


class Cursor:
    def __init__(self, rows):
        self.rows=rows
    def sort(self, keys):
        return self
    def limit(self, n):
        self.rows=self.rows[:n]
        return self
    async def to_list(self, size):
        return self.rows[:size]


class Collection:
    def __init__(self, rows):
        self.rows=rows
        self.reads=[]
    def find(self, query, projection, *, max_time_ms):
        assert max_time_ms == 1500
        self.reads.append((query,projection))
        return Cursor([row for row in self.rows if row.get("user_id")==query["user_id"]
                       and (not isinstance(query.get("status"),dict)
                            or row.get("status") in query["status"]["$in"])])
    def __getattr__(self, name):
        if name.startswith(("insert", "update", "replace", "delete")):
            raise AssertionError("monitor may not write")
        raise AttributeError(name)


class PeriodCollection:
    def __init__(self, value):
        self.value, self.reads = value, []
    async def find_one(self, query, fields, *, max_time_ms):
        self.reads.append((query, fields, max_time_ms))
        return deepcopy(self.value)


def database(reviews, receipts):
    return {REVIEWS: Collection(reviews), RECEIPTS: Collection(receipts),
            OPERATIONAL_STATE: PeriodCollection({
                "_id": "owner", "owner_id": "owner", "status": "active", "started_at": START})}


def test_worker_only_collects_projected_metadata_with_owner_scope_and_no_receipt_bytes():
    db=database([review()], [receipt()])
    result=asyncio.run(collect_saved_driver_receipt_candidates(db,"owner", as_of=NOW))
    assert result["source_reads_performed"] is True
    assert result["financial_posting_performed"] is False
    assert result["observed_count"] == 1
    assert "content" not in db[RECEIPTS].reads[0][1]
    assert db[REVIEWS].reads[0][0]["user_id"]=="owner"
    assert db[RECEIPTS].reads[0][0]["user_id"]=="owner"
    assert db[OPERATIONAL_STATE].reads == [(
        {"_id": "owner", "owner_id": "owner"}, PERIOD_FIELDS, 1500)]


def test_empty_owner_review_read_is_unknown_and_never_posts_or_scans_receipts():
    db=database([], [])
    result=asyncio.run(collect_saved_driver_receipt_candidates(db,"owner", as_of=NOW))
    assert result["count"] is None
    assert result["observed_count"]==0
    assert not db[RECEIPTS].reads


def test_bounded_review_cursor_does_not_truncate_and_claim_completeness():
    db=database([review(id=f"r-{i}") for i in range(MAX_REVIEWS+1)], [])
    with pytest.raises(ValueError,match="bounded"):
        asyncio.run(collect_saved_driver_receipt_candidates(db,"owner", as_of=NOW))


@pytest.mark.parametrize("stage,financial,expected_status,expected_code", [
    ("queued", "manual", "awaiting_execution", "manual_driver_receipt_accounting_queued"),
    ("pending_accounting", "manual", "needs_review", "manual_driver_receipt_accounting_pending"),
    ("posted", "operational", "source_unavailable", "manual_driver_receipt_posted_effect_unverified"),
    ("posted", "manual", "needs_review", "manual_driver_receipt_accounting_status_conflict"),
    ("queued", "operational", "needs_review", "manual_driver_receipt_accounting_status_conflict"),
])
def test_durable_employee_approval_status_is_not_committed_financial_proof(
    stage, financial, expected_status, expected_code,
):
    out=scan(reviews=[review(
        status="approved",
        manual_approval_policy="employee_manual_receipt_approval_v1",
        manual_approval_event_id="b"*64,
        financial_source=financial, accounting_posting_status=stage,
    )])
    item=out["findings"][0]
    assert item["status"]==expected_status
    assert item["reason_code"]==expected_code
    assert "not_posted" not in repr(item)
    assert "recorded_effect_id" not in item
    assert out["count"] is None and out["coverage"]=="partial"
    assert out["financial_posting_performed"] is False


@pytest.mark.parametrize("bad", ["", "invalid", "G"*64, None])
def test_manual_approval_without_opaque_saved_event_id_is_review_only(bad):
    out=scan(reviews=[review(
        status="approved",
        manual_approval_policy="employee_manual_receipt_approval_v1",
        manual_approval_event_id=bad,
        financial_source="manual",
        accounting_posting_status="queued",
    )])
    assert out["findings"][0]["status"]=="needs_review"
    assert out["findings"][0]["reason_code"]=="manual_driver_receipt_acknowledgement_unverified"


def test_saved_driver_review_projection_keeps_only_queue_status_not_source_payload():
    from operational_monitor_saved_driver_receipts import FIELDS_REVIEW
    for field in ("manual_approval_event_id", "manual_approval_policy",
                  "accounting_posting_status", "financial_source"):
        assert field in FIELDS_REVIEW
    for secret in ("content", "receipt_url", "customer_phone", "review_note",
                   "accounting_posting_note", "bank_name_snapshot"):
        assert secret not in FIELDS_REVIEW


@pytest.mark.parametrize("action_at", ["2026-06-30T12:00:00Z", "2099-01-01T12:00:00Z"])
def test_pending_receipt_outside_operational_period_is_not_current_work(action_at):
    out = scan(reviews=[review(submitted_at=action_at)])
    assert out["observed_count"] == 0
    assert out["findings"] == [] and out["count"] is None


def test_current_manual_approval_of_old_submission_remains_current_work():
    out = scan(reviews=[review(
        status="approved", submitted_at="2026-06-30T12:00:00Z",
        reviewed_at="2026-12-18T11:00:00Z",
        manual_approval_policy="employee_manual_receipt_approval_v1",
        manual_approval_event_id="b" * 64,
        financial_source="manual", accounting_posting_status="queued",
    )])
    assert out["observed_count"] == 1
    assert out["findings"][0]["reason_code"] == "manual_driver_receipt_accounting_queued"
    assert out["findings"][0]["status"] == "awaiting_execution"
    assert "not_posted" not in repr(out["findings"])


@pytest.mark.parametrize("action_at", ["2026-06-30T12:00:00Z", "2099-01-01T12:00:00Z"])
def test_out_of_period_approval_is_excluded_before_amount_review(action_at):
    out = scan(reviews=[review(status="approved", reviewed_at=action_at, amount="bad")])
    assert out["findings"] == []


@pytest.mark.parametrize("status,field", [("pending", "submitted_at"), ("approved", "reviewed_at")])
@pytest.mark.parametrize("bad", [None, "", "2026-12-14", "2026-12-14T12:00:00", "invalid"])
def test_unproved_action_date_remains_unknown_without_monetary_claim(status, field, bad):
    out = scan(reviews=[review(status=status, **{field: bad})])
    row = out["findings"][0]
    assert row["status"] == "source_unavailable"
    assert row["reason_code"] == "driver_receipt_action_date_unverified"
    assert "amount" not in row and "expected_effect" not in row
    assert out["count"] is None and out["financial_posting_performed"] is False


@pytest.mark.parametrize("action_at", [START, "2026-11-01T00:30:01.284707+03:00", NOW])
def test_action_period_boundaries_are_inclusive_aware_instants(action_at):
    assert scan(reviews=[review(submitted_at=action_at)])["observed_count"] == 1


@pytest.mark.parametrize("bad", [None, "", "2026-11-01", "2026-11-01T00:30:00", "2099-01-01T00:00:00Z"])
def test_invalid_operational_start_never_produces_fake_empty_queue(bad):
    with pytest.raises(ValueError, match="period"):
        scan(reviews=[], receipts=[], started_at=bad)


@pytest.mark.parametrize("bad", [None, {"owner_id": "foreign", "_id": "owner", "status": "active", "started_at": START},
                                    {"owner_id": "owner", "_id": "foreign", "status": "active", "started_at": START},
                                    {"owner_id": "owner", "_id": "owner", "status": "closed", "started_at": START},
                                    {"owner_id": "owner", "_id": "owner", "status": "active", "started_at": "2026-11-01"}])
def test_missing_or_wrong_owner_period_blocks_source_reads(bad):
    db = database([review()], [receipt()])
    db[OPERATIONAL_STATE] = PeriodCollection(bad)
    with pytest.raises(ValueError, match="period"):
        asyncio.run(collect_saved_driver_receipt_candidates(db, "owner", as_of=NOW))
    assert not db[REVIEWS].reads and not db[RECEIPTS].reads


def test_unzoned_as_of_is_rejected_and_source_rows_are_unchanged():
    rows, evidence = [review()], [receipt()]
    original = deepcopy((rows, evidence))
    with pytest.raises(ValueError, match="period"):
        scan(rows, evidence, as_of="2026-12-18T12:00:00")
    scan(rows, evidence)
    assert (rows, evidence) == original
