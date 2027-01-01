"""Real disposable replica-set proof; no Production connection is accepted."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.monitoring import CommandListener

import inventory_integrity_read as reader
import inventory_integrity_routes as routes
from product_fulfillment_rules import FULFILLMENT_DECISIONS
from test_stock_eligibility_acceptance import contract_stock

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
VERSION = "2027-01-01T11:59:00+00:00"


class Commands(CommandListener):
    def __init__(self):
        self.names = []

    def started(self, event):
        self.names.append(event.command_name)

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


def run(operation):
    uri = os.getenv("INVENTORY_INTEGRITY_TEST_MONGO_URI") or os.getenv("MZ2_TEST_MONGO_URI")
    if not uri:
        pytest.skip("requires disposable loopback Mongo replica set")
    parsed = urlparse(uri)
    assert parsed.hostname == "127.0.0.1" and parse_qs(parsed.query).get("replicaSet"), "isolated loopback replica set required"

    async def scenario():
        trace = Commands()
        client = AsyncIOMotorClient(uri, event_listeners=[trace], serverSelectionTimeoutMS=5000, tz_aware=True)
        db = client["inventory_integrity_test_" + uuid4().hex]
        try:
            assert (await client.admin.command("hello")).get("isWritablePrimary")
            await operation(db, trace)
        finally:
            assert db.name.startswith("inventory_integrity_test_")
            await client.drop_database(db.name)
            client.close()
    asyncio.run(scenario())


async def seed(db):
    await db.users.insert_many([{"id": "owner", "role": "owner"}, {"id": "other", "role": "owner"},
        {"id": "employee", "role": "employee", "created_by": "owner"}])
    await db.mz2_atomic_owners.insert_one({"_id": "owner", "revision": 7, "writes_paused": True})
    await contract_stock(db)
    await db.mezan_products_v2.insert_one({"user_id": "owner", "mezan_product_id": "product", "name": "Test product", "sku": "SKU"})
    await db.warehouse_locations_warehouses.insert_one({"user_id": "owner", "id": "wh", "name": "Test warehouse"})
    await db.unified_orders.insert_one({"user_id": "owner", "order_number": "100", "order_date": NOW.isoformat(),
        "order_status_slug": "under_review", "customer_name": "private-customer", "customer_mobile": "private-phone",
        "g47_salla_snapshot": {"revision": 4, "source_updated_at": VERSION},
        "inventory_order_intake": {"state": "done", "source_revision": 4, "received_at": VERSION,
            "reservation_latency_ms": 3000, "receipt_basis": "webhook_ingress", "claim_token": "private-token", "attempts": 1}})
    await db[FULFILLMENT_DECISIONS].insert_one({"user_id": "owner", "order_number": "100", "inventory_source_fence": {
        "source_revision": 4, "source_updated_at": VERSION, "status": "active", "updated_at": NOW.isoformat()}})
    await db.mezan_inventory_reservations_v2.insert_one({"user_id": "owner", "id": "hold", "order_number": "100",
        "line_key": "line", "status": "active", "quantity": 2, "requested_quantity": 2, "reserved_quantity": 2,
        "allocations": [{"inventory_row_key": "receipt:lot", "location_id": "loc", "lot_id": "lot", "quantity": 2}],
        "source_revision": 4})
    await db.warehouse_location_events.insert_one({"user_id": "owner", "id": "reserve-event", "order_number": "100",
        "event_type": "inventory_reserved", "reservation_id": "hold", "location_id": "loc", "quantity": 2,
        "occurred_at": NOW.isoformat(), "note": "private-note"})


async def originals(db):
    return {name: await db[name].find({}).sort("_id").to_list(30000) for name in sorted(await db.list_collection_names())}


def transport(db, principal=None):
    server = FastAPI()
    server.include_router(routes.make_inventory_integrity_router(db, lambda: principal or {"id": "owner", "role": "owner"}))
    return httpx.ASGITransport(app=server)


def test_real_reader_retains_balances_and_original_events_without_any_write_or_private_payload():
    async def scenario(db, trace):
        await seed(db)
        await db.unified_orders.insert_one({"user_id": "other", "order_number": "private-other-order", "order_date": NOW.isoformat()})
        before = await originals(db)
        trace.names.clear()
        result = await reader.read_integrity(db, "owner", clock=NOW)
        observed_commands = set(trace.names)
        assert not observed_commands.intersection({"insert", "update", "delete", "findAndModify", "createIndexes", "aggregate"})
        assert (result["balances"][0]["physical"], result["balances"][0]["reserved"], result["balances"][0]["available"]) == (10, 2, 8)
        assert result["inventory_revision"] == 7
        assert [row["order_number"] for row in result["orders"]] == ["100"]
        assert result["orders"][0]["holds"][0]["id"] == "hold"
        assert result["movements"][0]["id"] == "reserve-event"
        assert result["slo"]["measured_orders"] == 1 and not result["correction_preview"]
        assert "private-" not in json.dumps(result)
        assert await originals(db) == before
    run(scenario)


def test_real_order_pages_are_bounded_and_include_old_open_orders_without_claiming_all_history():
    async def scenario(db, trace):
        await seed(db)
        await db.unified_orders.insert_many([{"user_id": "owner", "order_number": str(200 + index),
            "order_date": (NOW - timedelta(seconds=index)).isoformat(), "order_status_slug": "under_review"} for index in range(103)])
        await db.unified_orders.insert_many([
            {"user_id": "owner", "order_number": "old-open", "order_date": "2020-01-01T00:00:00+00:00", "order_status_slug": "under_review"},
            {"user_id": "owner", "order_number": "old-closed", "order_date": "2020-01-01T00:00:00+00:00", "order_status_slug": "cancelled"}])
        first = await reader.read_integrity(db, "owner", clock=NOW)
        assert len(first["orders"]) == 100 and not first["window_complete"] and first["next_cursor"]
        second = await reader.read_integrity(db, "owner", clock=NOW, cursor=first["next_cursor"])
        assert second["window_complete"] and second["next_cursor"] is None
        numbers = [row["order_number"] for row in first["orders"] + second["orders"]]
        assert len(numbers) == len(set(numbers)) == 105
        assert "old-open" in numbers and "old-closed" not in numbers
    run(scenario)


def test_real_snapshot_never_mixes_before_stock_with_after_source_revision(monkeypatch):
    async def scenario(db, trace):
        await seed(db)
        stock_read, release = asyncio.Event(), asyncio.Event()
        real_projection = reader._projection

        async def paused(*args, **kwargs):
            value = await real_projection(*args, **kwargs)
            stock_read.set()
            await release.wait()
            return value
        monkeypatch.setattr(reader, "_projection", paused)
        reading = asyncio.create_task(reader.read_integrity(db, "owner", clock=NOW))
        await asyncio.wait_for(stock_read.wait(), 10)
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                await db.unified_orders.update_one({"order_number": "100"}, {"$set": {"g47_salla_snapshot.revision": 5}}, session=session)
                await db[FULFILLMENT_DECISIONS].update_one({"order_number": "100"}, {"$set": {"inventory_source_fence.source_revision": 5}}, session=session)
                await db.mz2_atomic_owners.update_one({"_id": "owner"}, {"$set": {"revision": 8}}, session=session)
        release.set()
        result = await reading
        assert result["orders"][0]["source_revision"] == result["orders"][0]["evaluated_revision"] == 4
        assert result["orders"][0]["source_current"] and result["inventory_revision"] == 7
    run(scenario)


def test_real_history_cap_marks_preview_blocked_and_does_not_erase_originals(monkeypatch):
    async def scenario(db, trace):
        await seed(db)
        await db.warehouse_location_events.insert_many([{"user_id": "owner", "id": "event-" + str(i), "event_type": "inventory_reserved", "occurred_at": NOW.isoformat()} for i in range(3)])
        monkeypatch.setattr(reader, "HISTORY_LIMIT", 2)
        before = await originals(db)
        result = await reader.read_integrity(db, "owner", clock=NOW)
        assert len(result["movements"]) == 2 and not result["history_window_complete"]
        assert result["correction_preview"][0]["blocked"] and result["correction_preview"][0]["movement_audit_required"]
        assert await originals(db) == before
    run(scenario)


@pytest.mark.parametrize("principal", [{"id": "employee", "role": "owner"}, {"id": "owner", "_mobile_actor_id": "employee", "role": "owner"}])
def test_real_http_restores_actor_and_denies_forged_owner(principal):
    async def scenario(db, trace):
        await seed(db)
        async with httpx.AsyncClient(transport=transport(db, principal), base_url="http://test") as client:
            assert (await client.get("/inventory-v2/integrity/context")).status_code == 403
            assert (await client.get("/inventory-v2/integrity")).status_code == 403
    run(scenario)


def test_real_http_gets_are_private_and_no_apply_endpoint_exists():
    async def scenario(db, trace):
        await seed(db)
        before = await originals(db)
        async with httpx.AsyncClient(transport=transport(db), base_url="http://test") as client:
            context = await client.get("/inventory-v2/integrity/context")
            assert context.status_code == 200 and context.json()["capabilities"] == {"view": True, "apply": False}
            result = await client.get("/inventory-v2/integrity?order_number=100")
            assert result.status_code == 200 and result.headers["Cache-Control"] == "private, no-store"
            assert (await client.post("/inventory-v2/integrity")).status_code == 405
            assert (await client.post("/inventory-v2/integrity/apply")).status_code == 404
        assert await originals(db) == before
    run(scenario)


def test_real_http_revalidates_owner_after_long_snapshot_read(monkeypatch):
    async def scenario(db, trace):
        await seed(db)
        real_read = routes.read_integrity

        async def revoked(*args, **kwargs):
            value = await real_read(*args, **kwargs)
            await db.users.update_one({"id": "owner"}, {"$set": {"disabled": True}})
            return value
        monkeypatch.setattr(routes, "read_integrity", revoked)
        async with httpx.AsyncClient(transport=transport(db), base_url="http://test") as client:
            result = await client.get("/inventory-v2/integrity?order_number=100")
            assert result.status_code == 403 and "orders" not in result.json()
    run(scenario)
