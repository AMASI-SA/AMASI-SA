"""Synthetic provider-owned unpaid order intent writer, no Salla POST."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from salla_order_creation.quote_cipher import decrypt_order_payload

@pytest.fixture(autouse=True)
def synthetic_encryption_key(monkeypatch):
    monkeypatch.setenv(
        "MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY",
        Fernet.generate_key().decode("ascii"),
    )

from salla_order_creation.intent_writer import (
    PrepareDenied, prepare_salla_unpaid_order_intent,
)
from salla_order_creation.service import quote_pricing_mode
from salla_order_creation.payload import PendingOrder

NOW = datetime.fromtimestamp(1_800_000_000, tz=timezone.utc)


class Rows:
    def __init__(self):
        self.rows=[]

    async def insert_one(self,row):
        if any(x["_id"]==row["_id"] for x in self.rows):
            raise ValueError("synthetic unique Mongo ID")
        self.rows.append(dict(row))

    async def find_one(self,query):
        for row in self.rows:
            if all(row.get(k)==v for k,v in query.items()):
                return dict(row)
        return None


class DB:
    def __init__(self):
        self.salla_ai_order_quotes=Rows()


def order(methods=None, quantity=1):
    return PendingOrder.model_validate({
        "customer":{"id":501},
        "receiver":{"name":"Synthetic Recipient","phone":"+966500000000","country_code":"SA"},
        "courier_id":"220",
        "ship_to":{
            "country":1,"city":2,"district":3,"block":None,
            "street_number":"11","address_line":"Synthetic street",
            "postal_code":"12345","short_address":"RHMA3184",
            "building_number":"11","additional_number":"22",
            "geo_coordinates":{"lat":24.7,"lng":46.7},
        },
        "accepted_methods":methods or ["mada"],
        "products":[{"identifier_type":"id","identifier":400,"quantity":quantity,
                     "options":[{"id":50,"value":["601"]}]}],
    })


def product():
    return {
        "source":"salla_product_details", "product_id":400,
        "can_use_as_final_quote":False, "taxed_base_price_sar":"98.00",
        "available_quantity":4,
        "options":[{
            "option_id":50,"type":"radio","required":True,
            "values":[{"value_id":601,"price_delta_sar":"0.00",
                       "out_of_stock":False}],
        }],
        "variants":[{
            "variant_id":700,"selected_option_value_ids":[601],
            "available_quantity":4,"provider_variant_price_sar":"98.00",
        }],
    }


def rate():
    return [{
        "rate_id":800,"shipping_company_id":220,
        "destination_country_id":1,"destination_city_id":2,
        "estimated_shipping_sar":"20.00",
        "cod_service_found":False,"cod_fee_estimate_sar":None,
        "source":"salla_shipping_rate_estimate",
        "is_final_cart_quote":False,
    }]


def methods(allowed=None):
    return {
        "source":"salla_payment_methods",
        "eligible_create_order_method_candidates":allowed or ["mada","credit_card"],
        "can_create_order":False,
        "verified_carrier_eligibility":False,
    }


async def read_product(db,owner,product_id):
    assert owner=="owner" and product_id==400
    return product()


async def read_rates(db,owner,**kwargs):
    assert kwargs["country_id"]==1 and kwargs["city_id"]==2
    return rate()


async def read_methods(db,owner):
    return methods()


def create(db=None,o=None,now=NOW,enabled=True,**kwargs):
    target=db or DB()
    async def invoke():
        return await prepare_salla_unpaid_order_intent(
            target,user_id="owner",intent_id="intent-1234",
            inbox_id="2",conversation_id="3",
            order=o or order(), selected_rate_id=kwargs.get("selected_rate_id", 800),
            selected_company_id=kwargs.get("selected_company_id"),
            company_identity_only_enabled=kwargs.get("company_identity_only_enabled", False),
            source_message_id=kwargs.get("source_message_id"),
            source_contact_id=kwargs.get("source_contact_id"),
            enabled=enabled, product_reader=kwargs.get("product_reader",read_product),
            rate_reader=kwargs.get("rate_reader",read_rates),
            **({"company_reader": kwargs["company_reader"]} if "company_reader" in kwargs else {}),
            methods_reader=kwargs.get("methods_reader",read_methods),
            now=now,
        )
    return target,asyncio.run(invoke())


def test_verified_cart_input_without_invented_total():
    db,out=create()
    assert out["state"]=="ready_for_customer_confirmation"
    assert out["verified_total_sar"] is None
    assert out["checkout_url"] is None
    assert out["pricing_mode"]=="salla_post_create"
    assert "Synthetic" not in str(out)
    assert "+966" not in str(out)
    assert len(db.salla_ai_order_quotes.rows)==1
    persisted=db.salla_ai_order_quotes.rows[0]
    assert quote_pricing_mode(persisted)=="salla_post_create"
    assert persisted["pricing_verified"] is False
    assert persisted["shipping_price_verified"] is False
    assert persisted["carrier_eligibility_verified"] is True
    assert persisted["post_create_salla_total"] is True
    assert persisted["total_sar"] is None
    assert "order_payload" not in persisted
    assert isinstance(persisted["encrypted_order_payload"], bytes)
    assert b"Synthetic Recipient" not in persisted["encrypted_order_payload"]
    recovered = decrypt_order_payload(
        persisted["encrypted_order_payload"],
        owner_id="owner",intent_id="intent-1234",
    )
    assert recovered.accepted_methods == ["mada"]
    assert persisted["purge_after"]>persisted["expires_at"]


def test_repeat_intent_returns_same_quote_ref():
    db=DB()
    _,first=create(db=db)
    _,second=create(db=db)
    assert first==second
    assert len(db.salla_ai_order_quotes.rows)==1


def test_changed_cart_cannot_reuse_previously_approved_intent():
    db=DB()
    create(db=db)
    with pytest.raises(PrepareDenied,match="different_cart"):
        create(db=db,o=order(quantity=2))


def test_expired_old_quote_requires_new_intent():
    db=DB()
    create(db=db)
    with pytest.raises(PrepareDenied,match="expired"):
        create(db=db,now=NOW+timedelta(minutes=12))


@pytest.mark.parametrize("method,expected",[
    ("cod","online_only"),
    ("bank","bank_review_requires_signed_customer_contact"),
])
def test_bank_and_cod_require_separate_financial_proof(method,expected):
    with pytest.raises(PrepareDenied,match=expected):
        create(o=order(methods=[method]))


def test_disabled_quote_writer_does_no_provider_calls():
    async def unavailable(*args,**kwargs):
        raise AssertionError("provider must not be called")
    with pytest.raises(PrepareDenied,match="disabled"):
        create(enabled=False,product_reader=unavailable,
               rate_reader=unavailable,methods_reader=unavailable)


def test_customer_selected_payment_method_must_be_enabled():
    async def payment_disabled(db,owner):
        return methods(allowed=["credit_card"])
    with pytest.raises(PrepareDenied,match="method_not_enabled"):
        create(methods_reader=payment_disabled)


def test_product_stock_exhausted_rejects_quote():
    async def out_of_stock(db,owner,pid):
        p=product()
        p["variants"][0]["available_quantity"]=0
        return p
    with pytest.raises(PrepareDenied,match="salla_cart_inputs_unverified"):
        create(product_reader=out_of_stock)


def test_bad_courier_or_city_rejects_order_intent():
    async def wrong_city(db,owner,**kwargs):
        data=rate()
        data[0]["destination_city_id"]=99
        return data
    with pytest.raises(PrepareDenied,match="salla_cart_inputs_unverified"):
        create(rate_reader=wrong_city)


def test_failed_product_read_never_writes_verified_quote():
    async def outage(db,owner,pid):
        from salla_order_creation.readers import SourceUnavailable
        raise SourceUnavailable("synthetic merchant token missing products.read")
    db=DB()
    with pytest.raises(PrepareDenied,match="salla_cart_inputs_unverified"):
        create(db=db,product_reader=outage)
    assert db.salla_ai_order_quotes.rows==[]


def test_default_off_requires_explicit_owner_activation():
    with pytest.raises(PrepareDenied):
        create(enabled=False)



def test_saved_order_retains_required_nullable_address_fields_for_create():
    db,out=create()
    stored=decrypt_order_payload(
        db.salla_ai_order_quotes.rows[0]["encrypted_order_payload"],
        owner_id="owner",intent_id="intent-1234",
    ).model_dump()
    assert "block" in stored["ship_to"] and stored["ship_to"]["block"] is None
    assert PendingOrder.model_validate(stored).model_dump() == order().model_dump()


def test_nullable_international_address_survives_storage():
    custom=order()
    custom.receiver.country_code="KW"
    custom.ship_to.district=None
    custom.ship_to.block=None
    custom.ship_to.postal_code=None
    db,result=create(o=custom)
    persisted=decrypt_order_payload(
        db.salla_ai_order_quotes.rows[0]["encrypted_order_payload"],
        owner_id="owner",intent_id="intent-1234",
    ).model_dump()
    assert persisted["ship_to"]["district"] is None
    assert persisted["ship_to"]["postal_code"] is None
    assert PendingOrder.model_validate(persisted).ship_to.district is None



def test_signed_native_origin_is_immutable_with_order_intent():
    db=DB()
    _,first=create(db=db,source_message_id=501,source_contact_id=77)
    row=db.salla_ai_order_quotes.rows[0]
    assert row["source_message_id"]==501
    assert row["source_contact_id"]==77
    _,second=create(db=db,source_message_id=501,source_contact_id=77)
    assert first==second
    with pytest.raises(PrepareDenied,match="different_cart"):
        create(db=db,source_message_id=502,source_contact_id=77)


def test_signed_native_origin_requires_both_positive_ids():
    for source_msg,source_contact in (
        (501,None),(None,77),(0,77),(501,0),(True,77)
    ):
        with pytest.raises(PrepareDenied,match="invalid_signed_customer_origin"):
            create(source_message_id=source_msg,source_contact_id=source_contact)


def company_choices():
    return {
        "companies": [{"shipping_company_id": 220, "name": "Synthetic carrier",
                       "source": "salla_destination_carrier_options"}],
        "destination_country_id": 1, "destination_city_id": 2,
        "status": "companies_available", "provider_read_verified": True,
        "scope_claimed": False, "can_create_order": False,
    }


async def read_companies(db, owner, **kwargs):
    assert owner == "owner"
    assert kwargs == {"country_id": 1, "city_id": 2, "postal_code": "12345"}
    return company_choices()


async def forbidden_rate(*args, **kwargs):
    raise AssertionError("rate/price path must not be called")


def create_company_intent(**kwargs):
    args = {"selected_rate_id": None, "selected_company_id": 220,
            "company_identity_only_enabled": True, "company_reader": read_companies,
            "rate_reader": forbidden_rate}
    args.update(kwargs)
    return create(**args)


def test_online_company_identity_intent_does_not_require_shipping_price():
    db, result = create_company_intent()
    assert result["state"] == "ready_for_customer_confirmation"
    assert result["verified_total_sar"] is None and result["checkout_url"] is None
    assert result["pricing_mode"] == "salla_post_create"
    row = db.salla_ai_order_quotes.rows[0]
    assert row["carrier_selection_mode"] == "company_identity"
    assert row["carrier_identity_evidence"] == {
        "shipping_company_id": 220, "destination_country_id": 1, "destination_city_id": 2,
        "source": "salla_destination_carrier_options", "is_final_cart_quote": False,
        "can_create_order": False, "shipping_price_verified": False,
        "carrier_payment_eligibility_verified": False,
    }
    assert row["shipping_price_verified"] is False
    assert row["total_sar"] is None
    assert quote_pricing_mode(row) == "salla_post_create"
    recovered = decrypt_order_payload(row["encrypted_order_payload"],
                                     owner_id="owner", intent_id="intent-1234")
    assert str(recovered.courier_id) == "220"
    assert "shipping_price" not in recovered.model_dump()


@pytest.mark.parametrize("changes", [
    {"company_identity_only_enabled": False},
    {"selected_rate_id": 800},
    {"selected_company_id": True},
    {"selected_company_id": 800},
])
def test_company_selection_explicit_opt_in_and_no_rate_id_reinterpretation(changes):
    db = DB()
    async def forbidden(*args, **kwargs):
        raise AssertionError("invalid input must be denied before provider reads")
    with pytest.raises(PrepareDenied, match="invalid_online_company_selection"):
        create_company_intent(db=db, product_reader=forbidden, company_reader=forbidden, **changes)
    assert db.salla_ai_order_quotes.rows == []


@pytest.mark.parametrize("method", ["bank", "cod"])
def test_company_identity_never_weakens_bank_or_cod_checks(method):
    db = DB()
    with pytest.raises(PrepareDenied, match="company_identity_selection_online_only"):
        create_company_intent(db=db, o=order(methods=[method]))
    assert db.salla_ai_order_quotes.rows == []


@pytest.mark.parametrize("changes", [
    {"provider_read_verified": False},
    {"status": "provider_denied"},
    {"destination_country_id": True},
    {"destination_city_id": 99},
    {"can_create_order": True},
    {"companies": []},
    {"companies": [{"shipping_company_id": 999, "name": "Other", "source": "salla_destination_carrier_options"}]},
    {"companies": [{"shipping_company_id": 220, "name": "Unverified", "source": "history"}]},
    {"companies": company_choices()["companies"] * 2},
])
def test_company_identity_denies_unverified_or_changed_source(changes):
    db = DB()
    async def invalid(db, owner, **kwargs):
        return {**company_choices(), **changes}
    with pytest.raises(PrepareDenied, match="salla_cart_inputs_unverified"):
        create_company_intent(db=db, company_reader=invalid)
    assert db.salla_ai_order_quotes.rows == []


def test_company_intent_replay_is_immutable_and_keeps_payment_validation():
    db = DB()
    _, first = create_company_intent(db=db)
    _, second = create_company_intent(db=db)
    assert first == second and len(db.salla_ai_order_quotes.rows) == 1
    with pytest.raises(PrepareDenied, match="different_cart"):
        create(db=db)
    async def disabled(db, owner):
        return methods(allowed=["credit_card"])
    with pytest.raises(PrepareDenied, match="method_not_enabled"):
        create_company_intent(methods_reader=disabled)


def test_company_selection_rejects_stale_source():
    from salla_order_creation.shipping_selection import (
        ShippingSelectionUnverified, validate_shipping_company_selection,
    )
    with pytest.raises(ShippingSelectionUnverified, match="fresh_online_carrier_identity_required"):
        validate_shipping_company_selection(order(), selected_company_id=220,
            provider_choices=company_choices(), checked_at=NOW - timedelta(seconds=121), now=NOW)
