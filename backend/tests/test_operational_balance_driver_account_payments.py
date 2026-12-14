"""Account cash and a delivery's gross fee are independent financial facts."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_balance_service import report
from test_operational_balance_verified_shipping_fees import calculated, fixture, review
from test_operational_balance_delivery_cutover import active, fee_total, START, NOW, DELIVERED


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


def test_all_drivers_accrue_their_own_fees_and_cash_once_in_the_header_and_period_ledger():
    from operational_balance_access import AccessPolicy
    from operational_balance_workspace import _balance, ledger_items
    from operational_workspace_projection import statement

    data, prior = fixture(), active()
    original = deepcopy(data)
    prior["openings"], prior["movements"] = {}, []
    collections = ("unified_orders", "store_delivery_assignments", "store_delivery_driver_earnings",
                   "store_delivery_collections")
    for name in collections:
        data[name] = []
    for index in range(6):
        driver = "synthetic-driver-" + str(index)
        identities = {"driver": driver, "100": "synthetic-order-" + str(index),
                      "10": "SYNTH-" + str(index), "assignment": "assignment-" + str(index),
                      "earned-one": "earning-" + str(index), "collection": "collection-" + str(index)}
        def clone(value, key=None):
            if isinstance(value, dict):
                return {k: clone(v, k) for k, v in value.items()}
            if isinstance(value, list):
                return [clone(v) for v in value]
            if key in {"id", "order_id", "order_number", "reference_id", "driver_id", "assignment_id"}:
                return identities.get(value, value)
            return value
        for name in collections:
            data[name].extend(clone(original[name]))
        data["store_delivery_assignments"][-1]["delivery_fee_snapshot"] = 10 + index
        data["store_delivery_driver_earnings"][-1]["amount"] = str(10 + index)
        prior["movements"].append(payment(id="payment-" + str(index), party_id=driver,
                                            amount=str(3 + 2 * index)))
    before = deepcopy(prior)
    result = calculated(data, prior)
    assert fee_total(result) == 75  # 10 + 11 + 12 + 13 + 14 + 15.
    assert not review(result)
    computed = report(result)
    from operational_driver_account_read import project_accounts
    result["revision"] = 1
    result["engine"]["as_of"] = NOW
    common = project_accounts(result)["drivers"]
    for index in range(6):
        identity = "synthetic-driver-" + str(index)
        party = next(p for p in computed["parties"] if p["party_type"] == "store_driver" and p["party_id"] == identity)
        assert Decimal(party["outstanding_receivable"]) - Decimal(party["outstanding_payable"]) == 193 + index
        assert common[identity]["delivery_earnings_total"] == 10 + index
        assert common[identity]["delivery_earnings_paid"] == 3 + 2 * index
        assert common[identity]["cod_cash_custody"] == 200
        assert common[identity]["net_due_from_driver"] == 193 + index
        resource = {"kind": "store_driver", "id": identity, "name": identity, "currency": "SAR",
                    "access": {"movements": "all", "balance": True, "report": True, "print": True},
                    "balance": _balance(party, "store_driver")}
        policy = AccessPolicy({"id": "owner"}, "owner", True, True, 1, (), [])
        rows = ledger_items(result, computed, resource, policy)
        body = statement(resource, rows, date_from="2026-10-05", date_to="2026-10-07",
                         actor={"id": "owner"}, generated_at=NOW, purpose="view", started_at=START)
        assert len(body["items"]) == 3  # Fee, cash responsibility, and the separate payment.
        assert body["closing_balance"] == body["items"][-1]["balance_after"] == format(Decimal(-193 - index), ".2f")
        fees = [r for r in body["items"] if r.get("side") == "for_party"]
        assert len(fees) == 1 and fees[0]["business_date"] == "2026-10-06"
    assert result["movements"] == before["movements"] and result["openings"] == before["openings"]
    assert prior == before
    assert calculated(data, result) == result


@pytest.mark.parametrize("status", ["cancelled", "pending", "processing"])
def test_uncompleted_assignment_does_not_earn_a_fee_despite_an_account_payment(status):
    data, prior = fixture(), active()
    data["store_delivery_assignments"][0]["status"] = status
    data["store_delivery_assignments"][0].pop("delivered_at")
    data["store_delivery_driver_earnings"] = []
    source = data["unified_orders"][0]["raw_by_source"]["salla_direct"]
    source["status"] = status
    prior["movements"] = [payment()]
    assert fee_total(calculated(data, prior)) == 0
