"""One shared catalog source, deterministic comparison and no real allocation."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.catalog import plan_listing
from marketplace_hub.catalog_batch import build_catalog_demo, preview_catalog_case
from marketplace_hub.catalog_fixtures import (catalog_inputs, catalog_distribution_policy,
                                             catalog_listing_evidence, shared_catalog_source)
from marketplace_hub.contract import CHANNELS, ContractError


def resource(case, sku="SYN-SHARED"):
    return next(row for row in case["source"]["resources"] if row["component_sku"] == sku)


def drafts(case):
    return [draft for channel in case["channels"] for draft in channel["drafts"]]


def demo_case(case_id, products, contexts, source, **kwargs):
    # The fixed demo declares its six targets explicitly. The public planner
    # defaults to no policy, which cannot authorize a positive increase.
    observed, published = catalog_listing_evidence(case_id, products, contexts, source)
    return preview_catalog_case(case_id, products, contexts, source,
        observed_listings=observed, published_observations=published,
        distribution_policy=catalog_distribution_policy(products, contexts, source), **kwargs)


def test_all_catalog_cases_and_replays_read_the_same_already_net_source_once():
    source = shared_catalog_source()
    before, calls = deepcopy(source), []
    def read_once():
        calls.append("read")
        return source
    result = build_catalog_demo(source_reader=read_once)
    assert calls == ["read"] and source == before
    assert [case["id"] for case in result["cases"]] == ["create", "update", "unchanged", "held", "channel_failure"]
    assert result["operational_effect"] is result["authorization_proven"] is False
    assert all(type(value) is int and value == 0 for value in result["effects"].values())
    for case in result["cases"]:
        assert case["source"]["read_count"] == 1 and case["source"]["allocation_effect"] is False
        assert case["source_unchanged"] is True and case["replay"]["same_identities"] is True
        assert case["replay"]["no_duplicate_drafts"] is True
        assert {row["channel"] for row in case["channels"]} == set(CHANNELS)


@pytest.mark.parametrize("mode", ["create", "update", "unchanged"])
def test_each_channel_has_two_exact_drafts_with_meaningful_diffs_and_a_stable_replay(mode):
    products, contexts = catalog_inputs()
    case = demo_case(mode, products, contexts, shared_catalog_source())
    assert [row["status"] for row in case["channels"]] == ["ok"] * 3
    assert len(drafts(case)) == 6 and {row["action"] for row in drafts(case)} == {mode}
    assert case["replay"]["applied_drafts_before"] == case["replay"]["applied_drafts_after"] == 6
    assert all(row["actions"] == ["unchanged", "unchanged"] for row in case["replay"]["actions_after_replay"])
    for plan in drafts(case):
        assert plan["sendable"] is plan["operational_effect"] is plan["authorization_proven"] is False
        assert plan["contract"]["country"] == "SA" and plan["contract"]["authorization_status"] == "unproven"
        assert plan["desired"]["quantity"] == 1
        if mode == "update":
            delta = {row["field"]: row for row in plan["diff"]}
            assert delta["price"]["before"] == {"amount": "90.00", "currency": "SAR"}
            assert delta["price"]["after"] == {"amount": "100.00", "currency": "SAR"}
        elif mode == "unchanged":
            assert plan["diff"] == []
        else:
            assert plan["existing"] is None and plan["diff"]
    if mode in ("update", "unchanged"):
        assert resource(case)["existing_offer_units"] == resource(case)["total_offer_units"] == 9
        assert resource(case)["additional_offer_units"] == resource(case)["remaining_units"] == 0


def test_standalone_and_bundle_share_nine_net_component_units_without_subtracting_safety_twice():
    products, contexts = catalog_inputs()
    source = shared_catalog_source()
    case = demo_case("create", products, contexts, source)
    # Three standalone units plus three kits of two = nine, from one net source.
    assert {name: resource(case)[name] for name in ("net_available_after_safety", "existing_offer_units",
        "additional_offer_units", "total_offer_units", "remaining_units")} == {
        "net_available_after_safety": 9, "existing_offer_units": 0,
        "additional_offer_units": 9, "total_offer_units": 9, "remaining_units": 0}
    assert resource(case, "SYN-BOX")["proposed_offer_units"] == 3
    assert resource(case, "SYN-BOX")["remaining_units"] == 0
    assert source == shared_catalog_source()


def test_last_shared_unit_cannot_be_promised_to_both_single_and_bundle_or_other_channels():
    products, contexts = catalog_inputs()
    source = shared_catalog_source()
    source["net_available_after_safety"]["SYN-SHARED"] = 1
    case = demo_case("create", products, contexts, source)
    # All three standalone targets compete for one unit. A loop-order winner
    # would invent a commercial quota. Hold every affected increase instead.
    assert all(row["action"] == "held" for row in drafts(case))
    assert resource(case)["additional_offer_units"] == 0 and resource(case)["remaining_units"] == 1
    assert all("catalog_exposure_capacity_exceeded" in row["quantity_exposure"]["blockers"]
               for row in drafts(case) if row["identity"]["product_id"] == "SYN-SINGLE")


def test_unknown_shared_quantity_stays_unknown_and_acquires_no_proposed_offer_units():
    products, contexts = catalog_inputs()
    source = shared_catalog_source()
    source["net_available_after_safety"]["SYN-SHARED"] = None
    case = demo_case("create", products, contexts, source)
    assert all(row["action"] == "held" for row in drafts(case))
    assert resource(case)["net_available_after_safety"] is resource(case)["remaining_units"] is None
    assert resource(case)["proposed_offer_units"] == 0


@pytest.mark.parametrize("channel", CHANNELS)
def test_failure_after_first_product_rolls_back_only_that_channel_and_preserves_the_other_two(channel):
    products, contexts = catalog_inputs()
    case = demo_case("channel_failure", products, contexts, shared_catalog_source(), failure_channel=channel)
    failed = next(row for row in case["channels"] if row["channel"] == channel)
    assert failed == {"channel": channel, "status": "error", "error_code": "catalog_channel_preview_unavailable",
                      "blockers": ["catalog_channel_preview_unavailable"], "drafts": []}
    assert all(len(row["drafts"]) == 2 and {draft["action"] for draft in row["drafts"]} == {"create"}
               for row in case["channels"] if row["channel"] != channel)
    assert resource(case)["proposed_offer_units"] == 6 and resource(case)["remaining_units"] == 3
    assert case["replay"]["applied_drafts_before"] == case["replay"]["applied_drafts_after"] == 4


def test_missing_identifier_holds_each_draft_without_spending_or_guessing_an_exemption():
    products, contexts = catalog_inputs()
    case = demo_case("held", products, contexts, shared_catalog_source())
    assert all(row["action"] == "held" and row["intended_action"] == "create" for row in drafts(case))
    assert all("catalog_identifier_unproven" in row["blockers"] for row in drafts(case))
    assert resource(case)["proposed_offer_units"] == 0 and resource(case)["remaining_units"] == 9


@pytest.mark.parametrize("change", [
    {"already_net": False}, {"safety_stock_applied": False}, {"platform_inventory": True},
    {"source": "salla_plus_erp"}, {"salla_balance": 100}, {"erp_balance": 100},
    {"net_available_after_safety": {"SYN-SHARED": True}},
])
def test_a_source_cannot_add_erp_salla_platform_or_unproved_safety_quantities(change):
    products, contexts = catalog_inputs()
    source = {**shared_catalog_source(), **change}
    with pytest.raises(ContractError, match="catalog_shared_source_unproven"):
        demo_case("create", products, contexts, source)


def test_a_planner_with_foreign_identity_or_nonzero_operation_is_confined_to_its_channel():
    products, contexts = catalog_inputs()
    def invalid(channel, *args):
        plan = plan_listing(channel, *args)
        if channel == "noon_ksa":
            plan["sendable"] = True
        return plan
    case = demo_case("create", products, contexts, shared_catalog_source(), planner=invalid)
    assert next(row for row in case["channels"] if row["channel"] == "noon_ksa")["status"] == "error"
    assert resource(case)["proposed_offer_units"] == 6


@pytest.mark.parametrize("channel", CHANNELS)
def test_native_sku_collision_does_not_create_two_listings_for_different_internal_products(channel):
    products, contexts = catalog_inputs()
    contexts[(channel, "SYN-BUNDLE")]["mapping"]["sku"] = contexts[(channel, "SYN-SINGLE")]["mapping"]["sku"]
    case = demo_case("create", products, contexts, shared_catalog_source())
    collided = next(row for row in case["channels"] if row["channel"] == channel)
    assert collided["status"] == "error" and collided["drafts"] == []
    assert collided["error_code"] == "catalog_native_listing_collision"
    assert all(len(row["drafts"]) == 2 for row in case["channels"] if row["channel"] != channel)
    assert resource(case)["proposed_offer_units"] == 6
    assert case["replay"]["applied_drafts_before"] == case["replay"]["applied_drafts_after"] == 4


@pytest.mark.parametrize("channel", CHANNELS)
def test_ordinary_planner_failure_after_one_product_does_not_hide_independent_channels(channel):
    products, contexts = catalog_inputs()
    def failing(current_channel, product, *args):
        if current_channel == channel and product["kind"] == "bundle":
            raise RuntimeError("synthetic-private-diagnostic-must-not-be-returned")
        return plan_listing(current_channel, product, *args)
    case = demo_case("create", products, contexts, shared_catalog_source(), planner=failing)
    failed = next(row for row in case["channels"] if row["channel"] == channel)
    assert failed["status"] == "error" and failed["drafts"] == []
    assert failed["error_code"] == "catalog_channel_preview_unavailable"
    assert all(len(row["drafts"]) == 2 for row in case["channels"] if row["channel"] != channel)
    assert "synthetic-private-diagnostic" not in str(case)
    assert resource(case)["proposed_offer_units"] == 6


def test_distinct_sellable_pack_configurations_have_distinct_synthetic_identifier_assignments():
    products, contexts = catalog_inputs()
    assert len({product["identifier"]["value"] for product in products}) == 2
    for channel in CHANNELS:
        for product in products:
            proof = contexts[(channel, product["product_id"])]["identifier_evidence"]
            assert proof["value"] == product["identifier"]["value"]
            assert proof["evidence_id"] == product["identifier"]["evidence_id"]
