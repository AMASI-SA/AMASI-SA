"""Guard same-order partial-refund rows without merging distinct executions."""
from copy import deepcopy
from datetime import date

import pytest

from operational_monitor_provider_receipt_settlement import _lines


def _pair(ident, amount):
    row = {
        "id": f"row:{ident}", "row_fingerprint": ident,
        "order_number": "8101", "event_type": "refund", "blockers": [],
        "native_currency": "SAR", "event_date": "2026-10-05",
        "provider_order_id": "HIDDEN-8101", "transferred_amount": str(-amount),
        "fee_net": "0", "fee_vat": "0", "principal_amount": str(amount),
    }
    entry = {
        "id": ident, "order_number": "8101", "event_type": "refund",
        "settlement_reference": "STMT-1", "provider": "tamara",
        "event_date": "2026-10-05", "settlement_date": "2026-10-06",
        "actual_net_amount": str(-amount), "actual_payment_fee": "0",
        "actual_payment_vat": "0", "actual_refund_amount": "0",
        "actual_partial_refund_amount": str(amount), "actual_gross_amount": "115",
        "tamara_order_id": "HIDDEN-8101",
    }
    return row, entry


def test_distinct_equal_partial_refunds_of_one_order_remain_separate():
    a, b = _pair("refund-event-A", 10), _pair("refund-event-B", 10)
    sales, totals = _lines([a[0], b[0]], [a[1], b[1]], "tamara",
                           "STMT-1", date(2026, 10, 6))
    assert sales == {}
    assert totals["refund_partial"] == 20


@pytest.mark.parametrize("fault", ["duplicate_id", "over_refund"])
def test_same_order_rows_with_duplicate_identity_or_excess_require_review(fault):
    amount = 10 if fault == "duplicate_id" else 60
    a, b = _pair("refund-event-A", amount), _pair("refund-event-B", amount)
    if fault == "duplicate_id":
        b = (dict(b[0], id="row:refund-event-A"), b[1])
    with pytest.raises(Exception):
        _lines([a[0], b[0]], [a[1], b[1]], "tamara",
               "STMT-1", date(2026, 10, 6))
