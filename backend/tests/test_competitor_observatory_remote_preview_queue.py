"""Synthetic remote preview execution and epoch fencing; no browser or network."""
import asyncio
from copy import deepcopy
from datetime import timedelta
import socket
from uuid import uuid4

import pytest
import mongomock
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory import preview_queue as module
from competitor_observatory.config_store import load_runtime_configuration
from competitor_observatory.preview import PreviewWorkerError
from competitor_observatory.preview_queue import PreviewQueue, REPLAYS, SLOTS, WORKERS, _request_key_hash, _slot_id
from competitor_observatory.remote_control import RemoteControl
from test_competitor_observatory_remote_authority import clock
from test_competitor_observatory_remote_policy import descriptor
from test_competitor_observatory_preview_queue import RESPONSE, URL, private_config


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("remote preview unit tests cannot open a network connection")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture
def remote_clock(clock, monkeypatch):
    monkeypatch.setattr(module, "_now", lambda: clock.now)
    monkeypatch.setattr(mongomock, "utcnow", lambda: clock.now.replace(tzinfo=None))
    return clock


async def setup(remote_clock, *, request_key=None):
    db = AsyncMongoMockClient().remote_preview_test
    control = RemoteControl(db)
    policy = await control.approve("owner-a", descriptor(), expected_epoch=0)
    config = await load_runtime_configuration(db, "owner-a")
    queue = PreviewQueue(db)
    await queue.initialize()
    await queue._ensure_slots("owner-a")
    if request_key:
        replay = await queue._reserve_replay("owner-a", _request_key_hash(request_key), URL,
                                             config["_runtime_config_sha256"], config["_remote_config_epoch"])
        row = await queue._shared_slot("owner-a", replay)
    else:
        key = _slot_id("owner-a", 0)
        await db[SLOTS].update_one({"_id": key, "user_id": "owner-a"}, {"$set": {
            "state": "queued", "request_nonce": uuid4().hex, "url": URL,
            "config_sha256": policy["configuration_sha256"], "remote_config_epoch": 1, "remote_attempt": 0,
            "created_at": remote_clock.now, "deadline": remote_clock.now + timedelta(seconds=180),
            "expires_at": remote_clock.now + timedelta(seconds=240)}})
        row = await queue.peek_remote("owner-a", config)
    ticket = await control.acquire("owner-a", credential_id="credential-a", kind="preview", request_key="worker-claim",
        config_epoch=1, configuration_sha256=policy["configuration_sha256"], candidate={
            "task_id": uuid4().hex, "nonce": row["request_nonce"], "attempt": 1,
            "backend_id": row["_id"], "deadline": module._utc(row["deadline"]), "source_id": None, "definition_key": None})
    return db, control, config, queue, row, ticket


@pytest.mark.asyncio
async def test_claim_same_ticket_is_idempotent_and_preserves_original_times(remote_clock):
    db, control, config, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    assert owned["remote_attempt"] == ticket["attempt"] == 1
    assert owned["lease_until"] == remote_clock.now + timedelta(seconds=20)
    assert owned["deadline"] == module._utc(row["deadline"]) == ticket["deadline"]
    remote_clock.now += timedelta(seconds=5)
    recovered_row, recovered_permit = await PreviewQueue(db).claim_remote("owner-a", owned, ticket)
    assert recovered_row == owned and recovered_permit == permit
    assert await db[WORKERS].count_documents({"state": "running"}) == 1
    assert await queue.peek_remote("owner-a", config) is None


@pytest.mark.asyncio
async def test_expired_execution_cannot_be_revived_even_when_authority_still_live(remote_clock):
    _, control, _, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    remote_clock.now += timedelta(seconds=21)
    assert await queue.claim_remote("owner-a", owned, ticket) is None
    assert not await queue.renew_remote(owned, permit, ticket)
    assert not await queue.publish_remote(owned, permit, ticket, result=RESPONSE, result_sha256="e" * 64)
    assert await queue.finish_remote_execution("owner-a", ticket)
    assert await control.release("owner-a", ticket)


@pytest.mark.asyncio
async def test_renew_is_monotonic_clipped_and_stale_attempt_cannot_finish_replacement(remote_clock):
    db, control, config, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    assert await queue.renew_remote(owned, permit, ticket)
    current = await db[SLOTS].find_one({"_id": row["_id"]})
    assert module._utc(current["lease_until"]) == owned["lease_until"]
    remote_clock.now += timedelta(seconds=10)
    assert await queue.renew_remote(owned, permit, ticket)
    current = await db[SLOTS].find_one({"_id": row["_id"]})
    assert module._utc(current["lease_until"]) == remote_clock.now + timedelta(seconds=20)
    assert await queue.finish_remote_execution("owner-a", ticket)
    assert await control.release("owner-a", ticket)
    next_ticket = await control.acquire("owner-a", credential_id="credential-a", kind="preview", request_key="next-claim",
        config_epoch=1, configuration_sha256=ticket["configuration_sha256"], candidate={
            "task_id": uuid4().hex, "nonce": ticket["nonce"], "attempt": 2, "backend_id": ticket["backend_id"],
            "deadline": ticket["deadline"], "source_id": None, "definition_key": None})
    next_row = await queue.peek_remote("owner-a", config)
    new_owned, new_permit = await queue.claim_remote("owner-a", next_row, next_ticket)
    await queue.finish_remote_execution("owner-a", ticket)
    assert not await queue.renew_remote(owned, permit, ticket)
    assert (await db[WORKERS].find_one({"_id": new_permit["_id"]}))["state"] == "running"
    assert (await db[SLOTS].find_one({"_id": new_owned["_id"]}))["remote_attempt"] == 2


@pytest.mark.asyncio
async def test_atomic_result_receipt_survives_slot_consumption_and_authority_release(remote_clock):
    db, control, _, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    receipt = {"result_sha256": "e" * 64, "status": "accepted"}
    result = {**deepcopy(RESPONSE), "evidence": {"dom_retention_limit": 50, "api_order_matches": True}}
    assert await queue.publish_remote(owned, permit, ticket, result=result, result_sha256="e" * 64, receipt=receipt)
    await queue._release_request("owner-a", owned["_id"], owned["request_nonce"])
    await queue.finish_remote_execution("owner-a", ticket)
    assert await control.release("owner-a", ticket, receipt)
    assert await queue.read_committed_remote("owner-a", ticket) == {"receipt": receipt, "result_sha256": "e" * 64}
    assert await queue.read_committed_remote("owner-b", ticket) is None
    stored = await db[WORKERS].find_one({"_id": permit["_id"]})
    assert stored["state"] == "ready" and "dom_retention_limit" not in stored["response_json"]
    remote_clock.now += timedelta(seconds=61)
    assert await queue.read_committed_remote("owner-a", ticket) is None


@pytest.mark.asyncio
async def test_completed_remote_permit_is_not_overwritten_by_failure_cleanup(remote_clock):
    db, _, _, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    assert await queue.publish_remote(owned, permit, ticket, code="preview_worker_timeout", result_sha256="e" * 64)
    await queue._release_permit(permit["_id"], "owner-a", owned["request_nonce"], permit["lease_token"], running_only=True)
    await queue._release_permit(permit["_id"], "owner-a", owned["request_nonce"], permit["lease_token"])
    stored = await db[WORKERS].find_one({"_id": permit["_id"]})
    assert stored["state"] == "failed" and stored["error_code"] == "preview_worker_timeout"


@pytest.mark.asyncio
async def test_epoch_aba_cannot_return_cached_a_or_claim_old_pending_a(remote_clock):
    db, control, config, queue, row, ticket = await setup(remote_clock, request_key="web-key")
    await queue.finish_remote_execution("owner-a", ticket)
    assert await control.release("owner-a", ticket)
    changed = deepcopy(descriptor())
    changed["web_policy"]["profiles"][0]["store_name"] = "Changed synthetic policy"
    await control.approve("owner-a", changed, expected_epoch=1)
    await control.approve("owner-a", descriptor(), expected_epoch=2)
    current = await load_runtime_configuration(db, "owner-a")
    assert current["_runtime_config_sha256"] == config["_runtime_config_sha256"]
    assert current["_remote_config_epoch"] == 3
    assert await queue.peek_remote("owner-a", current) is None
    assert not await queue._epoch_matches("owner-a", config["_runtime_config_sha256"], 1)
    with pytest.raises(PreviewWorkerError) as error:
        await queue._reserve_replay("owner-a", _request_key_hash("web-key"), URL, current["_runtime_config_sha256"], 3)
    assert error.value.code == "preview_configuration_changed"


@pytest.mark.asyncio
async def test_legacy_runner_refuses_remote_owner_before_launching_browser(remote_clock, monkeypatch):
    _, _, _, queue, _, _ = await setup(remote_clock)
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("legacy worker cannot serve a remotely controlled owner")
    monkeypatch.setattr("competitor_observatory.preview.preview_in_worker", forbidden)
    with pytest.raises(PreviewWorkerError) as error:
        await queue.run_pending(["owner-a"], private_config("owner-a"))
    assert error.value.code == "preview_account_not_allowed" and not calls


@pytest.mark.asyncio
async def test_primary_result_ack_loss_retains_hash_and_exact_response(remote_clock):
    db, _, _, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    delegate = db[WORKERS]
    class LostAck:
        def __getattr__(self, name):
            return getattr(delegate, name)
        async def update_one(self, *args, **kwargs):
            result = await delegate.update_one(*args, **kwargs)
            if result.matched_count:
                raise OSError("synthetic lost committed result acknowledgement")
            return result
    class Database:
        def __getitem__(self, name):
            return LostAck() if name == WORKERS else db[name]
    uncertain = PreviewQueue(Database())
    with pytest.raises(OSError):
        await uncertain.publish_remote(owned, permit, ticket, result=RESPONSE, result_sha256="e" * 64)
    committed = await queue.read_committed_remote("owner-a", ticket)
    assert committed["result_sha256"] == "e" * 64
    await queue.finish_remote_execution("owner-a", ticket)
    assert (await db[SLOTS].find_one({"_id": owned["_id"]}))["state"] == "ready"


@pytest.mark.asyncio
async def test_publication_passes_session_to_every_storage_read_and_write(remote_clock):
    db, _, _, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    calls, session = [], object()
    class Collection:
        def __init__(self, name):
            self.name = name
        async def find_one(self, *args, **kwargs):
            assert kwargs.pop("session", None) is session
            calls.append((self.name, "read"))
            return await db[self.name].find_one(*args, **kwargs)
        async def update_one(self, *args, **kwargs):
            assert kwargs.pop("session", None) is session
            calls.append((self.name, "write"))
            return await db[self.name].update_one(*args, **kwargs)
    class Database:
        def __getitem__(self, name):
            return Collection(name)
    transactional = PreviewQueue(Database())
    assert await transactional.publish_remote(owned, permit, ticket, result=RESPONSE, result_sha256="e" * 64, session=session)
    assert (WORKERS, "write") in calls and (SLOTS, "write") in calls
    assert {name for name, operation in calls if operation == "read"} >= {
        "competitor_observatory_service_control", "competitor_observatory_settings", SLOTS}


@pytest.mark.asyncio
async def test_slot_claim_commit_before_lost_ack_redelivers_same_execution(remote_clock):
    db, _, _, queue, row, ticket = await setup(remote_clock)
    delegate = db[SLOTS]
    class LostAck:
        def __getattr__(self, name):
            return getattr(delegate, name)
        async def find_one_and_update(self, *args, **kwargs):
            result = await delegate.find_one_and_update(*args, **kwargs)
            if result and result.get("state") == "running":
                raise OSError("synthetic lost execution claim acknowledgement")
            return result
    class Database:
        def __getitem__(self, name):
            return LostAck() if name == SLOTS else db[name]
    with pytest.raises(OSError):
        await PreviewQueue(Database()).claim_remote("owner-a", row, ticket)
    recovered, permit = await queue.claim_remote("owner-a", row, ticket)
    assert recovered["remote_attempt"] == ticket["attempt"] == 1
    assert recovered["lease_until"] == remote_clock.now + timedelta(seconds=20)
    assert await db[WORKERS].count_documents({"state": "running"}) == 1


@pytest.mark.asyncio
async def test_same_ticket_claim_race_returns_one_owned_pair(remote_clock):
    db, _, _, queue, row, ticket = await setup(remote_clock)
    results = await asyncio.gather(*(PreviewQueue(db).claim_remote("owner-a", row, ticket) for _ in range(8)))
    assert all(result is not None for result in results)
    assert len({result[1]["lease_token"] for result in results}) == 1
    assert await db[WORKERS].count_documents({"state": "running"}) == 1


@pytest.mark.asyncio
async def test_backpressure_does_not_create_new_claims_while_both_results_are_retained(remote_clock):
    db, control, config, queue, row, ticket = await setup(remote_clock)
    owned, permit = await queue.claim_remote("owner-a", row, ticket)
    assert await queue.publish_remote(owned, permit, ticket, result=RESPONSE, result_sha256="e" * 64)
    await queue._release_request("owner-a", owned["_id"], owned["request_nonce"])
    await queue.finish_remote_execution("owner-a", ticket)
    assert await control.release("owner-a", ticket, {"result_sha256": "e" * 64})
    # Reserve the other fixed permit as another completed, unexpired result.
    other = "preview-worker:" + ("1" if permit["_id"].endswith("0") else "0")
    await db[WORKERS].update_one({"_id": other}, {"$set": {
        "state": "ready", "lease_until": remote_clock.now + timedelta(seconds=60)}})
    await db[SLOTS].update_one({"_id": row["_id"]}, {"$set": {
        "state": "queued", "request_nonce": uuid4().hex, "url": URL, "remote_config_epoch": 1,
        "remote_attempt": 0, "config_sha256": ticket["configuration_sha256"],
        "created_at": remote_clock.now, "deadline": remote_clock.now + timedelta(seconds=180)}})
    assert await queue.peek_remote("owner-a", config) is None
