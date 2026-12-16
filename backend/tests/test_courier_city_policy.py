"""City tariffs are delivery-address prices, independent of VAT/COD/payment timing."""
from copy import deepcopy
from decimal import Decimal

import pytest

from courier_shipping_policy import base_price, destination, policy_terms
from operational_courier_tariffs import charge, terms
from shipping_cost_ssot import shipping_breakdown


def company(**changes):
    return dict(name="Synthetic Carrier", cost_per_order=14, vat_percent=15,
                pricing_mode="city", city_rates=[{"cities": ["الرياض"], "cost_per_order": 10}],
                fee_recognition_status="out_for_delivery", is_deferred=True,
                cod_fee_percent=.01, cod_fee_fixed_per_order=2, cod_fee_vat_percent=15, **changes)


def address(city="الرياض", country="SA"):
    return {"shipping": {"address": {"city": city, "country": country}}}


@pytest.mark.parametrize("city,expected", [("الرياض", "10"), ("Riyadh", "10"),
                                           ("  RIYADH  ", "10"), ("جدة", "14"), ("Jeddah", "14")])
def test_selects_city_or_saudi_default_without_touching_configuration(city, expected):
    row = company()
    before = deepcopy(row)
    assert base_price(terms(row), destination(address(city))) == Decimal(expected)
    assert row == before


def test_tax_and_cod_are_separate_from_base_city_price():
    quote = charge({"terms": terms(company())}, Decimal("200"), False,
                   destination=destination(address()))
    assert quote["fee_components"] == [
        {"id": "base_shipping", "amount": "11.50", "complete": True},
        {"id": "cod_commission", "amount": "4.60", "complete": True},
    ]
    assert Decimal(quote["cost"]) == Decimal("16.10")


def test_flat_legacy_terms_and_saved_contract_equality_remain_unchanged():
    row = dict(name="Flat", cost_per_order=18, vat_percent=15)
    assert terms(row) == {"cost_per_order": "18", "vat_percent": "15"}
    assert policy_terms(dict(row, pricing_mode="flat", city_rates=[], fee_recognition_status="delivered")) == {}
    assert base_price(terms(row), None) == Decimal("18")


@pytest.mark.parametrize("order,code", [
    ({}, "shipping_destination_missing"),
    ({"customer": {"city": "الرياض", "country": "SA"}}, "shipping_destination_missing"),
    (address("", "SA"), "shipping_destination_city_missing"),
    (address("Jeddah", ""), "shipping_destination_country_missing"),
    (address("Dubai", "AE"), "shipping_destination_outside_saudi_arabia"),
])
def test_city_price_never_falls_back_to_customer_profile_or_foreign_unknown_destination(order, code):
    with pytest.raises(ValueError, match=code):
        base_price(terms(company()), destination(order))


def test_current_verified_delivery_address_precedes_an_old_order_address():
    order = address("جدة")
    order["_mezan_current_shipping_address"] = {"city": "Riyadh", "country": {"code": "SA"}}
    assert base_price(terms(company()), destination(order)) == Decimal("10")


def test_unified_root_address_cannot_override_canonical_provider_destination():
    raw = address("جدة")
    source = {"shipping_address_raw": {"city": "الرياض", "country": "SA"}}
    assert base_price(terms(company()), destination(raw, source)) == Decimal("14")


def test_conflicting_provider_delivery_addresses_hold_city_pricing_but_not_a_flat_rate():
    raw = address("جدة")
    raw["shipping_address"] = {"city": "الرياض", "country": "SA"}
    with pytest.raises(ValueError, match="shipping_destination_ambiguous"):
        base_price(terms(company()), destination(raw))
    assert base_price({"cost_per_order": "18"}, destination(raw)) == Decimal("18")


@pytest.mark.parametrize("changes", [
    {"pricing_mode": "unknown"}, {"fee_recognition_status": "completed"},
    {"city_rates": []},
    {"city_rates": [{"cities": [], "cost_per_order": 10}]},
    {"city_rates": [{"cities": ["الرياض"], "cost_per_order": -1}]},
    {"city_rates": [{"cities": ["الرياض"], "cost_per_order": "NaN"}]},
    {"city_rates": [{"cities": ["الرياض"], "cost_per_order": 10.001}]},
    {"city_rates": [{"cities": ["الرياض"], "cost_per_order": 10},
                    {"cities": ["Riyadh"], "cost_per_order": 12}]},
])
def test_ambiguous_or_invalid_pricing_is_rejected(changes):
    row = company()
    row.update(changes)
    with pytest.raises(ValueError):
        terms(row)


def test_city_price_is_shared_with_existing_profit_and_shipping_reports():
    row = company()
    configs = {row["name"]: row}
    order = dict(address(), shipping_company=row["name"], shipping_cost=99)
    result = shipping_breakdown(order, configs)
    assert (result["base"], result["tax"], result["total"], result["source"]) == (10, 1.5, 11.5, "company_config")
    unknown = shipping_breakdown({"shipping_company": row["name"], "shipping_cost": 99}, configs)
    assert unknown["needs_review"] is True
    assert unknown["source"] == "none" and unknown["issue"] == "shipping_destination_missing"


def test_city_pricing_also_preserves_the_existing_prepaid_completion_rule():
    from test_operational_balance_prepaid_shipping import fixture, calculate
    data, state = fixture(old=True)
    state["courier_tariffs"][0]["terms"].update(pricing_mode="city", cost_per_order="14",
        city_rates=[{"cities": ["الرياض"], "cost_per_order": "10"}])
    raw = data["unified_orders"][0]["raw_by_source"]["salla_direct"]
    raw["shipping"]["address"] = {"city": "Riyadh", "country": "SA"}
    result = calculate(data, state)
    assert result["engine"]["obligations"]["shipping-prepaid:100"]["confirmed"] == "11.50"
    assert [m["amount"] for m in result["movements"]] == ["11.50"]


def test_server_settings_model_retains_and_validates_the_policy_without_importing_the_app():
    import ast
    from pathlib import Path
    from typing import List, Optional
    from pydantic import BaseModel, Field, root_validator, ValidationError
    from courier_cod_fee_rules import CourierCodFeeTier, validate_courier_cod_fee_tiers
    source = ast.parse((Path(__file__).parents[1] / "server.py").read_text(encoding="utf-8"))
    model = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "ShippingCompany")
    scope = dict(BaseModel=BaseModel, Field=Field, root_validator=root_validator, Optional=Optional, List=List,
                 CourierCodFeeTier=CourierCodFeeTier, validate_courier_cod_fee_tiers=validate_courier_cod_fee_tiers,
                 policy_terms=policy_terms)
    exec(compile(ast.Module(body=[model], type_ignores=[]), "shipping-model", "exec"), scope)
    saved = scope["ShippingCompany"](**company()).model_dump()
    assert saved["city_rates"][0]["cost_per_order"] == 10
    assert saved["fee_recognition_status"] == "out_for_delivery"
    assert saved["is_deferred"] is True and saved["payment_mode"] == "deferred"
    with pytest.raises(ValidationError):
        scope["ShippingCompany"](**dict(company(), city_rates=[]))
