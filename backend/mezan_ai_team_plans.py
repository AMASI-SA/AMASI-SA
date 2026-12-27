"""Owner-reviewed AMASI defaults on the existing deterministic team runtime.

This module stores a review plan and source-event cursors, never a second job
queue. All executable work uses native schedules/tasks and saved evidence only.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from pymongo.errors import DuplicateKeyError

import mezan_ai_team_runtime as runtime

PLANS = "mezan_ai_team_plans_v1"
SOURCE_SPEC = "AMASI-AI-MANAGEMENT-20261226"
TEMPLATE_VERSION = 1
GOAL_KEYS = ("daily_ads_cap_sar", "monthly_min_profit_sar", "ramadan_sales_goal_sar", "ramadan_selling_days")

# These are read-only capabilities already owned by the native runtime. Neither
# Campaign AI's separately scheduled paid/shadow jobs nor provider jobs change.
DEFAULTS = (
    ("budget_15m", "مراقبة سقف الإنفاق والمخاطر", "saved_budget_review", {"cadence": "interval", "interval_minutes": 15}, "today"),
    ("performance_hourly", "قراءة أداء الحملات وربط الطلبات المحفوظة", "saved_campaign_review", {"cadence": "interval", "interval_minutes": 60}, "today"),
    ("campaigns_2h", "مراجعة فرص الإيقاف والتوسع دون تنفيذ", "saved_campaign_review", {"cadence": "interval", "interval_minutes": 120}, "today"),
    ("yesterday_07", "مراجعة النتائج المالية لليوم السابق", "saved_finance_review", {"cadence": "daily", "hour": 7}, "yesterday"),
    ("inventory_12", "مراجعة جاهزية نسخة المخزون ومصادرها", "saved_inventory_review", {"cadence": "daily", "hour": 12}, "today"),
    ("finance_13", "مراجعة أرباح وتكاليف اليوم", "saved_finance_review", {"cadence": "daily", "hour": 13}, "today"),
    ("digest_23", "تلخيص نتائج المهام وحالات التعثر", "team_digest", {"cadence": "daily", "hour": 23}, "today"),
)
OWNER_REVIEWS = (
    ("market_08", "8 صباحًا", "تحليل السوق والمنافسين", "external_research_and_cost_policy_require_owner_review"),
    ("products_10", "10 صباحًا", "تطوير المنتجات والبكجات", "product_proposals_require_content_and_pricing_review"),
    ("creative_15", "3 عصرًا", "مراجعة الإبداع والمحتوى", "creative_rights_and_generation_costs_require_owner_review"),
    ("pages_17", "5 مساءً", "تحسين صفحات المنتجات والعروض", "store_content_changes_require_separate_native_preview"),
    ("experiments_19", "7 مساءً", "مراجعة التجارب المؤهلة", "experiments_require_separate_native_evidence_and_authority"),
    ("strategy_weekly", "أسبوعيًا", "المراجعة الاستراتيجية", "strategy_has_no_approved_deterministic_executor"),
    ("closing_monthly", "شهريًا", "الإقفال والمراجعة المالية", "accounting_close_requires_existing_accounting_workflow"),
)


class _SessionCollection:
    """Pass one native transaction through the runtime's existing functions."""
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    def __getattr__(self, name):
        if name not in {"find_one", "insert_one", "update_one", "find_one_and_update"}:
            raise AttributeError(name)
        method = getattr(self.collection, name)
        def call(*args, **kwargs):
            kwargs["session"] = self.session
            return method(*args, **kwargs)
        return call


class _SessionDB:
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        return _SessionCollection(self.db[name], self.session)

    @property
    def users(self):
        return self["users"]


def _plan_id(owner):
    return runtime.key(owner, "amasi-default-plan:v1")


async def _owner(db, actor, owner):
    if not isinstance(actor, dict) or actor.get("id") != owner or actor.get("role") != "owner" or not await runtime.owner_available(db, owner):
        raise ValueError("owner_required")


async def _ensure_control(db, owner):
    try:
        await db[runtime.CONTROL].update_one({"_id": runtime.key(owner, "control"), "user_id": owner},
            {"$setOnInsert": {"emergency_stop": False}}, upsert=True)
    except DuplicateKeyError:
        # Concurrent initial preparations share the same owner fence.
        pass


async def _fence(db, owner, *, active=False):
    query = {"_id": runtime.key(owner, "control"), "user_id": owner}
    if active:
        query["emergency_stop"] = {"$ne": True}
    result = await db[runtime.CONTROL].update_one(query, {"$set": {"plan_checked_at": runtime.now()}})
    if result.matched_count != 1:
        raise ValueError("team_emergency_stop" if active else "plan_control_changed")


async def _goal_policy(db, owner):
    from ai_management_routes import DEFAULT_GOALS, SETTINGS
    row = await db[SETTINGS].find_one({"_id": owner, "user_id": owner}, {"revision": 1, "goals": 1})
    source = row.get("goals") if row else DEFAULT_GOALS
    return {"revision": row.get("revision") if row else 0,
        "goals": {name: (source or {}).get(name) for name in GOAL_KEYS},
        "purpose": "planning_targets_only_no_execution_grant", "hard_daily_ads_limit_sar": 15000}


def _context(plan):
    return {"plan_id": plan["plan_id"], "plan_revision": plan["revision"], "source_spec": SOURCE_SPEC,
        "timezone": "Asia/Riyadh", "calendar_stage": "pre_ramadan_readiness",
        "goal_policy": deepcopy(plan["goal_policy"]), "paid_model_calls": False,
        "provider_execution": False, "financial_writes": False}


async def _public(db, owner, plan):
    from mezan_mcp.ai_team import _native_lookup_id
    if not plan:
        return {"prepared": False, "plan_id": _plan_id(owner), "entries": [], "owner_review_items": [],
            "owner_activation_required": True, "paid_model_calls": False, "advertising_authority_changed": False}
    entries, native_schedule_ids = [], []
    for template in plan["entries"]:
        native = await db[runtime.SCHEDULES].find_one({"_id": template["schedule_id"], "user_id": owner})
        native_id = _native_lookup_id(native, owner, "schedule_id")
        native_schedule_ids.append(native_id if native_id is not None and native_id == template.get("schedule_id")
            and native.get("kind") == template.get("kind") else None)
        entries.append({**template, "schedule_revision": native.get("revision") if native else None,
            "state": native.get("state") if native else "missing",
            "approved_plan_revision": (native.get("plan_context") or {}).get("plan_revision") if native and native.get("state") == "active" else None,
            "approved_goal_policy_revision": ((native.get("plan_context") or {}).get("goal_policy") or {}).get("revision") if native and native.get("state") == "active" else None,
            "schedule": native.get("schedule") if native else template["schedule"],
            "parameters": native.get("parameters") if native else template["parameters"]})
    result = runtime.safe_result({"prepared": True, "plan_id": plan["plan_id"], "revision": plan["revision"],
        "template_version": TEMPLATE_VERSION, "source_spec": SOURCE_SPEC, "timezone": "Asia/Riyadh",
        "goal_policy": plan["goal_policy"], "calendar_stage": "pre_ramadan_readiness", "entries": entries,
        "owner_review_items": plan["owner_review_items"], "event_catch_up_enabled": plan.get("event_catch_up_enabled", False),
        "owner_activation_required": True, "paid_model_calls": False, "provider_execution": False,
        "advertising_authority_changed": False, "created_at": plan["created_at"], "updated_at": plan["updated_at"]})
    if (isinstance(owner, str) and owner and plan.get("user_id") == owner
            and plan.get("record_kind") == "plan" and plan.get("_id") == plan.get("plan_id") == _plan_id(owner)):
        result["plan_id"] = plan["plan_id"]
    for entry, native_id in zip(result["entries"], native_schedule_ids):
        if native_id is not None:
            entry["schedule_id"] = native_id
    if len(runtime.canonical(result).encode()) > 32768:
        raise ValueError("task_result_capacity")
    return result


async def read_default_plan(db, actor, owner):
    await _owner(db, actor, owner)
    return await _public(db, owner, await db[PLANS].find_one({"_id": _plan_id(owner), "user_id": owner, "record_kind": "plan"}))


async def prepare_default_plan(db, actor, owner):
    """Persist once; preparing or refreshing targets never starts a task."""
    await _owner(db, actor, owner)
    await _ensure_control(db, owner)
    async def prepare(session):
        tx = _SessionDB(db, session)
        await _owner(tx, actor, owner)
        await _fence(tx, owner)
        existing = await tx[PLANS].find_one({"_id": _plan_id(owner), "user_id": owner, "record_kind": "plan"})
        goals = await _goal_policy(tx, owner)
        if existing and existing["goal_policy"] == goals:
            return existing
        if existing:
            # Re-review changed targets without changing native activation or
            # overwriting the context of an already running schedule revision.
            history = [*(existing.get("review_history") or [])[-31:],
                {"revision": existing["revision"], "goal_policy": existing["goal_policy"]}]
            updated = {**existing, "revision": existing["revision"] + 1, "goal_policy": goals,
                "updated_at": runtime.now(), "review_history": history}
            await tx[PLANS].update_one({"_id": existing["_id"], "user_id": owner, "revision": existing["revision"]},
                {"$set": {k: updated[k] for k in ("revision", "goal_policy", "updated_at", "review_history")}})
            return updated
        plan = {"_id": _plan_id(owner), "plan_id": _plan_id(owner), "user_id": owner, "record_kind": "plan",
            "revision": 1, "goal_policy": goals, "template_version": TEMPLATE_VERSION,
            "created_at": runtime.now(), "updated_at": runtime.now(), "entries": [], "event_catch_up_enabled": False,
            "owner_review_items": [{"entry_id": entry_id, "requested_time": clock, "title": title,
                "reason": reason, "queueable": False, "state": "owner_review_required"}
                for entry_id, clock, title, reason in OWNER_REVIEWS]}
        for entry_id, title, kind, schedule, period_mode in DEFAULTS:
            name = "amasi-plan-v1:" + entry_id
            schedule_id = runtime.key(owner, "schedule:" + name)
            args = {"days": 1, "period_mode": period_mode}
            native = await tx[runtime.SCHEDULES].find_one({"_id": schedule_id, "user_id": owner})
            content_hash = runtime.key(owner, runtime.canonical({"kind": kind,
                "schedule": runtime.validate_schedule(schedule), "parameters": runtime.parameters(args)}))
            if native:
                if native.get("request_hash") != content_hash or (native.get("plan_context") or {}).get("plan_id") not in (None, plan["plan_id"]):
                    raise ValueError("plan_schedule_namespace_conflict")
            else:
                await runtime.save_schedule(tx, owner, name, kind, schedule, args)
            await tx[runtime.SCHEDULES].update_one({"_id": schedule_id, "user_id": owner},
                {"$set": {"plan_context": {**_context(plan), "entry_id": entry_id}}})
            plan["entries"].append({"entry_id": entry_id, "title": title, "schedule_id": schedule_id,
                "kind": kind, "schedule": runtime.validate_schedule(schedule), "parameters": args,
                "coverage": "readiness_and_source_freshness_only" if kind == "saved_inventory_review" else "saved_native_evidence_only"})
        await tx[PLANS].insert_one(plan)
        return plan
    plan = await runtime.transaction(db, prepare)
    return await _public(db, owner, plan)


async def _runtime_ready(db, owner):
    from mezan_mcp import finance_read
    from operational_finance_read_model import configured_identity
    if not runtime.worker_enabled() or not finance_read.enabled():
        raise ValueError("plan_runtime_not_ready")
    try:
        identity = configured_identity()
        if identity.tenant_id != owner or await finance_read.authorize(db, identity, deadline=time.monotonic() + 3) != owner:
            raise ValueError("plan_runtime_not_ready")
        finance_read.release_identity()
    except HTTPException:
        raise ValueError("plan_runtime_not_ready") from None


async def activate_selected_plan(db, actor, owner, *, expected_plan_revision, selections, enable_event_catch_up=False):
    """Atomically approve exact native revisions. MCP has no activation path."""
    await _owner(db, actor, owner)
    if type(expected_plan_revision) is not int or expected_plan_revision < 1 or type(enable_event_catch_up) is not bool:
        raise ValueError("plan_request_invalid")
    if not isinstance(selections, dict) or not 1 <= len(selections) <= len(DEFAULTS) or any(
            not isinstance(sid, str) or len(sid) != 64 or type(rev) is not int or rev < 1 for sid, rev in selections.items()):
        raise ValueError("plan_selection_invalid")
    await _runtime_ready(db, owner)
    await _ensure_control(db, owner)
    intent = runtime.key(owner, runtime.canonical({"plan_revision": expected_plan_revision,
        "selections": selections, "event_catch_up": enable_event_catch_up}))
    async def activate(session):
        tx = _SessionDB(db, session)
        await _owner(tx, actor, owner)
        await _fence(tx, owner, active=True)
        plan = await tx[PLANS].find_one({"_id": _plan_id(owner), "user_id": owner, "record_kind": "plan"})
        if not plan:
            raise ValueError("plan_not_prepared")
        allowed = {entry["schedule_id"]: entry for entry in plan["entries"]}
        if set(selections) - set(allowed) or any(allowed[sid]["kind"] not in runtime.KINDS for sid in selections):
            raise ValueError("plan_selection_invalid")
        native_rows = {sid: await tx[runtime.SCHEDULES].find_one({"_id": sid, "user_id": owner}) for sid in selections}
        replay = (plan.get("last_activation") or {}).get("intent") == intent
        if replay:
            for sid, revision in selections.items():
                if not native_rows[sid] or native_rows[sid].get("revision") != revision + 1 or native_rows[sid].get("state") != "active":
                    raise ValueError("plan_revision_changed")
            return plan, True
        if plan["revision"] != expected_plan_revision:
            raise ValueError("plan_revision_changed")
        if plan["goal_policy"] != await _goal_policy(tx, owner):
            raise ValueError("plan_goal_policy_changed_prepare_again")
        for sid, revision in selections.items():
            row = native_rows[sid]
            template = allowed[sid]
            if (not row or row.get("revision") != revision or row.get("kind") != template["kind"]
                    or row.get("schedule") != template["schedule"] or row.get("parameters") != template["parameters"]):
                raise ValueError("plan_revision_changed")
        activated = {}
        for sid, revision in selections.items():
            result = await runtime.activate_schedule(db, actor, owner, sid, revision, True, session=session)
            activated[sid] = result["revision"]
            await tx[runtime.SCHEDULES].update_one({"_id": sid, "user_id": owner, "revision": result["revision"]},
                {"$set": {"plan_context": {**_context(plan), "entry_id": allowed[sid]["entry_id"]}}})
        changes = {"revision": plan["revision"] + 1, "updated_at": runtime.now(),
            "event_catch_up_enabled": enable_event_catch_up, "event_schedules": activated,
            "last_activation": {"intent": intent, "schedule_revisions": activated, "at": runtime.now(), "actor_id": owner}}
        await tx[PLANS].update_one({"_id": plan["_id"], "user_id": owner, "revision": plan["revision"]}, {"$set": changes})
        return {**plan, **changes}, False
    plan, replay = await runtime.transaction(db, activate)
    return {**(await _public(db, owner, plan)), "idempotent_replay": replay}


async def _reserve_event(db, owner, plan, schedule, source_hash, stamp):
    """Persist an exact coalesced observation before enqueue, for crash replay."""
    sid, revision = schedule["schedule_id"], schedule["revision"]
    cursor_id = runtime.key(owner, "plan-event:" + sid + ":" + str(revision))
    async def reserve(session):
        tx = _SessionDB(db, session)
        await _fence(tx, owner, active=True)
        live_plan = await tx[PLANS].find_one({"_id": plan["_id"], "user_id": owner,
            "revision": plan["revision"], "event_catch_up_enabled": True})
        live = await tx[runtime.SCHEDULES].find_one({"_id": sid, "user_id": owner, "state": "active", "revision": revision})
        if not live_plan or not live or not await runtime.owner_available(tx, owner):
            return None
        cursor = await tx[PLANS].find_one({"_id": cursor_id, "user_id": owner, "record_kind": "event_cursor"})
        if cursor and cursor.get("pending"):
            return cursor
        if cursor and (cursor.get("source_hash") == source_hash or stamp < runtime.aware(cursor["queued_at"]) + timedelta(minutes=15)):
            return None
        slot = runtime.latest_slot({"cadence": "interval", "interval_minutes": 15}, stamp)
        pending = {"_id": cursor_id, "user_id": owner, "record_kind": "event_cursor", "pending": True,
            "source_hash": source_hash, "queued_at": stamp, "idempotency_key": "event:" + cursor_id + ":" + slot.isoformat(),
            "source_observation": "native_header_change_only"}
        if cursor:
            await tx[PLANS].update_one({"_id": cursor_id, "user_id": owner}, {"$set": {k: v for k, v in pending.items() if k != "_id"}})
        else:
            await tx[PLANS].insert_one(pending)
        return pending
    return await runtime.transaction(db, reserve)


async def catch_up_operational_events(db, owner, *, clock=None):
    """Coalesce changed local source headers into the approved native queue.

Only the newest observed version matters. There is no historical backfill and
no external refresh. A crash after enqueue reuses the exact native task ID.
"""
    if not runtime.worker_enabled() or not await runtime.owner_available(db, owner) or await runtime.emergency_stopped(db, owner):
        return 0
    plan = await db[PLANS].find_one({"_id": _plan_id(owner), "user_id": owner, "record_kind": "plan", "event_catch_up_enabled": True})
    if not plan:
        return 0
    from mezan_mcp.inventory_read import COLLECTION as INVENTORY
    stamp = runtime.aware(clock or runtime.now())
    count = 0
    for entry in plan["entries"]:
        if entry["entry_id"] not in {"finance_13", "inventory_12"}:
            continue
        sid = entry["schedule_id"]
        revision = (plan.get("event_schedules") or {}).get(sid)
        schedule = await db[runtime.SCHEDULES].find_one({"_id": sid, "user_id": owner, "state": "active", "revision": revision}) if revision else None
        if not schedule:
            continue
        if entry["entry_id"] == "finance_13":
            source = await db["operational_balance_states_v1"].find_one({"_id": owner, "owner_id": owner}, {"revision": 1}, max_time_ms=1000)
            source_version = source.get("revision") if source else None
        else:
            source = await db[INVENTORY].find_one({"_id": owner, "owner_id": owner}, {"ready.generation": 1}, max_time_ms=1000)
            source_version = (source.get("ready") or {}).get("generation") if source else None
        if source_version is None:
            continue
        source_hash = runtime.key(owner, runtime.canonical(source_version))
        cursor = await _reserve_event(db, owner, plan, schedule, source_hash, stamp)
        if not cursor:
            continue
        task = await runtime.enqueue(db, owner, schedule["kind"], cursor["idempotency_key"],
            schedule["parameters"], schedule_id=sid, schedule_revision=revision)
        # Retain precisely the source version reserved before enqueue. A newer
        # source arriving during a crash is eligible after the coalescing gap.
        result = await db[PLANS].update_one({"_id": cursor["_id"], "user_id": owner,
                "pending": True, "idempotency_key": cursor["idempotency_key"]},
            {"$set": {"pending": False, "task_id": task["task_id"]}})
        if result.modified_count:
            count += 1
    return count


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PreparePlan(_Body):
    pass


class ScheduleSelection(_Body):
    schedule_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_revision: StrictInt = Field(ge=1)


class ActivatePlan(_Body):
    expected_plan_revision: StrictInt = Field(ge=1)
    selections: list[ScheduleSelection] = Field(min_length=1, max_length=7)
    enable_event_catch_up: StrictBool = False


def make_team_plan_router(db, *, auth_dependency=None):
    router = APIRouter(prefix="/ai-management/team/default-plan", tags=["amasi-team-plan"])
    async def owner(request: Request):
        from mezan_mcp import ai_team
        from auth import get_current_user_from_db
        if not ai_team.enabled():
            raise HTTPException(404, {"code": "team_plan_unavailable"})
        actor = await (auth_dependency(request) if auth_dependency else get_current_user_from_db(request, db))
        try:
            await _owner(db, actor, actor.get("id"))
        except ValueError:
            raise HTTPException(403, {"code": "team_plan_owner_required"}) from None
        return actor
    async def writable(actor=Depends(owner)):
        from mezan_mcp import ai_team
        if not ai_team.write_enabled():
            raise HTTPException(403, {"code": "team_plan_write_disabled"})
        return actor
    @router.get("")
    async def status(actor=Depends(owner)):
        return await read_default_plan(db, actor, actor["id"])
    @router.post("/prepare")
    async def prepare(_payload: PreparePlan, actor=Depends(writable)):
        try:
            return await prepare_default_plan(db, actor, actor["id"])
        except ValueError as exc:
            raise HTTPException(409, {"code": str(exc)}) from None
    @router.post("/activate")
    async def activate(payload: ActivatePlan, actor=Depends(writable)):
        if len({item.schedule_id for item in payload.selections}) != len(payload.selections):
            raise HTTPException(422, {"code": "plan_duplicate_selection"})
        try:
            return await activate_selected_plan(db, actor, actor["id"], expected_plan_revision=payload.expected_plan_revision,
                selections={item.schedule_id: item.expected_revision for item in payload.selections}, enable_event_catch_up=payload.enable_event_catch_up)
        except ValueError as exc:
            raise HTTPException(409, {"code": str(exc)}) from None
    return router
