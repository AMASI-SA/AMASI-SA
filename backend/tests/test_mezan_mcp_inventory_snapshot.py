"""MCP inventory generation boundary with disposable real Mongo derived pages."""
from copy import deepcopy
from datetime import datetime, timezone
import json

import httpx
import pytest
import pytest_asyncio

from mezan_mcp import finance_read as reads, inventory_read as inventory
import operational_finance_read_model as model
from tests.test_mezan_mcp_finance_read import h, OWNER, payload, error, records
from tests.test_google_ads_management import mongo_uri


def native_row(i):
    return {"id": "native-row-" + str(i), "kind": "product", "product_id": "product-" + str(i),
            "resource_id": None, "variant_id": None, "warehouse_id": "warehouse", "location_id": "location",
            "name": "private customer@example.test", "specifications": {"name": "private-name"},
            "unit": "piece", "physical": 10, "reserved": 2, "held": 0, "available": 8,
            "financially_pending": 0, "unit_cost": "12.50", "inventory_value": "125.00",
            "cost_basis": "moving-weighted-average-v1", "availability_issues": []}


@pytest_asyncio.fixture
async def stock(h, monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", "true")
    monkeypatch.setattr(model, "resource_sample", lambda: 10000000)
    import operational_inventory_projection as native
    state = {"schema_version": 1, "source": "warehouse_locations", "read_only": True,
             "observed_at": datetime.now(timezone.utc).isoformat(),
             "items": [native_row(i) for i in range(121)], "warnings": []}
    async def project(db, owner):
        assert db is h.db and owner == OWNER
        return deepcopy(state)
    monkeypatch.setattr(native, "projection", project)
    async def call(**args):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as web:
            return (await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "mezan_inventory_snapshot", "arguments": args}})).json()
    h.stock_call, h.stock_source = call, state
    return h


@pytest.mark.asyncio
async def test_independent_pages_and_no_original_writes(stock):
    before = await records(stock.db)
    status = payload(await stock.stock_call())
    assert not status["snapshot_complete"] and status["source_current"] is None
    assert await records(stock.db) == before
    assert await inventory.build_once(stock.db) == "updated"
    after = await records(stock.db)
    assert {k: v for k, v in after.items() if k not in {inventory.COLLECTION, inventory.PAGES}} == before
    status = payload(await stock.stock_call())
    assert status["snapshot_complete"] and status["total_records"] == 121
    assert status["data_complete"] and status["financial_revision"] is None
    assert status["source_current"] is None
    generation = status["snapshot_generation"]
    data = payload(await stock.stock_call(section="items", expected_generation=generation, offset=40, limit=50))
    assert len(data["records"]) == 50 and data["next_offset"] == 90
    assert data["records"][0]["unit_cost"] == "12.50"
    assert all(row["physical"] == "10" and row["available"] == "8" for row in data["records"])
    assert "private" not in json.dumps(data) and "product-1" not in json.dumps(data)
    assert error(await stock.stock_call(section="items")) == "finance_mcp_inventory_generation_required"
    assert error(await stock.stock_call(section="items", expected_generation="f"*32)) == "finance_mcp_inventory_generation_changed"
    assert await records(stock.db) == after


@pytest.mark.asyncio
async def test_unknown_cost_is_not_zero_and_opening_is_not_valuation(stock):
    stock.stock_source["items"] = [{**native_row(0), "unit_cost": None, "inventory_value": None,
        "cost_basis": None, "available": None, "held": None, "reserved": None,
        "financially_pending": 10, "financial_effect": "none", "operational_currency": "SAR",
        "operational_unit_cost": "10.00", "operational_inventory_value": "100.00"}]
    assert await inventory.build_once(stock.db) == "updated"
    status = payload(await stock.stock_call())
    assert not status["data_complete"] and status["unknown_cost_count"] == 1
    data = payload(await stock.stock_call(section="items", expected_generation=status["snapshot_generation"]))
    row = data["records"][0]
    assert row["unit_cost"] is None and row["inventory_value"] is None
    assert row["available"] is None and row["operational_cost_evidence_only"]
    assert row["operational_inventory_value"] == "100.00"


@pytest.mark.asyncio
async def test_corrupt_page_never_exposes_unapproved_fields(stock):
    assert await inventory.build_once(stock.db) == "updated"
    status = payload(await stock.stock_call())
    gen = status["snapshot_generation"]
    await stock.db[inventory.PAGES].update_one({"_id": inventory.page_key(OWNER, gen, 0)},
        {"$set": {"rows.0.email": "private@example.test"}})
    data = await stock.stock_call(section="items", expected_generation=gen)
    assert error(data) == "finance_mcp_inventory_snapshot_invalid"
    assert "private@example" not in json.dumps(data)


def test_inventory_opt_in(monkeypatch):
    from mezan_mcp.gateway import tool_descriptors
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.delenv("MEZAN_MCP_INVENTORY_READ_ENABLED", raising=False)
    assert not any(d["name"] == "mezan_inventory_snapshot" for d in tool_descriptors())
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", "true")
    tool = next(d for d in tool_descriptors() if d["name"] == "mezan_inventory_snapshot")
    assert tool["annotations"]["readOnlyHint"] and reads.SCOPE in tool["securitySchemes"][0]["scopes"]
