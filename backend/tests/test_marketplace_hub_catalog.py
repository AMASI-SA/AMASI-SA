"""Canonical synthetic listing drafts; public references are not seller grants."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.catalog import listing_identity, plan_listing
from marketplace_hub.catalog_contracts import VERSIONS, catalog_contract

CHANNELS = ("amazon_sa", "noon_ksa", "trendyol_ksa")


def inputs(channel="amazon_sa"):
    product = {"synthetic": True, "product_id": "SYN-SINGLE", "kind": "single", "sku": "SYN-INTERNAL-RED",
        "variant_id": "SYN-RED", "options": [{"name": "color", "value": "red"}], "brand": "SYN-BRAND",
        "title": "Synthetic red item", "description": "Synthetic description",
        "images": ["https://synthetic.invalid/catalog/red.jpg"], "price": {"amount": "100.00", "currency": "SAR"},
        "identifier": {"type": "gtin", "value": "1234567890128", "evidence_id": "SYN-GTIN"},
        "components": [{"component_sku": "SYN-SHARED", "units_per_product": 1}]}
    seller = "synthetic-seller-" + channel
    provider = {"amazon_sa": {"product_type":"SYN-PRODUCT-TYPE", "marketplace_id":"A17E79C6D8DWNP"},
        "noon_ksa": {"country_code":"sa", "content_offer_separate":True},
        "trendyol_ksa": {"storefront":"SA", "product_main_id":"SYN-MODEL", "brand_id":123, "vat_rate":15, "list_price":"100.00"}}[channel]
    context = {"synthetic":True, "approved":True, "source":"synthetic_channel_context", "country":"SA",
        "contract_version":VERSIONS[channel],
        "scope":{"channel":channel, "seller_id":seller, "product_id":product["product_id"], "source_sku":product["sku"],
                 "variant_id":product["variant_id"], "options":deepcopy(product["options"])},
        "mapping":{"sku":"SYN-" + channel + "-RED"},
        "category":{"id":"SYN-CATEGORY-" + channel, "schema":{"synthetic":True, "complete":True,
            "version":"SYN-SCHEMA-1", "required_attributes":["material"], "immutable_attributes":[]}},
        "attributes":{"material":"synthetic"}, "overrides":{},
        "identifier_evidence":{"synthetic":True, "status":"verified_synthetic", "evidence_id":"SYN-GTIN",
            "type":"gtin", "value":"1234567890128", "country":"SA", "channel":channel, "seller_id":seller,
            "product_id":product["product_id"], "variant_id":product["variant_id"], "brand":"SYN-BRAND",
            "category_id":"SYN-CATEGORY-" + channel}, "provider_fields":provider}
    identity = {"channel":channel, "seller_id":seller, "product_id":product["product_id"],
        "sku":context["mapping"]["sku"], "variant_id":product["variant_id"], "options":deepcopy(product["options"])}
    existing = {"synthetic":True, "observed":True, "exists":False, "identity":identity}
    availability = {"synthetic":True, "source":"synthetic_shared_net_atp", "generation":"SYN-GENERATION",
        "already_net":True, "safety_stock_applied":True, "product_id":product["product_id"],
        "variant_id":product["variant_id"], "available_to_promise":3, "offer_quantity":1,
        "components":[{"component_sku":"SYN-SHARED", "units_per_product":1, "net_available_after_safety":3}]}
    return [channel, product, context, existing, availability]


def desired(values):
    channel, product, context, _, _ = values
    return {"sku":context["mapping"]["sku"], "variant_id":"SYN-RED", "options":[{"name":"color", "value":"red"}],
        "category_id":"SYN-CATEGORY-" + channel, "brand":"SYN-BRAND", "title":"Synthetic red item",
        "description":"Synthetic description", "images":["https://synthetic.invalid/catalog/red.jpg"],
        "price":{"amount":"100.00", "currency":"SAR"},
        "identifier":{"type":"gtin", "value":"1234567890128", "evidence_id":"SYN-GTIN"},
        "attributes":{"material":"synthetic"}, "quantity":1, "provider_fields":deepcopy(context["provider_fields"])}


def observe(values, snapshot):
    values[3].update(exists=True, snapshot=snapshot, listing_status="approved", provider_ids={"content_id":123})


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("action", ["create", "update", "unchanged"])
def test_create_update_and_unchanged_are_explicit_canonical_drafts_and_never_sendable(channel, action):
    values = inputs(channel)
    if action != "create":
        snapshot = desired(values)
        if action == "update":
            snapshot["price"]["amount"] = "90.00"
        observe(values, snapshot)
    before = deepcopy(values)
    result = plan_listing(*values)
    assert result["action"] == result["intended_action"] == action
    assert result["status"] == "proved_synthetic" and result["desired"] == desired(values)
    assert result["identity"] == listing_identity(channel, values[1], values[2]) == values[3]["identity"]
    assert result["sendable"] is result["operational_effect"] is result["authorization_proven"] is False
    assert result["contract"]["schema_status"] == result["contract"]["authorization_status"] == "unproven"
    assert values == before
    if action == "update":
        assert result["diff"] == [{"field":"price", "before":{"amount":"90.00", "currency":"SAR"}, "after":{"amount":"100.00", "currency":"SAR"}}]
    elif action == "unchanged":
        assert result["diff"] == []


@pytest.mark.parametrize("channel", CHANNELS)
def test_unknown_existing_listing_is_not_proof_of_absence_or_permission_to_create(channel):
    values = inputs(channel); values[3] = None
    result = plan_listing(*values)
    assert result["action"] == "held" and result["intended_action"] == "held"
    assert "catalog_existing_listing_unproven" in result["blockers"]


@pytest.mark.parametrize("field,value", [("channel","noon_ksa"), ("seller_id",None), ("product_id","SYN-OTHER"),
    ("source_sku","SYN-OTHER-SKU"), ("variant_id","SYN-BLUE"), ("options",None)])
def test_sku_variant_mapping_never_falls_back_to_another_product_or_unknown_option(field, value):
    values = inputs(); values[2]["scope"][field] = value
    result = plan_listing(*values)
    assert result["action"] == "held" and "catalog_sku_variant_scope_unproven" in result["blockers"]


def test_explicit_no_variant_and_empty_options_are_known_but_missing_options_are_not():
    values = inputs()
    for record in (values[1], values[2]["scope"], values[2]["identifier_evidence"], values[3]["identity"], values[4]):
        record["variant_id"] = None
    for record in (values[1], values[2]["scope"], values[3]["identity"]):
        record["options"] = []
    assert plan_listing(*values)["action"] == "create"
    values[1].pop("options")
    assert plan_listing(*values)["action"] == "held"


@pytest.mark.parametrize("images", [None, [], ["http://synthetic.invalid/red.jpg"], [{"url":"https://synthetic.invalid/red.jpg"}],
    ["https://synthetic.invalid/red.jpg?token=synthetic-private-query"]])
def test_images_are_explicit_https_draft_references_with_no_fetch_or_unknown_to_empty_conversion(images):
    values = inputs(); values[1]["images"] = images
    result = plan_listing(*values)
    assert result["action"] == "held" and "catalog_images_unproven" in result["blockers"]
    if images is None:
        assert next(row for row in result["requirements"] if row["field"] == "images")["status"] == "unknown"


@pytest.mark.parametrize("price", [None, {"amount":100.0,"currency":"SAR"}, {"amount":"NaN","currency":"SAR"},
    {"amount":"0.00","currency":"SAR"}, {"amount":"100.00","currency":"TRY"}])
def test_missing_invalid_or_foreign_price_is_held_without_currency_relabelling(price):
    values = inputs(); values[1]["price"] = price
    result = plan_listing(*values)
    assert result["action"] == "held" and "catalog_price_unproven" in result["blockers"]


@pytest.mark.parametrize("change", ["missing_schema", "incomplete_schema", "unknown_required", "missing_attribute"])
def test_unknown_category_requirements_cannot_be_assumed_to_be_an_empty_schema(change):
    values = inputs()
    if change == "missing_schema":
        values[2]["category"].pop("schema")
    elif change == "incomplete_schema":
        values[2]["category"]["schema"]["complete"] = False
    elif change == "unknown_required":
        values[2]["category"]["schema"]["required_attributes"] = None
    else:
        values[2]["attributes"] = {}
    assert "catalog_category_schema_unproven" in plan_listing(*values)["blockers"]


@pytest.mark.parametrize("field,value", [("status","approved"), ("country","TR"), ("seller_id","synthetic-other"),
    ("product_id","SYN-OTHER"), ("variant_id","SYN-BLUE"), ("category_id","SYN-OTHER-CATEGORY"), ("brand","SYN-OTHER-BRAND")])
def test_valid_gtin_checksum_does_not_prove_assignment_for_another_scope(field, value):
    values = inputs(); values[2]["identifier_evidence"][field] = value
    assert "catalog_identifier_unproven" in plan_listing(*values)["blockers"]


@pytest.mark.parametrize("channel", CHANNELS)
def test_a_bad_gtin_check_digit_is_not_accepted_even_with_a_synthetic_evidence_reference(channel):
    values = inputs(channel)
    values[1]["identifier"]["value"] = values[2]["identifier_evidence"]["value"] = "1234567890129"
    assert "catalog_identifier_unproven" in plan_listing(*values)["blockers"]


@pytest.mark.parametrize("channel", CHANNELS)
def test_scoped_synthetic_exemption_does_not_invent_a_noon_or_trendyol_exemption_contract(channel):
    values = inputs(channel)
    values[1]["identifier"] = {"type":"exemption", "value":None, "evidence_id":"SYN-EXEMPTION"}
    values[2]["identifier_evidence"].update(type="exemption", value=None, evidence_id="SYN-EXEMPTION")
    result = plan_listing(*values)
    assert result["action"] == ("create" if channel == "amazon_sa" else "held")
    assert result["contract"]["authorization_status"] == "unproven" and result["authorization_proven"] is False


def test_native_trendyol_barcode_can_be_a_barcode_without_being_mislabelled_as_a_gtin():
    values = inputs("trendyol_ksa")
    values[1]["identifier"].update(type="barcode", value="SYN-RED-1")
    values[2]["identifier_evidence"].update(type="barcode", value="SYN-RED-1")
    result = plan_listing(*values)
    assert result["action"] == "create" and result["desired"]["identifier"]["type"] == "barcode"


@pytest.mark.parametrize("channel", CHANNELS)
def test_country_version_and_provider_specific_fields_are_not_inherited_from_another_market(channel):
    values = inputs(channel)
    if channel == "amazon_sa":
        values[2]["provider_fields"]["marketplace_id"] = "ATVPDKIKX0DER"
    elif channel == "noon_ksa":
        values[2]["provider_fields"]["country_code"] = "ae"
    else:
        values[2]["provider_fields"].update(storefront="TR", vat_rate=20)
    assert "catalog_country_provider_fields_unproven" in plan_listing(*values)["blockers"]
    values[2]["contract_version"] = "retired-or-unproven-v1"
    assert "catalog_sku_variant_scope_unproven" in plan_listing(*values)["blockers"]


@pytest.mark.parametrize("change", ["missing", "double_safety", "other_product", "other_variant", "salla_balance",
    "unknown_ceiling", "unknown_offer", "above_ceiling", "boolean_offer", "unknown_component", "platform", "wrong_units"])
def test_only_bound_already_net_shared_atp_with_explicit_offer_quantity_is_consumed(change):
    values = inputs(); available = values[4]
    if change == "missing": values[4] = None
    elif change == "double_safety": available["safety_stock_applied"] = False
    elif change == "other_product": available["product_id"] = "SYN-OTHER"
    elif change == "other_variant": available["variant_id"] = "SYN-BLUE"
    elif change == "salla_balance": available["source"] = "salla_plus_erp_balances"
    elif change == "unknown_ceiling": available["available_to_promise"] = None
    elif change == "unknown_offer": available["offer_quantity"] = None
    elif change == "above_ceiling": available["offer_quantity"] = 4
    elif change == "boolean_offer": available["offer_quantity"] = True
    elif change == "unknown_component": available["components"][0]["net_available_after_safety"] = None
    elif change == "platform": available["platform_inventory"] = True
    else: available["components"][0]["units_per_product"] = 2
    result = plan_listing(*values)
    assert result["action"] == "held" and result["desired"]["quantity"] is None
    assert "catalog_net_atp_unproven" in result["blockers"]


def test_zero_offer_is_known_and_single_and_bundle_reuse_the_same_shared_component_projection():
    single = inputs(); single[4]["offer_quantity"] = 0
    assert plan_listing(*single)["desired"]["quantity"] == 0
    kit = inputs(); kit[1]["kind"] = "bundle"
    kit[1]["components"].append({"component_sku":"SYN-ACCESSORY", "units_per_product":2})
    kit[4]["components"].append({"component_sku":"SYN-ACCESSORY", "units_per_product":2, "net_available_after_safety":8})
    before = deepcopy(kit[4])
    assert plan_listing(*kit)["desired"]["quantity"] == 1
    assert kit[4] == before  # no allocation, safety subtraction or stock mutation


def test_offer_cannot_contradict_its_bound_component_projection_even_if_reported_ceiling_is_larger():
    values = inputs()
    values[4].update(available_to_promise=5, offer_quantity=2)
    values[4]["components"][0]["net_available_after_safety"] = 1
    assert plan_listing(*values)["action"] == "held"


@pytest.mark.parametrize("bound,offered,net,units", [(2,1,1,1), (1,0,1,2), (1,1,0,1)])
def test_reported_atp_ceiling_itself_must_fit_every_already_net_component(bound, offered, net, units):
    values = inputs()
    values[1]["components"][0]["units_per_product"] = units
    values[4].update(available_to_promise=bound, offer_quantity=offered)
    values[4]["components"][0].update(units_per_product=units, net_available_after_safety=net)
    result = plan_listing(*values)
    assert result["action"] == "held" and result["desired"]["quantity"] is None


def test_missing_existing_fields_and_identity_changes_do_not_turn_into_a_new_listing():
    values = inputs(); snapshot = desired(values); snapshot.pop("images")
    observe(values, snapshot)
    assert plan_listing(*values)["action"] == "held"
    assert plan_listing(*values)["intended_action"] == "update"
    values[3]["identity"]["sku"] = "SYN-OTHER-SKU"
    assert plan_listing(*values)["intended_action"] == "held"


def test_proof_reference_refresh_without_a_listing_field_change_is_unchanged():
    values = inputs(); observe(values, desired(values))
    values[1]["identifier"]["evidence_id"] = values[2]["identifier_evidence"]["evidence_id"] = "SYN-NEW-PROOF"
    assert plan_listing(*values)["action"] == "unchanged"


@pytest.mark.parametrize("change", ["category", "brand_id", "slicer"])
def test_trendyol_approved_immutable_content_is_held_instead_of_generic_update(change):
    values = inputs("trendyol_ksa"); observe(values, desired(values))
    if change == "category":
        values[2]["category"]["id"] = values[2]["identifier_evidence"]["category_id"] = "SYN-OTHER-CATEGORY"
    elif change == "brand_id":
        values[2]["provider_fields"]["brand_id"] = 124
    else:
        values[2]["category"]["schema"]["immutable_attributes"] = ["material"]
        values[2]["attributes"]["material"] = "other-synthetic"
    result = plan_listing(*values)
    assert result["intended_action"] == "update" and result["action"] == "held"
    assert "catalog_approved_immutable_field_change" in result["blockers"]


def test_approved_trendyol_content_update_requires_its_content_identifier():
    values = inputs("trendyol_ksa"); observe(values, desired(values))
    values[2]["overrides"]["title"] = "Changed synthetic title"
    values[3]["provider_ids"] = {}
    result = plan_listing(*values)
    assert result["action"] == "held" and "catalog_provider_listing_id_unproven" in result["blockers"]


def test_one_channel_failure_does_not_block_two_independent_plans_and_replay_is_deterministic():
    values = [inputs(channel) for channel in CHANNELS]
    values[1][2]["category"] = None
    first = [plan_listing(*case) for case in values]
    second = [plan_listing(*case) for case in values]
    assert first == second
    assert [plan["action"] for plan in first] == ["create", "held", "create"]
    assert all(plan["sendable"] is False and plan["operational_effect"] is False for plan in first)


def test_current_public_sources_are_versioned_and_separate_native_schema_and_authorization_gaps():
    for channel in CHANNELS:
        contract = catalog_contract(channel)
        assert contract["version"] == VERSIONS[channel] and contract["country"] == "SA"
        assert contract["sources"] and all(source["url"].startswith("https://") for source in contract["sources"])
        assert all(source["version"] and source["country_evidence"] for source in contract["sources"])
        assert contract["schema_status"] == contract["authorization_status"] == "unproven"
    noon = catalog_contract("noon_ksa")
    assert "manual-only" not in repr(noon)
    assert any("content-service-upsert-product.md" in row["url"] for row in noon["sources"])
    assert any("V1_retired_2026-10-15" == row["version"] for row in catalog_contract("trendyol_ksa")["sources"])
