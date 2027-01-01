"""Pilot-13 read-only handoff of native partial issues on real loopback Mongo."""
from copy import deepcopy
import hashlib
import json

from bson import json_util
import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import Response

import inventory_pilot_handoff as pilot
from fulfillment_v2_routes import _inventory_identity_snapshot, _consume_order_inventory_reservations
from inventory_reservation_lifecycle import reconcile_inventory_reservations, consume_inventory_reservations, _hash
from operational_balance_store import digest
from operational_opening_inventory import SCHEMA, place_compiled, stable_configuration_key
from operational_salla_release import ENTRIES, SOURCE
from purchase_receiving_service import stable_id
from .test_customer_return_restock import isolated, inspect, path, evidence
from .test_inventory_pilot_handoff import app, PATH


OWNER = {"id": "test", "role": "owner"}
STAMP = "2027-01-01T01:00:00+00:00"
URL = PATH + "?handoff=pilot13&originals=true"


async def seed(db, *, reserve=True):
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
        line = dict(inventory_identity=identity, quantity=100, unit="piece", kind="product",
                    preparation_state="ready_complete", specifications={}, purchase_configuration={},
                    location_id=sku, warehouse_id="w", unit_cost="6.00", total_cost="600.00")
        compiled = dict(lines=[line], status="approved", batch_id=batch, preview_hash="h",
                        total_quantity=100, currency="SAR", total_cost="600.00", financial_effect="none")
        await db[ENTRIES].insert_one(dict(_id=batch, id=batch, user_id=owner, source_type=SOURCE,
            schema_version=SCHEMA, request_hash="r", preview_hash="h", result=compiled,
            recorded_by=owner, recorded_at=STAMP, financial_effect="none"))
        await db.mezan_products_v2.insert_one(dict(mezan_product_id=product, salla_product_id=pid,
                                                   user_id=owner, product_type="product", sku=sku, name=sku))
        await db.warehouse_locations.insert_one(dict(id=sku, user_id=owner, warehouse_id="w",
                                                     state="empty", occupancy=None))
        await place_compiled(db, owner, compiled, STAMP, batch, source=SOURCE)
    location = await db.warehouse_locations.find_one({"id": sku})
    item = location["occupancy"]["items"][0]
    allocation = dict(receipt_id=item["receipt_id"], lot_id=item["lot_id"], inventory_row_key="receipt:" + item["receipt_id"],
        location_id=sku, warehouse_id="w", item_index=0, quantity=5, eligibility_identity=_inventory_identity_snapshot(item))
    line = dict(order_item_id="line", quantity=5, salla_product_id=pid, mezan_product_id=product, sku=sku,
        requires_branch_inventory=True, inventory_allocations=[allocation], inventory_configuration_keys=[item["configuration_key"]])
    await db.unified_orders.insert_one(dict(user_id=owner, order_number="order", order_date=STAMP,
        order_status_slug="pending_review", g47_salla_snapshot=dict(revision=1, source_updated_at=STAMP, cancelled=False),
        inventory_order_intake=dict(version=1, source_revision=1, state="pending", pending_review_entry=dict(
            source_revision=1, source_updated_at=STAMP, received_at=STAMP, receipt_basis="canonical_commit"))))
    if reserve:
        await reconcile_inventory_reservations(db, user_id=owner, order_number="order", source_revision=1,
                                             source_updated_at=STAMP, lines=[line])
    return sku, pid, allocation


async def read(db, *, originals=True):
    async with httpx.AsyncClient(transport=app(db, OWNER), base_url="http://test") as api:
        result = await api.get(URL if originals else PATH + "?handoff=pilot13")
    assert result.status_code == 200, result.text[:160]
    assert "no-store" in result.headers["cache-control"]
    decoded = json_util.loads(result.text)
    return decoded["payload"] if originals else decoded


def test_partial_issue_cancel_return_replay_has_one_origin_per_issued_slice():
    async def scenario(db, returns):
        sku, pid, allocation = await seed(db)
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="partial-a", line_quantities={"order": {"line": 2}})
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="partial-b", line_quantities={"order": {"line": 1}})
        before = await evidence(db)
        handoff = await read(db)
        assert await evidence(db) == before
        assert handoff["metadata"]["schema"] == "amasi-pilot13-private-originals-v3"
        assert handoff["metadata"]["originals_are_not_additional_movements"] is True
        view = handoff["helper_projection"]
        assert view["lineage_contract"]["version"] == 1
        assert view["lineage_contract"]["native_envelopes_are_not_additional_movements"] is True
        hold, = view["reservations"]
        assert hold["status"] == "active" and hold["reserved_quantity"] == 2
        assert sum(a["quantity"] for a in hold["allocations"]) == 2
        assert sum(a["quantity"] for a in hold["issued_allocations"]) == 3
        origins = view["issue_origins"]
        assert len(origins) == len(view["native_issue_envelopes"]) == 2
        assert sorted(o["allocation_start"] for o in origins) == [0, 1]
        assert all(o["allocation_count"] == 1 and o["same_physical_effect"] for o in origins)
        bindings = handoff["derived_source_issue_bindings"]
        assert len(bindings) == 2 and all(b["stored_mongo_event"] is False for b in bindings)
        assert {i for o in origins for i in o["source_issue_ids"]} == {b["source_issue_id"] for b in bindings}
        raw_hold, = handoff["originals"]["mezan_inventory_reservations_v2"][0]["documents"]
        assert [b["source_issue_id"] for b in bindings] == [stable_id("inventory-issue", str(raw_hold["_id"]), i) for i in range(2)]
        current, = view["current_sources"]
        assert current["source_revision"] == current["hold_source_revision"] == 1
        assert current["current"] is True
        assert (await db.warehouse_locations.find_one({"id": sku}))["occupancy"]["total_quantity"] == 97

        await db.unified_orders.update_one({"order_number": "order"}, {"$set": {
            "g47_salla_snapshot.revision": 2, "g47_salla_snapshot.cancelled": True}})
        await reconcile_inventory_reservations(db, user_id="test", order_number="order", source_revision=2,
            source_updated_at=STAMP, lines=[], cancelled=True)
        await inspect(db, returns, "case", 2)
        await db.return_cases.update_one({"id": "case"}, {"$set": {"selected_items.0.product_id": pid}})
        payload = dict(expected_version=3, order_item_id="line", original_issue_id=bindings[0]["source_issue_id"],
            receipt_id=allocation["receipt_id"], location_id=sku, quantity=2)
        result = await returns.post(path("case") + "/restock", json=payload)
        assert result.status_code == 200, result.text
        assert (await returns.post(path("case") + "/restock", json=payload)).json() == result.json()
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test", batch_id="partial-a")
        before = await evidence(db)
        final = await read(db)
        assert await evidence(db) == before
        assert (await db.warehouse_locations.find_one({"id": sku}))["occupancy"]["total_quantity"] == 99
        assert final["helper_projection"]["actual_restock"][0]["original_issue_id"] == bindings[0]["source_issue_id"]
        assert [b["source_issue_id"] for b in final["derived_source_issue_bindings"]] == [b["source_issue_id"] for b in bindings]
        assert len(final["helper_projection"]["issue_origins"]) == 2
    isolated(scenario)


def test_changed_source_keeps_historical_issue_and_marks_current_hold_stale():
    async def scenario(db, unused):
        await seed(db)
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="partial", line_quantities={"order": {"line": 2}})
        await db.unified_orders.update_one({"order_number": "order"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        view = (await read(db))["helper_projection"]
        assert view["current_sources"][0]["current"] is False
        assert view["current_sources"][0]["source_revision"] == 2
        assert len(view["issue_origins"]) == 1
        assert view["lineage_contract"]["cohort"] == "pilot13"
        assert view["lineage_contract"]["global_history_complete"] is False
    isolated(scenario)


@pytest.mark.parametrize("cancellation", ["mismatch", "missing_source", "missing_fence"])
def test_unknown_or_mismatching_current_cancellation_never_claims_current(cancellation):
    async def scenario(db, unused):
        await seed(db)
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="partial", line_quantities={"order": {"line": 2}})
        if cancellation == "mismatch":
            await db.unified_orders.update_one({"order_number": "order"}, {"$set": {"g47_salla_snapshot.cancelled": True}})
        elif cancellation == "missing_source":
            await db.unified_orders.update_one({"order_number": "order"}, {"$unset": {"g47_salla_snapshot.cancelled": ""}})
        else:
            await db.mezan_fulfillment_decisions_v2.update_one({"order_number": "order"}, {"$unset": {
                "inventory_source_fence.cancelled": ""}})
        before = await evidence(db)
        snapshot = await read(db)
        current, = snapshot["helper_projection"]["current_sources"]
        assert current["current"] is False
        assert current["cancelled"] is (None if cancellation == "missing_source" else cancellation == "mismatch")
        if cancellation == "missing_fence":
            assert current["fence_cancelled"] is None
        assert len(snapshot["helper_projection"]["issue_origins"]) == 1
        assert len(snapshot["derived_source_issue_bindings"]) == 1
        assert await evidence(db) == before
    isolated(scenario)


def test_inspected_partial_return_while_active_hold_preserves_remainder():
    async def scenario(db, returns):
        sku, pid, allocation = await seed(db)
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="partial", line_quantities={"order": {"line": 2}})
        issued = (await read(db))["derived_source_issue_bindings"][0]["source_issue_id"]
        await inspect(db, returns, "case", 1)
        await db.return_cases.update_one({"id": "case"}, {"$set": {"selected_items.0.product_id": pid}})
        payload = dict(expected_version=3, order_item_id="line", original_issue_id=issued,
            receipt_id=allocation["receipt_id"], location_id=sku, quantity=1)
        result = await returns.post(path("case") + "/restock", json=payload)
        assert result.status_code == 200, result.text
        before = await evidence(db)
        snapshot = await read(db)
        assert await evidence(db) == before
        hold, = snapshot["helper_projection"]["reservations"]
        assert hold["status"] == "active" and hold["reserved_quantity"] == 3
        assert sum(a["quantity"] for a in hold["allocations"]) == 3
        assert sum(a["quantity"] for a in hold["issued_allocations"]) == 2
        assert snapshot["helper_projection"]["actual_restock"][0]["original_issue_id"] == issued
        assert (await db.warehouse_locations.find_one({"id": sku}))["occupancy"]["total_quantity"] == 99
        assert (await returns.post(path("case") + "/restock", json=payload)).json() == result.json()
        assert await evidence(db) == before
    isolated(scenario)


def test_new_issue_after_snapshot_anchor_is_recovered_by_next_full_snapshot(monkeypatch):
    async def scenario(db, unused):
        await seed(db)
        original = pilot._read

        async def during(scoped, owner):
            await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
                batch_id="late", line_quantities={"order": {"line": 2}})
            return await original(scoped, owner)

        with monkeypatch.context() as patch:
            patch.setattr(pilot, "_read", during)
            old = await read(db)
        assert old["helper_projection"]["issue_origins"] == []
        first = await read(db)
        second = await read(db)
        assert len(first["helper_projection"]["issue_origins"]) == 1
        assert first["helper_projection"]["issue_origins"] == second["helper_projection"]["issue_origins"]
        assert first["derived_source_issue_bindings"] == second["derived_source_issue_bindings"]
    isolated(scenario)


def test_positive_legacy_conversion_marker_preserves_ids_without_reissuing_prefix():
    async def scenario(db, unused):
        sku, pid, allocation = await seed(db, reserve=False)
        legacy = dict(user_id="test", id="legacy-hold", order_number="order", line_key="line", status="active",
            product_id=pid, mezan_product_id="mpv2_" + pid, sku=sku, quantity=2,
            allocations=[dict(deepcopy(allocation), quantity=2)])
        await db.mezan_inventory_reservations_v2.insert_one(legacy)
        await _consume_order_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test", batch_id="legacy")
        old = await read(db)
        assert old["metadata"]["schema"] == "amasi-pilot13-private-originals-v2"
        original_id = old["derived_source_issue_bindings"][0]["source_issue_id"]
        line = dict(order_item_id="line", quantity=5, salla_product_id=pid, mezan_product_id="mpv2_" + pid,
            sku=sku, requires_branch_inventory=True, inventory_allocations=[allocation])
        await reconcile_inventory_reservations(db, user_id="test", order_number="order", source_revision=1,
            source_updated_at=STAMP, lines=[line])
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="native", line_quantities={"order": {"line": 1}})
        snapshot = await read(db)
        origins = snapshot["helper_projection"]["issue_origins"]
        adopted, = [o for o in origins if o["origin"] == "legacy_issue_origin"]
        native, = [o for o in origins if o["origin"] == "inventory_issue"]
        assert adopted["source_issue_ids"] == [original_id] and adopted["stored_mongo_event"] is False
        assert native["allocation_start"] == adopted["allocation_count"] == 1
        assert snapshot["derived_source_issue_bindings"][0]["source_issue_id"] == original_id
        assert (await db.warehouse_locations.find_one({"id": sku}))["occupancy"]["total_quantity"] == 97
        before = await evidence(db)
        assert (await read(db))["helper_projection"]["issue_origins"] == origins
        assert await evidence(db) == before
        original = await db.mezan_inventory_reservations_v2.find_one({"id": "legacy-hold"})
        for field, value in (("allocations_hash", "0" * 64), ("consumed_by", "different-actor"),
                             ("consumed_batch_id", "other-batch"), ("consumed_at", "2099-01-01T00:00:00+00:00"),
                             ("consumed_by", None)):
            await db.mezan_inventory_reservations_v2.update_one({"id": "legacy-hold"}, {"$set": {
                "legacy_issue_origin." + field: value}})
            before = await evidence(db)
            async with httpx.AsyncClient(transport=app(db, OWNER), base_url="http://test") as api:
                result = await api.get(URL)
            assert result.status_code == 409, field
            assert await evidence(db) == before
            await db.mezan_inventory_reservations_v2.replace_one({"_id": original["_id"]}, deepcopy(original))
    isolated(scenario)


@pytest.mark.parametrize("corruption", ["slice", "event", "private", "missing_event", "duplicate", "orphan", "unmarked_prefix",
                                      "actor", "operation_time", "negative_allocation"])
def test_unproved_crosswalk_and_private_shape_fail_closed(corruption):
    async def scenario(db, unused):
        await seed(db)
        await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
            batch_id="partial", line_quantities={"order": {"line": 2}})
        if corruption == "slice":
            await db.mezan_inventory_reservations_v2.update_one({"order_number": "order"}, {"$set": {
                "issue_operations.0.allocation_count": 2}})
        elif corruption == "event":
            await db.warehouse_location_events.update_one({"event_type": "inventory_issue"}, {"$set": {"quantity_after": 3}})
        elif corruption == "private":
            await db.mezan_inventory_reservations_v2.update_one({"order_number": "order"}, {"$set": {"private_note": "PRIVATE"}})
        elif corruption == "missing_event":
            await db.warehouse_location_events.delete_one({"event_type": "inventory_issue"})
        elif corruption == "actor":
            await db.warehouse_location_events.update_one({"event_type": "inventory_issue"}, {"$set": {
                "recorded_by": "different-actor"}})
        elif corruption == "operation_time":
            await db.mezan_inventory_reservations_v2.update_one({"order_number": "order"}, {"$set": {
                "issue_operations.0.occurred_at": "2099-01-01T00:00:00+00:00"}})
        elif corruption == "negative_allocation":
            event = await db.warehouse_location_events.find_one({"event_type": "inventory_issue"})
            parts = [dict(deepcopy(event["allocations"][0]), quantity=q) for q in (-1, 3)]
            await db.mezan_inventory_reservations_v2.update_one({"order_number": "order"}, {"$set": {
                "issued_allocations": parts, "issue_operations.0.allocation_count": 2}})
            event["allocations"] = parts
            event_id = "inventory-lifecycle:" + _hash(["test", "order", event["reservation_id"], "inventory_issue",
                event["source_revision"], event["batch_id"], [], parts])
            await db.warehouse_location_events.delete_one({"_id": event["_id"]})
            event.update(_id=event_id, id=event_id)
            await db.warehouse_location_events.insert_one(event)
        elif corruption in {"duplicate", "orphan"}:
            clone = await db.warehouse_location_events.find_one({"event_type": "inventory_issue"})
            clone.update(_id="inventory-lifecycle:" + "a" * 64, id="inventory-lifecycle:" + "a" * 64)
            if corruption == "orphan":
                clone["reservation_id"] = "missing-hold"
            await db.warehouse_location_events.insert_one(clone)
        else:
            await db.warehouse_location_events.delete_one({"event_type": "inventory_issue"})
            await db.mezan_inventory_reservations_v2.update_one({"order_number": "order"}, {"$set": {"issue_operations": []}})
        before = await evidence(db)
        async with httpx.AsyncClient(transport=app(db, OWNER), base_url="http://test") as api:
            result = await api.get(URL)
        assert result.status_code == 409 and "PRIVATE" not in result.text
        assert await evidence(db) == before
    isolated(scenario)


def verified_identity():
    return dict(verified_identity_available=True, source_git_sha="c" * 40,
                release_id="rg5-" + "d" * 64, protocol_version=5)


@pytest.mark.parametrize("lifecycle", [False, True])
def test_raw_byte_helper_forwards_exact_canonical_envelope_through_http(monkeypatch, lifecycle):
    async def scenario(db, unused):
        await seed(db, reserve=lifecycle)
        await db.users.update_one({"id": "test"}, {"$set": {"is_active": True}})
        monkeypatch.setattr("release_identity.BOOT_RELEASE_IDENTITY", verified_identity())
        original = pilot._canonical
        captured, results = [], []

        def canonical(value):
            encoded = original(value)
            if isinstance(value, dict) and value.get("hash_algorithm") == "sha256":
                captured.append(encoded)
            return encoded

        monkeypatch.setattr(pilot, "_canonical", canonical)
        raw_api = FastAPI()

        @raw_api.get("/captured-bytes")
        async def raw_endpoint():
            result = await pilot.read_handoff_bytes(db, OWNER,
                expected_source_git_sha="c" * 40, expected_reader_sha256=pilot.sha256(pilot.Path(pilot.__file__).read_bytes()).hexdigest())
            results.append(result)
            return Response(result["original_envelope_raw"], media_type="application/json")

        before = await evidence(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=raw_api), base_url="http://test") as api:
            response = await api.get("/captured-bytes")
        assert response.status_code == 200, response.text[:160]
        result, = results
        assert captured and all(raw == response.content for raw in captured)
        assert result["original_envelope_raw"] == response.content
        assert await evidence(db) == before
        envelope = json.loads(response.content)
        metadata = envelope["payload"]["metadata"]
        stamp = metadata["atClusterTime"]["$timestamp"]
        assert type(stamp["t"]) is int and type(stamp["i"]) is int
        assert original(json.loads(response.content)) != response.content  # Reencoding would double-wrap timestamp numerics.
        manifest = result["manifest_fields"]
        assert manifest["atClusterTime"] == metadata["atClusterTime"]
        assert manifest["sha256"] == hashlib.sha256(response.content).hexdigest()
        assert manifest["bytes"] == len(response.content)
        assert manifest["payload_sha256"] == envelope["payload_sha256"]
        assert manifest["deployment_git_sha"] is None and manifest["deployment_identity_available"] is False
        assert result["source_identity"]["source_git_sha"] == "c" * 40
        assert result["source_identity"]["deployment_git_sha"] is None
        assert result["source_identity"]["deployment_identity_available"] is False
        assert result["profile"]["source_pin_count"] == (22 if lifecycle else 21)
        assert result["profile"]["private_schema"] == metadata["schema"]
        assert result["observed_at"] == metadata["created_at"]
        assert len(json.dumps(manifest, allow_nan=False).encode()) < pilot.MAX_BYTES

        # The owner-JWT GET still returns its existing JSON envelope and profile.
        async with httpx.AsyncClient(transport=app(db, OWNER), base_url="http://test") as api:
            legacy_response = await api.get(URL)
        assert legacy_response.status_code == 200
        legacy = json_util.loads(legacy_response.text)
        assert legacy["payload"]["metadata"]["schema"] == metadata["schema"]
        assert "original_envelope_raw" not in legacy and "manifest_fields" not in legacy
    isolated(scenario)


@pytest.mark.parametrize("failure", ["source_pin", "reader_pin", "unverified", "inactive", "active_unknown"])
def test_raw_byte_helper_requires_verified_pins_and_fresh_active_owner(monkeypatch, failure):
    async def scenario(db, unused):
        await seed(db)
        identity = verified_identity()
        if failure != "active_unknown":
            await db.users.update_one({"id": "test"}, {"$set": {"is_active": failure != "inactive"}})
        if failure == "unverified":
            identity["verified_identity_available"] = False
        monkeypatch.setattr("release_identity.BOOT_RELEASE_IDENTITY", identity)
        before = await evidence(db)
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as raised:
            await pilot.read_handoff_bytes(db, OWNER,
                expected_source_git_sha=("a" if failure == "source_pin" else "c") * 40,
                expected_reader_sha256="0" * 64 if failure == "reader_pin" else pilot.sha256(pilot.Path(pilot.__file__).read_bytes()).hexdigest())
        assert raised.value.status_code == (403 if failure in {"inactive", "active_unknown"} else 409)
        assert await evidence(db) == before
    isolated(scenario)
