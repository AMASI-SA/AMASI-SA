"""Synthetic owner-approved opening -> name service -> reserved piece. No provider calls."""
import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest
from mongomock_motor import AsyncMongoMockClient

import fulfillment_v2_routes as f
import operational_salla_release as release
import option_preparation_policy as policy
import stock_order_files as files
from inventory_option_configuration import configuration_specifications
from operational_balance_store import digest
from operational_opening_inventory import SCHEMA, place_compiled, stable_configuration_key
from option_preparation_plan import READY, INTERNAL, SUPPLIER
from product_inventory_rules import choose_inventory_rows
from supplier_receiving_routes import supplier_piece_product_charge_eligible

IDS = dict(mezan_product_id="p", salla_product_id="123")
SPECS = {"اللون": "فضي", "الاسم": "اسم تجريبي", "كرت": "لا"}
OPTIONS = [
    dict(id="color", name="اللون", stock_count_variant=True, stock_identity=True,
         values=[dict(id="s", name="فضي"), dict(id="g", name="ذهبي")]),
    dict(id="text", name="الاسم", type="text", required=True, inventory_role="customization",
         stock_identity=False, defer_allowed=True, visibility_rules=[]),
    dict(id="card", name="كرت", values=[dict(id="n", name="لا"), dict(id="y", name="نعم")]),
]


async def setup(monkeypatch, *, change=None, db=None):
    if db is None:
        db = AsyncMongoMockClient().raw_service
    monkeypatch.setenv("MEZAN_STOCK_ORDER_FILES_V1", "1")
    options = deepcopy(OPTIONS)
    if change:
        options[1].update(change)
    monkeypatch.setattr(policy, "_catalog", lambda p: {"options": options})
    rules = policy.build_policy(options, dict(default_route=READY, rules={
        "text": dict(route=SUPPLIER, physical=True), "card": dict(route=INTERNAL, physical=False)}))
    rules.update(updated_by="m", revision=2, token=digest(["p", "123", options]))
    product = dict(IDS, user_id="m", product_type="product", variants=[{"id":"v"}])
    product[policy.FIELD] = rules
    await db[f.PRODUCTS].insert_one(product)
    await db["warehouse_locations_warehouses"].insert_one(dict(id="w", user_id="m"))
    await db[f.LOCATIONS].insert_one(dict(id="l", user_id="m", warehouse_id="w", state="empty",
                                          cabinet_code="2", display_code="251", occupancy=None))
    config = dict(state="raw", inputs=[], selections=[dict(option_id="color", value_id="s")],
                  deferred_option_ids=["card", "text"])
    identity = dict(item_type="product", product_id="p", mezan_product_id="p", salla_variant_id="v",
                    sku="fixture", configuration_key=stable_configuration_key("p", "v", "fixture", config))
    line = dict(inventory_identity=identity, quantity=2, unit="piece", kind="product",
                preparation_state="requires_preparation", specifications=configuration_specifications(config),
                purchase_configuration=config, purchase_option_labels=[dict(option_id="color", value_id="s")],
                deferred_option_labels=[dict(option_id=i) for i in ("card", "text")],
                location_id="l", warehouse_id="w", unit_cost="6.00", total_cost="12.00")
    batch = digest([release.SOURCE, "m", "salla-opening-" + hashlib.sha256(b'["123","v"]').hexdigest()])
    compiled = dict(lines=[line], status="approved", batch_id=batch, preview_hash="h",
                    total_quantity=2, currency="SAR", total_cost="12.00", financial_effect="none")
    await db[release.ENTRIES].insert_one(dict(_id=batch, id=batch, user_id="m", source_type=release.SOURCE,
        schema_version=SCHEMA, request_hash="r", preview_hash="h", result=deepcopy(compiled),
        recorded_by="m", recorded_at="now", financial_effect="none"))
    await place_compiled(db, "m", compiled, "now", batch, source=release.SOURCE)
    loc = await db[f.LOCATIONS].find_one({"id":"l"})
    evidence = await f._load_inventory_evidence(db, "m", [loc])
    return db, loc, evidence, await policy.current_policy(db, "m", product)


@pytest.mark.asyncio
async def test_raw_name_service(monkeypatch):
    db, loc, evidence, rules = await setup(monkeypatch)
    item = loc["occupancy"]["items"][0]
    assert ("l", item["receipt_id"]) in evidence["verified_salla_openings"]
    assert f._inventory_eligibility(loc, item, evidence)  # generic pick/bundle stays blocked
    rows = f._inventory_rows([loc], evidence, allow_supplier_service=True)
    original = deepcopy(rows)
    plan = policy.resolve(rules, SPECS, IDS, 1, rows)
    assert plan["covered"] and plan["route"] == SUPPLIER and plan["stock_quantity"] == 1
    assert plan["physical"] == {"اللون": "فضي"} and rows == original
    candidates = policy.allocation_rows(plan, rows, {"p"})
    alloc = choose_inventory_rows(rows=candidates, identifiers={"p"}, quantity=1,
                                  order_specifications=plan["physical"], preparation_required=False)
    assert alloc["available"] and alloc["allocations"][0]["receipt_id"] == item["receipt_id"]
    assert not alloc["preparation_satisfied_by_ready_stock"]
    state = dict(order_item_id="i", quantity=1)
    policy.apply_route(state, plan, "12345", "i", 1)
    line = dict(order_item_id="i", quantity=1, inventory_available=True, requires_branch_inventory=True,
                inventory_allocations=alloc["allocations"], resolved_type="requires_preparation")
    decision = dict(lines=[line], inventory_reservation_ids=["h"])
    order = SimpleNamespace(order_number="12345", items=[SimpleNamespace(order_item_id="i", quantity=1)])
    await db[f.INVENTORY_RESERVATIONS].insert_one(dict(user_id="m", order_number="12345", line_key="i",
        status="active", id="h", quantity=1, allocations=alloc["allocations"]))
    await files.classify(db, "m", order, decision, [state])
    assert state["stock_service_only"] and state["stock_locations"][0]["display_code"] == "251"
    assert not supplier_piece_product_charge_eligible(state)
    assert not state.get("stock_pick")
    assert not policy.allocation_rows(plan, [dict(rows[0], purchase_configuration={})], {"p"})
    for bad in [dict(rows[0], remaining=0), dict(rows[0], eligibility_reason="held")]:
        with pytest.raises(ValueError):
            policy.resolve(rules, SPECS, IDS, 1, [bad])
    for specs in [{**SPECS, "اللون":"ذهبي"}, {**SPECS, "كرت":"نعم"}, {"اللون":"فضي"}]:
        with pytest.raises(ValueError):
            policy.resolve(rules, specs, IDS, 1, rows)
    with pytest.raises(ValueError):
        policy.resolve(rules, SPECS, IDS, 3, rows)
    with pytest.raises(ValueError):
        policy.resolve(rules, SPECS, IDS, 1, rows, variant_id="wrong")
    ready = dict(key="finished", partial_product_ids={"p"}, warehouse_id="w", remaining=1,
                 preparation_state="ready_complete", specifications={"اللون":"فضي", "الاسم":SPECS["الاسم"]})
    assert policy.resolve(rules, SPECS, IDS, 1, rows+[ready])["route"] == READY
    monkeypatch.setenv("MEZAN_STOCK_ORDER_FILES_V1", "0")
    with pytest.raises(ValueError):
        policy.resolve(rules, SPECS, IDS, 1, rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [dict(stock_identity=True), dict(defer_allowed=False),
                                    dict(inventory_role="physical"), dict(stock_count_variant=True)])
async def test_never_relax_fixed_or_counted_options(monkeypatch, change):
    _, loc, evidence, _ = await setup(monkeypatch, change=change)
    assert not evidence.get("verified_salla_openings")


def test_service_reservation_retry_and_dispatch_replica(monkeypatch):
    from test_operational_balance_integration import run
    from order_engine.models import OrderItemDTO, PaymentDTO

    async def scenario(db):
        await setup(monkeypatch, db=db)
        order = SimpleNamespace(order_number="12345", order_id="order", status="under_review",
            payment=PaymentDTO(method="mada", status="paid", collection_status="paid"),
            shipping=SimpleNamespace(company="AMASI", address=SimpleNamespace(city="city", street="street")),
            items=[OrderItemDTO(order_item_id="i", product_id="123", variant_id="v", sku="fixture",
                                quantity=1, name="test", options_normalized=SPECS)])
        reservations = []
        for _ in range(2):
            states = [dict(order_item_id="i", quantity=1, _resolve_options=True)]
            decision = await f.build_order_fulfillment_decision(db, user_id="m", order=order, review_items=states)
            assert not decision["ready_to_ship"] and decision["supplier_export_order_required"]
            assert decision["inventory_reservation_status"] == "active"
            reservations.append(decision["inventory_reservation_ids"])
            await files.classify(db, "m", order, decision, states)
            assert states[0]["stock_service_only"] and states[0]["stock_locations"][0]["display_code"] == "251"
        assert len(reservations[0]) == 1 and reservations[0] == reservations[1]
        assert await db[f.INVENTORY_RESERVATIONS].count_documents({"status":"active"}) == 1
        for expected in [1, 0]:
            assert await f._consume_order_inventory_reservations(db, user_id="m", order_numbers=["12345"],
                actor_id="m", batch_id="test-dispatch") == expected
        loc = await db[f.LOCATIONS].find_one({"id":"l"})
        assert loc["occupancy"]["total_quantity"] == 1
        evidence = await f._load_inventory_evidence(db, "m", [loc])
        assert f._inventory_rows([loc], evidence, allow_supplier_service=True)[0]["remaining"] == 1

    run(scenario)
