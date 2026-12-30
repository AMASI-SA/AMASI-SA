"""Actual atomic claims, only against an explicitly provided loopback test DB."""
import asyncio
from datetime import timedelta
import os
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.uri_parser import parse_uri

from competitor_observatory import preview, preview_queue as module
from competitor_observatory.config_store import load_runtime_configuration, publish_runtime_configuration
from competitor_observatory.preview import PreviewWorkerError
from competitor_observatory.preview_queue import PreviewQueue, REPLAYS, SLOTS, WORKERS


@pytest_asyncio.fixture
async def actual_db():
    # Never consult dotenv, operational URLs, database names or production owners.
    uri = os.environ.get("COMPETITOR_OBSERVATORY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Explicit loopback-only Mongo test service is required; CI supplies one")
    assert urlsplit(uri).scheme == "mongodb"
    nodes = parse_uri(uri)["nodelist"]
    assert len(nodes) == 1 and nodes[0][0] in {"localhost", "127.0.0.1", "::1"}
    database = "obs_preview_test_" + uuid4().hex
    assert len(database) <= 63
    client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=5000,
                                connectTimeoutMS=5000, socketTimeoutMS=10000, maxPoolSize=12)
    try:
        yield client[database]
    finally:
        try:
            assert database.startswith("obs_preview_test_")
            await client.drop_database(database)
        finally:
            client.close()


@pytest.mark.asyncio
async def test_actual_mongo_two_owner_races_global_permits_and_expired_worker_fencing(monkeypatch, actual_db):
    db = actual_db
    config = {"version": 1, "user_ids": ["owner-a", "owner-b"], "timezone": "Asia/Riyadh",
              "schedule_times": [], "profiles": [{"id": "synthetic", "host": "catalog.example",
                  "allowed_hosts": ["catalog.example"], "list_paths": ["/products"]}]}
    url = "https://catalog.example/products?sort=bestSell"
    requests, workers = [], []
    gate, two_started = asyncio.Event(), asyncio.Event()
    active = maximum = calls = 0
    monkeypatch.setattr(module, "POLL_SECONDS", .01)
    monkeypatch.setattr(module, "MAX_POLL_SECONDS", .02)
    monkeypatch.setattr(module, "WORKER_POLL_SECONDS", .02)
    monkeypatch.setattr(module, "REQUEST_TIMEOUT_SECONDS", 10)

    async def until(predicate):
        async def poll():
            while not await predicate():
                await asyncio.sleep(.01)
        await asyncio.wait_for(poll(), 5)

    async def child(request_url, policy):
        nonlocal active, maximum, calls
        active += 1
        calls += 1
        maximum = max(maximum, active)
        if active == 2:
            two_started.set()
        try:
            await gate.wait()
            return {"supported": True, "sort_verified": True, "url": request_url, "sample": []}
        finally:
            active -= 1

    monkeypatch.setattr(preview, "preview_in_worker", child)
    try:
        # Schema DDL has its own setup phase. Measure atomic mailbox races after
        # initialization, as the explicitly launched preview worker does.
        await PreviewQueue(db).initialize()
        runtimes = {}
        for owner in config["user_ids"]:
            await publish_runtime_configuration(db, owner, config)
            runtimes[owner] = await load_runtime_configuration(db, owner)
            for i in range(6):
                requests.append(asyncio.create_task(PreviewQueue(db).preview(
                    owner, url + "&ref=" + owner + str(i), runtimes[owner])))

        async def all_claims_settled():
            return (sum(t.done() for t in requests) == 8
                    and await db[SLOTS].count_documents({"state": "queued"}) == 4)

        await until(all_claims_settled)
        assert await db[SLOTS].count_documents({}) == 4
        workers = [asyncio.create_task(PreviewQueue(db).run_pending(config["user_ids"], config)) for _ in range(4)]
        await asyncio.wait_for(two_started.wait(), 5)
        assert await db[WORKERS].count_documents({"state": "running"}) == 2
        assert await db[WORKERS].count_documents({}) == 2
        gate.set()
        await asyncio.gather(*workers)

        async def first_consumers_finished():
            return sum(t.done() for t in requests) >= 10

        await until(first_consumers_finished)
        await PreviewQueue(db).run_pending(config["user_ids"], config)
        results = await asyncio.gather(*requests, return_exceptions=True)
        assert sum(isinstance(r, dict) and r.get("supported") is True for r in results) == 4
        assert sum(isinstance(r, PreviewWorkerError) and r.code == "preview_worker_busy" for r in results) == 8
        assert maximum == 2
        for index, result in enumerate(results):
            if isinstance(result, dict):
                owner = "owner-a" if index < 6 else "owner-b"
                assert "&ref=" + owner + str(index % 6) in result["url"]

        queue = PreviewQueue(db)
        request = asyncio.create_task(queue.preview("owner-a", url, runtimes["owner-a"]))
        requests.append(request)

        async def retry_queued():
            return await db[SLOTS].count_documents({"user_id": "owner-a", "state": "queued"}) == 1

        await until(retry_queued)
        await queue._ensure_permits()
        old_row, old_permit = await queue._claim_pending(["owner-a"])
        past = module._now() - timedelta(seconds=1)
        await db[SLOTS].update_one({"_id": old_row["_id"], "user_id": "owner-a"}, {"$set": {"lease_until": past}})
        await db[WORKERS].update_one({"_id": old_permit["_id"]}, {"$set": {"lease_until": past}})
        await PreviewQueue(db).run_pending(["owner-a"], config)
        assert not await queue._publish(old_row, old_permit, result={"supported": True, "stale": True})
        assert await request == {"supported": True, "sort_verified": True, "url": url, "sample": []}

        before = calls
        replays = [asyncio.create_task(PreviewQueue(db).preview("owner-a", url, runtimes["owner-a"],
                                                               request_key="actual-mongo-one-intent")) for _ in range(12)]
        requests.extend(replays)
        await until(retry_queued)
        await PreviewQueue(db).run_pending(["owner-a"], config)
        expected = {"supported": True, "sort_verified": True, "url": url, "sample": []}
        assert await asyncio.gather(*replays) == [expected] * 12
        assert calls == before + 1
        assert await PreviewQueue(db).preview("owner-a", url, runtimes["owner-a"], request_key="actual-mongo-one-intent") == expected
        assert calls == before + 1 and await db[REPLAYS].count_documents({"user_id": "owner-a"}) == 1
        with pytest.raises(PreviewWorkerError) as conflict:
            await PreviewQueue(db).preview("owner-a", url + "&ref=changed", runtimes["owner-a"],
                                           request_key="actual-mongo-one-intent")
        assert conflict.value.status_code == 409
        assert await db[SLOTS].count_documents({"state": "idle"}) == 4
        assert await db[WORKERS].count_documents({"state": "idle"}) == 2
    finally:
        for task in [*requests, *workers]:
            if not task.done():
                task.cancel()
        await asyncio.gather(*requests, *workers, return_exceptions=True)


@pytest.mark.asyncio
async def test_actual_mongo_ttl_removes_temporary_responses_without_worker_or_consumer(actual_db):
    db = actual_db
    queue = PreviewQueue(db)
    await queue.initialize()
    await queue._ensure_permits()
    await queue._ensure_slots("ttl-owner")
    past = module._now() - timedelta(minutes=2)
    await db[WORKERS].update_one({"_id": "preview-worker:0"}, {"$set": {
        "state": "ready", "user_id": "ttl-owner", "response_json": '{"supported":true}', "expires_at": past}})
    await db[SLOTS].update_one({"_id": module._slot_id("ttl-owner", 0), "user_id": "ttl-owner"},
                              {"$set": {"state": "ready", "expires_at": past}})
    await db[REPLAYS].insert_one({"_id": module._replay_ids("ttl-owner")[0], "user_id": "ttl-owner",
        "request_key_hash": "expired-synthetic-key", "response_json": '{"supported":true}', "expires_at": past})
    for name in (SLOTS, WORKERS, REPLAYS):
        indexes = await db[name].index_information()
        assert any(v.get("expireAfterSeconds") == 0 and v.get("key") == [("expires_at", 1)] for v in indexes.values())

    async def server_ttl_only():
        while any([await db[WORKERS].count_documents({"_id": "preview-worker:0"}),
                   await db[SLOTS].count_documents({"_id": module._slot_id("ttl-owner", 0), "user_id": "ttl-owner"}),
                   await db[REPLAYS].count_documents({"user_id": "ttl-owner"})]):
            await asyncio.sleep(.25)

    # Mongo's own TTL monitor normally runs once a minute. No application worker,
    # consumer, explicit deletion, or server-parameter change performs cleanup.
    await asyncio.wait_for(server_ttl_only(), 90)
