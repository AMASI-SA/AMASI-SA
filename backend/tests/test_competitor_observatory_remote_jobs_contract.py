"""Transport rejection and source identity regressions; no network/database fallback.

These small ASGI/MongoMock tests qualify the HTTP boundary, not transactional
publication. The separate loopback HTTPS/real-Mongo suite qualifies that engine.
"""
import ast
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.remote_control import CONTROL
from competitor_observatory.remote_jobs import RemoteJobs
from competitor_observatory.service import ObservatoryError, ObservatoryService, _clean
from competitor_observatory.service_auth import IdentityService
from competitor_observatory.service_routes import create_worker_router
from competitor_observatory.worker_identity import WorkerCredential


@pytest_asyncio.fixture
async def boundary(monkeypatch):
    db = AsyncMongoMockClient().get_database("synthetic_boundary")
    policy = {"owner_id": "owner-a", "enabled": True, "policy_ref": "b" * 64,
              "config_epoch": 1, "configuration_sha256": "c" * 64}
    async def load(owner):
        return policy if owner == "owner-a" else None
    async def active(owner):
        return owner == "owner-a"
    credential = WorkerCredential.generate()
    identities = IdentityService(db, load_owner_policy=load, owner_is_active=active)
    await identities.enroll({"id": "owner-a", "role": "owner"}, credential.descriptor(policy["policy_ref"]))
    seen = []
    async def claimed(self, principal, kind, key):
        seen.append((principal.owner_id, kind, key))
        return None
    monkeypatch.setattr(RemoteJobs, "claim", claimed)
    app = FastAPI()
    app.include_router(create_worker_router(db, load_owner_policy=load, owner_is_active=active), prefix="/api")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://app.example") as client:
        yield client, credential.authorization(), seen


@pytest.mark.asyncio
async def test_server_identity_selects_owner_and_claim_never_accepts_a_selector(boundary):
    client, authorization, seen = boundary
    headers = {**authorization, "Idempotency-Key": "retry_1"}
    body = {"kind": "preview", "configuration_sha256": "c" * 64}
    response = await client.post("/api/competitor-observatory/worker/claims", headers=headers, json=body)
    assert response.status_code == 204
    assert response.headers["cache-control"] == "private, no-store"
    assert seen == [("owner-a", "preview", "retry_1")]
    for selector in ("owner_id", "user_id", "url", "query", "collection", "program"):
        denied = await client.post("/api/competitor-observatory/worker/claims", headers=headers,
                                   json={**body, selector: "untrusted"})
        assert denied.status_code == 422
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [None, [], {}, 1, True, "mutation", "admin"])
async def test_malformed_or_privileged_task_kind_is_rejected_before_dispatch(boundary, kind):
    client, authorization, seen = boundary
    response = await client.post("/api/competitor-observatory/worker/claims",
        headers={**authorization, "Idempotency-Key": "retry_1"},
        json={"kind": kind, "configuration_sha256": "c" * 64})
    assert response.status_code == 422
    assert not seen


@pytest.mark.asyncio
async def test_worker_authority_rejects_cookie_query_native_bearer_and_duplicate_headers(boundary):
    client, authorization, seen = boundary
    path = "/api/competitor-observatory/worker/claims"
    body = {"kind": "preview", "configuration_sha256": "c" * 64}
    headers = {**authorization, "Idempotency-Key": "retry_1"}
    assert (await client.post(path, headers={**headers, "Cookie": "session=native"}, json=body)).status_code == 403
    assert (await client.post(path + "?owner_id=owner-a", headers=headers, json=body)).status_code == 403
    assert (await client.post(path, headers={"Authorization": "Bearer synthetic-native-jwt",
                                           "Idempotency-Key": "retry_1"}, json=body)).status_code == 401
    assert (await client.post(path, headers=[*headers.items(), ("Authorization", "Bearer duplicate")], json=body)).status_code == 401
    assert not seen


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [
    '{"kind":"preview","kind":"collection","configuration_sha256":"' + "c" * 64 + '"}',
    '{"kind":1e999,"configuration_sha256":"' + "c" * 64 + '"}',
    '{"kind":NaN,"configuration_sha256":"' + "c" * 64 + '"}',
])
async def test_ambiguous_or_nonfinite_json_never_reaches_dispatch(boundary, raw):
    client, authorization, seen = boundary
    response = await client.post("/api/competitor-observatory/worker/claims",
        headers={**authorization, "Idempotency-Key": "retry_1", "Content-Type": "application/json"}, content=raw)
    assert response.status_code == 422
    assert not seen


class Previewer:
    def __init__(self):
        self.values = ["category-a"]

    async def preview_source(self, url, config):
        return {"supported": True, "url": url, "profile_id": "fixture", "store_name": "Synthetic",
                "scope": "Synthetic list", "scope_kind": "category", "source_values": self.values,
                "sort": "best_selling", "sort_verified": True}


@pytest.mark.asyncio
async def test_observed_scope_pins_change_definition_and_runs_capture_source_revision():
    db, previewer = AsyncMongoMockClient().get_database("scope_pins"), Previewer()
    service = ObservatoryService(db, previewer, {"version": 1, "profiles": [],
        "timezone": "Asia/Riyadh", "schedule_times": []})
    first = await service.save_source("owner", {"url": "https://catalog.example/category/all"})
    run = await service.queue_run("owner", first["id"], "one")
    assert run["source_revision"] == first["revision"] == 1
    assert first["source_values"] == ["category-a"]
    previewer.values = ["category-b"]
    second = await service.save_source("owner", {"url": first["url"]}, first["id"])
    assert second["definition_key"] != first["definition_key"]
    assert second["source_values"] == ["category-b"]
    paused = await service.save_source("owner", {"enabled": False}, first["id"])
    assert paused["revision"] == 3
    assert paused["definition_key"] == second["definition_key"]


def test_native_serialization_hides_remote_execution_and_receipt_fences():
    row = {"_id": "opaque", "id": "public", "remote_lease_token": "lease", "remote_receipt": {},
           "remote_configuration_sha256": "hash", "creation_write_token": "write",
           "accepted_snapshots": {}, "lock": {"token": "private"}, "source_values": ["category-a"]}
    assert _clean(row) == {"id": "public", "source_values": ["category-a"]}


@pytest.mark.asyncio
async def test_legacy_local_collector_cannot_run_for_an_https_controlled_owner():
    db = AsyncMongoMockClient().get_database("no_local_fallback")
    from competitor_observatory.remote_control import control_id
    await db[CONTROL].insert_one({"_id": control_id("owner"), "owner_id": "owner"})
    service = ObservatoryService(db, config={"version": 1, "profiles": [],
        "timezone": "Asia/Riyadh", "schedule_times": []})
    with pytest.raises(ObservatoryError, match="observatory_https_worker_required"):
        await service.process_run("owner", "run")


def test_actual_main_mount_uses_same_scoped_factories_and_owner_callbacks():
    source = Path(__file__).resolve().parents[1] / "server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    mounts = {node.args[0].func.id: node.args[0] for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "include_router"
        and node.args and isinstance(node.args[0], ast.Call) and isinstance(node.args[0].func, ast.Name)}
    for factory in ("create_identity_router", "create_worker_router"):
        assert factory in mounts
        assert {key.arg for key in mounts[factory].keywords} == {"load_owner_policy", "owner_is_active"}
    assert "create_policy_router" in mounts
