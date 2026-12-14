"""Synthetic-only operational stock receiving monitor tests.

No Salla, bank, actual inventory collection or journal posting is contacted.
The stock-preparation source is an internal work order, NOT a customer order.
"""
import asyncio

import pytest

from operational_monitor_saved_stock_receiving import (
    CATEGORY, ORDERS, RECEIPTS, READY, RECEIVED, SOURCE, MAX_ORDERS,
    MAX_RECEIPTS, ORDER_FIELDS, RECEIPT_FIELDS, MAX_ITEMS,
    prepared_saved_stock_receiving_candidates,
    collect_saved_stock_receiving_candidates,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
ORDER = "stockprep_a1b2c3"
LINE = "stock_item_0001"


def order(**extra):
    row = {
        "user_id": OWNER, "id": ORDER, "reference": "STK-20261214-A1B2C3",
        "source_type": SOURCE, "retention_mode": "keep_in_inventory",
        "customer_order_id": None, "customer_shipping_allowed": False,
        "financial_invoice_created_automatically": False,
        "status": READY, "revision": 2,
        "updated_at": "2026-12-14T06:00:00+00:00",
        "assigned_employee_id": "worker-internal-001",
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
        "assigned_employee_name": "PRIVATE_EMPLOYEE_NAME",
        "items": [{"id": LINE, "quantity": 3, "product_name": "PRIVATE_PRODUCT"}],
    }
    row.update(extra)
    return row


def receipt(**extra):
    row = {
        "user_id": OWNER, "id": "receipt-001",
        "status": "posted", "source_type": SOURCE,
        "source_id": ORDER, "source_line_id": LINE, "quantity": 1,
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
        "location_code": "PRIVATE_WAREHOUSE_BARCODE",
        "received_by": "PRIVATE_RECEIVER",
    }
    row.update(extra)
    return row


def project(orders=None, receipts=None, owner_id=OWNER):
    return prepared_saved_stock_receiving_candidates(
        [order()] if orders is None else orders,
        [] if receipts is None else receipts,
        owner_id=owner_id,
    )


def test_ready_unreceived_stock_line_is_awaiting_receipt_not_missing_finance():
    value = project()
    assert value["category"] == CATEGORY
    assert value["coverage"] == "partial" and value["count"] is None
    assert value["observed_count"] == 1
    assert value["financial_posting_performed"] is False
    item = value["findings"][0]
    assert item["status"] == "awaiting_execution"
    assert item["reason_code"] == "stock_ready_receipt_pending"
    assert item["source_id"].startswith("stock-receiving:")
    assert item["reference"].startswith("STK-20261214-A1B2C3")
    assert "amount" not in item and "expected_effect" not in item


def test_partial_receipt_does_not_count_unreceived_piece_as_missing_journal():
    value = project(receipts=[receipt(quantity=2)])
    assert value["findings"][0]["status"] == "awaiting_execution"
    assert value["count"] is None


def test_failed_receipt_requires_review_but_never_reposts():
    value = project(receipts=[receipt(status="failed")])
    item = value["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "stock_receipt_failed_attempt"
    assert value["financial_posting_performed"] is False


def test_pending_receipt_stays_in_work_queue():
    value = project(receipts=[receipt(status="pending")])
    assert value["findings"][0]["status"] == "awaiting_execution"


def test_received_status_without_full_posted_receipt_is_review_case():
    value = project(orders=[order(status=RECEIVED)],
                    receipts=[receipt(quantity=1)])
    item = value["findings"][0]
    assert item["reason_code"] == "stock_received_without_full_receipt"
    assert item["status"] == "needs_review"


def test_received_status_with_exact_posted_receipts_has_no_alert_but_not_zero():
    value = project(orders=[order(status=RECEIVED)],
                    receipts=[receipt(quantity=2), receipt(id="receipt-002", quantity=1)])
    assert value["findings"] == []
    assert value["observed_count"] == 0
    assert value["count"] is None and value["coverage"] == "partial"


def test_fully_received_ready_status_is_state_lag_not_new_receipt():
    value = project(receipts=[receipt(quantity=3)])
    item = value["findings"][0]
    assert item["reason_code"] == "stock_receipt_state_lag"
    assert item["status"] == "needs_review"


def test_overreceived_quantity_review_does_not_adjust_inventory():
    value = project(receipts=[receipt(quantity=4)])
    assert value["findings"][0]["reason_code"] == "stock_receipt_quantity_overage"


def test_employee_supplier_customer_and_barcode_fields_do_not_leak():
    text = repr(project(receipts=[receipt(status="failed")]))
    for secret in ("PRIVATE_SUPPLIER_NAME", "PRIVATE_EMPLOYEE_NAME",
                   "PRIVATE_PRODUCT", "PRIVATE_WAREHOUSE_BARCODE", "PRIVATE_RECEIVER"):
        assert secret not in text


@pytest.mark.parametrize("change", [
    {"user_id": "another-merchant"},
    {"customer_order_id": "salla-order-123"},
    {"customer_shipping_allowed": True},
    {"financial_invoice_created_automatically": True},
    {"source_type": "customer_order"},
    {"retention_mode": "ship_to_customer"},
    {"assigned_employee_id": ""},
    {"status": "in_progress"},
    {"status": "delivering"},
    {"reference": "unsourced-reference"},
    {"revision": 0},
    {"items": []},
    {"items": [{"id": LINE, "quantity": 0}]},
    {"items": [{"id": LINE, "quantity": 3}, {"id": LINE, "quantity": 2}]},
])
def test_only_internal_assigned_ready_received_orders_are_accepted(change):
    with pytest.raises(ValueError):
        project(orders=[order(**change)])


@pytest.mark.parametrize("change", [
    {"user_id": "another-merchant"},
    {"source_type": "purchase_invoice"},
    {"source_id": "different-order"},
    {"source_line_id": "different-line"},
    {"id": ""},
    {"status": "unknown"},
    {"quantity": 0},
    {"quantity": True},
    {"quantity": 1.5},
])
def test_foreign_or_corrupted_receipt_fails_closed(change):
    with pytest.raises(ValueError):
        project(receipts=[receipt(**change)])


def test_duplicate_receipts_and_orders_rejected():
    with pytest.raises(ValueError):
        project(receipts=[receipt(), receipt()])
    with pytest.raises(ValueError):
        project(orders=[order(), order()])


def test_receipts_do_not_assume_completed_inventory_or_ledger():
    value = project(receipts=[receipt(status="failed")])
    proof, rows = candidate_proof(
        OWNER, value, observed_at="2026-12-14T06:00:00+00:00"
    )
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert proof["category"] == CATEGORY
    assert rows[0]["owner_id"] == OWNER
    assert "amount" not in rows[0]


def test_empty_source_stays_partial_with_unknown_global_total():
    value = project(orders=[], receipts=[])
    assert value["findings"] == []
    assert value["count"] is None and value["coverage"] == "partial"


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.sort_spec = self.limit_spec = None
    def sort(self, spec):
        self.sort_spec = spec
        return self
    def limit(self, amount):
        self.limit_spec = amount
        return self
    async def to_list(self, amount):
        assert amount == self.limit_spec
        return self.rows[:amount]


class Collection:
    def __init__(self, rows):
        self.rows = rows
        self.query = self.fields = self.timeout = self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        self.cursor = Cursor(self.rows)
        return self.cursor


class Database:
    def __init__(self, orders, receipts):
        self.work = Collection(orders)
        self.receipts = Collection(receipts)
        self.read_collections = []
    def __getitem__(self, name):
        self.read_collections.append(name)
        if name == ORDERS:
            return self.work
        if name == RECEIPTS:
            return self.receipts
        raise AssertionError("unknown collection")


def test_collector_reads_only_owner_bound_internal_orders_and_receipts():
    db = Database([order()], [receipt()])
    value = asyncio.run(collect_saved_stock_receiving_candidates(db, OWNER))
    assert value["observed_count"] == 1
    assert value["financial_posting_performed"] is False
    assert db.read_collections == [ORDERS, RECEIPTS]
    assert db.work.query["user_id"] == OWNER
    assert db.work.query["source_type"] == SOURCE
    assert db.work.query["status"]["$in"] == [READY, RECEIVED]
    assert db.work.fields == ORDER_FIELDS
    assert "supplier_name" not in ORDER_FIELDS
    assert "assigned_employee_name" not in ORDER_FIELDS
    assert "items.product_name" not in ORDER_FIELDS
    assert db.work.timeout == 1500
    assert db.work.cursor.limit_spec == MAX_ORDERS + 1
    assert db.receipts.query["user_id"] == OWNER
    assert db.receipts.query["source_id"]["$in"] == [ORDER]
    assert db.receipts.fields == RECEIPT_FIELDS
    assert db.receipts.timeout == 1500
    assert db.receipts.cursor.limit_spec == MAX_RECEIPTS + 1


def test_empty_ready_orders_never_trigger_receipt_scan():
    db = Database([], [])
    value = asyncio.run(collect_saved_stock_receiving_candidates(db, OWNER))
    assert value["count"] is None
    assert db.read_collections == [ORDERS]


def test_truncated_order_or_receipt_source_rejected():
    db = Database([order(id="stockprep_%d" % n) for n in range(MAX_ORDERS + 1)], [])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_stock_receiving_candidates(db, OWNER))
    db = Database([order()], [receipt(id="receipt-%d" % n) for n in range(MAX_RECEIPTS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_stock_receiving_candidates(db, OWNER))


def test_invalid_owner_cannot_read_any_source():
    for owner in ("", " ", None, "x" * 257):
        db = Database([order()], [receipt()])
        with pytest.raises(ValueError):
            asyncio.run(collect_saved_stock_receiving_candidates(db, owner))
        assert db.read_collections == []


def test_large_internal_stock_receipt_backlog_fails_closed_before_cache_publishing():
    # A 200 x 100 legal source scan can exceed the monitor publisher limit.
    # Do not truncate or claim a certified count from the first 1,500 rows.
    backlog = [
        order(
            id=f"stockprep_{n}",
            reference=f"STK-20261214-{n:06X}",
            items=[{"id": f"stock_item_{n}_{i}", "quantity": 1} for i in range(MAX_ITEMS)],
        )
        for n in range(16)
    ]
    with pytest.raises(ValueError, match="publication bound"):
        project(orders=backlog, receipts=[])
