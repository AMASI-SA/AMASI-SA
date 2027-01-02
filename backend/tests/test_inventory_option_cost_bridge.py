"""Optional-name report costs cannot reprice or authorize native stock work.

The Mongo cases use the existing lifecycle/intake and owner transactions, with
only an explicit disposable loopback replica-set URI. No writer is stubbed.
"""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import os
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

import fulfillment_v2_routes as lifecycle
import inventory_component_intake as intake
import stock_component_consumption_service as stock
from order_cost_authority import calculate_catalog_line_cost, line_fingerprint
from order_engine.models import OrderDTO, OrderItemDTO, OrderSourceDTO, PaymentDTO, ShippingDTO
from product_v2_details_routes import COST_PROFILES
from report_option_recovery import attach_report_option_evidence


OWNER = "owner"
PRODUCT = "option-cost-bridge-product"
LINE = "option-cost-bridge-line"
ORDER = "option-cost-bridge-order"
AT = "2027-01-01T10:00:00+00:00"
NAME = "الاسم على السديري"
MATERIAL = "option-cost-bridge-bag"
SERVICE = "option-cost-bridge-embroidery"
LOT = "option-cost-bridge-lot"


def cost_inputs(binding, kind="text"):
    return {
        "product": {"options": [{"id": "name", "name": NAME, "type": kind,
                                  "required": False, "values": []}]},
        "profile": {"base_cost": 115},
        "product_bindings": [{"id": "bag-link", "resource_id": MATERIAL, "quantity": 1}],
        "option_bindings": [{"id": "name-link", "option_id": "name", "option_name": NAME,
                             "value_id": binding, "mode": "resource", "resource_id": SERVICE,
                             "quantity": 1}],
        "resources": {
            MATERIAL: {"kind": "stock_component", "track_inventory": True, "unit_cost": 3},
            SERVICE: {"kind": "service", "track_inventory": False, "unit_cost": 10},
        },
    }


@pytest.mark.parametrize("binding", ["filled", "__option__"])
@pytest.mark.parametrize("kind", ["text", "textarea"])
def test_report_only_omission_requires_exact_provider_line_evidence(binding, kind):
    item = {"order_item_id": LINE, "product_id": PRODUCT, "quantity": 2, "options": []}
    order = {"order_number": ORDER, "products": [item]}
    raw = {"order_number": ORDER, "raw_by_source": {"salla_direct": {
        "reference_id": ORDER, "items": [{"id": LINE, "product_id": PRODUCT,
                                           "quantity": 2, "options": []}]}}}
    before = deepcopy(item)
    fingerprint = line_fingerprint(item)
    inputs = cost_inputs(binding, kind)

    assert not calculate_catalog_line_cost(item, current_report=True,
        use_recorded_choices=True, **inputs)["calculation_cost_available"]
    attach_report_option_evidence([order], [raw])
    report = calculate_catalog_line_cost(item, current_report=True,
        use_recorded_choices=True, **inputs)
    assert report["calculation_cost_available"] is True
    assert Decimal(str(report["line_total"])) == Decimal("236")  # 2 * (115 + 3)
    assert report["applied_option_costs"] == []
    # Current-report proof cannot turn a missing native selection into a free
    # first historical snapshot or mutate its economic identity.
    snapshot = calculate_catalog_line_cost(item, **inputs)
    assert snapshot["calculation_cost_available"] is False
    assert "option_selection_unresolved:name-link" in snapshot["missing_cost_reasons"]
    assert line_fingerprint(item) == fingerprint
    assert {key: item[key] for key in before} == before


@pytest_asyncio.fixture
async def bridge_db():
    uri = os.environ.get("MZ2_TEST_MONGO_URI")
    if not uri:
        pytest.skip("requires explicit disposable MZ2_TEST_MONGO_URI; no production fallback")
    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname == "127.0.0.1" and parsed.port
    assert parsed.username is None and parsed.password is None and not parsed.fragment
    assert parse_qs(parsed.query).get("replicaSet"), "explicit loopback replica set required"
    client = AsyncIOMotorClient(uri, tz_aware=True, directConnection=True,
                               serverSelectionTimeoutMS=3000)
    db = client["inventory_option_cost_bridge_" + uuid4().hex]
    verified = False
    try:
        hello = await client.admin.command("hello")
        assert hello.get("setName") and hello.get("isWritablePrimary") is True
        verified = True
        await db.mz2_atomic_owners.insert_one({"_id": OWNER, "revision": 0,
            "writes_paused": False, "control_revision": 0})
        await db.settings.insert_one({"user_id": OWNER, "g47_inventory": {
            "component_lifecycle_starts_at": "2026-09-01T00:00:00+00:00"}})
        await db.users.insert_one({"id": OWNER, "role": "owner", "is_active": True})
        await stock.ensure_component_consumption_indexes(db)
        yield db
    finally:
        try:
            if verified:
                assert db.name.startswith("inventory_option_cost_bridge_")
                await client.drop_database(db.name)
        finally:
            client.close()


async def seed(db, binding, answers):
    inputs = cost_inputs(binding)
    await db[stock.PRODUCTS].insert_one({"user_id": OWNER, "id": PRODUCT,
        "mezan_product_id": PRODUCT, "salla_product_id": PRODUCT, "name": "Synthetic bridge",
        **inputs["product"]})
    await db[COST_PROFILES].insert_one({"user_id": OWNER, "salla_product_id": PRODUCT,
        **inputs["profile"]})
    for identity, resource in inputs["resources"].items():
        await db[stock.RESOURCES].insert_one({"user_id": OWNER, "id": identity,
            "name": identity, **resource})
    await db[stock.PRODUCT_BINDINGS].insert_one({"user_id": OWNER,
        "salla_product_id": PRODUCT, **inputs["product_bindings"][0]})
    await db[stock.OPTION_BINDINGS].insert_one({"user_id": OWNER,
        "salla_product_id": PRODUCT, **inputs["option_bindings"][0]})
    physical = {"item_type": "stock_component", "resource_id": MATERIAL,
                "receipt_id": LOT, "quantity": 10, "configuration_key": "component-" + MATERIAL}
    await db[stock.LOCATIONS].insert_one({"user_id": OWNER, "id": "bridge-location",
        "warehouse_id": "bridge-warehouse", "state": "occupied",
        "occupancy": {"items": [physical], "total_quantity": 10}})
    await db[stock.RECEIPTS].insert_one({**physical, "id": LOT, "user_id": OWNER,
        "location_id": "bridge-location", "warehouse_id": "bridge-warehouse", "status": "posted",
        "source_type": "purchase_invoice", "source_id": "bridge-original-purchase",
        "source_line_id": "bridge-original-line", "unit_purchase_cost": "3"})
    await db.purchase_invoices.insert_one({"id": "bridge-original-purchase", "user_id": OWNER,
                                          "status": "approved"})
    item = OrderItemDTO(order_item_id=LINE, product_id=PRODUCT, name="Synthetic bridge",
                        quantity=2, options_raw=deepcopy(answers or []))
    order = OrderDTO(order_id="native-" + ORDER, order_number=ORDER,
        created_at=datetime.fromisoformat(AT), status="under_review",
        source=OrderSourceDTO(source_order_id="native-" + ORDER),
        payment=PaymentDTO(method="bank_transfer", status="unpaid"),
        shipping=ShippingDTO(), items=[item])
    await db.unified_orders.insert_one({"user_id": OWNER, "order_number": ORDER,
        "order_date": AT, "order_status_slug": "under_review",
        "raw_by_source": {"salla_direct": {"id": order.order_id, "reference_id": ORDER,
            "date": AT, "updated_at": AT, "items": [{"id": LINE, "product_id": PRODUCT,
                                                       "quantity": 2, "options": deepcopy(answers)}]}},
        "g47_salla_snapshot": {"revision": 1, "source_updated_at": AT,
                               "component_pending": True, "cancelled": False}})
    return order


async def untouched_records(db):
    # Only established owner/lifecycle/plan/unit authorities may change. Native
    # reservation also fences a location by touching updated_at; keep every
    # physical field in this comparison rather than excluding the location.
    mutable = {"mz2_atomic_owners", "unified_orders", lifecycle.COMPONENT_LIFECYCLES,
               stock.PLANS, stock.UNITS}
    records = {}
    for name in sorted(await db.list_collection_names()):
        if name in mutable:
            continue
        rows = await db[name].find({}).sort("_id", 1).to_list(100)
        if name == stock.LOCATIONS:
            for row in rows:
                row.pop("updated_at", None)
        records[name] = rows
    return records


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", ["filled", "__option__"])
@pytest.mark.parametrize("answers,expected", [
    ([{"option_id": "name", "value": ""}], 236),
    ([{"option_id": "name", "value": "synthetic name"}], 256),
    (None, None),
    ([{"id": "ambiguous-checkout-row"}], None),
], ids=["explicit-blank", "filled", "unknown-absent", "unknown-ambiguous"])
async def test_native_intake_keeps_material_and_first_cost_snapshot_separate(bridge_db, binding, answers, expected):
    db = bridge_db
    order = await seed(db, binding, answers)
    line = lifecycle._component_order_lines(order, {})[0]
    original_source = deepcopy((await db.unified_orders.find_one({"order_number": ORDER}))["raw_by_source"])
    before = await untouched_records(db)

    async def register():
        return await lifecycle.reconcile_component_order_lifecycle(db, user_id=OWNER, order=order,
            source_updated_at=AT, source_revision=1, decision={}, strict=False)

    result = await register()
    assert result["state"] == "awaiting_eligibility" and result["accepted"] is False
    assert await db[stock.PLANS].count_documents({}) == 0
    assert await db[stock.UNITS].count_documents({}) == 0
    saved = await db[lifecycle.COMPONENT_LIFECYCLES].find_one({"order_number": ORDER})
    snapshots = deepcopy(saved["reporting_cost_snapshots"])
    cost = snapshots[LINE]["cost"]
    assert cost["calculation_cost_available"] is (expected is not None)
    if expected is None:
        assert "option_selection_unresolved:name-link" in cost["missing_cost_reasons"]
    else:
        assert Decimal(str(cost["line_total"])) == Decimal(expected)
        assert Decimal(str(cost["selected_options_total"])) == (20 if expected == 256 else 0)
    assert await untouched_records(db) == before

    recipe = await stock._recipe(db, OWNER, stock._lines([line])[0])
    assert recipe[0] == PRODUCT and len(recipe[1]) == 1
    assert recipe[1][0]["resource_id"] == MATERIAL
    assert Decimal(recipe[1][0]["quantity"]) == 1
    held = await intake.reserve_pending_components(db, user_id=OWNER, order=order,
        source_revision=1, source_updated_at=AT, decision={})
    assert held["component_line_ids"] == [LINE]
    assert held["shortages"] == held["exceptions"] == []
    units = await db[stock.UNITS].find({"order_id": ORDER}).sort("unit_index", 1).to_list(10)
    assert len(units) == 2 and all(row["state"] == "reserved" for row in units)
    allocations = [entry for row in units for entry in row["allocations"]]
    assert len(allocations) == 2
    assert {entry["resource_id"] for entry in allocations} == {MATERIAL}
    assert {entry["lot_id"] for entry in allocations} == {LOT}
    assert sum(Decimal(entry["quantity"]) for entry in allocations) == 2
    assert all(row["resource_demands"] == recipe[1] for row in units)
    plan = await db[stock.PLANS].find_one({"order_id": ORDER})
    current = await db[lifecycle.COMPONENT_LIFECYCLES].find_one({"order_number": ORDER})
    assert current["accepted"] is False and current["state"] == "inventory_reserved_awaiting_review"
    assert current["reporting_cost_snapshots"] == snapshots
    assert await untouched_records(db) == before

    # Current catalog edits cannot reprice first proof or replace frozen demands
    # when exactly the same source is replayed through both original seams.
    await db[COST_PROFILES].update_one({"user_id": OWNER, "salla_product_id": PRODUCT},
                                      {"$set": {"base_cost": 999}})
    await db[stock.RESOURCES].update_one({"user_id": OWNER, "id": SERVICE},
                                        {"$set": {"unit_cost": 777}})
    await db[stock.PRODUCT_BINDINGS].update_one({"user_id": OWNER, "id": "bag-link"},
                                               {"$set": {"quantity": 99}})
    edited = await untouched_records(db)
    await register()
    await intake.reserve_pending_components(db, user_id=OWNER, order=order,
        source_revision=1, source_updated_at=AT, decision={})
    assert await db[stock.PLANS].find_one({"order_id": ORDER}) == plan
    assert await db[stock.UNITS].find({"order_id": ORDER}).sort("unit_index", 1).to_list(10) == units
    final = await db[lifecycle.COMPONENT_LIFECYCLES].find_one({"order_number": ORDER})
    assert final["reporting_cost_snapshots"] == snapshots
    assert (await db.unified_orders.find_one({"order_number": ORDER}))["raw_by_source"] == original_source
    assert await untouched_records(db) == edited
