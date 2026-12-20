"""Real local-only Mongo admission checks. No production/provider fallback."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from whatsapp_outreach.store import OutreachStore

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


@pytest.fixture
async def real_store():
    uri = os.environ.get("WHATSAPP_OUTREACH_TEST_MONGO_URI", "")
    if not uri:
        pytest.skip("WHATSAPP_OUTREACH_TEST_MONGO_URI required; no production fallback")
    assert uri.startswith("mongodb://127.0.0.1:")
    client = AsyncIOMotorClient(uri, tz_aware=True, serverSelectionTimeoutMS=3000)
    await client.admin.command("ping")
    name = "whatsapp_outreach_test_" + uuid.uuid4().hex
    database = client[name]
    store = OutreachStore(database)
    await store.ensure_indexes()
    await store.create("synthetic-owner", now=NOW)
    try:
        yield store
    finally:
        assert name.startswith("whatsapp_outreach_test_")
        await client.drop_database(name)
        client.close()


@pytest.mark.asyncio
async def test_real_mongo_parallel_cap(real_store):
    results = await asyncio.gather(*[
        real_store.reserve("synthetic-owner", job_id=f"synthetic-{i}", cost_halalas=25, now=NOW)
        for i in range(100)
    ])
    assert sum(results) == 40
    assert (await real_store.status("synthetic-owner", now=NOW))["reserved_sar"] == "10.00"


@pytest.mark.asyncio
async def test_real_mongo_duplicate_claim_is_global_across_day_change(real_store):
    results = await asyncio.gather(*[
        real_store.reserve("synthetic-owner", job_id="one-synthetic-message", cost_halalas=25, now=NOW)
        for _ in range(40)
    ])
    assert sum(results) == 1
    assert not await real_store.reserve("synthetic-owner", job_id="one-synthetic-message", cost_halalas=25, now=NOW + timedelta(days=1))
    assert (await real_store.status("synthetic-owner", now=NOW))["reserved_sar"] == "0.25"


@pytest.mark.asyncio
async def test_real_mongo_edit_keeps_spend_and_denied_job_can_retry_after_raise(real_store):
    assert await real_store.reserve("synthetic-owner", job_id="first", cost_halalas=500, now=NOW)
    await real_store.configure("synthetic-owner", version=0, daily_limit="5.00", now=NOW)
    assert not await real_store.reserve("synthetic-owner", job_id="second", cost_halalas=25, now=NOW)
    await real_store.configure("synthetic-owner", version=1, daily_limit="10.00", now=NOW)
    assert await real_store.reserve("synthetic-owner", job_id="second", cost_halalas=25, now=NOW)
    assert not await real_store.reserve("synthetic-owner", job_id="second", cost_halalas=25, now=NOW)
    assert (await real_store.status("synthetic-owner", now=NOW))["reserved_sar"] == "5.25"
