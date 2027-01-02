"""Legacy detail is optional evidence, never a second deduction or JSON payload."""
from copy import deepcopy
from decimal import Decimal
import json

import pytest

from mezan_mcp.ads_decision_profit import order_facts
from tests.test_mezan_mcp_profit_accuracy import actual_cost, source


MISSING = object()


def facts(details=MISSING, **changes):
    cost = actual_cost(**changes)
    cost.pop("components_detail")
    if details is not MISSING:
        cost["components_detail"] = deepcopy(details)
    return order_facts(source(), [cost], {}, {}, "confirmed")


def preserved(result):
    product = result["products"][0]
    # 115 inclusive sales -15 explicit VAT -40 authoritative whole-line goods
    # -12 shipping -6.90 fees -5 direct expenses. Optional detail adds no cost.
    assert result["product_cost_sar"] == product["product_cost_sar"] == 40
    assert result["profit_before_ads_sar"] == product["profit_before_ads_sar"] == 36.1
    assert result["order_margin_before_shared_operating_expenses_sar"] == 41.1
    json.dumps(result, allow_nan=False)
    return product


def unavailable(product):
    assert product["cost_components"] == []
    assert product["cost_components_complete"] is False
    assert product["cost_components_missing_data"] == ["historical_cost_breakdown_unavailable"]
    assert product["packaging_cost_sar"] is None


@pytest.mark.parametrize("details", [MISSING, None, []])
def test_totals_only_preserve_cost_and_profit_without_inventing_detail(details):
    unavailable(preserved(facts(details)))


def test_valid_partial_legacy_packaging_remains_known_without_complete_breakdown():
    product = preserved(facts([{"kind": "packaging", "total_cost": 4},
        {"kind": "resource", "total_cost": 3}]))
    assert len(product["cost_components"]) == 2
    assert sum(row["total_cost"] for row in product["cost_components"]) == 7
    assert product["packaging_cost_sar"] == 4
    assert product["cost_components_complete"] is False
    assert product["cost_components_missing_data"] == ["historical_cost_breakdown_unavailable"]


def test_unreconciled_partial_detail_never_claims_complete_cost():
    product = preserved(facts([{"kind": "product", "total_cost": 20},
        {"kind": "resource", "total_cost": 10}]))
    assert sum(row["total_cost"] for row in product["cost_components"]) == 30
    assert product["cost_components_complete"] is False
    assert product["cost_components_missing_data"] == ["historical_cost_breakdown_unavailable"]


def test_reconciled_legacy_detail_can_be_complete_without_changing_deduction():
    product = preserved(facts([{"kind": "product", "total_cost": 30},
        {"kind": "resource", "total_cost": 7}, {"kind": "service", "total_cost": 3}]))
    assert product["cost_components_complete"] is True
    assert product["cost_components_missing_data"] == []
    assert sum(row["total_cost"] for row in product["cost_components"]) == 40


@pytest.mark.parametrize("amount", ["1E+1000000", float("nan"), float("inf"), float("-inf"),
    {"amount": 4}, -1, 41])
def test_invalid_legacy_amount_discards_optional_detail_without_crash_or_nonfinite_json(amount):
    unavailable(preserved(facts([{"kind": "packaging", "total_cost": amount}])))


@pytest.mark.parametrize("details", [
    [{"kind": "packaging", "total_cost": 4}, "DO-NOT-EMIT-MALFORMED-ROW"],
    [{"kind": "packaging", "total_cost": 4, "quantity": [1]}],
    [{"kind": "packaging", "total_cost": 4, "quantity": "1E+1000000"}],
    [{"kind": "packaging", "total_cost": 4, "unit_cost": {"amount": 4}}],
    [{"kind": "DO-NOT-EMIT-UNRECOGNIZED-KIND", "total_cost": 4}],
    [{"kind": "packaging", "total_cost": 4, "line_cost_sar": 5}],
    [{"kind": "product", "unit_cost": 40, "quantity": 1}],
    [{"kind": "resource", "total_cost": 0}] * 101,
])
def test_malformed_or_unbounded_legacy_breakdown_is_entirely_unknown(details):
    unavailable(preserved(facts(details)))


def test_legacy_detail_drops_source_text_metadata_and_nested_optional_identity():
    product = preserved(facts([{"kind": "packaging", "total_cost": "4.00", "quantity": "1",
        "unit_cost": "4.00", "label": "DO-NOT-EMIT-LABEL", "cost_source": {"token": "DO-NOT-EMIT-SOURCE"},
        "resource_id": {"customer": "DO-NOT-EMIT-CUSTOMER"}, "metadata": "DO-NOT-EMIT-METADATA"},
        {"kind": "resource", "total_cost": 3, "cost_stage": "DO-NOT-EMIT-STAGE", "cost_source": "DO-NOT-EMIT-FREE-TEXT"}]))
    assert "DO-NOT-EMIT" not in json.dumps(product, allow_nan=False)
    assert product["packaging_cost_sar"] == 4
    assert product["cost_components_complete"] is False
    for row in product["cost_components"]:
        assert "cost_source" not in row and "metadata" not in row
        assert row.get("cost_stage", "actual") == "actual"


@pytest.mark.parametrize("amount", ["40.00", Decimal("40.00")])
def test_legacy_numeric_scalars_are_json_numbers_with_bounded_optional_ids(amount):
    product = preserved(facts([{"kind": "product", "total_cost": amount, "quantity": "1",
        "unit_cost": amount, "product_id": "product-safe", "resource_id": "resource:1", "variant_id": 7}]))
    detail = product["cost_components"][0]
    assert type(detail["total_cost"]) in (int, float) and detail["total_cost"] == 40
    assert type(detail["unit_cost"]) in (int, float) and type(detail["quantity"]) in (int, float)
    assert detail["product_id"] == "product-safe" and detail["resource_id"] == "resource:1" and detail["variant_id"] == 7
    assert product["cost_components_complete"] is True


def test_invalid_optional_legacy_ids_are_omitted_without_erasing_valid_amount():
    product = preserved(facts([{"kind": "product", "total_cost": 40, "product_id": "x" * 1001,
        "variant_id": ["DO-NOT-EMIT-IDENTITY"], "resource_id": True}]))
    detail = product["cost_components"][0]
    assert not {"product_id", "variant_id", "resource_id"} & detail.keys()
    assert detail["total_cost"] == 40 and product["cost_components_complete"] is True


def test_utf8_native_identifiers_are_preserved_without_packaging_inference():
    identities = {"product_id": "صنف-أ/1", "variant_id": "مقاس (كبير) #1", "resource_id": "مورد:ب"}
    product = preserved(facts([{"kind": "resource", "total_cost": 40, **identities}]))
    assert all(product["cost_components"][0][key] == value for key, value in identities.items())
    assert product["packaging_cost_sar"] is None


@pytest.mark.parametrize("identity", ["unsafe\nidentifier", 2**80])
def test_control_characters_or_out_of_range_optional_ids_are_omitted(identity):
    product = preserved(facts([{"kind": "product", "total_cost": 40, "resource_id": identity}]))
    assert "resource_id" not in product["cost_components"][0]


def test_generic_resource_identity_or_name_never_proves_packaging():
    product = preserved(facts([{"kind": "resource", "total_cost": 4,
        "resource_id": "box", "label": "packaging", "name": "bag"}]))
    assert product["packaging_cost_sar"] is None
    assert product["cost_components_complete"] is False


def test_explicit_incomplete_legacy_scope_stays_unknown_even_when_amounts_reconcile():
    product = preserved(facts([{"kind": "product", "total_cost": 40}], cost_detail_scope_complete=False))
    assert product["cost_components_complete"] is False
    assert product["cost_components_missing_data"] == ["historical_cost_breakdown_unavailable"]


@pytest.mark.parametrize("quantity,unit_cost,valid", [(2, 100, False), (0, 0, False), (2, 2, True)])
def test_legacy_unit_and_quantity_must_reconcile_with_explicit_whole_line_amount(quantity, unit_cost, valid):
    product = preserved(facts([{"kind": "packaging", "quantity": quantity,
        "unit_cost": unit_cost, "total_cost": 4}, {"kind": "product", "total_cost": 36}]))
    if not valid:
        unavailable(product)
    else:
        assert product["packaging_cost_sar"] == 4
        assert product["cost_components_complete"] is True
        assert sum(row["total_cost"] for row in product["cost_components"]) == 40


def test_native_and_legacy_component_amount_basis_describes_both_frozen_shapes():
    legacy = preserved(facts([{"kind": "product", "total_cost": 40}]))
    native = preserved(facts(cost_detail_cells=[{"key": "base", "kind": "product",
        "status": "costed", "unit_cost": 40}]))
    assert {row["cost_components_amount_basis"] for row in (legacy, native)} == {
        "frozen_component_amounts_before_aggregate_rounding"}
