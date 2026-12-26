"""Executive aggregation under the production read-only owner/source budget."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import time
import uuid

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.read_concern import ReadConcern
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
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
