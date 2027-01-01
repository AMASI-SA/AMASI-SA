"""Existing offers consume the shared net source before any proposed increase."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.catalog_exposure import analyze_catalog_exposure
from marketplace_hub.contract import CHANNELS, ContractError
from marketplace_hub.fulfillment import ZERO_EFFECTS


def listing(channel="amazon_sa", *, seller="SYN-SELLER", sku="SYN-SINGLE", product="SYN-PRODUCT", variant=None):
    return {"channel": channel, "seller_id": seller, "product_id": product, "sku": sku,
            "variant_id": variant, "options": [] if variant is None else [{"name": "color", "value": variant}]}


def parts(*skus):
    return [{"component_sku": sku, "units_per_product": 1} for sku in (skus or ("SHARED",))]


def source(**values):
    return {"synthetic": True, "source": "synthetic_shared_net_atp", "generation": "SYN-GENERATION",
            "already_net": True, "safety_stock_applied": True, "platform_inventory": False,
            "net_available_after_safety": values or {"SHARED": 1, "BOX": 10, "INDEPENDENT": 5}}


def observed(identity, quantity, components=None):
    return {"synthetic": True, "observed": True, "identity": deepcopy(identity),
            "components": components or parts(), "quantity": quantity}


def observations(rows, *, complete=True):
    return {"synthetic": True, "complete": complete, "generation": "SYN-GENERATION", "listings": deepcopy(rows)}


def request(identity, quantity=1, components=None, eligible=True):
    return {"identity": deepcopy(identity), "components": components or parts(), "quantity": quantity, "eligible": eligible}


def policy(*targets):
    return {"synthetic": True, "approved": True, "source": "synthetic_listing_distribution_policy",
            "generation": "SYN-GENERATION", "targets": [{"identity": deepcopy(identity), "quantity": quantity} for identity, quantity in targets]}


def resource(result, sku="SHARED"):
    return next(row for row in result["resources"] if row["component_sku"] == sku)


def decisions(result):
    return {(row["identity"]["channel"], row["identity"]["seller_id"], row["identity"]["sku"]): row for row in result["decisions"]}


def test_one_existing_unchanged_unit_is_not_reoffered_by_single_bundle_and_other_channels():
    rows, requests, targets = [], [], []
    for channel in CHANNELS:
        for kind, components in (("SINGLE", parts()), ("BUNDLE", parts("SHARED", "BOX"))):
            identity = listing(channel, sku="SYN-" + kind, product="SYN-" + kind)
            quantity = int(channel == "amazon_sa" and kind == "SINGLE")
            rows.append(observed(identity, quantity, components))
            requests.append(request(identity, 1, components))
            targets.append((identity, 1))
    inputs = (source(), observations(rows), requests, policy(*targets))
    before = deepcopy(inputs)
    first = analyze_catalog_exposure(*inputs)
    repeated = analyze_catalog_exposure(*inputs)
    assert first == repeated and inputs == before
    assert all(row["theoretical_limit"] == 1 for row in first["decisions"])
    assert resource(first)["existing_offer_units"] == resource(first)["total_offer_units"] == 1
    assert resource(first)["additional_offer_units"] == resource(first)["remaining_units"] == 0
    unchanged = decisions(first)[("amazon_sa", "SYN-SELLER", "SYN-SINGLE")]
    assert unchanged["allowed_ceiling"] == 1 and unchanged["blockers"] == []
    assert sum(row["allowed_ceiling"] == 0 for row in first["decisions"]) == 5
    assert first["effects"] == ZERO_EFFECTS and first["authorization_proven"] is False


def test_reduction_does_not_free_capacity_for_a_new_offer_before_confirmation():
    old, new = listing(), listing("noon_ksa")
    result = analyze_catalog_exposure(source(), observations([observed(old, 1), observed(new, 0)]),
        [request(old, 0), request(new, 1)], policy((old, 0), (new, 1)))
    assert resource(result)["existing_offer_units"] == 1
    assert resource(result)["additional_offer_units"] == 0
    assert resource(result)["remaining_units"] == 0
    assert decisions(result)[("noon_ksa", "SYN-SELLER", "SYN-SINGLE")]["allowed_ceiling"] == 0


@pytest.mark.parametrize("quantity", [0, 1])
def test_unchanged_or_known_reduction_needs_no_distribution_policy(quantity):
    identity = listing()
    result = analyze_catalog_exposure(source(), observations([observed(identity, 1)]), [request(identity, quantity)], None)
    assert result["policy_proved"] is False
    assert result["decisions"][0]["blockers"] == [] and result["decisions"][0]["allowed_ceiling"] == 1
    assert resource(result)["total_offer_units"] == 1


def test_missing_native_record_is_unknown_but_explicit_observed_zero_proves_absence():
    identity = listing()
    missing = analyze_catalog_exposure(source(), observations([]), [request(identity)], policy((identity, 1)))
    assert missing["decisions"][0]["existing_quantity"] is None
    assert resource(missing)["existing_offer_units"] is resource(missing)["remaining_units"] is None
    explicit = analyze_catalog_exposure(source(), observations([observed(identity, 0)]), [request(identity)], policy((identity, 1)))
    assert explicit["decisions"][0]["allowed_ceiling"] == 1
    assert resource(explicit)["total_offer_units"] == 1


@pytest.mark.parametrize("missing_target", ["absent", "unknown"])
def test_partial_policy_keeps_an_independent_proved_target(missing_target):
    shared, independent = listing(), listing("trendyol_ksa", sku="SYN-INDEPENDENT")
    inputs = [observed(shared, 0), observed(independent, 0, parts("INDEPENDENT"))]
    targets = [(independent, 1)] + ([(shared, None)] if missing_target == "unknown" else [])
    result = analyze_catalog_exposure(source(), observations(inputs),
        [request(shared), request(independent, components=parts("INDEPENDENT"))], policy(*targets))
    assert result["policy_proved"] is True
    assert resource(result)["additional_offer_units"] == 0
    assert resource(result, "INDEPENDENT")["additional_offer_units"] == 1
    assert decisions(result)[("trendyol_ksa", "SYN-SELLER", "SYN-INDEPENDENT")]["blockers"] == []


def test_unknown_shared_quantity_does_not_block_independent_components():
    shared, independent = listing(), listing("noon_ksa", sku="SYN-INDEPENDENT")
    result = analyze_catalog_exposure(source(), observations([observed(shared, None), observed(independent, 0, parts("INDEPENDENT"))]),
        [request(shared), request(independent, components=parts("INDEPENDENT"))], policy((shared, 1), (independent, 1)))
    assert resource(result)["existing_offer_units"] is resource(result)["total_offer_units"] is None
    assert resource(result)["known_existing_subtotal"] == 0
    assert resource(result, "INDEPENDENT")["total_offer_units"] == 1


def test_identical_native_records_and_option_order_are_counted_once():
    identity = listing(variant="red")
    identity["options"].append({"name": "size", "value": "large"})
    first = observed(identity, 1)
    second = deepcopy(first)
    second["identity"]["options"].reverse()
    result = analyze_catalog_exposure(source(), observations([first, second]), [request(identity)], None)
    assert resource(result)["existing_offer_units"] == 1
    assert result["decisions"][0]["blockers"] == []


@pytest.mark.parametrize("change", ["quantity", "binding", "components", "unknown"])
def test_conflicting_native_sku_is_one_unknown_exposure_not_two_listings(change):
    identity = listing()
    first, second = observed(identity, 1), observed(identity, 1)
    if change == "quantity":
        second["quantity"] = 2
    elif change == "binding":
        second["identity"]["product_id"] = "SYN-OTHER-PRODUCT"
    elif change == "components":
        second["components"] = parts("SHARED", "BOX")
    else:
        second["quantity"] = None
    result = analyze_catalog_exposure(source(), observations([first, second]), [request(identity)], policy((identity, 1)))
    assert result["decisions"][0]["existing_quantity"] is None
    assert resource(result)["existing_offer_units"] is resource(result)["total_offer_units"] is None
    assert resource(result)["additional_offer_units"] == 0


def test_same_sku_in_another_seller_or_channel_remains_an_independent_existing_offer():
    identities = [listing(), listing(seller="SYN-OTHER-SELLER"), listing("noon_ksa")]
    result = analyze_catalog_exposure(source(SHARED=5), observations([observed(identity, 1) for identity in identities]),
        [request(identity) for identity in identities], None)
    assert len(result["decisions"]) == 3 and resource(result)["existing_offer_units"] == 3


def test_overcommitted_increases_do_not_choose_a_winner_by_iteration_order():
    first, second, independent = listing(), listing("noon_ksa"), listing("trendyol_ksa", sku="SYN-INDEPENDENT")
    rows = [observed(first, 0), observed(second, 0), observed(independent, 0, parts("INDEPENDENT"))]
    requests = [request(first), request(second), request(independent, components=parts("INDEPENDENT"))]
    targets = policy((first, 1), (second, 1), (independent, 1))
    result = analyze_catalog_exposure(source(), observations(rows), requests, targets)
    reversed_result = analyze_catalog_exposure(source(), observations(list(reversed(rows))), list(reversed(requests)), targets)
    assert decisions(result) == decisions(reversed_result)
    assert resource(result)["additional_offer_units"] == 0
    assert resource(result, "INDEPENDENT")["additional_offer_units"] == 1


@pytest.mark.parametrize("complete", [False, True])
def test_bulk_completeness_blocks_increases_but_not_known_unchanged(complete):
    old, new = listing(), listing("noon_ksa", sku="SYN-INDEPENDENT")
    result = analyze_catalog_exposure(source(), observations([observed(old, 1), observed(new, 0, parts("INDEPENDENT"))], complete=complete),
        [request(old), request(new, components=parts("INDEPENDENT"))], policy((new, 1)))
    assert decisions(result)[("amazon_sa", "SYN-SELLER", "SYN-SINGLE")]["blockers"] == []
    assert resource(result, "INDEPENDENT")["additional_offer_units"] == int(complete)


def test_ineligible_request_does_not_consume_an_independent_proved_increase():
    first, second = listing(), listing("noon_ksa")
    result = analyze_catalog_exposure(source(), observations([observed(first, 0), observed(second, 0)]),
        [request(first, eligible=False), request(second)], policy((first, 1), (second, 1)))
    assert resource(result)["additional_offer_units"] == 1
    assert decisions(result)[("noon_ksa", "SYN-SELLER", "SYN-SINGLE")]["allowed_ceiling"] == 1


def test_already_net_after_safety_is_used_once_and_unknown_source_is_not_zero():
    identity = listing()
    known = analyze_catalog_exposure(source(SHARED=5), observations([observed(identity, 1)]), [request(identity, 2)], policy((identity, 2)))
    assert known["decisions"][0]["theoretical_limit"] == 5
    assert resource(known)["additional_offer_units"] == 1 and resource(known)["remaining_units"] == 3
    unknown = analyze_catalog_exposure(source(SHARED=None), observations([observed(identity, 0)]), [request(identity)], policy((identity, 1)))
    assert unknown["decisions"][0]["theoretical_limit"] is None
    assert resource(unknown)["remaining_units"] is None and resource(unknown)["additional_offer_units"] == 0


@pytest.mark.parametrize("field", ["platform_inventory", "safety_stock_applied"])
def test_platform_or_unqualified_safety_source_is_rejected(field):
    value = source()
    value[field] = not value[field]
    with pytest.raises(ContractError):
        analyze_catalog_exposure(value, observations([]), [], None)


def test_generation_mismatch_does_not_prove_old_quantity_or_distribution():
    identity = listing()
    old = observations([observed(identity, 0)])
    old["generation"] = "SYN-OLD-GENERATION"
    target = policy((identity, 1))
    target["generation"] = "SYN-OTHER-GENERATION"
    result = analyze_catalog_exposure(source(), old, [request(identity)], target)
    assert result["policy_proved"] is result["observations_complete"] is False
    assert result["decisions"][0]["existing_quantity"] is None
    assert resource(result)["remaining_units"] is None


def test_unrequested_existing_listing_still_consumes_the_shared_source():
    old, new = listing(), listing("trendyol_ksa")
    result = analyze_catalog_exposure(source(), observations([observed(old, 1), observed(new, 0)]),
        [request(new)], policy((new, 1)))
    assert resource(result)["existing_offer_units"] == 1 and resource(result)["additional_offer_units"] == 0
    assert result["decisions"][0]["allowed_ceiling"] == 0


def test_unknown_exposure_preserves_a_known_existing_subtotal_and_unchanged_request():
    old, unknown, new = listing(), listing("noon_ksa"), listing("trendyol_ksa")
    result = analyze_catalog_exposure(source(SHARED=5),
        observations([observed(old, 1), observed(unknown, None), observed(new, 0)]),
        [request(old), request(new)], policy((new, 1)))
    assert resource(result)["existing_offer_units"] is resource(result)["total_offer_units"] is None
    assert resource(result)["known_existing_subtotal"] == 1
    assert decisions(result)[("amazon_sa", "SYN-SELLER", "SYN-SINGLE")]["blockers"] == []
    assert resource(result)["additional_offer_units"] == 0


def test_duplicate_requests_and_targets_do_not_duplicate_a_positive_delta():
    identity = listing()
    targets = policy((identity, 1), (identity, 1))
    result = analyze_catalog_exposure(source(), observations([observed(identity, 0)]),
        [request(identity), request(identity)], targets)
    assert len(result["decisions"]) == 1 and resource(result)["additional_offer_units"] == 1


def test_conflicting_target_blocks_only_its_component_and_keeps_an_independent_target():
    first, independent = listing(), listing("noon_ksa", sku="SYN-INDEPENDENT")
    result = analyze_catalog_exposure(source(), observations([observed(first, 0), observed(independent, 0, parts("INDEPENDENT"))]),
        [request(first), request(independent, components=parts("INDEPENDENT"))],
        policy((first, 1), (first, 0), (independent, 1)))
    assert result["policy_proved"] is True
    assert "catalog_distribution_target_conflict" in decisions(result)[("amazon_sa", "SYN-SELLER", "SYN-SINGLE")]["blockers"]
    assert resource(result, "INDEPENDENT")["additional_offer_units"] == 1


def test_explicit_distribution_can_approve_one_increase_without_inferring_a_quota_for_the_other():
    first, second = listing(), listing("noon_ksa")
    result = analyze_catalog_exposure(source(), observations([observed(first, 0), observed(second, 0)]),
        [request(first), request(second)], policy((first, 1), (second, 0)))
    assert decisions(result)[("amazon_sa", "SYN-SELLER", "SYN-SINGLE")]["allowed_ceiling"] == 1
    assert decisions(result)[("noon_ksa", "SYN-SELLER", "SYN-SINGLE")]["allowed_ceiling"] == 0
    assert resource(result)["additional_offer_units"] == 1


def test_component_units_are_multiplied_before_global_capacity_comparison():
    identity = listing()
    components = [{"component_sku": "SHARED", "units_per_product": 2}]
    result = analyze_catalog_exposure(source(SHARED=5), observations([observed(identity, 1, components)]),
        [request(identity, 2, components)], policy((identity, 2)))
    assert result["decisions"][0]["theoretical_limit"] == 2
    assert resource(result)["existing_offer_units"] == resource(result)["additional_offer_units"] == 2
    assert resource(result)["total_offer_units"] == 4 and resource(result)["remaining_units"] == 1


def test_existing_overexposure_is_reported_without_crediting_a_requested_reduction():
    identity = listing()
    result = analyze_catalog_exposure(source(SHARED=1), observations([observed(identity, 2)]), [request(identity, 1)], None)
    assert result["decisions"][0]["blockers"] == []
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 2
    assert resource(result)["additional_offer_units"] == 0 and resource(result)["remaining_units"] == -1


@pytest.mark.parametrize("quantity", [None, True, -1])
def test_unknown_or_invalid_requested_quantity_never_becomes_a_zero_delta_approval(quantity):
    identity = listing()
    result = analyze_catalog_exposure(source(), observations([observed(identity, 0)]),
        [request(identity, quantity)], policy((identity, 1)))
    assert result["decisions"][0]["requested_quantity"] is result["decisions"][0]["allowed_ceiling"] is None
    assert "catalog_requested_quantity_unproven" in result["decisions"][0]["blockers"]
    assert resource(result)["additional_offer_units"] == 0


@pytest.mark.parametrize("field", ["requests", "observations"])
def test_bulk_record_limits_are_explicit(field):
    identity = listing()
    with pytest.raises(ContractError):
        analyze_catalog_exposure(source(), observations([observed(identity, 0)] * (201 if field == "observations" else 1)),
            [request(identity)] * (201 if field == "requests" else 1), policy((identity, 1)))


def test_unchanged_native_quantity_cannot_switch_bom_to_an_unaccounted_component():
    identity = listing()
    result = analyze_catalog_exposure(source(SHARED=1, INDEPENDENT=1), observations([observed(identity, 1)]),
        [request(identity, 1, components=parts("INDEPENDENT"))], None)
    decision = result["decisions"][0]
    assert decision["existing_quantity"] == decision["requested_quantity"] == 1
    assert decision["allowed_ceiling"] is None
    assert decision["blockers"] == ["catalog_existing_binding_conflict"]
    assert resource(result)["existing_offer_units"] == resource(result)["total_offer_units"] == 1
    assert resource(result)["remaining_units"] == resource(result)["additional_offer_units"] == 0
    assert resource(result, "INDEPENDENT")["additional_offer_units"] == resource(result, "INDEPENDENT")["total_offer_units"] == 0
    assert resource(result, "INDEPENDENT")["remaining_units"] == 1
