"""Exercise the authenticated MCP request all the way through native products."""
import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from jsonschema import Draft202012Validator

from tests.test_mezan_mcp_products_write import h as native_h, hoodie, OWNER, seed
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.products import READ_SCOPE, WRITE_SCOPE
from mezan_mcp.security import Principal


@pytest_asyncio.fixture
async def gateway(native_h, monkeypatch):
    db, provider = native_h
    issuer = "https://identity.example.test/"
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", issuer)
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_WRITE_ENABLED", "true")
    for setting in ("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED", "MEZAN_MCP_FINANCE_READ_ENABLED", "MEZAN_MCP_PRODUCTS_OWNER_BINDING"):
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setattr("salla_integration.service.call_salla", provider.call)
    await db[BINDINGS].insert_one({"_id": binding_id(issuer, "subject", OWNER["id"]), "issuer": issuer,
        "subject": "subject", "tenant_id": OWNER["id"], "actor_id": OWNER["id"], "enabled": True,
        "products_read_enabled": True, "products_write_enabled": True})
    async def auth(_request):
        return Principal("subject", OWNER["id"], frozenset({"mezan:read", READ_SCOPE, WRITE_SCOPE}))
    app = FastAPI()
    app.include_router(make_mezan_mcp_router(db, auth_dependency=auth))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://store.example.test") as client:
        async def rpc(method, params=None):
            response = await client.post("/api/ai/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers={"Authorization": "Bearer test-only"})
            return response.json()
        async def call(name, args):
            result = await rpc("tools/call", {"name": name, "arguments": args})
            return result["result"]
        yield db, provider, rpc, call


@pytest.mark.asyncio
async def test_tool_schema_complete_hoodie_publication_and_repeat(gateway):
    db, provider, rpc, call = gateway
    descriptors = (await rpc("tools/list"))["result"]["tools"]
    by_name = {t["name"]: t for t in descriptors}
    assert len(descriptors) == 22
    tool = by_name["mezan_product_preview"]
    Draft202012Validator.check_schema(tool["inputSchema"])
    Draft202012Validator(tool["inputSchema"]).validate(hoodie())
    assert tool["annotations"]["readOnlyHint"] is False
    assert by_name["mezan_product_execute"]["annotations"]["destructiveHint"] is True
    prepared = await call("mezan_product_preview", hoodie())
    assert prepared["isError"] is False, prepared
    plan = prepared["structuredContent"]
    assert plan["status"] == "ready" and len(plan["confirmation_digest"]) == 64
    assert not provider.writes
    args = {key: plan[key] for key in ("proposal_id", "confirmation_digest")}
    execution = await call("mezan_product_execute", args)
    assert execution["isError"] is False, execution
    assert execution["structuredContent"]["verified"] is True, execution
    count = len(provider.writes)
    repeat = await call("mezan_product_execute", args)
    assert repeat["structuredContent"]["verified"] and len(provider.writes) == count
    live = await call("mezan_get_product", {"product_id": "700", "source": "salla"})
    assert live["structuredContent"]["product"]["weight"] == .5
    assert live["structuredContent"]["product"]["status"] == "hidden"
    assert "user_id" not in str(execution["structuredContent"])



@pytest.mark.asyncio
async def test_flat_option_values_preview_is_valid_and_never_mutates_salla(gateway, monkeypatch):
    db, provider, rpc, call = gateway
    monkeypatch.setattr("mezan_mcp.products_provider.call_salla", provider.call)
    await seed(db, provider)
    provider.products["123"]["options"] = [{
        "id": 300, "name": "المقاس", "type": "radio", "required": True,
        "display_type": "text", "values": [{"id": 400, "name": "S", "price": 0},
                                           {"id": 401, "name": "M", "price": 0}],
    }]
    by_name = {tool["name"]: tool for tool in (await rpc("tools/list"))["result"]["tools"]}
    item = by_name["mezan_product_option_values_preview"]
    Draft202012Validator.check_schema(item["inputSchema"])
    args = {"product_id": "123", "option_id": "300",
            "value_names": ["6–9 أشهر", "سنة", "12 سنة"],
            "idempotency_key": "sizes_product_123_v1"}
    Draft202012Validator(item["inputSchema"]).validate(args)
    assert item["annotations"]["readOnlyHint"] is False
    assert item["annotations"]["destructiveHint"] is False
    prepared = await call("mezan_product_option_values_preview", args)
    assert prepared["isError"] is False, prepared
    plan = prepared["structuredContent"]
    assert plan["status"] == "ready" and plan["effects"]["replaces_option_values"] is True
    assert plan["planned"]["kind"] == "option_update"
    assert plan["planned"]["product_id"] == "123" and plan["planned"]["option_id"] == "300"
    assert [v["name"] for v in plan["planned"]["changes"]["values"]] == args["value_names"]
    assert plan["provider_write_attempted"] is False
    assert [v["name"] for v in provider.products["123"]["options"][0]["values"]] == ["S", "M"]
    assert not provider.writes
    repeat = await call("mezan_product_option_values_preview", args)
    assert repeat["structuredContent"]["proposal_id"] == plan["proposal_id"]
    assert not provider.writes
    invalid = {**args, "value_names": ["6–9 أشهر", " 6–9 أشهر "] ,
               "idempotency_key": "sizes_product_123_bad"}
    rejected = await call("mezan_product_option_values_preview", invalid)
    assert rejected["isError"] is True
    assert not provider.writes


def test_flat_option_values_adapter_rejects_missing_ids_and_coerced_values():
    from pydantic import ValidationError
    from mezan_mcp.products_contract import OptionValuesPreview
    base = {"product_id": "123", "option_id": "300",
            "value_names": [" 6–9 أشهر ", "12 سنة"],
            "idempotency_key": "sizes_product_123_v1"}
    mapped = OptionValuesPreview.model_validate(base).to_preview()
    assert mapped == {"action": "provider", "idempotency_key": base["idempotency_key"],
                      "operation": {"kind": "option_update", "product_id": "123", "option_id": "300",
                                    "changes": {"values": [{"name": "6–9 أشهر"}, {"name": "12 سنة"}]}}}
    for extra in ({"product_id": 123}, {"option_id": "0"}, {"value_names": [6, 9]},
                  {"value_names": ["6–9 أشهر", " 6–9 أشهر "]},
                  {"value_names": ["  "]}, {"action": "provider"}):
        with pytest.raises(ValidationError):
            OptionValuesPreview.model_validate({**base, **extra})


@pytest.mark.asyncio
async def test_manage_existing_product_option_create_update_delete_preview(gateway, monkeypatch):
    db, provider, rpc, call = gateway
    await seed(db, provider)
    monkeypatch.setattr("mezan_mcp.products_provider.call_salla", provider.call)
    provider.products["123"]["options"] = [{
        "id": 300, "name": "المقاس", "type": "radio", "required": True,
        "display_type": "text", "values": [{"id": 301, "name": "S", "price": 0},
                                          {"id": 302, "name": "M", "price": 0}],
    }]
    tools = {item["name"]: item for item in (await rpc("tools/list"))["result"]["tools"]}
    tool = tools["mezan_product_option_manage_preview"]
    Draft202012Validator.check_schema(tool["inputSchema"])
    assert tool["annotations"]["readOnlyHint"] is False
    assert tool["annotations"]["destructiveHint"] is False

    requests = (
        {"mode": "create", "product_id": "123", "option_name": "تغليف هدية",
         "value_names": ["بدون", "بكج هدية"], "required": False,
         "idempotency_key": "option_create_test_1"},
        {"mode": "update", "product_id": "123", "option_id": "300",
         "option_name": "المقاس بالعمر", "value_names": ["6-9 أشهر", "12 سنة"],
         "idempotency_key": "option_update_test_1"},
        {"mode": "delete", "product_id": "123", "option_id": "300",
         "idempotency_key": "option_delete_test_1"},
    )
    for request in requests:
        Draft202012Validator(tool["inputSchema"]).validate(request)
        first = await call("mezan_product_option_manage_preview", request)
        assert first["isError"] is False, first
        preview = first["structuredContent"]
        assert preview["status"] == "ready" and not preview["provider_write_attempted"]
        assert preview["planned"]["kind"] == "option_" + request["mode"]
        assert preview["planned"]["product_id"] == "123"
        if request["mode"] == "create":
            assert preview["planned"]["option"]["name"] == "تغليف هدية"
        elif request["mode"] == "update":
            assert preview["effects"]["replaces_option_values"] is True
        else:
            assert preview["effects"]["removes_option_and_variants"] is True
        repeat = await call("mezan_product_option_manage_preview", request)
        assert repeat["structuredContent"]["proposal_id"] == preview["proposal_id"]
        assert not provider.writes
    assert [v["name"] for v in provider.products["123"]["options"][0]["values"]] == ["S", "M"]


def test_option_management_adapter_validates_mode_values_and_prices():
    from pydantic import ValidationError
    from mezan_mcp.products_contract import OptionManagementPreview
    common = {"product_id": "123", "idempotency_key": "option_manage_test"}
    create = {"mode": "create", **common, "option_name": "تغليف",
              "value_names": ["عادي", "بكج"], "value_prices": [0.0, 25.0]}
    result = OptionManagementPreview.model_validate(create).to_preview()
    assert result == {"action": "provider", "idempotency_key": "option_manage_test",
                      "operation": {"kind": "option_create", "product_id": "123",
                                    "option": {"name": "تغليف", "values": [
                                        {"name": "عادي", "price": 0.0},
                                        {"name": "بكج", "price": 25.0}]}}}
    rename = OptionManagementPreview.model_validate(
        {"mode": "update", **common, "option_id": "300", "option_name": "المقاس بالعمر"})
    assert rename.to_preview()["operation"]["changes"] == {"name": "المقاس بالعمر"}
    remove = OptionManagementPreview.model_validate(
        {"mode": "delete", **common, "option_id": "300"})
    assert remove.to_preview()["operation"] == {
        "kind": "option_delete", "product_id": "123", "option_id": "300"}
    invalid = (
        {"mode": "create", **common, "option_name": "تغليف"},
        {"mode": "create", **common, "option_id": "300", "option_name": "تغليف", "value_names": ["نعم"]},
        {"mode": "create", **common, "option_name": "تغليف", "value_names": ["x", "x"]},
        {"mode": "create", **common, "option_name": "تغليف", "value_names": ["x"], "value_prices": [1.0, 2.0]},
        {"mode": "update", **common, "option_id": "300"},
        {"mode": "update", **common, "option_name": "مقاس"},
        {"mode": "delete", **common, "option_id": "300", "option_name": "حذف"},
        {"mode": "delete", **common, "option_id": "300", "value_names": ["x"]},
        {"mode": "delete", **common, "option_id": "300", "required": False},
        {"mode": "delete", **common, "option_id": "300", "unexpected": True},
        {"mode": "create", **common, "option_name": "x", "value_names": ["yes"], "value_prices": [True]},
        {"mode": "create", **common, "option_name": "x", "value_names": [123]},
        {"mode": "delete", **common, "option_id": "0"},
    )
    for bad in invalid:
        with pytest.raises(ValidationError):
            OptionManagementPreview.model_validate(bad)


@pytest.mark.asyncio
async def test_binding_revocation_denies_execution_after_preview(gateway):
    db, provider, _, call = gateway
    prepared = (await call("mezan_product_preview", hoodie()))["structuredContent"]
    await db[BINDINGS].update_many({}, {"$set": {"products_write_enabled": False}})
    result = await call("mezan_product_execute", {key: prepared[key] for key in ("proposal_id", "confirmation_digest")})
    assert result["isError"] and result["structuredContent"]["error"] == "products_mcp_write_binding_required"
    capabilities = await call("mezan_products_capabilities", {})
    assert capabilities["structuredContent"]["writes_available"] is False
    assert not provider.writes


@pytest.mark.asyncio
async def test_typed_input_errors_do_not_create_drafts_or_leak_values(gateway):
    db, provider, _, call = gateway
    args = hoodie()
    args["product"]["quantity"] = 5
    result = await call("mezan_product_preview", args)
    assert result["isError"] and result["structuredContent"]["error"] == "products_mcp_invalid_arguments"
    assert await db["mezan_product_creation_drafts_v2"].count_documents({}) == 0
    assert not provider.writes


@pytest.mark.asyncio
async def test_revoked_product_write_binding_blocks_chatgpt_file_upload(gateway, monkeypatch):
    db, provider, rpc, call = gateway
    from mezan_mcp import products_file_upload
    async def forbidden_download(file):
        raise AssertionError("File download occurred without authorized product write")
    monkeypatch.setattr(products_file_upload, "_download", forbidden_download)
    await db[BINDINGS].update_many({}, {"$set": {"products_write_enabled": False}})
    args = {
        "product_id": "700",
        "file": {"file_id": "file_0123456789abcdef",
                 "download_url": "https://files.oaiusercontent.com/example",
                 "file_name": "abaya.jpg",
                 "mime_type": "image/jpeg"},
        "is_main": True, "sort": 0, "alt": "Brown abaya",
        "idempotency_key": "brown_abaya_main_v1",
    }
    result = await call("mezan_product_upload_file_image", args)
    assert result["isError"]
    assert result["structuredContent"]["error"] == "products_mcp_write_binding_required"
    assert not provider.writes


@pytest.mark.asyncio
async def test_get_product_surfaces_live_customer_link_without_any_mutation(gateway):
    db, provider, rpc, call = gateway
    await seed(db, provider)
    customer = "https://amasi-sa.com/ar/قلادة/p123"
    provider.products["123"].update(
        status="sale", urls={"customer": customer, "admin": "https://s.salla.sa/products/123"},
        images=[{"id": 42, "url": "https://cdn.salla.sa/image.jpg", "main": True}])
    live = (await call("mezan_get_product", {"product_id": "123", "source": "salla"}))["structuredContent"]
    assert live["storefront"] == {
        "product_url": customer, "provider_status": "sale",
        "status_is_live": True, "has_images": True, "ready_to_share": True,
    }
    provider.products["123"]["status"] = "hidden"
    hidden = (await call("mezan_get_product", {"product_id": "123", "source": "salla"}))["structuredContent"]
    assert hidden["storefront"]["product_url"] == customer
    assert hidden["storefront"]["ready_to_share"] is False
    cached = (await call("mezan_get_product", {"product_id": "123", "source": "mezan"}))["structuredContent"]
    assert cached["storefront"]["status_is_live"] is False
    assert cached["storefront"]["ready_to_share"] is False
    assert not provider.writes
