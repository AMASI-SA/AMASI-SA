"""Real server-time authority proof; an explicit loopback test Mongo only."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.uri_parser import parse_uri

from competitor_observatory.remote_control import CLAIM_NAMES, CONTROL, RemoteControl
from competitor_observatory.service import RUNS, ObservatoryError


@pytest.mark.asyncio
async def test_real_mongo_authority_race_server_expiry_execution_barrier_and_receipt():
    uri = os.environ.get("COMPETITOR_OBSERVATORY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Explicit isolated loopback Mongo is required")
    try:
        parsed = urlsplit(uri)
        if parsed.scheme != "mongodb" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError
        if any(host not in {"127.0.0.1", "localhost", "::1"} for host, port in parse_uri(uri)["nodelist"]):
            raise ValueError
    except Exception:
        pytest.fail("Only an explicit loopback test Mongo is allowed", pytrace=False)
    database = "obs_authority_" + uuid4().hex
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, socketTimeoutMS=10000)
    connected = False
    try:
        db = client[database]
        await client.admin.command("ping")
        connected = True
        control = RemoteControl(db)
        descriptor = {"version": 1, "web_policy": {"version": 1, "profiles": [],
            "timezone": "Asia/Riyadh", "schedule_times": []}, "worker_config_sha256": "a" * 64}
        policy = await control.approve("owner-a", descriptor, expected_epoch=0)
        server_now = (await db.command("hello"))["localTime"].replace(tzinfo=timezone.utc)
        args = {"credential_id": "credential-a", "kind": "collection", "request_key": "same-request",
                "config_epoch": 1, "configuration_sha256": policy["configuration_sha256"]}
        def candidate():
            return {"task_id": uuid4().hex, "nonce": uuid4().hex, "attempt": 1,
                "backend_id": "run-a", "source_id": "source-a", "definition_key": "d" * 64,
                "deadline": server_now + timedelta(seconds=180)}
        tickets = await asyncio.gather(*(RemoteControl(db).acquire("owner-a", candidate=candidate(), **args) for _ in range(12)))
        assert all(ticket is not None for ticket in tickets)
        assert len({ticket["lease_token"] for ticket in tickets}) == 1
        ticket = tickets[0]
        server_after = (await db.command("hello"))["localTime"].replace(tzinfo=timezone.utc)
        assert server_now < ticket["lease_until"] <= server_after + timedelta(seconds=60)
        assert await control.bind_task("owner-a", ticket, {"task_id": ticket["task_id"]})
        renewed = await control.renew("owner-a", ticket)
        assert renewed and renewed["lease_until"] >= ticket["lease_until"]
        row = await control.state("owner-a")
        name = row["slots"][ticket["slot"]]["claim_record"]
        query = {"_id": row["_id"], "owner_id": "owner-a"}
        await db[RUNS].insert_one({"_id": "run-a", "user_id": "owner-a", "status": "finishing",
            "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"],
            "remote_lease_until": server_now + timedelta(seconds=100)})
        await db[CONTROL].update_one(query, [{"$set": {
            f"slots.{ticket['slot']}.lease_until": {"$add": ["$$NOW", -1000]},
            f"claims.{name}.ticket.lease_until": {"$add": ["$$NOW", -1000]}}}])
        assert await control.renew("owner-a", ticket) is None
        proof = {key: ticket[key] for key in ("nonce", "attempt", "lease_token", "credential_id",
                                              "config_epoch", "configuration_sha256", "definition_key")}
        expired = await control.get_ticket("owner-a", ticket["task_id"], proof)
        assert expired and not expired["live"]
        assert not await control.release("owner-a", ticket)
        with pytest.raises(ObservatoryError):
            await control.approve("owner-a", descriptor, expected_epoch=1)
        await db[RUNS].update_one({"_id": "run-a", "user_id": "owner-a",
            "remote_lease_token": ticket["lease_token"]}, {"$unset": {"remote_lease_token": ""}})
        receipt = {"result_sha256": "e" * 64, "status": "accepted"}
        assert await control.release("owner-a", ticket, receipt)
        recovered = await RemoteControl(db).get_ticket("owner-a", ticket["task_id"], proof)
        assert recovered and recovered["receipt"] == receipt and not recovered["live"]
        assert (await RemoteControl(db).acquire("owner-a", candidate=candidate(), **args))["task_id"] == ticket["task_id"]
        assert (await control.approve("owner-a", descriptor, expected_epoch=1))["config_epoch"] == 2
        assert set((await control.state("owner-a"))["claims"]) == set(CLAIM_NAMES)
    finally:
        try:
            if connected:
                await client.drop_database(database)
        finally:
            client.close()
