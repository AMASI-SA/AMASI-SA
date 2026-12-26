from decimal import Decimal
from salla_opening_adoption import amount_matches


def test_operational_adoption_requires_same_cost_qty_and_location():
    line = dict(kind="product", inventory_identity={"product_id": "p"}, unit="piece",
                location_id="L", warehouse_id="W", preparation_state="requires_preparation",
                specifications={}, quantity=41, unit_cost="6.00", total_cost="246.00")
    result = dict(lines=[line], status="approved", currency="SAR", financial_effect="none",
                  total_cost="246.00", total_quantity=41)
    proof = dict(line, operational_unit_cost="6.00", operational_total_cost="246.00")
    entry = {"result": result}
    assert amount_matches(entry, proof, Decimal(41), Decimal(6))
    for key, bad in (("inventory_identity", {}), ("location_id", "B"), ("quantity", 40),
                     ("operational_total_cost", "533.00"), ("operational_unit_cost", "13.00"),
                     ("specifications", {"size": "M"}), ("warehouse_id", "B")):
        assert not amount_matches(entry, dict(proof, **{key: bad}), Decimal(41), Decimal(6))
    assert not amount_matches(entry, proof, Decimal(41), Decimal(13))
    assert not amount_matches(entry, proof, Decimal(42), Decimal(6))


def test_deferred_options_are_preserved():
    config = {"state": "raw", "deferred_option_ids": ["card"], "inputs": [], "selections": []}
    line = dict(kind="product", inventory_identity={"product_id": "p"}, quantity=41,
                unit_cost="6.00", total_cost="246.00", purchase_configuration=config)
    result = dict(lines=[line], status="approved", currency="SAR", financial_effect="none",
                  total_cost="246.00", total_quantity=41)
    proof = dict(line, operational_unit_cost="6.00", operational_total_cost="246.00")
    assert amount_matches({"result": result}, proof, Decimal(41), Decimal(6))
    proof["purchase_configuration"] = dict(config, deferred_option_ids=["engraving"])
    assert not amount_matches({"result": result}, proof, Decimal(41), Decimal(6))
