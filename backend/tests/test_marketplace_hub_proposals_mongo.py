"""Disposable loopback Mongo proof for one-authority synthetic proposals.

No production URI/environment fallback. All eight operational sentinels must
remain byte-for-byte equivalent while independent processes contend for stock.
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, ContractError
from marketplace_hub.proposals import ProposalStore
from test_marketplace_hub_mongo import marketplace_mongo_uri
from test_marketplace_hub_proposals import OWNER, POOL, POOLS, BLUE, RED, RIBBON, UNKNOWN, PROTECTED
from test_marketplace_hub_proposals import request, source_snapshot, resources, assert_no_effects


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def proposal_workspace(marketplace_mongo_uri):
    client=AsyncIOMotorClient(marketplace_mongo_uri,serverSelectionTimeoutMS=3000)
    name="marketplace_hub_synthetic_p_"+uuid4().hex
    assert len(name.encode("utf-8")) <= 63
    db=client[name]
    assert isinstance(db,AsyncIOMotorDatabase)
    for collection in PROTECTED:
        await db[collection].insert_one({"_id":"synthetic-proposal-sentinel","version":1,"value":"unchanged"})
    before={collection:await db[collection].find({}).to_list(length=10) for collection in PROTECTED}
    try:
        yield marketplace_mongo_uri,name,db,ProposalStore(db)
    finally:
        try:
            for collection,expected in before.items():
                assert await db[collection].find({}).to_list(length=10)==expected
            assert set(await db.list_collection_names())=={*PROTECTED,POOLS}
        finally:
            assert name.startswith("marketplace_hub_synthetic_p_")
            await client.drop_database(name)
            client.close()


WORKER = """
import asyncio,json,sys
from motor.motor_asyncio import AsyncIOMotorClient
from marketplace_hub.proposals import ProposalStore
async def main():
    client=AsyncIOMotorClient(sys.argv[1],serverSelectionTimeoutMS=3000)
    try:
        result=await ProposalStore(client[sys.argv[2]]).propose(sys.argv[3],sys.argv[4],json.loads(sys.argv[5]))
        print(json.dumps(result))
    finally:
        client.close()
asyncio.run(main())
"""


async def independent_worker(uri,name,payload):
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHON_DOTENV_DISABLED="1",
             MEZAN_MARKETPLACE_READ_NETWORK_ENABLED="0")
    flags={"creationflags":subprocess.CREATE_NO_WINDOW} if os.name=="nt" else {}
    process=await asyncio.create_subprocess_exec(sys.executable,"-c",WORKER,uri,name,OWNER,POOL,json.dumps(payload),
        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env=env,**flags)
    try:
        stdout,stderr=await asyncio.wait_for(process.communicate(),timeout=30)
        assert process.returncode==0,stderr.decode(errors="replace")
        return json.loads(stdout)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.parametrize("bundle_channel",CHANNELS)
async def test_real_three_channel_processes_allocate_last_blue_once_then_partial_cancel_and_retry(proposal_workspace,bundle_channel):
    uri,name,db,store=proposal_workspace
    source=source_snapshot()
    await store.seed_pool(OWNER,POOL,source)
    original_source=deepcopy(source)
    requests=[]
    for channel in CHANNELS:
        demands=[{"component_sku":BLUE,"required_units":1}]
        if channel==bundle_channel:
            demands.append({"component_sku":RIBBON,"required_units":1})
        requests.append(request(channel,demands=demands))
    # Same external order, seller and event IDs across channels intentionally
    # prove that no single provider ID is a global claim/receipt key.
    results=await asyncio.gather(*(independent_worker(uri,name,payload) for payload in requests))
    assert [result["outcome"] for result in results].count("allocated")==1
    assert [result["outcome"] for result in results].count("held")==2
    for result in results:
        assert_no_effects(result)
        assert 0<=resources(result)[BLUE]["proposed_units"]<=1
        assert resources(result)[BLUE]["remaining_units"]>=0
    winner=next(result["order"] for result in results if result["outcome"]=="allocated")
    view=await ProposalStore(db).overview(OWNER,POOL)
    assert len(view["orders"])==3 and len({row["source_key"] for row in view["orders"]})==3
    assert resources(view)[BLUE]["proposed_units"]==1 and resources(view)[BLUE]["remaining_units"]==0
    assert resources(view)[RED]["remaining_units"]==1
    assert resources(view)[RIBBON]["proposed_units"]==int(winner["channel"]==bundle_channel)
    assert await db[POOLS].count_documents({})==1
    repeated=await asyncio.gather(*(independent_worker(uri,name,payload) for payload in requests))
    assert all(result["outcome"]=="duplicate" for result in repeated)
    assert resources(await store.overview(OWNER,POOL))==resources(view)

    # A fresh independent client represents a worker restart. Complete proof
    # q2/S1 -> q2/S1/C1 removes only the proposed remaining component claim.
    restarted_client=AsyncIOMotorClient(uri,serverSelectionTimeoutMS=3000)
    try:
        restarted=ProposalStore(restarted_client[name])
        cancel=request(winner["channel"],event_id="synthetic-partial-cancel",revision=2,demands=[])
        released=await restarted.propose(OWNER,POOL,cancel)
        assert released["outcome"]=="released"
        assert released["order"]["claim_demands"]==[]
        assert resources(released)[BLUE]["remaining_units"]==1
        assert (await independent_worker(uri,name,cancel))["outcome"]=="duplicate"
        assert resources(await restarted.overview(OWNER,POOL))[BLUE]["remaining_units"]==1
        loser=next(payload for payload in requests if payload["channel"]!=winner["channel"])
        assert (await independent_worker(uri,name,loser))["outcome"]=="duplicate"
        assert resources(await restarted.overview(OWNER,POOL))[BLUE]["proposed_units"]==0
        retry={**deepcopy(loser),"event_id":"synthetic-capacity-retry","synthetic_revision":2}
        newly_allocated=await independent_worker(uri,name,retry)
        assert newly_allocated["outcome"]=="allocated"
        assert resources(newly_allocated)[BLUE]["proposed_units"]==1
        assert resources(newly_allocated)[BLUE]["remaining_units"]==0
        assert_no_effects(newly_allocated)
    finally:
        restarted_client.close()
    assert source==original_source
    stored=await db[POOLS].find_one({})
    assert stored["balance_snapshot"]==source
    assert await db[POOLS].count_documents({})==1


async def test_real_unmatched_unknown_and_platform_orders_cannot_block_independent_proved_resources(proposal_workspace):
    _,_,db,store=proposal_workspace
    await store.seed_pool(OWNER,POOL,source_snapshot(available={BLUE:1,RED:1,UNKNOWN:None}))
    held=request("amazon_sa",order_id="SYNTHETIC-UNMATCHED",status="held")
    platform=request("noon_ksa",order_id="SYNTHETIC-PLATFORM",status="excluded_platform")
    unknown=request("trendyol_ksa",order_id="SYNTHETIC-UNKNOWN",demands=[{"component_sku":BLUE,"required_units":1},{"component_sku":UNKNOWN,"required_units":1}])
    results=await asyncio.gather(*(ProposalStore(db).propose(OWNER,POOL,payload) for payload in (held,platform,unknown)))
    assert all(result["order"]["claim_demands"]==[] for result in results)
    assert resources(await store.overview(OWNER,POOL))[BLUE]["remaining_units"]==1
    known=await store.propose(OWNER,POOL,request("trendyol_ksa",order_id="SYNTHETIC-KNOWN-BLUE"))
    red=await store.propose(OWNER,POOL,request("amazon_sa",order_id="SYNTHETIC-KNOWN-RED",demands=[{"component_sku":RED,"required_units":1}]))
    assert known["outcome"]==red["outcome"]=="allocated"
    assert resources(red)[BLUE]["proposed_units"]==resources(red)[RED]["proposed_units"]==1
    assert resources(red)[UNKNOWN]["source_available"] is resources(red)[UNKNOWN]["remaining_units"] is None
    assert_no_effects(red)


async def test_real_source_generation_is_immutable_across_independent_clients(proposal_workspace):
    uri,name,db,store=proposal_workspace
    other_client=AsyncIOMotorClient(uri,serverSelectionTimeoutMS=3000)
    try:
        other=ProposalStore(other_client[name])
        await asyncio.gather(store.seed_pool(OWNER,POOL,source_snapshot()),other.seed_pool(OWNER,POOL,source_snapshot()))
        assert await db[POOLS].count_documents({})==1
        await store.propose(OWNER,POOL,request())
        with pytest.raises(ContractError,match="proposal_balance_snapshot_conflict"):
            await other.seed_pool(OWNER,POOL,source_snapshot(generation="synthetic-replacement",available={BLUE:999}))
        view=await other.overview(OWNER,POOL)
        assert resources(view)[BLUE]["source_available"]==1
        assert resources(view)[BLUE]["proposed_units"]==1
        assert resources(view)[BLUE]["remaining_units"]==0
        assert_no_effects(view)
    finally:
        other_client.close()
