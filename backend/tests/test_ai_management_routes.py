"""Owner management controls never become an MCP self-grant or financial write."""
import httpx
import pytest
from fastapi import FastAPI

from ai_management_routes import DEFAULT_GOALS, SETTINGS, make_ai_management_router
from tests.test_mezan_mcp_finance_read import h, mongo_uri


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
