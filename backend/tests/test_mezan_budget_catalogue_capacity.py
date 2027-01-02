"""Optional catalogue capacity inside the original owner-bound native snapshot."""
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import time
from threading import Lock
from uuid import uuid4

import httpx
from motor.motor_asyncio import AsyncIOMotorClient
from fastapi import HTTPException
from pymongo import monitoring
from pymongo.errors import ExecutionTimeout
from pymongo.read_concern import ReadConcern
import pytest
import pytest_asyncio

from mezan_mcp import ads_decision_marketing as marketing
from mezan_mcp import ads_decision_reports as reports, ai_executive as executive, ads_decision_sources as sources
from mezan_mcp.ads_decision_read import period_for
from mezan_mcp.ads_decision_sources import DecisionDatabase
from mezan_mcp.gateway import _validate_tool_arguments
from mezan_mcp.security import Principal
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h

OWNER = "budget-capacity-owner"
AID = "synthetic-account"
NOW = datetime(2026, 12, 26, 20, 30, tzinfo=timezone.utc)
SCOPES = frozenset({"mezan:finance:read"})


class ReadAudit(monitoring.CommandListener):
    """Record command metadata/counts only, never source documents or tokens."""
    def __init__(self):
        self.lock = Lock()
        self.requests, self.batches, self.closures = [], [], []

    def started(self, event):
        if event.command_name == "killCursors":
            with self.lock:
                self.closures.append({"database": event.database_name, "collection": event.command["killCursors"]})
        if event.command_name == "find":
            command = event.command
            with self.lock:
                self.requests.append({"database": event.database_name, "collection": command["find"],
                    "filter": deepcopy(command.get("filter")), "projection": deepcopy(command.get("projection")),
                    "limit": command.get("limit"), "batch_size": command.get("batchSize")})

    def succeeded(self, event):
        if event.command_name in {"find", "getMore"}:
            cursor = event.reply.get("cursor") or {}
            batch = cursor.get("firstBatch", cursor.get("nextBatch", []))
            with self.lock:
                self.batches.append({"namespace": cursor.get("ns"), "rows": len(batch)})

    def failed(self, event):
        pass

    def clear(self):
        with self.lock:
            self.requests.clear()
            self.batches.clear()
            self.closures.clear()

    def capture(self, database, collection):
        with self.lock:
            return ([deepcopy(row) for row in self.requests
                     if row["database"] == database and row["collection"] == collection],
                    sum(row["rows"] for row in self.batches if row["namespace"] == database + "." + collection))


    def closed(self, database, collection):
        with self.lock:
            return sum(row["database"] == database and row["collection"] == collection for row in self.closures)

@pytest.fixture
def audit():
    return ReadAudit()


@pytest_asyncio.fixture
async def db(mongo_uri, audit):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000, event_listeners=[audit])
    name = "budget_catalogue_capacity_" + uuid4().hex
    database = client[name]
    await database.command("ping")
    try:
        yield database
    finally:
        await client.drop_database(name)
        client.close()


@asynccontextmanager
async def snapshot(db, **changes):
    async with await db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            yield DecisionDatabase(db, OWNER, session=session, **changes)


async def documents(db, limit=1100):
    return {name: await db[name].find({}).sort("_id", 1).to_list(limit)
            for name in await db.list_collection_names()}


def native_row(platform, index, *, owner=OWNER, account=AID):
    row = {"user_id": owner, "ad_account_id": account, "observed_at": NOW.isoformat()}
    if platform == "meta":
        return {**row, "campaign_id": "owned-" + str(index), "date": "2026-12-26",
                "currency_native": "SAR", "spend_native": 0, "daily_budget_native": 10,
                "status": "ACTIVE", "effective_status": "ACTIVE"}
    return {**row, "external_id": "owned-" + str(index), "entity_type": "campaign", "active": True,
            "status": "ACTIVE", "updated_at": NOW.isoformat(), "raw": {"daily_budget_micro": 10000000}}


async def seed(db, platform, *, hourly=False, count=500):
    await db[marketing.ACCOUNTS].insert_many([{"user_id": owner, "provider": platform + "_ads",
        "external_account_id": AID, "ad_account_id": AID, "mezan_integration_account_id": "native-account",
        "connection_provenance": "api_connection", "connection_status": "connected", "mezan_selected": True,
        "currency": "SAR", "timezone": "Asia/Riyadh"} for owner in (OWNER, "foreign-owner")])
    name = marketing.META_CAMPAIGNS if platform == "meta" else marketing.SNAP_ENTITIES
    excluded = [native_row(platform, i, owner="foreign-owner") for i in range(3)]
    excluded += [native_row(platform, i, account="unconnected-account") for i in range(2)]
    for i in range(2):
        row = native_row(platform, i + 1000)
        row.update({"date": "2026-12-22"} if platform == "meta" else {"active": False})
        excluded.append(row)
    for index, row in enumerate(excluded):
        row["campaign_id" if platform == "meta" else "external_id"] = "excluded-" + str(index)
        if platform == "meta":
            row["daily_budget_native"] = 999999
        else:
            row["raw"]["daily_budget_micro"] = 999999000000
    await db[name].insert_many([native_row(platform, i) for i in range(count)] + excluded)
    if hourly:
        start = period_for({}, NOW)["start"].astimezone(timezone.utc)
        rows = []
        for index in range(24):
            point = start + timedelta(hours=index)
            row = {"user_id": OWNER, "ad_account_id": AID, "spend_native": 100}
            if platform == "snapchat":
                row.update(entity_type="ad_account", external_id=AID, hour_start_utc=point,
                    currency="SAR", updated_at=NOW.isoformat(), action_report_time="conversion",
                    attribution_key=marketing.SNAP_ATTRIBUTION_KEY, coverage={"status": "complete"})
            else:
                row.update(provider=platform, hour_start_utc=point.isoformat(timespec="seconds"),
                    account_timezone="Asia/Riyadh", currency_native="SAR", observed_at=NOW.isoformat())
                # The known fixture has one explicit value per elapsed hour.
                qualified = row.get("spend_native") is not None and point <= NOW
                row["coverage"] = {"version": 1, "status": "complete" if qualified else "incomplete",
                    "complete_response": True, "explicit_spend_present": row.get("spend_native") is not None,
                    "provider_row_count": 1, "provider": platform, "ad_account_id": row["ad_account_id"],
                    "hour_start_utc": row["hour_start_utc"], "account_timezone": row["account_timezone"],
                    "currency_native": row["currency_native"], "observed_at": row["observed_at"]}
            rows.append(row)
        await db[marketing.SNAP_HOURS if platform == "snapchat" else marketing.HOURS].insert_many(rows)
    return name


def check_read_audit(audit, db, name, platform, expected_rows):
    calls, returned_rows = audit.capture(db.name, name)
    assert len(calls) == 1 and returned_rows == expected_rows
    # Snapshot Snapchat uses the unchanged shared 20,000-row guard; Meta keeps its optional 500-row catalogue.
    assert calls[0]["limit"] == (20001 if platform == "snapchat" else 501)
    assert calls[0]["projection"] == marketing.COLLECTION_PROJECTIONS[name]
    expected = {"user_id": OWNER, "ad_account_id": AID}
    expected.update({"date": {"$gte": "2026-12-24", "$lte": "2026-12-26"}} if platform == "meta" else
                    {"active": True, "entity_type": {"$in": ["campaign", "ad_squad"]}})
    assert calls[0]["filter"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "snapchat"])
@pytest.mark.parametrize("hourly", [False, True])
async def test_native_500_control_501_partial_catalogue_preserves_spend(db, audit, platform, hourly):
    name = await seed(db, platform, hourly=hourly)
    period = period_for({}, NOW)
    before = await documents(db)
    audit.clear()
    async with snapshot(db) as scoped:
        control = await marketing.budget_monitor(scoped, OWNER, period, scopes=SCOPES)
    check_read_audit(audit, db, name, platform, 500)
    assert await documents(db) == before
    assert len(control["budgets"]["items"]) == 100 and control["budgets"]["complete"] is False
    assert control["total_spend_sar"] == (2400 if hourly else None)
    assert control["remaining_sar"] == (12600 if hourly else None)
    await db[name].insert_one(native_row(platform, 500))
    before = await documents(db)
    audit.clear()
    async with snapshot(db) as scoped:
        result = await marketing.budget_monitor(scoped, OWNER, period, scopes=SCOPES)
        assert scoped.rows < 20000 and scoped.bytes < 16 * 1024 * 1024
    check_read_audit(audit, db, name, platform, 501)
    assert await documents(db) == before
    assert result["read_only"] is True and result["unknown_is_zero"] is False
    assert result["automatic_spend_enforcement"] is False
    assert result["budgets"]["complete"] is False and len(result["budgets"]["items"]) == 100
    if platform == "meta":
        gap = next(row for row in result["budgets"]["gaps"] if row["reason"] == "saved_budget_catalogue_capacity")
        assert gap["platform"] == platform and gap["account_id"] == AID
        assert gap["source_limit"] == 500 and gap["observed_rows"] == 501
    else:
        assert not any(row["reason"] == "saved_budget_catalogue_capacity" for row in result["budgets"]["gaps"])
        assert all(row["configured_limit_only"] is True and row["authority_eligible"] is False
                   for row in result["budgets"]["items"])
    assert result["budgets"]["aggregation"] == control["budgets"]["aggregation"]
    assert all(row["entity_id"] in {"owned-" + str(i) for i in range(501)}
               and row["account_id"] == AID and row["amount_native"] == row["amount_sar"] == 10
               for row in result["budgets"]["items"])
    for key in ("total_spend_sar", "known_subtotal_sar", "remaining_sar", "complete",
                "forecast_end_of_day_sar", "platforms", "alerts", "unknown_is_zero"):
        assert result[key] == control[key]
    assert json.loads(json.dumps(result, allow_nan=False))["budgets"]["complete"] is False
    if hourly:
        # Counterfactual pure gate control only, not returned native evidence.
        campaigns = {"complete": True, "items": [{"complete": True, "eligible_to_scale": True,
            "platform": platform, "campaign_id": "one", "purchased_products": [{"product_id": "p", "quantity": 1}]}]}
        inventory = {"snapshot_complete": True, "items": [{"product_id": "p", "complete": True, "available": 2}]}
        products = [{"id": "p"}]
        complete_control = {**result, "budgets": {**result["budgets"], "complete": True}}
        assert len(reports.scale_readiness(campaigns, inventory, complete_control, products)) == 1
        assert reports.scale_readiness(campaigns, inventory, result, products) == []


def test_budget_caller_schema_still_accepts_empty_arguments_only(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    assert _validate_tool_arguments("mezan_ads_budget_monitor", {}) is None
    with pytest.raises(ValueError, match="Unsupported tool argument: limit"):
        _validate_tool_arguments("mezan_ads_budget_monitor", {"limit": 2})


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "snapchat"])
async def test_native_decision_and_executive_renderers_keep_catalogue_gap_json(db, platform, monkeypatch):
    await seed(db, platform, hourly=True, count=501)
    # Exercise the original disabled-inventory predicate and its existing
    # partial-dashboard path; no auth/release/reader function is overridden.
    monkeypatch.delenv("MEZAN_MCP_INVENTORY_READ_ENABLED", raising=False)
    monkeypatch.setenv("MEZAN_AI_ADS_AUTHORITY_ENABLED", "false")
    principal = Principal("catalogue-subject", OWNER, SCOPES | frozenset({"mezan:read"}))
    period = period_for({}, NOW)
    before = await documents(db)
    async with snapshot(db) as scoped:
        decision = await reports.dashboard(db, scoped, OWNER, principal, {}, period, [])
        result = await executive.build(scoped, OWNER, principal, facts=[], source_gaps=[], clock=NOW,
            release={}, selected_dashboard=decision)
    assert await documents(db) == before
    assert decision["budget"]["total_spend_sar"] == 2400
    assert decision["budget"]["budgets"]["complete"] is False
    assert decision["scale_eligible_campaigns"] == [] and decision["complete"] is False
    assert result["selected_period_decision"]["budget"] == decision["budget"]
    assert result["advertising_authority"]["effective_enabled"] is False
    assert result["advertising_authority"]["hard_spend_cap_guaranteed"] is False
    assert result["provider_writes"] is False and result["financial_writes"] is False
    assert result["paid_model_calls"] is False and result["unknown_is_zero"] is False
    json.dumps(decision, allow_nan=False)
    assert len(json.dumps(result, allow_nan=False).encode()) <= 512 * 1024


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "snapchat"])
async def test_original_http_harness_keeps_three_public_tools_read_only(h, platform):
    # Keep the original harness's synthetic OAuth/release boundary as-is.
    # This test adds no predicate, route, financial-reader or catalogue stubs.
    owner = h.identity.tenant_id
    stamp = datetime.now(timezone.utc)
    day = stamp.astimezone(marketing.RIYADH).date().isoformat()
    await h.db[marketing.ACCOUNTS].insert_one({"user_id": owner, "provider": platform + "_ads",
        "external_account_id": AID, "ad_account_id": AID, "mezan_integration_account_id": "native-account",
        "connection_provenance": "api_connection", "connection_status": "connected", "mezan_selected": True,
        "currency": "SAR", "timezone": "Asia/Riyadh"})
    name = marketing.META_CAMPAIGNS if platform == "meta" else marketing.SNAP_ENTITIES
    catalogue = [native_row(platform, index, owner=owner) for index in range(501)]
    for row in catalogue:
        row["observed_at"] = stamp.isoformat()
        row.update({"date": day} if platform == "meta" else {"updated_at": stamp.isoformat()})
    await h.db[name].insert_many(catalogue)
    before = await documents(h.db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="https://test") as client:
        for tool in ("mezan_ads_budget_monitor", "mezan_ads_decision_dashboard", "mezan_ai_executive_dashboard"):
            response = await client.post("/api/ai/mcp", headers={"Authorization": "Bearer synthetic"}, json={
                "jsonrpc": "2.0", "id": tool, "method": "tools/call", "params": {"name": tool, "arguments": {}}})
            wire = response.json()
            assert response.status_code == 200 and wire["result"]["isError"] is False, wire
            payload = wire["result"]["structuredContent"]
            budget = payload if tool == "mezan_ads_budget_monitor" else payload["budget"]
            assert budget["budgets"]["complete"] is False and len(budget["budgets"]["items"]) == 100
            capacity_gap = any(gap["reason"] == "saved_budget_catalogue_capacity" for gap in budget["budgets"]["gaps"])
            assert capacity_gap is (platform == "meta")
            assert budget["total_spend_sar"] is None and budget["remaining_sar"] is None
            assert budget["unknown_is_zero"] is False and budget["automatic_spend_enforcement"] is False
            assert payload["read_only"] is True and payload["read_budget"]["maximum_bytes"] == 16 * 1024 * 1024
            assert "private@example.test" not in json.dumps(payload, allow_nan=False)
    assert await documents(h.db) == before


@pytest.mark.asyncio
async def test_noncatalogue_account_capacity_is_not_softened(db):
    await db[marketing.ACCOUNTS].insert_many([{"user_id": OWNER, "provider": "meta_ads",
        "external_account_id": str(i), "ad_account_id": str(i),
        "connection_provenance": "api_connection", "connection_status": "connected"} for i in range(201)])
    before = await documents(db)
    async with snapshot(db) as scoped:
        with pytest.raises(ValueError, match="^ads_decision_source_scope_too_large$"):
            await marketing.budget_monitor(scoped, OWNER, period_for({}, NOW), scopes=SCOPES)
    assert await documents(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["meta", "snapchat"])
@pytest.mark.parametrize("capacity", ["rows", "bytes"])
async def test_shared_native_capacity_error_escapes_optional_catalogue(db, platform, capacity):
    await seed(db, platform, count=501)
    before = await documents(db)
    async with snapshot(db) as scoped:
        if capacity == "rows":
            scoped.rows = sources.MAX_ROWS - 1
        else:
            scoped.bytes = sources.MAX_BYTES - 50000
        with pytest.raises(HTTPException) as caught:
            await marketing.budget_monitor(scoped, OWNER, period_for({}, NOW), scopes=SCOPES)
    assert caught.value.status_code == 503
    assert caught.value.detail == {"code": "finance_mcp_decision_source_capacity"}
    assert sources.MAX_ROWS == 20000 and sources.MAX_BYTES == 16 * 1024 * 1024
    assert sources.MAX_SECONDS == 15
    assert await documents(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["owner", "deadline"])
async def test_native_owner_and_deadline_gates_escape_catalogue(db, gate):
    await seed(db, "meta", count=501)
    before = await documents(db)
    async with snapshot(db) as scoped:
        accounts, settings, _ = await marketing._context(scoped, OWNER)
        if gate == "owner":
            scoped = DecisionDatabase(db, "foreign-owner", session=scoped.session)
        else:
            scoped.deadline = time.monotonic() - 1
        with pytest.raises(HTTPException) as caught:
            await marketing._budget_observations(scoped, OWNER, accounts, settings, NOW, SCOPES)
    assert caught.value.status_code == (403 if gate == "owner" else 503)
    assert caught.value.detail == {"code": "finance_mcp_decision_" +
        ("tenant_query_denied" if gate == "owner" else "read_timeout")}
    assert await documents(db) == before


class FaultCursor:
    """A failing source boundary: the real query/scope check still runs."""
    def __init__(self, native, error):
        self.native, self.error = native, error

    def limit(self, value):
        self.native.limit(value)
        return self

    async def to_list(self, length=None):
        await self.native.cursor.close()
        raise self.error


class FaultCollection:
    def __init__(self, native, error):
        self.native, self.error = native, error

    def find(self, *args, **kwargs):
        return FaultCursor(self.native.find(*args, **kwargs), self.error)


class FaultDatabase(DecisionDatabase):
    def __init__(self, *args, fault, **kwargs):
        super().__init__(*args, **kwargs)
        self.fault = fault

    def __getitem__(self, name):
        native = super().__getitem__(name)
        return FaultCollection(native, self.fault) if name == marketing.META_CAMPAIGNS else native


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["unrelated_value", "same_text_value", "permission", "query_timeout"])
async def test_unrelated_source_exceptions_are_never_reclassified_as_catalogue_capacity(db, kind):
    await seed(db, "meta", count=1)
    error = {"unrelated_value": ValueError("unrelated_backend_shape"),
             "same_text_value": ValueError("ads_decision_source_scope_too_large"),
             "permission": HTTPException(403, {"code": "fixture_backend_permission"}),
             "query_timeout": ExecutionTimeout("fixture_backend_timeout", code=50)}[kind]
    before = await documents(db)
    async with snapshot(db) as native:
        scoped = FaultDatabase(db, OWNER, session=native.session, fault=error)
        with pytest.raises(type(error)) as caught:
            await marketing.budget_monitor(scoped, OWNER, period_for({}, NOW), scopes=SCOPES)
    assert caught.value is error
    assert await documents(db) == before


@pytest.mark.asyncio
async def test_snapchat_20001_native_rows_refuse_shared_capacity_and_close_cursor(db, audit):
    # This is a real 20,001-row sentinel, not a claim that 20,000 catalogue
    # records fit: account/settings/hourly reads share the same native budget.
    name = await seed(db, "snapchat", count=20001)
    before = await documents(db, limit=20020)
    assert len(before[name]) == 20008  # owned sentinel plus seven excluded scope controls
    audit.clear()
    async with snapshot(db) as scoped:
        with pytest.raises(HTTPException) as caught:
            await marketing.budget_monitor(scoped, OWNER, period_for({}, NOW), scopes=SCOPES)
        assert scoped.rows > 20000 and scoped.bytes < 16 * 1024 * 1024
    assert caught.value.status_code == 503
    assert caught.value.detail == {"code": "finance_mcp_decision_source_capacity"}
    calls, returned_rows = audit.capture(db.name, name)
    assert len(calls) == 1 and calls[0]["limit"] == 20001
    assert calls[0]["projection"] == marketing.COLLECTION_PROJECTIONS[name]
    assert calls[0]["filter"] == {"user_id": OWNER, "ad_account_id": AID, "active": True,
        "entity_type": {"$in": ["campaign", "ad_squad"]}}
    assert 0 < returned_rows <= 20001
    assert audit.closed(db.name, name) == 1
    assert sources.MAX_ROWS == 20000 and sources.MAX_BYTES == 16 * 1024 * 1024
    assert sources.MAX_SECONDS == 15
    assert await documents(db, limit=20020) == before
