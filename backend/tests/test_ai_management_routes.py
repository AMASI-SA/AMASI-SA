"""Owner management controls never become an MCP self-grant or financial write."""
import json
from types import SimpleNamespace
import httpx
import pytest
from fastapi import FastAPI
from pymongo.errors import PyMongoError

from ai_management_routes import DEFAULT_GOALS, SETTINGS, make_ai_management_router
from tests.test_mezan_mcp_finance_read import h, mongo_uri
from tests.test_mezan_ai_ads_budget_evidence import (db as budget_db, CLOCK, OWNER as BUDGET_OWNER,
    sources as budget_sources, saved as saved_budget_sources)

BUDGET_PATH = "/ai-management/ads-authority/budget-evidence"


def native_budget_collector(monkeypatch, after_read=None):
    """Use genuine bounded collection with only its internal test clock fixed."""
    import mezan_ai_ads_budget_evidence as collector
    native = collector.collect_budget_evidence
    calls = []
    async def collect(data, identity, *, expected_policy_revision):
        calls.append((identity, expected_policy_revision))
        result = await native(data, identity, expected_policy_revision=expected_policy_revision, clock=CLOCK)
        if after_read:
            await after_read(data)
        return result
    monkeypatch.setattr(collector, "collect_budget_evidence", collect)
    return calls


def application(h, actor):
    async def auth(_request):
        return actor
    app = FastAPI()
    app.include_router(make_ai_management_router(h.db, auth_dependency=auth))
    return app


@pytest.mark.asyncio
async def test_status_reads_only_saved_sources_and_targets_do_not_create_grants(h):
    actor = {"id": h.identity.tenant_id, "role": "owner"}
    app = application(h, actor)
    before = sorted(await h.db.list_collection_names())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get("/ai-management/status")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["goals"]["goals"] == DEFAULT_GOALS
        assert len(payload["roles"]) == 15
        assert payload["finance"] is None and payload["inventory"] is None
        assert payload["ads_authority"]["effective_enabled"] is False
        assert sorted(await h.db.list_collection_names()) == before
        values = {"expected_revision": 0, **DEFAULT_GOALS, "ramadan_sales_goal_sar": 3000000}
        saved = await client.put("/ai-management/goals", json=values)
        assert saved.status_code == 200
        assert saved.json()["advertising_authority_changed"] is False
        assert (await client.put("/ai-management/goals", json=values)).status_code == 409
        assert await h.db[SETTINGS].count_documents({"user_id": actor["id"]}) == 1
        assert await h.db.mezan_ai_ads_authority_v1.count_documents({}) == 0


@pytest.mark.asyncio
async def test_staff_and_inactive_owner_cannot_edit_or_stop(h):
    actor = {"id": h.identity.tenant_id, "role": "employee"}
    app = application(h, actor)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        assert (await client.get("/ai-management/status")).status_code == 403
        assert (await client.post("/ai-management/emergency-stop", json={})).status_code == 403
        actor["role"] = "owner"
        await h.db.users.update_one({"id": actor["id"]}, {"$set": {"disabled": True}})
        assert (await client.put("/ai-management/goals", json={"expected_revision": 0, **DEFAULT_GOALS})).status_code == 403


@pytest.mark.asyncio
async def test_owner_emergency_stop_preserves_ledger_and_does_not_claim_provider_pause(h):
    from mezan_mcp import ai_ads_authority
    import mezan_ai_team_runtime as runtime
    actor = {"id": h.identity.tenant_id, "role": "owner"}
    await runtime.ensure_indexes(h.db)
    await runtime.enqueue(h.db, actor["id"], "team_digest", "pending-management-test", {})
    native = await h.db.operational_balance_states_v1.find_one({"_id": actor["id"]})
    app = application(h, actor)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.post("/ai-management/emergency-stop", json={})
    assert response.status_code == 200, response.text
    assert response.json()["provider_ads_paused"] is False
    assert await runtime.emergency_stopped(h.db, actor["id"])
    assert await ai_ads_authority.guard_required(h.db, actor["id"], automated=True)
    assert await h.db.operational_balance_states_v1.find_one({"_id": actor["id"]}) == native


@pytest.mark.asyncio
async def test_goals_reject_budget_expansion_arbitrary_fields_and_client_owner_identity(h):
    app = application(h, {"id": h.identity.tenant_id, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        for changes in ({"daily_ads_cap_sar": 15001}, {"user_id": "foreign"}, {"daily_ads_cap_sar": True}):
            response = await client.put("/ai-management/goals", json={"expected_revision": 0, **DEFAULT_GOALS, **changes})
            assert response.status_code == 422
    assert await h.db[SETTINGS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_budget_evidence_is_explicit_native_read_only_diagnostics_with_trusted_identity(budget_db, monkeypatch):
    from operational_finance_read_model import configured_identity
    await budget_sources(budget_db)
    before = await saved_budget_sources(budget_db)
    calls = native_budget_collector(monkeypatch)
    app = application(SimpleNamespace(db=budget_db), {"id": BUDGET_OWNER, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        status = await client.get("/ai-management/status")
        assert status.status_code == 200 and calls == []
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 1})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    report = response.json()
    assert calls == [(configured_identity(), 1)]
    assert report["status"] == "blocked_native_commitment_and_lag_proof" and report["read_only"] is True
    assert report["actual_spend_sar"] == 4760 and report["known_spend_subtotal_sar"] == 4760
    assert report["committed_remaining_sar"] is None and report["reporting_lag_buffer_sar"] is None
    assert report["policy_revision"] == report["expected_policy_revision"] == 1
    assert report["hard_spend_cap_guaranteed"] is False and report["execution_authority_granted"] is False
    assert all(report[field] is False for field in ("activation_goal_complete", "provider_writes", "financial_writes", "paid_model_calls", "refresh_queued"))
    assert {"native_remaining_commitment_proof_absent", "native_monetary_reporting_lag_bound_absent"} <= set(report["blocked_reasons"])
    assert not {"evidence", "source_digest", "sources", "platform_source_gaps", "expected_accounts", "individual_budget_observations", "fx", "release"} & report.keys()
    assert "existing_producers" not in response.text and "collect_budget_evidence" not in response.text
    assert await saved_budget_sources(budget_db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?expected_policy_revision=-1", "?expected_policy_revision=true", "?expected_policy_revision=1.5",
    "?expected_policy_revision=9223372036854775807", "?expected_policy_revision=1&expected_policy_revision=1",
    "?expected_policy_revision=1&owner_id=foreign", "?expected_policy_revision=1&principal=foreign", "?expected_policy_revision=1&clock=2026-12-26"])
async def test_budget_evidence_rejects_unbound_queries_without_collecting(h, monkeypatch, query):
    calls = native_budget_collector(monkeypatch)
    before = await saved_budget_sources(h.db)
    app = application(h, {"id": h.identity.tenant_id, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH + query)
    assert response.status_code == 422, response.text
    assert calls == [] and await saved_budget_sources(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["staff", "forged_owner", "inactive_owner", "foreign_owner"])
async def test_budget_evidence_rejects_staff_forged_and_wrong_owner_before_collection(h, monkeypatch, mode):
    actor = {"id": h.identity.tenant_id, "role": "owner"}
    if mode == "staff":
        actor["role"] = "employee"
    elif mode == "forged_owner":
        await h.db.users.update_one({"id": actor["id"]}, {"$set": {"role": "employee"}})
    elif mode == "inactive_owner":
        await h.db.users.update_one({"id": actor["id"]}, {"$set": {"disabled": True}})
    else:
        actor["id"] = "other-real-owner"
        await h.db.users.insert_one({**actor, "is_active": True})
    calls = native_budget_collector(monkeypatch)
    before = await saved_budget_sources(h.db)
    app = application(h, actor)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 0})
    assert response.status_code == 403, response.text
    assert calls == [] and await saved_budget_sources(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected", [("missing_binding", "finance_mcp_owner_binding_required"),
    ("disabled_reads", "finance_mcp_scope_required"), ("revoked_binding", "finance_mcp_binding_revoked"),
    ("unverified_release", "finance_mcp_release_unverified")])
async def test_budget_configuration_failure_is_closed_and_separate_from_owner_page(h, monkeypatch, mode, expected):
    from fastapi import HTTPException
    from mezan_mcp import finance_read
    from mezan_mcp.google_ads import BINDINGS, binding_id
    if mode == "missing_binding":
        monkeypatch.delenv("MEZAN_MCP_FINANCE_OWNER_BINDING")
    elif mode == "disabled_reads":
        monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "false")
    elif mode == "revoked_binding":
        await h.db[BINDINGS].insert_one({"_id": binding_id(h.binding["issuer"], h.identity.subject, h.identity.tenant_id),
            **h.binding, "finance_read_enabled": False})
    else:
        def unavailable():
            raise HTTPException(503, {"code": "finance_mcp_release_unverified"})
        monkeypatch.setattr(finance_read, "release_identity", unavailable)
    calls = native_budget_collector(monkeypatch)
    app = application(h, {"id": h.identity.tenant_id, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 0})
        status = await client.get("/ai-management/status")
    assert response.status_code == (503 if mode == "unverified_release" else 403)
    assert response.json()["detail"]["code"] == expected
    assert status.status_code == 200 and status.json()["goals"]["goals"] == DEFAULT_GOALS
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("race,status,code", [("policy", 409, "ai_ads_budget_collector_policy_revision_changed"),
    ("owner", 403, "ai_management_owner_required"), ("binding", 403, "ai_management_budget_owner_changed"),
    ("release", 409, "ai_ads_budget_collector_release_changed")])
async def test_budget_evidence_rechecks_after_collection_before_returning_any_diagnostic(budget_db, monkeypatch, race, status, code):
    from mezan_mcp import ai_ads_authority, finance_read
    await budget_sources(budget_db)
    async def revoke(data):
        if race == "policy":
            await data[ai_ads_authority.CONTROLS].update_one({"_id": ai_ads_authority._control_id(BUDGET_OWNER)}, {"$inc": {"revision": 1}})
        elif race == "owner":
            await data.users.update_one({"id": BUDGET_OWNER}, {"$set": {"role": "employee"}})
        elif race == "binding":
            import os
            binding = json.loads(os.environ["MEZAN_MCP_FINANCE_OWNER_BINDING"])
            monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({**binding, "subject": "new-authorized-subject"}))
        else:
            previous = finance_read.release_identity()
            monkeypatch.setattr(finance_read, "release_identity", lambda: {**previous, "release_id": "rg5-" + "f" * 64})
    calls = native_budget_collector(monkeypatch, revoke)
    app = application(SimpleNamespace(db=budget_db), {"id": BUDGET_OWNER, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 1})
    assert len(calls) == 1 and response.status_code == status, response.text
    assert response.json() == {"detail": {"code": code}}
    assert response.headers["cache-control"] == "no-store"
    assert "actual_spend_sar" not in response.text


@pytest.mark.asyncio
async def test_budget_evidence_policy_mismatch_never_returns_old_numbers(budget_db, monkeypatch):
    native_budget_collector(monkeypatch)
    app = application(SimpleNamespace(db=budget_db), {"id": BUDGET_OWNER, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 0})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ai_ads_budget_collector_policy_revision_changed"


@pytest.mark.asyncio
async def test_budget_owner_revoked_during_final_policy_read_cannot_receive_diagnostics(budget_db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    from mezan_mcp import ai_ads_authority
    await budget_sources(budget_db)
    native_budget_collector(monkeypatch)
    original = AsyncIOMotorCollection.find_one
    revoked = []
    async def interleaved(collection, query, projection=None, *args, **kwargs):
        result = await original(collection, query, projection, *args, **kwargs)
        if collection.name == ai_ads_authority.CONTROLS and projection == {"revision": 1}:
            revoked.append(True)
            await budget_db.users.update_one({"id": BUDGET_OWNER}, {"$set": {"disabled": True}})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", interleaved)
    app = application(SimpleNamespace(db=budget_db), {"id": BUDGET_OWNER, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 1})
    assert revoked == [True] and response.status_code == 403, response.text
    assert response.json() == {"detail": {"code": "ai_management_owner_required"}}
    assert "actual_spend_sar" not in response.text


@pytest.mark.asyncio
async def test_budget_evidence_without_native_accounts_keeps_totals_and_commitments_unknown(h, monkeypatch):
    native_budget_collector(monkeypatch)
    before = await saved_budget_sources(h.db)
    app = application(h, {"id": h.identity.tenant_id, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 0})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["policy_present"] is False and report["policy_revision"] is None
    assert report["actual_spend_sar"] is None and report["known_spend_subtotal_sar"] is None
    assert report["committed_remaining_sar"] is None and report["reporting_lag_buffer_sar"] is None
    assert "native_account_set_unproven" in report["blocked_reasons"]
    assert report["hard_spend_cap_guaranteed"] is False and report["execution_authority_granted"] is False
    assert await saved_budget_sources(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [TimeoutError, PyMongoError])
async def test_budget_evidence_read_failure_does_not_expose_internal_error_or_change_sources(h, monkeypatch, failure):
    import mezan_ai_ads_budget_evidence as collector
    async def unavailable(*args, **kwargs):
        raise failure("never-expose-private-driver-detail")
    monkeypatch.setattr(collector, "collect_budget_evidence", unavailable)
    before = await saved_budget_sources(h.db)
    app = application(h, {"id": h.identity.tenant_id, "role": "owner"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(BUDGET_PATH, params={"expected_policy_revision": 0})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "ai_management_budget_evidence_unavailable"}}
    assert "never-expose" not in response.text and response.headers["cache-control"] == "no-store"
    assert await saved_budget_sources(h.db) == before
