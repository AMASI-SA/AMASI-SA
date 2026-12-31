"""Only synthetic writer fixtures. No production database or customer values."""
from copy import deepcopy

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import inventory_pilot_handoff as reader
import operational_opening_inventory as writer
from standalone_inventory_entry import SOURCE


async def write_fixture(db, sku, pid, *, fixed=False, free=False):
    product_id = "mpv2_" + pid
    item = dict(mezan_product_id=product_id, sku=sku, salla_product_id=pid, product_type="product")
    options = [dict(id="21", name="Gift card", type="text", required=True, defer_allowed=True)]
    config = dict(state="raw", inputs=[], selections=[], deferred_option_ids=["21"])
    if fixed:
        options.append(dict(id="30", name="Colour", type="select", required=True,
                            stock_identity=True, values=[dict(id="31", name="Blue")]))
        config["selections"].append(dict(option_id="30", value_id="31"))
    if free:
        options.append(dict(id="40", name="Text", type="text", required=True))
        config["inputs"].append(dict(option_id="40", value="Synthetic customization"))
    product = dict(id=product_id, name=sku, kind="product", options=options)
    line = writer.OpeningLine(item_id=product_id, location_id=sku, unit_cost="6.00", quantity=2,
                              purchase_configuration=config).model_dump()
    location = dict(id=sku, warehouse_id="w", state="empty", occupancy=None)
    compiled = writer._compile_preview_rows(
        "owner", dict(request_id="synthetic-entry", lines=[line]), True, [location],
        {("product", product_id): product}, [item], [], [dict(id="w", status="active")],
        {sku: dict(location, name=sku, warehouse_name="Warehouse")}, {}, verified_bins={sku})
    await db.mezan_products_v2.insert_one(dict(item, user_id="owner"))
    await db[writer.LOCATIONS].insert_one(dict(location, user_id="owner"))
    await writer.place_compiled(db, "owner", compiled, "synthetic", sku, source=SOURCE)
    proof = await db[writer.RECEIPTS].find_one({"sku": sku})
    lot = (await db[writer.LOCATIONS].find_one({"id": sku}))["occupancy"]["items"][0]
    assert writer.validate_insert(writer.RECEIPTS, proof, source=SOURCE)
    assert writer.valid_configuration_snapshot(lot)
    return proof, lot


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
async def test_governed_writer_options(fixed):
    db = AsyncMongoMockClient().synthetic
    proof, lot = await write_fixture(db, "SYNTH", "123", fixed=fixed)
    for row, path in ((proof, (reader.RECEIPTS,)), (lot, (reader.LOCATIONS, "occupancy", "items"))):
        before = deepcopy(row)
        assert row["preparation_state"] == "requires_preparation"
        assert row["deferred_option_labels"] == [{"option_id": "21", "name": "Gift card"}]
        print("writer_valid", True, "fixed", fixed, "accepted", reader._safe_original(row, path))
        assert reader._safe_original(row, path)
        assert row == before


@pytest.mark.asyncio
async def test_reject_private_or_unbound():
    db = AsyncMongoMockClient().synthetic
    receipt, _ = await write_fixture(db, "SAFE", "123", fixed=True)
    free, _ = await write_fixture(db, "FREE", "124", free=True)
    path = (reader.RECEIPTS,)
    assert not reader._safe_original(free, path)
    assert not reader._safe_original(receipt, ("mezan_inventory_reservations_v2",))
    for change in (
        lambda r: r.update(id="mismatched"),
        lambda r: r.update(customer="private"),
        lambda r: r.update(selected_context={"text": "private"}),
        lambda r: r.update(specifications={"custom": "value"}),
        lambda r: r.update(configuration_key="invalid"),
        lambda r: r.update(source_type="unknown"),
        lambda r: r["purchase_configuration"].update(inputs=[{"value": "free"}]),
        lambda r: r["purchase_option_labels"][0].update(value_id="999"),
        lambda r: r["purchase_option_labels"][0].update(type="text"),
        lambda r: r["purchase_option_labels"][0].update(value_name="Other"),
        lambda r: r["deferred_option_labels"][0].update(customer_name="private"),
        lambda r: r["deferred_option_labels"][0].update(option_id="22"),
        lambda r: r["deferred_option_labels"].clear(),
        lambda r: r["purchase_option_labels"].append(r["purchase_option_labels"][0]),
    ):
        changed = deepcopy(receipt)
        change(changed)
        assert not reader._safe_original(changed, path)
    for bad in ("a@example.invalid", "0501234567", "Bearer abc", "MoNgoDB://invalid",
                "secret", "custom\nmessage", {"name": "nested"}, None):
        changed = deepcopy(receipt)
        changed["deferred_option_labels"][0]["name"] = bad
        assert not reader._safe_original(changed, path)
    with pytest.raises(HTTPException):
        reader.no_secrets({"value": "MoNgoDB+Srv://invalid"})


@pytest.mark.asyncio
async def test_mock_original_capture():
    db = AsyncMongoMockClient().synthetic

    class Capture:
        _capture = dict(parts=[], queries=[], namespace="synthetic", bytes=0, cluster={})

        def __getitem__(self, key):
            return db[key]

    expected = {}
    for sku, pid in reader.PILOT.items():
        expected[sku] = await write_fixture(db, sku, pid, fixed=len(expected) % 2 == 0)
    handle = Capture()
    data = await reader._read(handle, "owner")
    result = reader._seal(data, "owner", reader.Timestamp(1, 1), handle._capture)
    originals = reader.json_util.loads(reader.json.dumps(result))["payload"]["originals"]
    for name in (reader.RECEIPTS, reader.LOCATIONS):
        docs = originals[name][0]["documents"]
        assert len(docs) == len(expected)
        for doc in docs:
            if name == reader.RECEIPTS:
                assert doc == expected[doc["sku"]][0]
            else:
                assert doc["occupancy"]["items"] == [expected[doc["id"]][1]]
