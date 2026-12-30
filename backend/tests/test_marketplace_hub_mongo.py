"""Real, disposable loopback Mongo proof. No production URI/environment fallback.

Set MARKETPLACE_HUB_TEST_MONGOD to an existing local binary, or point
MARKETPLACE_HUB_TEST_MONGO_URI at an explicitly isolated loopback test service.
CI sets REQUIRE_REAL_MONGO so an unavailable server cannot silently skip proof.
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS
from marketplace_hub.demo import run_demo, scenario_events
from marketplace_hub.store import ORDERS, STAGING_COLLECTIONS, StagingStore


@pytest.fixture(scope="session")
def marketplace_mongo_uri(tmp_path_factory):
    supplied = os.environ.get("MARKETPLACE_HUB_TEST_MONGO_URI")
    if supplied:
        parsed = urlsplit(supplied)
        assert parsed.scheme == "mongodb" and parsed.hostname == "127.0.0.1" and parsed.port
        assert parsed.username is None and parsed.password is None
        assert parsed.path in {"", "/"}
        yield supplied
        return
    binary = os.environ.get("MARKETPLACE_HUB_TEST_MONGOD")
    if not binary:
        if os.environ.get("MARKETPLACE_HUB_REQUIRE_REAL_MONGO") == "1":
            pytest.fail("Explicit isolated test Mongo required; no production fallback")
        pytest.skip("Real Mongo not configured; synthetic tests are not a Mongo acceptance claim")
    assert Path(binary).is_file()
    path = tmp_path_factory.mktemp("marketplace_hub_owned_mongo")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = subprocess.Popen([binary, "--bind_ip", "127.0.0.1", "--port", str(port),
                                "--dbpath", str(path), "--wiredTigerCacheSizeGB", "0.25",
                                "--logpath", str(path / "mongod.log")],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
    client = MongoClient(f"mongodb://127.0.0.1:{port}/", serverSelectionTimeoutMS=250)
    try:
        deadline = time.monotonic() + 20
        while True:
            assert process.poll() is None, "Owned test Mongo exited"
            try:
                client.admin.command("ping")
                break
            except Exception:
                assert time.monotonic() < deadline, "Owned test Mongo did not become ready"
                time.sleep(.05)
        yield f"mongodb://127.0.0.1:{port}/"
    finally:
        client.close()
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@pytest_asyncio.fixture
async def real_workspace(marketplace_mongo_uri):
    client = AsyncIOMotorClient(marketplace_mongo_uri, serverSelectionTimeoutMS=3000)
    name = "marketplace_hub_synthetic_" + uuid4().hex
    db = client[name]
    store = StagingStore(db)
    await store.initialize()
    try:
        yield marketplace_mongo_uri, name, db, store
    finally:
        assert name.startswith("marketplace_hub_synthetic_")
        await client.drop_database(name)
        client.close()


WORKER = """
import asyncio,json,sys
from motor.motor_asyncio import AsyncIOMotorClient
from marketplace_hub.store import StagingStore
async def main():
    client=AsyncIOMotorClient(sys.argv[1],serverSelectionTimeoutMS=3000)
    try:
        result=await StagingStore(client[sys.argv[2]]).ingest('synthetic-owner',json.loads(sys.argv[3]))
        print(json.dumps({'outcome':result['outcome']}))
    finally:
        client.close()
asyncio.run(main())
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_separate_processes_commit_one_order_receipt_and_line(real_workspace, channel):
    uri, name, db, store = real_workspace
    await store.register_account("synthetic-owner", channel, "synthetic-seller", "حساب اصطناعي")
    event = scenario_events(channel, "synthetic-seller", "baseline")[0]
    # Separate interpreters/connections prove correctness beyond one event loop.
    async def worker():
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHON_DOTENV_DISABLED="1")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", WORKER, uri, name, json.dumps(event),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
        assert process.returncode == 0, stderr.decode(errors="replace")
        return json.loads(stdout)["outcome"]
    outcomes = await asyncio.gather(*(worker() for _ in range(8)))
    assert outcomes.count("inserted") == 1
    assert outcomes.count("duplicate") == 7
    assert await db[ORDERS].count_documents({}) == 1
    row = await db[ORDERS].find_one({})
    assert row["revision"] == 1 and len(row["receipts"]) == 1
    assert len(row["snapshot"]["lines"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_cancellation_race_restart_and_provider_warehouse_isolation(real_workspace, channel):
    uri, name, db, store = real_workspace
    await store.register_account("synthetic-owner", channel, "synthetic-seller", "حساب اصطناعي")
    base, cancelled = scenario_events(channel, "synthetic-seller", "cancelled")
    await store.ingest("synthetic-owner", base)
    active = {**deepcopy(base), "event_id": "synthetic-newer-active", "occurred_at": "2027-01-01T00:00:00Z"}
    # Cancellation must win against an old concurrently delivered snapshot.
    await asyncio.gather(*(StagingStore(db).ingest("synthetic-owner", event)
                           for event in [cancelled, base, cancelled, base] * 4))
    newer = await StagingStore(db).ingest("synthetic-owner", active)
    assert newer["outcome"] == "conflict_terminal_evidence"
    assert newer["order"]["review_required"] is True
    assert newer["order"]["lines"][0]["cancelled_quantity"] == 2
    fresh_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    try:
        restarted = StagingStore(fresh_client[name])
        row = (await restarted.list_orders("synthetic-owner"))["orders"][0]
        assert row["status"] == "cancelled" and row["lines"][0]["cancelled_quantity"] == 2
        assert (await restarted.ingest("synthetic-owner", cancelled))["outcome"] == "duplicate"
        assert (await restarted.list_orders("synthetic-other-owner"))["orders"] == []
    finally:
        fresh_client.close()
    assert set(await db.list_collection_names()) == set(STAGING_COLLECTIONS)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_shared_component_and_partial_return_have_zero_business_writes(real_workspace, channel):
    _, _, db, store = real_workspace
    await store.register_account("synthetic-owner", channel, "synthetic-seller", "حساب اصطناعي")
    protected = ("orders", "reservations", "inventory", "journal_entries", "salla_tokens", "erp_outbox")
    for name in protected:
        await db[name].insert_one({"_id": "synthetic-proof", "version": 1})
    before = {name: await db[name].find({}).to_list(length=10) for name in protected}
    result = await run_demo(store, "synthetic-owner", channel, "synthetic-seller", "shared_component")
    assert result["component_preview"]["requirements"] == [{"component_sku": "SYNTHETIC-SHARED", "required_units": 5}]
    await run_demo(store, "synthetic-owner", channel, "synthetic-seller", "partial_return")
    for name in protected:
        assert await db[name].find({}).to_list(length=10) == before[name]
