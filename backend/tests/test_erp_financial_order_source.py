"""Actual complete original-source composition with synthetic loopback orders."""
import asyncio
from copy import deepcopy
from datetime import timedelta

from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI
import httpx
import pytest

from erp_order_source import financial_order_wire as wire
from erp_order_source.financial_order_service import FinancialOrderSourceService
from erp_order_source.financial_routes import make_financial_source_router
from erp_order_source.financial_service import FinancialSourceService
from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES
from test_erp_financial_order_projection import facts, PRIVATE
from test_erp_financial_order_wire import request
from test_erp_financial_source import SavedDecisions, database
from test_erp_financial_wire import CONFIG, NOW
from test_erp_order_source import loopback_provider, TOKEN


class CanonicalRows:
    def __init__(self, row):
        self.row = row
        self.calls = []

    async def read(self, owner, number):
        self.calls.append((owner, number))
        return deepcopy(self.row)


def app_for(db, provider_factory, fernet, rows):
    app, api = FastAPI(), APIRouter(prefix="/api")
    orders = FinancialOrderSourceService(db, CONFIG, clock=lambda: NOW, canonical_reader=rows,
        decrypt=lambda raw: fernet.decrypt(raw).decode(), reader_factory=provider_factory)
    events = FinancialSourceService(db, CONFIG, clock=lambda: NOW, reader=SavedDecisions([]))
    api.include_router(make_financial_source_router(events, MongoSourceMetadata(db), orders))
    app.include_router(api)
    return app


async def send(app, req=None):
    req = req or request()
    raw = wire.canonical(req)
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    headers["Content-Type"] = "application/json"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://synthetic.invalid") as client:
        return await client.post(wire.SOURCE_PATH, content=raw, headers=headers)


def scenario_setup(provider):
    row, observation = facts()
    original = deepcopy(observation["original_order"])
    provider.items = original.pop("items")
    for item in provider.items:
        item["order_id"] = 60001
    provider.header = original
    db = database()
    fernet = Fernet(Fernet.generate_key())
    db.salla_integrations.rows[0].update(access_token_encrypted=fernet.encrypt(TOKEN.encode()),
        token_revision="synthetic-original-revision", expires_at=NOW + timedelta(days=1))
    return db, fernet, CanonicalRows(row)


def test_full_original_source_and_canonical32624_are_composed_and_signed_without_exporting_private_payload(capsys, caplog):
    async def scenario(provider, factory):
        db, fernet, rows = scenario_setup(provider)
        before = deepcopy((db.users.rows, db.salla_integrations.rows, rows.row))
        response = await send(app_for(db, factory, fernet, rows))
        assert response.status_code == 200, response.text
        value = wire.verify_response(response.content, expected_request=request(),
                                      key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
        result = value["result"]
        assert result["status"] == "ready", result
        assert result["canonical"]["total_amount"] == "326.24"
        assert len(result["canonical"]["items"]) == 2
        assert result["source_proof"]["complete_items"] is True
        assert result["source_proof"]["scope"] == CONFIG.expected_scope()
        assert result["source_proof"]["original_tax_amount"] == "42.55"
        assert len(provider.requests) == 6 and all(method == "GET" for method, _ in provider.requests)
        assert rows.calls == [(CONFIG.owner_id, "60002")] * 2
        assert before == (db.users.rows, db.salla_integrations.rows, rows.row)
        assert set(db.writes) == {NONCES, RATES}
        for private in (PRIVATE, TOKEN, CONFIG.secret.hex()):
            assert private not in response.text
    with loopback_provider() as (provider, factory):
        asyncio.run(scenario(provider, factory))
    captured = capsys.readouterr()
    assert PRIVATE not in captured.out + captured.err + caplog.text


@pytest.mark.parametrize("change,expected", [("price", "canonical_changed"), ("contact", "ready"),
                                             ("total", "canonical_changed")])
def test_canonical_is_compared_before_and_after_complete_original_observation(change, expected):
    async def scenario(provider, factory):
        db, fernet, rows = scenario_setup(provider)
        def mutate():
            if change == "price":
                rows.row["products"][0]["unit_price"] = "87.96"
            elif change == "total":
                rows.row["total_amount"] = "327.24"
            else:
                rows.row.update(customer_name="changed contact", customer_mobile="invalid")
        provider.on_last_header = mutate
        response = await send(app_for(db, factory, fernet, rows))
        assert response.status_code == 200
        result = response.json()["result"]
        assert result.get("code", result["status"]) == expected
        assert expected == "ready" or "canonical" not in result
    with loopback_provider() as (provider, factory):
        asyncio.run(scenario(provider, factory))


@pytest.mark.parametrize("discounts,expected", [
    ([], "0"),
    ([{"discount": "0.75", "currency": "SAR", "title": PRIVATE, "code": PRIVATE}], "0.75"),
])
def test_complete_original_discount_array_is_signed_without_exporting_promotion_metadata(discounts, expected):
    async def scenario(provider, factory):
        db, fernet, rows = scenario_setup(provider)
        amounts = provider.header["amounts"]
        amounts.pop("discount")
        amounts["discounts"] = deepcopy(discounts)
        before = deepcopy((db.users.rows, db.salla_integrations.rows, rows.row))
        response = await send(app_for(db, factory, fernet, rows))
        assert response.status_code == 200, response.text
        value = wire.verify_response(response.content, expected_request=request(),
                                     key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
        result = value["result"]
        assert result["status"] == "ready", result
        assert result["canonical"]["discount_amount"] == expected
        assert result["canonical"]["total_amount"] == "326.24"
        assert result["source_proof"]["complete_items"] is True
        assert rows.calls == [(CONFIG.owner_id, "60002")] * 2
        assert len(provider.requests) == 6 and all(method == "GET" for method, _ in provider.requests)
        assert before == (db.users.rows, db.salla_integrations.rows, rows.row)
        assert set(db.writes) == {NONCES, RATES}
        for private in (PRIVATE, TOKEN, CONFIG.secret.hex()):
            assert private not in response.text
    with loopback_provider() as (provider, factory):
        asyncio.run(scenario(provider, factory))


def test_one_unresolved_total_conflict_does_not_block_a_different_valid_request():
    async def scenario(provider, factory):
        db, fernet, rows = scenario_setup(provider)
        rows.row["total_amount"] = "327.24"
        app = app_for(db, factory, fernet, rows)
        conflict = await send(app)
        assert conflict.status_code == 200
        assert conflict.json()["result"]["code"] == "canonical_salla_total_conflict"
        rows.row["total_amount"] = "326.24"
        provider.header_count = provider.item_count = 0
        valid = await send(app, request(2))
        assert valid.status_code == 200 and valid.json()["result"]["status"] == "ready"
    with loopback_provider() as (provider, factory):
        asyncio.run(scenario(provider, factory))


def test_changed_original_items_never_become_a_partial_ready_order():
    async def scenario(provider, factory):
        db, fernet, rows = scenario_setup(provider)
        provider.mode = "changed_items"
        response = await send(app_for(db, factory, fernet, rows))
        assert response.status_code == 503
        assert response.json() == {"detail": "erp_financial_unavailable"}
        assert '"signature"' not in response.text and PRIVATE not in response.text
    with loopback_provider() as (provider, factory):
        asyncio.run(scenario(provider, factory))


def test_canonical_bank_processing_label_only_and_original_review_unpaid_zero_are_native_consumable():
    async def scenario(provider, factory):
        db, fernet, rows = scenario_setup(provider)
        rows.row.pop("order_status_slug")
        rows.row["order_status"] = "قيد التنفيذ"
        provider.header.update(payment_method="bank_transfer", status={"slug": "under_review"})
        action = provider.header["payment_actions"]["remaining_action"]
        action["paid_amount"]["amount"] = "0.00"
        action["remaining_amount"]["amount"] = "326.24"
        response = await send(app_for(db, factory, fernet, rows))
        assert response.status_code == 200
        result = wire.verify_response(response.content, expected_request=request(),
            key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)["result"]
        assert result["status"] == "ready"
        assert result["canonical"]["order_state"] == {"code": None, "label": "قيد التنفيذ"}
        assert result["canonical"]["payment"]["paid_amount"] == "0.00"
        assert result["canonical"]["payment"]["remaining_amount"] == "326.24"
    with loopback_provider() as (provider, factory):
        asyncio.run(scenario(provider, factory))
