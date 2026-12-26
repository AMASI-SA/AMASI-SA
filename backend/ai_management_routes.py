"""Native signed-owner controls and saved evidence; no provider/financial writes."""
import asyncio
from datetime import datetime, timezone
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pymongo.errors import DuplicateKeyError, PyMongoError

from mezan_mcp import ai_ads_authority, ai_team
import mezan_ai_team_runtime as runtime

SETTINGS = "mezan_ai_management_settings_v1"
DEFAULT_GOALS = {"daily_ads_cap_sar": 15000, "monthly_min_profit_sar": 0,
    "ramadan_sales_goal_sar": 2500000, "ramadan_selling_days": 18}
ROLES = ["المدير التنفيذي", "المدير المالي", "مدير التسويق", "متخصص Snapchat", "متخصص TikTok", "متخصص Meta", "متخصص Google",
    "محلل السوق", "مطور المنتجات", "المدير الإبداعي", "مدير المتجر", "مدير المخزون", "محلل البيانات", "مراقب الجودة", "مدير خدمة العملاء"]
BUDGET_DIAGNOSTIC_FIELDS = frozenset({
    "status", "read_only", "day", "timezone", "collector_observed_at", "native_spend_as_of",
    "policy_revision", "policy_present", "policy_daily_cap_sar", "expected_policy_revision",
    "spend_coverage_complete", "spend_observation_fresh_for_admission", "actual_spend_sar",
    "known_spend_subtotal_sar", "committed_remaining_sar", "reporting_lag_buffer_sar",
    "commitments_complete", "reporting_lag_complete", "fx_complete", "blocked_reasons",
    "activation_goal_complete", "provider_writes", "financial_writes", "paid_model_calls",
    "refresh_queued", "hard_spend_cap_guaranteed", "execution_authority_granted",
})


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Goals(StrictBody):
    expected_revision: StrictInt = Field(ge=0)
    daily_ads_cap_sar: StrictInt = Field(ge=0, le=15000)
    monthly_min_profit_sar: StrictInt = Field(ge=0, le=100000000)
    ramadan_sales_goal_sar: StrictInt = Field(ge=0, le=100000000)
    ramadan_selling_days: StrictInt = Field(ge=1, le=366)


class Configure(StrictBody):
    draft_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_revision: StrictInt = Field(ge=0)


class Revoke(StrictBody):
    expected_revision: StrictInt = Field(ge=0)


def make_ai_management_router(db, *, auth_dependency=None):
    router = APIRouter(prefix="/ai-management", tags=["amasi-ai-management"])

    async def owner(request: Request):
        from auth import get_current_user_from_db
        actor = await (auth_dependency(request) if auth_dependency else get_current_user_from_db(request, db))
        if actor.get("role") != "owner" or not await runtime.owner_available(db, actor.get("id")):
            raise HTTPException(403, {"code": "ai_management_owner_required"})
        return actor

    async def goals_for(identity):
        row = await db[SETTINGS].find_one({"_id": identity, "user_id": identity}, {"_id": 0}, max_time_ms=1500)
        return row or {"user_id": identity, "revision": 0, "goals": DEFAULT_GOALS, "source": "owner_project_spec_20261226", "updated_at": None}

    @router.get("/status")
    async def status(actor=Depends(owner)):
        from mezan_mcp.ads_decision_read import NAMES as FINANCIAL_TOOLS
        from mezan_mcp import finance_read, inventory_read
        from operational_finance_read_model import COLLECTION as FINANCE_MODEL
        identity = actor["id"]
        financial = await db[FINANCE_MODEL].find_one({"_id": identity, "owner_id": identity},
            {"_id": 0, "update_state": 1, "last_error_code": 1, "updated_at": 1, "ready.source_revision": 1}, max_time_ms=1500)
        inventory = await db[inventory_read.COLLECTION].find_one({"_id": identity, "owner_id": identity},
            {"_id": 0, "update_state": 1, "last_error_code": 1, "updated_at": 1, "ready.observed_at": 1}, max_time_ms=1500)
        accounts = await db["mezan_integration_accounts_v2"].find({"user_id": identity},
            {"_id": 0, "provider": 1, "ad_account_id": 1, "connection_status": 1, "currency": 1, "timezone": 1}).limit(101).max_time_ms(1500).to_list(101)
        return {"goals": await goals_for(identity), "roles": ROLES,
            "finance": financial, "inventory": inventory, "accounts": accounts[:100], "accounts_complete": len(accounts) <= 100,
            "team_worker_enabled": runtime.worker_enabled(), "memory_writes_enabled": ai_team.write_enabled(),
            "emergency_stop": await runtime.emergency_stopped(db, identity),
            "ads_authority": await ai_ads_authority.read_status(db, identity),
            "mcp_financial_tools": sorted(FINANCIAL_TOOLS) if finance_read.enabled() else [],
            "mcp_team_tools": sorted(ai_team.NAMES - (set() if ai_team.write_enabled() else ai_team.WRITE_NAMES)) if ai_team.enabled() else [],
            "paid_model_calls_enabled": False, "generated_at": datetime.now(timezone.utc).isoformat()}

    @router.get("/ads-authority/budget-evidence")
    async def budget_evidence(request: Request, response: Response,
            expected_policy_revision: int = Query(ge=0, le=2**63 - 2), actor=Depends(owner)):
        """One explicit saved-source diagnostic; it cannot activate authority."""
        from mezan_mcp import finance_read
        from operational_finance_read_model import configured_identity
        from mezan_ai_ads_budget_evidence import collect_budget_evidence

        response.headers["Cache-Control"] = "no-store"
        if (set(request.query_params) != {"expected_policy_revision"}
                or len(request.query_params.getlist("expected_policy_revision")) != 1):
            raise HTTPException(422, {"code": "ai_management_budget_query_invalid"}, headers={"Cache-Control": "no-store"})
        try:
            async with asyncio.timeout(15):
                deadline = time.monotonic() + 15
                owner_id = actor["id"]
                identity = configured_identity()
                if identity.tenant_id != owner_id:
                    raise HTTPException(403, {"code": "ai_management_budget_owner_binding_mismatch"})
                if await finance_read.authorize(db, identity, deadline=deadline) != owner_id:
                    raise HTTPException(403, {"code": "ai_management_budget_owner_changed"})
                release = finance_read.release_identity()
                collected = await collect_budget_evidence(db, identity, expected_policy_revision=expected_policy_revision)
                # The collector revalidates its snapshot. Recheck the signed
                # session and tiny live boundaries before exposing its result.
                policy = await finance_read.bounded_read(db[ai_ads_authority.CONTROLS],
                    {"_id": ai_ads_authority._control_id(owner_id), "user_id": owner_id},
                    {"revision": 1}, deadline=deadline)
                revision = policy.get("revision") if policy is not None else 0
                if type(revision) is not int or revision != expected_policy_revision:
                    raise HTTPException(409, {"code": "ai_ads_budget_collector_policy_revision_changed"})
                latest = await owner(request)
                if latest["id"] != owner_id or configured_identity() != identity:
                    raise HTTPException(403, {"code": "ai_management_budget_owner_changed"})
                if await finance_read.authorize(db, identity, deadline=deadline) != owner_id:
                    raise HTTPException(403, {"code": "ai_management_budget_owner_changed"})
                diagnostics = collected.diagnostics
                if finance_read.release_identity() != release or diagnostics.get("release") != release:
                    raise HTTPException(409, {"code": "ai_ads_budget_collector_release_changed"})
                # Exclude native producer names, source documents, account
                # identifiers, digests and the internal BudgetEvidence type.
                return {key: value for key, value in diagnostics.items() if key in BUDGET_DIAGNOSTIC_FIELDS}
        except HTTPException as error:
            raise HTTPException(error.status_code, error.detail, headers={"Cache-Control": "no-store"}) from None
        except (TimeoutError, PyMongoError):
            raise HTTPException(503, {"code": "ai_management_budget_evidence_unavailable"},
                headers={"Cache-Control": "no-store"}) from None

    @router.put("/goals")
    async def save_goals(payload: Goals, actor=Depends(owner)):
        identity = actor["id"]
        previous = await goals_for(identity)
        if previous["revision"] != payload.expected_revision:
            raise HTTPException(409, {"code": "ai_management_revision_changed"})
        goals = payload.model_dump(exclude={"expected_revision"})
        row = {"user_id": identity, "revision": payload.expected_revision + 1, "goals": goals,
            "source": "native_signed_owner", "updated_at": datetime.now(timezone.utc).isoformat(),
            "history": [*(previous.get("history") or [])[-63:], {"revision": previous["revision"], "goals": previous["goals"], "updated_at": previous.get("updated_at")}],
            "advertising_authority_changed": False}
        if payload.expected_revision == 0:
            try:
                await db[SETTINGS].insert_one({"_id": identity, **row})
            except DuplicateKeyError:
                raise HTTPException(409, {"code": "ai_management_revision_changed"}) from None
        else:
            result = await db[SETTINGS].replace_one({"_id": identity, "user_id": identity, "revision": payload.expected_revision}, {"_id": identity, **row})
            if result.modified_count != 1:
                raise HTTPException(409, {"code": "ai_management_revision_changed"})
        return {"revision": row["revision"], "goals": goals, "advertising_authority_changed": False,
            "note": "financial_targets_do_not_activate_or_expand_any_native_ad_permission"}

    @router.post("/emergency-stop")
    async def stop(actor=Depends(owner)):
        # Stops team work and new automated dispatches. Existing provider ads
        # require their separately authorized native pause/readback operations.
        team = await runtime.set_emergency_stop(db, actor, actor["id"], True)
        ads = await ai_ads_authority.emergency_stop(db, actor["id"], actor["id"])
        return {"team": team, "ads_authority": ads, "provider_ads_paused": False,
            "scope": "team_jobs_and_new_ai_ad_dispatches;not_provider_delivery"}

    @router.post("/ads-authority/configure")
    async def configure(payload: Configure, actor=Depends(owner)):
        return await ai_ads_authority.configure_from_draft(db, actor["id"], actor["id"], payload.draft_id,
            payload.digest, expected_revision=payload.expected_revision)

    @router.post("/ads-authority/revoke")
    async def revoke(payload: Revoke, actor=Depends(owner)):
        return await ai_ads_authority.revoke(db, actor["id"], actor["id"], expected_revision=payload.expected_revision)

    return router
