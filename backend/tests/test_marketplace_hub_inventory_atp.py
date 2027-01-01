"""Synthetic inventory-to-catalog compatibility; no inventory writer or reader.

The fixed net values below are independent upstream snapshots of the PM's
physical/reserved examples. This file does not implement an ATP ledger or
derive stock by replaying marketplace proposals, Salla orders or ERP events.
"""
from copy import deepcopy
from pathlib import Path
import socket
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.catalog import listing_identity
from marketplace_hub.catalog_batch import native_listing_key, preview_catalog_case
from marketplace_hub.catalog_fixtures import catalog_inputs, shared_catalog_source
from marketplace_hub.contract import CHANNELS


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def unavailable(*args, **kwargs):
        pytest.fail("The synthetic inventory compatibility must not open a network connection")
    monkeypatch.setattr(socket, "create_connection", unavailable)
    monkeypatch.setattr(socket.socket, "connect", unavailable)
    monkeypatch.setattr(socket.socket, "connect_ex", unavailable)


def catalog_snapshot(generation, net, target_channel):
    """Supply a new immutable-in-use source, manifest and one explicit target."""
    products, contexts = catalog_inputs()
    # The existing Amazon single has one unit. Its own increase is 1 -> 2;
    # another channel's increase is 0 -> 1. Both consume exactly one component.
    if target_channel == "amazon_sa":
        products[0]["preview_offer_quantity"] = 2
    source = shared_catalog_source()
    source["generation"] = generation
    source["net_available_after_safety"] = {"SYN-SHARED": net, "SYN-BOX": 3}
    observed, listings, target = {}, [], None
    for channel in CHANNELS:
        for product in products:
            context = contexts[(channel, product["product_id"])]
            binding = listing_identity(channel, product, context)
            exists = channel == "amazon_sa" and product["kind"] == "single"
            quantity = 1 if exists else 0
            row = {"synthetic": True, "observed": True, "exists": exists,
                "identity": deepcopy(binding), "components": deepcopy(product["components"])}
            if exists:
                row.update(snapshot={
                    "sku": context["mapping"]["sku"], "variant_id": product["variant_id"],
                    "options": deepcopy(product["options"]), "category_id": context["category"]["id"],
                    **{name: deepcopy(product[name]) for name in (
                        "brand", "title", "description", "images", "price", "identifier")},
                    "attributes": deepcopy(context["attributes"]), "quantity": quantity,
                    "provider_fields": deepcopy(context["provider_fields"]),
                }, listing_status="approved", provider_ids={"content_id": 123})
            observed[native_listing_key(binding)] = row
            listings.append({"synthetic": True, "observed": True, "identity": deepcopy(binding),
                "components": deepcopy(product["components"]), "quantity": quantity})
            if channel == target_channel and product["kind"] == "single":
                target = {"identity": deepcopy(binding), "quantity": product["preview_offer_quantity"]}
    publications = {"synthetic": True, "complete": True, "generation": generation, "listings": listings}
    policy = {"synthetic": True, "approved": True, "source": "synthetic_listing_distribution_policy",
        "generation": generation, "targets": [target]}
    return products, contexts, source, observed, publications, policy


def run_snapshot(values):
    products, contexts, source, observed, publications, policy = values
    return preview_catalog_case("unchanged", products, contexts, source,
        observed_listings=observed, published_observations=publications, distribution_policy=policy)


def resource(result):
    return next(row for row in result["source"]["resources"] if row["component_sku"] == "SYN-SHARED")


def drafts(result):
    return [draft for channel in result["channels"] for draft in channel["drafts"]]


def assert_snapshot_pure(values, result):
    before = deepcopy(values)
    assert result == run_snapshot(values)
    assert values == before
    assert result["source_unchanged"] is True
    assert result["source"]["allocation_effect"] is False
    assert result["source"]["source"] == "synthetic_shared_net_atp"
    assert result["source"]["generation"] == values[2]["generation"]
    assert result["source"]["already_net"] is result["source"]["safety_stock_applied"] is True
    assert result["replay"]["same_identities"] is result["replay"]["no_duplicate_drafts"] is True
    assert result["replay"]["applied_drafts_before"] == result["replay"]["applied_drafts_after"]
    assert len(drafts(result)) == 6
    assert {plan["identity"]["channel"] for plan in drafts(result)} == set(CHANNELS)
    for plan in drafts(result):
        assert plan["synthetic"] is True
        assert plan["sendable"] is plan["operational_effect"] is plan["authorization_proven"] is False


def assert_no_additional_shared_offer(result):
    shared = resource(result)
    assert shared["net_available_after_safety"] == 1
    assert shared["existing_offer_units"] == shared["total_offer_units"] == 1
    assert shared["additional_offer_units"] == shared["proposed_offer_units"] == shared["remaining_units"] == 0
    for plan in drafts(result):
        current = plan["quantity_exposure"]
        if current["requested_quantity"] > current["existing_quantity"]:
            assert plan["action"] == "held" and current["blockers"]


@pytest.mark.parametrize("target_channel", CHANNELS)
def test_pending_mixed_salla_reservation_and_delivery_keep_one_net_unit_without_a_second_debit(target_channel):
    # Physical 2 / reserved 0 / no safety -> net 2, independently supplied.
    initial = catalog_snapshot("SYN-ATP-INITIAL-2-0", 2, target_channel)
    initial_before = deepcopy(initial)
    initial_result = run_snapshot(initial)
    assert resource(initial_result)["existing_offer_units"] == 1
    assert resource(initial_result)["additional_offer_units"] == 1
    assert resource(initial_result)["total_offer_units"] == 2

    # A mixed Salla order waiting for review reserves one stock component;
    # its other non-stock line is not another component debit at this seam.
    # Physical 2 / reserved 1 / no safety -> independently supplied net 1.
    pending = catalog_snapshot("SYN-ATP-PENDING-2-1", 1, target_channel)
    pending_before = deepcopy(pending)
    pending_result = run_snapshot(pending)
    assert_no_additional_shared_offer(pending_result)

    # Delivery has already changed the authority to physical 1 / reserved 0.
    # Net remains 1; no Salla/ERP subtraction is performed by this comparison.
    delivered = catalog_snapshot("SYN-ATP-DELIVERED-1-0", 1, target_channel)
    delivered_before = deepcopy(delivered)
    delivered_result = run_snapshot(delivered)
    assert_no_additional_shared_offer(delivered_result)
    assert resource(delivered_result) == resource(pending_result)
    assert initial == initial_before and pending == pending_before and delivered == delivered_before
    for values, result in ((initial, initial_result), (pending, pending_result), (delivered, delivered_result)):
        assert_snapshot_pure(values, result)


@pytest.mark.parametrize("target_channel", CHANNELS)
def test_cancellation_before_delivery_restores_exactly_one_targeted_offer_with_stable_replay(target_channel):
    pending = catalog_snapshot("SYN-ATP-ALT-PENDING-2-1", 1, target_channel)
    assert_no_additional_shared_offer(run_snapshot(pending))

    # This is the alternative to delivery, not a later undo of physical use.
    # An independent authority snapshot proves physical 2 / reserved 0 / net 2.
    cancelled = catalog_snapshot("SYN-ATP-CANCELLED-2-0", 2, target_channel)
    before = deepcopy(cancelled)
    result = run_snapshot(cancelled)
    shared = resource(result)
    assert shared["net_available_after_safety"] == 2
    assert shared["existing_offer_units"] == shared["additional_offer_units"] == 1
    assert shared["total_offer_units"] == 2 and shared["remaining_units"] == 0
    increases = [plan for plan in drafts(result)
        if plan["action"] != "held" and plan["quantity_exposure"]["requested_quantity"]
            > plan["quantity_exposure"]["existing_quantity"]]
    assert len(increases) == 1
    assert increases[0]["identity"]["channel"] == target_channel
    assert increases[0]["identity"]["product_id"] == "SYN-SINGLE"
    assert increases[0]["quantity_exposure"]["requested_quantity"] - increases[0]["quantity_exposure"]["existing_quantity"] == 1
    replay = result["replay"]["actions_after_replay"]
    target_replay = next(row for row in replay if row["channel"] == target_channel)
    assert target_replay["actions"][0] == "unchanged"
    assert all(row["actions"][1] == "held" for row in replay)
    assert cancelled == before
    assert_snapshot_pure(cancelled, result)


@pytest.mark.parametrize("target_channel", CHANNELS)
def test_unqualified_inventory_mapping_or_freshness_is_unknown_net_and_cannot_release_an_increase(target_channel):
    # The upstream bridge must withhold a numeric component balance when it
    # cannot prove freshness, option/component binding or stock location. None
    # is the existing supported unknown; no invented metadata is trusted here.
    values = catalog_snapshot("SYN-ATP-UNQUALIFIED", None, target_channel)
    before = deepcopy(values)
    result = run_snapshot(values)
    shared = resource(result)
    assert shared["net_available_after_safety"] is None
    assert shared["existing_offer_units"] == 1 and shared["additional_offer_units"] == 0
    assert shared["remaining_units"] is None
    assert all(plan["action"] == "held" for plan in drafts(result))
    assert values == before
    assert_snapshot_pure(values, result)


@pytest.mark.parametrize("stale_evidence", ["observations", "policy"])
def test_new_inventory_generation_cannot_reuse_an_old_observation_or_distribution_policy(stale_evidence):
    values = catalog_snapshot("SYN-ATP-CURRENT", 2, "noon_ksa")
    values[4 if stale_evidence == "observations" else 5]["generation"] = "SYN-ATP-PREVIOUS"
    result = run_snapshot(values)
    assert resource(result)["additional_offer_units"] == 0
    assert all(plan["action"] == "held" for plan in drafts(result)
        if plan["quantity_exposure"]["requested_quantity"] > 0
        and plan["quantity_exposure"]["existing_quantity"] == 0)
    assert_snapshot_pure(values, result)
