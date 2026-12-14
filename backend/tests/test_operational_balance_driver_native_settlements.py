"""Approved native driver settlements must enter the same account exactly once."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_balance_service import report
from test_operational_balance_driver_account_payments import payment
from test_operational_balance_verified_shipping_fees import fixture as fee_fixture, calculated, review
from test_operational_balance_delivery_cutover import active, fee_total, START, NOW
from test_operational_balance_sources import row


def fixture():
    data = fee_fixture()
    data["mz2_financial_accounts"] = [row(id="bank", name="Synthetic bank", account_type="bank", currency="SAR", status="active")]
    return data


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
        created_by="owner", account_id="bank", operational_account_snapshot={
            "schema": "operational-driver-cash-source-v1", "owner_id": "owner", "id": "bank",
            "kind": "bank", "currency": "SAR", "name": "Synthetic bank", "actor_id": "owner",
            "validated_at": START, "revision": 1},
        posted_at=NOW, driver_decision="approved", driver_decision_by="driver", driver_decision_at=NOW)
    values.update(patch)
    return row(**values)


@pytest.mark.parametrize("kind,net,legs", [
    ("earning_payment", "233.00", 1), ("cod_remittance", "180.00", 1), ("net_settlement", "190.00", 2),
])
def test_approved_native_settlement_updates_driver_and_exact_cash_counterpart_once(kind, net, legs):
    data, prior = fixture(), active()
    data["store_delivery_driver_settlements"] = [settled(kind)]
    before_data, before_state = deepcopy(data), deepcopy(prior)
    result = calculated(data, prior)
    assert fee_total(result) == 10
    assert not review(result)
    assert len(result["movements"]) == legs
    assert all(m.get("native_driver_settlement_id") == "synthetic-native-settlement" for m in result["movements"])
    cash_legs = [m for m in result["movements"] if m.get("bank_id")]
    assert len(cash_legs) == 1
    assert cash_legs[0]["bank_id"] == "bank"
    expected_cash = {"earning_payment": "-3.00", "cod_remittance": "50.00", "net_settlement": "40.00"}[kind]
    bank = next(r for r in report(result)["parties"] if r["party_type"] == "bank")
    assert bank["actual"] == expected_cash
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
    baseline = report(calculated(fixture(), prior))["summary"]
    actual = report(result)["summary"]
    assert Decimal(actual["actual_liquidity"]) - Decimal(baseline["actual_liquidity"]) == 40
    assert (Decimal(actual["actual_liquidity"]) + Decimal(actual["receivable"]) - Decimal(actual["payable"]) == (
        Decimal(baseline["actual_liquidity"]) + Decimal(baseline["receivable"]) - Decimal(baseline["payable"])))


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
@pytest.mark.parametrize("kind,account_id", [("earning_payment", "account:native-bank"),
    ("cod_remittance", "cash"), ("net_settlement", "bank")])
def test_actual_native_request_decision_and_refresh_keep_one_operational_account(monkeypatch, decision, kind, account_id):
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
                                      "name": "Synthetic native bank", "account_type": "bank", "currency": "SAR", "balance": 1000})
        await refresh(db, "owner", clock=NOW)
        async def owner():
            return {"id": "owner", "role": "owner"}
        async def driver():
            return {"id": "driver-user", "created_by": "owner", "role": "store_driver", "_session_client": "amasi_mobile"}
        app = FastAPI()
        app.include_router(staff_routes.make_store_delivery_settlement_router(db, owner))
        app.include_router(driver_routes.make_store_delivery_driver_app_router(db, driver))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
            payload = {"amount": {"earning_payment": 3, "cod_remittance": 50, "net_settlement": 40}[kind],
                       "account_id": account_id}
            if kind == "net_settlement":
                payload["earning_offset"] = 3
            response = await client.post("/store-delivery/settlements/driver/driver/" + kind.replace("_", "-"), json=payload)
            assert response.status_code == 201, response.text
            request = response.json()
            assert request["summary"]["delivery_earnings_due"] == 20
            assert request["summary"]["pending_earning_payment"] == (0 if kind == "cod_remittance" else 3)
            pending = await refresh(db, "owner", clock=NOW)
            assert pending["movements"] == []
            assert pending["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "20.00"
            response = await client.post("/store-delivery/app/settlements/" + request["settlement"]["id"] + "/decision",
                                         json={"decision": decision, "reason": "synthetic decision"})
            assert response.status_code == 200, response.text
            repeated = await client.post("/store-delivery/app/settlements/" + request["settlement"]["id"] + "/decision",
                                         json={"decision": decision, "reason": "synthetic decision"})
            assert repeated.status_code == 409
        if decision == "approved":
            with pytest.raises(HTTPException) as error:
                await staff_routes._totals(db, "owner", "driver")
            assert error.value.status_code == 409
        result = await refresh(db, "owner", clock=NOW)
        expected_paid = 3 if decision == "approved" and kind != "cod_remittance" else 0
        expected_remitted = {"earning_payment": 0, "cod_remittance": 50, "net_settlement": 43}[kind] if decision == "approved" else 0
        assert len(result["movements"]) == ((2 if kind == "net_settlement" else 1) if decision == "approved" else 0)
        assert (await staff_routes._totals(db, "owner", "driver"))["delivery_earnings_paid"] == expected_paid
        assert (await staff_routes._totals(db, "owner", "driver"))["net_due_from_driver"] == 180 + expected_paid - expected_remitted
        next_result = await refresh(db, "owner", clock=NOW)
        assert next_result["movements"] == result["movements"]
        assert next_result["engine"]["obligations"] == result["engine"]["obligations"]
        accounts = [r for r in report(result)["parties"] if r["party_type"] in {"bank", "cash"}]
        expected_cash = (payload["amount"] * (-1 if kind == "earning_payment" else 1)) if decision == "approved" else 0
        assert sum(Decimal(r["actual"]) for r in accounts) == expected_cash
        assert (await db.accounts.find_one({"id": "native-bank"}))["balance"] == 1000
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.accounting_general_ledger_v2.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("damage", ["legacy", "wrong_id", "other_owner", "source_missing", "reserved_wallet"])
def test_cash_settlement_without_an_exact_usable_canonical_source_stays_under_review(damage):
    data, prior = fixture(), active()
    record = settled()
    if damage == "legacy":
        record.pop("operational_account_snapshot")
    elif damage == "wrong_id":
        record["account_id"] = "another-bank"
    elif damage == "other_owner":
        record["operational_account_snapshot"]["owner_id"] = "another-owner"
    elif damage == "source_missing":
        data["mz2_financial_accounts"] = []
    else:
        data["mz2_financial_accounts"][0]["account_type"] = "cash"
        record["operational_account_snapshot"]["kind"] = "cash"
        from test_operational_balance_prepaid_shipping import fixture as prepaid_fixture
        _, prepaid = prepaid_fixture()
        prior["courier_tariffs"] = deepcopy(prepaid["courier_tariffs"])
        prior["courier_tariffs"][0]["cash_account"]["id"] = "bank"
    data["store_delivery_driver_settlements"] = [record]
    result = calculated(data, prior)
    assert result["movements"] == []
    assert any(r["code"] == "operational_driver_settlement_conflict" for r in result["engine"]["issues"])


def test_pure_net_offset_has_two_driver_legs_and_no_invented_cash_source():
    data = fixture()
    data["store_delivery_driver_settlements"] = [settled("net_settlement", amount="0.00",
        cod_settled_amount="3.00", account_id=None, operational_account_snapshot=None)]
    baseline = report(calculated(fixture()))["summary"]
    result = calculated(data)
    assert len(result["movements"]) == 2
    assert not any(m.get("bank_id") for m in result["movements"])
    after = report(result)["summary"]
    assert after["actual_liquidity"] == baseline["actual_liquidity"]
    assert Decimal(after["receivable"]) - Decimal(after["payable"]) == Decimal(baseline["receivable"]) - Decimal(baseline["payable"])


@pytest.mark.parametrize("denial", ["receipt_only", "no_bank_use", "no_driver_use", "revoked_manage", "frozen", "mobile_unassigned", "allowed"])
def test_native_cash_request_requires_current_operation_and_both_resource_grants(monkeypatch, denial):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    import store_delivery_settlement_routes as routes
    from operational_balance_service import refresh
    from operational_balance_store import STATES
    from test_operational_balance_driver_direct_cash import seed
    from test_operational_balance_integration import run
    monkeypatch.setattr(routes, "_now", lambda: NOW)
    async def scenario(db):
        await seed(db)
        await db.store_drivers.insert_one({"id": "driver", "user_id": "owner", "name": "Synthetic driver", "status": "active"})
        await refresh(db, "owner", clock=NOW)
        resource = lambda kind, identity, use: {"kind": kind, "id": identity, "use": use,
            "balance": False, "movements": "none", "report": False, "print": False}
        staff = {"id": "cash-staff", "created_by": "owner", "role": "accountant", "is_active": True,
            "operational_balance_access": {"owner_id": "owner", "enabled": True, "version": 1,
                "operations": ["courier.review"] if denial == "receipt_only" else ["courier.pay", "courier.receive"],
                "receipt_review_banks": ["bank"],
                "resources": [resource("bank", "bank", denial != "no_bank_use"),
                              resource("store_driver", "driver", denial != "no_driver_use")]}}
        if denial == "mobile_unassigned":
            staff["_session_client"] = "amasi_mobile"
        await db.users.insert_one(deepcopy(staff))
        if denial == "revoked_manage":
            await db.users.update_one({"id": "cash-staff"}, {"$set": {"denied_permissions": ["store_delivery.settlements.manage"]}})
        if denial == "frozen":
            await db[STATES].update_one({"_id": "owner"}, {"$set": {"status": "frozen"}})
        async def actor():
            return staff
        app = FastAPI()
        app.include_router(routes.make_store_delivery_settlement_router(db, actor))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
            response = await client.post("/store-delivery/settlements/driver/driver/earning-payment",
                json={"amount": 3, "account_id": "bank"})
            if denial == "allowed":
                assert response.status_code == 201, response.text
                choices = await client.get("/store-delivery/settlements/accounts")
                assert choices.status_code == 200
                assert [r["id"] for r in choices.json()["items"]] == ["bank"]
            else:
                assert response.status_code in {403, 409}, response.text
            if denial == "receipt_only":
                choices = await client.get("/store-delivery/settlements/accounts")
                assert choices.status_code == 403
        assert await db.store_delivery_driver_settlements.count_documents({}) == (1 if denial == "allowed" else 0)
        saved = await db[STATES].find_one({"_id": "owner"})
        assert saved["movements"] == []
    run(scenario)


@pytest.mark.parametrize("damage", ["frozen", "retired", "legacy"])
def test_driver_approval_cannot_post_an_unusable_canonical_cash_source(monkeypatch, damage):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    import store_delivery_driver_app_routes as routes
    from operational_balance_service import refresh
    from operational_balance_store import STATES
    from test_operational_balance_driver_direct_cash import seed
    from test_operational_balance_integration import run
    monkeypatch.setattr(routes, "_now", lambda: NOW)
    async def scenario(db):
        await seed(db)
        await db.store_drivers.insert_one({"id": "driver", "user_id": "owner", "name": "Synthetic driver",
            "account_user_id": "driver-user", "status": "active"})
        await refresh(db, "owner", clock=NOW)
        original = settled(status="pending_driver_confirmation", posted_at=None,
            driver_decision=None, driver_decision_by=None, driver_decision_at=None)
        if damage == "legacy":
            original.pop("operational_account_snapshot")
        await db.store_delivery_driver_settlements.insert_one(original)
        if damage == "frozen":
            await db[STATES].update_one({"_id": "owner"}, {"$set": {"status": "frozen"}})
        elif damage == "retired":
            await db.mz2_financial_accounts.update_one({"id": "bank"}, {"$set": {"status": "inactive"}})
        async def driver():
            return {"id": "driver-user", "created_by": "owner", "role": "store_driver", "_session_client": "amasi_mobile"}
        app = FastAPI()
        app.include_router(routes.make_store_delivery_driver_app_router(db, driver))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
            response = await client.post("/store-delivery/app/settlements/" + original["id"] + "/decision", json={"decision": "approved"})
            assert response.status_code == 409, response.text
            response = await client.post("/store-delivery/app/settlements/" + original["id"] + "/decision",
                json={"decision": "rejected", "reason": "synthetic rejection"})
            assert response.status_code == 200, response.text
        saved = await db[STATES].find_one({"_id": "owner"})
        assert saved["movements"] == []
        assert (await db.store_delivery_driver_settlements.find_one({"id": original["id"]}))["status"] == "rejected"
    run(scenario)
