"""Reader delta only: persisted native issues and returns on a disposable Mongo replica."""
import hashlib
import json

import httpx
from fastapi import HTTPException
import pytest

import inventory_pilot_handoff as pilot
from fulfillment_v2_routes import _consume_order_inventory_reservations, _inventory_identity_snapshot
from inventory_write_gate import admitted
from operational_balance_store import digest
from operational_opening_inventory import SCHEMA, place_compiled, stable_configuration_key
from operational_salla_release import ENTRIES, SOURCE
from purchase_receiving_service import stable_id
from .test_customer_return_restock import isolated, inspect, path
from .test_inventory_pilot_handoff import app, PATH

OWNER = {"id": "test", "role": "owner"}
URL = PATH + "?handoff=pilot13"


async def issued(db, api):
    owner = OWNER["id"]
    await db.users.insert_one(dict(OWNER))
    await db.mz2_atomic_owners.insert_one(dict(_id=owner, physical_inventory_writes_paused=False,
                                             inventory_control_revision=1, writes_paused=True))
    await db.warehouse_locations_warehouses.insert_one(dict(user_id=owner, id="w", status="active"))
    for sku, pid in pilot.PILOT.items():
        product = "mpv2_" + pid
        token = "salla-opening-" + hashlib.sha256(json.dumps([pid, ""], separators=(",", ":")).encode()).hexdigest()
        batch = digest([SOURCE, owner, token])
        identity = dict(item_type="product", product_id=product, mezan_product_id=product, salla_variant_id=None,
                        sku=sku, configuration_key=stable_configuration_key(product, None, sku, {}))
        line = dict(inventory_identity=identity, quantity=10, unit="piece", kind="product",
                    preparation_state="ready_complete", specifications={}, purchase_configuration={},
                    location_id=sku, warehouse_id="w", unit_cost="6.00", total_cost="60.00")
        compiled = dict(lines=[line], status="approved", batch_id=batch, preview_hash="h",
                        total_quantity=10, currency="SAR", total_cost="60.00", financial_effect="none")
        await db[ENTRIES].insert_one(dict(_id=batch, id=batch, user_id=owner, source_type=SOURCE,
            schema_version=SCHEMA, request_hash="r", preview_hash="h", result=compiled,
            recorded_by=owner, recorded_at="now", financial_effect="none"))
        await db.mezan_products_v2.insert_one(dict(mezan_product_id=product, salla_product_id=pid,
                                                   user_id=owner, product_type="product", sku=sku, name=sku))
        await db.warehouse_locations.insert_one(dict(id=sku, user_id=owner, warehouse_id="w",
                                                     state="empty", occupancy=None))
        await place_compiled(db, owner, compiled, "now", batch, source=SOURCE)
    loc = await db.warehouse_locations.find_one({"id": sku})
    item = loc["occupancy"]["items"][0]
    rid = item["receipt_id"]
    allocation = dict(receipt_id=rid, lot_id=rid, inventory_row_key="receipt:"+rid, location_id=sku,
                      warehouse_id="w", quantity=3, eligibility_identity=_inventory_identity_snapshot(item))
    hold = dict(id="hold", user_id=owner, order_number="order", line_key="line", status="active",
                product_id=pid, mezan_product_id=product, sku=sku, quantity=3, allocations=[allocation])
    await db.mezan_inventory_reservations_v2.insert_one(hold)
    await admitted(db, owner, "fixture", lambda: _consume_order_inventory_reservations(
        db, user_id=owner, order_numbers=["order"], actor_id=owner, batch_id="batch"))
    await inspect(db, api, "case", 2, 1)
    await db.return_cases.update_one({"id": "case"}, {"$set": {
        "selected_items.0.product_id": pid, "selected_items.0.sku": sku, "employee_note": "PRIVATE"}})
    return dict(expected_version=3, order_item_id="line", original_issue_id=stable_id(
        "inventory-issue", str(hold["_id"]), 0), receipt_id=rid, location_id=sku, quantity=2)


async def post(api, payload):
    response = await api.post(path("case")+"/restock", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_committed_native_event_exactly_once_at_pinned_point(monkeypatch):
    async def scenario(db, api):
        payload = await issued(db, api)
        await db.warehouse_location_events.insert_many([
            dict(user_id="test", receipt_id=payload["receipt_id"], event_type="financial_refund", id="refund"),
            dict(user_id="other", receipt_id=payload["receipt_id"], event_type="customer_return_restock", id="PRIVATE")])
        before = await pilot.read_handoff(db, OWNER)
        assert before["actual_restock"] is None
        original = pilot._read
        committed = []

        async def during(scoped, owner):
            committed.append(await post(api, payload))
            return await original(scoped, owner)

        with monkeypatch.context() as patch:
            patch.setattr(pilot, "_read", during)
            pinned = await pilot.read_handoff(db, OWNER)
        assert pinned["actual_restock"] is None
        event, = committed
        from bson import json_util
        import json
        wire = await pilot.read_handoff(db, OWNER, originals=True)
        private = json_util.loads(json.dumps(wire))["payload"]
        assert pilot.sha256(pilot._canonical(private)).hexdigest() == wire["payload_sha256"]
        assert len(private["helper_projection"]["source_lines"]) == 13
        assert any(q["collection"] == ENTRIES and not q["original_reread"] for q in private["metadata"]["queries"])
        assert private["helper_projection"]["actual_restock"] == [event]
        bindings = private["derived_source_issue_bindings"]
        binding, = bindings
        assert binding["source_issue_id"] == event["original_issue_id"]
        assert binding["consumed_batch_id"] == event["consumed_batch_id"]
        assert binding["proof_id"] == event["proof_id"] and binding["occurred_at"]
        assert binding["reservation_id"] == event["reservation_id"] and not binding["stored_mongo_event"]
        cases, = private["originals"]["return_cases"]
        assert cases["shape"] == "original_source_projection" and cases["count"] == 1
        assert "employee_note" not in cases["documents"][0]
        movements, = private["originals"]["warehouse_location_events"]
        assert sum(d["id"] == event["id"] for d in movements["documents"]) == 1
        await db.warehouse_location_events.update_one({"id": event["id"]}, {"$set": {"employee_note": "PRIVATE"}})
        async with httpx.AsyncClient(transport=app(db, OWNER), base_url="http://test") as reader:
            for _ in range(2):
                response = await reader.get(URL)
                assert response.status_code == 200, response.text
                assert "no-store" in response.headers["cache-control"] and "PRIVATE" not in response.text
                data = response.json()
                assert data["actual_restock"] == [event]
                assert all(e["id"] != event["id"] for e in data["warehouse_events"])
                assert data["actual_restock_coverage"]["component_consumption"] == "held"
                assert data["actual_restock_coverage"]["absence_is_zero"] is False
                assert len(data["receipts"]) == len(data["products"]) == 13
                assert all(k not in event for k in ("amounts", "unit_cost", "cost_price"))
                assert event["proof_id"] == payload["receipt_id"]
                assert event["original_issue_id"] == payload["original_issue_id"]
    isolated(scenario)


async def refused(db):
    with pytest.raises(HTTPException) as exc:
        await pilot.read_handoff(db, OWNER)
    assert exc.value.status_code == 409 and exc.value.detail == "pilot13_evidence_unresolved"


def test_conflicts_never_appear_as_absence_or_accepted_credit():
    async def scenario(db, api):
        payload = await issued(db, api)
        event = await post(api, payload)
        origin = {"id": event["id"]}
        for name, selector, changes in [
            ("warehouse_location_events", origin, {"status": "pending"}),
            ("warehouse_location_events", origin, {"original_issue_id": "unrelated"}),
            ("warehouse_location_events", origin, {"recorded_by": "other"}),
            ("warehouse_location_events", origin, {"proof_id": "other"}),
            ("warehouse_location_events", origin, {"allocation_index": True}),
            ("warehouse_location_events", origin, {"location_id": "other"}),
            ("warehouse_location_events", origin, {"case_id": "other"}),
            ("warehouse_location_events", origin, {"financial_effect": "refund"}),
            ("warehouse_location_events", origin, {"quantity": 4}),
            ("warehouse_location_events", origin, {"quantity": 1}),
            ("warehouse_location_events", origin, {"user_id": "other"}),
            ("return_cases", {"id": "case"}, {"events.1.quantity": 1}),
            ("return_cases", {"id": "case"}, {"events.1.allocation_index": False}),
            ("return_cases", {"id": "case"}, {"order_number": "wrong"}),
            ("return_cases", {"id": "case"}, {"user_id": "other"}),
            ("return_cases", {"id": "case"}, {"events": []}),
            ("mezan_inventory_reservations_v2", {"id": "hold"}, {"status": "active"}),
            ("mezan_inventory_reservations_v2", {"id": "hold"}, {"line_key": "other"}),
            ("mezan_inventory_reservations_v2", {"id": "hold"}, {"allocations.0.lot_id": "wrong"}),
            (pilot.RECEIPTS, {"id": payload["receipt_id"]}, {"source_id": "wrong-batch"}),
            (pilot.RECEIPTS, {"id": payload["receipt_id"]}, {"source_type": "standalone_inventory_purchase_receipt"}),
            (pilot.RECEIPTS, {"id": payload["receipt_id"]}, {"warehouse_id": "wrong"}),
            (pilot.RECEIPTS, {"id": payload["receipt_id"]}, {"quantity": 1}),
        ]:
            doc = await db[name].find_one(selector)
            await db[name].update_one(selector, {"$set": changes})
            await refused(db)
            await db[name].replace_one({"_id": doc["_id"]}, doc)
        assert (await pilot.read_handoff(db, OWNER))["actual_restock"] == [event]
    isolated(scenario)


def test_mirrors_cannot_double_credit_one_issue_or_supply_an_orphan():
    from customer_return_restock import movement_id, case_event

    async def scenario(db, api):
        payload = await issued(db, api)
        first = await post(api, payload)
        second_id = movement_id("test", "second", first["original_issue_id"])
        second = dict(first, id=second_id, case_id="second")
        await db.return_cases.insert_one(dict(id="second", user_id="test", version=4,
                                              order_number="order", events=[case_event(second)]))
        await refused(db)
        await db.warehouse_location_events.insert_one(dict(second, _id=second_id, user_id="test"))
        await refused(db)  # 2 + 2 > 3 issued, even with matching case copies
        await db.warehouse_location_events.delete_one({"_id": second_id})
        await db.return_cases.delete_one({"id": "second"})
        await db.return_cases.update_one({"id": "case"}, {"$push": {"events": case_event(first)}})
        await refused(db)
    isolated(scenario)
