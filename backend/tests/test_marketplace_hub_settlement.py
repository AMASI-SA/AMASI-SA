"""Reconcile synthetic facts once through scoped aliases and one writer."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS
from marketplace_hub.fulfillment import ZERO_EFFECTS, preview_fulfillment
from marketplace_hub.fulfillment_fixtures import (synthetic_fulfillment_context, synthetic_fulfillment_order,
    synthetic_settlement_context, synthetic_settlement_observations)
from marketplace_hub.settlement import preview_settlement


def scenario(channel="amazon_sa", *, cod=False, collected=False, refund_known=True, **kwargs):
    order = synthetic_fulfillment_order(channel, **kwargs)
    shipping_context = synthetic_fulfillment_context(order, cod=cod, collected=collected, refund_known=refund_known)
    shipping = preview_fulfillment(order, approved_context=shipping_context)
    policy = synthetic_settlement_context(order)
    return order, shipping, policy, synthetic_settlement_observations(policy)


def reconcile(values):
    order, shipping, policy, observations = values
    return preview_settlement(order, shipping, approved_context=policy, observations=observations)


@pytest.mark.parametrize("channel", CHANNELS)
def test_three_system_references_and_retries_count_each_invoice_and_deduction_once(channel):
    values = scenario(channel)
    order, shipping, policy, observations = values
    observations.extend(deepcopy(observations))
    observations.reverse()
    original = deepcopy(values)
    result = reconcile(values)
    assert result["status"] == "proved_synthetic" and result["known"] is True
    assert (result["gross"], result["deductions"], result["refunds"], result["net"]) == ("200.00", "17.00", "0.00", "183.00")
    assert len(result["matched_effects"]) == 3
    assert all(effect["counted_once"] and effect["duplicate_observations"] == 3 for effect in result["matched_effects"])
    assert all(effect["observed_systems"] == ["erp", "qoyod", "salla"] for effect in result["matched_effects"])
    assert result["bank_match"] == "unproven" and result["conflicts"] == []
    assert result["effects"] == ZERO_EFFECTS and result["operational_effect"] is False
    assert result["authorization_proven"] is False and values == original


@pytest.mark.parametrize("channel", CHANNELS)
def test_missing_explicit_writer_policy_cannot_choose_one_of_three_systems(channel):
    values = scenario(channel)
    values[2]["effects"][0].pop("writer")
    result = reconcile(values)
    assert result["known"] is False and result["net"] is None
    assert "effect_policy_unproven" in result["blockers"]


@pytest.mark.parametrize("channel", CHANNELS)
def test_another_writer_conflicts_instead_of_creating_three_invoices(channel):
    values = scenario(channel)
    for observation in values[3]:
        if observation["kind"] == "invoice":
            observation["role"] = "writer"
    result = reconcile(values)
    assert result["status"] == "held" and result["net"] is None
    assert "effect_multiple_writers" in result["blockers"]
    invoice = next(effect for effect in result["matched_effects"] if effect["kind"] == "invoice")
    assert invoice["status"] == "conflicted" and invoice["counted_once"] is False
    assert all(conflict["effect_id"] == "SYN-INVOICE" for conflict in result["conflicts"])


@pytest.mark.parametrize("change", ["value", "currency", "role", "alias", "same_reference_changed_value"])
def test_value_currency_role_and_reference_conflicts_are_retained(change):
    values = scenario()
    row = next(observation for observation in values[3] if observation["kind"] == "invoice" and observation["system"] == "qoyod")
    if change == "value":
        row["amount"] = "199.00"
    elif change == "currency":
        row["currency"] = "USD"
    elif change == "role":
        copy = deepcopy(row); copy["role"] = "reference"; values[3].append(copy)
    elif change == "alias":
        row["reference"] = "SYN-UNAPPROVED-INVOICE-REFERENCE"
    else:
        copy = deepcopy(row); copy["amount"] = "201.00"; values[3].append(copy)
    result = reconcile(values)
    assert result["known"] is False and result["net"] is None and result["conflicts"]


@pytest.mark.parametrize("field,value", [("channel", "noon_ksa"), ("seller_id", "synthetic-other-seller"),
    ("external_order_id", "SYN-OTHER-ORDER"), ("package_id", "SYN-OTHER-PACKAGE"), ("currency", "USD")])
def test_settlement_policy_is_bound_to_the_same_order_package_and_currency(field, value):
    values = scenario()
    values[2]["scope"][field] = value
    result = reconcile(values)
    assert result["status"] == "held" and result["net"] is None
    assert result["blockers"] == ["approved_settlement_scope_missing"]


@pytest.mark.parametrize("field,value", [("channel", "noon_ksa"), ("seller_id", "synthetic-other-seller"),
                                       ("package_id", "SYN-OTHER-PACKAGE")])
def test_same_external_order_number_in_another_channel_seller_or_package_is_independent(field, value):
    current = scenario()
    foreign = deepcopy(current[3])
    for row in foreign:
        row["scope"][field] = value
        row["amount"] = "999.00"
    current[3].extend(foreign)
    result = reconcile(current)
    assert result["known"] is True and result["net"] == "183.00"
    assert result["ignored_observations"] == len(foreign)


@pytest.mark.parametrize("scope_change", ["line", "currency"])
def test_same_order_with_a_different_line_snapshot_or_currency_conflicts(scope_change):
    values = scenario()
    extra = deepcopy(values[3][0])
    if scope_change == "line":
        extra["scope"]["lines"][0]["options"] = [{"name": "color", "value": "blue"}]
    else:
        extra["scope"]["currency"] = "USD"
    values[3].append(extra)
    result = reconcile(values)
    assert result["net"] is None and "effect_order_scope_conflict" in result["blockers"]


def test_conflicting_order_does_not_block_an_independent_correct_order_or_mutate_its_evidence():
    good = scenario("trendyol_ksa", external_order_id="SYN-INDEPENDENT-GOOD")
    bad = scenario("amazon_sa", external_order_id="SYN-CONFLICTING-BAD")
    bad[3][0]["role"] = "writer"
    before = deepcopy(good)
    results = [reconcile(bad), reconcile(good)]
    assert results[0]["known"] is False and results[0]["conflicts"]
    assert results[1]["known"] is True and results[1]["net"] == "183.00"
    assert good == before and all(result["effects"] == ZERO_EFFECTS for result in results)


@pytest.mark.parametrize("channel", CHANNELS)
def test_partial_return_refund_matches_exact_line_quantity_once_without_restock(channel):
    values = scenario(channel, status="partially_returned", shipped=2, returned=1)
    values[3].extend(deepcopy(values[3]))
    result = reconcile(values)
    assert (result["gross"], result["refunds"], result["net"]) == ("200.00", "100.00", "83.00")
    refund = next(effect for effect in result["matched_effects"] if effect["kind"] == "refund")
    assert refund["counted_once"] is True and refund["duplicate_observations"] == 3
    assert values[1]["returns"]["inventory_restock_proven"] is False
    assert values[1]["returns"]["proposed_restock_units"] is None


@pytest.mark.parametrize("change", ["refund_unknown", "wrong_quantity", "wrong_line", "duplicated_allocation"])
def test_return_count_does_not_manufacture_refund_or_allow_wrong_or_repeated_refund_allocation(change):
    values = scenario(status="partially_returned", shipped=2, returned=1, refund_known=change != "refund_unknown")
    refund = next(effect for effect in values[2]["effects"] if effect["kind"] == "refund")
    if change == "wrong_quantity":
        refund["line_allocations"][0]["returned_quantity"] = 2
    elif change == "wrong_line":
        refund["line_allocations"][0]["external_line_id"] = "SYN-UNRELATED-LINE"
    elif change == "duplicated_allocation":
        refund["line_allocations"].extend(deepcopy(refund["line_allocations"]))
    result = reconcile(values)
    assert result["known"] is False and result["net"] is None
    assert {"return_refund_unproven", "refund_line_allocation_unproven"} & set(result["blockers"])


@pytest.mark.parametrize("collected", [False, True])
def test_cod_collection_evidence_is_separate_from_invoice_handoff_and_shipping_fee(collected):
    values = scenario(cod=True, collected=collected)
    result = reconcile(values)
    assert values[1]["status"] == "proved_synthetic"
    assert result["known"] is collected
    assert result["net"] == ("183.00" if collected else None)
    assert ("cod_collection_unproven" in result["blockers"]) is not collected


def test_a_zero_fee_requires_explicit_money_and_its_matching_single_deduction():
    values = scenario()
    values[1]["shipping_fee"]["amount"] = "0.00"
    shipping = next(effect for effect in values[2]["effects"] if effect.get("category") == "shipping")
    shipping["amount"] = "0.00"
    values[3][:] = synthetic_settlement_observations(values[2])
    result = reconcile(values)
    assert result["known"] is True and result["deductions"] == "5.00" and result["net"] == "195.00"
    values[1]["shipping_fee"].update(known=False, amount=None)
    unknown = reconcile(values)
    assert unknown["known"] is False and unknown["net"] is None


@pytest.mark.parametrize("change", ["incomplete_manifest", "duplicate_invoice_policy", "no_writer_observed", "missing_price", "unmatched_effect"])
def test_incomplete_accounting_evidence_stays_unproved_instead_of_defaulting_to_zero(change):
    values = scenario()
    if change == "incomplete_manifest":
        values[2]["reconciliation_complete"] = False
    elif change == "duplicate_invoice_policy":
        invoice = deepcopy(values[2]["effects"][0]); invoice["effect_id"] = "SYN-SECOND-INVOICE"
        invoice["references"] = [{"system":"qoyod", "reference":"SYN-SECOND-QOYOD-INVOICE"}]
        values[2]["effects"].append(invoice)
        values[3][:] = synthetic_settlement_observations(values[2])
    elif change == "no_writer_observed":
        values[3][:] = [row for row in values[3] if row["role"] != "writer"]
    elif change == "missing_price":
        values[0]["lines"][0]["unit_price"] = None
        for scope in (values[1]["scope"], values[2]["scope"], *(row["scope"] for row in values[3])):
            scope["lines"][0]["unit_price"] = None
    else:
        extra = deepcopy(values[3][0]); extra["reference"] = "SYN-UNMATCHED-DEDUCTION"; extra["kind"] = "deduction"
        values[3].append(extra)
    result = reconcile(values)
    assert result["status"] == "held" and result["net"] is None and result["blockers"]


def test_platform_settlement_and_wrong_fulfillment_snapshot_cannot_use_merchant_contract():
    values = scenario(fulfillment="platform")
    assert reconcile(values)["status"] == "isolated_platform"
    values = scenario()
    values[1]["scope"]["package_id"] = "SYN-WRONG-PACKAGE"
    assert reconcile(values)["blockers"] == ["settlement_fulfillment_scope_mismatch"]


def test_policy_alias_collision_is_not_amount_based_deduplication():
    values = scenario()
    values[2]["effects"][1]["references"][0] = deepcopy(values[2]["effects"][0]["references"][0])
    result = reconcile(values)
    assert result["net"] is None and "effect_reference_ambiguous" in result["blockers"]


def test_same_aggregate_refund_cannot_move_money_between_two_returned_lines():
    order = synthetic_fulfillment_order(status="partially_returned", shipped=2, returned=1)
    other = deepcopy(order["lines"][0])
    other.update(external_line_id="SYN-LINE-2", seller_sku="SYN-OTHER-PRODUCT", unit_price="200.00")
    order["lines"].append(other)
    shipping = preview_fulfillment(order, approved_context=synthetic_fulfillment_context(order))
    assert [line["refund_amount"] for line in shipping["returns"]["lines"]] == ["100.00", "200.00"]
    policy = synthetic_settlement_context(order)
    refund = next(effect for effect in policy["effects"] if effect["kind"] == "refund")
    refund["line_allocations"][0]["amount"] = "150.00"
    refund["line_allocations"][1]["amount"] = "150.00"
    observations = synthetic_settlement_observations(policy)
    result = preview_settlement(order, shipping, approved_context=policy, observations=observations)
    assert result["known"] is False and result["net"] is None
    assert "refund_line_allocation_unproven" in result["blockers"]


def test_cod_receipt_for_another_amount_cannot_prove_the_full_invoice_net():
    order = synthetic_fulfillment_order()
    context = synthetic_fulfillment_context(order, cod=True, collected=True)
    context["payment"]["collectable"]["amount"] = context["payment"]["collection"]["amount"] = "199.00"
    shipping = preview_fulfillment(order, approved_context=context)
    policy = synthetic_settlement_context(order)
    result = preview_settlement(order, shipping, approved_context=policy, observations=synthetic_settlement_observations(policy))
    assert result["known"] is False and result["net"] is None
    assert "cod_collection_total_unproven" in result["blockers"]


@pytest.mark.parametrize("field", ["writer", "kind"])
def test_malformed_effect_policy_stays_unknown(field):
    values = scenario()
    values[2]["effects"][0][field] = []
    result = reconcile(values)
    assert result["known"] is False and result["net"] is None
