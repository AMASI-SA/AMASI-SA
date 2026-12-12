"""Public MCP transport, authorization and complete product read contracts."""
import copy
import json
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from mongomock_motor import AsyncMongoMockClient

from mezan_mcp import products
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.security import Principal, protected_resource_metadata

ISSUER = "https://identity.example.test/"
OWNER = "owner-products"
SID = "551234567"


def bound_owner():
    return {"schema_version": 1, "issuer": ISSUER, "subject": "product-subject", "tenant_id": OWNER,
            "actor_id": OWNER, "enabled": True, "products_read_enabled": True, "products_write_enabled": True}


@pytest_asyncio.fixture
async def h(monkeypatch):
    for env in ("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "MEZAN_MCP_FINANCE_READ_ENABLED", "MEZAN_MCP_PRODUCTS_OWNER_BINDING"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_WRITE_ENABLED", "false")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", ISSUER)
    monkeypatch.setenv("MEZAN_MCP_PUBLIC_BASE_URL", "https://store.example.test")
    monkeypatch.setenv("MEZAN_MCP_RESOURCE_URL", "https://store.example.test/api/ai/mcp")
    monkeypatch.setenv("MEZAN_MCP_METADATA_URL", "https://store.example.test/api/.well-known/oauth-protected-resource")
    state = SimpleNamespace(db=AsyncMongoMockClient().products,
                            principal=Principal("product-subject", OWNER, frozenset({"mezan:read", products.READ_SCOPE, products.WRITE_SCOPE})), calls=[])
    await state.db.users.insert_one({"id": OWNER, "role": "owner"})
    await state.db[BINDINGS].insert_one({"_id": binding_id(ISSUER, "product-subject", OWNER), **bound_owner()})
    await state.db.salla_integrations.insert_one({"user_id": OWNER, "status": "connected", "scope": "products.read_write categories.read specialoffers.read_write"})
    await state.db[products.PRODUCTS].insert_many([
        {"user_id": OWNER, "salla_product_id": SID, "mezan_product_id": "mpv2_" + SID, "name": "هودي [شتوي]", "sku": "0551234567", "barcode": "6281234567890", "status": "active", "price": 279, "weight": 0.5, "currency": "SAR", "quantity": 7, "categories": [{"id": "12", "name": "شتاء"}]},
        {"user_id": OWNER, "salla_product_id": "2", "name": "هودي مخفي", "status": "inactive", "price": 210},
        {"user_id": "other-owner", "salla_product_id": "3", "name": "هودي خاص", "status": "active", "price": 500},
    ])
    state.remote = {"id": int(SID), "name": "هودي [شتوي]", "sku": "0551234567", "price": {"amount": 279, "currency": "SAR"}, "weight": 0.5,
                    "metadata": {"title": "هودي الشتاء", "description": "قطعة دافئة"}, "status": "sale", "options": [{"id": "0551234567", "name": "المقاس", "type": "radio", "display_type": "text", "required": True,
                    "values": [{"id": str(500000000 + i), "name": str(i)} for i in range(150)]}],
                    "access_token": "secret-provider-token", "user_id": OWNER}
    state.response = None
    async def provider(db, owner, method, path, **kwargs):
        assert db is state.db and owner == OWNER
        state.calls.append((method, path, kwargs))
        assert method == "GET", "Read tool attempted a provider mutation"
        if state.response is not None:
            return copy.deepcopy(state.response)
        if path == f"/products/{SID}":
            return {"data": copy.deepcopy(state.remote)}
        if path == f"/products/{SID}/variants":
            return {"data": [{"id": "0551234567", "sku": "0551234567", "related_option_values": [551234567], "price": {"amount": 279}, "weight": .5}], "pagination": {"totalPages": 1, "total": 1}}
        if path == "/categories":
            return {"data": [{"id": 12, "name": "شتاء", "items": [{"id": 13, "name": "هودي", "parent_id": 12}]}], "pagination": {"totalPages": 2, "total": 40}}
        if path == "/specialoffers":
            return {"data": [{"id": 25, "name": "هدية", "offer_type": "buy_x_get_y", "status": "inactive"}], "pagination": {"totalPages": 1, "total": 1}}
        if path == "/specialoffers/25":
            return {"data": {"id": 25, "name": "هدية", "offer_type": "buy_x_get_y", "status": "inactive"}}
        raise AssertionError(path)
    monkeypatch.setattr("salla_integration.service.call_salla", provider)
    async def auth(_request):
        return state.principal
    app = FastAPI()
    app.include_router(make_mezan_mcp_router(state.db, auth_dependency=auth))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://store.example.test") as client:
        async def rpc(method, params=None, authenticated=True):
            return await client.post("/api/ai/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers={"Authorization": "Bearer fixture"} if authenticated else {})
        async def call(name, arguments=None, authenticated=True):
            return (await rpc("tools/call", {"name": name, "arguments": arguments or {}}, authenticated)).json()
        state.rpc, state.call = rpc, call
        yield state


def payload(result):
    assert not result.get("result", {}).get("isError"), result
    return result["result"]["structuredContent"]


@pytest.mark.asyncio
async def test_read_catalog_opt_in_and_legacy_unchanged(h, monkeypatch):
    rows = (await h.rpc("tools/list")).json()["result"]["tools"]
    added = [r for r in rows if r["name"] in products.NAMES]
    assert len(added) == 7
    assert all(r["annotations"]["readOnlyHint"] for r in added)
    assert all(products.READ_SCOPE in r["securitySchemes"][0]["scopes"] for r in added)
    assert products.READ_SCOPE in protected_resource_metadata()["scopes_supported"]
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_READ_ENABLED", "false")
    assert len((await h.rpc("tools/list")).json()["result"]["tools"]) == 8
    assert products.READ_SCOPE not in protected_resource_metadata()["scopes_supported"]
    assert "error" in await h.call("mezan_search_products")
    assert not h.calls


@pytest.mark.asyncio
async def test_product_search_is_literal_tenant_scoped_and_paginated(h):
    first = payload(await h.call("mezan_search_products", {"query": "هودي", "limit": 1}))
    assert first["matches_total"] == 2 and first["next_offset"] == 1 and first["complete"] is False
    second = payload(await h.call("mezan_search_products", {"query": "هودي", "limit": 1, "offset": 1}))
    assert second["complete"] is True and second["next_offset"] is None
    literal = payload(await h.call("mezan_search_products", {"query": "[شتوي]"}))
    assert literal["matches_total"] == 1
    assert literal["items"][0]["sku"] == "0551234567"
    assert payload(await h.call("mezan_search_products", {"query": ".*"}))["matches_total"] == 0
    assert payload(await h.call("mezan_search_products", {"status": "hidden"}))["matches_total"] == 1
    assert payload(await h.call("mezan_search_products", {"category_id": "12"}))["matches_total"] == 1
    assert not h.calls


@pytest.mark.asyncio
async def test_full_product_preserves_deep_options_and_identity_without_secrets(h):
    data = payload(await h.call("mezan_get_product", {"product_id": SID, "source": "salla"}))
    assert data["product"]["sku"] == "0551234567"
    option = data["product"]["options"][0]
    assert option["id"] == "0551234567" and len(option["values"]) == 150
    assert data["details_complete"] is True and data["embedded_variants_complete"] is False
    assert data["product"]["weight"] == .5
    encoded = json.dumps(data)
    assert "access_token" not in encoded and "secret-provider-token" not in encoded and "user_id" not in encoded
    assert h.calls[0][0] == "GET"


@pytest.mark.asyncio
async def test_saved_product_reports_missing_details_without_provider_refresh(h):
    data = payload(await h.call("mezan_get_product", {"product_id": SID}))
    assert data["details_complete"] is False and data["source"] == "mezan_saved_catalogue"
    assert not h.calls


@pytest.mark.asyncio
async def test_cannot_read_other_store_product_or_invented_product(h):
    for pid in ("3", "999"):
        result = await h.call("mezan_get_product", {"product_id": pid, "source": "salla"})
        assert result["result"]["isError"] and result["result"]["structuredContent"]["error"] == "products_mcp_product_not_found"
    assert not h.calls


@pytest.mark.asyncio
async def test_live_provider_identity_checked(h):
    h.remote["id"] = 42
    result = await h.call("mezan_get_product", {"product_id": SID, "source": "salla"})
    assert result["result"]["structuredContent"]["error"] == "products_mcp_provider_identity_mismatch"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing_scope", "missing_binding", "disabled_binding", "read_revoked", "wrong_tenant", "wrong_actor", "disabled_owner", "deleted_owner", "staff_owner"])
async def test_authorization_denied_before_any_provider_call(h, failure):
    if failure == "missing_scope":
        h.principal = Principal(h.principal.subject, OWNER, frozenset({"mezan:read"}))
    elif failure == "wrong_tenant":
        h.principal = Principal(h.principal.subject, "another-owner", h.principal.scopes)
    elif failure == "missing_binding":
        await h.db[BINDINGS].delete_many({})
    elif failure in {"disabled_binding", "read_revoked", "wrong_actor"}:
        update = {"disabled_binding": {"enabled": False}, "read_revoked": {"products_read_enabled": False}, "wrong_actor": {"actor_id": "other-owner"}}[failure]
        await h.db[BINDINGS].update_many({}, {"$set": update})
    else:
        update = {"disabled_owner": {"disabled": True}, "deleted_owner": {"deleted_at": "yesterday"}, "staff_owner": {"role": "staff"}}[failure]
        await h.db.users.update_many({}, {"$set": update})
    result = await h.call("mezan_get_product", {"product_id": SID, "source": "salla"})
    assert result["result"]["isError"]
    if failure == "missing_scope":
        challenge = result["result"]["_meta"]["mcp/www_authenticate"][0]
        assert products.READ_SCOPE in challenge and "insufficient_scope" in challenge
    assert not h.calls


@pytest.mark.asyncio
async def test_missing_token_gets_oauth_without_reading_products(h):
    result = await h.call("mezan_search_products", authenticated=False)
    assert "mcp/www_authenticate" in result["result"]["_meta"]
    assert not h.calls


@pytest.mark.asyncio
async def test_operator_mapping_does_not_override_revocation(h, monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_OWNER_BINDING", json.dumps(bound_owner()))
    await h.db[BINDINGS].delete_many({})
    assert payload(await h.call("mezan_search_products"))["matches_total"] == 2
    await h.db[BINDINGS].insert_one({"_id": binding_id(ISSUER, "product-subject", OWNER), **bound_owner(), "enabled": False})
    assert (await h.call("mezan_search_products"))["result"]["isError"]


@pytest.mark.asyncio
async def test_categories_and_variants_keep_explicit_pagination(h):
    categories = payload(await h.call("mezan_product_categories"))
    assert categories["next_page"] == 2 and categories["complete"] is False
    assert categories["items"][0]["items"][0]["parent_id"] == 12
    variants = payload(await h.call("mezan_product_variants", {"product_id": SID}))
    assert variants["complete"] is True and variants["items"][0]["sku"] == "0551234567"
    assert variants["items"][0]["related_option_values"] == [551234567]


@pytest.mark.asyncio
async def test_offers_require_correct_provider_scope(h):
    assert payload(await h.call("mezan_product_offers"))["items"][0]["id"] == 25
    assert payload(await h.call("mezan_product_offers", {"offer_id": "25"}))["offer"]["id"] == 25
    count = len(h.calls)
    await h.db.salla_integrations.update_one({"user_id": OWNER}, {"$set": {"scope": "products.read_write"}})
    assert (await h.call("mezan_product_offers"))["result"]["isError"]
    assert len(h.calls) == count


def test_output_limits_are_errors_instead_of_silent_truncation():
    assert len(products.safe_output({"options": list(range(150))})["options"]) == 150
    with pytest.raises(HTTPException):
        products.safe_output({"options": list(range(2001))})
    assert products.safe_output({"rand_token": "secret", "sku": "0551234567"}) == {"sku": "0551234567"}


def test_full_page_without_pagination_is_not_declared_complete():
    result = products.provider_page({"data": [{"id": 1}]}, page=1, limit=1)
    assert result["complete"] is False and result["next_page"] == 2 and result["pagination_verified"] is False


def test_condition_identifiers_and_current_media_survive_read_projection():
    value = products.safe_output({"visibility_condition_option": "512345678", "visibility_condition_value": "598765432"})
    assert value == {"visibility_condition_option": "512345678", "visibility_condition_value": "598765432"}
    row = {"details_loaded": True, "details_synced_at": "2026-12-12T10:00:00Z", "images": [{"id": "2", "url": "https://cdn.example.com/new.jpg"}],
           "raw_salla_details": {"images": [{"id": "1", "url": "https://cdn.example.com/old.jpg"}]}}
    assert products.public_product(row)["images"][0]["id"] == "2"
    assert products.public_product({"promotion": {"sub_title": "نص الهدية"}})["short_description"] == "نص الهدية"


def test_newer_content_wins_over_old_details():
    row = {"details_loaded": True, "details_synced_at": "2026-12-12T10:00:00Z", "last_control_center_publish_at": "2026-12-12T11:00:00Z",
           "options": [{"id": "1", "name": "New"}], "raw_salla_details": {"options": [{"id": "1", "name": "Old"}]}}
    assert products.public_product(row)["options"][0]["name"] == "New"
    assert not products.details_current(row)


@pytest.mark.parametrize("patch", [{"price": True}, {"weight": True}, {"category_ids": [True]}, {"quantity": 5}])
def test_creation_rejects_boolean_numbers_and_ignored_stock_fields(patch):
    from mezan_mcp.products_contract import Preview
    with pytest.raises(ValueError):
        Preview.model_validate({"action": "create", "idempotency_key": "invalid", "product": {"name": "هودي", "sku": "H-1", "price": 279, **patch}})


@pytest.mark.parametrize("url", ["https://localhost/photo.jpg", "https://127.0.0.1/photo.jpg", "https://user:password@cdn.example.com/photo.jpg", "https://private.local/photo.jpg", "http://cdn.example.com/photo.jpg"])
def test_creation_requires_public_https_images(url):
    from mezan_mcp.products_contract import Preview
    with pytest.raises(ValueError):
        Preview.model_validate({"action": "create", "idempotency_key": "invalid", "product": {"name": "هودي", "sku": "H-1", "price": 279, "image_urls": [url]}})


def test_native_brand_alias_uses_documented_provider_field():
    from product_control_center_routes import _salla_payload
    payload = _salla_payload({"brand": 123})
    assert payload["brand_id"] == 123 and "brand" not in payload


@pytest.mark.parametrize("value", [{}, {"title": None}, {"title": "Valid", "description": None}])
def test_empty_or_null_seo_is_rejected_before_native_draft(value):
    from mezan_mcp.products_contract import ContentChanges
    with pytest.raises(ValueError):
        ContentChanges.model_validate({"seo": value})


def test_provider_option_projection_supersedes_old_detailed_snapshot():
    row = {"details_loaded": True, "details_synced_at": "2026-12-12T10:00:00Z",
           "options": [{"id": "1", "name": "New"}], "raw_salla_details": {"options": [{"id": "1", "name": "Old"}]},
           "mcp_product_projection": {"observed_at": "2026-12-12T11:00:00Z", "sections": ["options"]}}
    assert products.public_product(row)["options"][0]["name"] == "New"
    assert not products.details_current(row)
