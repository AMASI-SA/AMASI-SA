"""Supplier completed/prepared status must not be mistaken for receipt proof."""
import pytest

from operational_monitor_supplier_receipts import supplier_receipt_gaps


def item(**kw):
    return {"owner_id": "amasi", "order_id": "o1", "item_id": "i1",
            "supplier_id": "s1", "required_quantity": 3,
            "status": "completed", **kw}


def receipt(received_quantity=3, receipt_id="r1", **kw):
    return {"owner_id": "amasi", "order_id": "o1", "item_id": "i1",
            "supplier_id": "s1", "received_quantity": received_quantity,
            "receipt_id": receipt_id, "state": "posted", **kw}


def check(items, receipts=(), complete=True):
    return supplier_receipt_gaps(items, receipts, owner_id="amasi",
                                 receipt_inventory_complete=complete)


def test_completed_without_receipt_is_visible():
    result = check([item()])
    assert result["findings"][0]["status"] == "not_received"
    assert result["findings"][0]["missing_quantity"] == 3


def test_partial_receipt_reports_exact_missing_quantity():
    assert check([item()], [receipt(1)])["findings"][0]["missing_quantity"] == 2


def test_full_receipt_clears_finding():
    assert check([item()], [receipt()])["findings"] == []


def test_partial_source_coverage_is_review_not_proven_absence():
    assert check([item()], complete=False)["findings"][0]["status"] == "needs_review"


def test_supplier_receipt_for_different_item_does_not_clear():
    other = receipt()
    other["item_id"] = "i2"
    assert check([item()], [other])["findings"][0]["status"] == "not_received"


def test_preparation_in_progress_is_not_false_missing():
    entry = item()
    entry["status"] = "in_progress"
    assert check([entry])["findings"] == []


def test_duplicate_inventory_receipt_is_rejected():
    with pytest.raises(ValueError):
        check([item()], [receipt(), receipt()])


def test_different_owner_receipt_is_rejected():
    entry = receipt()
    entry["owner_id"] = "another-merchant"
    with pytest.raises(ValueError):
        check([item()], [entry])


def test_over_received_quantity_needs_review():
    assert check([item()], [receipt(4)])["findings"][0]["reason"] == "supplier_receipt_exceeds_required_quantity"


def test_receipt_must_be_posted_not_a_preparation_marker():
    entry = receipt()
    entry["state"] = "pending"
    assert check([item()], [entry])["findings"][0]["status"] == "not_received"


from operational_monitor_supplier_receipts import supplier_receipt_gaps_from_mezan_stock_preparation


def native_order(status="ready_for_receipt"):
    return {"user_id": "amasi", "id": "stockprep_1", "supplier_id": "s1",
            "status": status, "items": [{"id": "line1", "quantity": 3}]}


def native_receipt(quantity=3, status="posted"):
    return {"user_id": "amasi", "id": "receipt1",
            "source_type": "stock_preparation_order",
            "source_id": "stockprep_1", "source_line_id": "line1",
            "quantity": quantity, "status": status}


def test_real_mezan_ready_for_receipt_status_without_receipt_is_detected():
    result = supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order()], [], merchant_id="amasi",
        orders_complete=True, receipts_complete=True)
    assert result["findings"][0]["status"] == "not_received"
    assert result["findings"][0]["missing_quantity"] == 3


def test_real_mezan_inventory_receipt_clears_preparation_gap():
    assert supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order()], [native_receipt()], merchant_id="amasi",
        orders_complete=True, receipts_complete=True)["findings"] == []


def test_real_mezan_partial_receipt_reports_supplier_quantity_gap():
    result = supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order()], [native_receipt(1)], merchant_id="amasi",
        orders_complete=True, receipts_complete=True)
    assert result["findings"][0]["missing_quantity"] == 2


def test_real_mezan_incomplete_source_inventory_never_proves_missing():
    result = supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order()], [], merchant_id="amasi",
        orders_complete=False, receipts_complete=True)
    assert result["findings"][0]["status"] == "needs_review"


def test_real_mezan_pending_inventory_receipt_not_a_posted_receipt():
    result = supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order()], [native_receipt(status="pending")],
        merchant_id="amasi", orders_complete=True, receipts_complete=True)
    assert result["findings"][0]["status"] == "not_received"


def test_real_mezan_stock_receipt_other_supplier_batch_does_not_clear():
    other = native_receipt()
    other["source_id"] = "stockprep_other"
    result = supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order()], [other], merchant_id="amasi",
        orders_complete=True, receipts_complete=True)
    assert result["findings"][0]["status"] == "not_received"


def test_real_mezan_malformed_receipt_identity_fails_closed():
    bad = native_receipt()
    bad["id"] = None
    with pytest.raises(ValueError):
        supplier_receipt_gaps_from_mezan_stock_preparation(
            [native_order()], [bad], merchant_id="amasi",
            orders_complete=True, receipts_complete=True)


def test_native_received_status_without_inventory_receipt_is_still_visible():
    result = supplier_receipt_gaps_from_mezan_stock_preparation(
        [native_order(status="received")], [], merchant_id="amasi",
        orders_complete=True, receipts_complete=True)
    assert result["findings"][0]["status"] == "not_received"
