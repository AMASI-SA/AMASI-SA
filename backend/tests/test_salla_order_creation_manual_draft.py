"""Manual draft source reads and shared catalog validation; no real provider calls."""

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from salla_order_creation import manual_draft

OWNER = {"id": "owner", "role": "owner", "is_active": True}
BASE = "/manual-draft"
SELECTION = {"country_code": "SA", "country_id": 1, "city_id": 2, "district_id": 3}


@pytest.fixture
def source(monkeypatch):
    calls = []

    async def product(db, owner, identifier):
        assert owner == "owner"
        calls.append(identifier)
        return {
            "product_id": identifier, "name": "Synthetic hoodie",
            "source": "salla_product_details", "can_use_as_final_quote": False,
            "taxed_base_price_sar": "100.00", "available_quantity": 3,
            "options": [
                {"option_id": 1, "name": "Size", "type": "select", "required": True,
                 "values": [{"value_id": 11, "name": "L", "price_delta_sar": "0.00"}]},
                {"option_id": 2, "name": "Name", "type": "text", "required": True,
                 "characters_limit": 12, "values": []},
            ],
            "variants": [{"variant_id": 42, "selected_option_value_ids": [11],
                          "available_quantity": 2, "provider_variant_price_sar": "100.00"}],
        }

    async def country_choices(db, owner):
        assert owner == "owner"
        calls.append("countries")
        return [{"id": 1, "code": "SA", "name": "السعودية"}]

    async def city_choices(db, owner, **kwargs):
        assert owner == "owner"
        calls.append(kwargs)
        return [{"id": 2, "country_id": 1, "name": "الرياض"}]

    async def district_choices(db, owner, **kwargs):
        assert owner == "owner"
        calls.append(kwargs)
        return [{"id": 3, "city_id": 2, "name": "حي تجريبي"}]

    async def city(db, owner, **kwargs):
        assert owner == "owner"
        calls.append(kwargs)
        assert kwargs == SELECTION
        return {"receiver_country_code": "SA", "country_id": 1,
                "city_id": 2, "district_id": 3}

    monkeypatch.setattr(manual_draft, "read_exact_product", product)
    monkeypatch.setattr(manual_draft, "read_manual_country_choices", country_choices)
    monkeypatch.setattr(manual_draft, "read_manual_city_choices", city_choices)
    monkeypatch.setattr(manual_draft, "read_manual_district_choices", district_choices)
    monkeypatch.setattr(manual_draft, "resolve_selected_destination", city)
    return calls


def client(user=OWNER):
    from fastapi import APIRouter

    async def current_user():
        if user is None:
            raise HTTPException(401)
        return user

    router = APIRouter()
    manual_draft.mount_manual_draft_routes(router, object(), current_user)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def line(qty=1, value="11", name="اسم"):
    return {"identifier_type": "id", "identifier": 100, "quantity": qty,
            "options": [{"id": 1, "value": [value]}, {"id": 2, "value": [name]}]}


@pytest.mark.parametrize("user,code", [
    (None, 401), ({"id": "staff", "role": "employee", "is_owner": True}, 403),
    ({"id": "owner", "role": "owner", "disabled": True}, 403),
])
def test_no_unauthorized_provider_reads(source, user, code):
    c = client(user)
    assert c.get(BASE + "/product?product_id=100").status_code == code
    assert c.get(BASE + "/countries").status_code == code
    assert c.get(BASE + "/cities?country_code=SA&country_id=1").status_code == code
    assert c.post(BASE + "/cities/refresh?country_code=SA&country_id=1").status_code == code
    assert c.get(BASE + "/districts?country_code=SA&country_id=1&city_id=2").status_code == code
    assert c.post(BASE + "/destination", json=SELECTION).status_code == code
    assert c.post(BASE + "/cart-check", json={"products": [line()]}).status_code == code
    assert source == []


def test_read_and_validate_shared_catalog_without_order_creation(source):
    c = client()
    product = c.get(BASE + "/product?product_id=100")
    assert product.status_code == 200
    assert product.headers["cache-control"] == "no-store"
    assert product.json()["options"][1]["type"] == "text"
    reply = c.post(BASE + "/cart-check", json={"products": [line()]})
    assert reply.status_code == 200
    assert reply.json()["catalog_validated"] is True
    assert reply.json()["items"][0]["variant_id"] == 42
    assert reply.json()["items"][0]["selected_text_option_ids"] == [2]
    assert "اسم" not in reply.text
    assert reply.json()["can_create_order"] is False
    assert reply.json()["is_final_cart_quote"] is False
    assert reply.json()["order_created"] is False
    assert source == [100, 100]


def test_destination_is_not_full_address_proof(source):
    c = client()
    r = c.post(BASE + "/destination", json=SELECTION)
    assert r.status_code == 200
    assert r.json()["destination_verified"] is True
    assert r.json()["full_address_verified"] is False
    assert r.headers["cache-control"] == "no-store"
    assert r.json()["destination"]["district_id"] == 3
    assert source == [SELECTION]


@pytest.mark.parametrize("rows", [
    [line(value="999")], [line(name="too-long-private-name")],
    [line(qty=2), line(qty=1)],
])
def test_invalid_option_text_or_combined_stock_is_denied(source, rows):
    r = client().post(BASE + "/cart-check", json={"products": rows})
    assert r.status_code == 409
    assert r.json() == {"detail": {"code": "manual_cart_unverified"}}
    assert source == [100]
    assert "too-long-private-name" not in r.text


@pytest.mark.parametrize("data", [
    {"products": []}, {"products": [line()], "owner_id": "other"},
    {"products": [{**line(), "identifier": "100"}]},
])
def test_invalid_request_never_calls_provider(source, data):
    r = client().post(BASE + "/cart-check", json=data)
    assert r.status_code == 400
    assert source == []


def test_checkout_options_does_not_infer_shipping_or_payment_eligibility(source, monkeypatch):
    async def unavailable(*args, **kwargs):
        raise manual_draft.SourceUnavailable("missing_shipping_scope")

    async def payment(db, owner):
        return {"eligible_create_order_method_candidates": ["mada", "credit_card", "bank", "cod"]}

    monkeypatch.setattr(manual_draft, "read_historical_shipping_company_preview", unavailable)
    monkeypatch.setattr(manual_draft, "read_checkout_payment_methods", payment)
    r = client().post(BASE + "/checkout-options", json={
        **SELECTION, "postal_code": "12345",
    })
    assert r.status_code == 200
    d = r.json()
    assert d["shipping_status"] == "source_unavailable" and d["shipping_companies"] == []
    assert d["shipping_pricing_mode"] == "salla_post_create"
    assert d["shipping_provider_read_verified"] is False
    assert d["payment_methods"] == ["mada", "credit_card"]
    assert d["carrier_payment_eligibility_verified"] is False
    assert d["can_create_order"] is False


def test_checkout_options_requires_owner_before_source(source):
    r = client({"id": "employee", "role": "employee"}).post(
        BASE + "/checkout-options", json={**SELECTION, "postal_code": None},
    )
    assert r.status_code == 403 and source == []


def test_location_lists_use_source_only_and_return_parent_ids(source):
    c = client()
    countries = c.get(BASE + "/countries")
    cities = c.get(BASE + "/cities?country_code=SA&country_id=1")
    districts = c.get(BASE + "/districts?country_code=SA&country_id=1&city_id=2")
    for r in (countries, cities, districts):
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-store"
        assert r.json()["source"] == "salla_metadata"
    assert countries.json()["items"] == [{"id": 1, "code": "SA", "name": "السعودية"}]
    assert cities.json()["country_id"] == 1
    assert cities.json()["items"] == [{"id": 2, "country_id": 1, "name": "الرياض"}]
    assert districts.json()["city_id"] == 2
    assert districts.json()["items"] == [{"id": 3, "city_id": 2, "name": "حي تجريبي"}]
    assert source == ["countries", {"country_code": "SA", "country_id": 1},
                      {"country_code": "SA", "country_id": 1, "city_id": 2}]


@pytest.mark.parametrize("changes", [
    {"country_id": True}, {"city_id": "2"}, {"district_id": 0},
    {"country_code": "US"}, {"city_name": "Riyadh"}, {"street": "private street"},
])
def test_invalid_selection_rejected_before_provider(source, changes):
    r = client().post(BASE + "/destination", json={**SELECTION, **changes})
    assert r.status_code == 400
    assert source == []
    assert "private street" not in r.text


def test_manual_checkout_exposes_history_evidence_not_creation_authority(source, monkeypatch):
    async def preview(db, owner, **kwargs):
        assert owner == "owner" and kwargs == {"country_id": 1, "city_id": 2, "postal_code": "12345"}
        return {"companies": [{"shipping_company_id": 6002, "name": "Synthetic carrier",
                               "source": "salla_shipment_history"}],
                "status": "companies_available", "provider_read_verified": False,
                "history_read_verified": True, "scope_claimed": None, "can_create_order": False}

    async def payment(db, owner):
        return {"eligible_create_order_method_candidates": ["mada"]}

    monkeypatch.setattr(manual_draft, "read_historical_shipping_company_preview", preview)
    monkeypatch.setattr(manual_draft, "read_checkout_payment_methods", payment)
    r = client().post(BASE + "/checkout-options", json={**SELECTION, "postal_code": "12345"})
    assert r.status_code == 200
    body = r.json()
    assert body["shipping_provider_read_verified"] is False
    assert body["shipping_history_verified"] is True
    assert body["shipping_scope_claimed"] is None
    assert body["shipping_companies"] == [{"shipping_company_id": 6002,
        "name": "Synthetic carrier", "source": "salla_shipment_history"}]
    assert "shipping_rates" not in body
    assert body["shipping_pricing_mode"] == "salla_post_create"
    assert body["carrier_payment_eligibility_verified"] is False
    assert body["is_final_cart_quote"] is False
    assert body["can_create_order"] is False


def test_only_verified_country_schedules_city_refresh(source, monkeypatch):
    async def claim(db, owner, code):
        source.append(("claim", owner, code))
        return "test-lease"

    async def refresh(db, owner, code, country_id, token):
        source.append(("refresh", owner, code, country_id, token))

    monkeypatch.setattr(manual_draft, "claim_city_catalog_refresh", claim)
    monkeypatch.setattr(manual_draft, "refresh_city_catalog", refresh)
    c = client()
    assert c.post(BASE + "/cities/refresh?country_code=SA&country_id=9").status_code == 409
    assert source == ["countries"]
    reply = c.post(BASE + "/cities/refresh?country_code=SA&country_id=1")
    assert reply.status_code == 202
    assert reply.headers["cache-control"] == "no-store"
    assert reply.json() == {"state": "refresh_started"}
    assert source == ["countries", "countries", ("claim", "owner", "SA"),
                      ("refresh", "owner", "SA", 1, "test-lease")]
