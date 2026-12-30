"""The authenticated catalog preview is fixed, synthetic and read-only."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, ContractError
from marketplace_hub.readonly import CONNECTIONS
from test_marketplace_hub_routes import BASE, OWNER, OTHER_OWNER, employee, workspace
from test_marketplace_hub_proposal_routes import PROTECTED

pytestmark = pytest.mark.asyncio
PATH = f"{BASE}/catalog/preview"


async def snapshot(db):
    return {name: await db[name].find({}).sort("_id", 1).to_list(length=100)
            for name in await db.list_collection_names()}


async def test_catalog_http_comparison_cases_keep_account_business_and_stock_records_unchanged(workspace):
    _, db, client = workspace
    for name in PROTECTED:
        await db[name].insert_one({"_id": "synthetic-catalog-sentinel", "value": "unchanged"})
    await db[CONNECTIONS].insert_one({"_id": "synthetic-private-catalog-proof", "owner_id": OWNER["id"],
        "config": {"seller_id": "private-seller-do-not-publish", "secret_ref": "private-ref-do-not-publish"}})
    before = await snapshot(db)
    response = await client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    value = response.json()
    assert value["mode"] == "synthetic_catalog_preview" and value["contract_version"] == "synthetic-catalog-v1"
    assert value["synthetic"] is True and value["operational_effect"] is value["authorization_proven"] is False
    assert set(value["effects"]) == {"salla", "erp", "qoyod", "inventory", "financial"}
    assert all(type(amount) is int and amount == 0 for amount in value["effects"].values())
    assert value["can_manage"] is True and len(value["cases"]) == 5
    handover = value["noon_handover"]
    assert handover["mode"] == "synthetic_noon_handover_demo" and handover["authorization_proven"] is False
    assert len(handover["scenarios"]) == 7
    batch = next(row["preview"] for row in handover["scenarios"] if row["id"] == "batch_cost_once")
    assert batch["summary"]["transport_total"] == "10.00" and batch["summary"]["total_cost"] == "16.00"
    for row in handover["scenarios"]:
        assert row["preview"]["operational_effect"] is row["preview"]["authorization_proven"] is False
    for case in value["cases"]:
        assert {channel["channel"] for channel in case["channels"]} == set(CHANNELS)
        assert case["source"]["read_count"] == 1 and case["source"]["allocation_effect"] is False
        assert case["source_unchanged"] is case["replay"]["same_identities"] is case["replay"]["no_duplicate_drafts"] is True
        source = case["source"]
        assert source["distribution_policy_proved"] is source["observations_complete"] is True
        shared = next(row for row in source["resources"] if row["component_sku"] == "SYN-SHARED")
        assert shared["existing_offer_units"] == (9 if case["id"] in ("update", "unchanged") else 0)
        if case["id"] == "unchanged":
            assert shared["additional_offer_units"] == 0 and shared["total_offer_units"] == 9
        for channel in case["channels"]:
            assert all("quantity_exposure" in draft for draft in channel["drafts"])
    assert "private-seller-do-not-publish" not in json.dumps(value)
    assert "private-ref-do-not-publish" not in json.dumps(value)
    assert await snapshot(db) == before
    assert (await client.get(PATH)).json() == value
    assert await snapshot(db) == before


@pytest.mark.parametrize("mode", ["read", "write"])
async def test_catalog_preview_accepts_page_read_without_native_or_operational_access(workspace, mode):
    app, db, client = workspace
    app.state.actor = employee(mode)
    before = await snapshot(db)
    response = await client.get(PATH)
    assert response.status_code == 200 and response.json()["can_manage"] is (mode == "write")
    assert (await client.get(f"{BASE}/readonly/connections")).status_code == 403
    assert await snapshot(db) == before


@pytest.mark.parametrize("actor,expected", [
    (None, 401), ({}, 403),
    ({"id": "synthetic-admin", "role": "admin", "is_owner": True}, 403),
    ({"id": "synthetic-employee", "role": "employee"}, 403),
    (employee(disabled=True), 403), (employee(is_owner=True), 403),
    (employee(created_by=OTHER_OWNER["id"]), 403),
])
async def test_catalog_preview_denies_unbound_and_inactive_accounts(workspace, actor, expected):
    app, db, client = workspace
    app.state.actor = deepcopy(actor)
    before = await snapshot(db)
    assert (await client.get(PATH)).status_code == expected
    assert await snapshot(db) == before


async def test_catalog_preview_checks_owner_status_for_employee_grants(workspace):
    app, db, client = workspace
    await db.users.update_one({"id": OWNER["id"]}, {"$set": {"is_active": False}})
    app.state.actor = employee()
    assert (await client.get(PATH)).status_code == 403


@pytest.mark.parametrize("field", ["owner_id", "source", "channel", "credentials", "publish"])
async def test_catalog_preview_rejects_all_client_controls_and_provider_payloads(workspace, field):
    _, db, client = workspace
    before = await snapshot(db)
    assert (await client.get(PATH, params={field: "synthetic-rejected"})).status_code == 422
    assert (await client.request("GET", PATH, json={field: "synthetic-rejected"})).status_code == 422
    assert await snapshot(db) == before


async def test_catalog_preview_has_no_publishing_method(workspace):
    _, db, client = workspace
    before = await snapshot(db)
    assert (await client.post(PATH, json={})).status_code == 405
    assert await snapshot(db) == before


async def test_catalog_source_failure_is_sanitized_without_falling_back_to_a_different_authority(workspace, monkeypatch):
    _, db, client = workspace
    import marketplace_hub.catalog_batch as module
    def unavailable():
        raise ContractError("private-ref-do-not-publish")
    monkeypatch.setattr(module, "build_catalog_demo", unavailable)
    before = await snapshot(db)
    response = await client.get(PATH)
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "marketplace_catalog_preview_unavailable"}}
    assert await snapshot(db) == before
