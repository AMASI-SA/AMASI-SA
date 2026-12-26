import asyncio
import hashlib
import json
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch

import pytest


def test_salla_opening_before_cutover():
    from operational_balance_store import digest
    from operational_opening_inventory import SCHEMA, RECEIPTS, place_compiled
    from operational_salla_release import ENTRIES, SOURCE, releases
    from fulfillment_v2_routes import _inventory_eligibility

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self, length):
            return self.rows[:length]

    class Collection(list):
        def find(self, query, projection=None):
            return Cursor(self)

        async def insert_one(self, row):
            self.append(row)

        async def update_one(self, query, update):
            if "$push" in update:
                self.append(update["$push"]["occupancy.items"])
            return type("Placed", (), {"matched_count": 1})()

    from collections import defaultdict
    db = defaultdict(Collection)
    owner = "test"
    token = "salla-opening-" + hashlib.sha256(b'["123",""]').hexdigest()
    batch = digest([SOURCE, owner, token])
    identity = dict(item_type="product", product_id="p", mezan_product_id="p",
                    salla_variant_id=None, sku="test", configuration_key="key")
    line = dict(inventory_identity=identity, quantity=41, unit="piece", kind="product",
                preparation_state="ready_complete", specifications={}, purchase_configuration={},
                location_id="l", warehouse_id="w", unit_cost="6.00", total_cost="246.00")
    compiled = dict(lines=[line], status="approved", batch_id=batch, preview_hash="h",
                    total_quantity=41, currency="SAR", total_cost="246.00", financial_effect="none")
    db[ENTRIES].append(dict(_id=batch, id=batch, user_id=owner, source_type=SOURCE,
                            schema_version=SCHEMA, request_hash="r", preview_hash="h", result=compiled,
                            recorded_by=owner, recorded_at="now", financial_effect="none"))
    db["warehouse_locations_warehouses"].append(dict(id="w", user_id=owner))
    db["mezan_products_v2"].append(dict(mezan_product_id="p", salla_product_id="123", user_id=owner))
    from operational_opening_inventory import stable_configuration_key
    from option_preparation_policy import FIELD
    config = dict(state="raw", inputs=[], selections=[], deferred_option_ids=["card"])
    line.update(purchase_configuration=config, preparation_state="requires_preparation", purchase_option_labels=[],
                deferred_option_labels=[dict(option_id="card", name="كرت إهداء")])
    identity["configuration_key"] = stable_configuration_key("p", None, "test", config)
    options = [{"id":"card","name":"كرت إهداء"}]
    db["mezan_products_v2"][0][FIELD] = dict(revision=1,token=digest(["p","123",options]), updated_by=owner, default_route="direct_assembly",
                                            options=[dict(id="card",name="كرت إهداء",physical=False,route="direct_assembly")])
    asyncio.run(place_compiled(db, owner, compiled, "now", batch, source=SOURCE))
    item = db["warehouse_locations"][0]
    rid = item["receipt_id"]
    loc = dict(id="l", warehouse_id="w", state="occupied", occupancy=dict(items=[item], total_quantity=41))
    evidence = {("l", rid): db[RECEIPTS]}

    def read():
        with patch("option_preparation_policy._catalog", return_value={"options":options}):
            evidence["verified_salla_openings"] = asyncio.run(releases(db, owner, [loc], evidence))
        return _inventory_eligibility(loc, item, evidence)

    assert _inventory_eligibility(loc, item, evidence)
    assert read() is None
    assert evidence["verified_salla_openings"]["l", rid]["amounts"]["operational_inventory_value"] == "246.00"
    from salla_stock_opening import physical_key
    product = db["mezan_products_v2"][0]
    product["type"] = "service"
    assert read()
    db["mezan_salla_opening_reviews_v1"].append(dict(_id=physical_key(owner, product), user_id=owner,
        physical=True, revision=1, product="p", provider_id="123"))
    assert read() is None
    with patch.dict(product[FIELD]["options"][0], physical=True):
        assert read()
    from option_preparation_policy import resolve
    row = dict(item, key="receipt:"+rid, warehouse_id="w", partial_product_ids={"p"}, on_hand=41, remaining=41)
    plan = resolve(product[FIELD], {"كرت إهداء":"ألف مبروك"}, {"mezan_product_id":"p"}, 1, [row])
    assert plan["route"] == "direct_assembly"
    loc["inspection_status"] = "failed"
    assert read()
    del loc["inspection_status"]
    item["quantity"] = loc["occupancy"]["total_quantity"] = 40
    assert read()
    alloc = dict(receipt_id=rid, location_id="l", inventory_row_key="receipt:" + rid, quantity=1)
    db["mezan_inventory_reservations_v2"].append(dict(user_id=owner, order_number="o", status="consumed",
        allocations=[alloc], consumed_batch_id="b", consumed_at="now"))
    assert read() is None
    assert evidence["verified_salla_openings"]["l", rid]["amounts"]["operational_inventory_value"] == "240.00"
    with patch.dict(line, unit_cost="13.00"):
        assert read()
    with patch.dict(item, condition="damaged"):
        assert read()
    with patch.dict(db[ENTRIES][0], recorded_by="different"):
        assert read()
    db["mz2_opening_inventory_initializations"].append({"user_id": owner})
    assert read()
    assert len(db[RECEIPTS]) == 1


async def consumed_product_fixture(db=None, *, direct=0):
    """Use native opening/allocation/planning in the supplied isolated test DB."""
    from operational_balance_store import digest
    from operational_opening_inventory import SCHEMA, RECEIPTS, place_compiled, stable_configuration_key
    from operational_salla_release import SOURCE, ENTRIES, releases
    from bundle_fulfillment_v2 import inventory_lots, allocate_leaves
    from stock_component_consumption_service import UNITS, _id, _plan_deductions

    if db is None:
        from mongomock_motor import AsyncMongoMockClient
        db = AsyncMongoMockClient()["salla_consumed_product"]
    owner = "test"
    pid, provider, variant = "product", "123", "v1"
    token = "salla-opening-" + hashlib.sha256(json.dumps([provider, variant], separators=(",", ":")).encode()).hexdigest()
    batch = digest([SOURCE, owner, token])
    identity = dict(item_type="product", product_id=pid, mezan_product_id=pid,
                    salla_variant_id=variant, sku="fixture-v1",
                    configuration_key=stable_configuration_key(pid, variant, "fixture-v1", {}))
    line = dict(inventory_identity=identity, quantity=10, unit="piece", kind="product",
                preparation_state="ready_complete", specifications={}, purchase_configuration={},
                location_id="l", warehouse_id="w", unit_cost="6.00", total_cost="60.00")
    compiled = dict(lines=[line], status="approved", batch_id=batch, preview_hash="h",
                    total_quantity=10, currency="SAR", total_cost="60.00", financial_effect="none")
    await db[ENTRIES].insert_one(dict(_id=batch, id=batch, user_id=owner, source_type=SOURCE,
        schema_version=SCHEMA, request_hash="r", preview_hash="h", result=deepcopy(compiled),
        recorded_by=owner, recorded_at="now", financial_effect="none"))
    await db["warehouse_locations_warehouses"].insert_one(dict(id="w", user_id=owner))
    await db["mezan_products_v2"].insert_one(dict(mezan_product_id=pid, salla_product_id=provider,
        user_id=owner, product_type="product", variants=[{"id": "v1"}, {"id": "v2"}]))
    await db["warehouse_locations"].insert_one(dict(id="l", user_id=owner, warehouse_id="w", state="empty", occupancy=None))
    await place_compiled(db, owner, compiled, "now", batch, source=SOURCE)
    location = await db["warehouse_locations"].find_one({"id": "l"})
    rid = location["occupancy"]["items"][0]["receipt_id"]
    proof = await db[RECEIPTS].find_one({"_id": rid})
    evidence = {("l", rid): [proof]}
    assert ("l", rid) in await releases(db, owner, [location], evidence)
    unit_id = _id("component_unit", owner, "fixture-order", "fixture-line", 1)
    leaves, allocations = await allocate_leaves(db, owner, [{
        "leaf_id": "product-leaf", "kind": "product", "product_id": pid,
        "mezan_product_id": pid, "salla_product_id": provider, "variant_id": variant,
        "quantity": "2", "sourcing_mode": "stock", "customization": {},
    }], await inventory_lots(db, owner, [], pin=False), unit_id=unit_id)
    allocation, = allocations
    assert allocation["inventory_identity"] == dict(item_type="product", product_id=pid,
                                                    salla_product_id=provider, variant_id=variant)
    assert allocation["lot_id"] == rid and allocation["quantity"] == "2"
    assert allocation["resource_id"].startswith("bundle-product:")
    bundle = dict(bundle_leaves=leaves, bundle_revision=1)
    unit = dict(_id=unit_id, user_id=owner, plan_id=_id("component_plan", owner, "fixture-order"),
        order_id="fixture-order", order_line_id="fixture-line", unit_index=1, product_id="fixture-bundle",
        variant_id=None, selected_context=[], resource_demands=[], prebuilt=None, state="reserved",
        consumption_id=_id("component_consumption", unit_id, [], bundle), created_at="now",
        allocations=allocations, **bundle)
    await db[UNITS].insert_one(deepcopy(unit))
    before = await db["warehouse_locations"].find_one({"id": "l"})
    planned, = await _plan_deductions(db, owner, allocations)
    assert await db["warehouse_locations"].find_one({"id": "l"}) == before
    assert planned["occupancy"]["items"][0]["quantity"] == 8
    location["occupancy"] = deepcopy(planned["occupancy"])
    location["occupancy"]["items"][0]["quantity"] -= direct
    location["occupancy"]["total_quantity"] -= direct
    await db["warehouse_locations"].update_one({"id": "l"}, {"$set": {"occupancy": location["occupancy"]}})
    unit.update(state="consumed", consumed_at="2026-12-26T12:00:00+00:00", actor_id=owner)
    await db[UNITS].replace_one({"_id": unit_id}, deepcopy(unit))
    if direct:
        await db["mezan_inventory_reservations_v2"].insert_one(dict(user_id=owner, status="consumed",
            order_number="direct-order", consumed_batch_id="direct-batch", consumed_at="now",
            allocations=[dict(receipt_id=rid, location_id="l", inventory_row_key="receipt:" + rid, quantity=direct)]))
    return db, owner, location, rid, evidence, unit


def offline(coro):
    async def run():
        # Let Windows initialize its local event-loop self-pipe first.
        with patch("socket.socket.connect", side_effect=AssertionError("No network in this fixture")):
            return await coro
    return asyncio.run(run())


@pytest.mark.parametrize("mode", ["bundle", "ordinary", "mixed"])
def test_native_consumed_product_remainder(mode):
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        from fulfillment_v2_routes import _inventory_eligibility
        from bundle_fulfillment_v2 import inventory_lots
        db, owner, location, rid, evidence, unit = await consumed_product_fixture(direct=1 if mode == "mixed" else 0)
        if mode == "ordinary":
            await db[UNITS].delete_many({})
            await db["mezan_inventory_reservations_v2"].insert_one(dict(user_id=owner, status="consumed",
                order_number="direct-order", consumed_batch_id="direct-batch", consumed_at="now",
                allocations=[dict(receipt_id=rid, location_id="l", inventory_row_key="receipt:" + rid, quantity=2)]))
        before = {name: await db[name].find({}).to_list(None) for name in await db.list_collection_names()}
        released = await releases(db, owner, [location], evidence)
        expected = 7 if mode == "mixed" else 8
        assert ("l", rid) in released
        assert released["l", rid]["amounts"]["operational_inventory_value"] == f"{expected * 6}.00"
        evidence["verified_salla_openings"] = released
        assert _inventory_eligibility(location, location["occupancy"]["items"][0], evidence) is None
        lots = await inventory_lots(db, owner, [], pin=False)
        assert lots[0]["available"] == Decimal(expected)
        assert before == {name: await db[name].find({}).to_list(None) for name in await db.list_collection_names()}
    offline(run())


@pytest.mark.parametrize("mode", ["bundle", "ordinary", "mixed"])
def test_consumed_product_remainder_real_mongo_snapshot(mode):
    from tests.test_operational_balance_integration import run

    async def scenario(db):
        from bundle_fulfillment_v2 import inventory_lots
        from operational_inventory_projection import projection
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS

        db, owner, location, rid, evidence, unit = await consumed_product_fixture(
            db, direct=1 if mode == "mixed" else 0)
        await db["mezan_products_v2"].update_one(
            {"user_id": owner, "mezan_product_id": "product"}, {"$set": {"name": "Fixture product"}})
        await db["warehouse_locations_warehouses"].update_one(
            {"user_id": owner, "id": "w"}, {"$set": {"name": "Fixture warehouse"}})
        if mode == "ordinary":
            await db[UNITS].delete_many({})
            await db["mezan_inventory_reservations_v2"].insert_one(dict(user_id=owner, status="consumed",
                order_number="direct-order", consumed_batch_id="direct-batch", consumed_at="now",
                allocations=[dict(receipt_id=rid, location_id="l", inventory_row_key="receipt:" + rid, quantity=2)]))

        async def all_collections():
            return {name: await db[name].find({}).sort("_id", 1).to_list(None)
                    for name in sorted(await db.list_collection_names())}

        before = await all_collections()
        expected = 7 if mode == "mixed" else 8
        assert location["occupancy"]["items"][0]["quantity"] == expected
        assert ("l", rid) in await releases(db, owner, [location], evidence)
        lots = await inventory_lots(db, owner, [], pin=False)
        assert len(lots) == 1 and lots[0]["available"] == Decimal(expected)
        # Actual Motor session + snapshot transaction, including the new
        # consumed-unit query and its explicit nested-field BSON projection.
        result = await projection(db, owner)
        row, = result["items"]
        assert row["product_id"] == "product" and row["variant_id"] == "v1"
        assert row["location_id"] == "l"
        assert row["physical"] == row["available"] == expected
        assert row["reserved"] == row["held"] == 0
        assert row["fulfillment_eligible"] is True
        assert row["availability_issues"] == []
        assert await all_collections() == before

    run(scenario)


@pytest.mark.parametrize("path,value", [
    ("user_id", "other-owner"), ("state", "reserved"), ("state", "released"),
    ("_id", ""),
    ("consumed_at", None), ("consumption_id", None), ("order_id", ""),
    ("allocations.0.location_id", "other-location"), ("allocations.0.location_id", {}),
    ("allocations.0.lot_id", "other-lot"), ("allocations.0.lot_id", None),
    ("allocations.0.inventory_identity", None),
    ("allocations.0.inventory_identity.item_type", "stock_component"),
    ("allocations.0.inventory_identity.item_type", "unknown"),
    ("allocations.0.inventory_identity.product_id", "different-product"),
    ("allocations.0.inventory_identity.product_id", True),
    ("allocations.0.inventory_identity.salla_product_id", {}),
    ("allocations.0.inventory_identity.variant_id", "v2"),
    ("allocations.0.inventory_identity.variant_id", True),
    ("allocations.0.id", None), ("allocations.0.bundle_leaf_id", None),
    ("allocations.0.quantity", None), ("allocations.0.quantity", True),
    ("allocations.0.quantity", "NaN"), ("allocations.0.quantity", float("nan")),
    ("allocations.0.quantity", "Infinity"), ("allocations.0.quantity", "unknown"),
    ("allocations.0.quantity", "-2"), ("allocations.0.quantity", "0"),
    ("allocations.0.quantity", "1.5"), ("allocations.0.quantity", "1000000001"),
    ("allocations.0.quantity", "2.0000001"),
])
def test_consumed_product_requires_native_owner_act_identity_and_quantity(path, value):
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        parent, parts = unit, path.split(".")
        for part in parts[:-1]:
            parent = parent[int(part)] if isinstance(parent, list) else parent[part]
        parent[parts[-1]] = value
        await db[UNITS].delete_many({})
        await db[UNITS].insert_one(unit)
        assert await releases(db, owner, [location], evidence) == {}
    offline(run())


@pytest.mark.parametrize("mutation", ["unknown_quantity", "missing_identity", "wrong_location", "non_product", "missing_variant"])
def test_unknown_consumption_is_not_certified_as_zero(mutation):
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        allocation = unit["allocations"][0]
        if mutation == "unknown_quantity":
            allocation["quantity"] = None
        elif mutation == "missing_identity":
            del allocation["inventory_identity"]
        elif mutation == "wrong_location":
            allocation["location_id"] = "elsewhere"
        elif mutation == "non_product":
            allocation["inventory_identity"]["item_type"] = "unknown"
        else:
            del allocation["inventory_identity"]["variant_id"]
        await db[UNITS].replace_one({"_id": unit["_id"]}, unit)
        # Even an unchanged physical quantity cannot turn unknown evidence
        # into a certified zero-consumption history.
        location["occupancy"]["items"][0]["quantity"] = 10
        location["occupancy"]["total_quantity"] = 10
        assert await releases(db, owner, [location], evidence) == {}
    offline(run())


@pytest.mark.parametrize("quantity", ["1", "3"])
def test_consumed_product_still_requires_exact_remainder(quantity):
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        unit["allocations"][0]["quantity"] = quantity
        await db[UNITS].replace_one({"_id": unit["_id"]}, unit)
        assert await releases(db, owner, [location], evidence) == {}
    offline(run())


def test_native_typed_identity_does_not_depend_on_opaque_resource_key():
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        # The native typed identity is the authority; resource keys may be
        # opaque and a product allocation need not equal its parent bundle.
        unit["allocations"][0]["resource_id"] = "opaque-unrelated-key"
        unit["bundle_leaves"] = [{"unrelated_expansion": "not used for availability"}]
        await db[UNITS].replace_one({"_id": unit["_id"]}, unit)
        assert ("l", rid) in await releases(db, owner, [location], evidence)
    offline(run())


@pytest.mark.parametrize("excluded", ["other_owner", "released"])
def test_unrelated_unit_cannot_change_valid_owner_consumption(excluded):
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        unrelated = deepcopy(unit)
        unrelated.update(_id="unrelated-unit", consumption_id="unrelated-consumption")
        unrelated["allocations"][0]["quantity"] = "7"
        if excluded == "other_owner":
            unrelated["user_id"] = "other-owner"
        else:
            unrelated["state"] = "released"
        await db[UNITS].insert_one(unrelated)
        assert ("l", rid) in await releases(db, owner, [location], evidence)
    offline(run())


@pytest.mark.parametrize("kind", ["allocation", "consumption"])
def test_duplicate_consumption_evidence_cannot_supply_remainder_credit(kind):
    async def run():
        from operational_salla_release import releases
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        location["occupancy"]["items"][0]["quantity"] = 6
        location["occupancy"]["total_quantity"] = 6
        if kind == "allocation":
            unit["allocations"].append(deepcopy(unit["allocations"][0]))
            await db[UNITS].replace_one({"_id": unit["_id"]}, unit)
        else:
            duplicate = deepcopy(unit)
            duplicate["_id"] = "different-unit-same-consumption"
            await db[UNITS].insert_one(duplicate)
        assert await releases(db, owner, [location], evidence) == {}
    offline(run())


class SnapshotReadProbe:
    """Exercise the production snapshot adapter without opening a Mongo session."""
    def __init__(self, db, session, replacement=None):
        self.db, self.session, self.replacement, self.reads = db, session, replacement, []

    def __getitem__(self, name):
        probe = self
        class Collection:
            def find(self, query, projection=None, *, session):
                assert session is probe.session
                entry = dict(name=name, query=deepcopy(query), projection=deepcopy(projection))
                probe.reads.append(entry)
                underlying = probe.db[name].find(query, projection)
                class Cursor:
                    async def to_list(self, length):
                        entry["length"] = length
                        if name == "mezan_component_consumption_units_v1" and probe.replacement is not None:
                            return deepcopy(probe.replacement[:length])
                        return await underlying.to_list(length)
                return Cursor()
        return Collection()


def test_consumed_product_projection_is_scoped_bounded_and_preserved_in_snapshot():
    async def run():
        from operational_salla_release import releases, CONSUMED_UNIT_COLUMNS
        from operational_inventory_projection import _SnapshotReads
        from stock_component_consumption_service import UNITS
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        session = object()
        probe = SnapshotReadProbe(db, session)
        wrapped = []
        def cursor_wrapper(cursor):
            wrapped.append(cursor)
            return cursor
        assert ("l", rid) in await releases(_SnapshotReads(probe, session, cursor_wrapper), owner, [location], evidence)
        reads = [r for r in probe.reads if r["name"] == UNITS]
        assert len(reads) == 1
        read, = reads
        assert read["query"] == {"user_id": owner, "state": "consumed", "allocations.lot_id": {"$in": [rid]}}
        assert read["length"] == 20001
        assert read["projection"] == CONSUMED_UNIT_COLUMNS
        assert read["projection"]["user_id"] == read["projection"]["consumption_id"] == 1
        assert "allocations.inventory_identity.variant_id" in read["projection"]
        assert not {"bundle_leaves", "resource_demands", "allocations", "allocations.resource_id"} & read["projection"].keys()
        assert len(wrapped) == len(probe.reads)
    offline(run())


@pytest.mark.parametrize("kind", ["unit_overflow", "allocation_limit", "allocation_overflow", "malformed_allocation"])
def test_consumed_product_read_and_work_limits_fail_closed(kind):
    async def run():
        from operational_salla_release import releases
        from operational_inventory_projection import _SnapshotReads
        db, owner, location, rid, evidence, unit = await consumed_product_fixture()
        if kind == "unit_overflow":
            replacement = [unit] * 20001
        else:
            replacement = [deepcopy(unit)]
            if kind == "malformed_allocation":
                replacement[0]["allocations"].append(None)
            else:
                # One real product allocation plus unrelated lots in the same
                # native unit; the aggregate work cap includes all allocations.
                count = 20000 if kind == "allocation_limit" else 20001
                replacement[0]["allocations"].extend({"lot_id": "unrelated-lot"} for _ in range(count - 1))
        session = object()
        probe = SnapshotReadProbe(db, session, replacement)
        result = await releases(_SnapshotReads(probe, session), owner, [location], evidence)
        assert bool(result) is (kind == "allocation_limit")
        unit_read, = [r for r in probe.reads if r["name"] == "mezan_component_consumption_units_v1"]
        assert unit_read["length"] == 20001
    offline(run())
