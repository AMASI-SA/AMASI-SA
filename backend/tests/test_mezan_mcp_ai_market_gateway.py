"""Saved market metadata through the authenticated public MCP transport."""
import httpx
import pytest

from mezan_mcp import ai_market as market
from mezan_mcp.security import Principal
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h, OWNER, records


async def rpc(harness, method, name=None, arguments=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=harness.app), base_url="https://test") as web:
        return (await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": method,
            "params": {"name": name, "arguments": arguments or {}} if name else {},
        })).json()["result"]


def enable(monkeypatch, *, write=False):
    monkeypatch.setenv("MEZAN_MCP_AI_MARKET_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_AI_MARKET_WRITE_ENABLED", str(write).lower())
    monkeypatch.setenv("MEZAN_MCP_AI_MEMORY_WRITE_ENABLED", str(write).lower())


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(market.NAMES - market.WRITE_NAMES))
async def test_saved_market_reads_are_reachable_and_leave_database_unchanged(h, monkeypatch, name):
    enable(monkeypatch)
    before = await records(h.db)
    result = await rpc(h, "tools/call", name, {"limit": 1, "include_native_context": False})
    assert result["isError"] is False, result
    payload = result["structuredContent"]
    assert payload["read_only"] is True
    assert payload["records"] == []
    assert payload["execution_authority"] is False
    assert not any(payload[key] for key in ("provider_writes", "financial_writes", "product_writes", "paid_calls"))
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_market_catalogue_default_off_and_write_scope_challenge(h, monkeypatch):
    monkeypatch.delenv("MEZAN_MCP_AI_MARKET_READ_ENABLED", raising=False)
    assert market.NAMES.isdisjoint(tool["name"] for tool in (await rpc(h, "tools/list"))["tools"])
    enable(monkeypatch, write=True)
    catalogue = {tool["name"]: tool for tool in (await rpc(h, "tools/list"))["tools"]}
    assert market.NAMES <= catalogue.keys()
    assert catalogue["mezan_market_save"]["annotations"]["readOnlyHint"] is False
    before = await records(h.db)
    result = await rpc(h, "tools/call", "mezan_market_save", {
        "kind": "product_candidate", "title": "Candidate", "summary": "Investigate", "idempotency_key": "scope-required-key",
    })
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "ai_market_mcp_write_scope_required"
    challenge = result["_meta"]["mcp/www_authenticate"][0]
    assert "insufficient_scope" in challenge and market.WRITE_SCOPE in challenge
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_market_save_is_idempotent_through_gateway_and_cannot_certify_cost_or_owner_approval(h, monkeypatch):
    enable(monkeypatch, write=True)
    h.identity = Principal(h.identity.subject, OWNER, h.identity.scopes | frozenset({market.WRITE_SCOPE}))
    before = await records(h.db)
    args = {"kind": "product_candidate", "title": "Candidate", "summary": "Review buyer@example.test before use",
            "sku": "AMS10011", "proposed_unit_cost": {"amount": "20.50", "currency": "SAR"},
            "idempotency_key": "gateway-market-idempotent"}
    result = await rpc(h, "tools/call", "mezan_market_save", args)
    assert result["isError"] is False, result
    same = await rpc(h, "tools/call", "mezan_market_save", args)
    record = result["structuredContent"]["record"]
    assert same["structuredContent"]["record"]["record_id"] == record["record_id"]
    assert record["authority"] == "agent_suggestion" and record["approval_status"] == "unreviewed"
    assert record["proposal"]["actual_cost_authority"] is False
    assert "buyer@example.test" not in repr(result)
    after = await records(h.db)
    for collection, rows in before.items():
        assert after[collection] == rows
    assert len(after[market.MEMORY]) == 1
    denied = await rpc(h, "tools/call", "mezan_market_save", {
        **args, "idempotency_key": "gateway-forged-authority", "proposed_unit_cost": {
            "amount": "20.50", "currency": "SAR", "actual_cost_authority": True,
        },
    })
    assert denied["isError"] is True
    assert denied["structuredContent"]["error"] == "ai_market_mcp_arguments_invalid"
    assert await records(h.db) == after


@pytest.mark.asyncio
async def test_asset_registration_preserves_draft_and_rights_limits(h, monkeypatch):
    enable(monkeypatch, write=True)
    h.identity = Principal(h.identity.subject, OWNER, h.identity.scopes | frozenset({market.WRITE_SCOPE}))
    result = await rpc(h, "tools/call", "mezan_creative_asset_register", {
        "title": "Saved idea", "summary": "Owner rights proof still needed", "asset_type": "concept",
        "rights": {"status": "claimed_owned"}, "idempotency_key": "gateway-creative-draft",
    })
    assert result["isError"] is False, result
    payload = result["structuredContent"]
    assert payload["read_only"] is False and payload["usable_for_publication"] is False
    assert payload["record"]["proposal"]["rights_verified"] is False
    assert payload["record"]["proposal"]["native_receipt"]["native_receipt_verified"] is False
