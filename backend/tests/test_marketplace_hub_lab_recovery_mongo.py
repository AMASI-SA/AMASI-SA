"""Real Mongo recovery after a proposal commits but its phase does not.

Provider reads remain the application's actual local MockTransport fixtures.
No live connection or operational collection may be changed by the lab.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, ReviewConflict, identity
from marketplace_hub.lab import LAB_ID, LAB_RUNS, SHARED, ProposalLab
from marketplace_hub.lab_fixtures import lab_balance_snapshot
from marketplace_hub.proposals import POOLS, ProposalStore, ZERO_EFFECTS
from marketplace_hub.readiness import project_readiness
from marketplace_hub.readonly import CONNECTIONS
from test_marketplace_hub_mongo import marketplace_mongo_uri


pytestmark = pytest.mark.asyncio
OWNER = "synthetic-lab-recovery-owner"
PROTECTED = ("orders", "orders_v2", "reservations", "inventory", "journal_entries", "salla_tokens", "erp_outbox", "qoyod_invoices")


@pytest_asyncio.fixture
async def recovery_workspace(marketplace_mongo_uri):
    client = AsyncIOMotorClient(marketplace_mongo_uri, serverSelectionTimeoutMS=3000)
    name = "marketplace_hub_synthetic_lr_" + uuid4().hex
    assert len(name.encode("utf-8")) <= 63
    db = client[name]
    assert isinstance(db, AsyncIOMotorDatabase)
    for collection in PROTECTED:
        await db[collection].insert_one({"_id":"synthetic-lab-recovery-proof", "version":1, "value":"unchanged"})
    for index, channel in enumerate(CHANNELS):
        seller = "synthetic-existing-private-" + channel
        await db[CONNECTIONS].insert_one({"_id":identity(OWNER,channel), "owner_id":OWNER, "channel":channel,
            "enabled":False, "status":("permission_missing","disabled","authorization_expired")[index],
            "generation":"synthetic-existing-generation", "revision":7,
            "config":{"seller_id":seller,"secret_ref":"synthetic-existing-private-reference",
                "last_updated_after":"2026-12-29T12:00:00+00:00","last_updated_before":"2026-12-29T13:00:00+00:00"},
            "store_setup_evidence":{"seller_id":seller,"country":"SA","state":"incomplete","observed_at":"2026-12-29T14:00:00+00:00"},
            "last_successful_read":{"observed_at":"2026-12-29T14:00:00+00:00","scope":{"resource":"orders","country":"SA","channel":channel,
                "seller_id":seller,"last_updated_after":"2026-12-29T12:00:00+00:00","last_updated_before":"2026-12-29T13:00:00+00:00",
                "source_version":"synthetic-historical-proof","record_count":1,"complete":True}}})
    await db[CONNECTIONS].insert_one({"_id":"synthetic-other-owner-proof", "owner_id":"synthetic-other-owner",
        "channel":"amazon_sa","proof":"foreign native evidence must remain unchanged"})
    before = {collection:await db[collection].find({}).sort("_id",1).to_list(length=20) for collection in (*PROTECTED,CONNECTIONS)}
    try:
        yield marketplace_mongo_uri,name,db,before
    finally:
        try:
            for collection,rows in before.items():
                assert await db[collection].find({}).sort("_id",1).to_list(length=20) == rows
            names = set(await db.list_collection_names())
            assert {*PROTECTED,CONNECTIONS} <= names <= {*PROTECTED,CONNECTIONS,LAB_RUNS,POOLS}
        finally:
            assert name.startswith("marketplace_hub_synthetic_lr_")
            await client.drop_database(name)
            client.close()


def shared(view):
    return next(resource for resource in view["resources"] if resource["component_sku"] == SHARED)


def assert_completed(result):
    assert result["mode"] == "synthetic_proposal_lab" and result["synthetic"] is True
    assert result["authorization_proven"] is False and result["operational_effect"] is False
    assert result["effects"] == ZERO_EFFECTS
    assert result["readonly_evidence_unchanged"] is True
    assert result["initial"]["revision"] == result["after_duplicate"]["revision"] == 4
    assert result["after_partial_cancel"]["revision"] == 5
    assert result["after_retry"]["revision"] == 6
    assert shared(result["initial"])["proposed_units"] == 1
    assert shared(result["after_partial_cancel"])["proposed_units"] == 0
    assert shared(result["after_retry"])["proposed_units"] == 1
    for name in ("initial","after_duplicate","after_partial_cancel","after_retry"):
        assert result[name]["effects"] == ZERO_EFFECTS
        assert shared(result[name])["source_available"] == 1
        assert 0 <= shared(result[name])["proposed_units"] <= 1
        assert all(resource["remaining_units"] is None or resource["remaining_units"] >= 0 for resource in result[name]["resources"])
    assert {journey["channel"] for journey in result["journeys"]} == set(CHANNELS)
    assert all(journey["authorization_proven"] is False for journey in result["journeys"])
    assert all(journey["orders"][0]["match_status"] == "held" for journey in result["native_only"])


@pytest.mark.parametrize("phase",["cancel1","cancel0"])
async def test_real_restart_after_committed_cancel_or_retry_before_its_phase_checkpoint(recovery_workspace,monkeypatch,phase):
    uri,name,db,before = recovery_workspace
    original = ProposalStore.propose
    crashed,applied = False,[]

    async def interrupt_after_commit(self,owner,pool,request):
        nonlocal crashed
        result = await original(self,owner,pool,request)
        applied.append((request["event_id"],result["outcome"],result["revision"]))
        suffix = "-cancel-1" if phase == "cancel1" else "-cancel-0"
        if request["synthetic_revision"] == 2 and request["event_id"].endswith(suffix) and not crashed:
            crashed = True
            raise RuntimeError("synthetic interruption after durable proposal commit")
        return result

    monkeypatch.setattr(ProposalStore,"propose",interrupt_after_commit)
    with pytest.raises(RuntimeError,match="after durable proposal commit"):
        await ProposalLab(db).run(OWNER)
    assert crashed is True
    row = await db[LAB_RUNS].find_one({"owner_id":OWNER})
    assert row["status"] == "running" and "run_token" not in row and "run_until" not in row
    expected_steps = {"initial","after_duplicate"} | ({"after_partial_cancel"} if phase == "cancel0" else set())
    assert set(row["steps"]) == expected_steps
    assert await ProposalLab(db).latest(OWNER) is None
    pool = await db[POOLS].find_one({"owner_id":OWNER})
    assert pool["revision"] == (5 if phase == "cancel1" else 6)
    assert pool["balance_snapshot"] == lab_balance_snapshot()
    interrupted_view = await ProposalStore(db).overview(OWNER,LAB_ID)
    assert shared(interrupted_view)["proposed_units"] == (0 if phase == "cancel1" else 1)
    first_winner = next(order["channel"] for order in row["steps"]["initial"]["orders"]
        if order["proposal_status"] == "allocated")
    durable_steps = deepcopy(row["steps"])

    # New object and new Motor connection: no in-memory phase recovery is used.
    restarted_client = AsyncIOMotorClient(uri,serverSelectionTimeoutMS=3000)
    try:
        restarted = ProposalLab(restarted_client[name])
        result = await restarted.run(OWNER)
        assert_completed(result)
        assert result["winner_channel"] == first_winner
        for key,value in durable_steps.items():
            assert result[key] == value
        assert result["replayed"] is False
        final = await restarted_client[name][LAB_RUNS].find_one({"owner_id":OWNER})
        assert final["status"] == "completed" and "run_token" not in final and "run_until" not in final
        assert set(final["steps"]) == {"initial","after_duplicate","after_partial_cancel","after_retry"}
        finished_pool = await restarted_client[name][POOLS].find_one({"owner_id":OWNER})
        assert finished_pool["revision"] == 6 and finished_pool["balance_snapshot"] == lab_balance_snapshot()
        again = await ProposalLab(restarted_client[name]).run(OWNER)
        assert again["replayed"] is True and again["after_retry"] == result["after_retry"]
        assert await restarted_client[name][POOLS].find_one({"owner_id":OWNER}) == finished_pool
        assert await restarted.latest(OWNER) == result
    finally:
        restarted_client.close()
    # The interrupted event was committed once; its replay is a duplicate even
    # though the named phase checkpoint had not been written at interruption.
    target = "-cancel-1" if phase == "cancel1" else "-cancel-0"
    target_calls = [(event_id,outcome,revision) for event_id,outcome,revision in applied if event_id.endswith(target) and "revision-2" in event_id]
    assert target_calls[0][1] == "allocated"
    assert all(outcome == "duplicate" for _,outcome,_ in target_calls[1:])
    assert len(target_calls) == 3
    for channel in CHANNELS:
        old = next(row for row in before[CONNECTIONS] if row.get("channel") == channel and row.get("owner_id") == OWNER)
        new = await db[CONNECTIONS].find_one({"_id":old["_id"]})
        kwargs = {"credentials_available":False,"status":old["status"],"eligible":False}
        assert project_readiness(old,channel,**kwargs) == project_readiness(new,channel,**kwargs)
        assert project_readiness(new,channel,**kwargs)["orders_read_permission"]["state"] != "proven"


async def test_real_concurrent_lab_run_refuses_without_clearing_the_active_runner_token(recovery_workspace,monkeypatch):
    uri,name,db,_ = recovery_workspace
    import marketplace_hub.lab as lab_module
    original = lab_module.read_synthetic_fixture
    entered,release = asyncio.Event(),asyncio.Event()

    async def block_fixture(channel):
        entered.set()
        await release.wait()
        return await original(channel)

    monkeypatch.setattr(lab_module,"read_synthetic_fixture",block_fixture)
    pending = asyncio.create_task(ProposalLab(db).run(OWNER))
    independent = AsyncIOMotorClient(uri,serverSelectionTimeoutMS=3000)
    try:
        await asyncio.wait_for(entered.wait(),timeout=5)
        active = await db[LAB_RUNS].find_one({"owner_id":OWNER})
        with pytest.raises(ReviewConflict,match="proposal_lab_in_progress"):
            await ProposalLab(independent[name]).run(OWNER)
        still = await db[LAB_RUNS].find_one({"owner_id":OWNER})
        assert still["run_token"] == active["run_token"] and still["run_until"] == active["run_until"]
        assert still["steps"] == {}
        release.set()
        result = await asyncio.wait_for(pending,timeout=20)
        assert_completed(result)
        assert await db[POOLS].count_documents({}) == await db[LAB_RUNS].count_documents({}) == 1
    finally:
        release.set()
        await asyncio.gather(pending,return_exceptions=True)
        independent.close()


async def test_real_lost_owner_cannot_clear_foreign_token_and_expired_foreign_lease_can_resume(recovery_workspace,monkeypatch):
    uri,name,db,_ = recovery_workspace
    import marketplace_hub.lab as lab_module
    original = lab_module.read_synthetic_fixture
    entered,release = asyncio.Event(),asyncio.Event()

    async def block_fixture(channel):
        entered.set()
        await release.wait()
        return await original(channel)

    monkeypatch.setattr(lab_module,"read_synthetic_fixture",block_fixture)
    pending = asyncio.create_task(ProposalLab(db).run(OWNER))
    independent = AsyncIOMotorClient(uri,serverSelectionTimeoutMS=3000)
    try:
        await asyncio.wait_for(entered.wait(),timeout=5)
        active = await db[LAB_RUNS].find_one({"owner_id":OWNER})
        foreign_token = "synthetic-foreign-worker-token"
        await db[LAB_RUNS].update_one({"_id":active["_id"],"run_token":active["run_token"]},
            {"$set":{"run_token":foreign_token,"run_until":datetime.now(timezone.utc)+timedelta(seconds=60)}})
        release.set()
        with pytest.raises(ReviewConflict,match="proposal_lab_generation_changed"):
            await asyncio.wait_for(pending,timeout=20)
        protected = await db[LAB_RUNS].find_one({"_id":active["_id"]})
        assert protected["run_token"] == foreign_token and protected["steps"] == {}
        current_pool = await db[POOLS].find_one({"owner_id":OWNER})
        assert current_pool is None
        # An expired owned-test lease is changed in this disposable database;
        # no foreign lease in an application or connected environment is used.
        await db[LAB_RUNS].update_one({"_id":active["_id"],"run_token":foreign_token},
            {"$set":{"run_until":datetime.now(timezone.utc)-timedelta(seconds=1)}})
        resumed = await ProposalLab(independent[name]).run(OWNER)
        assert_completed(resumed)
        assert (await db[POOLS].find_one({"owner_id":OWNER}))["revision"] == 6
    finally:
        release.set()
        await asyncio.gather(pending,return_exceptions=True)
        independent.close()
