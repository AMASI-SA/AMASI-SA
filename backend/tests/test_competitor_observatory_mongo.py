"""Fresh real-Mongo concurrency evidence; only an explicit local test server."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from competitor_observatory.service import ObservatoryService, RUNS, SOURCES, SNAPSHOTS


@pytest.mark.asyncio
async def test_real_mongo_round_uniqueness_concurrency_recovery_and_tenant_scope():
    uri = os.environ.get("COMPETITOR_OBSERVATORY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Explicit local test Mongo is required; CI supplies an isolated service")
    assert urlsplit(uri).hostname in {"localhost", "127.0.0.1", "::1", "mongo"}
    database = "competitor_observatory_test_" + uuid4().hex
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    db = client[database]

    class Collector:
        calls = 0

        async def preview_source(self, url, config):
            return {"url": url, "supported": True, "sort_verified": True, "sort": "best_selling",
                    "scope": "Synthetic list", "store_name": "Synthetic store", "profile_id": "test"}

        async def collect_source(self, source, config):
            self.calls += 1
            await asyncio.sleep(.03)
            return {"complete": True, "sort_verified": True, "evidence": {"exhausted": True}, "products": [
                {"product_id": "one", "title": "Synthetic product", "url": "https://catalog.example/p1", "rank": 1,
                 "price": None, "currency": None, "availability": None, "rating": None, "rating_count": None}]}

    collector = Collector()
    one = ObservatoryService(db, collector=collector, config={})
    two = ObservatoryService(db, collector=collector, config={})
    try:
        await asyncio.gather(one.initialize(), two.initialize())
        source = await one.save_source("tenant-a", {"url": "https://catalog.example/list"})
        first, repeated = await asyncio.gather(
            one.queue_run("tenant-a", source["id"], "same-round"),
            two.queue_run("tenant-a", source["id"], "same-round"),
        )
        assert first["id"] == repeated["id"]
        assert await db[RUNS].count_documents({"user_id": "tenant-a"}) == 1
        now = datetime.now(timezone.utc)
        await asyncio.gather(one.process_run("tenant-a", first["id"], now=now),
                             two.process_run("tenant-a", first["id"], now=now))
        assert collector.calls == 1
        assert await db[SNAPSHOTS].count_documents({"user_id": "tenant-a"}) == 1
        report = await one.report("tenant-a")
        assert len(report["products"]) == 1 and report["comparison"]["baseline_only"]
        assert (await two.report("tenant-b"))["products"] == []
        assert (await two.list_runs("tenant-b"))["runs"] == []
        # Model a shutdown after the atomic source publication and before the
        # final run bookkeeping. A new worker must reconcile without recollecting.
        expired = (now - timedelta(seconds=1)).isoformat()
        await db[RUNS].update_one({"_id": first["id"]}, {"$set": {
            "status": "running", "lease_token": "abandoned", "lease_until": expired}})
        result = await two.process_run("tenant-a", first["id"], now=now)
        assert result["status"] == "succeeded"
        assert collector.calls == 1
        assert await db[SNAPSHOTS].count_documents({"user_id": "tenant-a"}) == 1
        assert len((await one.report("tenant-a"))["products"]) == 1
        state = await db[SOURCES].find_one({"user_id": "tenant-a", "id": source["id"]})
        assert len(state["accepted_snapshots"]) == 1
    finally:
        assert database.startswith("competitor_observatory_test_")
        await client.drop_database(database)
        client.close()
