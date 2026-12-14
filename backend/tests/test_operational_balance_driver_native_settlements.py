"""Approved native driver settlements must enter the same account exactly once."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_balance_service import report
from test_operational_balance_driver_account_payments import payment
from test_operational_balance_verified_shipping_fees import fixture, calculated, review
from test_operational_balance_delivery_cutover import active, fee_total, START, NOW
from test_operational_balance_sources import row


def settled(kind="earning_payment", **patch):
    cod, fee, cash = {"earning_payment": ("0.00", "3.00", "3.00"),
                      "cod_remittance": ("50.00", "0.00", "50.00"),
                      "net_settlement": ("43.00", "3.00", "40.00")}[kind]
    values = dict(id="synthetic-native-settlement", driver_id="driver", settlement_type=kind,
        status="posted", posting_scope="operational_balance", currency="SAR", amount=cash,
        cod_settled_amount=cod, delivery_fee_settled_amount=fee,
        earning_offset=fee if kind == "net_settlement" else "0.00",
        financial_source="store_delivery_operational", accounting_status="operational_only",
        financial_handoff_status="pending_mz2_driver_balance_link", created_at=START,
        posted_at=NOW, driver_decision="approved", driver_decision_by="driver", driver_decision_at=NOW)
    values.update(patch)
    return row(**values)


@pytest.mark.parametrize("kind,net,legs", [
    ("earning_payment", "233.00", 1), ("cod_remittance", "180.00", 1), ("net_settlement", "190.00", 2),
])
def test_approved_native_settlement_and_gross_fee_reconcile_once_without_bank_posting(kind, net, legs):
    data, prior = fixture(), active()
    data["store_delivery_driver_settlements"] = [settled(kind)]
    before_data, before_state = deepcopy(data), deepcopy(prior)
    result = calculated(data, prior)
    assert fee_total(result) == 10
    assert not review(result)
    assert len(result["movements"]) == legs
    assert all(m.get("native_driver_settlement_id") == "synthetic-native-settlement" for m in result["movements"])
    assert all(not m.get("bank_id") for m in result["movements"])
    driver = next(r for r in report(result)["parties"] if r["party_type"] == "store_driver")
    assert Decimal(driver["outstanding_receivable"]) - Decimal(driver["outstanding_payable"]) == Decimal(net)
    assert calculated(data, result) == result
    assert data == before_data and prior == before_state


def test_equal_independent_manual_and_native_payments_both_count_once():
    data, prior = fixture(), active()
    prior["movements"] = [payment()]
    data["store_delivery_driver_settlements"] = [settled()]
    result = calculated(data, prior)
    assert fee_total(result) == 10
    assert len(result["movements"]) == 2
    assert result["movements"][0] == prior["movements"][0]
    assert sum(Decimal(m["amount"]) for m in result["movements"]) == 6
    assert calculated(data, result) == result


def test_complete_pending_native_payment_reserves_cash_without_freezing_new_earnings():
    data = fixture()
    data["store_delivery_driver_settlements"] = [settled(status="pending_driver_confirmation",
        posted_at=None, driver_decision=None, driver_decision_by=None, driver_decision_at=None)]
    result = calculated(data)
    assert fee_total(result) == 10 and not review(result)
    assert result["movements"] == []


@pytest.mark.parametrize("patch", [
    {"user_id": "other-owner"}, {"currency": "KWD"}, {"driver_decision_by": "other-driver"},
    {"driver_decision_at": START}, {"cod_settled_amount": "1.00"}, {"earning_offset": "1.00"},
    {"amount": "3.001"}, {"amount": True}, {"financial_source": "untrusted"},
    {"ledger_txn_group_id": "already-accounted"}, {"financial_handoff_status": "synced"},
])
def test_incomplete_or_foreign_native_settlement_never_creates_a_canonical_payment(patch):
    data = fixture()
    data["store_delivery_driver_settlements"] = [settled(**patch)]
    assert calculated(data)["movements"] == []


def test_native_settlement_recovery_proof_covers_original_approval_date_and_every_leg():
    from operational_balance_recovery_proof import build_recovery_proof
    from operational_balance_sources import collect_sources
    from operational_balance_engine import reconcile
    from test_operational_balance_sources import HardBoundaryDB, run
    data, prior = fixture(), active()
    prior["revision"] = 1
    data["store_delivery_driver_settlements"] = [settled("net_settlement")]
    sources = run(collect_sources(HardBoundaryDB(data), "owner", START, NOW, operational_state=prior))
    result = reconcile(prior, sources, NOW)
    proof = build_recovery_proof(prior, result, sources, NOW)
    assert proof["new_automatic_movement_count"] == 2
    assert proof["original_dates_verified"] is True
    assert proof["complete"] is True
    assert report(result)["summary"]["actual_liquidity"] == report(prior)["summary"]["actual_liquidity"]


@pytest.mark.parametrize("damage", ["amount", "duplicate", "missing_leg"])
def test_saved_native_link_is_not_replayed_over_changed_or_missing_money(damage):
    data = fixture()
    data["store_delivery_driver_settlements"] = [settled("net_settlement")]
    before = calculated(data)
    if damage == "amount":
        data["store_delivery_driver_settlements"][0].update(amount="41.00", cod_settled_amount="44.00")
    elif damage == "duplicate":
        before["movements"].append(deepcopy(before["movements"][0]))
    else:
        before["movements"].pop()
    original = deepcopy(before["movements"])
    after = calculated(data, before)
    assert after["movements"] == original
    assert any(r["code"] == "operational_driver_settlement_conflict" for r in after["engine"]["issues"])
