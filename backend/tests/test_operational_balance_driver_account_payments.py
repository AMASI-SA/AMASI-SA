"""Account cash and a delivery's gross fee are independent financial facts."""
from copy import deepcopy

import pytest

from operational_balance_service import report
from test_operational_balance_verified_shipping_fees import calculated, fixture, review
from test_operational_balance_delivery_cutover import active, fee_total, START, NOW


def payment(**patch):
    return {"id": "synthetic-account-payment", "party_type": "store_driver", "party_id": "driver",
            "currency": "SAR", "direction": "outgoing", "kind": "payment", "amount": "3.00",
            "settlement_scope": "account", "allocations": [], "actual_fee_amount": "0.00",
            "bank_id": "synthetic-bank", "bank_kind": "bank", "occurred_at": NOW, **patch}


@pytest.mark.parametrize("paid_at", [START, NOW])
def test_account_payment_does_not_freeze_a_verified_native_delivery_fee(paid_at):
    data, prior = fixture(), active()
    prior["movements"] = [payment(occurred_at=paid_at)]
    before = deepcopy(prior)
    result = calculated(data, prior)
    assert fee_total(result) == 10
    assert review(result) == []
    driver = next(p for p in report(result)["parties"] if p["party_type"] == "store_driver")
    # Opening 40 + cash custody 200 + payment 3 - delivery fee 10.
    assert float(driver["outstanding_receivable"]) - float(driver["outstanding_payable"]) == 233
    assert result["movements"] == before["movements"]
    assert result["openings"] == before["openings"]
    assert prior == before
    assert calculated(data, result) == result


@pytest.mark.parametrize("patch", [
    {"settlement_scope": None}, {"settlement_scope": "payable"},
    {"order_id": "100"}, {"obligation_id": "shipping:100:base_shipping"},
])
def test_ambiguous_or_order_linked_payment_still_requires_matching(patch):
    prior = active()
    prior["movements"] = [payment(**patch)]
    result = calculated(fixture(), prior)
    assert fee_total(result) == 0
    assert review(result)[0]["reason"] == "driver_fee_payout_review_required"


def test_account_payment_keeps_a_previous_fee_and_does_not_duplicate_it():
    data = fixture()
    prior = calculated(data)
    saved = deepcopy(prior["engine"]["obligations"])
    prior["movements"] = [payment()]
    again = calculated(data, prior)
    assert not review(again)
    assert again["engine"]["obligations"] == saved
    assert again["movements"] == prior["movements"]
    assert calculated(data, again) == again
