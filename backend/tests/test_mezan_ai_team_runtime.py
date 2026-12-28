"""Disposable Mongo proofs for durable, free deterministic team jobs."""
import asyncio
from datetime import datetime, timedelta, timezone
import uuid

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from tests.test_google_ads_management import mongo_uri
import mezan_ai_team_runtime as runtime


@pytest_asyncio.fixture
async def db(mongo_uri):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "ai_team_runtime_test_" + uuid.uuid4().hex
    result = client[name]
    await runtime.ensure_indexes(result)
    await result.users.insert_many([{"id": "owner-a", "role": "owner"}, {"id": "owner-b", "role": "owner"}])
    yield result
    await client.drop_database(name)
    client.close()


from tests.test_mezan_mcp_finance_read import h


@pytest.mark.asyncio
@pytest.mark.parametrize("release_available", [True, False])
async def test_r4_actual_run_captures_immutable_context_without_requiring_optional_release(h, monkeypatch, release_available):
    from tests.test_mezan_ai_team_worker_hook import _r4_actual_review_task
    from mezan_mcp import finance_read
    from fastapi import HTTPException
    expected = finance_read.release_identity()
    if not release_available:
        def unavailable():
            raise HTTPException(503, {"code": "finance_mcp_release_unverified"})
        monkeypatch.setattr(finance_read, "release_identity", unavailable)
    async with _r4_actual_review_task(monkeypatch, h.db) as task:
        context = runtime.saved_review_context(task)
        assert not task.done()
        if release_available:
            assert context.user_id == h.identity.tenant_id
            assert context.principal == h.identity
            assert context.source_git_sha == expected["source_git_sha"]
            assert context.release_id == expected["release_id"]
            with pytest.raises(AttributeError):
                context.user_id = "other-owner"
        else:
            assert context is None


@pytest.mark.asyncio
async def test_enqueue_is_idempotent_and_does_not_dispatch_provider_work(db):
    a, b = await asyncio.gather(*[runtime.enqueue(db, "owner-a", "saved_budget_review", "same-request", {"days": 1}) for _ in range(2)])
    assert a["task_id"] == b["task_id"]
    assert await db[runtime.TASKS].count_documents({"user_id": "owner-a"}) == 1
    with pytest.raises(ValueError, match="idempotency_conflict"):
        await runtime.enqueue(db, "owner-a", "saved_budget_review", "same-request", {"days": 2})
    with pytest.raises(ValueError, match="kind_not_allowed"):
        await runtime.enqueue(db, "owner-a", "launch_campaign", "other-request", {})
    assert a["status"] == "queued"


@pytest.mark.asyncio
async def test_one_claim_and_expired_attempt_resumes_saved_checkpoint(db):
    queued = await runtime.enqueue(db, "owner-a", "team_digest", "resume-test", {})
    claims = await asyncio.gather(runtime.claim_next(db, "owner-a"), runtime.claim_next(db, "owner-a"))
    assert sum(row is not None for row in claims) == 1
    first = next(row for row in claims if row)
    await runtime.checkpoint(db, first, {"phase": "read_complete", "result": {"source": "native_saved", "complete": False}})
    await db[runtime.TASKS].update_one({"task_id": queued["task_id"]}, {"$set": {"lease_until": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    second = await runtime.claim_next(db, "owner-a")
    assert second["lease_token"] != first["lease_token"]
    assert second["attempts"] == 2
    assert second["checkpoint"]["result"]["source"] == "native_saved"
    assert await runtime.complete(db, first, {"source": "wrong"}) is False
    assert await runtime.process_claim(db, second, handler=lambda *_: pytest.fail("saved checkpoint must be reused")) is True
    stored = await db[runtime.TASKS].find_one({"task_id": queued["task_id"]})
    assert stored["status"] == "completed"
    assert await db[runtime.MEMORY].count_documents({"user_id": "owner-a", "record_type": "system_observation"}) == 1


@pytest.mark.asyncio
async def test_retry_backoff_and_owner_revocation_prevent_work(db):
    await runtime.enqueue(db, "owner-a", "team_digest", "retry-test", {})
    row = await runtime.claim_next(db, "owner-a")
    async def transient(_db, _row):
        raise TimeoutError("private text must not be saved")
    assert await runtime.process_claim(db, row, handler=transient) is False
    stored = await db[runtime.TASKS].find_one({"_id": row["_id"]})
    assert stored["status"] == "retry_wait"
    assert stored["error_code"] == "source_temporarily_unavailable"
    assert "private" not in repr(stored)
    assert await runtime.claim_next(db, "owner-a") is None
    await db.users.update_one({"id": "owner-a"}, {"$set": {"disabled": True}})
    await db[runtime.TASKS].update_one({"_id": row["_id"]}, {"$set": {"next_attempt_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert await runtime.claim_next(db, "owner-a") is None


@pytest.mark.asyncio
async def test_schedules_require_owner_activation_and_do_not_queue_duplicate_slots(db):
    schedule = await runtime.save_schedule(db, "owner-a", "budget-quarter-hour", "saved_budget_review", {"cadence": "interval", "interval_minutes": 15}, {"days": 1})
    now = datetime.now(timezone.utc)
    assert schedule["state"] == "pending_owner_activation"
    assert await runtime.enqueue_due(db, "owner-a", now=now) == 0
    with pytest.raises(ValueError, match="owner_required"):
        await runtime.activate_schedule(db, {"id": "staff", "role": "employee"}, "owner-a", schedule["schedule_id"], 1, True)
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", schedule["schedule_id"], 1, True)
    await runtime.enqueue_due(db, "owner-a", now=now + timedelta(minutes=16))
    await runtime.enqueue_due(db, "owner-a", now=now + timedelta(minutes=16))
    assert await db[runtime.TASKS].count_documents({"user_id": "owner-a"}) == 1
    stored = await db[runtime.SCHEDULES].find_one({"schedule_id": schedule["schedule_id"]})
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", schedule["schedule_id"], stored["revision"], False)
    assert await runtime.enqueue_due(db, "owner-a", now=now + timedelta(hours=1)) == 0


@pytest.mark.asyncio
async def test_owner_and_other_jobs_are_isolated(db):
    await runtime.enqueue(db, "owner-b", "team_digest", "foreign-job", {})
    assert await runtime.claim_next(db, "owner-a") is None
    row = await runtime.claim_next(db, "owner-b")
    assert row["user_id"] == "owner-b"
    assert (await runtime.task_get(db, "owner-a", row["task_id"])) is None


@pytest.mark.asyncio
async def test_paused_schedule_fences_inflight_observation_commit(db):
    plan = await runtime.save_schedule(db, "owner-a", "inflight-digest", "team_digest", {"cadence": "interval", "interval_minutes": 15}, {})
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", plan["schedule_id"], 1, True)
    await runtime.enqueue_due(db, "owner-a", now=datetime.now(timezone.utc) + timedelta(minutes=16))
    row = await runtime.claim_next(db, "owner-a")
    assert row is not None
    await runtime.activate_schedule(db, {"id": "owner-a", "role": "owner"}, "owner-a", plan["schedule_id"], 2, False)
    assert await runtime.complete(db, row, {"source": "saved", "complete": True}) is False
    assert await db[runtime.MEMORY].count_documents({"user_id": "owner-a"}) == 0


@pytest.mark.asyncio
async def test_default_digest_has_no_provider_calls_and_public_result_is_json_safe(db):
    task = await runtime.enqueue(db, "owner-a", "team_digest", "native-digest-test", {})
    row = await runtime.claim_next(db, "owner-a")
    assert await runtime.process_claim(db, row) is True
    result = await runtime.task_get(db, "owner-a", task["task_id"])
    assert result["result"]["source"] == runtime.TASKS
    assert result["result"]["paid_model_calls"] is False
    import json
    json.dumps(result, allow_nan=False)
    assert result["attempt_history"][0]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_public_enqueue_task_id_remains_a_lookup_key_for_native_task(db):
    request_key = "http-denial-" + uuid.UUID(int=149).hex
    native_id = runtime.key("owner-a", "task:" + request_key)
    queued = await runtime.enqueue(db, "owner-a", "team_digest", request_key, {})
    native = await db[runtime.TASKS].find_one({"_id": native_id, "user_id": "owner-a"})
    assert native is not None and native["task_id"] == native_id
    found = await runtime.task_get(db, "owner-a", queued["task_id"])
    assert found is not None, "the public enqueue task_id must identify its persisted native task"
    assert queued["task_id"] == found["task_id"] == native_id


@pytest.mark.asyncio
async def test_public_task_id_survives_client_restart_checkpoint_completion_and_dedup(db, mongo_uri):
    from mezan_mcp.security import sanitize_output
    owner = "owner-a"
    request_key = "http-denial-" + uuid.UUID(int=149).hex
    queued = await runtime.enqueue(db, owner, "team_digest", request_key, {})
    assert queued["task_id"] == runtime.key(owner, "task:" + request_key)
    assert sanitize_output(queued["task_id"]) != queued["task_id"]
    first_client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        first_db = first_client[db.name]
        first = await runtime.claim_next(first_db, owner)
        assert first["_id"] == queued["task_id"]
        assert await runtime.checkpoint(first_db, first, {"phase": "read_complete", "result": {
            "source": "native_saved", "complete": False, "net_profit_sar": None,
            "body": "buyer@example.test 0551234567 access_token=privateValue",
            "task_id": first["_id"], "access_token": "never-public"}})
        await first_db[runtime.TASKS].update_one({"_id": first["_id"], "user_id": owner}, {
            "$set": {"lease_until": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    finally:
        first_client.close()
    restarted = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        fresh = restarted[db.name]
        assert (await runtime.task_get(fresh, owner, queued["task_id"]))["status"] == "running"
        second = await runtime.claim_next(fresh, owner)
        assert second["_id"] == first["_id"] and second["lease_token"] != first["lease_token"]
        assert second["attempts"] == 2
        assert await runtime.complete(fresh, first, {"source": "stale-worker"}) is False
        assert await runtime.process_claim(fresh, second,
            handler=lambda *_: pytest.fail("the saved checkpoint must survive restart")) is True
        completed = await runtime.task_get(fresh, owner, queued["task_id"])
        duplicate = await runtime.enqueue(fresh, owner, "team_digest", request_key, {})
        assert completed["task_id"] == duplicate["task_id"] == queued["task_id"]
        assert completed["status"] == duplicate["status"] == "completed"
        assert completed["result"]["net_profit_sar"] is None
        assert completed["result"]["task_id"] == sanitize_output(queued["task_id"])
        assert all(value not in repr(completed) for value in (
            "buyer@example.test", "0551234567", "privateValue", "never-public", "stale-worker"))
        assert "[email redacted]" in completed["result"]["body"]
        assert "[phone redacted]" in completed["result"]["body"]
        assert await runtime.task_get(fresh, "owner-b", queued["task_id"]) is None
        assert await runtime.task_get(fresh, owner, sanitize_output(queued["task_id"])) is None
        assert await fresh[runtime.TASKS].count_documents({"user_id": owner}) == 1
        assert await fresh[runtime.MEMORY].count_documents({"user_id": owner, "record_type": "system_observation"}) == 1
    finally:
        restarted.close()


def test_public_task_preserves_only_bound_native_task_id_and_keeps_payload_redacted():
    from copy import deepcopy
    from mezan_mcp.security import sanitize_output
    native_id = runtime.key("owner-a", "task:http-denial-" + uuid.UUID(int=149).hex)
    row = {"_id": native_id, "task_id": native_id, "kind": "team_digest", "status": "completed",
        "schedule_id": native_id, "source_observation_id": native_id,
        "parameters": {"task_id": native_id, "body": "buyer@example.test 0551234567"},
        "plan_context": {"body": "buyer@example.test 0551234567"},
        "result": {"task_id": native_id, "body": "buyer@example.test 0551234567 access_token=privateValue",
            "phone": "0551234567", "access_token": "privateValue"},
        "checkpoint": {"private": "not-public"}, "lease_token": "not-public"}
    original = deepcopy(row)
    result = runtime.public_task(row)
    assert row == original
    assert result["task_id"] == native_id
    assert result["parameters"]["task_id"] == result["result"]["task_id"] == sanitize_output(native_id)
    assert result["schedule_id"] == result["source_observation_id"] == sanitize_output(native_id)
    assert "_id" not in result and "checkpoint" not in result and "lease_token" not in result
    assert all(value not in repr(result) for value in ("buyer@example.test", "0551234567", "privateValue", "not-public"))
    assert result["provider_writes"] is False and result["paid_model_calls"] is False


@pytest.mark.parametrize("shape", ["mismatched", "missing_native_id", "uppercase", "non_hex", "short", "long", "non_string", "missing_task_id"])
def test_public_task_does_not_exempt_invalid_or_unbound_identifiers(shape):
    from mezan_mcp.security import sanitize_output
    native_id = runtime.key("owner-a", "task:http-denial-" + uuid.UUID(int=149).hex)
    row = {"_id": native_id, "task_id": native_id}
    if shape == "mismatched":
        row["_id"] = "a" * 64
    elif shape == "missing_native_id":
        row.pop("_id")
    elif shape == "missing_task_id":
        row.pop("task_id")
    else:
        row["task_id"] = {"uppercase": native_id.upper(), "non_hex": "g" + native_id[1:],
            "short": native_id[:-1], "long": native_id + "a", "non_string": 149}[shape]
        row["_id"] = row["task_id"]
    result = runtime.public_task(row)
    assert result["task_id"] == sanitize_output(row.get("task_id"))
    if isinstance(row.get("task_id"), str):
        assert "[phone redacted]" in result["task_id"]


@pytest.mark.parametrize("identifier", ["contains[redacted]", "contains space", "\ninvalid", "x" * 161, {"$ne": None}, None, 149])
def test_public_task_lookup_argument_validation_rejects_invalid_identifiers(identifier):
    from mezan_mcp import ai_team
    with pytest.raises(ValueError, match="argument"):
        ai_team.validate_arguments({"task_id": identifier}, {"properties": {"task_id": ai_team.IDENTIFIER}, "required": ["task_id"]})


def test_public_task_keeps_the_existing_serialized_capacity_boundary():
    native_id = runtime.key("owner-a", "task:public-capacity-boundary")
    row = {"_id": native_id, "task_id": native_id, "result": {"body": ""}}
    overhead = len(runtime.canonical(runtime.public_task(row)).encode())
    row["result"]["body"] = "x" * (32768 - overhead)
    assert len(runtime.canonical(runtime.public_task(row)).encode()) == 32768
    row["result"]["body"] += "x"
    with pytest.raises(ValueError, match="task_result_capacity"):
        runtime.public_task(row)


def test_public_task_checks_capacity_after_restoring_a_compressed_native_id(monkeypatch):
    from mezan_mcp import security
    native_id = runtime.key("owner-a", "task:public-capacity-boundary")
    row = {"_id": native_id, "task_id": native_id, "result": {"body": ""}}
    overhead = len(runtime.canonical(runtime.public_task(row)).encode())
    ordinary_sanitize = security.sanitize_output
    def compressed_identifier(value):
        sanitized = ordinary_sanitize(value)
        if isinstance(value, dict) and value.get("task_id") == native_id:
            sanitized["task_id"] = "[redacted]"
        return sanitized
    # Exercise a redactor that compresses the key while retaining all ordinary
    # PII rules. The final byte cap must not depend on a redaction's length.
    monkeypatch.setattr(security, "sanitize_output", compressed_identifier)
    row["result"]["body"] = "x" * (32768 - overhead)
    assert len(runtime.canonical(runtime.public_task(row)).encode()) == 32768
    row["result"]["body"] += "x"
    with pytest.raises(ValueError, match="task_result_capacity"):
        runtime.public_task(row)


@pytest.mark.asyncio
async def test_emergency_stop_fences_enqueues_claims_and_running_commits(db):
    await runtime.enqueue(db, "owner-a", "team_digest", "stop-inflight-test", {})
    row = await runtime.claim_next(db, "owner-a")
    await runtime.set_emergency_stop(db, {"id": "owner-a", "role": "owner"}, "owner-a", True)
    with pytest.raises(ValueError, match="emergency_stop"):
        await runtime.enqueue(db, "owner-a", "team_digest", "stopped-new-task", {})
    assert await runtime.claim_next(db, "owner-a") is None
    assert await runtime.complete(db, row, {"source": "saved"}) is False
    assert await db[runtime.MEMORY].count_documents({"user_id": "owner-a"}) == 0
    await runtime.set_emergency_stop(db, {"id": "owner-a", "role": "owner"}, "owner-a", False)
    assert (await runtime.enqueue(db, "owner-a", "team_digest", "resumed-new-task", {}))["status"] == "queued"


def test_daily_schedule_runs_at_riyadh_clock():
    schedule = {"cadence": "daily", "hour": 7, "minute": 0}
    stamp = runtime.latest_slot(schedule, datetime(2026, 12, 26, 4, 1, tzinfo=timezone.utc))
    assert stamp.isoformat() == "2026-12-26T04:00:00+00:00"


def test_report_periods_use_riyadh_days_and_preserve_legacy_idempotency_shape():
    clock = datetime(2026, 12, 31, 21, 30, tzinfo=timezone.utc)  # Jan 1 in Riyadh.
    assert runtime.parameters({}) == {"days": 1}
    assert runtime.parameters({"days": 3}) == {"days": 3}
    assert runtime.review_period({"days": 3}, clock=clock) == {"period": "custom", "from_date": "2026-12-30", "to_date": "2027-01-01"}
    assert runtime.review_period({"period_mode": "yesterday"}, clock=clock)["from_date"] == "2026-12-31"
    assert runtime.review_period({"period_mode": "today", "days": 3}, clock=clock)["from_date"] == "2027-01-01"
    assert runtime.review_period({"period_mode": "rolling_completed_days", "days": 3}, clock=clock) == {
        "period": "custom", "from_date": "2026-12-29", "to_date": "2026-12-31"}
    assert runtime.review_period({"period_mode": "month_to_date"}, clock=clock)["from_date"] == "2027-01-01"
    for mode in (None, {}, "refresh_provider"):
        with pytest.raises(ValueError, match="task_parameters_invalid"):
            runtime.parameters({"period_mode": mode})


@pytest.mark.asyncio
async def test_saved_reviews_use_canonical_read_boundary_and_keep_unknowns(db, monkeypatch):
    from types import SimpleNamespace
    from mezan_mcp import ads_decision_read
    import operational_finance_read_model as model
    monkeypatch.setattr(model, "configured_identity", lambda: SimpleNamespace(tenant_id="owner-a"))
    calls = []
    async def actual_boundary(_db, name, _identity, args):
        calls.append((name, args))
        return {"generated_at": "2026-12-26T06:00:00+00:00", "complete": False,
            "confirmed_sales_sar": 100, "net_profit_sar": None, "missing_data": ["historical_cost_missing"],
            "source_gaps": ["scope_unknown"], "sources": [{"source": "unified_orders", "records_read": 1,
                "last_source_update": None, "customer_email": "private@example.test"}], "read_budget": {"rows": 1},
            "period": {"from": args["from_date"], "to": args["to_date"]}, "private_payload": "not-for-memory",
            "items": [{"campaign_id": "campaign-1", "spend_sar": None, "profit_after_advertising_sar": None,
                "complete": False, "gaps": ["spend_unknown"], "customer_email": "private@example.test",
                "salla": {"confirmed_orders": 1, "revenue_sar": 100, "customer_name": "private"}}], "next_offset": 5}
    monkeypatch.setattr(ads_decision_read, "invoke", actual_boundary)
    for kind, tool in (("saved_finance_review", "mezan_business_profitability"), ("saved_campaign_review", "mezan_campaign_profitability")):
        result = await runtime.default_handler(db, {"user_id": "owner-a", "kind": kind, "parameters": {"period_mode": "yesterday"}})
        assert result["source"] == tool and result["complete"] is False
        assert result["requested_period"]["to_date"] == (datetime.now(timezone.utc).astimezone(runtime.RIYADH).date() - timedelta(days=1)).isoformat()
        assert result["sources"][0]["records_read"] == 1
        assert "private" not in repr(result) and "not-for-memory" not in repr(result)
        assert result["paid_model_calls"] is False and result["provider_writes"] is False
        if kind == "saved_finance_review":
            assert result["net_profit_sar"] is None and result["confirmed_sales_sar"] == 100
            assert not set(runtime.NATIVE_MARGIN_FIELDS) & set(result)
        else:
            assert result["items"][0]["spend_sar"] is None and result["next_offset"] == 5
            assert not set(runtime.NATIVE_MARGIN_FIELDS) & set(result["items"][0])
    assert [name for name, _ in calls] == ["mezan_business_profitability", "mezan_campaign_profitability"]
    monkeypatch.setattr(model, "configured_identity", lambda: SimpleNamespace(tenant_id="owner-b"))
    with pytest.raises(ValueError, match="owner_binding_mismatch"):
        await runtime.default_handler(db, {"user_id": "owner-a", "kind": "saved_finance_review", "parameters": {}})
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_canonical_saved_review_reads_real_native_sources_without_writes(db, monkeypatch):
    import json
    from mezan_mcp import finance_read
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", "https://runtime.example.test/")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1, "issuer": "https://runtime.example.test/",
        "subject": "runtime-subject", "tenant_id": "owner-a", "actor_id": "owner-a", "enabled": True}))
    monkeypatch.setattr(finance_read, "release_identity", lambda: {"release_id": "rg5-" + "a" * 64, "source_git_sha": "b" * 40})
    await db["settings"].insert_one({"user_id": "owner-a", "shipping_companies": [], "payment_methods": []})
    before = sorted(await db.list_collection_names())
    result = await runtime.default_handler(db, {"user_id": "owner-a", "kind": "saved_finance_review", "parameters": {"period_mode": "today"}})
    assert result["source"] == "mezan_business_profitability" and result["net_profit_sar"] is None
    assert result["complete"] is False and result["sources"]
    assert sorted(await db.list_collection_names()) == before
    assert await db["mezan_campaign_ai_shadow_jobs_v1"].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["saved_finance_review", "saved_campaign_review"])
@pytest.mark.parametrize("coverage", ["complete_margin", "missing_margin", "known_subtotal_only"])
async def test_saved_native_margin_preserves_its_scope_unknown_net_profit_and_no_scale_authority(db, monkeypatch, kind, coverage):
    from copy import deepcopy
    from types import SimpleNamespace
    from tests.test_mezan_mcp_ads_order_cost_evidence import native_state, current_order
    from tests.test_mezan_mcp_ads_decision import costs
    from mezan_mcp import ads_decision_read, ads_order_cost_evidence
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    from mezan_mcp.ads_decision_profit import order_facts, MARGIN_SCOPE, MARGIN_SOURCE
    from mezan_mcp.ads_decision_reports import business_profitability
    from mezan_mcp.ads_decision_marketing import campaign_profitability, ACCOUNTS, LEDGER, META_CAMPAIGNS
    import operational_finance_read_model as model
    import time

    owner = "owner-a"
    clock = datetime(2026, 11, 4, 0, 30, tzinfo=timezone.utc)
    native_period = runtime.review_period
    monkeypatch.setattr(runtime, "review_period", lambda arguments: native_period(arguments, clock=clock))
    monkeypatch.setattr(model, "configured_identity", lambda: SimpleNamespace(tenant_id=owner, scopes=frozenset({"mezan:finance:read"})))
    state = native_state()
    state.update(_id=owner, owner_id=owner)
    await db[ads_order_cost_evidence.STATES].insert_one(state)
    orders = []
    for index in range(2 if coverage == "known_subtotal_only" else 1):
        order = current_order()
        order.update(user_id=owner, products=[{"id": "line-only", "product_id": "p2", "sku": "AMS13367", "quantity": 1, "total_price": 100}])
        if index:
            order.update(order_id="two", salla_order_id="two", order_number="order-two")
            order["raw_by_source"]["salla_direct"].update(id="two", reference_id="order-two")
        orders.append(order)
    packet = await ads_order_cost_evidence.load_native_order_cost_evidence(db, owner, orders, session=None,
        expected_state=state, deadline=time.monotonic() + 8)
    facts = []
    for index, order in enumerate(orders):
        cost = deepcopy(costs()[1])
        if coverage == "missing_margin" or index:
            cost["calculation_cost_available"] = False
        fact = order_facts(order, [cost], {}, {}, "confirmed", native_cost_evidence=packet["orders"][order["order_id"]])
        facts.append(fact)
    await db[ACCOUNTS].insert_one({"user_id": owner, "provider": "meta_ads", "external_account_id": "account-a", "ad_account_id": "account-a",
        "mezan_integration_account_id": "native-account", "currency": "SAR", "timezone": "Asia/Riyadh", "connection_status": "connected", "connection_provenance": "api_connection"})
    await db[LEDGER].insert_many([{"user_id": owner, "order_key": fact["order_key"], "order_created_at": "2026-11-01T09:00:00+00:00",
        "attribution": {"quality": "confirmed", "decision_safe": True, "provider": "meta", "account_id": "account-a", "campaign_id": "campaign-a"}} for fact in facts])
    await db[META_CAMPAIGNS].insert_many([{"user_id": owner, "ad_account_id": "account-a", "campaign_id": "campaign-a", "date": f"2026-11-0{day}",
        "currency_native": "SAR", "spend_native": 5, "clicks": 1, "purchases": 0, "purchase_value_native": 0, "observed_at": clock.isoformat()} for day in (1, 2, 3)])
    canonical = []
    async def boundary(data, name, identity, arguments):
        period = ads_decision_read.period_for(arguments, now=clock)
        scoped = DecisionDatabase(data, owner, deadline=time.monotonic() + 15)
        if name == "mezan_business_profitability":
            report = await business_profitability(scoped, owner, period, facts, identity.scopes)
        else:
            report = await campaign_profitability(scoped, owner, period, facts, arguments=arguments, scopes=identity.scopes)
        canonical.append(deepcopy(report))
        # Future report expansion must not silently move private proof into
        # shared memory. Only the explicit canonical margin fields may pass.
        report["native_cost_proof"] = {"txn_group_id": "never-return-private-journal", "customer_name": "never-return-private-customer"}
        for campaign in report.get("items", []):
            campaign["cost_component_provenance"] = report["native_cost_proof"]
        return {**report, "generated_at": clock.isoformat()}
    monkeypatch.setattr(ads_decision_read, "invoke", boundary)

    task = await runtime.enqueue(db, owner, kind, "native-margin-" + kind + "-" + coverage,
        {"days": 3, "period_mode": "rolling_completed_days"})
    claim = await runtime.claim_next(db, owner)
    assert await runtime.process_claim(db, claim) is True
    stored = await runtime.task_get(db, owner, task["task_id"])
    observation = await db[runtime.MEMORY].find_one({"task_id": task["task_id"]})
    assert observation["result"] == stored["result"]
    source = canonical[0] if kind == "saved_finance_review" else canonical[0]["items"][0]
    saved = stored["result"] if kind == "saved_finance_review" else stored["result"]["items"][0]
    assert {key: saved[key] for key in runtime.NATIVE_MARGIN_FIELDS} == {key: source[key] for key in runtime.NATIVE_MARGIN_FIELDS}
    assert saved["margin_scope"] == MARGIN_SCOPE and saved["margin_source_contract"] == MARGIN_SOURCE
    assert saved["complete"] is False
    if coverage == "complete_margin":
        assert saved["order_margin_before_shared_operating_expenses_sar"] == 34.95 and saved["native_order_margin_complete"] is True
    else:
        assert saved["order_margin_before_shared_operating_expenses_sar"] is None and saved["native_order_margin_complete"] is False
        assert saved["margin_missing_data"]
    if coverage == "known_subtotal_only":
        assert saved["known_order_margin_before_shared_operating_expenses_subtotal_sar"] == 34.95
        assert saved["order_margin_after_ads_before_unallocated_expenses_sar"] is None
    assert saved["expense_coverage_gaps"] and "never-return" not in repr(observation)
    assert "break_even_cpa_sar" not in saved and "target_cpa_sar" not in saved
    if kind == "saved_finance_review":
        assert saved["net_profit_sar"] is None and saved["contribution_before_ads_sar"] is None
        assert saved["daily_break_even_sales_before_ads_sar"] is None
    else:
        assert saved["profit_before_advertising_sar"] is None and saved["profit_after_advertising_sar"] is None
        assert saved["eligible_to_scale"] is False and saved["customer_acquisition_cost_sar"] is None
    assert stored["result"]["provider_writes"] is False and stored["result"]["paid_model_calls"] is False
    assert len(runtime.canonical(stored["result"]).encode()) <= 32768


@pytest.mark.asyncio
async def test_stop_interleaved_at_activation_cas_cannot_leave_an_active_schedule(db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    actor = {"id": "owner-a", "role": "owner"}
    schedule = await runtime.save_schedule(db, "owner-a", "stop-race", "team_digest", {"cadence": "interval", "interval_minutes": 15}, {})
    stop_attempted = asyncio.Event()
    stopping = []
    update = AsyncIOMotorCollection.update_one
    cas = AsyncIOMotorCollection.find_one_and_update
    async def observe_stop(collection, query, change, **kwargs):
        if collection.name == runtime.CONTROL and (change.get("$set") or {}).get("emergency_stop") is True:
            stop_attempted.set()
        return await update(collection, query, change, **kwargs)
    async def stop_before_schedule_cas(collection, *args, **kwargs):
        if collection.name == runtime.SCHEDULES and not stopping:
            stop = asyncio.create_task(runtime.set_emergency_stop(db, actor, "owner-a", True))
            stopping.append(stop)
            await asyncio.wait_for(stop_attempted.wait(), timeout=3)
            if kwargs.get("session") is None:
                # A legacy nontransactional CAS admits a completed stop before
                # its stale activation write. The new owner-control fence holds
                # the stop until this transaction commits, then stop pauses it.
                await stop
        return await cas(collection, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", observe_stop)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one_and_update", stop_before_schedule_cas)
    try:
        await runtime.activate_schedule(db, actor, "owner-a", schedule["schedule_id"], 1, True)
    except ValueError as error:
        # If first-use namespace contention aborts activation, its fresh retry
        # sees the committed stop and must reject rather than reactivate.
        assert str(error) == "team_emergency_stop"
    await asyncio.wait_for(stopping[0], timeout=5)
    native = await db[runtime.SCHEDULES].find_one({"_id": schedule["schedule_id"]})
    assert (native["state"], native["revision"]) in {("paused", 3), ("pending_owner_activation", 1)}
    assert await runtime.emergency_stopped(db, "owner-a") is True
    await runtime.set_emergency_stop(db, actor, "owner-a", False)
    assert await runtime.enqueue_due(db, "owner-a", now=datetime.now(timezone.utc) + timedelta(hours=1)) == 0
    assert await db[runtime.TASKS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_aborted_first_namespace_commit_retries_same_task_identity(db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    commit = AsyncIOMotorClientSession.commit_transaction
    commits = []
    assert runtime.CONTROL not in await db.list_collection_names()
    async def first_namespace_conflict(session):
        commits.append(session)
        if len(commits) == 1:
            await session.abort_transaction()
            raise OperationFailure("synthetic first-namespace aborted commit", code=112,
                details={"errorLabels": ["TransientTransactionError"]})
        return await commit(session)
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", first_namespace_conflict)
    result = await runtime.enqueue(db, "owner-a", "team_digest", "first-namespace-retry", {})
    assert len(commits) == 2
    assert result["task_id"] == runtime.key("owner-a", "task:first-namespace-retry")
    assert await db[runtime.TASKS].count_documents({}) == 1
    assert await db[runtime.CONTROL].count_documents({}) == 1


@pytest.mark.asyncio
async def test_lost_commit_ack_retries_same_transaction_without_replaying_callback(db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    commit = AsyncIOMotorClientSession.commit_transaction
    sessions = []
    async def commit_then_lose_ack(session):
        sessions.append(session)
        result = await commit(session)
        if len(sessions) == 1:
            raise OperationFailure("synthetic lost commit acknowledgement", code=91,
                details={"errorLabels": ["UnknownTransactionCommitResult"]})
        return result
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit_then_lose_ack)
    callbacks = []
    async def write(session):
        callbacks.append(True)
        await db["transaction_probe"].insert_one({"_id": "same-owner-decision", "user_id": "owner-a"}, session=session)
        return {"saved": True}
    assert await runtime.transaction(db, write) == {"saved": True}
    assert len(callbacks) == 1 and len(sessions) == 2 and sessions[0] is sessions[1]
    assert await db["transaction_probe"].count_documents({}) == 1


async def _expired_native_read(db, owner, producer):
    """Use the real native deadline guards, rather than fabricate an error."""
    import time
    if producer == "decision":
        from mezan_mcp.ads_decision_sources import DecisionDatabase
        DecisionDatabase(db, owner, deadline=time.monotonic() - 1).remaining_ms()
    else:
        from mezan_mcp.finance_read import bounded_read
        await bounded_read(db.users, {"id": owner}, {"role": 1}, deadline=time.monotonic() - 1)
    pytest.fail("The expired native deadline did not reject the read")


async def _saved_retry_evidence(db, row):
    return await db.synthetic_saved_review_evidence.find_one(
        {"user_id": row["user_id"]}, {"_id": 0, "user_id": 0})


@pytest.mark.asyncio
@pytest.mark.parametrize("producer,code", [
    ("decision", "finance_mcp_decision_read_timeout"),
    ("finance", "finance_mcp_read_timeout"),
])
async def test_native_read_timeout_retries_after_client_restart_without_duplicate_result(db, mongo_uri, producer, code):
    from fastapi import HTTPException
    owner = "owner-a"
    queued = await runtime.enqueue(db, owner, "saved_finance_review", "native-timeout-restart-" + producer, {})
    await db.synthetic_saved_review_evidence.insert_one({"user_id": owner,
        "source": "synthetic_saved_evidence", "complete": False, "net_profit_sar": None,
        "source_gaps": ["synthetic_coverage_unknown"], "provider_writes": False, "paid_model_calls": False})
    observed_errors = []
    async def expired(native_db, row):
        try:
            await _expired_native_read(native_db, row["user_id"], producer)
        except HTTPException as error:
            observed_errors.append((error.status_code, error.detail))
            raise

    first_client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        first = await runtime.claim_next(first_client[db.name], owner)
        assert await runtime.process_claim(first_client[db.name], first, handler=expired) is False
    finally:
        first_client.close()
    assert observed_errors == [(503, {"code": code})]
    waiting = await db[runtime.TASKS].find_one({"_id": queued["task_id"]})
    assert waiting["status"] == "retry_wait"
    assert waiting["attempts"] == 1 and waiting["error_code"] == "source_temporarily_unavailable"
    assert runtime.aware(waiting["next_attempt_at"]) > runtime.now()
    assert await db[runtime.MEMORY].count_documents({"user_id": owner}) == 0

    await db[runtime.TASKS].update_one({"_id": queued["task_id"]},
        {"$set": {"next_attempt_at": runtime.now() - timedelta(seconds=1)}})
    restarted = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    try:
        fresh = restarted[db.name]
        second = await runtime.claim_next(fresh, owner)
        assert second["task_id"] == queued["task_id"] and second["attempts"] == 2
        assert second["request_hash"] == first["request_hash"]
        assert second["lease_token"] != first["lease_token"]
        assert await runtime.complete(fresh, first, {"source": "late_old_worker"}) is False
        assert await runtime.process_claim(fresh, second, handler=_saved_retry_evidence) is True
        assert await runtime.complete(fresh, second, {"source": "duplicate"}) is False
        assert await runtime.claim_next(fresh, owner) is None
        task = await runtime.task_get(fresh, owner, queued["task_id"])
        observation = await fresh[runtime.MEMORY].find_one({"task_id": queued["task_id"], "user_id": owner})
        assert task["status"] == "completed" and task["result"]["net_profit_sar"] is None
        assert task["result"] == observation["result"]
        assert [attempt["outcome"] for attempt in task["attempt_history"]] == ["retry_wait", "completed"]
        assert observation["execution_authority"] is False
        assert await fresh[runtime.MEMORY].count_documents({"task_id": queued["task_id"]}) == 1
    finally:
        restarted.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,detail", [
    (403, {"code": "finance_mcp_read_timeout"}),
    (503.0, {"code": "finance_mcp_read_timeout"}),
    (403, {"code": "finance_mcp_binding_revoked"}),
    (503, {"code": "finance_mcp_release_unverified"}),
    (503, {"code": "finance_mcp_unknown"}),
    (503, {"code": "finance_mcp_capacity_exceeded"}),
    (503, "finance_mcp_read_timeout"),
    (503, {"message": "finance_mcp_read_timeout"}),
    (503, {"code": ["finance_mcp_read_timeout"]}),
    (503, {"code": "finance_mcp_read_timeout", "extra": "untrusted-private-error"}),
    (409, {"code": "finance_mcp_decision_read_timeout"}),
])
async def test_native_timeout_retry_allowlist_does_not_retry_other_http_errors(db, status, detail):
    from fastapi import HTTPException
    # This deterministic string-detail case also exercises an opaque task hash
    # containing phone-like digits without changing its native lookup identity.
    suffix = uuid.UUID(int=149).hex if isinstance(detail, str) else uuid.uuid4().hex
    request_key = "http-denial-" + suffix
    queued = await runtime.enqueue(db, "owner-a", "saved_finance_review", request_key, {})
    row = await runtime.claim_next(db, "owner-a")
    assert row["_id"] == row["task_id"] == runtime.key("owner-a", "task:" + request_key)
    assert queued["task_id"] == row["_id"]
    async def denied(*_):
        raise HTTPException(status, detail)
    assert await runtime.process_claim(db, row, handler=denied) is False
    stored = await db[runtime.TASKS].find_one({"_id": row["_id"], "user_id": "owner-a"})
    assert stored["status"] == "failed" and stored["error_code"] == "source_review_required"
    assert stored["attempts"] == 1
    assert "untrusted-private-error" not in repr(stored)
    assert await runtime.claim_next(db, "owner-a") is None
    assert await db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_native_read_capacity_error_remains_terminal(db):
    from mezan_mcp.ads_decision_sources import DecisionDatabase, MAX_ROWS
    task = await runtime.enqueue(db, "owner-a", "saved_finance_review", "native-capacity-terminal", {})
    row = await runtime.claim_next(db, "owner-a")
    async def capacity(native_db, claimed):
        DecisionDatabase(native_db, claimed["user_id"]).check_capacity(0, MAX_ROWS + 1)
    assert await runtime.process_claim(db, row, handler=capacity) is False
    stored = await runtime.task_get(db, "owner-a", task["task_id"])
    assert stored["status"] == "failed" and stored["attempts"] == 1
    assert stored["error_code"] == "source_review_required"
    assert await db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_native_read_timeout_respects_last_attempt_bound(db):
    task = await runtime.enqueue(db, "owner-a", "saved_finance_review", "native-timeout-exhaustion", {})
    async def expired(native_db, claimed):
        await _expired_native_read(native_db, claimed["user_id"], "decision")
    for attempt in range(1, runtime.MAX_ATTEMPTS + 1):
        row = await runtime.claim_next(db, "owner-a")
        assert row["attempts"] == attempt
        assert await runtime.process_claim(db, row, handler=expired) is False
        stored = await runtime.task_get(db, "owner-a", task["task_id"])
        assert stored["status"] == ("retry_wait" if attempt < runtime.MAX_ATTEMPTS else "failed")
        await db[runtime.TASKS].update_one({"_id": task["task_id"]},
            {"$set": {"next_attempt_at": runtime.now() - timedelta(seconds=1)}})
    assert await runtime.claim_next(db, "owner-a") is None
    assert await db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_native_read_timeout_cannot_mutate_a_lost_lease(db):
    task = await runtime.enqueue(db, "owner-a", "saved_finance_review", "native-timeout-lost-lease", {})
    first = await runtime.claim_next(db, "owner-a")
    async def expired_after_lease(native_db, claimed):
        await native_db[runtime.TASKS].update_one({"_id": claimed["_id"]},
            {"$set": {"lease_until": runtime.now() - timedelta(seconds=1)}})
        await _expired_native_read(native_db, claimed["user_id"], "finance")
    assert await runtime.process_claim(db, first, handler=expired_after_lease) is False
    untouched = await db[runtime.TASKS].find_one({"_id": task["task_id"]})
    assert untouched["status"] == "running" and untouched["attempts"] == 1
    assert untouched.get("attempt_history") is None
    second = await runtime.claim_next(db, "owner-a")
    assert second["lease_token"] != first["lease_token"] and second["attempts"] == 2
    assert await runtime.complete(db, first, {"source": "stale"}) is False
    assert await db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["stop", "owner_disabled"])
async def test_native_read_timeout_does_not_resume_after_owner_revocation(db, revocation):
    task = await runtime.enqueue(db, "owner-a", "saved_finance_review", "native-timeout-revoked-" + revocation, {})
    row = await runtime.claim_next(db, "owner-a")
    async def expired(native_db, claimed):
        await _expired_native_read(native_db, claimed["user_id"], "decision")
    assert await runtime.process_claim(db, row, handler=expired) is False
    assert (await runtime.task_get(db, "owner-a", task["task_id"]))["status"] == "retry_wait"
    await db[runtime.TASKS].update_one({"_id": task["task_id"]},
        {"$set": {"next_attempt_at": runtime.now() - timedelta(seconds=1)}})
    if revocation == "stop":
        await runtime.set_emergency_stop(db, {"id": "owner-a", "role": "owner"}, "owner-a", True)
        await runtime.set_emergency_stop(db, {"id": "owner-a", "role": "owner"}, "owner-a", False)
        assert (await runtime.task_get(db, "owner-a", task["task_id"]))["error_code"] == "owner_emergency_stop"
    else:
        await db.users.update_one({"id": "owner-a"}, {"$set": {"disabled": True}})
    assert await runtime.claim_next(db, "owner-a") is None
    assert await db[runtime.MEMORY].count_documents({}) == 0


@pytest.mark.asyncio
async def test_unknown_commit_exhaustion_never_replays_work_or_claims_failure(db, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    commit = AsyncIOMotorClientSession.commit_transaction
    callbacks = []
    commits = []
    async def unknown_ack(session):
        commits.append(session)
        await commit(session)
        raise OperationFailure("synthetic unresolved acknowledgement", code=91,
            details={"errorLabels": ["UnknownTransactionCommitResult", "TransientTransactionError"]})
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", unknown_ack)
    async def write(session):
        callbacks.append(True)
        await db["transaction_probe"].insert_one({"_id": "committed-once"}, session=session)
    with pytest.raises(OperationFailure) as captured:
        await runtime.transaction(db, write)
    assert captured.value.has_error_label("UnknownTransactionCommitResult")
    assert len(callbacks) == 1 and len(commits) == 3 and len({id(session) for session in commits}) == 1
    assert await db["transaction_probe"].count_documents({}) == 1
