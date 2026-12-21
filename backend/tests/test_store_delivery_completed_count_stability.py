"""A delivery-history counter must not become a saved financial-period count."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

import operational_driver_account_read as accounts
import store_delivery_driver_app_routes as routes
from store_delivery_handover_routes import ASSIGNMENTS, ORDERS


OWNER = "synthetic-owner"
DRIVER = "synthetic-driver"
ACTOR = {"id": "synthetic-driver-account", "role": "store_driver",
         "created_by": OWNER, "_session_client": "amasi_mobile"}
MONEY = {
    "delivery_earnings_total": 600.0, "delivery_earnings_paid": 100.0,
    "delivery_earnings_due": 500.0, "cod_cash_collected": 300.0,
    "cod_cash_remitted": 50.0, "cod_cash_custody": 250.0,
    "net_due_to_driver": 250.0, "net_due_from_driver": 0.0,
    "account_receivable": 250.0, "account_payable": 500.0,
    "pending_noncash_responsibility": 0.0,
    "balance_source": "operational_balances_canonical",
    "operational_revision": 42, "operational_started_at": "2026-11-01T00:00:00+03:00",
    "operational_as_of": "2026-12-20T18:00:00+00:00",
}


def delivery(number, *, status="delivered", active=True, **extra):
    return {"id": "assignment-" + number, "user_id": OWNER, "driver_id": DRIVER,
            "order_id": "order-" + number, "order_number": number,
            "status": status, "active": active,
            "shipping_company_snapshot": "مندوب الرياض",
            "delivered_at": "2026-12-01T10:00:00+00:00" if status == "delivered" else None,
            **extra}


def current_order(number, *, carrier="مندوب الرياض", status="delivering"):
    return {"user_id": OWNER, "order_id": "order-" + number, "order_number": number,
            "order_status_slug": status, "shipping_company": carrier,
            "raw_by_source": {"salla_direct": {"status": {"slug": status}}},
            "remaining_amount": 0, "paid_amount": 100, "total_amount": 100}


async def setup(monkeypatch, *, completed=480, financial_count=423):
    db = AsyncMongoMockClient().completed_history_contract
    await db.store_drivers.insert_one({"id": DRIVER, "user_id": OWNER,
        "account_user_id": ACTOR["id"], "status": "active", "name": "Synthetic driver"})
    history = [delivery("completed-" + str(index), active=index != 0) for index in range(completed)]
    # Retirement/reassignment of a completed assignment does not undo its delivery.
    # A duplicate old assignment identity for the same order is not a second service.
    history.append(delivery("completed-1", active=False, id="retired-duplicate"))
    history.extend([
        delivery("foreign-owner", user_id="another-owner"),
        delivery("foreign-driver", driver_id="another-driver"),
    ])
    await db[ASSIGNMENTS].insert_many(history + [
        delivery(number, status="out_for_delivery") for number in ("current-a", "current-b", "current-c")
    ])
    await db[ORDERS].insert_many([current_order(number) for number in ("current-a", "current-b", "current-c")])
    account = deepcopy(MONEY)
    if financial_count is not None:
        account["operational_delivered_count"] = financial_count
    async def saved_accounts(*_args, **_kwargs):
        return {"active": True, "drivers": {DRIVER: deepcopy(account)},
                "started_at": MONEY["operational_started_at"], "as_of": MONEY["operational_as_of"],
                "settlement_links": {}, "delivery_counts": {DRIVER: financial_count or 0}}
    monkeypatch.setattr(accounts, "read_accounts", saved_accounts)
    provider = AsyncMock(side_effect=AssertionError("Delivery counter reads must not contact Salla"))
    monkeypatch.setattr(routes, "_call_salla", provider)
    app = FastAPI()
    app.include_router(routes.make_store_delivery_driver_app_router(db, lambda: ACTOR))
    return db, app, account, provider


async def unchanged_rows(db):
    return {name: await db[name].find({}).sort("_id").to_list(None) for name in (
        ORDERS, ASSIGNMENTS, "store_delivery_collections",
        "store_delivery_driver_earnings", "store_delivery_driver_settlements")}


@pytest.mark.asyncio
@pytest.mark.parametrize("financial_count", [None, 0, 423, 480])
async def test_completed_history_does_not_switch_with_financial_counter_availability(monkeypatch, financial_count):
    db, app, account, provider = await setup(monkeypatch, financial_count=financial_count)
    before = await unchanged_rows(db)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        response = await client.get("/store-delivery/app/accounts/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["delivery_counts"]["delivered"] == 480
    assert body["delivery_counts_source"] == "native_assignment_history"
    for key, value in MONEY.items():
        assert body[key] == value
    if financial_count is not None:
        assert body["operational_delivered_count"] == financial_count
    assert await unchanged_rows(db) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_real_completions_increment_history_without_refreshing_financial_snapshot(monkeypatch):
    db, app, account, provider = await setup(monkeypatch, completed=478)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        before = await client.get("/store-delivery/app/accounts/summary")
        assert before.status_code == 200, before.text
        assert before.json()["delivery_counts"]["delivered"] == 478
        for number in ("current-a", "current-b"):
            await db[ASSIGNMENTS].update_one({"id": "assignment-" + number}, {"$set": {
                "status": "delivered", "delivered_at": "2026-12-21T19:00:00+00:00"}})
        after = await client.get("/store-delivery/app/accounts/summary")
    assert after.status_code == 200, after.text
    assert after.json()["delivery_counts"]["delivered"] == 480
    assert after.json()["delivery_counts"]["out_for_delivery"] == 1
    assert after.json()["operational_delivered_count"] == account["operational_delivered_count"] == 423
    for key, value in MONEY.items():
        assert before.json()[key] == after.json()[key] == value
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_leaving_current_list_is_not_itself_a_completed_delivery(monkeypatch):
    db, app, _, provider = await setup(monkeypatch, completed=478)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        before = await client.get("/store-delivery/app/accounts/summary")
        assert before.status_code == 200, before.text
        assert before.json()["delivery_counts"]["out_for_delivery"] == 3
        await db[ASSIGNMENTS].update_one({"id": "assignment-current-a"}, {"$set": {
            "status": "delivered", "delivered_at": "2026-12-21T19:00:00+00:00"}})
        await db[ORDERS].update_one({"order_number": "current-b"}, {"$set": {"shipping_company": "External carrier"}})
        after = await client.get("/store-delivery/app/accounts/summary")
    assert after.status_code == 200, after.text
    assert after.json()["delivery_counts"]["out_for_delivery"] == 1
    assert after.json()["delivery_counts"]["delivered"] == 479
    assert after.json()["current_source_complete"] is False
    assert after.json()["review_required_total"] == 1
    assert [row["order_number"] for row in after.json()["review_required"]] == ["current-b"]
    second = await db[ASSIGNMENTS].find_one({"id": "assignment-current-b"})
    assert second["status"] == "out_for_delivery" and second["delivered_at"] is None
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_sparse_retired_identity_joins_the_same_completed_order_once(monkeypatch):
    db, app, _, _ = await setup(monkeypatch, completed=2)
    await db[ASSIGNMENTS].update_one({"id": "assignment-completed-0"}, {"$unset": {"order_id": ""}})
    await db[ASSIGNMENTS].insert_one(delivery("completed-1", id="sparse-duplicate", order_id=None, active=False))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        response = await client.get("/store-delivery/app/accounts/summary")
    assert response.status_code == 200, response.text
    assert response.json()["delivery_counts"]["delivered"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing-assignment", "missing-order", "conflicting-order"])
async def test_unproved_history_is_unavailable_instead_of_a_complete_zero(monkeypatch, damage):
    db, app, _, provider = await setup(monkeypatch, completed=2)
    if damage == "missing-assignment":
        await db[ASSIGNMENTS].update_one({"id": "assignment-completed-0"}, {"$unset": {"id": ""}})
    elif damage == "missing-order":
        await db[ASSIGNMENTS].update_one({"id": "assignment-completed-0"}, {"$unset": {"order_id": "", "order_number": ""}})
    else:
        await db[ASSIGNMENTS].insert_one(delivery("completed-0", id="contradiction", order_id="different-order"))
    before = await unchanged_rows(db)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        response = await client.get("/store-delivery/app/accounts/summary")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "driver_completed_history_identity_unavailable"
    assert "delivery_counts" not in response.json()
    assert await unchanged_rows(db) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_history_capacity_refuses_a_truncated_counter(monkeypatch):
    import store_delivery_history_counts as history
    db, app, _, _ = await setup(monkeypatch, completed=2)
    monkeypatch.setattr(history, "MAX_COMPLETED_HISTORY", 1)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        response = await client.get("/store-delivery/app/accounts/summary")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "driver_completed_history_read_capacity"
