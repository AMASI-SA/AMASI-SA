"""Standalone characterization of policy cutover timing on isolated Mongo.

The unsafe case deliberately proves the existing defect. Passing it is not a
claim that same-slot cutover is safe or that production history was repaired.
No merchant, worker credential, production connection or browser is used.
Run this file explicitly with PYTHONPATH=backend:backend/tests. It is outside
the regression suite because the unsafe assertion describes an existing bug,
and must not be retained as the expected behavior of a future runtime fix.
"""
import asyncio
from copy import deepcopy
import os
from urllib.parse import urlsplit
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.uri_parser import parse_uri
import pytest
import pytest_asyncio

from competitor_observatory.config_store import load_runtime_configuration
from competitor_observatory.remote_control import RemoteControl
from competitor_observatory.schedule import due_slot
from competitor_observatory.service import ObservatoryService, RUNS, SOURCES
from test_competitor_observatory_remote_policy import descriptor


@pytest_asyncio.fixture
async def isolated_db():
    uri = os.environ.get("COMPETITOR_OBSERVATORY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Explicit isolated loopback Mongo is required")
    assert urlsplit(uri).scheme == "mongodb"
    assert all(host in {"127.0.0.1", "localhost", "::1"}
               for host, _port in parse_uri(uri)["nodelist"])
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000,
                               connectTimeoutMS=5000, socketTimeoutMS=10000)
    name = "obs_policy_cutover_" + uuid4().hex
    connected = False
    try:
        await client.admin.command("ping")
        connected = True
        yield client[name]
    finally:
        if connected:
            await client.drop_database(name)
        client.close()


async def seed(db):
    policy = descriptor()
    policy["web_policy"]["schedule_times"] = ["15:00", "23:00"]
    control = RemoteControl(db)
    first = await control.approve("owner-a", policy, expected_epoch=0)
    source = {"id": "synthetic-source", "user_id": "owner-a", "active": True,
              "url": "https://catalog.example/products?sort=bestSell",
              "scope": "Synthetic list", "store_name": "Synthetic store",
              "profile_id": "synthetic", "sort": "best_selling", "revision": 1,
              "definition_key": "d" * 64,
              "accepted_snapshots": {"historical-run": "historical-snapshot"},
              "remote_config_epoch": first["config_epoch"],
              "remote_configuration_sha256": first["configuration_sha256"]}
    await db[SOURCES].insert_one(deepcopy(source))
    service = ObservatoryService(db, config=await load_runtime_configuration(db, "owner-a"))
    return control, policy, source, service


async def finish_synthetic_run(db, run):
    await db[RUNS].update_one({"_id": run["id"], "user_id": "owner-a"},
                             {"$set": {"status": "succeeded"}})
    return await db[RUNS].find_one({"_id": run["id"]})


@pytest.mark.asyncio
async def test_characterizes_idle_cutover_reenqueues_same_due_slot_across_epochs(isolated_db):
    db = isolated_db
    control, policy, source, service = await seed(db)
    now = "2026-12-30T20:30:00+00:00"
    original = (await service.enqueue_due("owner-a", now=now))["runs"][0]
    original_row = await finish_synthetic_run(db, original)
    changed = {**policy, "worker_config_sha256": "b" * 64}
    second = await control.approve("owner-a", changed, expected_epoch=1)
    restarted = ObservatoryService(db, config=await load_runtime_configuration(db, "owner-a"))
    repeated = (await restarted.enqueue_due("owner-a", now=now))["runs"][0]

    # This assertion documents the defect, not desired idempotency behavior.
    assert repeated["id"] != original["id"]
    assert second["config_epoch"] == 2
    assert repeated["slot"] == original["slot"] == "2026-12-30T20:00:00+00:00"
    assert repeated["definition_key"] == original["definition_key"]
    assert await db[RUNS].count_documents({"user_id": "owner-a", "source_id": source["id"],
                                          "slot": original["slot"]}) == 2
    assert await db[RUNS].find_one({"_id": original["id"]}) == original_row
    stored = await db[SOURCES].find_one({"user_id": "owner-a", "id": source["id"]})
    assert stored["accepted_snapshots"] == source["accepted_snapshots"]
    assert stored["definition_key"] == source["definition_key"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cutover,next_tick", [
    ("2026-12-31T00:01:00+03:00", "2026-12-31T15:00:00+03:00"),
    ("2026-12-31T14:59:59+03:00", "2026-12-31T22:59:59+03:00"),
])
async def test_cutover_with_no_due_slot_preserves_history_and_enqueues_next_slot_once(
        isolated_db, cutover, next_tick):
    db = isolated_db
    control, policy, source, service = await seed(db)
    old = (await service.enqueue_due("owner-a", now="2026-12-30T23:01:00+03:00"))["runs"][0]
    original_row = await finish_synthetic_run(db, old)
    assert due_slot(service.config, cutover) is None
    assert (await service.enqueue_due("owner-a", now=cutover))["runs"] == []

    changed = {**policy, "worker_config_sha256": "b" * 64}
    await control.approve("owner-a", changed, expected_epoch=1)
    config = await load_runtime_configuration(db, "owner-a")
    assert due_slot(config, cutover) is None
    restarted = ObservatoryService(db, config=config)
    assert (await restarted.enqueue_due("owner-a", now=cutover))["runs"] == []
    assert await db[RUNS].count_documents({"user_id": "owner-a"}) == 1

    another_process = ObservatoryService(db, config=config)
    ticks = await asyncio.gather(restarted.enqueue_due("owner-a", now=next_tick),
                                 another_process.enqueue_due("owner-a", now=next_tick))
    first, again = (tick["runs"][0] for tick in ticks)
    assert first["id"] == again["id"] != old["id"]
    assert first["slot"] == "2026-12-31T12:00:00+00:00"
    assert first["definition_key"] == source["definition_key"]
    # The public run DTO deliberately omits private transport authority fields.
    persisted = await db[RUNS].find_one({"_id": first["id"], "user_id": "owner-a"})
    assert persisted["remote_config_epoch"] == 2
    assert await db[RUNS].count_documents({"user_id": "owner-a"}) == 2
    assert await db[RUNS].find_one({"_id": old["id"]}) == original_row
    stored = await db[SOURCES].find_one({"user_id": "owner-a", "id": source["id"]})
    assert stored["accepted_snapshots"] == source["accepted_snapshots"]
    assert stored["definition_key"] == source["definition_key"]
