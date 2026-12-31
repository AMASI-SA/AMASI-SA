"""Synthetic recovery counterexamples; actual Mongo/TLS tests cover the engine."""
import asyncio
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest

from competitor_observatory.config_store import load_runtime_configuration
from competitor_observatory.remote_jobs import RemoteJobs
from competitor_observatory.service import RUNS, SOURCES, ObservatoryError, ObservatoryService
from competitor_observatory.service_auth import IDENTITIES
from test_competitor_observatory_remote_authority import clock, configured, acquire
from test_competitor_observatory_remote_policy import descriptor


async def prepared(clock, *, status="queued", source_claimed=False):
    db, control, policy = await configured(clock)
    ticket = await acquire(control, policy, clock)
    principal = SimpleNamespace(owner_id="owner-a", credential_id="credential-a", config_epoch=1,
        configuration_sha256=policy["configuration_sha256"], policy_ref=policy["policy_ref"])
    await db[IDENTITIES].insert_one({"owner_id": "owner-a", "credential_id": "credential-a", "active": True,
        "revoked_at": None, "policy_ref": principal.policy_ref, "config_epoch": 1,
        "configuration_sha256": principal.configuration_sha256, "expires_at": clock.now + timedelta(days=1)})
    run = {"_id": ticket["backend_id"], "id": ticket["backend_id"], "user_id": "owner-a",
        "source_id": ticket["source_id"], "definition_key": ticket["definition_key"], "source_revision": 1,
        "status": status, "remote_task_id": ticket["task_id"], "remote_attempt": 1 if status != "queued" else 0,
        "remote_nonce": ticket["nonce"], "remote_lease_token": ticket["lease_token"],
        "remote_lease_until": ticket["lease_until"], "remote_deadline": ticket["deadline"],
        "remote_config_epoch": 1, "remote_configuration_sha256": ticket["configuration_sha256"],
        "remote_source_claimed": source_claimed, "attempts": 0, "trigger": "manual"}
    source = {"_id": ticket["source_id"], "id": ticket["source_id"], "user_id": "owner-a", "revision": 1,
        "url": "https://catalog.example/products?sort=bestSell", "sort": "best_selling", "active": True,
        "definition_key": ticket["definition_key"], "remote_config_epoch": 1,
        "remote_configuration_sha256": ticket["configuration_sha256"]}
    await db[RUNS].insert_one(run)
    await db[SOURCES].insert_one(source)
    config = await load_runtime_configuration(db, "owner-a")
    service = ObservatoryService(db, config=config)
    await service.initialize()
    jobs = RemoteJobs(db)
    async def selected(_principal):
        return service
    jobs._service = selected
    return db, control, ticket, principal, jobs, selected


@pytest.mark.asyncio
async def test_accepted_run_claim_retry_before_authority_release_never_downgrades_it(clock):
    db, control, ticket, principal, jobs, _ = await prepared(clock, status="succeeded")
    receipt = {"status": "accepted", "task_id": ticket["task_id"], "receipt_id": "synthetic-receipt", "result_sha256": "e" * 64}
    await db[RUNS].update_one({"_id": ticket["backend_id"]}, {"$set": {
        "remote_receipt": receipt, "alert_generation_pending": False, "snapshot_id": "accepted-snapshot"}})
    try:
        result = await jobs.claim(principal, "collection", "request-one")
        assert result is None
    except ObservatoryError as error:
        assert error.status_code == 409
    run = await db[RUNS].find_one({"_id": ticket["backend_id"]})
    assert run["status"] == "succeeded"
    assert run["snapshot_id"] == "accepted-snapshot" and run["remote_receipt"] == receipt
    assert run["remote_attempt"] == 1 and run["attempts"] == 0


@pytest.mark.asyncio
async def test_partial_heartbeat_then_claim_cannot_revive_expired_same_attempt_source(clock):
    db, control, original, principal, jobs, _ = await prepared(clock, status="running", source_claimed=True)
    await db[SOURCES].update_one({"id": original["source_id"]}, {"$set": {"lock": {
        "run_id": original["backend_id"], "token": original["lease_token"], "remote_attempt": 1,
        "remote_lease_until": original["lease_until"]}}})
    clock.now += timedelta(seconds=20)
    ticket = await control.renew("owner-a", original)
    await db[RUNS].update_one({"_id": ticket["backend_id"]}, {"$set": {"remote_lease_until": ticket["lease_until"]}})
    clock.now += timedelta(seconds=41)
    assert await jobs._claim_collection(principal, ticket, session=None) is None
    source = await db[SOURCES].find_one({"id": ticket["source_id"]})
    assert source["lock"]["remote_attempt"] == 1
    assert source["lock"]["remote_lease_until"].replace(tzinfo=original["lease_until"].tzinfo) == original["lease_until"]


@pytest.mark.asyncio
async def test_same_ticket_source_cas_loser_does_not_abandon_the_winning_claim(clock):
    db, _, ticket, principal, _, selected = await prepared(clock)
    winner_written, read_intercepted = asyncio.Event(), False
    transaction_lock = asyncio.Lock()

    class Session:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def with_transaction(self, callback, **kwargs):
            # Explicit serial-storage model only. The production callback must
            # request a real transaction; the replica-set suite tests isolation.
            async with transaction_lock:
                return await callback(self)

    class Client:
        async def start_session(self):
            return Session()

    class Collection:
        def __init__(self, name):
            self.name = name
        def __getattr__(self, name):
            return getattr(db[self.name], name)
        async def find_one(self, query, *args, **kwargs):
            nonlocal read_intercepted
            session = kwargs.pop("session", None)
            found = await db[self.name].find_one(query, *args, **kwargs)
            if (self.name == SOURCES and query.get("lock.token") == ticket["lease_token"]
                    and found is None and session is None and not read_intercepted):
                read_intercepted = True
                await winner_written.wait()
            return found
        async def find_one_and_update(self, *args, **kwargs):
            kwargs.pop("session", None)
            changed = await db[self.name].find_one_and_update(*args, **kwargs)
            if self.name == SOURCES and changed and changed.get("lock", {}).get("token") == ticket["lease_token"]:
                winner_written.set()
            return changed
        async def update_one(self, *args, **kwargs):
            kwargs.pop("session", None)
            return await db[self.name].update_one(*args, **kwargs)

    class Database:
        client = Client()
        def __getitem__(self, name):
            return Collection(name)

    one, two = RemoteJobs(Database()), RemoteJobs(Database())
    one._service = two._service = selected
    async def claim(jobs):
        try:
            return await jobs.claim(principal, "collection", "request-one")
        except ObservatoryError as error:
            return error
    results = await asyncio.wait_for(asyncio.gather(claim(one), claim(two)), timeout=2)
    run = await db[RUNS].find_one({"_id": ticket["backend_id"]})
    source = await db[SOURCES].find_one({"id": ticket["source_id"]})
    assert run["status"] == "running" and run["remote_attempt"] == 1
    assert source.get("lock", {}).get("token") == ticket["lease_token"]
    assert any(isinstance(result, dict) and result["id"] == ticket["task_id"] for result in results)


@pytest.mark.asyncio
async def test_same_scheduled_slot_gets_one_new_epoch_round_after_policy_aba(clock):
    db, control, first_policy = await configured(clock)
    await db[SOURCES].insert_one({"_id": "source-a", "id": "source-a", "user_id": "owner-a",
        "url": "https://catalog.example/products?sort=bestSell", "definition_key": "d" * 64,
        "sort": "best_selling", "revision": 1, "active": True, "remote_config_epoch": 1,
        "remote_configuration_sha256": first_policy["configuration_sha256"]})
    slot = "2026-01-01T00:00:00+00:00"
    first_service = ObservatoryService(db, config=await load_runtime_configuration(db, "owner-a"))
    first = await first_service.queue_run("owner-a", "source-a", slot=slot, now=clock.now)
    old_history = await db[RUNS].find_one({"_id": first["id"]})
    changed = deepcopy(descriptor())
    changed["web_policy"]["profiles"][0]["store_name"] = "Changed synthetic policy"
    await control.approve("owner-a", changed, expected_epoch=1)
    third_policy = await control.approve("owner-a", descriptor(), expected_epoch=2)
    assert third_policy["configuration_sha256"] == first_policy["configuration_sha256"]
    third_service = ObservatoryService(db, config=await load_runtime_configuration(db, "owner-a"))
    current = await third_service.queue_run("owner-a", "source-a", slot=slot, now=clock.now)
    # Ordinary source revisions do not multiply a definition/slot/epoch round.
    await db[SOURCES].update_one({"id": "source-a", "user_id": "owner-a"}, {"$inc": {"revision": 1}})
    repeated = await third_service.queue_run("owner-a", "source-a", slot=slot, now=clock.now)
    assert current["id"] == repeated["id"] and current["id"] != first["id"]
    assert (await db[RUNS].find_one({"_id": current["id"]}))["remote_config_epoch"] == 3
    assert await db[RUNS].count_documents({"user_id": "owner-a"}) == 2
    assert await db[RUNS].find_one({"_id": first["id"]}) == old_history
