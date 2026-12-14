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


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_actual_native_request_decision_and_refresh_keep_one_operational_account(monkeypatch, decision):
    from fastapi import FastAPI, HTTPException
    from httpx import ASGITransport, AsyncClient
    import store_delivery_settlement_routes as staff_routes
    import store_delivery_driver_app_routes as driver_routes
    from operational_balance_store import STATES, read
    from operational_balance_service import refresh
    from test_operational_balance_driver_direct_cash import seed
    from test_operational_balance_integration import run
    monkeypatch.setattr(staff_routes, "_now", lambda: NOW)
    monkeypatch.setattr(driver_routes, "_now", lambda: NOW)
    async def scenario(db):
        await seed(db)
        await db.store_drivers.insert_one({"id": "driver", "user_id": "owner", "status": "active",
            "name": "Synthetic driver", "account_user_id": "driver-user"})
        await db.accounts.insert_one({"id": "native-bank", "user_id": "owner", "status": "active",
                                      "name": "Synthetic native bank", "account_type": "bank", "balance": 1000})
        await refresh(db, "owner", clock=NOW)
        async def owner():
            return {"id": "owner", "role": "owner"}
        async def driver():
            return {"id": "driver-user", "created_by": "owner", "role": "store_driver", "_session_client": "amasi_mobile"}
        app = FastAPI()
        app.include_router(staff_routes.make_store_delivery_settlement_router(db, owner))
        app.include_router(driver_routes.make_store_delivery_driver_app_router(db, driver))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
            response = await client.post("/store-delivery/settlements/driver/driver/earning-payment",
                                         json={"amount": 3, "account_id": "native-bank"})
            assert response.status_code == 201, response.text
            request = response.json()
            assert request["summary"]["delivery_earnings_due"] == 20
            assert request["summary"]["pending_earning_payment"] == 3
            pending = await refresh(db, "owner", clock=NOW)
            assert pending["movements"] == []
            assert pending["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "20.00"
            response = await client.post("/store-delivery/app/settlements/" + request["settlement"]["id"] + "/decision",
                                         json={"decision": decision, "reason": "synthetic decision"})
            assert response.status_code == 200, response.text
        if decision == "approved":
            with pytest.raises(HTTPException) as error:
                await staff_routes._totals(db, "owner", "driver")
            assert error.value.status_code == 409
        result = await refresh(db, "owner", clock=NOW)
        expected_paid = 3 if decision == "approved" else 0
        assert len(result["movements"]) == (1 if decision == "approved" else 0)
        assert (await staff_routes._totals(db, "owner", "driver"))["delivery_earnings_paid"] == expected_paid
        assert (await staff_routes._totals(db, "owner", "driver"))["net_due_from_driver"] == 180 + expected_paid
        next_result = await refresh(db, "owner", clock=NOW)
        assert next_result["movements"] == result["movements"]
        assert next_result["engine"]["obligations"] == result["engine"]["obligations"]
        assert (await db.accounts.find_one({"id": "native-bank"}))["balance"] == 1000
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.accounting_general_ledger_v2.count_documents({}) == 0
    run(scenario)
