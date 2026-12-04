"""Real disposable Mongo -> native archive decoder -> MCP read-only transport."""
import asyncio
from copy import deepcopy
import json
import time
import uuid

from bson import Decimal128
from fastapi import FastAPI, HTTPException
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from mezan_mcp import finance_read as finance
from mezan_mcp.finance_projection import alias
from mezan_mcp.gateway import make_mezan_mcp_router
from mezan_mcp.security import Principal
from operational_balance_store import initial
import operational_balance_archive as archive

OWNER = "finance-owner-test"
ISSUER = "https://finance.example.test/"
RELEASE = {"source_git_sha": "a" * 40, "release_id": "rg5-" + "b" * 64,
           "protocol_version": 5, "verified_identity_available": True,
           "boot_started_at": "2026-12-04T00:00:00+03:00"}
READ_RELEASE = finance.release_identity


@pytest_asyncio.fixture
async def h(monkeypatch, mongo_uri):
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_GOOGLE_ADS_READ_ENABLED", "false")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", ISSUER)
    binding = {"schema_version": 1, "issuer": ISSUER, "subject": "finance-oauth",
               "actor_id": OWNER, "tenant_id": OWNER, "enabled": True}
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps(binding))
    monkeypatch.setattr(finance, "release_identity", lambda: deepcopy(RELEASE))
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    db_name = "finance_mcp_test_" + uuid.uuid4().hex
    db = client[db_name]
    await db.users.insert_one({"id": OWNER, "role": "owner", "email": "private@example.test"})
    state = initial(OWNER)
    state.update(revision=7, status="active", started_at="2026-12-01T00:00:00+03:00")
    state["openings"] = {"bank-1": {"id": "bank-1", "party_type": "bank", "party_id": "bank-1",
                                    "amount": Decimal128("9007199254740993.01"), "currency": "SAR",
                                    "name": "private name", "iban": "SA00000000000000000000"}}
    state["movements"] = [{"id": f"movement-{i}", "amount": "12.01", "party_id": "bank-1",
                           "allocations": [{"obligation_id": "obligation-1", "amount": "12.01"}],
                           "notes": "private@example.test +966555555555", "token": "secret"} for i in range(121)]
    state["engine"] = {"as_of": "2026-12-03T01:00:00+03:00", "obligations": {
        "obligation-1": {"id": "obligation-1", "party_id": "bank-1", "confirmed": "1453.21", "expected": "0.00"}},
        "audit": [{"id": f"audit-{i}", "before": {"amount": "1.00"}, "after": {"amount": "2.00"},
                   "notes": "private note " + "x" * 250} for i in range(41)]}
    await db[finance.STATES].insert_many([state, {**initial("foreign-owner"), "revision": 3}])
    principal = Principal("finance-oauth", OWNER, frozenset({"mezan:read", finance.SCOPE}))

    class Harness:
        identity = principal

        async def call(self, name="manifest", **arguments):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as web:
                return (await web.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                        "name": "mezan_finance_" + name, "arguments": arguments}})).json()

    harness = Harness()
    harness.db, harness.state, harness.binding = db, state, binding
    app = FastAPI()
    async def auth(_request):
        return harness.identity
    app.include_router(make_mezan_mcp_router(db, auth_dependency=auth))
    harness.app = app
    try:
        yield harness
    finally:
        await client.drop_database(db_name)
        client.close()


def payload(result):
    assert not result["result"]["isError"], result
    return result["result"]["structuredContent"]


def error(result):
    assert result["result"]["isError"], result
    return result["result"]["structuredContent"]["error"]


async def records(db):
    return {name: await db[name].find().sort("_id", 1).to_list(None) for name in await db.list_collection_names()}


@pytest.mark.asyncio
async def test_full_pagination_precision_aliases_and_no_database_changes(h):
    before = await records(h.db)
    manifest = payload(await h.call())
    assert manifest["revision"] == 7 and manifest["release"] == RELEASE
    assert manifest["native_logical_state_verified"] and not manifest["balance_recalculated"]
    assert not manifest["financial_coverage_complete"] and manifest["coverage_gaps"]
    opening = payload(await h.call("records", section="openings", expected_revision=7))["records"][0]["value"]
    assert opening["amount"] == "9007199254740993.01"
    assert opening["id_ref"] == opening["party_id_ref"] == alias(OWNER, "bank-1")
    offset, rows = 0, []
    while offset is not None:
        data = payload(await h.call("records", section="movements", expected_revision=7, offset=offset, limit=50))
        rows.extend(data["records"])
        offset = data["next_offset"]
    assert len(rows) == 121 and len({row["value"]["id_ref"] for row in rows}) == 121
    assert rows[0]["value"]["allocations"][0]["amount"] == "12.01"
    assert not any(secret in json.dumps(rows) + json.dumps(opening) for secret in ("private", "secret", "+966", "SA000"))
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("format", ["audit", "snapshot", "paged"])
async def test_native_archives_recover_complete_records(h, monkeypatch, format):
    state = deepcopy(h.state)
    if format == "audit":
        # Keep only the audit large, then force native immutable page storage.
        state["movements"] = []
        monkeypatch.setattr(archive, "PAGE_TARGET", 2048)
        stored, pages = archive.prepare(OWNER, initial(OWNER), initial(OWNER), state, 5000)
        assert archive.MARKER in stored
    elif format == "snapshot":
        stored = archive.compact_financial_snapshot(state, 1000000)
        pages = []
        assert archive.SNAPSHOT in stored
    else:
        from operational_state_pages import prepare, PAGED
        stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 5000)
        assert PAGED in stored
    await h.db[finance.STATES].replace_one({"_id": OWNER}, stored)
    if pages:
        await h.db[finance.PAGES].insert_many(pages)
    before = await records(h.db)
    data = payload(await h.call("records", section="reconciliation_audit", expected_revision=7, limit=50))
    assert data["total_records"] == 41 and len(data["records"]) == 41
    assert data["records"][-1]["value"]["after"]["amount"] == "2.00"
    assert await records(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["scope", "tenant", "subject", "owner_disabled", "staff", "config_disabled", "revocation"])
async def test_authorization_fails_closed(h, monkeypatch, failure):
    if failure == "scope":
        h.identity = Principal("finance-oauth", OWNER, frozenset({"mezan:read"}))
    elif failure in {"tenant", "subject"}:
        h.identity = Principal("foreign" if failure == "subject" else "finance-oauth", "foreign-owner" if failure == "tenant" else OWNER, h.identity.scopes)
    elif failure in {"owner_disabled", "staff"}:
        await h.db.users.update_one({"id": OWNER}, {"$set": {"disabled": True} if failure == "owner_disabled" else {"role": "admin"}})
    elif failure == "config_disabled":
        monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({**h.binding, "enabled": False}))
    else:
        from mezan_mcp.google_ads import BINDINGS, binding_id
        await h.db[BINDINGS].insert_one({"_id": binding_id(ISSUER, "finance-oauth", OWNER), "enabled": False})
    assert error(await h.call()).startswith("finance_mcp_")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revision", "revocation", "delete"])
async def test_change_during_hydration_discards_result(h, monkeypatch, change):
    import operational_balance_store as store
    original = store.logical_state
    async def changed(*args):
        state = await original(*args)
        if change == "revision":
            await h.db[finance.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
        elif change == "delete":
            await h.db[finance.STATES].delete_one({"_id": OWNER})
        else:
            await h.db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
        return state
    monkeypatch.setattr(store, "logical_state", changed)
    assert error(await h.call()) == ("finance_mcp_owner_inactive" if change == "revocation" else "finance_mcp_revision_changed")


@pytest.mark.asyncio
async def test_missing_and_stale_state_are_not_zero(h):
    assert error(await h.call("records", section="openings", expected_revision=6)) == "finance_mcp_revision_changed"
    assert error(await h.call("records", section="saved_balance_report", expected_revision=7)) == "finance_mcp_section_not_stored"
    await h.db[finance.STATES].delete_one({"_id": OWNER})
    assert error(await h.call()) == "finance_mcp_state_missing"


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["owner", "hash", "missing"])
async def test_corrupt_archive_rejected(h, monkeypatch, damage):
    state = deepcopy(h.state)
    state["movements"] = []
    monkeypatch.setattr(archive, "PAGE_TARGET", 2048)
    stored, pages = archive.prepare(OWNER, initial(OWNER), initial(OWNER), state, 5000)
    if damage == "owner":
        pages[0]["owner_id"] = "foreign-owner"
    elif damage == "hash":
        pages[0]["events"][0]["after"]["amount"] = "500.00"
    else:
        pages = pages[1:]
    await h.db[finance.STATES].replace_one({"_id": OWNER}, stored)
    await h.db[finance.PAGES].insert_many(pages)
    assert error(await h.call()) == "operational_audit_archive_invalid"


@pytest.mark.asyncio
async def test_reader_budget_and_read_only_capability(h, monkeypatch):
    adapter = finance.NativeArchiveReads(h.db, OWNER, time.monotonic() + 10)
    with pytest.raises(HTTPException):
        adapter["users"]
    for name in ("update_one", "delete_many", "aggregate", "find", "insert_one"):
        assert not hasattr(adapter[finance.PAGES], name)
    with pytest.raises(HTTPException):
        await adapter[finance.PAGES].find_one({"_id": "a" * 64, "owner_id": "foreign-owner"})
    monkeypatch.setattr(finance, "MAX_BYTES", 100)
    assert error(await h.call()) == "finance_mcp_capacity_exceeded"


@pytest.mark.asyncio
async def test_busy_timeout_releases_admission(h, monkeypatch):
    import operational_balance_store as store
    started = asyncio.Event()
    async def slow(*args):
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(store, "logical_state", slow)
    monkeypatch.setattr(finance, "MAX_SECONDS", .1)
    first = asyncio.create_task(h.call())
    await started.wait()
    assert error(await h.call()) == "finance_mcp_reader_busy"
    assert error(await first) == "finance_mcp_read_timeout"
    assert finance._busy is False


@pytest.mark.asyncio
async def test_descriptor_scopes_and_no_arbitrary_arguments(h, monkeypatch):
    from mezan_mcp.gateway import tool_descriptors
    from mezan_mcp.security import protected_resource_metadata
    descriptors = [t for t in tool_descriptors() if t["name"] in finance.NAMES]
    assert len(descriptors) == 3 and finance.SCOPE in protected_resource_metadata()["scopes_supported"]
    for tool in descriptors:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False
        assert finance.SCOPE in tool["securitySchemes"][0]["scopes"]
    for args in ({"owner_id": "foreign"}, {"query": {}}, {"refresh": True}):
        assert (await h.call(**args))["error"]["code"] == -32602
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "false")
    assert not any(t["name"] in finance.NAMES for t in tool_descriptors())


@pytest.mark.asyncio
async def test_final_fence_runs_after_consumer_projection(h):
    with pytest.raises(HTTPException, match="finance_mcp_revision_changed"):
        async with finance.consistent_state(h.db, h.identity, 7) as (state, owner, release):
            assert state["revision"] == 7 and owner == OWNER and release == RELEASE
            await h.db[finance.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
    assert finance._busy is False


@pytest.mark.parametrize("missing", ["verified_identity_available", "critical_file_hashes_match", "frontend_build_verified", "source_git_sha", "release_id"])
def test_unverified_runtime_is_not_replaced_with_checkout_identity(monkeypatch, missing):
    import release_identity
    data = {**RELEASE, "critical_file_hashes_match": True, "frontend_build_verified": True}
    data.pop(missing)
    monkeypatch.setattr(release_identity, "release_health_payload", lambda: {"release": data})
    with pytest.raises(HTTPException, match="finance_mcp_release_unverified"):
        READ_RELEASE()


def test_projection_does_not_echo_unrecognized_text_or_lose_nested_records():
    from mezan_mcp.finance_projection import project_record
    stats = {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0}
    data = {"name": "private-person", "status": "private-token", "amount": "123.00000001",
            "email": "private@example.test", "arbitrary_private_field": "private-secret",
            "customer_id": "private@example.test", "allocations": [{"amount": "1.00"} for _ in range(121)]}
    result = project_record(OWNER, data, stats)
    assert "private" not in json.dumps(result)
    assert result["amount"] == "123.00000001" and len(result["allocations"]) == 121
    assert stats["unsupported_fields_omitted"] == 1 and stats["redacted_values"] == 1
