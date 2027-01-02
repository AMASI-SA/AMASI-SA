"""Public HTTP acceptance for the isolated marketplace workspace.

Uses the real page-grant policy and router; all identities and storage are local
synthetic fixtures. Provider clients and operational stores are never involved.
"""
from copy import deepcopy
from pathlib import Path
import sys

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import PyMongoError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marketplace_hub.contract import CHANNELS
from marketplace_hub.routes import make_marketplace_hub_router
from marketplace_hub.store import ACCOUNTS, MAPPINGS, ORDERS, STAGING_COLLECTIONS, StagingStore
from web_page_access import enforce_web_catalog_access

pytestmark = pytest.mark.asyncio
BASE = "/api/marketplace-hub"
OWNER = {"id": "synthetic-owner-a", "role": "owner", "is_active": True}
OTHER_OWNER = {"id": "synthetic-owner-b", "role": "owner", "is_active": True}


def employee(mode="read", **changes):
    row = {
        "id": "synthetic-employee", "role": "employee", "created_by": OWNER["id"],
        "is_active": True,
        "web_page_access": {"owner_id": OWNER["id"], "grants": [{"id": "marketplace.hub", "mode": mode}]},
    }
    row.update(changes)
    return row


@pytest_asyncio.fixture
async def workspace():
    db = AsyncMongoMockClient()["synthetic_marketplace_http"]
    await db.users.insert_many([deepcopy(OWNER), deepcopy(OTHER_OWNER)])
    app = FastAPI()
    app.state.actor = deepcopy(OWNER)

    async def current_user():
        if app.state.actor is None:
            raise HTTPException(401, detail="Authentication required")
        return deepcopy(app.state.actor)

    @app.middleware("http")
    async def page_policy(request: Request, call_next):
        actor = app.state.actor
        if actor is not None:
            try:
                enforce_web_catalog_access(actor, request.url.path, request.method, request.query_params)
            except HTTPException as error:
                return JSONResponse({"detail": error.detail}, status_code=error.status_code)
        return await call_next(request)

    app.include_router(make_marketplace_hub_router(db, current_user), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic.test") as client:
        yield app, db, client


async def register(client, channel="amazon_sa", seller="synthetic-seller"):
    return await client.post(f"{BASE}/accounts", json={
        "channel": channel, "seller_id": seller, "display_name": "حساب اصطناعي",
    })


async def demo(client, channel="amazon_sa", scenario="baseline", seller="synthetic-seller"):
    return await client.post(f"{BASE}/demo", json={
        "channel": channel, "seller_id": seller, "scenario": scenario,
    })


async def test_owner_can_open_empty_workspace_without_claiming_live_zero(workspace):
    _, db, client = workspace
    response = await client.get(f"{BASE}/overview")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    body = response.json()
    assert body["can_manage"] is True
    assert body["synthetic"] is True and body["live_enabled"] is False
    assert body["orders"] == [] and body["accounts"] == []
    assert {row["channel"] for row in body["channels"]} == {*CHANNELS, "salla"}
    for row in body["channels"]:
        assert row["products_count"] is None
        assert row["orders_count"] is None
        assert row["staged_orders_count"] == 0
    assert next(row for row in body["channels"] if row["channel"] == "salla")["connection_status"] == "not_inspected"
    assert set(await db.list_collection_names()) <= {*STAGING_COLLECTIONS, "users"}


async def test_unauthenticated_requests_are_denied(workspace):
    app, _, client = workspace
    app.state.actor = None
    assert (await client.get(f"{BASE}/overview")).status_code == 401
    assert (await register(client)).status_code == 401


@pytest.mark.parametrize("actor", [
    {},
    {"id": "synthetic-employee", "role": "employee"},
    {"id": "synthetic-admin", "role": "admin", "is_owner": True},
    employee(is_owner=True),
    employee(disabled=True),
    employee(is_active=False),
    employee(deleted_at="2026-12-30T00:00:00Z"),
    employee(created_by=OTHER_OWNER["id"]),
    employee(role="store_driver"),
    employee(_session_client="amasi_mobile"),
])
async def test_unbound_disabled_and_forged_owner_actors_cannot_open_or_write(workspace, actor):
    app, db, client = workspace
    app.state.actor = deepcopy(actor)
    assert (await client.get(f"{BASE}/overview")).status_code == 403
    assert (await register(client)).status_code == 403
    assert await db[ACCOUNTS].count_documents({}) == 0


async def test_explicit_read_grant_opens_owner_workspace_but_denies_all_writes(workspace):
    app, db, client = workspace
    assert (await register(client)).status_code == 200
    assert (await demo(client)).status_code == 200
    app.state.actor = employee("read")
    response = await client.get(f"{BASE}/overview")
    assert response.status_code == 200
    assert response.json()["can_manage"] is False
    assert len(response.json()["orders"]) == 1
    assert (await client.get(f"{BASE}/orders")).status_code == 200
    assert (await register(client, seller="synthetic-new")).status_code == 403
    assert (await demo(client)).status_code == 403
    assert (await client.post(f"{BASE}/mappings", json={
        "channel": "amazon_sa", "seller_id": "synthetic-seller", "seller_sku": "synthetic-sku",
        "mezan_product_id": "synthetic-product",
    })).status_code == 403
    assert await db[ACCOUNTS].count_documents({}) == 1
    assert await db[MAPPINGS].count_documents({}) == 0


async def test_write_grant_is_bound_to_its_persisted_owner(workspace):
    app, db, client = workspace
    app.state.actor = employee("write")
    assert (await register(client)).status_code == 200
    response = await demo(client)
    assert response.status_code == 200
    assert response.json()["can_manage"] is True
    assert (await db[ACCOUNTS].find_one({}))["owner_id"] == OWNER["id"]
    assert (await db[ORDERS].find_one({}))["owner_id"] == OWNER["id"]
    app.state.actor = deepcopy(OTHER_OWNER)
    other = (await client.get(f"{BASE}/overview")).json()
    assert other["accounts"] == [] and other["orders"] == []


@pytest.mark.parametrize("change", [{"disabled": True}, {"is_active": False}, {"deleted_at": "synthetic-deletion"}])
async def test_employee_cannot_use_a_disabled_or_deleted_owner(workspace, change):
    app, db, client = workspace
    await db.users.update_one({"id": OWNER["id"]}, {"$set": change})
    app.state.actor = employee("write")
    assert (await client.get(f"{BASE}/overview")).status_code == 403
    assert (await register(client)).status_code == 403


async def test_cross_owner_queries_and_body_cannot_select_foreign_accounts(workspace):
    app, db, client = workspace
    assert (await register(client)).status_code == 200
    original = await demo(client)
    assert original.status_code == 200
    app.state.actor = deepcopy(OTHER_OWNER)
    response = await client.get(f"{BASE}/orders", params={
        "owner_id": OWNER["id"], "seller_id": "synthetic-seller", "channel": "amazon_sa",
    })
    assert response.status_code == 200 and response.json()["orders"] == []
    assert (await demo(client)).json()["detail"]["code"] == "staging_account_required"
    injected = await client.post(f"{BASE}/accounts", json={
        "channel": "amazon_sa", "seller_id": "synthetic-seller", "display_name": "حساب اصطناعي",
        "owner_id": OWNER["id"],
    })
    assert injected.status_code == 422
    assert await db[ACCOUNTS].count_documents({}) == 1
    assert (await register(client)).status_code == 200
    assert (await demo(client)).status_code == 200
    assert await db[ORDERS].count_documents({}) == 2
    assert len((await client.get(f"{BASE}/orders")).json()["orders"]) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_each_channel_fixture_reaches_http_order_line_and_replay_is_idempotent(workspace, channel):
    _, db, client = workspace
    account = await register(client, channel)
    assert account.status_code == 200
    assert account.json()["connection_status"] == "disconnected"
    assert account.json()["live_enabled"] is False
    first = await demo(client, channel)
    assert first.status_code == 200
    body = first.json()
    assert body["outcomes"] == ["inserted"]
    assert "no_live_provider_evidence" in body["simulation_scope"]
    order = body["orders"][0]
    assert order["channel"] == channel and order["synthetic"] is True
    assert order["lines"][0]["options"] == [{"name": "اللون", "value": "أزرق"}]
    assert order["lines"][0]["mapping_status"] == "unmatched"
    second = await demo(client, channel)
    assert second.status_code == 200 and second.json()["outcomes"] == ["duplicate"]
    assert len(second.json()["orders"]) == 1
    assert len(second.json()["orders"][0]["lines"]) == 1
    assert await db[ORDERS].count_documents({}) == 1
    filtered = await client.get(f"{BASE}/orders", params={"channel": channel, "seller_id": "synthetic-seller"})
    assert filtered.status_code == 200 and filtered.json()["orders"] == second.json()["orders"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_then_old_snapshot_remains_cancelled_at_http_boundary(workspace, channel):
    _, _, client = workspace
    assert (await register(client, channel)).status_code == 200
    result = await demo(client, channel, "stale_after_cancel")
    assert result.status_code == 200
    assert result.json()["outcomes"] == ["inserted", "updated", "stale"]
    order = result.json()["orders"][0]
    assert order["status"] == "cancelled"
    assert all(line["cancelled_quantity"] == line["quantity"] for line in order["lines"])


async def test_exact_variant_listing_mapping_is_exposed_without_mutating_product(workspace):
    _, db, client = workspace
    assert (await register(client, "noon_ksa")).status_code == 200
    original = await demo(client, "noon_ksa")
    line = original.json()["orders"][0]["lines"][0]
    mapping = {
        "channel": "noon_ksa", "seller_id": "synthetic-seller", "seller_sku": line["seller_sku"],
        "variant_id": line["variant_id"], "listing_id": line["listing_id"],
        "mezan_product_id": "synthetic-internal-product", "mezan_variant_id": "synthetic-internal-blue",
        "components": [{"component_sku": "synthetic-component", "units": 2}],
    }
    assert (await client.post(f"{BASE}/mappings", json=mapping)).status_code == 200
    orders = (await client.get(f"{BASE}/orders")).json()["orders"]
    assert orders[0]["lines"][0]["mapping_status"] == "matched"
    assert orders[0]["lines"][0]["mapping"]["mezan_variant_id"] == "synthetic-internal-blue"
    assert set(await db.list_collection_names()) <= {*STAGING_COLLECTIONS, "users"}


@pytest.mark.parametrize("field", ["api_key", "api_secret", "access_token", "refresh_token", "private_key", "live_enabled", "provider_payload"])
async def test_account_route_refuses_credentials_and_live_controls(workspace, field):
    _, db, client = workspace
    response = await client.post(f"{BASE}/accounts", json={
        "channel": "amazon_sa", "seller_id": "synthetic-seller", "display_name": "حساب اصطناعي",
        field: "synthetic-forbidden-value",
    })
    assert response.status_code == 422
    assert await db[ACCOUNTS].count_documents({}) == 0


@pytest.mark.parametrize("path", ["connect", "sync", "webhook", "ingest", "publish", "stock", "financial", "advertising"])
async def test_live_and_raw_event_routes_do_not_exist(workspace, path):
    _, _, client = workspace
    assert (await client.post(f"{BASE}/{path}", json={})).status_code == 404


async def test_fixed_contract_errors_do_not_echo_user_input(workspace):
    _, _, client = workspace
    assert (await register(client)).status_code == 200
    response = await demo(client, scenario="synthetic-sensitive-unsupported")
    assert response.status_code == 400
    assert response.json() == {"detail": {"code": "unsupported_scenario"}}
    assert "sensitive" not in response.text


async def test_storage_errors_are_sanitized_and_retryable(workspace, monkeypatch):
    _, db, client = workspace

    async def unavailable(*args, **kwargs):
        raise PyMongoError("synthetic-sensitive-storage-detail")

    # mongomock_motor returns a fresh wrapper per collection lookup. Inject at
    # the store initialization boundary so the actual router catches the error.
    monkeypatch.setattr(StagingStore, "initialize", unavailable)
    response = await client.get(f"{BASE}/overview")
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "2"
    assert response.json() == {"detail": {"code": "marketplace_staging_unavailable"}}
    assert "sensitive" not in response.text


async def test_full_http_scenarios_leave_salla_stock_orders_and_accounting_untouched(workspace):
    _, db, client = workspace
    protected = ("orders", "orders_v2", "reservations", "inventory", "salla_tokens", "journal_entries", "erp_outbox", "qoyod_invoices")
    for name in protected:
        await db[name].insert_one({"_id": "synthetic-sentinel", "value": "unchanged"})
    before = {name: await db[name].find({}).to_list(length=10) for name in protected}
    for channel in CHANNELS:
        assert (await register(client, channel)).status_code == 200
        for scenario in ("baseline", "shared_component", "split_shipment", "partial_return", "stale_after_cancel", "unmatched_variant", "unknown_status"):
            result = await demo(client, channel, scenario)
            assert result.status_code == 200
            assert result.json()["component_preview"]["stock_effect"] is False
            assert result.json()["live_enabled"] is False
    after = {name: await db[name].find({}).to_list(length=10) for name in protected}
    assert after == before
    assert set(await db.list_collection_names()) == {*protected, *STAGING_COLLECTIONS, "users"}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_review_is_visible_and_only_write_grant_can_record_a_persisted_decision(workspace, channel):
    app, db, client = workspace
    assert (await register(client, channel)).status_code == 200
    result = await demo(client, channel, "state_conflict")
    assert result.status_code == 200
    order = result.json()["orders"][0]
    assert order["review_required"] and order["status"] == "confirmed"
    assert result.json()["component_preview"]["excluded_conflicted_orders"] == 1
    payload = {"channel": channel, "seller_id": order["seller_id"], "external_order_id": order["external_order_id"],
               "event_id": order["conflicts"][0]["event_id"], "expected_revision": order["revision"],
               "decision": "retain_confirmed", "note": "مراجعة اصطناعية موثقة لرفض التراجع غير المثبت"}
    app.state.actor = employee("read")
    assert (await client.get(f"{BASE}/overview")).json()["orders"][0]["review_required"] is True
    assert (await client.post(f"{BASE}/reviews/resolve", json=payload)).status_code == 403
    app.state.actor = employee("write")
    stale = await client.post(f"{BASE}/reviews/resolve", json={**payload, "expected_revision": order["revision"] + 1})
    assert stale.status_code == 409
    accepted = await client.post(f"{BASE}/reviews/resolve", json=payload)
    assert accepted.status_code == 200 and accepted.json()["outcome"] == "resolved"
    reviewed = accepted.json()["order"]
    assert reviewed["review_required"] is False and reviewed["status"] == "confirmed"
    assert reviewed["conflicts"][0]["resolution"]["reviewed_by"] == "synthetic-employee"
    assert (await client.post(f"{BASE}/reviews/resolve", json=payload)).json()["outcome"] == "resolution_duplicate"
    replay = await demo(client, channel, "state_conflict")
    assert replay.json()["orders"][0]["review_required"] is False
    assert set(await db.list_collection_names()) <= {*STAGING_COLLECTIONS, "users"}


@pytest.mark.parametrize("change", [{"decision": "accept_candidate"}, {"note": " "}, {"expected_revision": True}])
async def test_review_rejects_unproved_candidate_acceptance_missing_reason_and_fake_revision(workspace, change):
    _, _, client = workspace
    assert (await register(client)).status_code == 200
    order = (await demo(client, scenario="state_conflict")).json()["orders"][0]
    payload = {"channel": "amazon_sa", "seller_id": order["seller_id"], "external_order_id": order["external_order_id"],
               "event_id": order["conflicts"][0]["event_id"], "expected_revision": order["revision"],
               "decision": "retain_confirmed", "note": "مراجعة اصطناعية موثقة"}
    response = await client.post(f"{BASE}/reviews/resolve", json={**payload, **change})
    assert response.status_code == 422
    assert (await client.get(f"{BASE}/overview")).json()["orders"][0]["review_required"] is True
