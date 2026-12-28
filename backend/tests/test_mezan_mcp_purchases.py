"""Isolated synthetic AMS13384 purchase/MCP regression. No external calls."""
import httpx
import pytest
from fastapi import FastAPI
from mongomock_motor import AsyncMongoMockClient

from mezan_mcp import purchases as p
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.google_ads import BINDINGS, binding_id
from mezan_mcp.security import Principal
from operational_balance_store import read
from operational_balance_service import save_opening
from component_category_policy import COMPONENT_CATEGORIES


@pytest.mark.asyncio
async def test_ams13384_mcp_purchases(monkeypatch):
    db = AsyncMongoMockClient()["isolated_ams13384_purchase_mcp"]
    owner = "owner"
    issuer = "https://identity.example.test/"
    scopes = {"mezan:read", p.READ_SCOPE, p.WRITE_SCOPE}
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", issuer)
    monkeypatch.setenv("MEZAN_MCP_PURCHASES_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_PURCHASES_WRITE_ENABLED", "true")
    monkeypatch.delenv("MEZAN_MCP_PURCHASES_OWNER_BINDING", raising=False)
    await db.users.insert_one({"id": owner, "role": "owner"})
    await db[BINDINGS].insert_one({"_id": binding_id(issuer, "subject", owner),
        "issuer": issuer, "subject": "subject", "tenant_id": owner, "actor_id": owner,
        "enabled": True, "purchases_read_enabled": True, "purchases_write_enabled": True})
    await db[COMPONENT_CATEGORIES].insert_one({"user_id": owner, "id": "cat", "name": "ملابس", "status": "active"})
    await db.mz2_financial_accounts.insert_one({"user_id": owner, "id": "bank", "name": "Synthetic bank", "account_type": "bank", "currency": "SAR", "status": "active"})
    await save_opening(db, owner, owner, {"request_id":"opening-test","party_type":"bank","party_id":"bank",
        "amount":"1000","currency":"SAR","direction":"for_us"}, clock="2026-10-05T09:00:00+00:00")
    await save_opening(db, owner, owner, {"request_id":"start-test"}, finish=True, clock="2026-10-05T09:00:00+00:00")
    values = ["1316404449", "408148962", "1782119139", "1141185004"]
    names = ["6–9 أشهر", "سنة", "سنتان", "3 سنوات"]
    variants = ["348084506", "1719957531", "811763556", "38774373"]
    await db.mezan_products_v2.insert_one({"user_id": owner, "mezan_product_id":"mpv2_986327141",
        "salla_product_id":"986327141", "sku":"AMS13384", "name":"Synthetic AMS13384",
        "status":"hidden", "product_type":"product", "options_count":1, "variants_count":4,
        "options":[{"id":"367583747","type":"select","name":"المقاس","required":True,
                    "values":[{"id":key,"name":name} for key,name in zip(values,names)]}],
        "variants":[{"id":key,"quantity":0,"selections":[{"option_id":"367583747","value_id":value,
                        "name":"المقاس","value":name}]} for key,value,name in zip(variants,values,names)]})
    await db.mezan_products_v2.insert_one({"user_id":"foreign","sku":"AMS13384","name":"Forbidden",
        "mezan_product_id":"foreign","status":"sale"})

    async def auth(_request):
        return Principal("subject", owner, frozenset(scopes))

    app = FastAPI()
    app.include_router(make_mezan_mcp_router(db, auth_dependency=auth))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://isolated.example") as client:
        async def rpc(method, params):
            response = await client.post("/api/ai/mcp", json={"jsonrpc":"2.0","id":1,"method":method,"params":params},
                                         headers={"Authorization":"Bearer test-only"})
            return response.json()["result"]

        async def call(name, arguments, error=None):
            result = await rpc("tools/call", {"name":name,"arguments":arguments})
            assert result["isError"] is (error is not None), result
            payload = result["structuredContent"]
            if error is not None:
                assert payload["error"] == error, payload
            return payload

        descriptors = {tool["name"]:tool for tool in (await rpc("tools/list", {}))["tools"]}
        assert p.NAMES <= descriptors.keys()
        for name in p.NAMES:
            assert descriptors[name]["inputSchema"] == p.MODELS[name].model_json_schema()
            assert descriptors[name]["annotations"]["readOnlyHint"] == (name not in p.WRITE_NAMES)
        products = await call(p.CONTEXT, {"section":"products","query":"AMS13384"})
        assert len(products["items"]) == 1, products
        product = products["items"][0]
        assert product["salla_hidden"] and product["physical_option_ids"] == ["367583747"], product
        assert {v["id"] for v in product["options"][0]["values"]} == set(values)
        assert (await call(p.CONTEXT, {"section":"payment_accounts"}))["items"][0]["id"] == "bank"
        request = {"company_name":"Synthetic Alibaba supplier","category_ids":["cat"]}
        supplier_preview = await call(p.SUPPLIER_PREVIEW, request)
        assert await db.mezan_suppliers_v2.count_documents({}) == 0
        supplier_execute = {**request,"confirmed":True,"confirmation_digest":supplier_preview["confirmation_digest"]}
        scopes.remove(p.WRITE_SCOPE)
        await call(p.SUPPLIER_EXECUTE, supplier_execute, "purchases_mcp_write_scope_required")
        scopes.add(p.WRITE_SCOPE)
        supplier = (await call(p.SUPPLIER_EXECUTE, supplier_execute))["supplier"]
        assert (await call(p.SUPPLIER_EXECUTE, supplier_execute))["supplier"] == supplier
        assert await db.mezan_suppliers_v2.count_documents({}) == 1
        args = {"idempotency_key":"purchase-ams13384-test","supplier_id":supplier["id"],
                "supplier_invoice_number":"SYNTHETIC-ONLY-13384","invoice_date":"2026-10-07",
                "landed_costs":{"shipping":"6.00","discount":"2.00","payment_fee":"1.00"},
                "lines":[{"item_id":product["id"],"quantity":i+1,"unit_price":str(i+5),
                      "tax":"0","inventory_option_policy_revision":product["inventory_option_policy_revision"],
                      "supplier_product_url":"https://supplier.example/ams13384",
                      "purchase_configuration":{"state":"ready","selections":[{"option_id":"367583747","value_id":value}],
                                                "inputs":[],"deferred_option_ids":[]}}
                      for i,value in enumerate(values)]}
        before = await read(db, owner)
        preview = await call(p.PREVIEW,args)
        assert await read(db, owner) == before
        assert preview["invoice"]["gross"] == "75.00"
        assert len(preview["invoice"]["lines"]) == 4
        assert preview["physical_receipt_recorded"] is False
        command = {**args,"confirmed":True,"confirmation_digest":preview["confirmation_digest"]}
        await call(p.EXECUTE, {**command,"confirmation_digest":"a"*64}, "inventory_purchase_preview_changed")
        # Native claim is immutable; failed preview verification did not consume the invoice.
        saved = await call(p.EXECUTE, command)
        assert (await call(p.EXECUTE, command)) == saved
        await call(p.PREVIEW, {**args,"idempotency_key":"different-key"}, "inventory_invoice_duplicate")
        state = await read(db, owner)
        assert len(state["inventory_purchases"]) == 1 and not state["movements"]
        assert saved["invoice"]["physical_stock_status"] == "unproven"
        pay = {"invoice_id":saved["invoice"]["id"],"mode":"record_already_paid",
                "source_account_type":"bank","source_account_id":"bank","reference":"SYNTHETIC-PAYMENT-TEST",
                "amount":"75.00","business_date":"2026-10-07"}
        preview_pay = await call(p.PAYMENT_PREVIEW, pay)
        assert await read(db, owner) == state
        payment_command = {**pay,"confirmed":True,"confirmation_digest":preview_pay["confirmation_digest"]}
        payment = await call(p.PAYMENT_EXECUTE, payment_command)
        assert (await call(p.PAYMENT_EXECUTE,payment_command)) == payment
        assert payment["bank_transfer_executed"] is False
        assert len((await read(db, owner))["movements"]) == 1
        assert (await call(p.PAYMENT_CONTEXT,{"invoice_id":saved["invoice"]["id"]}))["invoice"]["outstanding"] == "0.00"
        # Allocate a synthetic movement recorded previously, never debit again.
        other = {**args, "idempotency_key":"another-invoice-key", "supplier_invoice_number":"SYNTHETIC-ONLY-SECOND"}
        other_preview = await call(p.PREVIEW, other)
        other_invoice = (await call(p.EXECUTE, {**other,"confirmed":True,
            "confirmation_digest":other_preview["confirmation_digest"]}))["invoice"]
        from operational_balance_service import create_movement
        from operational_balance_store import digest
        movement = await create_movement(db, owner, owner, {"request_id":"prior-actual-synthetic",
            "expected_session_scope":digest([owner,owner]), "party_type":"supplier", "party_id":supplier["id"],
            "bank_id":"bank","source_account_type":"bank","amount":"20","currency":"SAR","direction":"outgoing",
            "kind":"payment","reference":"SYNTHETIC-PRIOR-MOVEMENT","business_date":"2026-10-08","allocations":[]},
            on_account=True)
        p_context = await call(p.PAYMENT_CONTEXT, {"invoice_id":other_invoice["id"]})
        assert movement["id"] in {v["id"] for v in p_context["items"]}
        allocation = {"invoice_id":other_invoice["id"],"mode":"allocate_existing","movement_id":movement["id"],
                      "amount":"20.00","business_date":"2026-10-08"}
        allocation_preview = await call(p.PAYMENT_PREVIEW, allocation)
        allocation_command = {**allocation,"confirmed":True,"confirmation_digest":allocation_preview["confirmation_digest"]}
        alloc = await call(p.PAYMENT_EXECUTE, allocation_command)
        assert (await call(p.PAYMENT_EXECUTE, allocation_command)) == alloc
        assert alloc["payment"]["cash_effect"] == "0.00"
        assert len((await read(db, owner))["movements"]) == 2
        assert (await call(p.PAYMENT_CONTEXT,{"invoice_id":other_invoice["id"]}))["invoice"]["outstanding"] == "55.00"
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.accounting_general_ledger_v2.count_documents({}) == 0
        assert await db.accounting_journal_groups_v2.count_documents({}) == 0
        assert await db.mezan_inventory_receipts_v2.count_documents({}) == 0
        stored = await db.mezan_products_v2.find_one({"user_id":owner})
        assert stored["status"] == "hidden" and all(v["quantity"] == 0 for v in stored["variants"])
