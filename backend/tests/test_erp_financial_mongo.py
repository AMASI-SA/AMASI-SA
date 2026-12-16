"""Real isolated Mongo bounded reads and query plans; synthetic loopback only."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
import uuid

from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure
import httpx
import pytest

from erp_order_source import financial_wire as events_wire, financial_order_wire as order_wire
from erp_order_source.financial_order_service import FinancialOrderSourceService, MongoCanonicalOrderReader, canonical_pipeline, ORDER_INDEX
from erp_order_source.financial_reader import (
    MongoFinancialEventReader, DISCOVERY_INDEX_KEYS, DISCOVERY_INDEX_NAME, bounded_pipeline, window_query)
from erp_order_source.financial_projection import SOURCE_NAMESPACE, POLICY
from erp_order_source.financial_routes import make_financial_source_router
from erp_order_source.financial_service import FinancialSourceService
from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES
from operational_manual_receipt_review import decision_seal
from test_erp_financial_projection import decision
from test_erp_financial_order_projection import facts, PRIVATE
from test_erp_financial_wire import CONFIG
from test_erp_order_source import loopback_provider, TOKEN


URI = os.environ.get("MEZAN_ERP_FINANCIAL_TEST_MONGO_URI")
pytestmark = pytest.mark.skipif(not URI, reason="dedicated isolated loopback Mongo CI required")


def run(exercise):
    async def scenario():
        parsed = urlsplit(URI)
        assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        assert parsed.username is None and parsed.password is None
        client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=3000, connectTimeoutMS=3000, retryWrites=False)
        name = "test_erp_financial_2457_" + uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        try:
            await client.admin.command("ping")
            await exercise(client[name], now)
        finally:
            await client.drop_database(name)
            client.close()
    asyncio.run(scenario())


class ReadOnlyCollection:
    def __init__(self, original):
        self.original = original
    def find(self, *args, **kwargs):
        return self.original.find(*args, **kwargs)
    def aggregate(self, *args, **kwargs):
        assert kwargs.get("maxTimeMS") == 1500 and kwargs.get("allowDiskUse") is False
        assert "hint" in kwargs
        return self.original.aggregate(*args, **kwargs)
    async def index_information(self, **kwargs):
        return await self.original.index_information(**kwargs)
    def __getattr__(self, name):
        raise AssertionError("business write or unbounded API attempted")


class ReadOnlyDatabase:
    def __init__(self, db):
        self.db = db
    def __getitem__(self, name):
        assert name in {"users", "salla_integrations", "unified_orders", SOURCE_NAMESPACE}, "aggregate financial state must never be read"
        return ReadOnlyCollection(self.db[name])
    def __getattr__(self, name):
        return self[name]


async def seed(db, now):
    fernet = Fernet(Fernet.generate_key())
    await db.users.insert_one({"_id": "synthetic-user", "id": CONFIG.owner_id, "role": "owner", "is_active": True})
    await db.salla_integrations.insert_one({"_id": "synthetic-integration", "user_id": CONFIG.owner_id,
        "store_id": CONFIG.store_id, "status": "connected", "install_mode": "easy_mode", "token_revision": "synthetic-r1",
        "expires_at": now + timedelta(days=1), "access_token_encrypted": fernet.encrypt(TOKEN.encode())})
    # These are the existing server indexes, created only in this isolated DB.
    await db.users.create_index("id", unique=True)
    await db.salla_integrations.create_index("user_id")
    await db.salla_integrations.create_index("store_id")
    await db.unified_orders.create_index(ORDER_INDEX, unique=True)
    # A financial source has no capability to hydrate even this unrelated root.
    await db.operational_balance_states.insert_one({"_id": "protected-large-state", "private": PRIVATE * 100000})
    return fernet


def row(number, now, *, at=None):
    result = decision(id="review-ci-" + str(number), assignment_id="assignment-ci-" + str(number))
    result["at"] = at or (now - timedelta(hours=1) + timedelta(microseconds=number)).isoformat(timespec="microseconds")
    result["seal"] = decision_seal(result)
    return result


def event_request(now, ids=None, *, window=None, limit=50, cursor=None, nonce=None):
    selection = {"mode": "by_id", "event_ids": ids} if ids is not None else {
        "mode": "window_replay", "window": window, "limit": limit, "cursor": cursor}
    return events_wire.make_request(**CONFIG.expected_scope(), kind="collection", selection=selection,
        request_id=nonce or uuid.uuid4().hex * 2, requested_at=now.isoformat())


def app(db, now, *, index_ready=False, orders=None):
    application, api = FastAPI(), APIRouter(prefix="/api")
    service = FinancialSourceService(ReadOnlyDatabase(db), CONFIG, clock=lambda: now, window_index_ready=index_ready)
    api.include_router(make_financial_source_router(service, MongoSourceMetadata(db), orders))
    application.include_router(api)
    return application


async def send(application, request, protocol, now):
    raw = protocol.canonical(request)
    headers = protocol.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
    headers["Content-Type"] = "application/json"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="https://synthetic.invalid") as client:
        return await client.post(protocol.SOURCE_PATH, content=raw, headers=headers)


async def explain(db, collection, pipeline, hint):
    if type(hint) is list:
        hint = dict(hint)
    value = await db.command({"explain": {"aggregate": collection, "pipeline": pipeline, "cursor": {},
                              "hint": hint, "maxTimeMS": 3000, "allowDiskUse": False}, "verbosity": "executionStats"})
    cursors = [stage["$cursor"] for stage in value.get("stages", []) if "$cursor" in stage]
    cursor = cursors[0] if cursors else value
    stats = cursor["executionStats"]
    plan = repr(cursor["queryPlanner"]["winningPlan"])
    assert "COLLSCAN" not in plan and "'stage': 'SORT'" not in plan
    return stats


def test_real_mongo_id_lookup_is_bounded_and_durable_nonce_race_returns_one_signed_diagnostic_page():
    async def exercise(db, now):
        await seed(db, now)
        good, bad, foreign = row(1, now), row(2, now), row(3, now)
        bad["review_snapshot"]["amount"] = "999.00"
        foreign["user_id"] = "foreign-owner"
        await db[SOURCE_NAMESPACE].insert_many([good, bad, foreign] + [row(100 + i, now) for i in range(1000)])
        protected = await db[SOURCE_NAMESPACE].find({"_id": {"$in": [good["_id"], bad["_id"], foreign["_id"]]}}).sort("_id", 1).to_list(3)
        identities = [bad["_id"], "f" * 64, foreign["_id"], good["_id"]]
        request = event_request(now, identities)
        applications = [app(db, now), app(db, now)]
        responses = await asyncio.gather(*(send(applications[i % 2], request, events_wire, now) for i in range(12)))
        assert sorted(response.status_code for response in responses) == [200] + [401] * 11
        response = next(value for value in responses if value.status_code == 200)
        verified = events_wire.verify_response(response.content, expected_request=request,
            key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
        assert [item["code"] for item in verified["results"]] == [
            "decision_invalid", "event_not_found", "event_not_found", "transfer_identity_unproven"]
        assert PRIVATE not in response.text and TOKEN not in response.text
        query = {"user_id": CONFIG.owner_id, "_id": {"$in": identities}}
        stats = await explain(db, SOURCE_NAMESPACE, bounded_pipeline(query, limit=4), "_id_")
        # Each point interval may also examine its terminating index key.
        # Mongo7 reports three matched/fetched docs and six keys here, not one
        # key per requested ID. Preserve the strict document bound and require
        # O(number of IDs) keys, with neither a collection scan nor sort.
        assert stats["totalDocsExamined"] <= len(identities)
        assert stats["totalKeysExamined"] <= 2 * len(identities)
        assert await db[SOURCE_NAMESPACE].find({"_id": {"$in": [good["_id"], bad["_id"], foreign["_id"]]}}).sort("_id", 1).to_list(3) == protected
        assert await db[NONCES].count_documents({}) == 1
        assert (await db[RATES].find_one({}))["count"] == 1
        assert DISCOVERY_INDEX_NAME not in await db[SOURCE_NAMESPACE].index_information()
        print("ERP_FINANCIAL_ID_QUERY_PLAN_PASS", stats["totalDocsExamined"], stats["totalKeysExamined"])
    run(exercise)


def test_real_mongo_window_requires_ci_only_index_then_keyset_and_replay_recover_late_commit_and_worker_changes():
    async def exercise(db, now):
        await seed(db, now)
        base = (now - timedelta(hours=1)).replace(microsecond=0)
        valid = [row(i + 1, now, at=(base + timedelta(microseconds=i + 1)).isoformat(timespec="microseconds")) for i in range(70)]
        damaged = row(99998, now, at=base.isoformat(timespec="seconds").replace("+00:00", ".00004x+00:00"))
        foreign = [{**row(1000 + i, now), "user_id": "foreign-owner"} for i in range(1500)]
        await db[SOURCE_NAMESPACE].insert_many(valid + foreign + [damaged])
        window = {"from": events_wire.utc_text(now - timedelta(hours=2)), "to": events_wire.utc_text(now)}
        request = event_request(now, window=window, limit=50)
        application = app(db, now, index_ready=True)
        unavailable = await send(application, request, events_wire, now)
        assert unavailable.status_code == 200 and unavailable.json()["coverage"]["reason"] == "index_not_ready"
        assert DISCOVERY_INDEX_NAME not in await db[SOURCE_NAMESPACE].index_information()
        # Explicitly CI-only schema fixture. Production code never creates it.
        await db[SOURCE_NAMESPACE].create_index(DISCOVERY_INDEX_KEYS, name=DISCOVERY_INDEX_NAME)
        stats = await explain(db, SOURCE_NAMESPACE,
            bounded_pipeline(window_query(CONFIG.owner_id, window), limit=51, after={}), DISCOVERY_INDEX_NAME)
        assert stats["totalDocsExamined"] <= 51 and stats["totalKeysExamined"] <= 55
        found, cursor, first = [], None, True
        late = row(99999, now, at=(now - timedelta(hours=1, minutes=1)).isoformat(timespec="microseconds"))
        damaged_seen = False
        for _ in range(4):
            request = event_request(now, window=window, limit=50, cursor=cursor)
            response = await send(application, request, events_wire, now)
            assert response.status_code == 200
            value = events_wire.verify_response(response.content, expected_request=request,
                key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
            found.extend(item["source_record_id"] for item in value["results"])
            damaged_seen = damaged_seen or any(item["source_record_id"] == damaged["_id"] and
                item["code"] == "approval_evidence_missing" for item in value["results"])
            assert value["coverage"]["replay_required"] is True and value["coverage"]["discovery_complete"] is False
            if first:
                await db[SOURCE_NAMESPACE].insert_one(late)
                await db[SOURCE_NAMESPACE].update_many({"user_id": CONFIG.owner_id}, {"$set": {"posting_status": "posted"}})
                first = False
            cursor = value["coverage"]["next_cursor"]
            if cursor is None:
                break
        else:
            raise AssertionError("keyset_did_not_terminate")
        assert len(found) == len(set(found)) == 71 and late["_id"] not in found and damaged_seen
        replay = event_request(now, window=window, limit=50)
        response = await send(application, replay, events_wire, now)
        assert response.status_code == 200 and response.json()["results"][0]["source_record_id"] == late["_id"]
        assert response.json()["coverage"]["reason"] == "more"
        after = {"at": valid[10]["at"], "id": valid[10]["_id"]}
        stats_after = await explain(db, SOURCE_NAMESPACE,
            bounded_pipeline(window_query(CONFIG.owner_id, window, after), limit=4, after=after), DISCOVERY_INDEX_NAME)
        assert stats_after["totalDocsExamined"] <= 4 and stats_after["totalKeysExamined"] <= 16
        print("ERP_FINANCIAL_WINDOW_KEYSET_REPLAY_QUERY_PLAN_PASS", len(found), stats_after["totalDocsExamined"])
    run(exercise)


def test_real_mongo_large_mutable_worker_fact_is_ignored_and_oversized_original_is_one_diagnostic_only():
    async def exercise(db, now):
        await seed(db, now)
        good, large = row(1, now), row(2, now)
        good["fact"] = {"private_unused": PRIVATE * 100000}
        large["note"] = PRIVATE * 3000
        large["seal"] = decision_seal(large)
        await db[SOURCE_NAMESPACE].insert_many([good, large])
        request = event_request(now, [large["_id"], good["_id"]])
        response = await send(app(db, now), request, events_wire, now)
        assert response.status_code == 200
        assert [item["code"] for item in response.json()["results"]] == ["record_too_large", "transfer_identity_unproven"]
        assert PRIVATE not in response.text
    run(exercise)


def test_real_mongo_canonical_query_and_actual_complete_original_read_are_bounded_without_raw_private_fields():
    async def exercise(db, now):
        fernet = await seed(db, now)
        canonical, observation = facts()
        canonical["customer_name"] = PRIVATE * 100000
        canonical["products"][0]["options"] = [PRIVATE * 100000]
        await db.unified_orders.insert_one(canonical)
        # This query uses the already existing unique owner/order-number index.
        source = await MongoCanonicalOrderReader(ReadOnlyDatabase(db)).read(CONFIG.owner_id, "60002")
        assert PRIVATE not in str(source)
        stats = await explain(db, "unified_orders", canonical_pipeline(CONFIG.owner_id, "60002"), ORDER_INDEX)
        assert stats["totalDocsExamined"] <= 1 and stats["totalKeysExamined"] <= 1
        original = deepcopy(observation["original_order"])
        with loopback_provider() as (provider, factory):
            provider.items = original.pop("items")
            for item in provider.items:
                item["order_id"] = 60001
            provider.header = original
            orders = FinancialOrderSourceService(ReadOnlyDatabase(db), CONFIG, clock=lambda: now,
                decrypt=lambda value: fernet.decrypt(value).decode(), reader_factory=factory)
            request = order_wire.make_request(**CONFIG.expected_scope(), order_id="60001", order_number="60002",
                request_id=uuid.uuid4().hex * 2, requested_at=now.isoformat())
            response = await send(app(db, now, orders=orders), request, order_wire, now)
            assert response.status_code == 200, response.text
            value = order_wire.verify_response(response.content, expected_request=request,
                key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
            assert value["result"]["status"] == "ready"
            assert value["result"]["canonical"]["total_amount"] == "326.24"
            assert len(provider.requests) == 6
            assert PRIVATE not in response.text and TOKEN not in response.text
        print("ERP_FINANCIAL_CANONICAL_QUERY_PLAN_AND_COMPLETE_SOURCE_PASS", stats["totalDocsExamined"])
    run(exercise)


def test_real_mongo_duplicate_key_pattern_requires_existing_named_index_without_scope_or_query_plan_regression():
    async def exercise(db, now):
        await seed(db, now)
        # Exactly the two existing documented writer definitions, CI database only:
        # server._global_startup's default-named unique index, and BNPL's uo_num.
        await db.unified_orders.create_index(ORDER_INDEX, name="uo_num")
        row, _ = facts()
        await db.unified_orders.insert_one(row)
        foreign = {**deepcopy(row), "_id": "synthetic-foreign-order", "user_id": "synthetic-foreign-owner"}
        await db.unified_orders.insert_one(foreign)
        for number in ("60002", "99999999999999999999"):
            with pytest.raises(OperationFailure) as ambiguous:
                await db.unified_orders.aggregate(canonical_pipeline(CONFIG.owner_id, number),
                    hint=dict(ORDER_INDEX), maxTimeMS=1500, allowDiskUse=False).to_list(length=2)
            assert ambiguous.value.code == 27
            assert "Hint matched multiple indexes" in str(ambiguous.value)

        hints = []
        class NamedReads(ReadOnlyCollection):
            def aggregate(self, *args, **kwargs):
                hints.append(kwargs["hint"])
                return super().aggregate(*args, **kwargs)
        reader = MongoCanonicalOrderReader(SimpleNamespace(unified_orders=NamedReads(db.unified_orders)))
        selected = await reader.read(CONFIG.owner_id, "60002")
        assert selected["user_id"] == CONFIG.owner_id and selected["total_amount"] == row["total_amount"]
        assert await reader.read(CONFIG.owner_id, "99999999999999999999") is None
        assert hints == ["user_id_1_order_number_1"] * 2
        for number in ("60002", "99999999999999999999"):
            stats = await explain(db, "unified_orders", canonical_pipeline(CONFIG.owner_id, number), hints[0])
            assert stats["totalDocsExamined"] <= 1 and stats["totalKeysExamined"] <= 1
        assert await db.unified_orders.count_documents({}) == 2
        print("ERP_FINANCIAL_CANONICAL_DUPLICATE_KEY_PATTERN_NAMED_INDEX_QUERY_PLAN_PASS", flush=True)
    run(exercise)
