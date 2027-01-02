"""Synthetic one-authority capacity proposals; no operational inventory writer."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS, ContractError, ReviewConflict
from marketplace_hub.proposals import ProposalStore


pytestmark = pytest.mark.asyncio
OWNER = "synthetic-proposal-owner"
POOL = "synthetic-proposal-pool"
POOLS = "marketplace_hub_proposal_pools_v1"
BLUE = "SYNTHETIC-LAST-BLUE"
RED = "SYNTHETIC-LAST-RED"
RIBBON = "SYNTHETIC-RIBBON"
UNKNOWN = "SYNTHETIC-UNPROVEN"
PROTECTED = ("orders", "orders_v2", "reservations", "inventory", "journal_entries", "salla_tokens", "erp_outbox", "qoyod_invoices")


@pytest.fixture
def db():
    return AsyncMongoMockClient()["synthetic_proposal_unit"]


def source_snapshot(**changes):
    return {"synthetic": True, "source": "synthetic_single_balance_authority",
        "generation": "synthetic-immutable-generation", "warehouse_id": "SYNTHETIC-WAREHOUSE-SA",
        "available": {BLUE:1, RED:1, RIBBON:1}, **changes}


def request(channel="amazon_sa", *, order_id="SYNTHETIC-PROPOSAL-ORDER", seller="synthetic-proposal-seller",
            package=None, event_id="synthetic-event-1", revision=1, status="matched", demands=None):
    return {"synthetic": True, "channel": channel, "seller_id": seller, "external_order_id": order_id,
        "package_id": package, "event_id": event_id, "synthetic_revision": revision,
        "match_status": status, "hold_reasons": ["mapping_identity_incomplete"] if status == "held" else [],
        "demands": deepcopy(demands) if demands is not None else [{"component_sku":BLUE,"required_units":1}]}


def resources(result):
    return {row["component_sku"]:row for row in result["resources"]}


def assert_no_effects(result):
    assert result["operational_effect"] is False
    assert result["effects"] == {"salla":0,"erp":0,"qoyod":0,"inventory":0,"financial":0}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_exact_repeat_is_duplicate_and_partial_cancellation_releases_only_once(db, channel):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    original=request(channel)
    before=deepcopy(original)
    first=await store.propose(OWNER,POOL,original)
    assert first["outcome"]=="allocated"
    assert first["order"]["claim_demands"]==[{"component_sku":BLUE,"required_units":1}]
    assert resources(first)[BLUE]=={"component_sku":BLUE,"source_available":1,"proposed_units":1,"remaining_units":0}
    duplicate=await ProposalStore(db).propose(OWNER,POOL,original)
    assert duplicate["outcome"]=="duplicate"
    assert duplicate["revision"]==first["revision"]
    assert resources(duplicate)==resources(first)
    # The journey has q2/S1 -> q2/S1/C1. Its already-proved remaining demand
    # changes from one to zero; the allocator never interprets stock movements.
    cancel=request(channel,event_id="synthetic-partial-cancellation",revision=2,demands=[])
    released=await ProposalStore(db).propose(OWNER,POOL,cancel)
    assert released["outcome"]=="released" and released["order"]["claim_demands"]==[]
    assert resources(released)[BLUE]["remaining_units"]==1
    assert resources(released)[BLUE]["proposed_units"]==0
    repeated=await ProposalStore(db).propose(OWNER,POOL,cancel)
    assert repeated["outcome"]=="duplicate" and repeated["revision"]==released["revision"]
    assert resources(repeated)==resources(released)
    assert original==before
    assert_no_effects(repeated)


async def test_capacity_is_all_or_none_for_a_bundle_and_does_not_hide_independent_demand(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    oversized=request("noon_ksa",demands=[{"component_sku":BLUE,"required_units":1},{"component_sku":RIBBON,"required_units":2}])
    held=await store.propose(OWNER,POOL,oversized)
    assert held["outcome"]=="held" and held["order"]["claim_demands"]==[]
    assert resources(held)[BLUE]["proposed_units"]==0 and resources(held)[RIBBON]["proposed_units"]==0
    independent=await store.propose(OWNER,POOL,request("amazon_sa",order_id="SYNTHETIC-INDEPENDENT"))
    assert independent["outcome"]=="allocated"
    assert resources(independent)[BLUE]["proposed_units"]==1
    assert resources(independent)[RIBBON]["remaining_units"]==1
    assert_no_effects(independent)


async def test_held_capacity_attempt_is_not_retried_until_a_new_source_revision_arrives(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    winner=request("amazon_sa")
    loser=request("trendyol_ksa")
    await store.propose(OWNER,POOL,winner)
    assert (await store.propose(OWNER,POOL,loser))["outcome"]=="held"
    await store.propose(OWNER,POOL,request("amazon_sa",event_id="synthetic-cancel",revision=2,demands=[]))
    stale_attempt=await ProposalStore(db).propose(OWNER,POOL,loser)
    assert stale_attempt["outcome"]=="duplicate"
    assert resources(stale_attempt)[BLUE]["proposed_units"]==0
    retry=await ProposalStore(db).propose(OWNER,POOL,request("trendyol_ksa",event_id="synthetic-event-2",revision=2))
    assert retry["outcome"]=="allocated" and resources(retry)[BLUE]["proposed_units"]==1


@pytest.mark.parametrize("status", ["held","excluded_platform"])
async def test_newer_unproved_or_platform_state_keeps_existing_capacity_without_new_claims(db, status):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    await store.propose(OWNER,POOL,request())
    uncertain=request(event_id="synthetic-state-2",revision=2,status=status,
                      demands=[{"component_sku":RED,"required_units":1}])
    result=await ProposalStore(db).propose(OWNER,POOL,uncertain)
    assert result["outcome"]==status
    assert result["order"]["capacity_held"] is True
    assert result["order"]["claim_demands"]==[{"component_sku":BLUE,"required_units":1}]
    assert resources(result)[BLUE]["proposed_units"]==1 and resources(result)[RED]["proposed_units"]==0
    independent=await store.propose(OWNER,POOL,request("noon_ksa",demands=[{"component_sku":RED,"required_units":1}]))
    assert independent["outcome"]=="allocated" and resources(independent)[RED]["proposed_units"]==1
    assert_no_effects(independent)


@pytest.mark.parametrize("status", ["held","excluded_platform"])
async def test_unmatched_or_platform_order_cannot_consume_any_local_balance(db, status):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    result=await store.propose(OWNER,POOL,request(status=status))
    assert result["outcome"]==status and result["order"]["claim_demands"]==[]
    assert result["order"]["capacity_held"] is False
    assert resources(result)[BLUE]["remaining_units"]==1
    assert (await store.propose(OWNER,POOL,request("noon_ksa")))["outcome"]=="allocated"


async def test_unknown_resource_never_becomes_zero_or_an_alternate_platform_balance(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot(available={BLUE:1,UNKNOWN:None}))
    result=await store.propose(OWNER,POOL,request(demands=[{"component_sku":BLUE,"required_units":1},{"component_sku":UNKNOWN,"required_units":1}]))
    assert result["outcome"]=="held" and result["order"]["claim_demands"]==[]
    assert resources(result)[UNKNOWN]["source_available"] is None
    assert resources(result)[UNKNOWN]["remaining_units"] is None
    assert resources(result)[BLUE]["remaining_units"]==1
    independent=await store.propose(OWNER,POOL,request("trendyol_ksa",order_id="SYNTHETIC-KNOWN-ONLY"))
    assert independent["outcome"]=="allocated"
    assert resources(independent)[UNKNOWN]["source_available"] is None


async def test_request_revision_and_event_fingerprints_cannot_roll_back_or_rewrite_a_claim(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    current=request(revision=2,event_id="synthetic-current")
    first=await store.propose(OWNER,POOL,current)
    with pytest.raises(ContractError):
        await store.propose(OWNER,POOL,{**current,"demands":[]})
    with pytest.raises(ReviewConflict):
        await store.propose(OWNER,POOL,request(revision=2,event_id="synthetic-conflicting-revision",demands=[]))
    stale=request(revision=1,event_id="synthetic-stale",demands=[])
    ignored=await store.propose(OWNER,POOL,stale)
    assert ignored["outcome"]=="stale"
    assert resources(ignored)==resources(first)
    assert (await ProposalStore(db).propose(OWNER,POOL,stale))["outcome"]=="duplicate"
    assert (await store.overview(OWNER,POOL))["orders"][0]["synthetic_revision"]==2


async def test_same_scope_replacement_does_not_count_its_old_claim_against_itself(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    await store.propose(OWNER,POOL,request())
    replacement=await store.propose(OWNER,POOL,request(revision=2,event_id="synthetic-replacement"))
    assert replacement["outcome"]=="allocated"
    assert resources(replacement)[BLUE]["proposed_units"]==1
    too_large=await store.propose(OWNER,POOL,request(revision=3,event_id="synthetic-too-large",demands=[{"component_sku":BLUE,"required_units":2}]))
    assert too_large["outcome"]=="held" and too_large["order"]["capacity_held"] is True
    assert too_large["order"]["claim_demands"]==[{"component_sku":BLUE,"required_units":1}]
    assert resources(too_large)[BLUE]["remaining_units"]==0


async def test_immutable_single_source_snapshot_cannot_be_reseeded_to_create_extra_capacity(db):
    store=ProposalStore(db)
    seed=source_snapshot()
    await store.seed_pool(OWNER,POOL,seed)
    await store.propose(OWNER,POOL,request())
    await ProposalStore(db).seed_pool(OWNER,POOL,deepcopy(seed))
    for modified in (source_snapshot(available={BLUE:999,RED:1,RIBBON:1}),source_snapshot(generation="synthetic-another-generation")):
        with pytest.raises(ContractError,match="proposal_balance_snapshot_conflict"):
            await store.seed_pool(OWNER,POOL,modified)
    assert resources(await store.overview(OWNER,POOL))[BLUE]["source_available"]==1
    assert await db[POOLS].count_documents({})==1


@pytest.mark.parametrize("difference", ["channel","seller","package"])
async def test_same_order_and_event_identifiers_are_distinct_in_each_source_scope(db, difference):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot(available={BLUE:2}))
    first=request()
    second=request("noon_ksa") if difference=="channel" else request(seller="synthetic-second-seller") if difference=="seller" else request(package="synthetic-package-b")
    await store.propose(OWNER,POOL,first)
    result=await store.propose(OWNER,POOL,second)
    assert result["outcome"]=="allocated" and len(result["orders"])==2
    assert len({order["source_key"] for order in result["orders"]})==2
    assert resources(result)[BLUE]["proposed_units"]==2


async def test_pool_and_owner_boundaries_are_independent_and_private(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    await store.seed_pool("synthetic-other-owner",POOL,source_snapshot())
    await store.seed_pool(OWNER,"synthetic-other-pool",source_snapshot())
    await store.propose(OWNER,POOL,request())
    assert (await store.overview("synthetic-other-owner",POOL))["orders"]==[]
    assert (await store.overview(OWNER,"synthetic-other-pool"))["orders"]==[]
    assert (await store.propose("synthetic-other-owner",POOL,request()))["outcome"]=="allocated"
    assert resources(await store.overview(OWNER,POOL))[BLUE]["proposed_units"]==1


async def test_explicit_zero_demand_is_a_release_and_never_a_negative_stock_movement(db):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    await store.propose(OWNER,POOL,request())
    released=await store.propose(OWNER,POOL,request(revision=2,event_id="synthetic-zero",demands=[{"component_sku":BLUE,"required_units":0}]))
    assert released["outcome"]=="released" and released["order"]["claim_demands"]==[]
    assert resources(released)[BLUE]["remaining_units"]==1
    assert_no_effects(released)


@pytest.mark.parametrize("bad", [True,-1,"1",1.5])
async def test_source_quantity_must_be_known_nonnegative_integer_or_explicit_unknown(db, bad):
    with pytest.raises(ContractError):
        await ProposalStore(db).seed_pool(OWNER,POOL,source_snapshot(available={BLUE:bad}))


@pytest.mark.parametrize("bad", [True,-1,"1",None,1.5])
async def test_invalid_demand_cannot_change_an_existing_pool(db, bad):
    store=ProposalStore(db)
    await store.seed_pool(OWNER,POOL,source_snapshot())
    with pytest.raises(ContractError):
        await store.propose(OWNER,POOL,request(demands=[{"component_sku":BLUE,"required_units":bad}]))
    result=await store.overview(OWNER,POOL)
    assert result["orders"]==[] and resources(result)[BLUE]["remaining_units"]==1


async def test_allocator_accepts_only_explicit_synthetic_inputs(db):
    store=ProposalStore(db)
    with pytest.raises(ContractError):
        await store.seed_pool(OWNER,POOL,source_snapshot(synthetic=False))
    await store.seed_pool(OWNER,POOL,source_snapshot())
    with pytest.raises(ContractError):
        await store.propose(OWNER,POOL,{**request(),"synthetic":False})
    assert (await store.overview(OWNER,POOL))["orders"]==[]
