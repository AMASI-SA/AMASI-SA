"""Real Mongo concurrency at the actual ASGI/loopback provider boundary."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import os
from urllib.parse import urlsplit
import uuid

from cryptography.fernet import Fernet
from motor.motor_asyncio import AsyncIOMotorClient
import pytest

from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES, SourceRateLimited
from test_erp_order_source import (
    CONFIG, OWNER, STORE_ID, TOKEN, loopback_provider, make_app, request_bytes, send,
)


URI = os.environ.get("MEZAN_ERP_SOURCE_TEST_MONGO_URI")
# Mongo's TTL monitor uses its real clock; signed fixture requests and token
# expiry must use that same current instant, not the pure unit suite's date.
NOW = datetime.now(timezone.utc)
pytestmark = pytest.mark.skipif(not URI, reason="dedicated local Mongo acceptance service required")


def run_with_mongo(exercise):
    async def run():
        parsed = urlsplit(URI)
        assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=3000, connectTimeoutMS=3000, retryWrites=False)
        name = "test_erp_source_" + uuid.uuid4().hex
        db = client[name]
        try:
            await client.admin.command("ping")
            await exercise(db)
        finally:
            await client.drop_database(name)
            client.close()
    asyncio.run(run())


async def seed(db, fernet):
    await db.users.insert_one({"_id": "user-2341", "id": OWNER, "role": "owner", "is_active": True})
    await db.salla_integrations.insert_one({
        "_id": "integration-2341", "user_id": OWNER, "store_id": STORE_ID,
        "status": "connected", "token_revision": "synthetic-revision-1",
        "access_token_encrypted": fernet.encrypt(TOKEN.encode()),
        "expires_at": NOW + timedelta(days=2), "install_mode": "easy_mode",
    })
    await db.unified_orders.insert_one({"_id": "protected-order", "amount": "unchanged"})
    await db.financial_movements.insert_one({"_id": "protected-financial", "state": "unchanged"})


async def business_state(db):
    names = ("users", "salla_integrations", "unified_orders", "financial_movements")
    return {name: await db[name].find({}).sort("_id", 1).to_list(length=20) for name in names}


def test_real_mongo_nonce_race_allows_exactly_one_actual_source_observation():
    async def exercise(db):
        fernet = Fernet(Fernet.generate_key())
        await seed(db, fernet)
        before = await business_state(db)
        with loopback_provider() as (provider, factory):
            apps = [make_app(db, factory, fernet, clock=lambda: NOW), make_app(db, factory, fernet, clock=lambda: NOW)]
            _, body, headers = request_bytes(requested_at=NOW)
            responses = await asyncio.gather(*(send(apps[n % 2], body, headers) for n in range(16)))
            assert sorted(response.status_code for response in responses) == [200] + [401] * 15
            assert len(provider.requests) == 6
        assert await business_state(db) == before
        assert await db[NONCES].count_documents({}) == 1
        assert (await db[RATES].find_one({}))["count"] == 1
        nonce_indexes = await db[NONCES].index_information()
        rate_indexes = await db[RATES].index_information()
        assert nonce_indexes["erp_source_nonce_expiry_v1"]["expireAfterSeconds"] == 0
        assert rate_indexes["erp_source_rate_expiry_v1"]["expireAfterSeconds"] == 0
        assert set(await db.list_collection_names()) == {"users", "salla_integrations", "unified_orders", "financial_movements", NONCES, RATES}
    run_with_mongo(exercise)


def test_real_mongo_rate_increment_is_atomic_across_independent_store_instances():
    async def exercise(db):
        stores = [MongoSourceMetadata(db), MongoSourceMetadata(db)]
        async def attempt(number):
            try:
                await stores[number % 2].admit(
                    nonce_id=hashlib.sha256(str(number).encode()).hexdigest(),
                    key_id=CONFIG.key_id, owner_id=OWNER, now=NOW)
                return "accepted"
            except SourceRateLimited:
                return "limited"
        results = await asyncio.gather(*(attempt(n) for n in range(24)))
        assert results.count("accepted") == 6 and results.count("limited") == 18
        assert await db[NONCES].count_documents({}) == 24
        assert await db[RATES].count_documents({}) == 1
        assert (await db[RATES].find_one({}))["count"] == 24
        for name in (NONCES, RATES):
            for row in await db[name].find({}).to_list(length=30):
                assert set(row) <= {"_id", "expires_at", "count"}
                assert OWNER not in repr(row) and TOKEN not in repr(row)
    run_with_mongo(exercise)


def test_real_mongo_token_revision_change_after_complete_provider_read_prevents_seal():
    async def exercise(db):
        fernet = Fernet(Fernet.generate_key())
        await seed(db, fernet)
        before = await business_state(db)
        event_loop = asyncio.get_running_loop()
        with loopback_provider() as (provider, factory):
            def rotate_revision():
                future = asyncio.run_coroutine_threadsafe(
                    _change_revision(db), event_loop)
                future.result(timeout=3)
            provider.on_last_header = rotate_revision
            _, body, headers = request_bytes(requested_at=NOW)
            response = await send(make_app(db, factory, fernet, clock=lambda: NOW), body, headers)
            assert response.status_code == 503 and response.json() == {"detail": "erp_source_unavailable"}
            assert len(provider.requests) == 6 and '"signature"' not in response.text
        after = await business_state(db)
        expected = before
        expected["salla_integrations"][0]["token_revision"] = "synthetic-revision-2"
        assert after == expected
    run_with_mongo(exercise)


async def _change_revision(db):
    await db.salla_integrations.update_one({"_id": "integration-2341"},
                                           {"$set": {"token_revision": "synthetic-revision-2"}})
