"""Optional catalogue capacity inside the original owner-bound native snapshot."""
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from threading import Lock
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import monitoring
from pymongo.read_concern import ReadConcern
import pytest
import pytest_asyncio

from mezan_mcp import ads_decision_marketing as marketing
from mezan_mcp.ads_decision_read import period_for
from mezan_mcp.ads_decision_sources import DecisionDatabase
from tests.test_google_ads_management import mongo_uri

OWNER = "budget-capacity-owner"
AID = "synthetic-account"
NOW = datetime(2026, 12, 26, 20, 30, tzinfo=timezone.utc)
SCOPES = frozenset({"mezan:finance:read"})


class ReadAudit(monitoring.CommandListener):
    """Record command metadata/counts only, never source documents or tokens."""
    def __init__(self):
        self.lock = Lock()
        self.requests, self.batches = [], []

    def started(self, event):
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

    def capture(self, database, collection):
        with self.lock:
            return ([deepcopy(row) for row in self.requests
                     if row["database"] == database and row["collection"] == collection],
                    sum(row["rows"] for row in self.batches if row["namespace"] == database + "." + collection))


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


async def documents(db):
    return {name: await db[name].find({}).sort("_id", 1).to_list(1100)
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
            rows.append(row)
        await db[marketing.SNAP_HOURS if platform == "snapchat" else marketing.HOURS].insert_many(rows)
    return name


def check_read_audit(audit, db, name, platform, expected_rows):
    calls, returned_rows = audit.capture(db.name, name)
    assert len(calls) == 1 and returned_rows == expected_rows
    assert calls[0]["limit"] == 501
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
    gap = next(row for row in result["budgets"]["gaps"] if row["reason"] == "saved_budget_catalogue_capacity")
    assert gap["platform"] == platform and gap["account_id"] == AID
    assert gap["source_limit"] == 500 and gap["observed_rows"] == 501
    assert result["budgets"]["aggregation"] == control["budgets"]["aggregation"]
    assert all(row["entity_id"] in {"owned-" + str(i) for i in range(501)}
               and row["account_id"] == AID and row["amount_native"] == row["amount_sar"] == 10
               for row in result["budgets"]["items"])
    for key in ("total_spend_sar", "known_subtotal_sar", "remaining_sar", "complete",
                "forecast_end_of_day_sar", "platforms", "alerts", "unknown_is_zero"):
        assert result[key] == control[key]
    assert json.loads(json.dumps(result, allow_nan=False))["budgets"]["complete"] is False
