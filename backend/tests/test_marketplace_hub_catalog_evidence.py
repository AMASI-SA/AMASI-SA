"""PM8238499517: evidence disagreement cannot release synthetic offer exposure.

The public comparison seam alone is exercised. Fixtures contain no account or
product data from a real seller. No production module or earlier test is edited.
"""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.catalog_batch import preview_catalog_case
from test_marketplace_hub_catalog_exposure import (
    all_drafts, assert_no_live_effects, exposure_inputs, native_key, resource,
)


BENEFICIARIES = ("noon_ksa", "trendyol_ksa")


def evidence_inputs(beneficiary):
    values = exposure_inputs()
    values[5]["targets"] = [target for target in values[5]["targets"]
        if target["identity"]["channel"] == beneficiary and target["identity"]["product_id"] == "SYN-SINGLE"]
    assert len(values[5]["targets"]) == 1
    return values


def compare(values, publications):
    products, contexts, source, observed, _, policy = values
    return preview_catalog_case("unchanged", products, contexts, source,
        observed_listings=observed, published_observations=publications, distribution_policy=policy)


def assert_shared_increase_is_held(result, values, beneficiary):
    channel = next(row for row in result["channels"] if row["channel"] == beneficiary)
    plan = next(row for row in channel["drafts"] if row["identity"]["product_id"] == "SYN-SINGLE")
    product = next(row for row in values[0] if row["product_id"] == "SYN-SINGLE")
    # The conflicting or failed channel must not erase this channel's content
    # comparison while its increase awaits adequate exposure evidence.
    assert plan["desired"]["price"] == product["price"]
    assert plan["desired"]["images"] == product["images"]
    assert {row["field"] for row in plan["diff"]} >= {"price", "images"}
    assert_no_live_effects(result)
    shared = resource(result)
    assert shared["additional_offer_units"] == 0, {
        "resource": shared, "beneficiary": beneficiary, "action": plan["action"]}
    assert shared["existing_offer_units"] in (None, 1)
    assert shared["total_offer_units"] in (None, 1)
    assert plan["action"] == "held" and plan["quantity_exposure"]["blockers"]
    replay_channel = next(row for row in result["replay"]["actions_after_replay"] if row["channel"] == beneficiary)
    single_index = next(index for index, row in enumerate(values[0]) if row["product_id"] == "SYN-SINGLE")
    assert replay_channel["actions"][single_index] == "held"
    assert result["replay"]["same_identities"] is True
    assert result["replay"]["no_duplicate_drafts"] is True


@pytest.mark.parametrize("beneficiary", BENEFICIARIES)
def test_zero_published_quantity_cannot_erase_a_conflicting_observed_existing_offer(beneficiary):
    values = evidence_inputs(beneficiary)
    # Only this quantity changes: the independently observed snapshot continues
    # to prove the existing Amazon unit. No lowering has been reconciled.
    old = next(row for row in values[3].values() if row["identity"]["channel"] == "amazon_sa"
        and row["identity"]["product_id"] == "SYN-SINGLE")
    assert old["snapshot"]["quantity"] == 1
    published = next(row for row in values[4]["listings"] if row["identity"]["channel"] == "amazon_sa"
        and row["identity"]["product_id"] == "SYN-SINGLE")
    published["quantity"] = 0
    before = deepcopy(values)
    result = compare(values, values[4])
    assert values == before
    assert_shared_increase_is_held(result, values, beneficiary)


@pytest.mark.parametrize("beneficiary", BENEFICIARIES)
def test_failed_amazon_draft_preparation_cannot_drop_its_observed_offer_from_exposure(beneficiary):
    values = evidence_inputs(beneficiary)
    del values[1][("amazon_sa", "SYN-SINGLE")]
    assert len(values[3]) == 6  # Every candidate still has explicit listing evidence.
    old = next(row for row in values[3].values() if row["identity"]["channel"] == "amazon_sa"
        and row["identity"]["product_id"] == "SYN-SINGLE")
    assert old["snapshot"]["quantity"] == 1
    before = deepcopy(values)
    result = compare(values, None)
    assert values == before
    failed = next(row for row in result["channels"] if row["channel"] == "amazon_sa")
    assert failed["status"] == "error" and failed["drafts"] == []
    assert_shared_increase_is_held(result, values, beneficiary)


def amazon_single(values):
    return next(row for row in values[3].values() if row["identity"]["channel"] == "amazon_sa"
        and row["identity"]["product_id"] == "SYN-SINGLE")


def set_amazon_observed_quantity(values, quantity):
    amazon_single(values)["snapshot"]["quantity"] = quantity
    published = next(row for row in values[4]["listings"] if row["identity"]["channel"] == "amazon_sa"
        and row["identity"]["product_id"] == "SYN-SINGLE")
    published["quantity"] = quantity


def product_plan(result, channel, product_id):
    return next(row for row in all_drafts(result) if row["identity"]["channel"] == channel
        and row["identity"]["product_id"] == product_id)


def replay_action(result, values, channel, product_id):
    index = next(index for index, row in enumerate(values[0]) if row["product_id"] == product_id)
    repeated = next(row for row in result["replay"]["actions_after_replay"] if row["channel"] == channel)
    return repeated["actions"][index]


@pytest.mark.parametrize("beneficiary", BENEFICIARIES)
def test_consistent_independent_complete_zero_observation_releases_one_unit_once(beneficiary):
    values = evidence_inputs(beneficiary)
    first = compare(values, values[4])
    assert resource(first)["existing_offer_units"] == 1
    assert resource(first)["additional_offer_units"] == 0
    assert product_plan(first, beneficiary, "SYN-SINGLE")["action"] == "held"

    # This is a new, complete, consistent observation, not application of a
    # reduction draft. Both independent supplied sources now report zero.
    reduced = deepcopy(values)
    generation = "SYN-INDEPENDENT-OBSERVED-REDUCTION-V2"
    for source in (reduced[2], reduced[4], reduced[5]):
        source["generation"] = generation
    set_amazon_observed_quantity(reduced, 0)
    before = deepcopy(reduced)
    result = compare(reduced, reduced[4])
    shared = resource(result)
    assert shared["net_available_after_safety"] == 1
    assert shared["existing_offer_units"] == 0
    assert shared["additional_offer_units"] == shared["total_offer_units"] == 1
    assert shared["remaining_units"] == 0
    plan = product_plan(result, beneficiary, "SYN-SINGLE")
    assert plan["action"] == "create" and plan["desired"]["quantity"] == 1
    assert plan["quantity_exposure"]["existing_quantity"] == 0
    assert plan["quantity_exposure"]["allowed_ceiling"] == 1
    assert replay_action(result, reduced, beneficiary, "SYN-SINGLE") == "unchanged"
    assert result["replay"]["same_identities"] is result["replay"]["no_duplicate_drafts"] is True
    assert result["replay"]["applied_drafts_before"] == result["replay"]["applied_drafts_after"]
    assert compare(reduced, reduced[4]) == result
    assert reduced == before
    assert_no_live_effects(result)


@pytest.mark.parametrize("beneficiary", BENEFICIARIES)
@pytest.mark.parametrize("with_manifest", [False, True])
def test_observed_offer_outside_requested_products_remains_counted_on_replay(beneficiary, with_manifest):
    values = evidence_inputs(beneficiary)
    external = deepcopy(amazon_single(values))
    external["identity"].update(product_id="SYN-EXTERNAL-OLD-PRODUCT", sku="SYN-EXTERNAL-OLD-SKU")
    external["snapshot"]["sku"] = external["identity"]["sku"]
    external["components"] = [{"component_sku": "SYN-SHARED", "units_per_product": 1}]
    # Requested old listings now have zero quantity. The extra, unrequested
    # body alone proves that the final unit is still exposed elsewhere.
    set_amazon_observed_quantity(values, 0)
    values[3][native_key(external["identity"])] = external
    before = deepcopy(values)
    publications = values[4] if with_manifest else None
    result = compare(values, publications)
    shared = resource(result)
    assert shared["known_existing_subtotal"] == 1
    assert shared["additional_offer_units"] == 0
    if with_manifest:
        assert shared["existing_offer_units"] == shared["total_offer_units"] == 1
        assert shared["remaining_units"] == 0
    else:
        assert result["source"]["observations_complete"] is False
    assert product_plan(result, beneficiary, "SYN-SINGLE")["action"] == "held"
    assert replay_action(result, values, beneficiary, "SYN-SINGLE") == "held"
    assert len(all_drafts(result)) == 6
    assert all(plan["identity"]["product_id"] != "SYN-EXTERNAL-OLD-PRODUCT" for plan in all_drafts(result))
    assert result["replay"]["same_identities"] is result["replay"]["no_duplicate_drafts"] is True
    assert compare(values, publications) == result and values == before
    assert_no_live_effects(result)


@pytest.mark.parametrize("beneficiary", BENEFICIARIES)
def test_requested_observations_alone_do_not_prove_complete_marketplace_coverage(beneficiary):
    values = evidence_inputs(beneficiary)
    set_amazon_observed_quantity(values, 0)
    products = {row["product_id"]: row for row in values[0]}
    for observed in values[3].values():
        observed["components"] = deepcopy(products[observed["identity"]["product_id"]]["components"])
    before = deepcopy(values)
    result = compare(values, None)
    # All six requested native keys have valid zero observations and BOMs.
    # That bounded map is not independent evidence of exhaustive coverage.
    assert len(values[3]) == 6
    assert result["source"]["observations_complete"] is False
    assert resource(result)["known_existing_subtotal"] == 0
    assert resource(result)["additional_offer_units"] == 0
    assert product_plan(result, beneficiary, "SYN-SINGLE")["action"] == "held"
    assert replay_action(result, values, beneficiary, "SYN-SINGLE") == "held"
    assert values == before
    assert_no_live_effects(result)


def test_old_observed_bom_is_not_replaced_by_current_requested_components():
    values = evidence_inputs("noon_ksa")
    old = amazon_single(values)
    old["components"] = [{"component_sku": "SYN-SHARED", "units_per_product": 2}]
    old["snapshot"]["components"] = deepcopy(old["components"])
    values[2]["net_available_after_safety"]["SYN-SHARED"] = 2
    before = deepcopy(values)
    result = compare(values, None)
    assert values[0][0]["components"] == [{"component_sku": "SYN-SHARED", "units_per_product": 1}]
    # Completeness remains unproved, but the known subtotal must still use the
    # old listing's two components rather than the new draft's single unit.
    assert resource(result)["known_existing_subtotal"] == 2
    assert resource(result)["additional_offer_units"] == 0
    old_plan = product_plan(result, "amazon_sa", "SYN-SINGLE")
    assert old_plan["action"] == "held"
    assert "catalog_existing_binding_conflict" in old_plan["quantity_exposure"]["blockers"]
    assert product_plan(result, "noon_ksa", "SYN-SINGLE")["action"] == "held"
    assert replay_action(result, values, "noon_ksa", "SYN-SINGLE") == "held"
    assert values == before
    assert_no_live_effects(result)


@pytest.mark.parametrize("beneficiary", BENEFICIARIES)
def test_complete_manifest_scopes_conflict_without_blocking_an_independent_component(beneficiary):
    values = exposure_inputs(independent=True, edit_content=True)
    values[5]["targets"] = [target for target in values[5]["targets"]
        if target["identity"]["channel"] == beneficiary
        and target["identity"]["product_id"] in ("SYN-SINGLE", "SYN-INDEPENDENT")]
    published = next(row for row in values[4]["listings"] if row["identity"]["channel"] == "amazon_sa"
        and row["identity"]["product_id"] == "SYN-SINGLE")
    published["quantity"] = 0
    before = deepcopy(values)
    result = compare(values, values[4])
    assert result["source"]["observations_complete"] is True
    assert resource(result)["existing_offer_units"] is None
    assert resource(result)["additional_offer_units"] == 0
    assert_shared_increase_is_held(result, values, beneficiary)
    independent = resource(result, "SYN-INDEPENDENT-COMPONENT")
    assert independent["existing_offer_units"] == 0
    assert independent["additional_offer_units"] == independent["total_offer_units"] == 1
    assert independent["remaining_units"] == 2
    plan = product_plan(result, beneficiary, "SYN-INDEPENDENT")
    assert plan["action"] == "create" and plan["desired"]["quantity"] == 1
    assert replay_action(result, values, beneficiary, "SYN-INDEPENDENT") == "unchanged"
    assert compare(values, values[4]) == result and values == before
