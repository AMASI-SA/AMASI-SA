"""Canceling a sale cannot reopen an already recorded native delivery fee."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_workspace_order_issues import review_groups
from test_operational_balance_delivery_cutover import fee_total
from test_operational_balance_delivery_start_rule import undated
from test_operational_balance_retained_delivery_integration import calculate, november_order


def native_delivery(*, dated=True):
    data = november_order(undated("native_driver", cash_proof=True), dated=dated)
    data["unified_orders"][0]["raw_by_source"]["salla_direct"]["shipping"].update(
        company_code="mandoob_riyadh", company="مندوب الرياض")
    data["store_delivery_collections"][0]["collected_at"] = "2026-11-04T12:00:00+00:00"
    return data


def cancel(data, mode):
    data["unified_orders"][0]["raw_by_source"]["salla_direct"]["status"] = "canceled"
    assignment = data["store_delivery_assignments"][0]
    if mode == "inactive":
        assignment["active"] = False
    elif mode == "canceled":
        assignment.update(active=False, status="canceled")
    elif mode == "removed":
        data["store_delivery_assignments"] = []


def driver_reviews(state):
    groups = review_groups(state, {("store_driver", "driver"): "Synthetic driver"}, False)
    return groups["parties"][0]["pending_order_details"]


@pytest.mark.parametrize("dated", [True, False])
@pytest.mark.parametrize("mode", ["kept", "inactive", "canceled", "removed"])
def test_booked_native_fee_does_not_reopen_after_cancellation(dated, mode):
    data = native_delivery(dated=dated)
    original = calculate(data)
    assert fee_total(original) == 10
    original["movements"] = [{"id": "fee-payment", "kind": "payment", "direction": "outgoing",
        "party_type": "store_driver", "party_id": "driver", "currency": "SAR", "amount": "10.00",
        "allocations": [{"obligation_id": "shipping:100:base_shipping", "amount": "10.00"}]}]
    cancel(data, mode)
    untouched = deepcopy((data, original))
    result = calculate(data, original)
    assert driver_reviews(result) == []
    assert fee_total(result) == 10
    assert result["engine"]["obligations"]["shipping:100:base_shipping"] == original["engine"]["obligations"]["shipping:100:base_shipping"]
    assert result["engine"]["facts"] == original["engine"]["facts"]
    assert result["movements"] == original["movements"] and result["openings"] == original["openings"]
    assert (data, original) == untouched
    repeated = calculate(data, result)
    assert repeated["engine"]["facts"] == result["engine"]["facts"]
    assert repeated["engine"]["obligations"] == result["engine"]["obligations"]
    assert driver_reviews(repeated) == []


@pytest.mark.parametrize("mode", ["kept", "inactive", "canceled", "removed"])
def test_canceled_before_delivery_has_no_native_fee_or_driver_action(mode):
    data = native_delivery(dated=False)
    data["store_delivery_assignments"][0]["status"] = "out_for_delivery"
    data["store_delivery_driver_earnings"] = []
    data["store_delivery_collections"] = []
    cancel(data, mode)
    result = calculate(data)
    assert fee_total(result) == 0 and driver_reviews(result) == []
    assert not result["movements"]


@pytest.mark.parametrize("fault", ["unconfirmed", "fee_fact", "earning_proof", "party", "currency",
    "current_earning_amount", "current_assignment_order", "duplicate_positive", "expected",
    "business_date_missing", "business_date_before_opening", "business_date_mismatch", "payment_total",
    "payment_party", "payment_currency", "payment_overallocation", "payment_fee", "partial_settlement",
    "kind_transfer", "kind_correction", "kind_wallet_funding", "kind_unknown", "payment_account_scope"])
def test_cancellation_cannot_hide_a_real_recorded_fee_conflict(fault):
    data = native_delivery()
    prior = calculate(data)
    fee = prior["engine"]["obligations"]["shipping:100:base_shipping"]
    if fault == "unconfirmed": fee["confirmed"] = "0.00"
    elif fault == "fee_fact": prior["engine"]["facts"]["shipping:100:base_shipping"]["cost"] = "11.00"
    elif fault == "earning_proof": prior["engine"]["facts"].pop("native_driver_earning:100")
    elif fault == "party": fee["party_id"] = "other-driver"
    elif fault == "currency": fee["currency"] = "USD"
    elif fault == "current_earning_amount": data["store_delivery_driver_earnings"][0]["amount"] = "11.00"
    elif fault == "current_assignment_order": data["store_delivery_assignments"][0]["order_id"] = "other-order"
    elif fault == "duplicate_positive":
        prior["engine"]["obligations"]["shipping:100"] = {**fee, "id": "shipping:100"}
    elif fault == "expected": fee["expected"] = "999.00"
    elif fault == "business_date_missing": fee.pop("business_date")
    elif fault == "business_date_before_opening": fee["business_date"] = "2026-06-30"
    elif fault == "business_date_mismatch": fee["business_date"] = "2026-11-03"
    else:
        payment = {"id": "bad-payment", "kind": "payment", "direction": "outgoing",
            "party_type": "store_driver", "party_id": "driver", "currency": "SAR", "amount": "10.00",
            "allocations": [{"obligation_id": "shipping:100:base_shipping", "amount": "10.00"}]}
        if fault == "payment_total": payment["allocations"][0]["amount"] = "11.00"
        elif fault == "payment_party": payment["party_id"] = "other-driver"
        elif fault == "payment_currency": payment["currency"] = "USD"
        elif fault == "payment_fee": payment["actual_fee_amount"] = "1.00"
        elif fault == "payment_account_scope": payment["settlement_scope"] = "account"
        elif fault == "partial_settlement": payment.update(kind="settlement", amount="20.00")
        elif fault.startswith("kind_"): payment["kind"] = fault.removeprefix("kind_")
        else:
            payment["amount"] = payment["allocations"][0]["amount"] = "20.00"
        prior["movements"] = [payment]
    cancel(data, "inactive")
    before = deepcopy((prior, data))
    result = calculate(data, prior)
    assert driver_reviews(result)
    assert result["movements"] == prior["movements"] and result["openings"] == prior["openings"]
    assert (prior, data) == before


@pytest.mark.parametrize("dated", [True, False])
@pytest.mark.parametrize("kind", ["settlement", "collection", "refund"])
def test_saved_cash_allocation_kinds_keep_the_same_recorded_fee(kind, dated):
    # The original Movement writer accepts these allocated cash kinds; transfer,
    # correction and wallet funding have separate scopes and cannot pay a driver fee.
    data = native_delivery(dated=dated)
    prior = calculate(data)
    prior["movements"] = [{"id": "original-cash-allocation", "kind": kind, "direction": "outgoing",
        "party_type": "store_driver", "party_id": "driver", "currency": "SAR", "amount": "10.00",
        "actual_fee_amount": "0.00",
        "allocations": [{"obligation_id": "shipping:100:base_shipping", "amount": "10.00"}]}]
    cancel(data, "inactive")
    before = deepcopy((prior, data))
    result = calculate(data, prior)
    assert driver_reviews(result) == []
    assert fee_total(result) == 10
    assert result["engine"]["facts"] == prior["engine"]["facts"]
    assert result["engine"]["obligations"]["shipping:100:base_shipping"] == prior["engine"]["obligations"]["shipping:100:base_shipping"]
    assert result["movements"] == prior["movements"] and result["openings"] == prior["openings"]
    assert (prior, data) == before


@pytest.mark.parametrize("dated", [True, False])
def test_payment_remainder_stays_on_account_after_canceled_native_delivery(dated):
    from test_operational_driver_pending_receipts import driver
    data = native_delivery(dated=dated)
    prior = calculate(data)
    receivable = Decimal(driver(prior)["outstanding_receivable"])
    prior["movements"] = [{"id": "fee-and-advance", "kind": "payment", "direction": "outgoing",
        "party_type": "store_driver", "party_id": "driver", "currency": "SAR", "amount": "20.00",
        "allocations": [{"obligation_id": "shipping:100:base_shipping", "amount": "10.00"}]}]
    cancel(data, "inactive")
    before = deepcopy((prior, data))
    result = calculate(data, prior)
    assert driver_reviews(result) == []
    assert driver(result)["outstanding_payable"] == "0.00"
    assert Decimal(driver(result)["outstanding_receivable"]) == receivable + Decimal("10.00")
    assert result["engine"]["obligations"]["shipping:100:base_shipping"] == prior["engine"]["obligations"]["shipping:100:base_shipping"]
    assert result["engine"]["facts"] == prior["engine"]["facts"]
    assert result["movements"] == prior["movements"] and result["openings"] == prior["openings"]
    assert (prior, data) == before


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_canceled_sale_keeps_independent_unapproved_collection_responsibility(method):
    from test_operational_driver_pending_receipts import receipt_data, driver
    data = november_order(receipt_data(method), dated=True)
    data["store_delivery_collections"][0]["collected_at"] = "2026-11-04T12:00:00+00:00"
    data["store_delivery_payment_reviews"][0]["submitted_at"] = "2026-11-04T12:00:00+00:00"
    prior = calculate(data)
    assert driver(prior)["pending_noncash_receivable"] == "200.00"
    cancel(data, "inactive")
    before = deepcopy((prior, data))
    result = calculate(data, prior)
    assert fee_total(result) == 10
    assert any(row["code"] == "operational_driver_responsibility_conflict"
               for row in result["engine"]["issues"])
    assert not any(row["code"].startswith("driver_fee_") for row in result["engine"]["issues"])
    assert driver(result)["pending_noncash_receivable"] == "200.00"
    assert result["engine"]["obligations"].get("cod:100") == prior["engine"]["obligations"].get("cod:100")
    assert result["engine"]["obligations"]["cod:100"]["customer_outstanding"] == "200"
    assert result["movements"] == prior["movements"] == []
    assert result["engine"]["facts"] == prior["engine"]["facts"]
    assert (prior, data) == before
