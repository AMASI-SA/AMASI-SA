"""Fulfillment preview is synthetic evidence, never a shipment or stock writer."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS
from marketplace_hub.fulfillment import ZERO_EFFECTS, build_fulfillment_demo, fulfillment_scope, preview_fulfillment
from marketplace_hub.fulfillment_fixtures import synthetic_fulfillment_context, synthetic_fulfillment_order


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("handoff", ["drop_off", "pickup"])
def test_exact_synthetic_context_proves_merchant_handoff_without_execution(channel, handoff):
    order = synthetic_fulfillment_order(channel)
    context = synthetic_fulfillment_context(order, handoff=handoff)
    before = deepcopy((order, context))
    result = preview_fulfillment(order, approved_context=context)
    assert result["status"] == "proved_synthetic"
    assert result["handoff"] == {"method": handoff, "proof": "proved_synthetic"}
    assert result["preparation"]["remaining_units"] == 2
    assert result["shipping_fee"] == {"known": True, "amount": "12.00", "currency": "SAR"}
    assert result["label"]["proof"] == result["tracking"]["proof"] == "proved_synthetic"
    assert result["payment"]["collected_amount"] is None
    assert result["payment"]["collection_proof"] == "unproven"
    assert result["effects"] == ZERO_EFFECTS and result["operational_effect"] is False
    assert result["authorization_proven"] is False
    assert (order, context) == before


@pytest.mark.parametrize("channel", CHANNELS)
def test_order_hints_alone_do_not_prove_handoff_fee_cod_label_or_tracking(channel):
    order = synthetic_fulfillment_order(channel)
    order.update(shipping_mode="pickup", shipping_cost="0.00", payment_method="cod",
                 label="SYN-NATIVE-LABEL", tracking="SYN-NATIVE-TRACKING")
    result = preview_fulfillment(order)
    assert result["status"] == "held"
    assert result["handoff"] == {"method": None, "proof": "unproven"}
    assert result["shipping_fee"]["amount"] is None and result["shipping_fee"]["known"] is False
    assert result["payment"]["method"] == "unknown" and result["payment"]["collectable_amount"] is None
    assert result["label"]["reference"] is result["tracking"]["reference"] is None
    assert result["preparation"]["remaining_units"] is None


@pytest.mark.parametrize("field,value", [
    ("channel", "noon_ksa"), ("seller_id", "synthetic-other-seller"),
    ("external_order_id", "SYN-OTHER-ORDER"), ("package_id", "SYN-OTHER-PACKAGE"),
    ("currency", "USD"), ("status", "pending"),
])
def test_context_identity_must_match_channel_seller_order_package_currency_and_status(field, value):
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    context["scope"][field] = value
    result = preview_fulfillment(order, approved_context=context)
    assert "approved_fulfillment_scope_missing" in result["blockers"]
    assert result["preparation"]["remaining_units"] is None


@pytest.mark.parametrize("field,value", [
    ("external_line_id", "SYN-OTHER-LINE"), ("seller_sku", "SYN-OTHER-SKU"),
    ("variant_id", "SYN-BLUE"), ("listing_id", "SYN-OTHER-LISTING"),
    ("options", [{"name": "color", "value": "blue"}]), ("quantity", 3),
    ("unit_price", "101.00"),
])
def test_approved_context_is_bound_to_exact_line_identity_quantities_and_price(field, value):
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    context["scope"]["lines"][0][field] = value
    result = preview_fulfillment(order, approved_context=context)
    assert result["status"] == "held" and result["shipping_fee"]["amount"] is None


@pytest.mark.parametrize("field,value", [
    ("options", None), ("shipped_quantity", None), ("returned_quantity", None),
    ("quantity", True), ("cancelled_quantity", 3),
])
def test_unknown_or_inconsistent_line_blocks_the_whole_preparation(field, value):
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    order["lines"][0][field] = value
    result = preview_fulfillment(order, approved_context=context)
    assert result["status"] == "held" and result["preparation"]["known"] is False
    assert result["preparation"]["lines"] == [] and result["returns"]["refund_total"] is None


@pytest.mark.parametrize("channel", CHANNELS)
def test_platform_fulfillment_never_becomes_merchant_pickup_preparation_or_stock_return(channel):
    order = synthetic_fulfillment_order(channel, fulfillment="platform")
    context = synthetic_fulfillment_context(order, handoff="pickup")
    context["shipping"]["fulfillment"] = "merchant"
    result = preview_fulfillment(order, approved_context=context)
    assert result["status"] == "isolated_platform" and result["fulfillment"] == "platform"
    assert result["preparation"] == {"known": False, "status": "excluded_platform", "remaining_units": None, "lines": []}
    assert result["handoff"]["method"] is None and result["shipping_fee"]["amount"] is None
    assert result["label"]["reference"] is result["tracking"]["reference"] is None
    assert result["returns"]["proposed_restock_units"] is None and result["effects"] == ZERO_EFFECTS


@pytest.mark.parametrize("channel", CHANNELS)
def test_cod_method_and_collectable_amount_do_not_prove_collection(channel):
    order = synthetic_fulfillment_order(channel, status="partially_shipped", shipped=1)
    result = preview_fulfillment(order, approved_context=synthetic_fulfillment_context(order, handoff="pickup", cod=True))
    assert result["handoff"]["method"] == "pickup" and result["preparation"]["remaining_units"] == 1
    assert result["payment"]["method"] == "cod" and result["payment"]["collectable_amount"] == "200.00"
    assert result["payment"]["collected_amount"] is None and result["payment"]["collection_proof"] == "unproven"


@pytest.mark.parametrize("collected,proved", [("200.00", True), ("199.00", False)])
def test_cod_collection_requires_its_own_matching_receipt(collected, proved):
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order, cod=True, collected=True)
    context["payment"]["collection"]["amount"] = collected
    result = preview_fulfillment(order, approved_context=context)
    assert (result["payment"]["collection_proof"] == "proved_synthetic") is proved
    assert result["payment"]["collected_amount"] == (collected if proved else None)
    if not proved:
        assert "cod_collection_conflict" in result["blockers"]


@pytest.mark.parametrize("fee", [None, {"amount": 12.0, "currency": "SAR"},
    {"amount": "12.00", "currency": "USD"}, {"amount": "NaN", "currency": "SAR"},
    {"amount": "-1.00", "currency": "SAR"}])
def test_missing_wrong_currency_and_invalid_fees_remain_unknown(fee):
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    context["shipping"]["fee"] = fee
    result = preview_fulfillment(order, approved_context=context)
    assert result["shipping_fee"]["amount"] is None and result["shipping_fee"]["known"] is False


def test_explicit_zero_shipping_fee_is_distinct_from_unknown():
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    context["shipping"]["fee"]["amount"] = "0.00"
    result = preview_fulfillment(order, approved_context=context)
    assert result["shipping_fee"] == {"known": True, "amount": "0.00", "currency": "SAR"}


@pytest.mark.parametrize("refund_known", [False, True])
def test_exact_partial_return_never_implies_refund_amount_or_inventory_restock(refund_known):
    order = synthetic_fulfillment_order(status="partially_returned", shipped=2, returned=1)
    context = synthetic_fulfillment_context(order, refund_known=refund_known)
    result = preview_fulfillment(order, approved_context=context)
    assert result["returns"]["status"] == "partial"
    assert result["returns"]["lines"][0]["returned_quantity"] == 1
    assert result["returns"]["refund_known"] is refund_known
    assert result["returns"]["refund_total"] == ("100.00" if refund_known else None)
    assert result["returns"]["inventory_restock_proven"] is False
    assert result["returns"]["proposed_restock_units"] is None


def test_returned_shipped_unit_with_an_unshipped_unit_is_not_a_full_order_return():
    order = synthetic_fulfillment_order(status="partially_returned", shipped=1, returned=1)
    context = synthetic_fulfillment_context(order)
    result = preview_fulfillment(order, approved_context=context)
    assert result["returns"]["status"] == "partial"
    assert result["preparation"]["remaining_units"] == 1


def test_multi_line_partial_shipment_uses_all_lines_and_unknown_second_line_never_yields_partial_preparation():
    order = synthetic_fulfillment_order(status="partially_shipped", shipped=1)
    other = deepcopy(order["lines"][0])
    other.update(external_line_id="SYN-LINE-2", variant_id="SYN-BLUE", shipped_quantity=0,
                 options=[{"name": "color", "value": "blue"}])
    order["lines"].append(other)
    context = synthetic_fulfillment_context(order)
    result = preview_fulfillment(order, approved_context=context)
    assert result["preparation"]["remaining_units"] == 3
    order["lines"][1]["options"] = None
    assert preview_fulfillment(order, approved_context=context)["preparation"]["remaining_units"] is None


def test_label_and_tracking_need_separate_explicit_proofs():
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    context.pop("label")
    context["tracking"]["synthetic"] = False
    result = preview_fulfillment(order, approved_context=context)
    assert result["label"] == result["tracking"] == {"proof": "unproven", "reference": None}


def test_fixed_demo_is_deterministic_synthetic_and_keeps_paths_and_release_blockers_visible():
    result = build_fulfillment_demo()
    assert result == build_fulfillment_demo()
    assert result["mode"] == "synthetic_fulfillment_preview" and result["contract_version"] == "synthetic-fulfillment-v1"
    assert result["effects"] == ZERO_EFFECTS and result["authorization_proven"] is False
    assert {row["channel"] for row in result["scenarios"]} == set(CHANNELS)
    assert len(result["scenarios"]) == len(result["paths"]) == 7
    assert result["release_blockers"]
    by_id = {row["id"]: row for row in result["scenarios"]}
    assert by_id["settlement_duplicate"]["settlement"]["net"] == "183.00"
    assert by_id["settlement_conflict"]["settlement"]["net"] is None
    assert by_id["merchant_pickup_cod"]["settlement"]["net"] is None
    assert by_id["partial_return"]["settlement"]["refunds"] == "100.00"
    assert all(row["status"] in {"proved_synthetic", "held", "isolated_platform"} for row in result["paths"])
    json.dumps(result, allow_nan=False)


def test_non_synthetic_input_and_missing_package_or_option_identity_cannot_qualify():
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    order["synthetic"] = False
    assert preview_fulfillment(order, approved_context=context)["status"] == "held"
    order["synthetic"] = True
    order.pop("package_id")
    assert fulfillment_scope(order) is None


@pytest.mark.parametrize("change", ["boolean_quantity", "foreign_line", "refund_without_return"])
def test_refund_proof_cannot_use_boolean_quantities_foreign_lines_or_an_unreturned_line(change):
    order = synthetic_fulfillment_order(status="partially_returned", shipped=2, returned=1)
    if change == "refund_without_return":
        order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    if change == "boolean_quantity":
        context["return_proofs"][0]["returned_quantity"] = True
    elif change == "foreign_line":
        context["return_proofs"].append({"external_line_id":"SYN-FOREIGN-LINE", "returned_quantity":1,
            "refund":{"amount":"100.00", "currency":"SAR"}})
    else:
        context["return_proofs"] = [{"external_line_id":"SYN-LINE-1", "returned_quantity":1,
            "refund":{"amount":"100.00", "currency":"SAR"}}]
    result = preview_fulfillment(order, approved_context=context)
    assert result["returns"]["refund_known"] is False and result["returns"]["refund_total"] is None
    assert result["status"] == "held"


@pytest.mark.parametrize("section,key", [("shipping", "fulfillment"), ("payment", "method")])
def test_malformed_method_evidence_stays_held(section, key):
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order)
    context[section][key] = []
    assert preview_fulfillment(order, approved_context=context)["status"] == "held"
