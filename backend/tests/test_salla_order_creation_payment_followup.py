"""Payment follow-up is speech from consistent Mezan source, never settlement."""
from copy import deepcopy

import pytest

from tests.test_salla_order_creation_checkout_readback import check, mezan_order


def order(state="pending"):
    value = mezan_order()
    value.payment.method = "card"
    value.payment.method_native = "mada"
    if state == "paid":
        value.status, value.status_native = "completed", "تم التنفيذ"
        value.payment.status = value.payment.collection_status = "paid"
        value.payment.paid_amount = "165.00"
    elif state == "partial":
        value.payment.collection_status = "partial"
        value.payment.paid_amount = "40.00"
    return value


@pytest.mark.parametrize("state", ["pending", "paid", "partial"])
def test_exact_created_online_order_reports_only_consistent_payment_source(state):
    source = order(state)
    original = deepcopy(vars(source.payment))
    result = check(result=source)
    assert result["salla_order_id"] == 9876
    assert result["reference_id"] == 302076044
    assert result["payment_state"] == state
    assert result["payment_state_verified"] is True
    if state != "pending":
        assert result["checkout_url"] is None
        assert result["amount_verified"] is False
    assert vars(source.payment) == original


@pytest.mark.parametrize("section,field,value", [
    ("payment", "method_native", "bank"),
    ("payment", "method", "bank_transfer"),
    ("payment", "collection_status", "unpaid"),
    ("payment", "paid_amount", "0.00"),
    ("payment", "paid_amount", "164.99"),
    ("payment", "paid_amount", "165.01"),
    ("payment", "paid_amount", None),
    ("payment", "paid_amount", float("nan")),
    ("payment", "status", "pending_payment"),
    ("payment", "status", "refunded"),
    ("payment", "status", "cancelled"),
    ("totals", "currency", "KWD"),
    ("totals", "total", "0.00"),
])
def test_incomplete_conflicting_or_bank_data_never_claims_payment(section, field, value):
    source = order("paid")
    setattr(getattr(source, section), field, value)
    result = check(result=source)
    assert result.get("payment_state_verified") is not True
    assert "payment_state" not in result
    assert result["checkout_url"] is None


def test_other_order_or_invalid_original_proof_cannot_reveal_payment():
    source = order("paid")
    source.order_id = "9999"
    assert "payment_state" not in check(result=source)
    source.order_id = "9876"
    assert "payment_state" not in check(result=source, confirmation_message_id=999)


def test_link_exists_or_customer_says_paid_does_not_change_payment_evidence():
    source = order("pending")
    source.customer_says_paid = True
    source.customer_clicked_checkout = True
    assert source.payment.checkout_url
    result = check(result=source)
    assert result["payment_state"] == "pending"
    assert source.payment.paid_amount == 0.0
