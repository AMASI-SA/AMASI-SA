"""Remote preview CAS and transaction proof against explicit loopback Mongo."""
from datetime import timedelta, timezone
import os
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.uri_parser import parse_uri

from competitor_observatory.config_store import load_runtime_configuration
from competitor_observatory.preview_queue import PreviewQueue, SLOTS, WORKERS, _slot_id
from competitor_observatory.remote_control import CONTROL, RemoteControl, control_id
from test_competitor_observatory_remote_policy import descriptor
from test_competitor_observatory_preview_queue import RESPONSE, URL


@pytest.mark.asyncio
async def test_real_remote_preview_transaction_abort_commit_and_consumed_slot_receipt():
    uri = os.environ.get("COMPETITOR_OBSERVATORY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Explicit isolated loopback replica set is required")
    try:
        parsed = urlsplit(uri)
        if parsed.scheme != "mongodb" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError
        if any(host not in {"localhost", "127.0.0.1", "::1"} for host, port in parse_uri(uri)["nodelist"]):
            raise ValueError
    except Exception:
        pytest.fail("Only an explicit loopback test Mongo is allowed", pytrace=False)
    database = "obs_remote_pq_" + uuid4().hex
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, socketTimeoutMS=10000)
    connected = False
    try:
        db = client[database]
        hello = await db.command("hello")
        connected = True
        if not hello.get("setName"):
            pytest.fail("The explicit test Mongo must be a replica set; no transaction fallback", pytrace=False)
        control, queue = RemoteControl(db), PreviewQueue(db)
        policy = await control.approve("owner-a", descriptor(), expected_epoch=0)
        config = await load_runtime_configuration(db, "owner-a")
        await queue.initialize()
        await queue._ensure_slots("owner-a")
        server_now = (await db.command("hello"))["localTime"].replace(tzinfo=timezone.utc)
        key, nonce = _slot_id("owner-a", 0), uuid4().hex
        await db[SLOTS].update_one({"_id": key, "user_id": "owner-a"}, {"$set": {
            "state": "queued", "request_nonce": nonce, "url": URL,
            "config_sha256": policy["configuration_sha256"], "remote_config_epoch": 1, "remote_attempt": 0,
            "created_at": server_now, "deadline": server_now + timedelta(seconds=180),
            "expires_at": server_now + timedelta(seconds=240)}})
        row = await queue.peek_remote("owner-a", config)
        assert row is not None
        ticket = await control.acquire("owner-a", credential_id="credential-a", kind="preview", request_key="claim-one",
            config_epoch=1, configuration_sha256=policy["configuration_sha256"], candidate={
                "task_id": uuid4().hex, "nonce": nonce, "attempt": 1, "backend_id": key,
                "deadline": row["deadline"], "source_id": None, "definition_key": None})
        owned, permit = await queue.claim_remote("owner-a", row, ticket)
        assert await queue.renew_remote(owned, permit, ticket)
        recovered, recovered_permit = await PreviewQueue(db).claim_remote("owner-a", row, ticket)
        assert recovered["remote_attempt"] == owned["remote_attempt"]
        assert recovered_permit["lease_token"] == permit["lease_token"]
        assert recovered["deadline"] == owned["deadline"]
        owned, permit = recovered, recovered_permit
        assert await db[WORKERS].count_documents({"state": "running"}) == 1
        receipt = {"result_sha256": "e" * 64, "status": "accepted"}
        ticket = await control.renew("owner-a", ticket)
        assert ticket is not None
        assert await queue.renew_remote(owned, permit, ticket), "Execution lease expired during test setup; it is not revived"
        publication_steps = []
        class ObservedCollection:
            def __init__(self, name):
                self.name = name
            def __getattr__(self, name):
                return getattr(db[self.name], name)
            async def find_one(self, *args, **kwargs):
                started = perf_counter()
                found = await db[self.name].find_one(*args, **kwargs)
                publication_steps.append({"collection": self.name, "operation": "read",
                    "matched": bool(found), "elapsed_ms": round((perf_counter() - started) * 1000)})
                return found
            async def update_one(self, *args, **kwargs):
                started = perf_counter()
                updated = await db[self.name].update_one(*args, **kwargs)
                publication_steps.append({"collection": self.name, "operation": "write",
                    "matched": bool(updated.matched_count), "elapsed_ms": round((perf_counter() - started) * 1000)})
                return updated
        class ObservedDatabase:
            def __getitem__(self, name):
                return ObservedCollection(name)
        observed = PreviewQueue(ObservedDatabase())
        async with await client.start_session() as session:
            session.start_transaction()
            assert await observed.publish_remote(owned, permit, ticket, result=RESPONSE,
                result_sha256="e" * 64, receipt=receipt, session=session), publication_steps
            await session.abort_transaction()
        assert await queue.read_committed_remote("owner-a", ticket) is None
        ticket = await control.renew("owner-a", ticket)
        assert ticket is not None and await queue.renew_remote(owned, permit, ticket)
        async with await client.start_session() as session:
            async with session.start_transaction():
                # Model Root's explicit Control publication write fence.
                fenced = await db[CONTROL].update_one({"_id": control_id("owner-a"), "owner_id": "owner-a",
                    "state": "ready", "config_epoch": ticket["config_epoch"], **RemoteControl._slot_query(ticket),
                    "$expr": {"$gt": [f"$slots.{ticket['slot']}.lease_until", "$$NOW"]}},
                    {"$inc": {"publication_revision": 1}}, session=session)
                assert fenced.matched_count == 1
                assert await queue.publish_remote(owned, permit, ticket, result=RESPONSE,
                    result_sha256="e" * 64, receipt=receipt, session=session)
        await queue._release_request("owner-a", key, nonce)
        await queue.finish_remote_execution("owner-a", ticket)
        assert await control.release("owner-a", ticket, receipt)
        assert await PreviewQueue(db).read_committed_remote("owner-a", ticket) == {
            "receipt": receipt, "result_sha256": "e" * 64}
        assert await queue.read_committed_remote("owner-b", ticket) is None
        result = await db[WORKERS].find_one({"_id": permit["_id"]})
        assert result["state"] == "ready" and result["remote_result_sha256"] == "e" * 64
    finally:
        try:
            if connected:
                await client.drop_database(database)
        finally:
            client.close()
