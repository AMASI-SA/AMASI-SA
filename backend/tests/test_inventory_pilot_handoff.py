"""Synthetic data only. Use a disposable loopback replica set for the snapshot tests."""
import os
from uuid import uuid4
from urllib.parse import urlparse

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure
from pymongo.monitoring import CommandListener

import inventory_pilot_handoff as pilot
from inventory_stocktake_routes import make_inventory_stocktake_router

PATH = "/inventory-v2/stocktakes/movements"
OWNER = {"id": "owner-test", "role": "owner"}


def app(db, actor=OWNER):
    server = FastAPI()
    server.include_router(make_inventory_stocktake_router(db, lambda: actor))
    return httpx.ASGITransport(app=server)


@pytest.mark.asyncio
async def test_ordinary_history_unchanged_and_unknown_view_rejected(monkeypatch):
    async def history(db, user):
        return {"items": ["original"]}
    monkeypatch.setattr("inventory_stocktake_service.movements", history)
    async with httpx.AsyncClient(transport=app(None), base_url="http://test") as client:
        assert (await client.get(PATH)).json() == {"items": ["original"]}
        assert (await client.get(PATH + "?handoff=all")).status_code == 422


@pytest.mark.asyncio
async def test_no_fallback_on_snapshot_failure():
    class Unsupported:
        client = property(lambda self: self)

        async def start_session(self, **kw):
            assert kw == {"snapshot": True}
            raise OperationFailure("private diagnostic")
    async with httpx.AsyncClient(transport=app(Unsupported()), base_url="http://test") as client:
        response = await client.get(PATH + "?handoff=pilot13")
        assert response.status_code == 503
        assert "private" not in response.text


class Commands(CommandListener):
    def __init__(self):
        self.commands = []

    def started(self, event):
        self.commands.append(event.command)

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@pytest.mark.asyncio
async def test_real_snapshot_owner_isolation_and_linked_exits(monkeypatch):
    uri = os.getenv("MZ2_TEST_MONGO_URI")
    if not uri or urlparse(uri).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback replica set")
    trace = Commands()
    client = AsyncIOMotorClient(uri, event_listeners=[trace])
    db = client["pilot_test_" + uuid4().hex]
    own = {"user_id": OWNER["id"]}
    try:
        await db.users.insert_many([dict(OWNER), {"id": "staff", "role": "viewer",
            "created_by": OWNER["id"], "accounting_permissions": ["accounting.inventory.view"]}])
        for n, (sku, pid) in enumerate(pilot.PILOT.items()):
            item = dict(sku=sku, mezan_product_id="mpv2_" + pid, salla_product_id=pid)
            await db.mezan_products_v2.insert_one({**own, **item, "cost_price": "DO_NOT_EXPORT"})
            rid = f"proof{n}"
            await db[pilot.RECEIPTS].insert_one({**own, "_id": rid, "id": rid, "quantity": 2,
                "inventory_identity": item, "source_type": "standalone_inventory_entry",
                "source_id": "opening", "source_line_id": str(n), "operational_unit_cost": "5.00"})
        lot = {**item, "receipt_id": rid, "lot_id": rid, "quantity": 2, "specifications": "DO_NOT_EXPORT"}
        await db[pilot.LOCATIONS].insert_one({**own, "id": "bin", "warehouse_id": "wh",
            "occupancy": {"items": [{"product_id": "DO_NOT_EXPORT"}, lot]}})
        link = {"location_id": "bin", "inventory_row_key": "receipt:" + rid, "quantity": 1,
                "eligibility_identity": lot}
        await db.mezan_inventory_reservations_v2.insert_many([
            {**own, "status": state, "id": state, "order_number": state, "line_key": "line",
             "allocations": [link]} for state in ("active", "consumed")])
        await db[pilot.FULFILLMENT_DECISIONS].insert_one({**own, "id": "decision", "order_number": "active",
            "inventory_reservation_ids": ["active", "DO_NOT_EXPORT"]})
        await db.order_review_workflows.insert_one({**own, "order_number": "active",
            "fulfillment_decision": {"id": "different", "inventory_reservation_ids": ["DO_NOT_EXPORT"]}})
        await db.mezan_component_consumption_units_v1.insert_one({**own, "state": "consumed",
            "consumption_id": "unit", "allocations": [{"lot_id": "DO_NOT_EXPORT"},
                {"inventory_identity": item, "lot_id": rid, "location_id": "bin", "quantity": "1"}]})
        await db.warehouse_location_events.insert_many([
            {**own, "receipt_id": rid, "id": "exit", "event_type": "physical_order_issue"},
            {**own, "receipt_id": "batch", "proof_id": rid, "id": "return",
             "event_type": "standalone_inventory_purchase_return", "amounts": {"net": "5.00"}},
            {"user_id": "another", "receipt_id": rid, "id": "DO_NOT_EXPORT"}])
        await db[pilot.COUNTS].insert_one({**own, "status": "posted", "posted_differences": [
            {"product_id": "DO_NOT_EXPORT"}, {"product_id": item["mezan_product_id"], "difference": "1"}]})
        with pytest.raises(HTTPException) as forbidden:
            await pilot.read_handoff(db, {"id": "staff", "role": "owner"})
        assert forbidden.value.status_code == 403
        original = pilot._read

        async def concurrent(scoped, owner):
            await db[pilot.LOCATIONS].update_one(own, {"$set": {"occupancy.items.1.quantity": 1}})
            return await original(scoped, owner)
        trace.commands.clear()
        with monkeypatch.context() as patch:
            patch.setattr(pilot, "_read", concurrent)
            async with httpx.AsyncClient(transport=app(db), base_url="http://test") as api:
                response = await api.get(PATH + "?handoff=pilot13&user_id=another")
        assert response.status_code == 200, response.text
        assert "no-store" in response.headers["cache-control"]
        assert "DO_NOT_EXPORT" not in response.text
        data = response.json()
        point = data["atClusterTime"]
        reads = [c for c in trace.commands if "find" in c]
        assert len(reads) >= 10
        for cmd in reads:
            assert cmd["lsid"] == reads[0]["lsid"]
            assert cmd["readConcern"]["level"] == "snapshot"
            if cmd is not reads[0]:
                at = cmd["readConcern"]["atClusterTime"]
                assert (at.time, at.inc) == (point["t"], point["i"])
        assert all("find" in c for c in trace.commands if c.get("lsid") == reads[0]["lsid"])
        assert len(data["receipts"]) == 13 and data["lots"][0]["item"]["quantity"] == 2
        assert data["lots"][0]["item_index"] == 1
        assert {h["id"] for h in data["reservations"]} == {"active", "consumed"}
        assert data["reservations"][0]["allocations"][0]["inventory_row_key"] == "receipt:" + rid
        assert data["component_units"][0]["allocations"][0]["index"] == 1
        assert {d["id"]: d["inventory_reservation_ids"] for d in data["decisions"]} == {
            "decision": ["active"], "different": []}
        assert {e["id"] for e in data["warehouse_events"]} == {"return", "exit"}
        assert data["posted_differences"][0]["line"]["difference"] == "1"
        assert data["actual_restock"] is None
        assert (await pilot.read_handoff(db, OWNER))["lots"][0]["item"]["quantity"] == 1
        with monkeypatch.context() as patch:
            patch.setattr(pilot, "LIMIT", 12)
            with pytest.raises(HTTPException) as limit:
                await pilot.read_handoff(db, OWNER)
            assert limit.value.status_code == 413
        await db[pilot.RECEIPTS].update_one({"id": rid}, {"$set": {"variant_id": "unapproved"}})
        with pytest.raises(HTTPException) as variant:
            await pilot.read_handoff(db, OWNER)
        assert variant.value.status_code == 409
        await db[pilot.RECEIPTS].update_one({"id": rid}, {"$unset": {"variant_id": ""}})
        await db.mezan_products_v2.insert_one({**own, **item})
        with pytest.raises(HTTPException) as ambiguous:
            await pilot.read_handoff(db, OWNER)
        assert ambiguous.value.status_code == 409
    finally:
        await client.drop_database(db.name)
        client.close()
