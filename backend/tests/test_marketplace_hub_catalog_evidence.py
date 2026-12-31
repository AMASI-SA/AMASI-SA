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
from test_marketplace_hub_catalog_exposure import assert_no_live_effects, exposure_inputs, resource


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
