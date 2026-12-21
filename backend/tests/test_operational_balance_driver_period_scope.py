"""Native history before opening cannot break the canonical courier directory."""
from copy import deepcopy

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient
import pytest

from .test_operational_balance_driver_shared_account import account_state, seed, START, NOW
from store_delivery_settlement_routes import _totals, make_store_delivery_settlement_router
from store_delivery_driver_app_routes import make_store_delivery_driver_app_router

OLD = "2026-10-04T12:00:00+00:00"


async def history(db, *, earned_at=OLD, collected_at=OLD):
    await seed(db)
    await db.store_drivers.insert_many([
        {"user_id": "owner", "id": "driver", "name": "Synthetic current driver", "status": "active"},
        {"user_id": "owner", "id": "historical", "name": "Synthetic historical driver",
         "status": "active", "account_user_id": "historical-user"},
    ])
    for index in range(3):
        identity = {"user_id": "owner", "driver_id": "historical", "assignment_id": "old-assignment-" + str(index),
                    "order_id": "old-order-" + str(index), "order_number": "OLD-" + str(index)}
        await db.store_delivery_driver_earnings.insert_one({**identity, "id": "old-fee-" + str(index),
            "amount": 1, "earned_at": earned_at})
        await db.store_delivery_collections.insert_one({**identity, "id": "old-collection-" + str(index),
            "amount": 0, "cod_custody_amount": 0, "collected_at": collected_at})
        await db.store_delivery_assignments.insert_one({**identity, "id": identity["assignment_id"],
            "active": True, "status": "delivered", "delivered_at": OLD})


@pytest.mark.asyncio
async def test_preopening_only_driver_keeps_the_directory_and_both_summaries_available():
    db = AsyncMongoMockClient().driver_preopening_scope
    await history(db)
    before = deepcopy(await db.operational_balance_states_v1.find_one({"_id": "owner"}))
    app = FastAPI()
    app.include_router(make_store_delivery_settlement_router(db, lambda: {"id": "owner", "role": "owner"}))
    app.include_router(make_store_delivery_driver_app_router(db, lambda: {
        "id": "historical-user", "role": "store_driver", "created_by": "owner", "_session_client": "amasi_mobile"}))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        directory = await client.get("/store-delivery/settlements/drivers")
        staff = await client.get("/store-delivery/settlements/driver/historical/summary")
        driver = await client.get("/store-delivery/app/accounts/summary")
    assert directory.status_code == staff.status_code == driver.status_code == 200, (
        directory.text, staff.text, driver.text)
    items = {row["id"]: row for row in directory.json()["items"]}
    assert items["driver"]["net_due_to_driver"] == 30
    for body in (items["historical"], staff.json(), driver.json()):
        assert body["delivery_earnings_total"] == body["delivery_earnings_paid"] == body["delivery_earnings_due"] == 0
        assert body["cod_cash_collected"] == body["cod_cash_custody"] == 0
        assert body["net_due_to_driver"] == body["net_due_from_driver"] == 0
        assert body["balance_source"] == "operational_balances_canonical"
        assert body["operational_started_at"] == START and body["operational_as_of"] == NOW
    # Native delivery history is a count of work; the financial opening still
    # excludes all of the old money and retains its separate period counter.
    assert driver.json()["delivery_counts"]["delivered"] == 3
    assert driver.json()["operational_delivered_count"] == 0
    assert await db.operational_balance_states_v1.find_one({"_id": "owner"}) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("earned_at,collected_at", [
    (START, OLD), (NOW, OLD), (None, OLD), ("unproven", OLD),
    (OLD, START), (OLD, NOW), (OLD, None),
])
async def test_current_or_undated_native_activity_still_requires_canonical_capture(earned_at, collected_at):
    db = AsyncMongoMockClient().driver_current_capture_required
    await history(db, earned_at=earned_at, collected_at=collected_at)
    with pytest.raises(HTTPException) as error:
        await _totals(db, "owner", "historical")
    assert error.value.status_code == 503
    assert error.value.detail["code"] == "operational_driver_account_pending"


@pytest.mark.asyncio
async def test_historical_native_money_is_not_added_to_an_approved_current_opening():
    db = AsyncMongoMockClient().driver_opening_authority
    await history(db)
    await db.operational_balance_states_v1.update_one({"_id": "owner"}, {"$set": {
        "openings.historical": {"id": "historical", "party_type": "store_driver", "party_id": "historical",
            "name": "Synthetic historical driver", "currency": "SAR", "direction": "for_us", "amount": "9.00"}}})
    result = await _totals(db, "owner", "historical")
    assert result["net_due_from_driver"] == result["account_receivable"] == 9
    assert result["delivery_earnings_total"] == result["delivery_earnings_paid"] == 0
