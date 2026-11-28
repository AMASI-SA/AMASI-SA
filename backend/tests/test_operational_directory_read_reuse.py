"""Directory navigation reuses one authorized saved financial projection."""
from copy import deepcopy

import httpx
import pytest

import demand_read_store as store
import operational_balance_workspace as workspace
from demand_read_mongo_fixture import read_db, read_mongo_uri
from operational_balance_store import STATES
from test_operational_workspace_demand_http import (
    BASE, HEADERS, application, seed_workspace, settle,
)


@pytest.mark.asyncio
async def test_directory_search_and_kind_changes_reuse_exact_balances_without_another_build(read_db, monkeypatch):
    db = read_db
    before = await seed_workspace(db, suppliers=65, movements=160)
    await db.mezan_suppliers_v2.update_one({"id": "supplier-007"}, {"$set": {"name": "مُورِّد أفق ٠٠٧ .*"}})
    calls = 0
    original = workspace.report

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(workspace, "report", counted)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(db)), base_url="http://isolated") as client:
        pending = await client.get(BASE + "/directory", params={"group": "parties"}, headers=HEADERS)
        assert pending.status_code == 202, pending.text
        assert await settle(db) is True
        assert calls == 1
        all_items = []
        for page in range(1, 5):
            response = await client.get(BASE + "/directory", params={"group": "parties", "page": page}, headers=HEADERS)
            assert response.status_code == 200, response.text
            if page <= response.json()["pages"]:
                all_items.extend(response.json()["items"])
        suppliers = [item for item in all_items if item["kind"] == "supplier"]
        assert len(suppliers) == 65
        named_supplier = next(item for item in suppliers if item["id"] == "supplier-007")

        async def forbidden(*args, **kwargs):
            raise AssertionError("a saved directory must not wake the projection worker")

        monkeypatch.setattr("background_worker_process.wake_read_projections", forbidden)
        monkeypatch.setattr("operational_financial_position_state.read_financial_position_state", forbidden)
        queries = [
            ({"kind": "supplier"}, suppliers[:24], 65, 1),
            ({"kind": "supplier", "page": 2}, suppliers[24:48], 65, 2),
            ({"kind": "supplier", "page": 999}, suppliers[48:], 65, 3),
            ({"kind": "supplier", "q": "مورد افق 007"}, [named_supplier], 1, 1),
            ({"q": ".*"}, [named_supplier], 1, 1),
            ({"kind": "supplier", "q": "لا يوجد"}, [], 0, 1),
        ]
        for filters, expected, total, page in queries:
            response = await client.get(BASE + "/directory", params={"group": "parties", **filters}, headers=HEADERS)
            assert response.status_code == 200, (filters, response.text)
            body = response.json()
            assert body["items"] == expected
            assert (body["total"], body["page"]) == (total, page)
            assert body["snapshot"]["revision"] == 5
            if filters.get("kind"):
                assert body["kinds"] == ["supplier"]
        assert calls == 1
        assert await db[store.JOBS].count_documents({"family": "operational_directory"}) == 1
    assert await db[STATES].find_one({"_id": "owner"}) == before


@pytest.mark.asyncio
async def test_filtered_directory_coalesces_before_ready_and_invalidates_after_source_change(read_db):
    db = read_db
    await seed_workspace(db, suppliers=3)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(db)), base_url="http://isolated") as client:
        first = await client.get(BASE + "/directory", params={"group": "parties", "q": "000"}, headers=HEADERS)
        second = await client.get(BASE + "/directory", params={"group": "parties", "kind": "supplier", "q": "001"},
                                  headers={"X-Mezan-Read-Consumer": "second-directory-consumer"})
        assert first.status_code == second.status_code == 202
        assert first.json()["key"] == second.json()["key"]
        released = await client.delete(BASE + "/read-demand/" + first.json()["key"],
            params={"consumer_id": HEADERS["X-Mezan-Read-Consumer"]})
        assert released.status_code == 200
        # Navigating away from the old search must not cancel the new one.
        assert await settle(db) is True
        assert (await client.get(BASE + "/directory", params={"group": "parties", "q": "002"}, headers=HEADERS)).status_code == 200
        await db[STATES].update_one({"_id": "owner"}, {"$inc": {"revision": 1}})
        changed = await client.get(BASE + "/directory", params={"group": "parties", "q": "002"}, headers=HEADERS)
        assert changed.status_code == 202
        assert changed.json()["key"] != first.json()["key"]


@pytest.mark.asyncio
async def test_directory_index_is_actor_bound_and_rechecks_permission_changes(read_db):
    db = read_db
    await seed_workspace(db, suppliers=3)
    policy = {"owner_id": "owner", "enabled": True, "version": 1, "operations": [], "resources": [
        {"kind": "supplier", "id": "supplier-001", "use": False, "movements": "all", "balance": True, "report": True, "print": False}]}
    await db.users.update_one({"id": "staff"}, {"$set": {"operational_balance_access": policy}})
    headers = {**HEADERS, "x-test-user": "staff"}
    query = {"group": "parties"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(db)), base_url="http://isolated") as client:
        owner = await client.get(BASE + "/directory", params=query, headers=HEADERS)
        assert owner.status_code == 202 and await settle(db) is True
        staff = await client.get(BASE + "/directory", params=query, headers=headers)
        assert staff.status_code == 202 and staff.json()["key"] != owner.json()["key"]
        assert await settle(db) is True
        result = await client.get(BASE + "/directory", params={**query, "q": "001"}, headers=headers)
        assert result.status_code == 200, result.text
        assert [item["id"] for item in result.json()["items"]] == ["supplier-001"]
        denied = await client.get(BASE + "/directory", params={**query, "q": "000"}, headers=headers)
        assert denied.status_code == 200 and denied.json()["total"] == 0
        changed = deepcopy(policy)
        changed["version"] = 2
        changed["resources"][0]["balance"] = False
        await db.users.update_one({"id": "staff"}, {"$set": {"operational_balance_access": changed}})
        assert (await client.get(BASE + "/directory", params=query, headers=headers)).status_code == 202
        await db.users.update_one({"id": "staff"}, {"$set": {"disabled": True}})
        assert (await client.get(BASE + "/directory", params=query, headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_asset_filters_keep_cash_metadata_and_never_reuse_party_rows(read_db):
    db = read_db
    await seed_workspace(db, suppliers=3, movements=16)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(db)), base_url="http://isolated") as client:
        parties = await client.get(BASE + "/directory", params={"group": "parties"}, headers=HEADERS)
        assert await settle(db) is True
        assets = await client.get(BASE + "/directory", params={"group": "assets"}, headers=HEADERS)
        assert assets.status_code == 202 and assets.json()["key"] != parties.json()["key"]
        assert await settle(db) is True
        for kind, amount, has_cash in [("bank", "999998.40", False), ("cash", "500.00", True)]:
            response = await client.get(BASE + "/directory", params={"group": "assets", "kind": kind, "page_size": 1}, headers=HEADERS)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["total"] == 1 and len(body["items"]) == 1
            assert body["items"][0]["kind"] == kind
            assert body["items"][0]["balance"]["amount"] == amount
            assert body["has_cash"] is has_cash
        for kind in ("supplier", "bank,supplier", "cash,cash"):
            response = await client.get(BASE + "/directory", params={"group": "assets", "kind": kind}, headers=HEADERS)
            assert response.status_code == 422


@pytest.mark.asyncio
async def test_directory_rejects_incomplete_saved_generation(read_db):
    db = read_db
    await seed_workspace(db, suppliers=3)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(db)), base_url="http://isolated") as client:
        response = await client.get(BASE + "/directory", params={"group": "parties"}, headers=HEADERS)
        key = response.json()["key"]
        assert await settle(db) is True
        await db[store.ROWS].delete_one({"projection_id": key, "value.id": "supplier-001"})
        result = await client.get(BASE + "/directory", params={"group": "parties", "q": "000"}, headers=HEADERS)
        assert result.status_code == 503, result.text
