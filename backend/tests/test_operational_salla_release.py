import asyncio
import hashlib
import json
from unittest.mock import patch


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
        def find(self, query):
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
