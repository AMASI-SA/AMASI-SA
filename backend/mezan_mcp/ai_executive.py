"""Executive read orchestration inside the existing bounded decision snapshot.

The caller authenticates/revalidates owner and release and supplies one union
of canonical order facts. This module never opens another DB session, reloads
orders, invokes MCP, recalculates balances or requests background/provider work.
"""
from __future__ import annotations

from datetime import datetime, time as day_time, timedelta, timezone
import json
import re
from zoneinfo import ZoneInfo

from .ads_decision_profit import known_total, money, number
from .ads_decision_sources import fail

RIYADH = ZoneInfo("Asia/Riyadh")
SETTINGS = "mezan_ai_management_settings_v1"
TASKS = "mezan_ai_team_tasks_v1"
MEMORY = "mezan_ai_team_memory_v1"
SCHEDULES = "mezan_ai_team_schedules_v1"
CONTROL = "mezan_ai_team_control_v1"
RECOMMENDATIONS = "mezan_campaign_ai_recommendations_v1"
EXECUTIONS = "mezan_campaign_ai_executions_v1"
AUTHORITY = "mezan_ai_ads_authority_v1"
STATE = "operational_balance_states_v1"
FINANCE_MODEL = "operational_finance_read_models_v1"
WORKER_STATUS = "background_worker_status"
WORKER_PROOF_FIELDS = ("schema_version", "user_id", "source_git_sha", "release_id", "job_name", "running", "sampled_at", "stored_at", "expires_at")
LIMIT = 10


def _projection(*fields):
    return {"_id": 0, **{field: 1 for field in fields}}


# Root merges these exact projections into the shared read boundary. The two
# permanent owner documents use owner_id and an exact _id, never user_id aliases.
OWNER_DOCUMENTS = frozenset({STATE, FINANCE_MODEL})
SAVED_PROJECTIONS = {
    WORKER_STATUS: _projection(*("ai_team_saved_review." + name for name in WORKER_PROOF_FIELDS)),
    SETTINGS: _projection("user_id", "revision", "goals.daily_ads_cap_sar", "goals.monthly_min_profit_sar", "goals.ramadan_sales_goal_sar", "goals.ramadan_selling_days", "source", "updated_at"),
    TASKS: _projection("user_id", "task_id", "kind", "status", "created_at", "started_at", "finished_at", "next_attempt_at", "lease_until", "error_code"),
    MEMORY: _projection("user_id", "record_id", "record_type", "authority", "approval_status", "execution_authority", "created_at", "product_id", "campaign_id", "platform", "market_kind", "result.market_record.status"),
    SCHEDULES: _projection("user_id", "schedule_id", "kind", "revision", "state", "created_at", "updated_at"),
    CONTROL: _projection("user_id", "emergency_stop", "updated_at"),
    RECOMMENDATIONS: _projection("user_id", "snapshot_id", "generated_at", "recommendations.recommendation_id", "recommendations.provider", "recommendations.campaign_id", "recommendations.action", "recommendations.execution_status"),
    EXECUTIONS: _projection("user_id", "execution_id", "recommendation_id", "provider", "campaign_id", "action", "status", "started_at", "finished_at", "error_code"),
    AUTHORITY: _projection("user_id", "revision", "enabled", "emergency_stopped", "ever_activated", "daily_cap_halalas", "grants", "configuration_digest", "expires_at", "activation_version", "activation_revision", "activated_by", "activated_at"),
    STATE: _projection("owner_id", "revision", "status", "engine.as_of"),
    FINANCE_MODEL: {**_projection("owner_id", "schema", "ready_revision", "producer_release_id", "producer_source_sha", "updated_at", "update_state", "last_error_code", "snapshot.source_as_of", "snapshot.data_complete", "snapshot.source_issue_count", "snapshot.content_sha256", "snapshot.counts.summaries"),
        "snapshot.summaries": {"$slice": LIMIT + 1}},
}


def _instant(value, *, bson_utc=False):
    try:
        if bson_utc and isinstance(value, datetime) and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def required_periods(clock):
    stamp = _instant(clock)
    if stamp is None:
        raise ValueError("executive_clock_must_be_aware")
    today = stamp.astimezone(RIYADH).date()
    result = {}
    for label, first, last in (("today", today, today), ("yesterday", today - timedelta(days=1), today - timedelta(days=1)),
                                ("month_to_date", today.replace(day=1), today)):
        result[label] = {"from_date": first.isoformat(), "to_date": last.isoformat(), "timezone": "Asia/Riyadh", "now": stamp,
            "start": datetime.combine(first, day_time.min, RIYADH), "end": datetime.combine(last + timedelta(days=1), day_time.min, RIYADH)}
    return result


def _pick(row, fields):
    return {field: row[field] for field in fields if field in row}


def _error(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,99}", value) else None


def _saved_field(field, value):
    if field.endswith("_at"):
        stamp = _instant(value, bson_utc=True)
        return stamp.isoformat() if stamp else None
    if field == "revision":
        return value if type(value) is int and value >= 0 else None
    if field == "execution_authority":
        return value if type(value) is bool else None
    if field == "error_code":
        return _error(value)
    if field == "timezone":
        try:
            return value if isinstance(value, str) and len(value) <= 64 and ZoneInfo(value) else None
        except (ValueError, KeyError):
            return None
    if field == "currency":
        return value if isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) else None
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", value):
        from .security import sanitize_output
        return sanitize_output(value)
    return None


async def _page(db, collection, owner, query, fields, *, sort="created_at"):
    rows = await db[collection].find({"user_id": owner, **query}, _projection(*fields)).sort([(sort, -1)]).limit(LIMIT + 1).to_list(LIMIT + 1)
    return {"source": collection, "items": [{field: _saved_field(field, row[field]) for field in fields if field in row} for row in rows[:LIMIT]],
        "page_complete": len(rows) <= LIMIT, "next_offset": LIMIT if len(rows) > LIMIT else None,
        "matching_records": len(rows) if len(rows) <= LIMIT else None}


async def _financials(db, owner, principal, facts, source_gaps, periods):
    from .ads_decision_reports import business_profitability
    dated, missing = [], False
    seen = set()
    for fact in facts:
        identity = fact.get("order_key")
        if not isinstance(identity, str) or not identity or identity in seen:
            fail("executive_duplicate_or_missing_order_identity", 409)
        seen.add(identity)
        created = _instant(fact.get("order_created_at"))
        if created is None:
            missing = True
        else:
            dated.append((created, fact))
    cohort_gaps = sorted(set(source_gaps) | ({"order_created_instant_missing_for_period_partition"} if missing else set()))
    summaries = {}
    for name, period in periods.items():
        selected = [fact for stamp, fact in dated if period["start"] <= stamp < period["end"]]
        report = await business_profitability(db, owner, period, selected, principal.scopes)
        fields = ("confirmed_orders", "pending_orders", "cancelled_orders", "refunded_orders", "confirmed_sales_sar", "sales_ex_vat_sar", "sales_vat_sar", "cost_of_goods_sar", "gross_profit_sar", "shipping_cost_sar", "payment_fees_sar", "salaries_sar", "rentals_sar", "subscriptions_and_renewals_sar", "fixed_expenses_sar", "operating_expenses_sar", "advertising_spend_sar", "contribution_before_ads_sar", "contribution_after_ads_sar", "operating_profit_known_scope_sar", "net_profit_sar", "order_margin_before_shared_operating_expenses_sar", "native_order_margin_complete", "margin_scope", "margin_source_contract", "order_margin_after_ads_before_unallocated_expenses_sar", "expense_coverage_gaps", "margin_missing_data", "missing_data", "month_end_profit_forecast_sar", "available_experiment_budget_sar", "complete")
        summary = _pick(report, fields)
        confirmed = [fact for fact in selected if fact.get("confirmed") is True]
        summary.update(period={"from": period["start"].isoformat(), "to_exclusive": period["end"].isoformat(), "timezone": "Asia/Riyadh"},
            source="mezan_business_profitability:native_components", cohort_complete=not cohort_gaps,
            source_gaps=cohort_gaps, sales_basis="confirmed_native_order_creation_cohort;not_cash_collection",
            snapshot_read_requested_at=period["now"].isoformat(), freshness_basis="saved_native_evidence_not_live_provider",
            last_order_source_update=max((value.isoformat() for fact in selected if (value := _instant(fact.get("source_updated_at"), bson_utc=True))), default=None),
            known_confirmed_sales_subtotal_sar=known_total(confirmed, "revenue_sar") if confirmed else (0.0 if not cohort_gaps else None),
            detail_tool="mezan_business_profitability")
        if cohort_gaps:
            # Retain only explicitly labelled known subtotals from partial facts.
            for field in fields:
                if field.endswith("_sar") or field.endswith("_orders"):
                    summary[field] = None
            summary.update(complete=False, native_order_margin_complete=False)
        summaries[name] = summary
    return summaries


async def _balances(db, owner, release):
    import operational_finance_read_model as model
    from . import finance_read
    query = {"_id": owner, "owner_id": owner}
    source = await db[STATE].find_one(query) or {}
    row = await db[FINANCE_MODEL].find_one(query) or {}
    saved = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
    engine = source.get("engine") if isinstance(source.get("engine"), dict) else {}
    revision = source.get("revision")
    as_of = _instant(saved.get("source_as_of"))
    gaps = []
    if type(revision) is not int or revision < 0 or source.get("status") != "active":
        gaps.append("operational_source_not_certified_active")
    if (row.get("schema") != model.SCHEMA or type(row.get("ready_revision")) is not int
            or row.get("ready_revision") != revision or row.get("producer_release_id") != release.get("release_id")
            or row.get("producer_source_sha") != release.get("source_git_sha")):
        gaps.append("native_balance_cache_revision_or_release_unproven")
    if as_of is None or as_of != _instant(engine.get("as_of")):
        gaps.append("native_balance_source_timestamp_unproven")
    if saved.get("data_complete") is not True or type(saved.get("source_issue_count")) is not int or saved.get("source_issue_count") != 0:
        gaps.append("native_balance_coverage_incomplete")
    counts = saved.get("counts") if isinstance(saved.get("counts"), dict) else {}
    rows, count = saved.get("summaries"), counts.get("summaries")
    if (not isinstance(rows, list) or type(count) is not int or count < 0 or count > LIMIT or len(rows) != count
            or not re.fullmatch(r"[a-f0-9]{64}", str(saved.get("content_sha256")))):
        gaps.append("native_balance_summary_page_unproven")
    if not gaps:
        try:
            model.validate_page(rows, "summaries")
        except Exception as error:
            from fastapi import HTTPException
            if not isinstance(error, HTTPException):
                raise
            gaps.append("native_balance_summary_schema_invalid")
    sar = [item for item in rows or [] if isinstance(item, dict) and item.get("currency") == "SAR"] if not gaps else []
    if not gaps and len(sar) != 1:
        gaps.append("unique_sar_operational_summary_unavailable")
    selected = sar[0] if not gaps else {}
    fields = ("actual_liquidity", "receivable", "payable", "expected_receivable", "expected_payable", "confirmed", "settled", "outstanding", "custody_remaining", "operating_expenses_paid", "owner_withdrawals")
    # The validated native page already contains decimal strings or None.
    # Reformatting as floats would lose cents and native fractional precision.
    return {"source": model.COLLECTION, "source_revision": revision if type(revision) is int else None,
        "snapshot_revision": row.get("ready_revision") if type(row.get("ready_revision")) is int else None, "source_as_of": as_of.isoformat() if as_of else None,
        "snapshot_updated_at": _instant(row.get("updated_at"), bson_utc=True).isoformat() if _instant(row.get("updated_at"), bson_utc=True) else None,
        "certification": "native_ready_balances_revision_release_and_summary_page_contract", "complete": not gaps,
        "currency": "SAR", "amount_encoding": "native_decimal_string",
        "sar_balances": {field: selected.get(field) for field in fields} if not gaps else None,
        "update_state": row.get("update_state") if isinstance(row.get("update_state"), str) and row.get("update_state") in {"ready", "building", "failed", "pending", "deferred"} else "unknown",
        "last_error_code": _error(row.get("last_error_code")),
        "source_gaps": gaps, "financial_coverage_complete": False, "profit_or_available_ad_budget": False, "live_provider_verification": False,
        "detail_tool": "mezan_finance_balances"}


def _worker_now():
    return datetime.now(timezone.utc)


async def _worker_observation(db, owner, release):
    db.remaining_ms()
    unknown = {"worker_is_running": None,
        "worker_liveness_gap": "task_records_and_runtime_configuration_are_not_a_worker_heartbeat",
        "worker_observation": None}
    if (not isinstance(release, dict) or not isinstance(getattr(db, "release", None), dict)
            or any(type(release.get(name)) is not str or db.release.get(name) != release[name]
                   for name in ("source_git_sha", "release_id"))
            or re.fullmatch(r"[a-f0-9]{40}", release["source_git_sha"]) is None
            or re.fullmatch(r"rg5-[a-f0-9]{64}", release["release_id"]) is None):
        return unknown
    from pymongo.errors import PyMongoError
    from bson.errors import InvalidBSON
    try:
        rows = await db[WORKER_STATUS].find({"ai_team_saved_review.user_id": owner,
            "ai_team_saved_review.source_git_sha": release["source_git_sha"],
            "ai_team_saved_review.release_id": release["release_id"]}).sort([
                ("ai_team_saved_review.stored_at", -1)]).limit(LIMIT + 1).to_list(LIMIT + 1)
    except (PyMongoError, InvalidBSON):
        db.remaining_ms()
        return {**unknown, "worker_liveness_gap": "saved_review_heartbeat_read_unavailable"}
    # Do not turn a consumed/expired shared read budget into partial success.
    db.remaining_ms()
    clock = _worker_now()
    if len(rows) > LIMIT:
        return {**unknown, "worker_liveness_gap": "saved_review_heartbeat_page_incomplete"}
    valid = []
    for row in rows:
        proof = row.get("ai_team_saved_review")
        if (not isinstance(proof, dict) or set(proof) != set(WORKER_PROOF_FIELDS)
                or type(proof.get("schema_version")) is not int or proof["schema_version"] != 1
                or type(proof.get("running")) is not bool or proof["running"] is not True
                or any(type(proof.get(name)) is not str for name in ("user_id", "source_git_sha", "release_id", "job_name"))
                or proof["user_id"] != owner or proof["source_git_sha"] != release["source_git_sha"]
                or proof["release_id"] != release["release_id"] or proof["job_name"] != "mezan-ai-team-saved-evidence"
                or any(not isinstance(proof.get(name), datetime) for name in ("sampled_at", "stored_at", "expires_at"))):
            continue
        sampled, stored, expires = (_instant(proof[name], bson_utc=True) for name in ("sampled_at", "stored_at", "expires_at"))
        if (sampled is None or stored is None or expires is None
                or not sampled <= stored <= clock or not clock < expires
                or (clock - sampled).total_seconds() >= 45 or (clock - stored).total_seconds() >= 45
                or expires != min(sampled + timedelta(seconds=45), stored + timedelta(seconds=45))):
            continue
        valid.append((sampled, stored, expires))
    if not valid:
        return unknown
    sampled, stored, expires = max(valid)
    return {"worker_is_running": True, "worker_liveness_gap": None,
        "worker_observation": {"source": WORKER_STATUS, "sampled_at": sampled.isoformat(),
            "stored_at": stored.isoformat(), "expires_at": expires.isoformat(), "read_at": clock.isoformat(),
            "basis": "native_named_saved_review_task_owner_and_release_bound_sample",
            "continuous_execution_guaranteed": False, "task_completion_proven": False}}


async def _team(db, owner, clock, release):
    blocked = await _page(db, TASKS, owner, {"$or": [{"status": {"$in": ["failed", "retry_wait"]}},
        {"status": "running", "lease_until": {"$lte": clock}}]},
        ("task_id", "kind", "status", "created_at", "next_attempt_at", "error_code"))
    for item in blocked["items"]:
        item["error_code"] = _error(item.get("error_code"))
    proposals = await _page(db, MEMORY, owner, {"record_type": "experiment"},
        ("record_id", "record_type", "authority", "approval_status", "execution_authority", "created_at", "product_id", "campaign_id", "platform"))
    active = await _page(db, EXECUTIONS, owner, {"status": {"$in": ["running", "executing", "verification_required"]}},
        ("execution_id", "recommendation_id", "provider", "campaign_id", "action", "status", "started_at", "finished_at"), sort="started_at")
    schedules = await _page(db, SCHEDULES, owner, {"state": "pending_owner_activation"},
        ("schedule_id", "kind", "revision", "state", "created_at"))
    requests = await _page(db, MEMORY, owner, {"record_type": "owner_instruction_request", "approval_status": {"$ne": "approved"}},
        ("record_id", "record_type", "authority", "approval_status", "created_at"))
    pipeline = [{"$match": {"user_id": owner}}, {"$sort": {"generated_at": -1}}, {"$limit": 1},
        {"$unwind": "$recommendations"}, {"$match": {"recommendations.execution_status": "awaiting_approval"}},
        {"$project": {"_id": 0, "snapshot_id": 1, "generated_at": 1,
            **{field: "$recommendations." + field for field in ("recommendation_id", "provider", "campaign_id", "action", "execution_status")}}}, {"$limit": LIMIT + 1}]
    recommendations = await db[RECOMMENDATIONS].aggregate(pipeline).to_list(LIMIT + 1)
    control = await db[CONTROL].find_one({"user_id": owner})
    worker = await _worker_observation(db, owner, release)
    return {"blocked_tasks": blocked, "experiment_proposals": proposals, "native_in_flight_actions": active,
        "running_experiments": None, "experiment_execution_source_gap": "no_native_link_from_experiment_proposal_to_verified_running_execution",
        "pending_owner_decisions": {"schedules": schedules, "instruction_requests": requests,
            "recommendations": {"source": RECOMMENDATIONS, "scope": "latest_native_recommendation_snapshot_only", "items": [{field: _saved_field(field, value) for field, value in row.items()} for row in recommendations[:LIMIT]],
                "page_complete": len(recommendations) <= LIMIT, "next_offset": LIMIT if len(recommendations) > LIMIT else None}},
        "emergency_stop": control.get("emergency_stop") if control and type(control.get("emergency_stop")) is bool else None,
        **worker,
        "detail_tools": ["mezan_ai_tasks", "mezan_ai_experiments_history", "mezan_ai_decisions_history", "mezan_ai_schedules"]}


async def build(db, owner, principal, *, facts, source_gaps, clock, release, selected_dashboard=None):
    """Use the caller's single owner-bound snapshot and shared source budget."""
    if getattr(db, "owner", None) != owner or getattr(principal, "tenant_id", None) != owner:
        fail("executive_owner_boundary_mismatch", 403)
    stamp = _instant(clock)
    if stamp is None:
        raise ValueError("executive_clock_must_be_aware")
    periods = required_periods(stamp)
    financials = await _financials(db, owner, principal, facts, source_gaps, periods)
    balances = await _balances(db, owner, release)
    team = await _team(db, owner, stamp, release)
    from ai_management_routes import DEFAULT_GOALS
    from . import ai_ads_authority
    from .ads_decision_marketing import ACCOUNTS
    row = await db[SETTINGS].find_one({"user_id": owner, "_id": owner})
    stored_goals = row.get("goals") if row and isinstance(row.get("goals"), dict) else {} if row else DEFAULT_GOALS
    goals = {key: stored_goals.get(key) if type(stored_goals.get(key)) is int and (1 if key == "ramadan_selling_days" else 0) <= stored_goals[key] <= (366 if key == "ramadan_selling_days" else 15000 if key == "daily_ads_cap_sar" else 100000000) else None for key in DEFAULT_GOALS}
    goal_status = {"revision": _saved_field("revision", row.get("revision")) if row else 0,
        "source": row.get("source") if row and isinstance(row.get("source"), str) and row.get("source") in {"native_signed_owner", "owner_project_spec_20261226"} else "unknown_saved_source" if row else "owner_project_spec_20261226",
        "updated_at": _saved_field("updated_at", row.get("updated_at")) if row else None, "goals": goals, "planning_targets_only": True,
        "source_gaps": ["owner_goal_schema_incomplete"] if any(value is None for value in goals.values()) else [],
        "advertising_authority_changed": False}
    try:
        authority = await ai_ads_authority.read_status(db, owner, now=stamp)
        authority = _pick(authority, ("revision", "enabled", "emergency_stopped", "effective_enabled", "runtime_enabled", "activation_valid", "daily_cap_sar", "expires_at", "installed_platform_fences", "missing_platform_fences", "hard_spend_cap_guaranteed", "status_is_live_spend_observation", "as_of"))
        for field in ("expires_at", "as_of"):
            value = _instant(authority.get(field))
            authority[field] = value.isoformat() if value else None
        for field in ("enabled", "emergency_stopped", "effective_enabled", "runtime_enabled", "activation_valid", "hard_spend_cap_guaranteed", "status_is_live_spend_observation"):
            authority[field] = authority.get(field) if type(authority.get(field)) is bool else None
        authority["revision"] = _saved_field("revision", authority.get("revision"))
    except (TypeError, ValueError, KeyError, AttributeError):
        authority = {"effective_enabled": None, "daily_cap_sar": None, "source_gap": "native_ad_authority_schema_invalid", "hard_spend_cap_guaranteed": False}
    integrations = await _page(db, ACCOUNTS, owner, {}, ("provider", "ad_account_id", "external_account_id", "currency", "timezone", "connection_status", "last_sync_at"), sort="provider")
    for item in integrations["items"]:
        item["last_sync_at"] = _instant(item.get("last_sync_at"), bson_utc=True).isoformat() if _instant(item.get("last_sync_at"), bson_utc=True) else None
        item["live_provider_verification"] = False
    integrations["scope"] = "saved_integration_accounts_only_not_all_service_health"
    integrations["attention_required"] = [item for item in integrations["items"] if item.get("connection_status") in {"error", "disconnected", "expired", "reconnect_required"}]
    month = financials["month_to_date"]
    actual, target = number(month.get("net_profit_sar")), number(goals.get("monthly_min_profit_sar"))
    progress = {"actual_month_to_date_net_profit_sar": money(actual), "monthly_min_profit_target_sar": money(target),
        "monthly_profit_progress_percent": money(actual / target * 100) if actual is not None and target is not None and target > 0 else None,
        "monthly_profit_shortfall_sar": money(max(0, target - actual)) if actual is not None and target is not None else None,
        "month_to_date_confirmed_sales_sar": month.get("confirmed_sales_sar"), "ramadan_sales_progress_percent": None,
        "source_gaps": (["actual_business_net_profit_unproven"] if actual is None else []) + ["ramadan_calendar_window_not_configured"],
        "zero_profit_target_basis": "break_even_not_a_percentage", "targets_grant_no_execution_authority": True}
    gaps = sorted(set(source_gaps) | set(balances["source_gaps"]) | set(progress["source_gaps"]) | set(goal_status["source_gaps"]) |
        ({authority["source_gap"]} if authority.get("source_gap") else set()) |
        {gap for gap in (team["experiment_execution_source_gap"], team["worker_liveness_gap"]) if gap is not None})
    result = {"financials": financials, "operational_balances": balances, "team": team, "integrations": integrations,
        "planning_goals": goal_status, "advertising_authority": authority, "monthly_goal_progress": progress,
        "selected_period_decision": selected_dashboard,
        "data_completeness": {"complete": False, "percentage": None, "source_gaps": gaps,
            "sections": {"order_cohorts": all(value["cohort_complete"] for value in financials.values()),
                "native_order_margin": month.get("native_order_margin_complete") is True, "business_net_profit": actual is not None,
                "operational_balances": balances["complete"], "integrations_page": integrations["page_complete"],
                "running_experiments": False, "worker_liveness": team["worker_is_running"] is True},
            "basis": "separate_cohort_cost_margin_balance_attribution_and_live_service_coverage"},
        "executive_observed_at": stamp.isoformat(), "executive_source_consistency": "financial_and_saved_context:caller_owner_bound_snapshot;selected_inventory:separate_native_generation_fence;no_live_provider_reads",
        "detail_tools": {"sales_and_profit": "mezan_business_profitability", "balances_and_obligations": "mezan_finance_balances", "advertising": "mezan_ads_decision_dashboard", "inventory": "mezan_inventory_availability", "tasks": "mezan_ai_tasks", "experiments": "mezan_ai_experiments_history", "owner_decisions": "mezan_ai_decisions_history"},
        "provider_writes": False, "financial_writes": False, "paid_model_calls": False, "unknown_is_zero": False}
    from mezan_ai_team_runtime import json_value
    # Context fields are individually projected and typed above. Do not run the
    # generic depth/list clipper over already canonical financial structures.
    result = json_value(result)
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 512 * 1024:
        fail("response_capacity")
    return result
