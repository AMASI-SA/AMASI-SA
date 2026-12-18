"""Synthetic saved customer supplier-piece monitoring tests.

Never calls Salla, posts a supplier invoice, changes assignment/readiness,
consumes stock or reads actual customer/product/financial data.
"""
import asyncio

import pytest

from operational_monitor_saved_customer_supplier_receipts import (
    WORKFLOWS, PIECES, EVENTS, FINISHED, EVENT_TYPE,
    WORKFLOW_FIELDS, PIECE_FIELDS, EVENT_FIELDS,
    MAX_WORKFLOWS, MAX_PIECES, MAX_EVENTS,
    prepared_customer_supplier_receipt_reviews,
    collect_customer_supplier_receipt_reviews,
)

OWNER = "owner-fixture"
ORDER = "20261214001"
PIECE_ID = "piece_001"
REF = {
    "version": 1, "plan_id": "plan-1", "unit_id": "unit-1",
    "leaf_id": "leaf-1", "leaf_fingerprint": "a" * 64,
    "leaf_unit_index": 1,
}


def workflow(**changes):
    record = {
        "user_id": OWNER, "order_number": ORDER, "stage": "delivering",
        "claimed_by": "worker-1", "claimed_by_name": "PRIVATE_WORKER_NAME",
        "customer_phone": "PRIVATE_CUSTOMER_PHONE",
    }
    record.update(changes)
    return record


def piece(**changes):
    value = {
        "user_id": OWNER, "piece_id": PIECE_ID,
        "order_number": ORDER, "order_item_id": "line-1",
        "unit_index": 1, "bundle_supplier_reference": REF,
        "supplier_dispatch_status": "awaiting_supplier",
        "bundle_supplier_retired": False,
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
        "customer_name": "PRIVATE_CUSTOMER_NAME",
        "product_name": "PRIVATE_PRODUCT",
    }
    value.update(changes)
    return value


def event(**changes):
    record = {
        "user_id": OWNER, "piece_id": PIECE_ID,
        "order_number": ORDER, "order_item_id": "line-1",
        "unit_index": 1, "bundle_supplier_reference": REF,
        "event_type": EVENT_TYPE,
        "financial_invoice_created": True, "liability_created": True,
        "supplier_invoice_id": "PRIVATE_SUPPLIER_INVOICE",
        "session_id": "PRIVATE_SESSION",
    }
    record.update(changes)
    return record


def project(wf=None, pieces=None, events=None, owner=OWNER):
    return prepared_customer_supplier_receipt_reviews(
        [workflow()] if wf is None else wf,
        [piece()] if pieces is None else pieces,
        [] if events is None else events,
        owner_id=owner,
    )


@pytest.mark.parametrize("stage", sorted(FINISHED))
def test_advanced_claimed_customer_workflow_without_final_receipt_is_review_only(stage):
    out = project(wf=[workflow(stage=stage)])
    assert out["category"] == "inventory" and out["count"] is None
    assert out["coverage"] == "partial"
    assert out["financial_posting_performed"] is False
    assert out["observed_count"] == 1
    row = out["findings"][0]
    assert row["status"] == "needs_review"
    assert row["reason_code"] == "advanced_customer_supplier_piece_receipt_unconfirmed"
    assert row["source_id"].startswith("supplier-piece:")
    assert row["reference"].startswith("طلب " + ORDER)
    assert "amount" not in row and "expected_effect" not in row


def test_saved_received_status_with_exact_event_is_not_an_automatic_missing_case():
    out = project(pieces=[piece(supplier_dispatch_status="received")], events=[event()])
    assert out["findings"] == []
    assert out["count"] is None and out["coverage"] == "partial"


def test_piece_marked_received_with_missing_final_event_requires_review():
    row = project(pieces=[piece(supplier_dispatch_status="received")])["findings"][0]
    assert row["reason_code"] == "customer_supplier_piece_received_without_event"


def test_event_exists_but_piece_status_is_not_received():
    row = project(events=[event()])["findings"][0]
    assert row["reason_code"] == "customer_supplier_piece_event_status_conflict"


def test_event_has_incomplete_financial_markers_requires_original_invoice_proof():
    row = project(pieces=[piece(supplier_dispatch_status="received")],
                  events=[event(liability_created=False)])["findings"][0]
    assert row["status"] == "source_unavailable"
    assert row["reason_code"] == "customer_supplier_receipt_financial_proof_unverified"


def test_projections_cannot_leak_customers_suppliers_invoices_or_employee_names():
    value = repr(project(events=[event()]))
    for sensitive in ("PRIVATE_WORKER_NAME", "PRIVATE_CUSTOMER_PHONE",
                      "PRIVATE_SUPPLIER_NAME", "PRIVATE_CUSTOMER_NAME",
                      "PRIVATE_PRODUCT", "PRIVATE_SUPPLIER_INVOICE", "PRIVATE_SESSION"):
        assert sensitive not in value


@pytest.mark.parametrize("bad", [
    {"stage": "in_progress"},
    {"stage": "reviewed"},
    {"claimed_by": ""},
    {"order_number": ""},
    {"user_id": "other-owner"},
])
def test_only_claimed_late_stage_owner_workflows_are_checked(bad):
    with pytest.raises(ValueError):
        project(wf=[workflow(**bad)])


@pytest.mark.parametrize("bad", [
    {"user_id": "other-owner"},
    {"order_number": "not-in-workflow"},
    {"order_item_id": ""},
    {"unit_index": 0},
    {"bundle_supplier_reference": {}},
    {"bundle_supplier_reference": dict(REF, leaf_fingerprint="not-a-hash")},
    {"bundle_supplier_retired": True},
])
def test_invalid_or_retired_supplier_piece_fails_closed(bad):
    with pytest.raises(ValueError):
        project(pieces=[piece(**bad)])


@pytest.mark.parametrize("bad", [
    {"user_id": "other-owner"},
    {"order_number": "other-order"},
    {"piece_id": "other-piece"},
    {"order_item_id": "another-line"},
    {"unit_index": 2},
    {"event_type": "supplier_piece_scanned"},
    {"bundle_supplier_reference": dict(REF, leaf_id="other-leaf")},
])
def test_unrelated_event_is_not_accepted_as_receipt_proof(bad):
    with pytest.raises(ValueError):
        project(events=[event(**bad)])


def test_duplicate_pieces_events_or_workflows_fail_closed():
    with pytest.raises(ValueError):
        project(wf=[workflow(), workflow()])
    with pytest.raises(ValueError):
        project(pieces=[piece(), piece()])
    with pytest.raises(ValueError):
        project(events=[event(), event()])


def test_empty_source_is_partial_not_certified_zero():
    out = project(wf=[], pieces=[], events=[])
    assert out["observed_count"] == 0
    assert out["count"] is None
    assert out["coverage"] == "partial"


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.sort_spec = self.limit_spec = None
        self.read_sizes = []
    def sort(self, value):
        self.sort_spec = value
        return self
    def limit(self, value):
        self.limit_spec = value
        return self
    async def to_list(self, count):
        if self.limit_spec is not None:
            assert count == self.limit_spec
        self.read_sizes.append(count)
        rows,self.rows=self.rows[:count],self.rows[count:]
        return rows


class Collection:
    def __init__(self, rows):
        self.rows = list(rows)
        self.query = self.fields = self.timeout = self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        rows = [{**r,"_id":r.get("_id",f"mongo-{i}")} for i,r in enumerate(self.rows)]
        for key in ("order_number", "piece_id"):
            if isinstance(query.get(key),dict) and "$in" in query[key]:
                rows=[r for r in rows if r.get(key) in query[key]["$in"]]
        self.cursor = Cursor(rows)
        return self.cursor


class Db:
    def __init__(self, workflows, pieces, events):
        self.rows = {
            WORKFLOWS: Collection(workflows),
            PIECES: Collection(pieces),
            EVENTS: Collection(events),
        }
        self.names = []
    def __getitem__(self, name):
        assert name in self.rows
        self.names.append(name)
        return self.rows[name]


def test_collector_reads_only_bounded_owner_scoped_saved_workflows_pieces_events():
    db = Db([workflow()], [piece()], [event()])
    value = asyncio.run(collect_customer_supplier_receipt_reviews(db, OWNER))
    assert value["observed_count"] == 1
    assert db.names == [WORKFLOWS, PIECES, EVENTS]
    assert db.rows[WORKFLOWS].query["user_id"] == OWNER
    assert db.rows[WORKFLOWS].query["stage"]["$in"] == sorted(FINISHED)
    assert db.rows[WORKFLOWS].fields == {**WORKFLOW_FIELDS,"_id":1}
    assert db.rows[PIECES].query["user_id"] == OWNER
    assert db.rows[PIECES].query["order_number"]["$in"] == [ORDER]
    assert db.rows[PIECES].fields == {**PIECE_FIELDS,"_id":1}
    assert db.rows[EVENTS].query["user_id"] == OWNER
    assert db.rows[EVENTS].query["piece_id"]["$in"] == [PIECE_ID]
    assert db.rows[EVENTS].fields == EVENT_FIELDS
    assert db.rows[WORKFLOWS].cursor.read_sizes == [MAX_WORKFLOWS]
    assert db.rows[PIECES].cursor.read_sizes == [MAX_PIECES]
    assert db.rows[EVENTS].cursor.limit_spec == MAX_EVENTS + 1
    assert all(row.timeout == 1500 for row in db.rows.values())
    assert "customer_name" not in PIECE_FIELDS
    assert "supplier_invoice_id" not in EVENT_FIELDS
    assert "claimed_by_name" not in WORKFLOW_FIELDS


def test_empty_workflows_do_not_read_customer_supplier_pieces():
    db = Db([], [], [])
    result = asyncio.run(collect_customer_supplier_receipt_reviews(db, OWNER))
    assert result["count"] is None
    assert db.names == [WORKFLOWS]


def test_large_workflow_and_piece_inventories_advance_without_prefix_truncation():
    db = Db([workflow(order_number=str(i)) for i in range(MAX_WORKFLOWS + 1)], [], [])
    assert asyncio.run(collect_customer_supplier_receipt_reviews(db, OWNER))["observed_count"] == 0
    assert db.rows[WORKFLOWS].cursor.read_sizes == [MAX_WORKFLOWS, MAX_WORKFLOWS]
    db = Db([workflow()], [piece(piece_id=f"piece-{i}") for i in range(MAX_PIECES + 1)], [])
    assert asyncio.run(collect_customer_supplier_receipt_reviews(db, OWNER))["observed_count"] == MAX_PIECES+1
    assert db.rows[PIECES].cursor.read_sizes == [MAX_PIECES, MAX_PIECES]


def test_ambiguous_excess_receipt_events_are_not_silently_truncated():
    db = Db([workflow()], [piece()], [event() for i in range(MAX_EVENTS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_customer_supplier_receipt_reviews(db, OWNER))
