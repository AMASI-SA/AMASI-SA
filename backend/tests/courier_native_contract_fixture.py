"""JSON-line bridge to real synthetic FastAPI routes for the native contract test.

No HTTP listener, external provider, login token, or production database is used.
All responses are produced by current application routes and disposable Mongo.
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import traceback
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
import httpx
from motor.motor_asyncio import AsyncIOMotorClient

from operational_balance_routes import make_operational_balance_router
from operational_balance_store import STATES, initial, read
from store_delivery_payment_review_routes import make_store_delivery_payment_review_router
from store_delivery_reassignment_routes import make_store_delivery_reassignment_router
from store_delivery_settlement_routes import make_store_delivery_settlement_router
from tests.test_courier_payment_corrections import correction_seed
from tests.test_operational_driver_monthly_http import setup as setup_monthly

FIXED = "2026-12-20T12:00:00+00:00"


def emit(value):
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")), flush=True)


async def owner():
    return {"id": "owner", "role": "owner", "_session_client": "amasi_mobile"}


async def build(db, scenario):
    if scenario == "monthly":
        await db.users.insert_one({"id": "owner", "role": "owner", "name": "Synthetic owner", "is_active": True})
        await db.mz2_financial_accounts.insert_many([
            {"id": "bank", "user_id": "owner", "name": "Synthetic bank", "account_type": "bank", "currency": "SAR", "status": "active"},
            {"id": "cash", "user_id": "owner", "name": "Synthetic cash", "account_type": "cash", "currency": "SAR", "status": "active"}])
        state = initial("owner")
        state.update(status="active", started_at="2026-11-01T00:00:00+00:00", revision=1)
        await db[STATES].insert_one(state)
        await setup_monthly(db)
        state = await read(db, "owner")
        for index in range(19):
            key = "additional-fee-" + str(index).zfill(2)
            state["engine"]["obligations"][key] = {"id": key, "kind": "shipping", "party_type": "store_driver", "party_id": "driver",
                "currency": "SAR", "confirmed": "1.00", "expected": "0.00", "business_date": "2026-12-10", "direction": "payable",
                "order_number": "ADDITIONAL-" + str(index), "order_id": key, "delivered_at": "2026-12-10T09:00:00+00:00"}
        await db[STATES].replace_one({"_id": "owner"}, state)
    elif scenario in {"correction", "manual"}:
        await correction_seed(db)
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.as_of": FIXED, "engine.issues": []}})
        if scenario == "manual":
            # The original reserve is200; an existing manual partial approval150
            # must leave a read-only approved residual50 in the monthly DTO.
            await db.store_delivery_payment_reviews.update_one({"assignment_id": "assignment-1"}, {"$set": {"amount": "150.00"}})
    elif scenario == "queue":
        await db.users.insert_one({"id": "owner", "role": "owner", "is_active": True})
        await db.store_drivers.insert_one({"id": "driver", "user_id": "owner", "name": "Synthetic courier", "status": "active"})
        await db.store_delivery_payment_reviews.insert_many([
            {"id": f"queue-review-{index:03d}", "user_id": "owner", "assignment_id": f"queue-assignment-{index:03d}",
                "driver_id": "driver", "order_number": str(10000 + index), "amount": "200.00", "payment_method": "bank_transfer",
                "bank_account_id": "bank", "status": "pending", "revision": 1, "submitted_at": FIXED}
            for index in range(251)])
    app = FastAPI()
    app.include_router(make_operational_balance_router(db, owner), prefix="/api")
    app.include_router(make_store_delivery_payment_review_router(db, owner), prefix="/api")
    app.include_router(make_store_delivery_reassignment_router(db, owner), prefix="/api")
    app.include_router(make_store_delivery_settlement_router(db, owner), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic")


async def main():
    uri = os.environ.get("MZ2_TEST_MONGO_URI", "")
    parsed = urlparse(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    assert parsed.port and not parsed.username and not parsed.password
    assert parsed.path in {"", "/"} and parse_qs(parsed.query).get("replicaSet")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    assert (await mongo.admin.command("hello")).get("setName")
    import operational_driver_monthly_routes as monthly
    import operational_driver_payment_correction as correction
    import operational_driver_payment_review as original_review
    import operational_manual_receipt_review as manual
    monthly.now = correction.now = original_review.now = manual.now = lambda: FIXED
    async def block_external(*args, **kwargs):
        raise AssertionError("External HTTP is forbidden in the native contract fixture")
    httpx.AsyncHTTPTransport.handle_async_request = block_external
    dbs, clients, manual_before = {}, {}, None
    try:
        for scenario in ("monthly", "correction", "manual", "queue"):
            dbs[scenario] = mongo["courier_native_contract_" + scenario + "_" + uuid4().hex[:16]]
            clients[scenario] = await build(dbs[scenario], scenario)
        manual_before = await read(dbs["manual"], "owner")
        emit({"ready": True, "clock": FIXED, "month": "2026-12", "driver_id": "driver", "assignment_id": "assignment-1"})
        for line in sys.stdin:
            command = json.loads(line)
            identity = command.get("id")
            try:
                if command.get("control") == "close":
                    emit({"id": identity, "status": 200, "body": {"closed": True}})
                    break
                scenario = command.get("scenario")
                assert scenario in clients
                if command.get("control") == "manual-economic-state":
                    current = await read(dbs["manual"], "owner")
                    body = {"unchanged": current == manual_before}
                    emit({"id": identity, "status": 200, "body": body})
                    continue
                if command.get("control") == "post-manual":
                    assert scenario == "manual"
                    review = await dbs[scenario].store_delivery_payment_reviews.find_one({"assignment_id": "assignment-1"})
                    result = await manual.process_one(dbs[scenario], owner="owner", event_id=review["manual_approval_event_id"])
                    emit({"id": identity, "status": 200, "body": result})
                    continue
                assert command.get("method") in {"GET", "POST"}
                route = command["path"]
                assert route.startswith(("/operational-balances/", "/store-delivery/"))
                response = await clients[scenario].request(command["method"], "/api" + route, json=command.get("body"))
                emit({"id": identity, "status": response.status_code, "body": response.json()})
            except Exception as exc:
                traceback.print_exc(file=sys.stderr)
                emit({"id": identity, "status": 500, "body": {"fixture_error": type(exc).__name__, "message": str(exc)}})
    finally:
        for client in clients.values():
            await client.aclose()
        for db in dbs.values():
            assert db.name.startswith("courier_native_contract_")
            await mongo.drop_database(db.name)
        mongo.close()


if __name__ == "__main__":
    asyncio.run(main())
