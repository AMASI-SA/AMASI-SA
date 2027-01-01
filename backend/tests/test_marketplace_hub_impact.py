"""PM 8234161171: whole-order proof precedes every proposed effect."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.impact import preview_impact


def line(*, sku="SYNTHETIC-SIMPLE", line_id="synthetic-line", quantity=2, shipped=0,
         cancelled=0, returned=0, price="12.00", variant=None, listing=None, options=None):
    return {"external_line_id": line_id, "seller_sku": sku, "quantity": quantity,
        "shipped_quantity": shipped, "cancelled_quantity": cancelled, "returned_quantity": returned,
        "unit_price": price, "variant_id": variant, "listing_id": listing,
        "options": deepcopy(options) if options is not None else []}


def order(*, status="confirmed", lines=None, order_id="SYNTHETIC-IMPACT-ORDER", fulfillment="merchant"):
    return {"external_order_id": order_id, "status": status, "currency": "SAR", "fulfillment": fulfillment,
            "lines": deepcopy(lines) if lines is not None else [line()]}


def context(bindings=None):
    # Complete, explicitly approved synthetic policy. A lifecycle defect must
    # still fail when missing financial configuration cannot mask the defect.
    return {"approved": True,
        "component_bindings": bindings if bindings is not None else {
            "SYNTHETIC-SIMPLE": [{"component_sku": "SYNTHETIC-SHARED", "units": 1}]},
        "shipping_quote": {"amount": "2.00", "currency": "SAR"},
        "settlement_policy": {"commission": "1.00", "tax": "0.50", "other_fees": "0.25",
                              "product_cost": "5.00", "currency": "SAR"}}


def binding(source, parts):
    return {key: deepcopy(source[key]) for key in ("seller_sku", "variant_id", "listing_id", "options")} | {"components": parts}


def assert_no_effects(result):
    assert result["operational_effect"] is False
    assert result["inventory"]["reservation_effect"] is False
    assert result["shipping"]["purchase_effect"] is False
    assert result["settlement"]["journal_effect"] is False


@pytest.mark.parametrize("status,shipped,cancelled", [("shipped",0,0), ("confirmed",2,0),
    ("cancelled",0,0), ("unknown",0,0)], ids=["shipped-without-shipment", "confirmed-after-shipment", "cancelled-without-cancellation", "unknown-lifecycle"])
def test_pm_inconsistent_lifecycle_is_unknown_before_components_or_settlement(status, shipped, cancelled):
    records = [order(status=status, lines=[line(shipped=shipped, cancelled=cancelled)])]
    approved = context()
    before = deepcopy((records, approved))
    result = preview_impact(records, approved)
    assert result["inventory"]["known"] is False
    assert result["inventory"]["requirements"] == []
    assert result["settlement"]["known"] is False
    assert result["settlement"]["net_payout_estimate"] is None
    assert result["settlement"]["net_profit_estimate"] is None
    assert result["inventory"]["quarantined_orders"] == 1
    quarantined = result["validation"]["quarantined_orders"]
    assert len(quarantined) == 1 and quarantined[0]["external_order_id"] == records[0]["external_order_id"]
    assert isinstance(quarantined[0]["reason"], str) and quarantined[0]["reason"]
    assert_no_effects(result)
    assert (records, approved) == before


@pytest.mark.parametrize("defect", ["missing-return-counter", "negative-quantity", "duplicate-line-id", "bool-quantity", "state-contradiction"])
def test_one_invalid_line_quarantines_the_entire_order_before_using_its_other_line(defect):
    first, second = line(line_id="synthetic-first"), line(line_id="synthetic-second")
    if defect == "missing-return-counter":
        second.pop("returned_quantity")
    elif defect == "negative-quantity":
        second["quantity"] = -1
    elif defect == "duplicate-line-id":
        second["external_line_id"] = first["external_line_id"]
    elif defect == "bool-quantity":
        second["quantity"] = True
    else:
        second["shipped_quantity"] = 2
    result = preview_impact([order(lines=[first,second])], context())
    assert result["inventory"]["known"] is False
    assert result["inventory"]["requirements"] == []
    assert result["inventory"]["quarantined_orders"] == 1
    assert result["settlement"]["known"] is False
    assert_no_effects(result)


def test_bad_order_does_not_erase_independently_proved_good_order_demand():
    good = order(order_id="SYNTHETIC-GOOD", lines=[line(quantity=1)])
    bad = order(order_id="SYNTHETIC-BAD", status="shipped")
    for records in ([good,bad],[bad,good]):
        result = preview_impact(records, context())
        assert result["inventory"]["known"] is False
        assert result["inventory"]["requirements"] == [{"component_sku":"SYNTHETIC-SHARED", "required_units":1}]
        assert result["inventory"]["quarantined_orders"] == 1
        assert result["validation"]["quarantined_orders"][0]["external_order_id"] == "SYNTHETIC-BAD"
        assert result["settlement"]["known"] is False
        assert_no_effects(result)


def test_real_partial_shipment_proves_aggregate_state_and_combines_bundle_shared_components_once():
    blue = [{"name":"اللون", "value":"أزرق"}, {"name":"الحجم", "value":"كبير"}]
    bundle = line(sku="SYNTHETIC-BUNDLE", line_id="synthetic-bundle", quantity=2, shipped=1,
                  variant="synthetic-blue-large", listing="synthetic-bundle-listing", options=blue)
    single = line(sku="SYNTHETIC-SINGLE", line_id="synthetic-single", quantity=1, price="4.00",
                  variant="synthetic-blue-large", listing="synthetic-single-listing", options=blue)
    bindings = [binding(bundle,[{"component_sku":"SYNTHETIC-SHARED-BLUE", "units":2},
                               {"component_sku":"SYNTHETIC-RIBBON", "units":1}]),
                binding(single,[{"component_sku":"SYNTHETIC-SHARED-BLUE", "units":1}])]
    records = [order(status="partially_shipped", lines=[bundle,single])]
    approved = context(bindings)
    before = deepcopy((records, approved))
    result = preview_impact(records, approved)
    assert result["inventory"]["known"] is True
    assert result["inventory"]["requirements"] == [
        {"component_sku":"SYNTHETIC-RIBBON", "required_units":1},
        {"component_sku":"SYNTHETIC-SHARED-BLUE", "required_units":3}]
    assert result["validation"]["quarantined_orders"] == []
    assert result["settlement"]["known"] is True
    assert result["settlement"]["gross_listed"] == "28.00"
    assert result["settlement"]["net_payout_estimate"] == "24.25"
    assert result["settlement"]["net_profit_estimate"] == "19.25"
    assert_no_effects(result)
    assert (records, approved) == before


@pytest.mark.parametrize("field,value", [("variant_id","synthetic-other-variant"), ("listing_id","synthetic-other-listing"),
    ("options",[{"name":"اللون","value":"أحمر"}])])
def test_exact_binding_requires_variant_listing_and_options_not_just_the_sku(field, value):
    source = line(variant="synthetic-blue", listing="synthetic-listing-blue", options=[{"name":"اللون","value":"أزرق"}])
    wrong = binding(source,[{"component_sku":"SYNTHETIC-WRONG", "units":99}])
    wrong[field] = value
    result = preview_impact([order(lines=[source])], context([wrong]))
    assert result["inventory"]["known"] is False and result["inventory"]["requirements"] == []
    assert result["settlement"]["known"] is False
    assert result["validation"]["mapping_issues"]


def test_two_variants_with_the_same_sku_select_only_the_fully_matching_binding():
    blue = line(variant="synthetic-blue", listing="synthetic-blue-listing", options=[{"name":"اللون","value":"أزرق"}])
    red = line(variant="synthetic-red", listing="synthetic-red-listing", options=[{"name":"اللون","value":"أحمر"}])
    bindings = [binding(red,[{"component_sku":"SYNTHETIC-RED", "units":99}]),
                binding(blue,[{"component_sku":"SYNTHETIC-BLUE", "units":2}])]
    result = preview_impact([order(lines=[blue])], context(bindings))
    assert result["inventory"]["known"] is True
    assert result["inventory"]["requirements"] == [{"component_sku":"SYNTHETIC-BLUE", "required_units":4}]


def test_known_option_order_is_canonical_but_names_and_values_are_not_guessed():
    source = line(options=[{"name":"الحجم","value":"كبير"},{"name":"اللون","value":"أزرق"}])
    approved = binding(source,[{"component_sku":"SYNTHETIC-BLUE", "units":1}])
    approved["options"].reverse()
    result = preview_impact([order(lines=[source])], context([approved]))
    assert result["inventory"]["known"] is True
    assert result["inventory"]["requirements"] == [{"component_sku":"SYNTHETIC-BLUE", "required_units":2}]


@pytest.mark.parametrize("field", ["variant_id","listing_id","options"])
def test_missing_identity_field_cannot_be_filled_from_a_sku_only_binding(field):
    source = line()
    source.pop(field)
    result = preview_impact([order(lines=[source])], context())
    assert result["inventory"]["known"] is False and result["inventory"]["requirements"] == []
    assert result["settlement"]["known"] is False


@pytest.mark.parametrize("patch", [{"variant_id":"synthetic-variant"}, {"listing_id":"synthetic-listing"},
    {"options":[{"name":"اللون","value":"أزرق"}]}, {"options":None}])
def test_legacy_sku_binding_is_not_a_fallback_for_a_variant_or_unknown_options(patch):
    source = line() | patch
    result = preview_impact([order(lines=[source])], context())
    assert result["inventory"]["known"] is False and result["inventory"]["requirements"] == []
    assert result["settlement"]["known"] is False


def test_explicit_known_empty_options_can_still_use_a_unique_simple_legacy_binding():
    result = preview_impact([order()], context())
    assert result["inventory"]["known"] is True
    assert result["inventory"]["requirements"] == [{"component_sku":"SYNTHETIC-SHARED", "required_units":2}]
    assert result["settlement"]["known"] is True
    assert result["settlement"]["net_payout_estimate"] == "20.25"
    assert result["settlement"]["net_profit_estimate"] == "15.25"


@pytest.mark.parametrize("same_parts", [True,False])
def test_multiple_exact_bindings_are_ambiguous_even_when_components_happen_to_agree(same_parts):
    source = line()
    first = binding(source,[{"component_sku":"SYNTHETIC-SHARED", "units":1}])
    second = deepcopy(first)
    if not same_parts:
        second["components"][0]["units"] = 5
    result = preview_impact([order(lines=[source])], context([first,second]))
    assert result["inventory"]["known"] is False and result["inventory"]["requirements"] == []
    assert result["settlement"]["known"] is False
    assert result["validation"]["mapping_issues"][0]["reason"] == "mapping_ambiguous"


@pytest.mark.parametrize("missing", ["shipped_quantity","cancelled_quantity","returned_quantity"])
def test_native_missing_counter_is_unknown_even_with_complete_approved_context(missing):
    source = line()
    source[missing] = None
    result = preview_impact([order(lines=[source])], context())
    assert result["inventory"]["known"] is False and result["inventory"]["requirements"] == []
    assert result["settlement"]["known"] is False


def test_missing_price_keeps_only_independently_proved_inventory_demand_known():
    result = preview_impact([order(lines=[line(price=None)])], context())
    assert result["inventory"]["known"] is True
    assert result["inventory"]["requirements"] == [{"component_sku":"SYNTHETIC-SHARED", "required_units":2}]
    assert result["settlement"]["known"] is False and result["settlement"]["gross_listed"] is None
    assert result["settlement"]["net_payout_estimate"] is None and result["settlement"]["net_profit_estimate"] is None


def test_platform_order_has_no_warehouse_component_demand():
    result = preview_impact([order(fulfillment="platform")], context())
    assert result["inventory"]["requirements"] == [] and result["inventory"]["excluded_platform_lines"] == 1
    assert result["settlement"]["known"] is False
    assert_no_effects(result)
