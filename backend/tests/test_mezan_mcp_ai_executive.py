"""Executive aggregation under the production read-only owner/source budget."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import hashlib
import os
from pathlib import Path

from bson import BSON
import httpx
import time
import uuid

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.read_concern import ReadConcern
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h
from mezan_mcp import ai_executive as executive
from mezan_mcp.ads_decision_sources import DecisionDatabase
from mezan_mcp.security import Principal
import operational_finance_read_model as finance_model

OWNER = "executive-owner"
PRINCIPAL = Principal("executive-subject", OWNER, frozenset({"mezan:read", "mezan:finance:read"}))
CLOCK = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)
RELEASE = {"release_id": "rg5-" + "a" * 64, "source_git_sha": "b" * 40}


@pytest_asyncio.fixture
async def db(mongo_uri, monkeypatch):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "ai_executive_test_" + uuid.uuid4().hex
    data = client[name]
    monkeypatch.setenv("MEZAN_AI_ADS_AUTHORITY_ENABLED", "false")
    await data.users.insert_many([{"id": OWNER, "role": "owner"}, {"id": "other-owner", "role": "owner"}])
    yield data
    await client.drop_database(name)
    client.close()


def fact(identity, created, *, sales=100, confirmed=True):
    return {"order_key": identity, "order_created_at": created, "confirmed": confirmed,
        "status_category": "confirmed" if confirmed else "pending", "revenue_sar": sales,
        "revenue_ex_vat_sar": sales, "sales_vat_sar": 0, "product_cost_sar": 20,
        "shipping_cost_sar": 5, "payment_fees_sar": 2, "execution_cost_sar": None,
        "profit_before_ads_sar": None, "order_margin_before_shared_operating_expenses_sar": sales - 27,
        "native_order_margin_complete": confirmed, "products": [], "missing_data": ["direct_operating_expense_coverage_unproven"],
        "margin_missing_data": [], "expense_coverage_gaps": ["shared_expenses_not_allocated"]}


async def build(db, facts=(), source_gaps=(), **changes):
    async with await db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            scoped = DecisionDatabase(db, OWNER, session=session, deadline=time.monotonic() + 15)
            result = await executive.build(scoped, OWNER, PRINCIPAL, facts=list(facts), source_gaps=list(source_gaps),
                clock=CLOCK, release=RELEASE, **changes)
            return result, scoped


async def ready_balances(db, *, sar_summary=None):
    # Use the native projector, not a hand-assembled summary schema.
    report = {"status": "active", "as_of": CLOCK.isoformat(), "parties": [], "issues": [],
        "summaries": {"SAR": sar_summary if sar_summary is not None else {
            "actual_liquidity": "1000.00", "payable": "250.00", "receivable": "125.00"}}}
    snapshot = finance_model.build_snapshot_from_report(report, OWNER)
    await db[executive.STATE].insert_one({"_id": OWNER, "owner_id": OWNER, "revision": 7, "status": "active", "engine": {"as_of": CLOCK.isoformat()}})
    await db[executive.FINANCE_MODEL].insert_one({"_id": OWNER, "owner_id": OWNER, "schema": finance_model.SCHEMA,
        "ready_revision": 7, "producer_release_id": RELEASE["release_id"], "producer_source_sha": RELEASE["source_git_sha"],
        "snapshot": snapshot, "updated_at": CLOCK, "update_state": "ready"})


def test_riyadh_windows_cover_year_boundary_without_calendar_guessing():
    periods = executive.required_periods(CLOCK)
    assert periods["today"]["from_date"] == "2027-01-01"
    assert periods["yesterday"]["from_date"] == "2026-12-31"
    assert periods["month_to_date"]["from_date"] == "2027-01-01"
    assert periods["today"]["start"].astimezone(timezone.utc).isoformat() == "2026-12-31T21:00:00+00:00"
    with pytest.raises(ValueError, match="aware"):
        executive.required_periods(datetime(2027, 1, 1))


@pytest.mark.asyncio
async def test_true_today_yesterday_month_slices_reuse_facts_and_preserve_narrow_margin(db):
    facts = [fact("yesterday", "2026-12-31T20:59:59+00:00", sales=80),
        fact("today", "2026-12-31T21:00:00+00:00", sales=200),
        fact("pending", "2027-01-01T00:00:00+00:00", sales=900, confirmed=False),
        fact("outside", "2026-12-30T20:00:00+00:00", sales=500)]
    before = deepcopy(facts)
    result, scope = await build(db, facts)
    finances = result["financials"]
    assert finances["today"]["confirmed_sales_sar"] == finances["month_to_date"]["confirmed_sales_sar"] == 200
    assert finances["yesterday"]["confirmed_sales_sar"] == 80
    assert finances["today"]["pending_orders"] == 1
    assert finances["today"]["order_margin_before_shared_operating_expenses_sar"] == 173
    assert finances["today"]["net_profit_sar"] is None
    assert finances["today"]["contribution_before_ads_sar"] is None
    assert "unified_orders" not in scope.evidence  # Caller loaded the union once.
    assert scope.bytes <= 16 * 1024 * 1024 and scope.rows <= 20000
    assert facts == before and result["paid_model_calls"] is False and result["financial_writes"] is False


@pytest.mark.asyncio
async def test_undated_or_source_incomplete_facts_never_become_zero_sales_or_profit(db):
    result, _ = await build(db, [fact("undated", None)])
    assert all(value["confirmed_sales_sar"] is None and value["net_profit_sar"] is None
        and value["cohort_complete"] is False for value in result["financials"].values())
    assert "order_created_instant_missing_for_period_partition" in result["financials"]["today"]["source_gaps"]
    with pytest.raises(HTTPException) as captured:
        await build(db, [fact("same", CLOCK.isoformat()), fact("same", CLOCK.isoformat())])
    assert captured.value.status_code == 409


@pytest.mark.asyncio
async def test_operational_obligations_require_actual_native_projection_and_all_proofs(db):
    await ready_balances(db)
    result, _ = await build(db)
    balances = result["operational_balances"]
    assert balances["complete"] is True and balances["sar_balances"]["payable"] == "250.00"
    assert balances["sar_balances"]["actual_liquidity"] == "1000.00"
    assert balances["profit_or_available_ad_budget"] is False
    assert balances["source_as_of"] == CLOCK.isoformat()
    assert balances["snapshot_updated_at"] == CLOCK.isoformat()
    assert result["monthly_goal_progress"]["actual_month_to_date_net_profit_sar"] is None


@pytest.mark.asyncio
async def test_native_balance_decimals_survive_mongo_and_json_without_float_rounding(db):
    expected = {"actual_liquidity": "9007199254740993.01", "receivable": "-9007199254740993.01",
        "payable": "250.00", "confirmed": None,
        "expected_receivable": "0.123456789012345678901234567890"}
    await ready_balances(db, sar_summary=expected)
    saved = await db[executive.FINANCE_MODEL].find_one({"_id": OWNER})
    result, _ = await build(db)
    balances = json.loads(json.dumps(result, allow_nan=False))["operational_balances"]
    for field, amount in expected.items():
        assert balances["sar_balances"][field] == amount
    assert balances["sar_balances"]["settled"] is None
    assert balances["amount_encoding"] == "native_decimal_string"
    assert balances["complete"] is True
    assert balances["financial_coverage_complete"] is False and balances["profit_or_available_ad_budget"] is False
    assert await db[executive.FINANCE_MODEL].find_one({"_id": OWNER}) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["revision", "release", "source_sha", "timestamp", "incomplete", "truncated", "invalid_summary"])
async def test_uncertified_cache_yields_unknown_obligations_without_reinterpretation(db, mutation):
    await ready_balances(db)
    changes = {"revision": {"ready_revision": 6}, "release": {"producer_release_id": "rg5-" + "c" * 64},
        "source_sha": {"producer_source_sha": "d" * 40}, "timestamp": {"snapshot.source_as_of": "2027-01-01"},
        "incomplete": {"snapshot.data_complete": False}, "truncated": {"snapshot.counts.summaries": 12},
        "invalid_summary": {"snapshot.summaries.0.payable": "not-a-number"}}[mutation]
    await db[executive.FINANCE_MODEL].update_one({"_id": OWNER}, {"$set": changes})
    result, _ = await build(db)
    assert result["operational_balances"]["sar_balances"] is None
    assert result["operational_balances"]["complete"] is False and result["operational_balances"]["source_gaps"]


@pytest.mark.asyncio
async def test_actual_team_pages_owner_requests_and_native_actions_stay_distinct(db):
    await db[executive.TASKS].insert_many([{"user_id": OWNER, "task_id": "blocked", "status": "failed", "kind": "saved_finance_review",
        "created_at": CLOCK, "error_code": "source_review_required", "lease_token": "never-return"},
        {"user_id": "other-owner", "task_id": "foreign-private", "status": "failed"}])
    await db[executive.MEMORY].insert_many([{"user_id": OWNER, "record_id": "proposal", "record_type": "experiment",
        "authority": "agent_suggestion", "approval_status": "unreviewed", "execution_authority": False, "created_at": CLOCK,
        "body": "never-return"}, {"user_id": OWNER, "record_id": "owner-request", "record_type": "owner_instruction_request", "approval_status": "unreviewed"}])
    await db[executive.SCHEDULES].insert_one({"user_id": OWNER, "schedule_id": "pending", "kind": "team_digest", "state": "pending_owner_activation", "revision": 1})
    await db[executive.RECOMMENDATIONS].insert_one({"user_id": OWNER, "snapshot_id": "snapshot", "generated_at": CLOCK.isoformat(),
        "recommendations": [{"recommendation_id": "pending-rec", "action": "pause", "execution_status": "awaiting_approval", "reason": "never-return"},
            {"recommendation_id": "completed-rec", "execution_status": "completed"}]})
    await db[executive.EXECUTIONS].insert_one({"user_id": OWNER, "execution_id": "native-running", "status": "running", "started_at": CLOCK.isoformat(), "provider_payload": "never-return"})
    result, _ = await build(db)
    team = result["team"]
    assert team["blocked_tasks"]["items"][0]["task_id"] == "blocked"
    assert team["experiment_proposals"]["items"][0]["authority"] == "agent_suggestion"
    assert team["native_in_flight_actions"]["items"][0]["execution_id"] == "native-running"
    assert team["running_experiments"] is None and team["worker_is_running"] is None
    assert team["pending_owner_decisions"]["recommendations"]["items"][0]["recommendation_id"] == "pending-rec"
    assert team["pending_owner_decisions"]["instruction_requests"]["matching_records"] == 1
    assert "never-return" not in repr(result) and "foreign-private" not in repr(result)


@pytest.mark.asyncio
async def test_saved_metadata_cannot_leak_pii_or_grant_authority_and_reads_create_nothing(db):
    await db[executive.SETTINGS].insert_one({"_id": OWNER, "user_id": OWNER, "revision": 2, "source": "private@example.test",
        "goals": {"daily_ads_cap_sar": {"customer_name": "private"}, "monthly_min_profit_sar": 0,
            "ramadan_sales_goal_sar": 2500000, "ramadan_selling_days": 18, "customer_phone": "0551234567"}})
    await db[executive.TASKS].insert_one({"user_id": OWNER, "status": "failed", "task_id": {"customer_name": "private"},
        "error_code": "private@example.test", "created_at": CLOCK, "customer_email": "private@example.test"})
    await db["mezan_integration_accounts_v2"].insert_one({"user_id": OWNER, "provider": "google_ads", "currency": "USD",
        "timezone": "America/New_York", "connection_status": "error", "access_token": "private", "last_sync_at": CLOCK})
    before = {name: await db[name].find({}).to_list(None) for name in await db.list_collection_names()}
    result, _ = await build(db)
    assert result["planning_goals"]["goals"]["daily_ads_cap_sar"] is None
    assert result["advertising_authority"]["effective_enabled"] is False
    assert result["monthly_goal_progress"]["monthly_profit_progress_percent"] is None
    assert result["integrations"]["items"][0]["timezone"] == "America/New_York"
    assert result["integrations"]["attention_required"][0]["connection_status"] == "error"
    assert "private" not in repr(result) and "0551234567" not in repr(result)
    after = {name: await db[name].find({}).to_list(None) for name in await db.list_collection_names()}
    assert before == after
    assert len(json.dumps(result, allow_nan=False).encode()) < 512 * 1024


@pytest.mark.asyncio
async def test_owner_boundary_capacity_and_pagination_remain_explicit(db):
    await db[executive.TASKS].insert_many([{"user_id": OWNER, "task_id": f"task-{index}", "status": "failed", "created_at": CLOCK} for index in range(12)])
    result, _ = await build(db)
    page = result["team"]["blocked_tasks"]
    assert len(page["items"]) == 10 and page["page_complete"] is False and page["next_offset"] == 10 and page["matching_records"] is None
    scoped = DecisionDatabase(db, OWNER)
    with pytest.raises(HTTPException) as captured:
        await executive.build(scoped, "other-owner", PRINCIPAL, facts=[], source_gaps=[], clock=CLOCK, release=RELEASE)
    assert captured.value.status_code == 403
    scoped.bytes = 16 * 1024 * 1024
    with pytest.raises(HTTPException) as captured:
        await executive.build(scoped, OWNER, PRINCIPAL, facts=[], source_gaps=[], clock=CLOCK, release=RELEASE)
    assert captured.value.detail["code"].endswith("source_capacity")


@pytest.mark.asyncio
async def test_large_result_is_rejected_instead_of_silently_clipping_financial_output(db):
    with pytest.raises(HTTPException) as captured:
        await build(db, selected_dashboard={"known_financial_payload": "x" * (512 * 1024)})
    assert captured.value.detail["code"].endswith("response_capacity")


@pytest.mark.asyncio
async def test_malformed_native_metadata_is_unknown_and_not_a_private_payload(db):
    from mezan_mcp import ai_ads_authority
    await ready_balances(db)
    await db[executive.FINANCE_MODEL].update_one({"_id": OWNER}, {"$set": {
        "update_state": {"customer_name": "private"}, "last_error_code": "private@example.test", "snapshot.counts": "private"}})
    await db[executive.SETTINGS].insert_one({"_id": OWNER, "user_id": OWNER, "source": {"customer_name": "private"}, "goals": {}})
    await db[executive.AUTHORITY].insert_one({"_id": ai_ads_authority._control_id(OWNER), "user_id": OWNER,
        "grants": "private@example.test", "enabled": True})
    result, _ = await build(db)
    assert result["operational_balances"]["sar_balances"] is None
    assert result["operational_balances"]["last_error_code"] is None
    assert result["advertising_authority"]["effective_enabled"] is None
    assert "native_ad_authority_schema_invalid" in result["data_completeness"]["source_gaps"]
    assert "private" not in repr(result)


@pytest.mark.asyncio
async def test_canonical_financial_numbers_are_not_depth_clipped(db):
    selected = {"financial_detail": {"rows": [{"cost": {"components": [{"actual": {"amount_sar": 1.25}}]}}]}}
    result, _ = await build(db, selected_dashboard=selected)
    assert result["selected_period_decision"] == selected
    assert "[truncated]" not in repr(result)


VIEW_CLOCK = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
VIEW_START = datetime(2026, 12, 18, 21, tzinfo=timezone.utc)
VIEW_MONTH = datetime(2026, 11, 30, 21, tzinfo=timezone.utc)


def _view_record(name, value):
    destination = os.getenv("AMASI_EXECUTIVE_VIEW_TEST_EVIDENCE_DIR")
    if destination:
        path = Path(destination)
        path.mkdir(parents=True, exist_ok=True)
        (path / (name + ".json")).write_bytes((json.dumps(value, indent=2, default=str) + "\n").encode())


async def _view_call(h, arguments, *, tool="mezan_ai_executive_dashboard"):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as client:
        return (await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments},
        })).json()


async def _view_fingerprint(db):
    result = {}
    for name in sorted(await db.list_collection_names()):
        digest = hashlib.sha256()
        count = 0
        async for row in db[name].find({}).sort("_id", 1):
            digest.update(BSON.encode(row))
            count += 1
        result[name] = (count, digest.hexdigest())
    return result


def _r4_saved_worker_proof(owner, release, *, sampled=None):
    sampled = sampled or datetime.now(timezone.utc) - timedelta(seconds=1)
    return {"schema_version": 1, "user_id": owner,
        "source_git_sha": release["source_git_sha"], "release_id": release["release_id"],
        "job_name": "mezan-ai-team-saved-evidence", "running": True,
        "sampled_at": sampled, "stored_at": sampled,
        "expires_at": sampled + timedelta(seconds=45)}


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["full", "financial_and_team"])
async def test_r4_positive_native_observation_public_views_preserve_financials_and_private_boundaries(h, view_clock, view):
    from mezan_mcp import finance_read
    arguments = {"view": view, "period": "custom", "from_date": "2026-12-25", "to_date": "2026-12-25", "limit": 1, "compare_previous": False}
    before_packet = await _view_call(h, arguments)
    assert before_packet["result"]["isError"] is False
    before = before_packet["result"]["structuredContent"]
    assert before["team"]["worker_is_running"] is None
    release = finance_read.release_identity()
    await h.db.background_worker_status.insert_one({"_id": "private-parent-id", "jobs": {"private-generic-job": True},
        "qoyod_pipeline": {"token": "private-pipeline-value"},
        "ai_team_saved_review": _r4_saved_worker_proof(h.identity.tenant_id, release)})
    source_before = await _view_fingerprint(h.db)
    packet = await _view_call(h, arguments)
    assert packet["result"]["isError"] is False, packet
    result = packet["result"]["structuredContent"]
    assert result["team"]["worker_is_running"] is True
    assert result["team"]["worker_liveness_gap"] is None
    assert result["data_completeness"]["sections"]["worker_liveness"] is True
    assert result["financials"] == before["financials"]
    assert result["operational_balances"] == before["operational_balances"]
    assert not any(value in json.dumps(result) for value in ["private-parent-id", "private-generic-job", "private-pipeline-value"])
    assert result["paid_model_calls"] is result["financial_writes"] is result["provider_writes"] is False
    assert result["data_completeness"]["complete"] is False
    assert await _view_fingerprint(h.db) == source_before


@pytest.mark.asyncio
async def test_r4_nested_collection_owner_release_fence_projection_and_aggregate_denial(db):
    owner = OWNER
    proof = _r4_saved_worker_proof(owner, RELEASE)
    proof["private_extra"] = "private-extra-value"
    await db.background_worker_status.insert_one({"_id": "private-parent", "user_id": "foreign-owner",
        "jobs": {"private-generic": True}, "qoyod_pipeline": {"secret": "private-pipeline"}, "ai_team_saved_review": proof})
    scoped = DecisionDatabase(db, owner, release=RELEASE)
    query = {"ai_team_saved_review.user_id": owner, "ai_team_saved_review.source_git_sha": RELEASE["source_git_sha"],
        "ai_team_saved_review.release_id": RELEASE["release_id"]}
    row = await scoped["background_worker_status"].find_one(query, {"jobs": 1, "qoyod_pipeline": 1})
    assert set(row) == {"ai_team_saved_review"}
    assert set(row["ai_team_saved_review"]) == set(_r4_saved_worker_proof(owner, RELEASE))
    assert "private" not in repr(row)
    assert scoped.rows == 1 and scoped.bytes > 0
    for mutation in [{"ai_team_saved_review.user_id": "foreign-owner"},
                     {"ai_team_saved_review.source_git_sha": "c" * 40},
                     {"ai_team_saved_review.release_id": "rg5-" + "c" * 64}]:
        with pytest.raises(HTTPException) as denied:
            await scoped["background_worker_status"].find_one({**query, **mutation})
        assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as denied:
        scoped["background_worker_status"].aggregate([{"$match": query}, {"$project": {"jobs": 1}}])
    assert denied.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["missing", "foreign_owner", "foreign_release", "foreign_source", "false_replica",
    "missing_sample", "old_sample", "old_stored", "future_sample", "future_stored", "string_sample", "schema_bool",
    "running_int", "wrong_job", "bad_expiry", "private_corrupt_sample", "partial"])
async def test_r4_unknown_heartbeat_is_never_a_global_false_or_private_payload(h, view_clock, mutation):
    from mezan_mcp import finance_read
    sample = datetime.now(timezone.utc) - timedelta(seconds=1)
    proof = _r4_saved_worker_proof(h.identity.tenant_id, finance_read.release_identity(), sampled=sample)
    if mutation == "foreign_owner": proof["user_id"] = "r4-other-owner"
    if mutation == "foreign_release": proof["release_id"] = "rg5-" + "c" * 64
    if mutation == "foreign_source": proof["source_git_sha"] = "c" * 40
    if mutation == "false_replica": proof["running"] = False
    if mutation == "missing_sample": proof.pop("sampled_at")
    if mutation == "old_sample": proof["sampled_at"] = sample - timedelta(seconds=50)
    if mutation == "old_stored": proof["sampled_at"] = proof["stored_at"] = sample - timedelta(seconds=50)
    if mutation == "future_sample": proof["sampled_at"] = sample + timedelta(seconds=10)
    if mutation == "future_stored": proof["stored_at"] = sample + timedelta(seconds=10)
    if mutation == "string_sample": proof["sampled_at"] = sample.isoformat()
    if mutation == "schema_bool": proof["schema_version"] = True
    if mutation == "running_int": proof["running"] = 1
    if mutation == "wrong_job": proof["job_name"] = "some-other-job"
    if mutation == "bad_expiry": proof["expires_at"] = sample + timedelta(seconds=90)
    if mutation == "private_corrupt_sample": proof["sampled_at"] = {"customer_email": "private@example.test"}
    if mutation != "missing":
        await h.db.background_worker_status.insert_many([{"_id": f"private-parent-{i}", "jobs": {"private-job": True},
            "qoyod_pipeline": {"private_token": "never-return"}, "ai_team_saved_review": deepcopy(proof)}
            for i in range(11 if mutation == "partial" else 1)])
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, {"view": "financial_and_team", "period": "custom", "from_date": "2026-12-25", "to_date": "2026-12-25", "limit": 1})
    assert packet["result"]["isError"] is False, packet
    result = packet["result"]["structuredContent"]
    assert result["team"]["worker_is_running"] is None
    assert result["team"]["worker_observation"] is None
    assert isinstance(result["team"]["worker_liveness_gap"], str)
    assert not any(secret in json.dumps(result) for secret in ["private-parent", "private-job", "private@example.test", "never-return"])
    assert await _view_fingerprint(h.db) == before


@pytest.mark.asyncio
async def test_r4_one_positive_replica_is_an_observation_not_all_replica_or_completion_proof(db):
    proof = _r4_saved_worker_proof(OWNER, RELEASE)
    await db.background_worker_status.insert_many([{"_id": "one", "ai_team_saved_review": proof},
        {"_id": "another", "ai_team_saved_review": {**proof, "running": False}}])
    scoped = DecisionDatabase(db, OWNER, release=RELEASE)
    result = await executive._worker_observation(scoped, OWNER, RELEASE)
    assert result["worker_is_running"] is True
    assert result["worker_observation"]["continuous_execution_guaranteed"] is False
    assert result["worker_observation"]["task_completion_proven"] is False
    assert scoped.rows == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["rows", "bytes", "deadline_after_await", "tenant"])
async def test_r4_observation_never_swallows_shared_source_guards(db, monkeypatch, guard):
    from mezan_mcp.ads_decision_sources import DecisionCursor
    proof = _r4_saved_worker_proof(OWNER, RELEASE)
    await db.background_worker_status.insert_one({"_id": "r4-guard-parent", "ai_team_saved_review": proof})
    scoped = DecisionDatabase(db, OWNER, release=RELEASE)
    owner = OWNER
    callback = []
    if guard == "rows": scoped.rows = 20000
    if guard == "bytes": scoped.bytes = 16 * 1024 * 1024
    if guard == "tenant": owner = "r4-foreign-owner"
    if guard == "deadline_after_await":
        original = DecisionCursor.to_list
        async def expire(cursor, *args, **kwargs):
            rows = await original(cursor, *args, **kwargs)
            callback.append(True)
            scoped.deadline = time.monotonic() - 1
            return rows
        monkeypatch.setattr(DecisionCursor, "to_list", expire)
    with pytest.raises(HTTPException) as stopped:
        await executive._worker_observation(scoped, owner, RELEASE)
    if guard == "deadline_after_await": assert callback == [True]
    assert stopped.value.detail["code"].endswith("tenant_query_denied" if guard == "tenant" else "read_timeout" if guard == "deadline_after_await" else "source_capacity")


@pytest.mark.asyncio
async def test_r4_observation_expiry_uses_read_time_after_native_await(db, monkeypatch):
    from mezan_mcp.ads_decision_sources import DecisionCursor
    proof = _r4_saved_worker_proof(OWNER, RELEASE)
    await db.background_worker_status.insert_one({"_id": "r4-clock-parent", "ai_team_saved_review": proof})
    scoped = DecisionDatabase(db, OWNER, release=RELEASE)
    callback = []
    original = DecisionCursor.to_list
    async def observed(cursor, *args, **kwargs):
        rows = await original(cursor, *args, **kwargs)
        callback.append(True)
        return rows
    monkeypatch.setattr(DecisionCursor, "to_list", observed)
    def late_clock():
        assert callback == [True]
        return proof["expires_at"] + timedelta(seconds=1)
    monkeypatch.setattr(executive, "_worker_now", late_clock)
    result = await executive._worker_observation(scoped, OWNER, RELEASE)
    assert result["worker_is_running"] is None and result["worker_observation"] is None


@pytest.mark.asyncio
async def test_r4_optional_database_unavailability_is_unknown_but_expired_budget_still_fails(db, monkeypatch):
    from mezan_mcp.ads_decision_sources import DecisionCursor
    from pymongo.errors import AutoReconnect
    scoped = DecisionDatabase(db, OWNER, release=RELEASE)
    called = []
    async def unavailable(*args, **kwargs):
        called.append(True)
        raise AutoReconnect("synthetic optional heartbeat read unavailable")
    monkeypatch.setattr(DecisionCursor, "to_list", unavailable)
    result = await executive._worker_observation(scoped, OWNER, RELEASE)
    assert called == [True] and result["worker_is_running"] is None
    scoped.deadline = time.monotonic() - 1
    with pytest.raises(HTTPException) as stopped:
        await executive._worker_observation(scoped, OWNER, RELEASE)
    assert stopped.value.detail["code"].endswith("read_timeout")


@pytest.mark.asyncio
@pytest.mark.parametrize("release", [None, {}, {"source_git_sha": "bad", "release_id": "rg5-" + "a" * 64},
    {"source_git_sha": "a" * 40, "release_id": "bad"}, {"source_git_sha": True, "release_id": 1}])
async def test_r4_unverified_release_context_never_reads_heartbeat(db, release):
    scoped = DecisionDatabase(db, OWNER, release=release)
    result = await executive._worker_observation(scoped, OWNER, release)
    assert result["worker_is_running"] is None and result["worker_observation"] is None
    assert scoped.rows == scoped.bytes == 0 and executive.WORKER_STATUS not in scoped.evidence
    query = {"ai_team_saved_review.user_id": OWNER, "ai_team_saved_review.source_git_sha": (release or {}).get("source_git_sha"),
        "ai_team_saved_review.release_id": (release or {}).get("release_id")}
    with pytest.raises(HTTPException) as denied:
        await scoped[executive.WORKER_STATUS].find_one(query)
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_r4_actual_native_producer_row_is_read_by_public_consumer_in_the_same_owner_snapshot(h, view_clock, monkeypatch):
    from tests.test_mezan_ai_team_worker_hook import _r4_actual_review_task, _r4_pulse
    async with _r4_actual_review_task(monkeypatch, h.db) as task:
        row = await _r4_pulse(monkeypatch, h.db, [task])
        native = row["ai_team_saved_review"]
        assert native["user_id"] == h.identity.tenant_id and native["running"] is True
        before = await _view_fingerprint(h.db)
        packet = await _view_call(h, {"view": "financial_and_team", "period": "custom",
            "from_date": "2026-12-25", "to_date": "2026-12-25", "compare_previous": False, "limit": 1})
        assert packet["result"]["isError"] is False, packet
        result = packet["result"]["structuredContent"]
        observed = result["team"]["worker_observation"]
        assert result["team"]["worker_is_running"] is True
        assert result["team"]["worker_liveness_gap"] is None
        assert datetime.fromisoformat(observed["sampled_at"]) == native["sampled_at"].replace(tzinfo=timezone.utc)
        assert datetime.fromisoformat(observed["stored_at"]) == native["stored_at"].replace(tzinfo=timezone.utc)
        assert datetime.fromisoformat(observed["expires_at"]) == native["expires_at"].replace(tzinfo=timezone.utc)
        assert result["data_completeness"]["sections"]["worker_liveness"] is True
        assert result["data_completeness"]["complete"] is False and observed["continuous_execution_guaranteed"] is False
        assert not any(value in json.dumps(result) for value in [row["_id"], "qoyod_pipeline", "finance-oauth"])
        assert await _view_fingerprint(h.db) == before


@pytest.mark.asyncio
async def test_r4_corrupt_native_bson_datetime_is_unknown_without_mutating_or_bypassing_budget(db):
    from bson.datetime_ms import DatetimeMS
    proof = _r4_saved_worker_proof(OWNER, RELEASE)
    proof["sampled_at"] = DatetimeMS(2**63 - 1)
    await db.background_worker_status.insert_one({"_id": "r4-corrupt-native-date", "ai_team_saved_review": proof})
    scoped = DecisionDatabase(db, OWNER, release=RELEASE)
    result = await executive._worker_observation(scoped, OWNER, RELEASE)
    assert result["worker_is_running"] is None and result["worker_observation"] is None
    assert await db.background_worker_status.count_documents({}) == 1
    assert scoped.rows == scoped.bytes == 0


@pytest.fixture
def view_clock(monkeypatch):
    from mezan_mcp import ads_decision_read as reader
    original = reader.period_for
    monkeypatch.setattr(reader, "period_for", lambda arguments, now=None: original(arguments, now or VIEW_CLOCK))
    # The old full-view inventory-disabled gap remains an explicit test input.
    monkeypatch.setenv("MEZAN_MCP_INVENTORY_READ_ENABLED", "false")


async def _view_dense_seed(db, owner, *, padding=0, meta_accounts=3, campaigns=85):
    from mezan_mcp import ads_decision_marketing as marketing
    accounts = [("snapchat_ads", "synthetic-snap"), *[("meta_ads", f"synthetic-meta-{i}") for i in range(meta_accounts)]]
    await db[marketing.ACCOUNTS].insert_many([{"user_id": owner, "provider": provider,
        "external_account_id": account, "ad_account_id": account, "mezan_integration_account_id": "native-" + account,
        "connection_provenance": "api_connection", "connection_status": "connected", "currency": "SAR",
        "timezone": "Asia/Riyadh"} for provider, account in accounts])
    snap = []
    for day in range(7):
        for hour in range(24):
            stamp = VIEW_START + timedelta(days=day, hours=hour)
            for number in range(campaigns):
                campaign = f"synthetic-c-{number:03}"
                snap.append({"user_id": owner, "provider": "snapchat_ads", "ad_account_id": "synthetic-snap",
                    "hour_start_utc": stamp, "hour_end_utc": stamp + timedelta(hours=1), "entity_type": "campaign",
                    "external_id": campaign, "campaign_id": campaign, "action_report_time": "conversion",
                    "attribution_key": marketing.SNAP_ATTRIBUTION_KEY, "currency": "SAR", "account_timezone": "Asia/Riyadh",
                    "spend_native": 1, "impressions": 10, "swipes": 1, "purchases": 0, "purchase_value_native": 0,
                    "coverage": {"status": "complete", "data_state": "final"}, "provisional": False, "updated_at": VIEW_CLOCK})
    hours = []
    stamp = VIEW_MONTH
    while stamp < VIEW_CLOCK:
        snap.append({"user_id": owner, "provider": "snapchat_ads", "ad_account_id": "synthetic-snap",
            "hour_start_utc": stamp, "hour_end_utc": stamp + timedelta(hours=1), "entity_type": "ad_account",
            "external_id": "synthetic-snap", "action_report_time": "conversion", "attribution_key": marketing.SNAP_ATTRIBUTION_KEY,
            "currency": "SAR", "account_timezone": "Asia/Riyadh", "spend_native": 1,
            "coverage": {"status": "complete", "data_state": "final"}, "provisional": False, "updated_at": VIEW_CLOCK})
        text = stamp.isoformat(timespec="seconds")
        for index in range(meta_accounts):
            account = f"synthetic-meta-{index}"
            hours.append({"user_id": owner, "provider": "meta", "ad_account_id": account, "hour_start_utc": text,
                "account_timezone": "Asia/Riyadh", "currency_native": "SAR", "spend_native": 1,
                "observed_at": VIEW_CLOCK.isoformat(), "coverage": {"version": 1, "status": "complete",
                    "complete_response": True, "explicit_spend_present": True, "provider_row_count": 1, "provider": "meta",
                    "ad_account_id": account, "hour_start_utc": text, "account_timezone": "Asia/Riyadh",
                    "currency_native": "SAR", "observed_at": VIEW_CLOCK.isoformat()}})
        stamp += timedelta(hours=1)
    await db[marketing.SNAP_HOURS].insert_many(snap)
    if hours:
        await db[marketing.HOURS].insert_many(hours)
    orders, lifecycles = [], []
    for index in range(2500):
        stamp = VIEW_START + timedelta(hours=index % 168) if index < 600 else VIEW_MONTH + timedelta(hours=index % 408)
        number = f"synthetic-view-order-{index:05}"
        orders.append({"user_id": owner, "order_number": number, "order_id": f"synthetic-native-{index:05}",
            "order_date": stamp.astimezone(marketing.RIYADH).date().isoformat(), "created_at_utc": stamp.isoformat(),
            "order_status": "completed", "currency": "SAR", "original_currency": "SAR", "total_amount": 115,
            "total_amount_sar": 115, "tax": 15, "discount": 0, "customer_email": "private@example.test",
            "products": [{"id": "synthetic-line", "product_id": "synthetic-product", "sku": "SYN-VIEW-001",
                "quantity": 1, "total_price": 115, "name": "Synthetic view product " + "x" * padding}]})
        if index < 2300:
            lifecycles.append({"user_id": owner, "order_number": number, "bundle_intake_snapshots": {}, "reporting_cost_snapshots": {}})
    await db.unified_orders.insert_many(orders)
    await db.mezan_component_order_lifecycle_v1.insert_many(lifecycles)


def test_optional_financial_view_descriptor_is_executive_only(monkeypatch):
    from mezan_mcp import ads_decision_read as reader
    from mezan_mcp.gateway import _tool
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    descriptors = reader.descriptors(_tool)
    selected = next(tool for tool in descriptors if tool["name"] == "mezan_ai_executive_dashboard")
    assert selected["inputSchema"]["properties"]["view"] == {
        "type": "string", "enum": ["full", "financial_and_team"], "default": "full"}
    assert all("view" not in tool["inputSchema"]["properties"] for tool in descriptors if tool is not selected)


@pytest.mark.asyncio
async def test_optional_financial_view_public_native_null_sections_and_links(h, view_clock):
    from mezan_mcp.gateway import _validate_tool_arguments
    arguments = {"view": "financial_and_team", "period": "custom", "from_date": "2026-12-19", "to_date": "2026-12-25", "compare_previous": False, "limit": 2}
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, arguments)
    after = await _view_fingerprint(h.db)
    _view_record("basic", {"packet": packet, "unchanged": before == after})
    assert before == after
    assert packet.get("result", {}).get("isError") is False, packet
    result = packet["result"]["structuredContent"]
    assert result["view"] == "financial_and_team" and result["complete"] is False
    assert result["authority_granted_by_this_view"] is False
    assert result["campaigns"]["items"] is None and result["campaigns"]["total_entities"] is None
    assert result["inventory"]["items"] is None
    assert result["selected_period_decision"]["items"] is None
    assert result["selected_period_decision"]["total_entities"] is None
    for key in ("most_profitable_products", "loss_making_products", "scale_eligible_campaigns", "budget_wasting_campaigns", "missing_cost_products", "profitability_opportunities"):
        assert result[key] is None
    for key, section in result["section_availability"].items():
        assert section["requested"] is False and section["status"] == "not_requested", key
        if section.get("detail_tool"):
            _validate_tool_arguments(section["detail_tool"], section["detail_arguments"])
            assert "view" not in section["detail_arguments"]
    assert all("not_requested" not in reason for reason in result.get("source_gaps", []))
    assert all("not_requested" not in reason for reason in result["data_completeness"]["source_gaps"])
    assert all(value["net_profit_sar"] is None for value in result["financials"].values())
    assert not any(secret in json.dumps(result) for secret in ("private@example.test", "+966555555555", "SA00000000000000000000"))
    assert result["provider_writes"] is result["financial_writes"] is result["paid_model_calls"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", [0, 3500], ids=["row_budget", "byte_budget"])
async def test_optional_financial_view_dense_native_full_refusal_is_preserved(h, view_clock, padding):
    from mezan_mcp import ads_decision_sources as sources, ads_decision_marketing as marketing
    assert (sources.MAX_ROWS, sources.MAX_BYTES, sources.MAX_SECONDS, marketing.MAX_ROWS) == (20000, 16 * 1024 * 1024, 15, 5000)
    await _view_dense_seed(h.db, h.identity.tenant_id, padding=padding)
    arguments = {"period": "custom", "from_date": "2026-12-19", "to_date": "2026-12-25", "compare_previous": False, "limit": 2}
    before = await _view_fingerprint(h.db)
    full = await _view_call(h, arguments)
    day = await _view_call(h, {**arguments, "from_date": "2026-12-25"})
    selected = await _view_call(h, {**arguments, "view": "financial_and_team"})
    explicit_full = await _view_call(h, {**arguments, "from_date": "2026-12-25", "view": "full"})
    after = await _view_fingerprint(h.db)
    _view_record("dense-" + str(padding), {"full": full, "day": day, "selected": selected, "unchanged": before == after})
    assert before == after
    assert full["result"]["isError"] is True and full["result"]["structuredContent"]["error"] == "finance_mcp_decision_source_capacity"
    assert day["result"]["isError"] is False
    assert explicit_full["result"]["isError"] is False
    def stable(payload):
        value = deepcopy(payload)
        value.pop("generated_at", None)
        for source in value.get("sources", []):
            source.pop("read_at", None)
        return value
    legacy = day["result"]["structuredContent"]
    assert stable(legacy) == stable(explicit_full["result"]["structuredContent"])
    assert "view" not in legacy and "section_availability" not in legacy
    assert legacy["read_budget"] == {"rows": 9762, "bytes": 4786656 + 2500 * padding, "maximum_bytes": 16 * 1024 * 1024}
    assert legacy["campaigns"]["total_entities"] == 85
    assert selected.get("result", {}).get("isError") is False, selected
    result = selected["result"]["structuredContent"]
    assert result["financials"] == day["result"]["structuredContent"]["financials"]
    assert result["team"] == day["result"]["structuredContent"]["team"]
    assert result["financials"]["month_to_date"]["confirmed_orders"] == 2500
    assert result["financials"]["month_to_date"]["cost_of_goods_sar"] is None
    assert result["read_budget"]["rows"] <= 20000 and result["read_budget"]["bytes"] <= 16 * 1024 * 1024
    assert result["campaigns"]["total_entities"] is None and result["campaigns"]["items"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["unknown", "", None, True, 0, {}, []])
async def test_optional_financial_view_invalid_enum_and_types_rejected_publicly(h, value):
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, {"view": value})
    assert packet["error"]["code"] == -32602 and "view" in packet["error"]["message"]
    assert await _view_fingerprint(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["mezan_ads_decision_dashboard", "mezan_business_profitability", "mezan_campaign_profitability",
    "mezan_inventory_availability", "mezan_product_profitability", "mezan_order_profitability", "mezan_ads_budget_monitor"])
async def test_optional_financial_view_is_rejected_on_every_other_tool(h, tool):
    packet = await _view_call(h, {"view": "financial_and_team"}, tool=tool)
    assert packet["error"]["code"] == -32602 and "Unsupported tool argument: view" in packet["error"]["message"]


@pytest.mark.asyncio
async def test_optional_financial_view_has_no_detail_or_campaign_probe_reads(h, view_clock, monkeypatch):
    from mezan_mcp import ads_decision_reports as reports, ads_decision_marketing as marketing, ads_decision_sources as sources
    calls = []
    for module, name in [(reports, "dashboard"), (reports, "inventory_availability"), (marketing, "campaign_profitability"), (marketing, "budget_monitor")]:
        original = getattr(module, name)
        async def observed(*args, _original=original, _name=name, **kwargs):
            calls.append(_name)
            return await _original(*args, **kwargs)
        monkeypatch.setattr(module, name, observed)
    batches = []
    original_consume = sources.DecisionDatabase.consume
    def consume(self, name, rows):
        result = original_consume(self, name, rows)
        batches.append((id(self), repr(self.session.session_id), self.owner, self.rows, self.bytes))
        return result
    monkeypatch.setattr(sources.DecisionDatabase, "consume", consume)
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, {"view": "financial_and_team", "compare_previous": False})
    assert packet["result"]["isError"] is False, packet
    assert calls == []
    assert len({item[0] for item in batches}) == len({item[1] for item in batches}) == 1
    assert all(item[2] == h.identity.tenant_id and item[3] <= 20000 and item[4] <= 16 * 1024 * 1024 for item in batches)
    assert await _view_fingerprint(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("padding,meta_accounts", [(0, 25), (6500, 3)], ids=["mandatory_rows", "mandatory_bytes"])
async def test_optional_financial_view_mandatory_financial_budget_failure_is_not_salvaged(h, view_clock, padding, meta_accounts):
    await _view_dense_seed(h.db, h.identity.tenant_id, padding=padding, meta_accounts=meta_accounts, campaigns=0)
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, {"view": "financial_and_team", "period": "custom", "from_date": "2026-12-19", "to_date": "2026-12-25", "compare_previous": False})
    _view_record("mandatory-" + str(padding), packet)
    assert packet["result"]["isError"] is True
    assert packet["result"]["structuredContent"] == {"error": "finance_mcp_decision_source_capacity"}
    assert await _view_fingerprint(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["disabled_owner", "missing_scope", "wrong_subject"])
async def test_optional_financial_view_original_owner_scope_gates_still_apply(h, view_clock, mutation):
    if mutation == "disabled_owner":
        await h.db.users.update_one({"id": h.identity.tenant_id}, {"$set": {"disabled": True}})
    elif mutation == "missing_scope":
        h.identity = Principal(h.identity.subject, h.identity.tenant_id, frozenset({"mezan:read"}))
    else:
        h.identity = Principal("foreign-subject", h.identity.tenant_id, h.identity.scopes)
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, {"view": "financial_and_team", "compare_previous": False})
    assert packet["result"]["isError"] is True
    assert packet["result"]["structuredContent"]["error"].startswith("finance_mcp_")
    assert await _view_fingerprint(h.db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["owner_revocation", "release_change"])
async def test_optional_financial_view_final_fences_discard_result(h, view_clock, monkeypatch, mutation):
    from mezan_mcp import finance_read
    original = executive.build
    entered = False
    async def changed(*args, **kwargs):
        nonlocal entered
        result = await original(*args, **kwargs)
        entered = True
        if mutation == "owner_revocation":
            # Test-owned outside-snapshot race; the API itself still writes nothing.
            await h.db.users.update_one({"id": h.identity.tenant_id}, {"$set": {"disabled": True}})
        else:
            release = finance_read.release_identity()
            monkeypatch.setattr(finance_read, "release_identity", lambda: {**release, "source_git_sha": "c" * 40})
        return result
    monkeypatch.setattr(executive, "build", changed)
    packet = await _view_call(h, {"view": "financial_and_team", "compare_previous": False})
    assert entered is True and packet["result"]["isError"] is True
    assert packet["result"]["structuredContent"]["error"] == ("finance_mcp_owner_inactive" if mutation == "owner_revocation" else "finance_mcp_decision_release_changed")


@pytest.mark.asyncio
async def test_optional_financial_view_comparison_outside_month_and_exact_detail_dates(h, view_clock):
    for number, created, total, quantity in [("selected", "2026-12-20T00:00:00+00:00", 115, 3), ("previous", "2026-11-25T00:00:00+00:00", 230, 1)]:
        await h.db.unified_orders.insert_one({"user_id": h.identity.tenant_id, "order_number": number, "order_id": "synthetic-" + number,
            "created_at_utc": created, "order_date": created[:10], "order_status": "completed", "currency": "SAR", "original_currency": "SAR",
            "total_amount": total, "total_amount_sar": total, "tax": 15 if total == 115 else 30, "discount": 0,
            "products": [{"id": "line", "product_id": "synthetic-product", "sku": "SYN-VIEW-001", "quantity": quantity, "total_price": total}]})
    arguments = {"view": "financial_and_team", "period": "custom", "from_date": "2026-12-19", "to_date": "2026-12-25",
        "comparison_from_date": "2026-11-24", "comparison_to_date": "2026-11-30", "limit": 2, "offset": 3}
    before = await _view_fingerprint(h.db)
    packet = await _view_call(h, arguments)
    assert packet["result"]["isError"] is False, packet
    result = packet["result"]["structuredContent"]
    assert result["financials"]["month_to_date"]["confirmed_orders"] == 1
    assert result["comparison"]["confirmed_orders"] == 1 and result["comparison"]["confirmed_sales_sar"] == 230
    assert result["comparison"]["products"] is None
    assert result["rising_products"][0]["current_confirmed_units"] == 3 and result["rising_products"][0]["previous_confirmed_units"] == 1
    from mezan_mcp.gateway import _validate_tool_arguments
    for section in result["section_availability"].values():
        tool, detail = section["detail_tool"], section["detail_arguments"]
        _validate_tool_arguments(tool, detail)
        assert "view" not in detail and "platform" not in detail and "campaign_id" not in detail
        if tool != "mezan_ads_budget_monitor":
            assert detail["from_date"] == "2026-12-19" and detail["to_date"] == "2026-12-25"
            assert detail["comparison_from_date"] == "2026-11-24" and detail["comparison_to_date"] == "2026-11-30"
    _validate_tool_arguments("mezan_business_profitability", result["detail_arguments"]["sales_and_profit"])
    assert await _view_fingerprint(h.db) == before
