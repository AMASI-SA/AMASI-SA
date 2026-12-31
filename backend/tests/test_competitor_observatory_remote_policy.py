"""Synthetic owner policy, bounded input and monotonic publication contracts."""
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.config_store import (
    SETTINGS, _runtime_configuration, _web_policy, configuration_fingerprint,
    load_runtime_configuration, publish_projected_configuration, publish_runtime_configuration,
)
from competitor_observatory.policy_routes import create_policy_router
from competitor_observatory.remote_control import CONTROL, RemoteControl, policy_descriptor
from competitor_observatory.service import SOURCES, ObservatoryError
from test_competitor_observatory_config_store import private_config


def descriptor():
    private = private_config()
    return {"version": 1, "web_policy": _web_policy(private),
            "worker_config_sha256": configuration_fingerprint(private)}


@pytest.mark.parametrize("mutation", [
    {"token": "synthetic-should-not-upload"}, {"version": True},
    {"worker_config_sha256": "invalid"}, {"owner_id": "another-owner"},
])
def test_policy_descriptor_rejects_extra_credentials_identity_or_invalid_shape(mutation):
    with pytest.raises(ObservatoryError) as error:
        policy_descriptor({**descriptor(), **mutation})
    assert error.value.code == "observatory_worker_policy_invalid"


def test_policy_projection_rejects_private_execution_fields_and_preserves_digest():
    data = descriptor()
    assert policy_descriptor(data)[3] == _runtime_configuration(private_config())["_runtime_config_sha256"]
    data["web_policy"]["profiles"][0]["selectors"] = {"card": ".private"}
    with pytest.raises(ObservatoryError):
        policy_descriptor(data)


@pytest.mark.asyncio
async def test_owner_approval_default_closed_independent_references_and_history_preservation():
    db = AsyncMongoMockClient().db
    control = RemoteControl(db)
    assert (await control.describe("owner-a"))["configured"] is False
    assert await control.load_owner_policy("owner-a") is None
    await db[SOURCES].insert_one({"user_id": "owner-a", "id": "source", "definition_key": "stable",
        "active": False, "accepted_snapshots": {"old-run": "old-snapshot"}})
    a = await control.approve("owner-a", descriptor(), expected_epoch=0)
    b = await control.approve("owner-b", descriptor(), expected_epoch=0)
    assert a["enabled"] and a["config_epoch"] == 1
    assert a["configuration_sha256"] == b["configuration_sha256"]
    assert a["policy_ref"] != b["policy_ref"]
    row = await db[SOURCES].find_one({"id": "source"})
    assert row["accepted_snapshots"] == {"old-run": "old-snapshot"}
    assert row["definition_key"] == "stable" and row["active"] is False
    loaded = await load_runtime_configuration(db, "owner-a")
    assert loaded["_remote_config_epoch"] == 1
    assert loaded["_runtime_config_sha256"] == a["configuration_sha256"]
    assert "selectors" not in loaded["profiles"][0]
    with pytest.raises(ValueError, match="requires_owner_workflow"):
        await publish_runtime_configuration(db, "owner-a", private_config())


@pytest.mark.asyncio
async def test_epoch_changes_even_when_policy_returns_to_previous_digest():
    db = AsyncMongoMockClient().db
    control = RemoteControl(db)
    one = await control.approve("owner-a", descriptor(), expected_epoch=0)
    changed = deepcopy(descriptor())
    changed["web_policy"]["profiles"][0]["store_name"] = "Changed synthetic policy"
    two = await control.approve("owner-a", changed, expected_epoch=1)
    three = await control.approve("owner-a", descriptor(), expected_epoch=2)
    assert [one["config_epoch"], two["config_epoch"], three["config_epoch"]] == [1, 2, 3]
    assert one["configuration_sha256"] == three["configuration_sha256"]
    assert one["policy_ref"] != three["policy_ref"]
    with pytest.raises(ObservatoryError):
        await control.approve("owner-a", descriptor(), expected_epoch=1)


@pytest.mark.asyncio
async def test_partial_update_resumes_same_target_without_replacing_it(monkeypatch):
    db = AsyncMongoMockClient().db
    control = RemoteControl(db)
    from competitor_observatory import remote_control
    original = remote_control.publish_projected_configuration

    async def interrupted(*args, **kwargs):
        raise RuntimeError("synthetic interruption")

    monkeypatch.setattr(remote_control, "publish_projected_configuration", interrupted)
    with pytest.raises(RuntimeError):
        await control.approve("owner-a", descriptor(), expected_epoch=0)
    assert await control.load_owner_policy("owner-a") is None
    pending = await control.state("owner-a")
    assert pending["state"] == "updating"
    changed = deepcopy(descriptor())
    changed["web_policy"]["profiles"][0]["store_name"] = "Different target"
    with pytest.raises(ObservatoryError) as refused:
        await control.approve("owner-a", changed, expected_epoch=0)
    assert refused.value.code == "observatory_worker_policy_update_pending"
    monkeypatch.setattr(remote_control, "publish_projected_configuration", original)
    result = await control.approve("owner-a", descriptor(), expected_epoch=0)
    assert result["config_epoch"] == 1
    assert (await control.state("owner-a"))["last_update_id"] == pending["pending_update"]["update_id"]


@pytest.mark.asyncio
async def test_old_settings_writer_cannot_downgrade_a_new_epoch():
    db = AsyncMongoMockClient().db
    data = descriptor()
    await publish_projected_configuration(db, "owner-a", data["web_policy"], data["worker_config_sha256"],
                                           config_epoch=2, control_update_id="2" * 32)
    before = await db[SETTINGS].find_one({"user_id": "owner-a"})
    with pytest.raises(ValueError, match="superseded"):
        await publish_projected_configuration(db, "owner-a", data["web_policy"], data["worker_config_sha256"],
                                               config_epoch=1, control_update_id="1" * 32)
    assert await db[SETTINGS].find_one({"user_id": "owner-a"}) == before


def app_for(db):
    app = FastAPI()

    async def current_user(request):
        token = request.headers.get("authorization", "")
        if token == "Bearer browser-owner":
            return {"id": "owner-a", "role": "owner"}
        if token == "Bearer browser-staff":
            return {"id": "staff", "role": "staff", "created_by": "owner-a"}
        raise HTTPException(401)

    app.include_router(create_policy_router(db, current_user), prefix="/api")
    return app


@pytest.mark.asyncio
async def test_owner_policy_http_setup_uses_native_auth_and_never_echoes_bad_payload():
    db = AsyncMongoMockClient().db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(db)), base_url="https://app.example") as client:
        path = "/api/competitor-observatory/service-policy"
        assert (await client.get(path)).status_code == 401
        assert (await client.get(path, headers={"Authorization": "Bearer browser-staff"})).status_code == 403
        assert (await client.get(path, headers={"Authorization": "Bearer obsw_synthetic"})).status_code == 401
        headers = {"Authorization": "Bearer browser-owner"}
        initial = await client.get(path, headers=headers)
        assert initial.status_code == 200 and initial.json()["configured"] is False
        bad = await client.put(path, headers=headers, json={"token": "synthetic-private-value"})
        assert bad.status_code == 422 and "synthetic-private-value" not in bad.text
        approved = await client.put(path, headers=headers, json={"descriptor": descriptor(),
            "expected_epoch": 0, "confirmation": "APPROVE_OBSERVATORY_POLICY"})
        assert approved.status_code == 200
        downloaded = await client.get(path + "/descriptor", headers=headers)
        assert downloaded.status_code == 200
        assert set(downloaded.json()) == {"version", "api_origin", "policy_ref", "config_epoch", "configuration_sha256"}
        assert downloaded.headers["cache-control"] == "private, no-store"
        assert downloaded.json()["policy_ref"] == approved.json()["policy_ref"]


@pytest.mark.asyncio
async def test_policy_body_limit_and_duplicate_json_fields_are_rejected():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(AsyncMongoMockClient().db)),
                                 base_url="https://app.example") as client:
        headers = {"Authorization": "Bearer browser-owner", "Content-Type": "application/json"}
        path = "/api/competitor-observatory/service-policy"
        assert (await client.put(path, headers=headers, content=b"x" * 270000)).status_code == 413
        duplicate = await client.put(path, headers=headers, content=b'{"confirmation":1,"confirmation":2}')
        assert duplicate.status_code == 422
