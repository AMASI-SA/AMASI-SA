"""Fixed native-fake-read to proposed effect over authenticated real routes."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS
from marketplace_hub.lab import LAB_ID, LAB_RUNS, ProposalLab
from marketplace_hub.proposals import POOLS, ProposalStore
from marketplace_hub.readonly import CONNECTIONS
from test_marketplace_hub_routes import BASE, OWNER, OTHER_OWNER, employee, workspace

pytestmark = pytest.mark.asyncio
PROTECTED = ("orders", "orders_v2", "reservations", "inventory", "journal_entries", "salla_tokens", "erp_outbox", "qoyod_invoices")


def shared(step):
    return next(resource for resource in step["resources"] if resource["component_sku"] == "SYNTHETIC-SHARED")


async def protect(db):
    for name in PROTECTED:
        await db[name].insert_one({"_id": "synthetic-lab-sentinel", "version": 1, "value": "unchanged"})
    await db[CONNECTIONS].insert_one({"_id": "synthetic-native-proof", "owner_id": OWNER["id"],
        "channel": "amazon_sa", "config": {"seller_id": "synthetic-private-existing-seller", "secret_ref": "synthetic-private-reference"},
        "readiness": {"proof": "must-remain-unchanged"}})
    return {name: await db[name].find({}).to_list(length=10) for name in (*PROTECTED, CONNECTIONS)}


async def assert_unchanged(db, before):
    for name, rows in before.items():
        assert await db[name].find({}).to_list(length=10) == rows


async def test_http_last_shared_piece_read_match_hold_duplicate_partial_cancel_and_retry(workspace):
    _, db, client = workspace
    before = await protect(db)
    empty = await client.get(f"{BASE}/proposals/overview")
    assert empty.status_code == 200 and empty.json()["result"] is None
    response = await client.post(f"{BASE}/proposals/demo", json={})
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    result = response.json()
    assert result["mode"] == "synthetic_proposal_lab" and result["synthetic"] is True
    assert result["authorization_proven"] is False and result["readonly_evidence_unchanged"] is True
    assert result["operational_effect"] is False and set(result["effects"].values()) == {0}
    assert shared(result["initial"])["proposed_units"] == 1
    assert shared(result["initial"])["remaining_units"] == 0
    assert result["after_duplicate"]["revision"] == result["initial"]["revision"]
    assert shared(result["after_partial_cancel"])["proposed_units"] == 0
    assert shared(result["after_partial_cancel"])["remaining_units"] == 1
    assert shared(result["after_retry"])["proposed_units"] == 1
    assert shared(result["after_retry"])["remaining_units"] == 0
    assert {journey["channel"] for journey in result["journeys"]} == set(CHANNELS)
    assert all(journey["orders"][0]["match_status"] == "matched" for journey in result["journeys"])
    assert all(journey["summary"]["units"] == 2 and journey["summary"]["listed_gross"] == "15.00" for journey in result["journeys"])
    assert all(journey["orders"][0]["match_status"] == "held" for journey in result["native_only"])
    cancellation = result["partial_cancellation"]["orders"][0]
    assert cancellation["lifecycle"]["known"] is True
    assert cancellation["impact"]["settlement"]["known"] is False
    winner = next(order for order in result["after_partial_cancel"]["orders"] if order["channel"] == result["winner_channel"])
    assert winner["claim_demands"] == [{"component_sku": "SYNTHETIC-ACCESSORY", "required_units": 1}]
    for stage in ("initial", "after_duplicate", "after_partial_cancel", "after_retry"):
        assert all(resource["remaining_units"] is None or resource["remaining_units"] >= 0 for resource in result[stage]["resources"])
    assert (await client.get(f"{BASE}/proposals/overview")).json()["result"] == {key: value for key, value in result.items() if key != "can_manage"}
    encoded = json.dumps(result)
    for private in ("synthetic-lab-secret", "synthetic-lab-only-access-token", "synthetic-private-existing-seller", "synthetic-private-reference"):
        assert private not in encoded
    assert await db[POOLS].count_documents({}) == 1 and await db[LAB_RUNS].count_documents({}) == 1
    await assert_unchanged(db, before)


async def test_repeated_http_run_replays_saved_result_without_any_pool_or_business_mutation(workspace):
    _, db, client = workspace
    before = await protect(db)
    first = (await client.post(f"{BASE}/proposals/demo", json={})).json()
    pool = await db[POOLS].find_one({})
    second = await client.post(f"{BASE}/proposals/demo", json={})
    assert second.status_code == 200 and second.json()["replayed"] is True
    assert second.json()["after_retry"] == first["after_retry"]
    assert await db[POOLS].find_one({}) == pool
    await assert_unchanged(db, before)


@pytest.mark.parametrize("mode", ["read", "write"])
async def test_employee_grant_and_owner_scope_are_enforced_for_fixed_lab(workspace, mode):
    app, db, client = workspace
    app.state.actor = employee(mode)
    assert (await client.get(f"{BASE}/proposals/overview")).status_code == 200
    response = await client.post(f"{BASE}/proposals/demo", json={})
    assert response.status_code == (403 if mode == "read" else 200)
    if mode == "read":
        assert await db[POOLS].count_documents({}) == 0
        return
    app.state.actor = deepcopy(OTHER_OWNER)
    assert (await client.get(f"{BASE}/proposals/overview")).json()["result"] is None
    app.state.actor = None
    assert (await client.post(f"{BASE}/proposals/demo", json={})).status_code == 401


async def test_forged_owner_boolean_does_not_grant_proposal_lab_access(workspace):
    app, db, client = workspace
    app.state.actor = employee("write", is_owner=True)
    assert (await client.get(f"{BASE}/proposals/overview")).status_code == 403
    assert (await client.post(f"{BASE}/proposals/demo", json={})).status_code == 403
    assert await db[POOLS].count_documents({}) == 0


@pytest.mark.parametrize("field", ["balance", "payload", "channel", "enabled", "credentials", "owner_id"])
async def test_lab_never_accepts_arbitrary_balance_provider_data_or_live_control(workspace, field):
    _, db, client = workspace
    assert (await client.post(f"{BASE}/proposals/demo", json={field: "synthetic-rejected"})).status_code == 422
    assert await db[POOLS].count_documents({}) == 0 and await db[LAB_RUNS].count_documents({}) == 0


async def test_concurrent_http_run_cannot_start_second_pool_workflow(workspace, monkeypatch):
    _, db, client = workspace
    import marketplace_hub.lab as lab_module
    original = lab_module.read_synthetic_fixture
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(channel):
        entered.set()
        await release.wait()
        return await original(channel)

    monkeypatch.setattr(lab_module, "read_synthetic_fixture", delayed)
    pending = asyncio.create_task(client.post(f"{BASE}/proposals/demo", json={}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert (await client.post(f"{BASE}/proposals/demo", json={})).status_code == 409
        release.set()
        assert (await pending).status_code == 200
        assert await db[POOLS].count_documents({}) == 1
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


async def test_interrupted_lab_resumes_recorded_steps_without_repeating_partial_release(workspace, monkeypatch):
    _, db, _ = workspace
    before = await protect(db)
    original = ProposalStore.propose
    failed = False

    async def interrupt(self, owner, pool, request):
        nonlocal failed
        if request["synthetic_revision"] == 2 and not failed:
            failed = True
            raise RuntimeError("synthetic interruption before cancellation")
        return await original(self, owner, pool, request)

    monkeypatch.setattr(ProposalStore, "propose", interrupt)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        await ProposalLab(db).run(OWNER["id"])
    row = await db[LAB_RUNS].find_one({})
    assert set(row["steps"]) == {"initial", "after_duplicate"} and "run_token" not in row
    monkeypatch.setattr(ProposalStore, "propose", original)
    resumed = await ProposalLab(db).run(OWNER["id"])
    assert resumed["initial"] == row["steps"]["initial"]
    assert shared(resumed["after_partial_cancel"])["remaining_units"] == 1
    assert shared(resumed["after_retry"])["proposed_units"] == 1
    pool = await db[POOLS].find_one({})
    await ProposalLab(db).run(OWNER["id"])
    assert await db[POOLS].find_one({}) == pool
    await assert_unchanged(db, before)
