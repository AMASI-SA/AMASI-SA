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
        # Keep the original v1 confidentiality assertions above. Use safe inventory
        # siblings for the opt-in full-document run, including a concurrent change.
        await db[pilot.LOCATIONS].update_one(own, {"$set": {
            "occupancy.items.0.product_id": "sibling", "occupancy.items.1.specifications": {},
            "occupancy.items.1.quantity": 2, "cabinet_number": 2, "number": 1, "grid_x": 1,
            "grid_y": 1, "location_numbering": "cabinet-column-row", "display_code": "211"}})
        await db.mezan_component_consumption_units_v1.update_one(own, {"$set": {
            "allocations.0.lot_id": "sibling", "allocations.1.quantity": "1",
            "bundle_leaves": [{"name": "part", "kind": "product", "consumed_quantity": "1"}]}})
        await db.mezan_inventory_reservations_v2.update_many(own, {"$set": {
            "allocations.0.eligibility_identity.specifications": {}, "warehouse_ids": ["wh"]}})
        await db.order_review_workflows.update_one(own, {"$set": {"customer_phone": "PRIVATE"}})
        await db.mezan_component_consumption_units_v1.insert_one({
            **own, "state": "consumed", "consumption_id": "flat-only",
            "allocations": [{"product_id": pid, "lot_id": "unrelated"}]})
        trace.commands.clear()
        with monkeypatch.context() as patch:
            patch.setattr(pilot, "_read", concurrent)
            async with httpx.AsyncClient(transport=app(db), base_url="http://test") as api:
                response = await api.get(PATH + "?handoff=pilot13&originals=true")
        assert response.status_code == 200, response.text[:120]
        assert "PRIVATE" not in response.text
        from bson import json_util
        envelope = json_util.loads(response.text)
        export = envelope["payload"]
        signature = envelope["payload_sha256"]
        assert pilot.sha256(pilot._canonical(export)).hexdigest() == signature
        meta = export["metadata"]
        point = meta["atClusterTime"]
        assert isinstance(point, pilot.Timestamp)
        assert meta["namespace"] == db.name and meta["cluster"]["type"] == "ReplicaSetWithPrimary"
        assert not meta["posting_authorized"] and not meta["erp_activation"] and not meta["cutover_activation"]
        assert meta["originals_are_not_additional_movements"] and meta["cost_evidence_only"]
        assert meta["source_file_pins"]["backend/inventory_pilot_handoff.py"]["sha256"] == meta["reader_sha256"]
        assert 0 < meta["limits"]["actual_read_bson_bytes"] <= meta["limits"]["bson_read_bytes"]
        assert [q["query_index"] for q in meta["queries"]] == list(range(len(meta["queries"])))
        reads = [c for c in trace.commands if "find" in c]
        assert all("find" in c for c in trace.commands if c.get("lsid") == reads[0]["lsid"])
        for cmd in reads[1:]:
            assert cmd["lsid"] == reads[0]["lsid"]
            assert cmd["readConcern"] == {"level":"snapshot", "atClusterTime":point}
        print("snapshot trace", {"read_count": len(reads), "single_lsid": True,
              "atClusterTime": (point.time, point.inc), "reader_commands": ["find"]})
        groups = export["originals"]
        assert set(groups) == pilot.FULL | pilot.PROJECTED
        assert export["helper_projection"]["lots"][0]["item"]["quantity"] == 2
        assert groups[pilot.LOCATIONS][0]["documents"][0]["occupancy"]["items"][1]["quantity"] == 2
        assert groups["mezan_component_consumption_units_v1"][0]["documents"][0]["allocations"][0]["lot_id"] == "sibling"
        print("concurrent quantity", {"original": 2, "helper": 2,
              "after": (await db[pilot.LOCATIONS].find_one(own))["occupancy"]["items"][1]["quantity"]})
        direct, = export["derived_source_issue_bindings"]
        unit, = export["derived_component_issue_bindings"]
        assert direct["reservation_id"] == direct["order_number"] == "consumed"
        assert direct["order_item_id"] == "line" and direct["quantity"] == 1
        assert direct["origin"] == "customer_return_restock.issue_id"
        assert unit["allocation_index"] == 1 and unit["consumption_id"] == "unit"
        assert all(b["stored_mongo_event"] is False and b["linked_to_pilot"] for b in (direct, unit))
        assert unit["source_issue_id"] != direct["source_issue_id"]
        assert "flat-only" not in response.text
        assert export["metadata"]["absence_is_zero"] is False
        for collection, parts in groups.items():
            assert export["metadata"]["collection_sha256"][collection] == pilot.sha256(pilot._canonical(parts)).hexdigest()
            for part in parts:
                spec = meta["queries"][part["query_index"]]
                assert spec["query"] == part["query"] and spec["collection"] == collection
                assert spec["projection"] == part["helper_projection"] and spec["count"] == part["count"]
                docs = part["documents"]
                assert part["count"] == len(docs) == part["helper_count"]
                assert part["sha256"] == pilot.sha256(pilot._canonical(docs)).hexdigest()
                assert part["query"]["user_id"] == OWNER["id"]
                assert all("_id" in d and d["user_id"] == OWNER["id"] for d in docs)
                assert (part["actual_projection"] is None) == (collection in pilot.FULL)
        # Allowed scalar field containing a forbidden value, in both response shapes.
        await db[pilot.RECEIPTS].update_one(own, {"$set":{"recorded_by":"prefix MongoDB+SRV://PRIVATE"}})
        async with httpx.AsyncClient(transport=app(db), base_url="http://test") as api:
            for flag in ("true", "false"):
                denied = await api.get(PATH + "?handoff=pilot13&originals=" + flag)
                assert denied.status_code == 409 and "PRIVATE" not in denied.text
        await db[pilot.RECEIPTS].update_one(own, {"$unset":{"recorded_by":""}, "$set":{"customer_phone":"PRIVATE"}})
        with pytest.raises(HTTPException) as unsafe:
            await pilot.read_handoff(db, OWNER, originals=True)
        assert unsafe.value.status_code == 409 and "PRIVATE" not in str(unsafe.value)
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


@pytest.mark.asyncio
async def test_private_projection_and_manifest(monkeypatch):
    from bson import Timestamp, Int64, json_util
    from mongomock_motor import AsyncMongoMockClient
    import release_identity
    from operational_opening_inventory import place_compiled
    from standalone_inventory_entry import ENTRIES, SOURCE
    import json

    monkeypatch.setattr(release_identity, "BOOT_RELEASE_IDENTITY", {
        "verified_identity_available": True, "source_git_sha": "a" * 40, "other": "PRIVATE"})
    db = AsyncMongoMockClient().pilot
    owner = OWNER["id"]
    for sku, pid in pilot.PILOT.items():
        identity = dict(item_type="product", mezan_product_id="mpv2_" + pid, sku=sku, salla_product_id=pid)
        await db.mezan_products_v2.insert_one(dict(user_id=owner, **identity, name="PRIVATE"))
        await db.warehouse_locations.insert_one(dict(user_id=owner, id=sku, warehouse_id="w",
                                                     state="empty", occupancy=None))
        line = dict(inventory_identity=identity, quantity=2, unit="piece", kind="product",
                    preparation_state="ready", specifications={}, purchase_configuration={},
                    location_id=sku, warehouse_id="w", unit_cost="3.50", total_cost="7.00")
        result = dict(batch_id=sku, lines=[line], status="approved", currency="SAR")
        await db[ENTRIES].insert_one(dict(id=sku, user_id=owner, result=result, source_type=SOURCE,
                                         note="PRIVATE"))
        await place_compiled(db, owner, result, "now", sku, source=SOURCE)
    proof = await db[pilot.RECEIPTS].find_one({"sku": sku})
    allocation = dict(lot_id=proof["id"], quantity=Int64(1), resource_id="shared",
                      bundle_leaf_id="leaf", specifications="PRIVATE")
    await db.mezan_inventory_reservations_v2.insert_one(dict(
        id="hold", user_id=owner, status="consumed", consumed_batch_id="batch",
        allocations=[dict(lot_id="PRIVATE"), allocation]))
    await db.mezan_component_consumption_units_v1.insert_one(dict(
        user_id=owner, state="consumed", consumption_id="used", product_id="parent",
        allocations=[allocation], selected_context="PRIVATE"))
    data = await pilot._read(db, owner)
    assert len(data["source_lines"]) == 13
    assert data["source_lines"][0]["line"]["total_cost"] == "7.00"
    hold, = data["reservations"]
    assert hold["allocation_count"] == 2 and hold["allocations"][0]["index"] == 1
    assert hold["allocations"][0]["issue_id"].startswith("inventory-issue:")
    unit, = data["component_units"]
    assert unit["product_id"] == "parent" and unit["allocations"][0]["bundle_leaf_id"] == "leaf"
    assert unit["allocations"][0]["issue_id"] != hold["allocations"][0]["issue_id"]
    await db[ENTRIES].update_one({"id": sku}, {"$set": {"result.lines.0.unit_cost": "7.00"}})
    with pytest.raises(HTTPException) as mismatch:
        await pilot._read(db, owner)
    assert mismatch.value.status_code == 409
    result = pilot._seal(data, owner, Timestamp(42, 1))
    assert "PRIVATE" not in json.dumps(result)
    assert result["manifest"]["receipts"]["count"] == 13
    assert result["manifest"]["actual_restock"]["count"] is None
    restored = json_util.loads(json.dumps(result))
    fingerprint = restored.pop("evidence_sha256")
    assert pilot.sha256(pilot._canonical(restored)).hexdigest() == fingerprint
    for name, meta in restored["manifest"].items():
        assert meta["row_sha256"] == [pilot.sha256(pilot._canonical(row)).hexdigest()
                                      for row in restored[name] or []]
    monkeypatch.setattr(pilot, "MAX_BYTES", 50)
    with pytest.raises(HTTPException) as exc:
        pilot._seal(data, owner, Timestamp(42, 1))
    assert exc.value.status_code == 413


@pytest.mark.asyncio
async def test_session_pin_owner_and_deadline(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bson import Timestamp

    point = Timestamp(99, 1)
    session = AsyncMock()
    session.delegate = SimpleNamespace(_snapshot_time=point)
    session.__aenter__.return_value = session
    raw = SimpleNamespace(client=SimpleNamespace(start_session=AsyncMock(return_value=session)),
                          command=AsyncMock(return_value={"cursor": {"atClusterTime": point,
                                            "firstBatch": [{"id": OWNER["id"]}]}}))

    async def scope(db, actor):
        assert db._session is session
        return actor, actor["id"], {"is_owner": True}

    async def changed(db, owner):
        assert db._session is session
        session.delegate._snapshot_time = Timestamp(99, 2)
        return {}

    monkeypatch.setattr(pilot, "scope", scope)
    monkeypatch.setattr(pilot, "_read", changed)
    with pytest.raises(HTTPException) as exc:
        await pilot.read_handoff(raw, OWNER)
    assert exc.value.status_code == 503
    raw.client.start_session.assert_awaited_once_with(snapshot=True)
    assert raw.command.await_args.kwargs["session"] is session
    session.delegate._snapshot_time = None
    with pytest.raises(HTTPException) as exc:
        await pilot.read_handoff(raw, OWNER)
    assert exc.value.status_code == 503
    session.delegate._snapshot_time = point
    with pytest.raises(HTTPException) as exc:
        await pilot.read_handoff(raw, dict(OWNER, role="viewer"))
    assert exc.value.status_code == 403
    monkeypatch.setattr(pilot, "TIMEOUT", 0.01)
    monkeypatch.setattr(pilot, "_read", lambda *_: asyncio.sleep(1))
    with pytest.raises(HTTPException) as exc:
        await pilot.read_handoff(raw, OWNER)
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_http_private_roundtrip_single_session(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bson import Timestamp, json_util
    from mongomock_motor import AsyncMongoMockClient

    point = Timestamp(33, 7)
    session = AsyncMock()
    session.delegate = SimpleNamespace(_snapshot_time=point)
    session.__aenter__.return_value = session
    memory = AsyncMongoMockClient().local
    calls = []

    class Traced:
        client = SimpleNamespace(start_session=AsyncMock(return_value=session))
        command = AsyncMock(return_value={"cursor": {"atClusterTime": point,
                            "firstBatch": [{"id": OWNER["id"]}]}})

        def __getitem__(self, name):
            def find(*args, **kwargs):
                assert kwargs.pop("session") is session
                calls.append(name)
                return memory[name].find(*args, **kwargs)
            return SimpleNamespace(name=name, find=find)

    async def scope(db, actor):
        assert db._session is session
        return actor, actor["id"], {"is_owner": True}

    monkeypatch.setattr(pilot, "scope", scope)
    for sku, pid in pilot.PILOT.items():
        identity = dict(sku=sku, salla_product_id=pid, mezan_product_id="mpv2_" + pid)
        await memory.mezan_products_v2.insert_one(dict(user_id=OWNER["id"], **identity))
        await memory[pilot.RECEIPTS].insert_one(dict(
            user_id=OWNER["id"], id=sku, _id=sku, inventory_identity=identity,
            quantity=1, source_type="purchase_invoice", invoice_id="inv", unit_purchase_cost="5.00"))
    await memory.purchase_invoices.insert_one(dict(
        user_id=OWNER["id"], id="inv", supplier_counterparty_id="s", note="PRIVATE"))
    async with httpx.AsyncClient(transport=app(Traced()), base_url="http://test") as api:
        response = await api.get(PATH + "?handoff=pilot13")
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert "PRIVATE" not in response.text and "purchase_invoices" in calls
    data = json_util.loads(response.text)
    assert data["atClusterTime"] == {"t": 33, "i": 7}
    assert data["purchase_parties"] == [{"id": "inv", "supplier_counterparty_id": "s"}]
    expected = data.pop("evidence_sha256")
    assert pilot.sha256(pilot._canonical(data)).hexdigest() == expected


def test_distinct_queries_are_not_merged():
    parts = [dict(collection=name, query_index=i, query={"user_id": "o"}, documents=[])
             for i, name in enumerate(sorted(pilot.FULL | pilot.PROJECTED))]
    parts.append(dict(collection=pilot.RECEIPTS, query_index=20, query={"user_id": "o", "id": "r"},
                      documents=[{"id": "r"}]))
    data = pilot._private({"release": {}}, {"component_units": [], "reservations": []},
                          dict(parts=parts, namespace="test", cluster={}, queries=[], bytes=0), pilot.Timestamp(1, 1))
    first, second = data["originals"][pilot.RECEIPTS]
    assert first["query"] != second["query"] and first["query_index"] != second["query_index"]
    assert first["sha256"] != second["sha256"]
    assert not pilot._safe_projection({"id":{"customer":"private"}}, {"id":1})
