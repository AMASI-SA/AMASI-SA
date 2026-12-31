"""Black-box acceptance of existing listing exposure in the synthetic preview.

These checks concern one in-memory comparison and replay. They do not claim a
durable inventory reservation, a persisted listing or live publish idempotency.
"""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.catalog import listing_identity
from marketplace_hub.catalog_batch import preview_catalog_case
from marketplace_hub.catalog_fixtures import catalog_inputs, shared_catalog_source
from marketplace_hub.contract import CHANNELS, identity


def native_key(value):
    return identity([value[name] for name in ("channel", "seller_id", "sku")])


def snapshot(product, context, quantity):
    return {"sku":context["mapping"]["sku"], "variant_id":product["variant_id"],
        "options":deepcopy(product["options"]), "category_id":context["category"]["id"],
        **{name:deepcopy(product[name]) for name in ("brand", "title", "description", "images", "price", "identifier")},
        "attributes":deepcopy(context["attributes"]), "quantity":quantity,
        "provider_fields":deepcopy(context["provider_fields"])}


def exposure_inputs(*, unknown_shared=False, independent=False, independent_existing=False, edit_content=False):
    products, contexts = catalog_inputs()
    source = shared_catalog_source()
    source["net_available_after_safety"] = {"SYN-SHARED":1, "SYN-BOX":3}
    if independent:
        product = deepcopy(products[0])
        product.update(product_id="SYN-INDEPENDENT", sku="SYN-INTERNAL-INDEPENDENT", variant_id="SYN-GREEN",
            title="Synthetic independent item", options=[{"name":"color", "value":"green"}],
            components=[{"component_sku":"SYN-INDEPENDENT-COMPONENT", "units_per_product":1}])
        product["identifier"].update(value="1234567890142", evidence_id="SYN-INDEPENDENT-GTIN")
        products.append(product)
        source["net_available_after_safety"]["SYN-INDEPENDENT-COMPONENT"] = 3
        for channel in CHANNELS:
            context = deepcopy(contexts[(channel, "SYN-SINGLE")])
            context["scope"].update(product_id=product["product_id"], source_sku=product["sku"],
                variant_id=product["variant_id"], options=deepcopy(product["options"]))
            context["mapping"]["sku"] = "SYN-" + channel + "-INDEPENDENT"
            context["identifier_evidence"].update(product_id=product["product_id"], variant_id=product["variant_id"],
                value=product["identifier"]["value"], evidence_id=product["identifier"]["evidence_id"])
            if channel == "trendyol_ksa":
                context["provider_fields"]["product_main_id"] = "SYN-INDEPENDENT-MODEL"
            contexts[(channel, product["product_id"])] = context
    observed, publications, targets = {}, [], []
    for channel in CHANNELS:
        for product in products:
            context = contexts[(channel, product["product_id"])]
            listing_id = listing_identity(channel, product, context)
            exists = ((channel == "amazon_sa" and product["product_id"] == "SYN-SINGLE")
                or (independent_existing and product["product_id"] == "SYN-INDEPENDENT"))
            quantity = None if exists and unknown_shared and product["product_id"] == "SYN-SINGLE" else 1 if exists else 0
            row = {"synthetic":True, "observed":True, "exists":exists, "identity":deepcopy(listing_id)}
            if exists:
                row.update(snapshot=snapshot(product, context, quantity), listing_status="approved", provider_ids={"content_id":123})
                if edit_content:
                    row["snapshot"]["price"] = {"amount":"90.00", "currency":"SAR"}
                    row["snapshot"]["images"] = ["https://synthetic.invalid/catalog/earlier.jpg"]
            observed[native_key(listing_id)] = row
            publications.append({"synthetic":True, "observed":True, "identity":deepcopy(listing_id),
                "components":deepcopy(product["components"]), "quantity":quantity})
            targets.append({"identity":deepcopy(listing_id), "quantity":product["preview_offer_quantity"]})
    published = {"synthetic":True, "complete":True, "generation":source["generation"], "listings":publications}
    policy = {"synthetic":True, "approved":True, "source":"synthetic_listing_distribution_policy",
              "generation":source["generation"], "targets":targets}
    return products, contexts, source, observed, published, policy


def preview(values, *, policy="provided"):
    products, contexts, source, observed, published, declared_policy = values
    return preview_catalog_case("unchanged", products, contexts, source,
        observed_listings=observed, published_observations=published,
        distribution_policy=declared_policy if policy == "provided" else policy)


def all_drafts(result):
    return [draft for channel in result["channels"] for draft in channel["drafts"]]


def resource(result, component="SYN-SHARED"):
    return next(row for row in result["source"]["resources"] if row["component_sku"] == component)


def assert_no_live_effects(result):
    assert result["source"]["allocation_effect"] is False
    for draft in all_drafts(result):
        assert draft["synthetic"] is True
        assert draft["sendable"] is draft["operational_effect"] is draft["authorization_proven"] is False


def test_existing_unchanged_offer_uses_the_last_net_unit_before_single_and_bundle_comparisons():
    values = exposure_inputs()
    before = deepcopy(values)
    result = preview(values)
    shared = resource(result)
    assert shared["net_available_after_safety"] == 1
    assert shared["existing_offer_units"] == shared["total_offer_units"] == 1
    assert shared["additional_offer_units"] == shared["proposed_offer_units"] == shared["remaining_units"] == 0
    plans = all_drafts(result)
    assert len(plans) == 6
    existing = next(row for row in plans if row["identity"]["channel"] == "amazon_sa" and row["identity"]["product_id"] == "SYN-SINGLE")
    assert existing["action"] == "unchanged"
    assert existing["quantity_exposure"]["existing_quantity"] == 1
    assert existing["quantity_exposure"]["requested_quantity"] == 1
    assert existing["quantity_exposure"]["theoretical_limit"] == existing["quantity_exposure"]["allowed_ceiling"] == 1
    for plan in plans:
        if plan is existing:
            continue
        assert plan["action"] == "held"
        assert plan["quantity_exposure"]["existing_quantity"] == 0
        assert plan["quantity_exposure"]["allowed_ceiling"] in (0, None)
        assert plan["quantity_exposure"]["blockers"]
        if plan["identity"]["product_id"] == "SYN-SINGLE":
            # A theoretical per-option capacity of 1 is not another sellable 1.
            assert plan["quantity_exposure"]["theoretical_limit"] == 1
    assert result["source_unchanged"] is True and values == before
    assert_no_live_effects(result)


def test_repeated_scratch_preview_does_not_add_exposure_or_another_listing_identity():
    values = exposure_inputs()
    first, repeated = preview(values), preview(values)
    assert first == repeated
    assert first["replay"]["same_identities"] is True and first["replay"]["no_duplicate_drafts"] is True
    assert first["replay"]["applied_drafts_before"] == first["replay"]["applied_drafts_after"] == 1
    assert resource(first)["existing_offer_units"] == resource(repeated)["total_offer_units"] == 1
    assert resource(repeated)["additional_offer_units"] == 0


def test_unknown_published_quantity_blocks_shared_increases_but_keeps_content_diffs_and_independent_drafts():
    values = exposure_inputs(unknown_shared=True, independent=True, edit_content=True)
    result = preview(values)
    shared = resource(result)
    assert shared["existing_offer_units"] is shared["total_offer_units"] is shared["remaining_units"] is None
    assert shared["additional_offer_units"] == 0
    shared_plans = [plan for plan in all_drafts(result) if plan["identity"]["product_id"] != "SYN-INDEPENDENT"]
    assert len(shared_plans) == 6 and all(plan["action"] == "held" for plan in shared_plans)
    current = next(plan for plan in shared_plans if plan["identity"]["channel"] == "amazon_sa" and plan["identity"]["product_id"] == "SYN-SINGLE")
    assert current["quantity_exposure"]["existing_quantity"] is None
    assert {row["field"] for row in current["diff"]} >= {"price", "images"}
    assert current["desired"]["price"] == {"amount":"100.00", "currency":"SAR"}
    assert current["desired"]["images"] != current["existing"]["images"]
    independent = [plan for plan in all_drafts(result) if plan["identity"]["product_id"] == "SYN-INDEPENDENT"]
    assert len(independent) == 3 and all(plan["action"] == "create" and plan["desired"]["quantity"] == 1 for plan in independent)
    assert resource(result, "SYN-INDEPENDENT-COMPONENT")["additional_offer_units"] == 3
    assert resource(result, "SYN-INDEPENDENT-COMPONENT")["remaining_units"] == 0
    assert_no_live_effects(result)


def test_explicit_none_policy_holds_increases_without_erasing_price_images_or_existing_independent_offers():
    values = exposure_inputs(independent=True, independent_existing=True, edit_content=True)
    result = preview(values, policy=None)
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 1
    assert resource(result)["additional_offer_units"] == 0
    independent = resource(result, "SYN-INDEPENDENT-COMPONENT")
    assert independent["existing_offer_units"] == independent["total_offer_units"] == 3
    assert independent["additional_offer_units"] == independent["remaining_units"] == 0
    existing = [plan for plan in all_drafts(result) if plan["identity"]["product_id"] == "SYN-INDEPENDENT"
        or (plan["identity"]["channel"] == "amazon_sa" and plan["identity"]["product_id"] == "SYN-SINGLE")]
    assert len(existing) == 4
    for plan in existing:
        assert {row["field"] for row in plan["diff"]} >= {"price", "images"}
        assert plan["quantity_exposure"]["existing_quantity"] == 1
        assert plan["quantity_exposure"]["requested_quantity"] == 1
        assert plan["desired"]["price"]["amount"] == "100.00"
    new = [plan for plan in all_drafts(result) if plan not in existing]
    assert new and all(plan["action"] == "held" and plan["quantity_exposure"]["blockers"] for plan in new)
    assert_no_live_effects(result)


def test_missing_shared_targets_does_not_block_an_explicit_policy_for_an_independent_component():
    values = exposure_inputs(independent=True, edit_content=True)
    values[5]["targets"] = [target for target in values[5]["targets"] if target["identity"]["product_id"] == "SYN-INDEPENDENT"]
    result = preview(values)
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 1
    assert resource(result)["additional_offer_units"] == 0
    independent = [plan for plan in all_drafts(result) if plan["identity"]["product_id"] == "SYN-INDEPENDENT"]
    assert len(independent) == 3 and all(plan["action"] == "create" for plan in independent)
    assert resource(result, "SYN-INDEPENDENT-COMPONENT")["additional_offer_units"] == 3
    assert resource(result, "SYN-INDEPENDENT-COMPONENT")["total_offer_units"] == 3


@pytest.mark.parametrize("change", ["incomplete_manifest", "wrong_observation_generation", "wrong_policy_generation"])
def test_unproved_manifest_or_policy_generation_cannot_become_an_authority_for_additional_exposure(change):
    values = exposure_inputs(edit_content=True)
    if change == "incomplete_manifest":
        values[4]["complete"] = False
    elif change == "wrong_observation_generation":
        values[4]["generation"] = "SYN-OTHER-GENERATION"
    else:
        values[5]["generation"] = "SYN-OTHER-GENERATION"
    result = preview(values)
    assert resource(result)["additional_offer_units"] == 0
    for plan in all_drafts(result):
        exposure = plan["quantity_exposure"]
        if exposure["existing_quantity"] == 0:
            assert plan["action"] == "held" and exposure["blockers"]
    current = next(plan for plan in all_drafts(result) if plan["identity"]["channel"] == "amazon_sa" and plan["identity"]["product_id"] == "SYN-SINGLE")
    assert {row["field"] for row in current["diff"]} >= {"price", "images"}


def test_replay_cannot_use_an_unconfirmed_quantity_reduction_to_enable_another_shared_listing():
    values = exposure_inputs()
    # An accepted comparison reducing the existing listing to zero is not a
    # provider acknowledgment. Its old unit remains exposed during replay.
    values[0][0]["preview_offer_quantity"] = 0
    values[0][1]["components"][0]["units_per_product"] = 1
    for listing in values[4]["listings"]:
        if listing["identity"]["product_id"] == "SYN-BUNDLE":
            listing["components"][0]["units_per_product"] = 1
    for target in values[5]["targets"]:
        target["quantity"] = int(target["identity"]["channel"] == "noon_ksa"
            and target["identity"]["product_id"] == "SYN-BUNDLE")
    result = preview(values)
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 1
    assert resource(result)["additional_offer_units"] == 0
    current = next(plan for plan in all_drafts(result) if plan["identity"]["channel"] == "amazon_sa"
        and plan["identity"]["product_id"] == "SYN-SINGLE")
    assert current["action"] == "update" and current["desired"]["quantity"] == 0
    pending = next(plan for plan in all_drafts(result) if plan["identity"]["channel"] == "noon_ksa"
        and plan["identity"]["product_id"] == "SYN-BUNDLE")
    assert pending["action"] == "held"
    replay_noon = next(row for row in result["replay"]["actions_after_replay"] if row["channel"] == "noon_ksa")
    assert replay_noon["actions"][1] == "held"
    assert result["replay"]["applied_drafts_before"] == result["replay"]["applied_drafts_after"]
    assert result["replay"]["no_duplicate_drafts"] is True


def test_old_exposure_remains_when_its_channel_fails_after_the_first_product():
    values = exposure_inputs()
    before = deepcopy(values)
    products, contexts, source, observed, publications, policy = values
    result = preview_catalog_case("channel_failure", products, contexts, source, failure_channel="amazon_sa",
        observed_listings=observed, published_observations=publications, distribution_policy=policy)
    failed = next(row for row in result["channels"] if row["channel"] == "amazon_sa")
    assert failed["status"] == "error" and failed["drafts"] == []
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 1
    assert resource(result)["additional_offer_units"] == resource(result)["remaining_units"] == 0
    assert len(all_drafts(result)) == 4 and all(plan["action"] == "held" for plan in all_drafts(result))
    assert result["replay"]["same_identities"] is result["replay"]["no_duplicate_drafts"] is True
    assert values == before
    assert_no_live_effects(result)


def test_overexposure_is_a_visible_negative_difference_not_zero_or_released_capacity():
    values = exposure_inputs(edit_content=True)
    for listing in values[4]["listings"]:
        if listing["identity"]["channel"] == "amazon_sa" and listing["identity"]["product_id"] == "SYN-SINGLE":
            listing["quantity"] = 2
            values[3][native_key(listing["identity"])]["snapshot"]["quantity"] = 2
    result = preview(values)
    assert resource(result)["net_available_after_safety"] == 1
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 2
    assert resource(result)["additional_offer_units"] == 0
    assert resource(result)["remaining_units"] == -1
    assert all(plan["action"] == "held" for plan in all_drafts(result)
        if plan["quantity_exposure"]["existing_quantity"] == 0)
    assert_no_live_effects(result)
