"""Durable reservations with an explicit Mongo server-clock test model.

Mongomock does not implement $$NOW/date arithmetic/$type. These three operators
are modelled in this test only; production always sends the real Mongo query.
The separate optional Mongo test verifies those queries on the actual engine.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from mongomock.aggregate import _Parser
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.config_store import SETTINGS
from competitor_observatory.remote_control import (
    CLAIM_NAMES, CONTROL, SLOT_NAMES, RemoteControl, control_id,
)
from competitor_observatory.service import RUNS, SOURCES, ObservatoryError
from test_competitor_observatory_remote_policy import descriptor


@dataclass
class Clock:
    now: datetime = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    original_init, original_parse = _Parser.__init__, _Parser.parse
    original_arithmetic = _Parser._handle_arithmetic_operator

    def initialize(self, doc_dict, user_vars=None, ignore_missing_keys=False):
        original_init(self, doc_dict, {**(user_vars or {}), "NOW": clock.now.replace(tzinfo=None)}, ignore_missing_keys)

    def parse(self, expression):
        if isinstance(expression, dict) and set(expression) == {"$type"}:
            try:
                value = self.parse(expression["$type"])
            except KeyError:
                return "missing"
            return "date" if isinstance(value, datetime) else type(value).__name__
        value = original_parse(self, expression)
        return value.astimezone(timezone.utc).replace(tzinfo=None) if isinstance(value, datetime) and value.tzinfo else value

    def arithmetic(self, operator, values):
        if operator == "$add":
            parsed = list(self.parse_many(values))
            dates = [value for value in parsed if isinstance(value, datetime)]
            if dates:
                assert len(dates) == 1
                return dates[0] + timedelta(milliseconds=sum(value for value in parsed if not isinstance(value, datetime)))
        return original_arithmetic(self, operator, values)

    monkeypatch.setattr(_Parser, "__init__", initialize)
    monkeypatch.setattr(_Parser, "parse", parse)
    monkeypatch.setattr(_Parser, "_handle_arithmetic_operator", arithmetic)
    return clock


async def configured(clock):
    db = AsyncMongoMockClient().authority_test
    control = RemoteControl(db)
    policy = await control.approve("owner-a", descriptor(), expected_epoch=0)
    return db, control, policy


def candidate(clock, *, kind="collection", **changes):
    return {"task_id": uuid4().hex, "nonce": uuid4().hex, "attempt": 1,
            "deadline": clock.now + timedelta(seconds=180), "backend_id": "synthetic-" + uuid4().hex,
            "source_id": "source-a" if kind == "collection" else None,
            "definition_key": "d" * 64 if kind == "collection" else None, **changes}


async def acquire(control, policy, clock, *, kind="collection", key="request-one", **changes):
    return await control.acquire("owner-a", credential_id="credential-a", kind=kind, request_key=key,
        candidate=candidate(clock, kind=kind, **changes), config_epoch=policy["config_epoch"],
        configuration_sha256=policy["configuration_sha256"])


def proof(ticket, **changes):
    return {key: ticket[key] for key in ("nonce", "attempt", "lease_token", "credential_id", "config_epoch",
                                        "configuration_sha256", "definition_key")} | changes


async def lookup(control, policy, *, kind="collection", key="request-one"):
    return await control.lookup_request("owner-a", "credential-a", kind, key,
        policy["config_epoch"], policy["configuration_sha256"])


@pytest.mark.asyncio
async def test_fixed_owner_slots_and_restart_redelivery_before_and_after_binding(clock):
    db, one, policy = await configured(clock)
    ticket = await acquire(one, policy, clock)
    assert ticket["lease_until"] == clock.now + timedelta(seconds=60)
    two = RemoteControl(db)
    prior = await lookup(two, policy)
    assert prior == {"ticket": ticket, "task": None, "receipt": None, "live": True}
    task = {"task_id": ticket["task_id"], "url": "https://catalog.example/list"}
    assert await one.bind_task("owner-a", ticket, task)
    assert await two.bind_task("owner-a", ticket, deepcopy(task))
    assert not await two.bind_task("owner-a", ticket, {"task_id": "different"})
    repeated = await acquire(two, policy, clock)
    assert repeated == ticket
    assert (await two.get_ticket("owner-a", ticket["task_id"], proof(ticket)))["task"] == task
    row = await one.state("owner-a")
    assert set(row["slots"]) == set(SLOT_NAMES) and set(row["claims"]) == set(CLAIM_NAMES)
    assert await db[CONTROL].count_documents({}) == 1


@pytest.mark.asyncio
async def test_same_request_race_has_one_ticket_and_task_race_has_one_slot(clock):
    db, control, policy = await configured(clock)
    results = await asyncio.gather(*(acquire(RemoteControl(db), policy, clock) for _ in range(12)))
    assert len({ticket["lease_token"] for ticket in results}) == 1
    row = await control.state("owner-a")
    assert sum(slot["state"] == "leased" for slot in row["slots"].values()) == 1
    original = results[0]
    assert await acquire(control, policy, clock, key="other", task_id=original["task_id"]) is None
    assert await acquire(control, policy, clock, key="other", backend_id=original["backend_id"]) is None


@pytest.mark.asyncio
async def test_kind_capacity_and_owner_separation(clock):
    db, control, policy = await configured(clock)
    tickets = []
    for kind in ("preview", "collection", "mutation"):
        for index in range(2):
            ticket = await acquire(control, policy, clock, kind=kind, key=f"{kind}-{index}")
            assert ticket["slot"].startswith(kind)
            assert ticket["lease_until"] == clock.now + timedelta(seconds=15 if kind == "mutation" else 60)
            tickets.append(ticket)
        assert await acquire(control, policy, clock, kind=kind, key=kind + "-full") is None
    assert not await control.release("owner-b", tickets[0])
    assert await control.get_ticket("owner-b", tickets[0]["task_id"], proof(tickets[0])) is None
    assert await control.renew("owner-b", tickets[0]) is None
    assert (await control.state("owner-b")) is None


@pytest.mark.asyncio
async def test_renew_uses_server_time_never_shortens_or_revives(clock, monkeypatch):
    _, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    from competitor_observatory import remote_control
    monkeypatch.setattr(remote_control, "_now", lambda: datetime(2099, 1, 1, tzinfo=timezone.utc))
    early = await control.renew("owner-a", ticket)
    assert early["lease_until"] == ticket["lease_until"]
    clock.now += timedelta(seconds=20)
    renewed = await control.renew("owner-a", ticket)
    assert renewed["lease_until"] == clock.now + timedelta(seconds=60)
    assert renewed["deadline"] == ticket["deadline"]
    clock.now += timedelta(seconds=61)
    assert await control.renew("owner-a", renewed) is None
    expired = await control.get_ticket("owner-a", ticket["task_id"], proof(ticket))
    assert expired and not expired["live"] and expired["receipt"] is None


@pytest.mark.asyncio
async def test_deadline_capping_invalid_and_outdated_proof(clock):
    _, control, policy = await configured(clock)
    assert await acquire(control, policy, clock, deadline=clock.now) is None
    ticket = await acquire(control, policy, clock, deadline=clock.now + timedelta(seconds=5))
    assert ticket["lease_until"] == ticket["deadline"]
    for changes in ({"attempt": 2}, {"attempt": True}, {"lease_token": "wrong"}, {"credential_id": "other"},
                    {"config_epoch": 2}, {"definition_key": "wrong"}):
        assert await control.get_ticket("owner-a", ticket["task_id"], proof(ticket, **changes)) is None
    clock.now += timedelta(seconds=5)
    assert await control.renew("owner-a", ticket) is None


@pytest.mark.asyncio
async def test_retained_completed_receipt_cannot_allocate_another_task(clock):
    _, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    task = {"task_id": ticket["task_id"]}
    assert await control.bind_task("owner-a", ticket, task)
    receipt = {"result_sha256": "e" * 64, "status": "accepted"}
    assert await control.release("owner-a", ticket, receipt)
    assert await control.release("owner-a", ticket, receipt)
    assert not await control.release("owner-a", ticket, {"result_sha256": "f" * 64})
    old = await lookup(control, policy)
    assert old["receipt"] == receipt and old["task"] == task and not old["live"]
    assert (await acquire(control, policy, clock))["task_id"] == ticket["task_id"]
    clock.now += timedelta(seconds=121)
    assert await lookup(control, policy) is None


@pytest.mark.asyncio
async def test_fixed_retry_capacity_expires_without_an_unbounded_ledger(clock):
    db, control, policy = await configured(clock)
    for index in range(16):
        ticket = await acquire(control, policy, clock, key=f"key-{index}")
        assert ticket is not None
        assert await control.release("owner-a", ticket, {"result_sha256": "e" * 64})
    assert await acquire(control, policy, clock, key="full") is None
    row = await control.state("owner-a")
    assert len(row["claims"]) == 16
    clock.now += timedelta(seconds=121)
    assert await acquire(control, policy, clock, key="after-retention") is not None
    assert await db[CONTROL].count_documents({}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("execution", ["run", "source", "preview_slot", "preview_permit"])
async def test_live_execution_blocks_release_and_expired_authority_cleanup(clock, execution):
    db, control, policy = await configured(clock)
    kind = "collection" if execution in {"run", "source"} else "preview"
    ticket = await acquire(control, policy, clock, kind=kind)
    until = clock.now + timedelta(seconds=100)
    if execution == "run":
        await db[RUNS].insert_one({"_id": ticket["backend_id"], "user_id": "owner-a", "status": "finishing",
            "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"], "remote_lease_until": until})
    elif execution == "source":
        await db[SOURCES].insert_one({"id": ticket["source_id"], "user_id": "owner-a", "lock": {
            "run_id": ticket["backend_id"], "token": ticket["lease_token"], "remote_attempt": ticket["attempt"],
            "remote_lease_until": until}})
    else:
        collection = "competitor_observatory_preview_slots" if execution == "preview_slot" else "competitor_observatory_preview_workers"
        await db[collection].insert_one({"_id": ticket["backend_id"] if execution == "preview_slot" else "permit0",
            "slot_id": ticket["backend_id"], "user_id": "owner-a", "state": "running", "remote_task_id": ticket["task_id"],
            "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"], "lease_until": until})
    assert not await control.release("owner-a", ticket)
    clock.now += timedelta(seconds=61)
    with pytest.raises(ObservatoryError) as busy:
        await control.approve("owner-a", descriptor(), expected_epoch=1)
    assert busy.value.code == "observatory_worker_policy_busy_or_changed"
    assert (await control.state("owner-a"))["slots"][ticket["slot"]]["state"] == "leased"
    clock.now += timedelta(seconds=40)
    approved = await control.approve("owner-a", descriptor(), expected_epoch=1)
    assert approved["config_epoch"] == 2


@pytest.mark.asyncio
async def test_ready_preview_response_retention_is_preserved_on_authority_release(clock):
    db, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock, kind="preview")
    collection = db["competitor_observatory_preview_workers"]
    record = {"_id": "permit0", "slot_id": ticket["backend_id"], "user_id": "owner-a", "state": "ready",
        "remote_task_id": ticket["task_id"], "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"],
        "lease_until": clock.now + timedelta(seconds=100), "response_json": "synthetic-response"}
    await collection.insert_one(record)
    assert await control.release("owner-a", ticket, {"result_sha256": "e" * 64})
    assert (await collection.find_one({"_id": "permit0"}))["response_json"] == "synthetic-response"


@pytest.mark.asyncio
async def test_policy_cutover_blocks_reservations_and_stale_updater_cannot_downgrade(clock, monkeypatch):
    db, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    with pytest.raises(ObservatoryError):
        await control.approve("owner-a", descriptor(), expected_epoch=1)
    assert await control.release("owner-a", ticket)
    from competitor_observatory import remote_control
    original = remote_control.publish_projected_configuration
    async def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic interruption")
    monkeypatch.setattr(remote_control, "publish_projected_configuration", unavailable)
    with pytest.raises(RuntimeError):
        await control.approve("owner-a", descriptor(), expected_epoch=1)
    pending = deepcopy((await control.state("owner-a"))["pending_update"])
    clock.now += timedelta(days=1)
    assert await acquire(control, policy, clock, key="during-update") is None
    assert (await control.state("owner-a"))["state"] == "updating"
    monkeypatch.setattr(remote_control, "publish_projected_configuration", original)
    await control.approve("owner-a", descriptor(), expected_epoch=1)
    await control.approve("owner-a", descriptor(), expected_epoch=2)
    await db[SOURCES].insert_one({"user_id": "owner-a", "id": "new-source", "remote_config_epoch": 3})
    before = await db[SETTINGS].find_one({"user_id": "owner-a"})
    with pytest.raises(ObservatoryError):
        await control._finish_update("owner-a", pending)
    assert await db[SETTINGS].find_one({"user_id": "owner-a"}) == before
    assert (await db[SOURCES].find_one({"id": "new-source"}))["remote_config_epoch"] == 3


@pytest.mark.asyncio
async def test_native_mutations_immediately_free_retry_capacity_and_stale_generation(clock):
    _, control, policy = await configured(clock)
    first = None
    for index in range(40):
        ticket = await acquire(control, policy, clock, kind="mutation", key=f"source-write-{index}")
        assert ticket is not None
        if first is None:
            first = ticket
        assert await control.release("owner-a", ticket)
        assert await control.release("owner-a", ticket)
    assert await lookup(control, policy, kind="mutation", key="source-write-39") is None
    newer = await acquire(control, policy, clock, kind="mutation", key="newer")
    assert newer["generation"] > first["generation"]
    assert not await control.release("owner-a", first)
    assert await control.renew("owner-a", first) is None


@pytest.mark.asyncio
async def test_other_execution_attempt_does_not_block_or_get_mutated(clock):
    db, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    record = {"_id": ticket["backend_id"], "user_id": "owner-a", "status": "running", "remote_attempt": 2,
              "remote_lease_token": "replacement-token", "remote_lease_until": clock.now + timedelta(seconds=100)}
    await db[RUNS].insert_one(record)
    assert await control.release("owner-a", ticket)
    assert (await db[RUNS].find_one({"_id": ticket["backend_id"]}))["remote_lease_token"] == "replacement-token"


@pytest.mark.asyncio
async def test_missing_owned_execution_expiry_is_not_treated_as_finished(clock):
    db, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    await db[RUNS].insert_one({"_id": ticket["backend_id"], "user_id": "owner-a", "status": "running",
        "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"]})
    clock.now += timedelta(seconds=61)
    assert not await control.release("owner-a", ticket)
    with pytest.raises(ObservatoryError):
        await control.approve("owner-a", descriptor(), expected_epoch=1)


@pytest.mark.asyncio
async def test_bound_task_and_receipt_limits_are_enforced(clock):
    _, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    with pytest.raises(ObservatoryError) as error:
        await control.bind_task("owner-a", ticket, {"padding": "x" * 16384})
    assert error.value.code == "observatory_worker_authority_invalid"
    for receipt in ({"result_sha256": "invalid"}, {"result_sha256": "e" * 64, "padding": "x" * 2048}):
        with pytest.raises(ObservatoryError):
            await control.release("owner-a", ticket, receipt)


@pytest.mark.asyncio
async def test_acquire_and_receipt_commit_before_lost_ack_recover_without_new_reservation(clock):
    db, control, policy = await configured(clock)
    delegate = db[CONTROL]
    class LostAcknowledgement:
        fail_acquire = True
        fail_release = True
        def __getattr__(self, name):
            return getattr(delegate, name)
        async def find_one_and_update(self, query, update, **kwargs):
            result = await delegate.find_one_and_update(query, update, **kwargs)
            if result and isinstance(update, list) and self.fail_acquire:
                self.fail_acquire = False
                raise OSError("synthetic lost reservation acknowledgement")
            return result
        async def update_one(self, query, update, **kwargs):
            result = await delegate.update_one(query, update, **kwargs)
            if result.matched_count and isinstance(update, list) and self.fail_release:
                self.fail_release = False
                raise OSError("synthetic lost receipt acknowledgement")
            return result
    collection = LostAcknowledgement()
    class Database:
        def __getitem__(self, name):
            return collection if name == CONTROL else db[name]
    uncertain = RemoteControl(Database())
    with pytest.raises(OSError):
        await acquire(uncertain, policy, clock)
    recovered = await lookup(RemoteControl(db), policy)
    assert recovered and recovered["live"] and recovered["task"] is None
    ticket = recovered["ticket"]
    assert (await acquire(control, policy, clock))["lease_token"] == ticket["lease_token"]
    receipt = {"result_sha256": "e" * 64}
    with pytest.raises(OSError):
        await uncertain.release("owner-a", ticket, receipt)
    assert (await lookup(control, policy))["receipt"] == receipt
    assert await uncertain.release("owner-a", ticket, receipt)
    row = await control.state("owner-a")
    assert sum(record.get("request_hash") is not None for record in row["claims"].values()) == 1


@pytest.mark.asyncio
async def test_reused_retry_record_and_slot_cannot_be_changed_by_old_proof(clock):
    _, control, policy = await configured(clock)
    old = await acquire(control, policy, clock)
    assert await control.release("owner-a", old, {"result_sha256": "e" * 64})
    clock.now += timedelta(seconds=121)
    current = await acquire(control, policy, clock, key="after-reuse")
    assert current["slot"] == old["slot"] and current["generation"] > old["generation"]
    assert await control.get_ticket("owner-a", old["task_id"], proof(old)) is None
    assert not await control.release("owner-a", old, {"result_sha256": "e" * 64})
    assert not await control.bind_task("owner-a", old, {"task_id": "old"})
    assert await control.renew("owner-a", old) is None
    assert (await control.get_ticket("owner-a", current["task_id"], proof(current)))["live"]


@pytest.mark.asyncio
async def test_release_removes_raw_fields_and_mutation_bucket_payload(clock):
    _, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    assert await control.bind_task("owner-a", ticket, {"id": ticket["task_id"]})
    assert await control.release("owner-a", ticket, {"result_sha256": "e" * 64})
    idle = (await control.state("owner-a"))["slots"][ticket["slot"]]
    assert set(idle) == {"state", "generation", "lease_until"}
    mutation = await acquire(control, policy, clock, kind="mutation", key="native-write")
    name, _ = await control._record("owner-a", mutation)
    assert await control.release("owner-a", mutation)
    assert set((await control.state("owner-a"))["claims"][name]) == {"state", "expires_at"}


@pytest.mark.asyncio
async def test_only_idle_metadata_can_be_ignored_for_backend_and_retry_reuse(clock):
    db, control, policy = await configured(clock)
    candidate_id, backend = "f" * 32, "synthetic-backend"
    await db[CONTROL].update_one({"_id": control_id("owner-a"), "owner_id": "owner-a"}, {"$set": {
        "slots.collection0.kind": "collection", "slots.collection0.backend_id": backend,
        "slots.collection0.task_id": candidate_id, "slots.collection0.claim_record": "retry00",
        "claims.retry00.task": {"id": "expired-task"}, "claims.retry00.receipt": {"result_sha256": "e" * 64},
        "claims.retry00.completed_at": clock.now}})
    ticket = await acquire(control, policy, clock, task_id=candidate_id, backend_id=backend)
    assert ticket is not None
    name, record = await control._record("owner-a", ticket)
    assert name == "retry00" and set(record) == {"state", "request_hash", "ticket", "expires_at"}
    # An actually leased backend still blocks another reservation in collection1.
    assert await acquire(control, policy, clock, key="duplicate-live", backend_id=backend) is None
