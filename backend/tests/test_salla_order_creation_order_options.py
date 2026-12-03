"""Native options -> real private vault -> authentic-reader synthetic boundary.

Only Salla transport/storage are replaced; encryption, source parsing,
pagination, signature and destination matching execute production code.
"""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from salla_order_creation.options_action import SignedOrderOptions, verify_order_options
from salla_order_creation.order_options import OrderOptionsDenied, read_private_order_options
from salla_order_creation.private_fields import save_private_order_field
from salla_order_creation.signature import SignatureDenied, sign_action

NOW = datetime.fromtimestamp(1_800_000_000, tz=timezone.utc)
SECRET = b"synthetic-options-purpose-key-000000"


class Rows:
    def __init__(self):
        self.rows = []

    async def find_one(self, query):
        return next((dict(row) for row in self.rows
                     if all(row.get(k) == v for k, v in query.items())), None)

    async def insert_one(self, row):
        if any(item["_id"] == row["_id"] for item in self.rows):
            raise ValueError("synthetic duplicate")
        self.rows.append(dict(row))

    async def update_one(self, query, update):
        for row in self.rows:
            if all(row.get(k) == v for k, v in query.items()):
                row.update(update.get("$set", {}))
                row["revision"] += update.get("$inc", {}).get("revision", 0)
                return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)

    async def index_information(self):
        return {"salla_assisted_private_fields_ttl_v1": {
            "key": [("purge_after", 1)], "expireAfterSeconds": 0,
        }}


def action(**updates):
    value = {
        "action": "salla.read_order_options", "account_id": 1, "inbox_id": 2,
        "conversation_id": 3, "intent_id": "intent-0001",
        "source_contact_id": 77, "source_message_id": 201, "product_ids": [400],
        "receiver_country_code": "SA",
    }
    return {**value, **updates}


def envelope(value):
    raw = json.dumps(value, ensure_ascii=False).encode()
    stamp, delivery = str(int(NOW.timestamp())), str(uuid4())
    return raw, stamp, delivery, sign_action(raw, stamp, delivery, SECRET)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY", Fernet.generate_key().decode())
    database = SimpleNamespace(salla_ai_private_order_fields=Rows(),
                               salla_ai_order_quotes=Rows(), salla_ai_order_intents=Rows())
    for message_id, (field, value) in enumerate({
        "city_name": "الرياض", "postal_code": "12345",
        "buyer_name": "Private Synthetic Buyer", "buyer_mobile": "+966500000000",
        "address_line": "Private Synthetic Street", "geo_lat": "24.7",
        "geo_lng": "46.7", "option_text_50": "Private Engraving",
    }.items(), start=101):
        asyncio.run(save_private_order_field(
            database, owner_id="owner", account_id=1, inbox_id=2,
            conversation_id=3, intent_id="intent-0001", contact_id=77,
            message_id=message_id, field=field, value=value, now=NOW,
        ))
    return database


class Provider:
    def __init__(self):
        self.calls = []
        self.scopes = "metadata.read products.read payments.read shipping.read_write"
        self.city = "الرياض"
        self.change_after_rate = None
        self.bad_pagination = False
        self.wrong_country = False
        self.duplicate_city = False

    async def integration(self, db, owner):
        assert owner == "owner"
        return {"status": "connected", "scope": self.scopes,
                "access_token": "SYNTHETIC-TOKEN-MUST-NOT-LEAK"}

    async def request(self, db, owner, method, path, **kwargs):
        assert owner == "owner" and method == "GET"
        self.calls.append((method, path, kwargs))
        if path == "/countries":
            page = kwargs["params"]["page"]
            data = [{"id": 100, "code": "SA"}] if page == 2 else [{"id": 101, "code": "QA"}]
            return {"success": True, "data": data,
                    "pagination": {"currentPage": page, "totalPages": 2}}
        if path == "/countries/100/cities":
            page = kwargs["params"]["page"]
            data = [{"id": 200, "name": self.city, "name_en": "Riyadh",
                     "country_id": 999 if self.wrong_country else 100}]
            if page == 1:
                data = [{"id": 201, "name": "Other city", "country_id": 100}]
            if self.duplicate_city and page == 2:
                data.append({"id": 202, "name": self.city, "country_id": 100})
            return {"data": data, "pagination": {
                "currentPage": 500 if self.bad_pagination else page,
                "totalPages": 2, "links": {"next": "https://evil.invalid/steal"},
            }}
        if path == "/products/400":
            return {"data": {"id": 400, "name": "Synthetic necklace", "status": "sale",
                             "is_available": True, "quantity": 2,
                             "taxed_price": {"amount": 80, "currency": "SAR"},
                             "options": [], "skus": [], "private_provider_debug": "DO-NOT-COPY"}}
        if path == "/shipping/companies/estimate-rate":
            assert kwargs["params"] == {"country_id": 100, "city_id": 200, "postal_code": "12345"}
            if self.change_after_rate:
                self.change_after_rate()
            return {"data": [{"id": 800, "company_id": 220, "title": "Synthetic courier",
                              "total": {"amount": 20, "currency": "SAR"}, "services": []}]}
        if path == "/payment/methods":
            return {"data": [{"slug": value} for value in ["mada", "bank", "cod", "apple_pay"]]}
        if path == "/payment/banks":
            return {"data": [{"id": 11, "bank_name": "Synthetic Bank", "status": "active",
                              "account_name": "PRIVATE BENEFICIARY", "iban": "PRIVATE-IBAN"},
                             {"id": 12, "bank_name": "Inactive Bank", "status": "inactive"}],
                    "pagination": {"current": 1, "next": None}}
        raise AssertionError("unexpected Salla path")


def read(db, provider=None, **changes):
    provider = provider or Provider()
    return asyncio.run(read_private_order_options(
        db, owner_id="owner", action=SignedOrderOptions.model_validate(action(**changes)),
        enabled=True, request=provider.request, integration_reader=provider.integration, now=NOW,
    ))


def test_signed_purpose_vector_and_no_customer_supplied_fields():
    args = envelope(action())
    value = verify_order_options(*args, SECRET, now=int(NOW.timestamp()))
    assert value.product_ids == [400]
    for change in ({"action": "salla.create_pending_order"}, {"product_ids": [True]},
                   {"product_ids": [400, 400]}, {"buyer_mobile": "+966500000000"},
                   {"destination_url": "https://evil.invalid"}, {"total_sar": "1"}):
        with pytest.raises(SignatureDenied):
            verify_order_options(*envelope(action(**change)), SECRET, now=int(NOW.timestamp()))
    with pytest.raises(SignatureDenied):
        verify_order_options(*args, b"wrong-purpose-secret" * 3, now=int(NOW.timestamp()))


def test_private_destination_source_options_and_no_pii_export(db):
    provider = Provider()
    out = read(db, provider)
    assert out["state"] == "options_ready" and out["read_only"] is True
    assert out["destination"] == {"receiver_country_code": "SA", "country_id": 100,
                                  "city_id": 200, "district_id": None}
    assert out["products"][0]["product_id"] == 400
    assert out["shipping_rates"][0]["estimated_shipping_sar"] == "20.00"
    assert out["shipping_rates"][0]["is_final_cart_quote"] is False
    assert out["payment_methods"] == ["bank", "mada"]
    assert out["payment_bank_ids"] == [11]
    assert out["payment_bank_choices"] == [{"bank_id": 11, "bank_name": "Synthetic Bank"}]
    assert out["final_total_sar"] is None
    assert out["vault_ref"].startswith("vault.") and out["vault_revision"] == 8
    raw = json.dumps(out, ensure_ascii=False)
    for private in ("Private Synthetic Buyer", "+966500000000", "Private Synthetic Street",
                    "الرياض", "12345", "24.7", "46.7", "Private Engraving",
                    "SYNTHETIC-TOKEN-MUST-NOT-LEAK", "DO-NOT-COPY", "PRIVATE BENEFICIARY", "PRIVATE-IBAN"):
        assert private not in raw
    assert all(method == "GET" for method, _, _ in provider.calls)
    assert all("evil.invalid" not in path for _, path, _ in provider.calls)


@pytest.mark.parametrize("change", [
    {"source_contact_id": 78}, {"conversation_id": 4}, {"inbox_id": 5},
    {"account_id": 6}, {"source_message_id": 100},
])
def test_wrong_scope_or_stale_customer_source_never_reads_provider(db, change):
    provider = Provider()
    with pytest.raises(OrderOptionsDenied):
        read(db, provider, **change)
    assert provider.calls == []


@pytest.mark.parametrize("setting,value", [
    ("bad_pagination", True), ("wrong_country", True), ("duplicate_city", True),
    ("city", "Different city"),
])
def test_unverified_city_is_never_guessed(db, setting, value):
    provider = Provider()
    setattr(provider, setting, value)
    with pytest.raises(OrderOptionsDenied):
        read(db, provider)
    assert all(path in ("/countries", "/countries/100/cities") for _, path, _ in provider.calls)


def test_missing_metadata_scope_requires_evidence_not_oauth_changes(db):
    provider = Provider()
    provider.scopes = "products.read payments.read shipping.read_write"
    with pytest.raises(OrderOptionsDenied, match="unavailable"):
        read(db, provider)
    assert provider.calls == []


def test_vault_change_during_source_reads_denies_stale_options(db):
    provider = Provider()
    provider.change_after_rate = lambda: db.salla_ai_private_order_fields.rows[0].update(revision=9)
    with pytest.raises(OrderOptionsDenied, match="unavailable"):
        read(db, provider)


def test_read_is_off_before_any_vault_or_provider_access():
    with pytest.raises(OrderOptionsDenied, match="disabled"):
        asyncio.run(read_private_order_options(None, owner_id="owner",
                                               action=SignedOrderOptions.model_validate(action())))


def test_options_total_deadline_cancels_metadata_before_additional_pages(db, monkeypatch):
    from salla_order_creation import order_options
    monkeypatch.setattr(order_options, "OPTIONS_TIMEOUT_SECONDS", 0.01)
    provider = Provider()

    async def slow(db, owner, method, path, **kwargs):
        provider.calls.append((method, path, kwargs))
        await asyncio.sleep(1)
        raise AssertionError("cancelled read must never complete")

    with pytest.raises(OrderOptionsDenied, match="deadline"):
        asyncio.run(read_private_order_options(
            db, owner_id="owner", action=SignedOrderOptions.model_validate(action()),
            enabled=True, request=slow, integration_reader=provider.integration, now=NOW,
        ))
    assert len(provider.calls) == 1
    assert db.salla_ai_order_quotes.rows == []
    assert db.salla_ai_order_intents.rows == []


def test_boolean_bank_pagination_is_not_a_verified_page(db):
    provider = Provider()
    original = provider.request

    async def bad_page(*args, **kwargs):
        value = await original(*args, **kwargs)
        if args[3] == "/payment/banks":
            value["pagination"]["current"] = True
        return value

    provider.request = bad_page
    with pytest.raises(OrderOptionsDenied, match="pagination"):
        read(db, provider)


def test_valid_scope_array_uses_actual_stored_mezan_grants(db):
    provider = Provider()
    provider.scopes = provider.scopes.split()
    assert read(db, provider)["state"] == "options_ready"


@pytest.mark.parametrize("shape", ["numbered_strings", "continuation"])
def test_destination_compatible_page_shapes_still_verify_all_pages(db, shape):
    provider = Provider()
    original = provider.request

    async def adapted(*args, **kwargs):
        value = await original(*args, **kwargs)
        if args[3] in ("/countries", "/countries/100/cities"):
            page = kwargs["params"]["page"]
            value["pagination"] = (
                {"currentPage": str(page), "totalPages": "2"}
                if shape == "numbered_strings" else
                {"current": page, "next": "https://evil.invalid/never-follow" if page == 1 else None}
            )
        return value

    provider.request = adapted
    result = read(db, provider)
    assert result["destination"]["country_id"] == 100
    assert result["destination"]["city_id"] == 200
    assert [kwargs["params"]["page"] for _, path, kwargs in provider.calls
            if path in ("/countries", "/countries/100/cities")] == [1, 2, 1, 2]
    assert all("evil.invalid" not in path for _, path, _ in provider.calls)


@pytest.mark.parametrize("pagination", [
    {"current": 1},
    {"current": 1, "next": True},
    {"currentPage": True, "totalPages": 2},
    {"currentPage": "01", "totalPages": "2"},
    {"currentPage": 1, "totalPages": 2, "current": 2},
    {"currentPage": 1, "totalPages": 101},
])
def test_destination_invalid_page_shape_stops_before_other_reads(db, pagination):
    provider = Provider()
    original = provider.request

    async def adapted(*args, **kwargs):
        value = await original(*args, **kwargs)
        value["pagination"] = pagination
        return value

    provider.request = adapted
    with pytest.raises(OrderOptionsDenied, match="pagination_unverified"):
        read(db, provider)
    assert len(provider.calls) == 1


def test_destination_changed_page_count_does_not_certify_partial_catalog(db):
    provider = Provider()
    original = provider.request

    async def adapted(*args, **kwargs):
        value = await original(*args, **kwargs)
        if args[3] == "/countries" and kwargs["params"]["page"] == 2:
            value["pagination"]["totalPages"] = 3
        return value

    provider.request = adapted
    with pytest.raises(OrderOptionsDenied, match="pagination_unverified"):
        read(db, provider)
    assert len(provider.calls) == 2


@pytest.mark.parametrize("bad", [None, 777])
def test_manual_location_requires_selected_district_when_available(bad):
    from salla_order_creation.order_options import resolve_selected_destination

    async def integration(db, owner):
        return {"status": "connected", "scope": "metadata.read"}

    async def provider(db, owner, method, path, **kwargs):
        assert method == "GET" and kwargs["params"]["per_page"] == 60
        if path == "/countries":
            return {"data": [{"id": 100, "code": "SA", "name": "Saudi Arabia"}]}
        if path == "/countries/100/cities":
            return {"country": {"id": 100}, "data": [{"id": 200, "name": "Riyadh", "country_id": 100}]}
        assert path == "/cities/200/districts"
        return {"city": {"id": 200}, "data": [{"id": 300, "name": "Al Amal"}]}

    with pytest.raises(OrderOptionsDenied, match="district_ambiguous"):
        asyncio.run(resolve_selected_destination(None, "owner", country_code="SA",
            country_id=100, city_id=200, district_id=bad, request=provider,
            integration_reader=integration))


@pytest.mark.parametrize("empty_districts", [False, True])
def test_manual_location_verified_hierarchy_and_optional_empty_districts(empty_districts):
    from salla_order_creation.order_options import (
        read_manual_country_choices, read_manual_city_choices,
        read_manual_district_choices, resolve_selected_destination,
    )
    calls = []

    async def integration(db, owner):
        assert owner == "owner"
        return {"status": "connected", "scope": "metadata.read"}

    async def provider(db, owner, method, path, **kwargs):
        assert owner == "owner" and method == "GET" and kwargs["params"]["per_page"] == 60
        calls.append((path, kwargs["params"]["page"]))
        if path == "/countries":
            return {"data": [{"id": 100, "code": "SA", "name": "Saudi Arabia", "secret": "REDACT"},
                             {"id": 101, "code": "QA", "name": "Qatar"},
                             {"id": 500, "code": "US", "name": "USA"}]}
        if path == "/countries/100/cities":
            page = kwargs["params"]["page"]
            return {"country": {"id": 100}, "data": [
                {"id": 201 if page == 1 else 200, "name": "Other" if page == 1 else "Riyadh", "country_id": 100}
            ], "pagination": {"currentPage": page, "totalPages": 2}}
        assert path == "/cities/200/districts"
        return {"city": {"id": 200}, "data": [] if empty_districts else [{"id": 300, "name": "Al Amal", "secret": "REDACT"}]}

    async def scenario():
        kw = {"request": provider, "integration_reader": integration}
        parent = {"country_code": "SA", "country_id": 100}
        countries = await read_manual_country_choices(None, "owner", **kw)
        assert countries == [{"id": 100, "code": "SA", "name": "Saudi Arabia"},
                             {"id": 101, "code": "QA", "name": "Qatar"}]
        cities = await read_manual_city_choices(None, "owner", **parent, **kw)
        assert cities[1] == {"id": 200, "country_id": 100, "name": "Riyadh"}
        districts = await read_manual_district_choices(None, "owner", **parent, city_id=200, **kw)
        assert districts == ([] if empty_districts else [{"id": 300, "city_id": 200, "name": "Al Amal"}])
        selected = await resolve_selected_destination(None, "owner", **parent, city_id=200,
            district_id=None if empty_districts else 300, **kw)
        assert selected == {"receiver_country_code": "SA", "country_id": 100,
                            "city_id": 200, "district_id": None if empty_districts else 300}
        with pytest.raises(OrderOptionsDenied):
            await read_manual_city_choices(None, "owner", country_code="SA", country_id=101, **kw)
        with pytest.raises(OrderOptionsDenied):
            await read_manual_district_choices(None, "owner", **parent, city_id=999, **kw)

    asyncio.run(scenario())
    assert ("/countries/100/cities", 2) in calls
    assert all(path in {"/countries", "/countries/100/cities", "/cities/200/districts"} for path, _ in calls)


def test_manual_district_wrong_city_context_fails_closed():
    from salla_order_creation.order_options import read_manual_district_choices

    async def integration(db, owner):
        return {"status": "connected", "scope": "metadata.read"}

    async def provider(db, owner, method, path, **kwargs):
        if path == "/countries":
            return {"data": [{"id": 100, "code": "SA", "name": "Saudi Arabia"}]}
        if path == "/countries/100/cities":
            return {"data": [{"id": 200, "name": "Riyadh", "country_id": 100}]}
        return {"city": {"id": 999}, "data": [{"id": 300, "name": "Wrong district"}]}

    with pytest.raises(OrderOptionsDenied, match="metadata_invalid"):
        asyncio.run(read_manual_district_choices(None, "owner", country_code="SA",
            country_id=100, city_id=200, request=provider, integration_reader=integration))


def test_simplified_bank_options_do_not_read_receiving_accounts(db):
    class NoBankProvider(Provider):
        async def request(self, db, owner, method, path, **kwargs):
            assert path != "/payment/banks", "no beneficiary lookup for receipt amount policy"
            return await super().request(db, owner, method, path, **kwargs)

    provider = NoBankProvider()
    out = asyncio.run(read_private_order_options(
        db, owner_id="owner", action=SignedOrderOptions.model_validate(action()),
        enabled=True, request=provider.request, integration_reader=provider.integration,
        now=NOW, bank_visible_amount_enabled=True,
    ))
    assert out["bank_receipt_policy"] == "receipt_amount_visible_v1"
    assert out["payment_methods"] == ["bank", "mada"]
    assert out["payment_bank_ids"] == out["payment_bank_choices"] == []
    assert out["read_only"] is True and out["final_total_sar"] is None
    assert all(path != "/payment/banks" for _, path, _ in provider.calls)
