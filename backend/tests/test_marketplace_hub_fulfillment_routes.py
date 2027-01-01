"""Authenticated fixed fulfillment previews never mutate account or business data."""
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
PATH = f"{BASE}/fulfillment/preview"


async def snapshot(db):
    return {name: await db[name].find({}).sort("_id", 1).to_list(length=100)
            for name in await db.list_collection_names()}


async def test_fulfillment_http_fixed_preview_covers_shipping_returns_and_settlement_without_any_db_mutation(workspace):
    _, db, client = workspace
    for collection in PROTECTED:
        await db[collection].insert_one({"_id": "synthetic-fulfillment-sentinel", "amount": "must-not-change"})
    await db[CONNECTIONS].insert_one({"_id": "synthetic-private-proof", "owner_id": OWNER["id"],
        "config": {"seller_id": "synthetic-private-existing-seller", "secret_ref": "synthetic-private-reference"},
        "readiness": {"state": "existing-evidence-must-not-change"}})
    before = await snapshot(db)
    response = await client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    result = response.json()
    assert result["mode"] == "synthetic_fulfillment_preview" and result["synthetic"] is True
    assert result["operational_effect"] is result["authorization_proven"] is False
    assert result["can_manage"] is True
    assert set(result["effects"]) == {"salla", "erp", "qoyod", "inventory", "financial"}
    assert all(type(value) is int and value == 0 for value in result["effects"].values())
    assert {"merchant_drop_off", "merchant_pickup_cod", "platform_fulfilled", "shipping_unknown",
            "partial_return", "settlement_duplicate", "settlement_conflict"} <= {row["id"] for row in result["scenarios"]}
    assert {row["channel"] for row in result["scenarios"]} == set(CHANNELS)
    assert result["release_blockers"] and result["paths"]
    encoded = json.dumps(result)
    assert "synthetic-private-existing-seller" not in encoded and "synthetic-private-reference" not in encoded
    assert await snapshot(db) == before
    repeated = await client.get(PATH)
    assert repeated.status_code == 200 and repeated.json() == result
    assert await snapshot(db) == before


@pytest.mark.parametrize("mode", ["read", "write"])
async def test_fulfillment_preview_accepts_bound_page_read_grants_without_authorizing_native_reads(workspace, mode):
    app, db, client = workspace
    app.state.actor = employee(mode)
    before = await snapshot(db)
    response = await client.get(PATH)
    assert response.status_code == 200
    assert response.json()["can_manage"] is (mode == "write")
    assert (await client.get(f"{BASE}/readonly/connections")).status_code == 403
    assert await snapshot(db) == before


@pytest.mark.parametrize("actor,expected", [
    (None, 401), ({}, 403),
    ({"id": "synthetic-admin", "role": "admin", "is_owner": True}, 403),
    ({"id": "synthetic-employee", "role": "employee"}, 403),
    (employee(disabled=True), 403), (employee(is_owner=True), 403),
    (employee(created_by=OTHER_OWNER["id"]), 403),
])
async def test_fulfillment_preview_does_not_accept_unbound_or_inactive_identities(workspace, actor, expected):
    app, db, client = workspace
    app.state.actor = deepcopy(actor)
    before = await snapshot(db)
    assert (await client.get(PATH)).status_code == expected
    assert await snapshot(db) == before


async def test_fulfillment_preview_denies_employee_of_disabled_owner(workspace):
    app, db, client = workspace
    await db.users.update_one({"id": OWNER["id"]}, {"$set": {"disabled": True}})
    app.state.actor = employee()
    assert (await client.get(PATH)).status_code == 403


@pytest.mark.parametrize("payload", ["owner_id", "channel", "credentials", "enabled", "shipping_fee"])
async def test_fulfillment_fixed_preview_rejects_any_client_selected_input(workspace, payload):
    _, db, client = workspace
    before = await snapshot(db)
    assert (await client.get(PATH, params={payload: "synthetic-rejected"})).status_code == 422
    assert (await client.request("GET", PATH, json={payload: "synthetic-rejected"})).status_code == 422
    assert await snapshot(db) == before


async def test_fulfillment_preview_exposes_no_mutating_method(workspace):
    _, db, client = workspace
    before = await snapshot(db)
    assert (await client.post(PATH, json={})).status_code == 405
    assert await snapshot(db) == before


async def test_fulfillment_fixture_failure_is_sanitized_without_operational_fallback(workspace, monkeypatch):
    _, db, client = workspace
    import marketplace_hub.fulfillment as module
    def unavailable():
        raise ContractError("synthetic-private-reference-must-not-leak")
    monkeypatch.setattr(module, "build_fulfillment_demo", unavailable)
    before = await snapshot(db)
    response = await client.get(PATH)
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "marketplace_fulfillment_preview_unavailable"}}
    assert await snapshot(db) == before
