"""Required hosted acceptance against an explicitly selected disposable Mongo."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from urllib.parse import urlsplit
import uuid

from cryptography.fernet import Fernet
from motor.motor_asyncio import AsyncIOMotorClient
import pytest

from erp_order_source import period_wire as wire
from erp_order_source.metadata import NONCES, RATES
from test_erp_order_period import Provider, make_app, order, request_bytes, send
from test_erp_order_source import CONFIG, OWNER, STORE_ID, TOKEN


URI = os.environ.get("MEZAN_ERP_SOURCE_TEST_MONGO_URI")
pytestmark = pytest.mark.skipif(not URI, reason="dedicated local Mongo acceptance service required")


def run_with_mongo(exercise):
    async def run():
        parsed = urlsplit(URI)
        assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=3000, connectTimeoutMS=3000,
                                   retryWrites=False)
        name = "test_erp_period_" + uuid.uuid4().hex
        db = client[name]
        try:
            await client.admin.command("ping")
            await exercise(db)
        finally:
            await client.drop_database(name)
            client.close()
    asyncio.run(run())


async def seed(db, fernet, now):
    await db.users.insert_one({"_id": "period-owner", "id": OWNER, "role": "owner", "is_active": True})
    await db.salla_integrations.insert_one({
        "_id": "period-integration", "user_id": OWNER, "store_id": STORE_ID,
        "status": "connected", "token_revision": "synthetic-period-revision-1",
        "access_token_encrypted": fernet.encrypt(TOKEN.encode()),
        "expires_at": now + timedelta(days=2), "install_mode": "easy_mode",
    })
    await db.unified_orders.insert_one({"_id": "protected-order", "unchanged": True})
    await db.financial_movements.insert_one({"_id": "protected-financial", "unchanged": True})


async def business_state(db):
    names = ("users", "salla_integrations", "unified_orders", "financial_movements")
    return {name: await db[name].find({}).sort("_id", 1).to_list(length=10) for name in names}


def test_mongo_replay_race_across_instances_admits_one_whole_period_only():
    async def exercise(db):
        now = datetime.now(timezone.utc)
        fernet = Fernet(Fernet.generate_key())
        await seed(db, fernet, now)
        before = await business_state(db)
        provider = Provider([order(n) for n in range(60001, 60032)])
        apps = [make_app(db, provider, fernet, clock=lambda: now) for _ in range(2)]
        request, raw, headers = request_bytes(now=now)
        replies = await asyncio.gather(*(send(apps[n % 2], raw, headers) for n in range(16)))
        assert sorted(r.status_code for r in replies) == [200] + [401] * 15
        accepted = next(r for r in replies if r.status_code == 200)
        result = wire.verify_period_response(accepted.content, expected_request=request,
                                            key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
        assert result["complete"] is True and len(result["records"]) == 31
        assert len(provider.requests) == 3
        assert await business_state(db) == before
        assert await db[NONCES].count_documents({}) == 1
        assert (await db[RATES].find_one({}))["count"] == 1
        assert (await db[NONCES].index_information())["erp_source_nonce_expiry_v1"]["expireAfterSeconds"] == 0
        assert set(await db.list_collection_names()) == {
            "users", "salla_integrations", "unified_orders", "financial_movements", NONCES, RATES}
    run_with_mongo(exercise)


def test_mongo_rate_counter_bounds_whole_scans_across_instances():
    async def exercise(db):
        now = datetime.now(timezone.utc)
        fernet = Fernet(Fernet.generate_key())
        await seed(db, fernet, now)
        before = await business_state(db)
        provider = Provider()
        apps = [make_app(db, provider, fernet, clock=lambda: now) for _ in range(2)]
        async def attempt(number):
            _, raw, headers = request_bytes(nonce=f"{number:064x}", now=now)
            return await send(apps[number % 2], raw, headers)
        replies = await asyncio.gather(*(attempt(n + 1) for n in range(20)))
        assert sorted(r.status_code for r in replies) == [200] * 6 + [429] * 14
        assert len(provider.requests) == 12  # store check + one page per admitted scan
        assert await db[NONCES].count_documents({}) == 20
        assert (await db[RATES].find_one({}))["count"] == 20
        assert await business_state(db) == before
    run_with_mongo(exercise)


def test_mongo_token_rotation_invalidates_complete_period_without_business_mutation():
    async def exercise(db):
        now = datetime.now(timezone.utc)
        fernet = Fernet(Fernet.generate_key())
        await seed(db, fernet, now)
        before = await business_state(db)
        provider = Provider([order(n) for n in range(60001, 60032)])
        async def rotate(page):
            if page == 2:
                await db.salla_integrations.update_one({"_id": "period-integration"},
                    {"$set": {"token_revision": "synthetic-period-revision-2"}})
        provider.after_page = rotate
        app = make_app(db, provider, fernet, clock=lambda: now)
        request, raw, headers = request_bytes(now=now)
        response = await send(app, raw, headers)
        assert response.status_code == 200
        result = wire.verify_period_response(response.content, expected_request=request,
                                            key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
        assert result["complete"] is False and result["reason"] == "source_binding_changed"
        assert len(result["records"]) == 30
        before["salla_integrations"][0]["token_revision"] = "synthetic-period-revision-2"
        assert await business_state(db) == before
    run_with_mongo(exercise)
