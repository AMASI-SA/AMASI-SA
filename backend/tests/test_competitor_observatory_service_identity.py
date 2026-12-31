"""Synthetic identity lifecycle; no network, application secrets or real owners."""
from __future__ import annotations

import asyncio
import ast
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import socket

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from browser_security import BrowserSecurityMiddleware
from competitor_observatory.identity_routes import create_identity_router
from competitor_observatory.identity_routes import _json_body
from competitor_observatory.service_auth import (
    CAPABILITIES, IDENTITIES, IdentityService, ServiceIdentityError, native_owner_id,
)
from competitor_observatory.worker_identity import WorkerCredential


CONTROL = "/api/competitor-observatory/service-identities"
PROBE = "/api/competitor-observatory/worker/capabilities"
ORIGIN = "https://app.example"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("identity tests must not open a network connection")
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)


class Harness:
    def __init__(self):
        self.db = AsyncMongoMockClient().identity_test
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.active = {"owner-a": True, "owner-b": True}
        self.policies = {owner: {
            "owner_id": owner, "enabled": True, "policy_ref": marker * 64,
            "config_epoch": 1, "configuration_sha256": "c" * 64,
        } for owner, marker in (("owner-a", "a"), ("owner-b", "b"))}
        self.actors = {
            "owner-a": {"id": "owner-a", "role": "owner"},
            "owner-b": {"id": "owner-b", "role": "owner"},
            "staff": {"id": "staff", "role": "user", "created_by": "owner-a",
                      "web_page_access": {"owner_id": "owner-a", "grants": [{
                          "id": "intelligence.competitor_observatory", "mode": "write"}]}},
        }
        self.native_calls = 0

    async def owner_is_active(self, owner):
        return self.active.get(owner) is True

    async def policy(self, owner):
        return deepcopy(self.policies.get(owner))

    def service(self):
        return IdentityService(self.db, load_owner_policy=self.policy,
                               owner_is_active=self.owner_is_active, clock=lambda: self.now)

    async def current_user(self, request: Request):
        self.native_calls += 1
        value = request.headers.get("authorization", "")
        actor = value.removeprefix("Bearer native-") if value.startswith("Bearer native-") else None
        if actor is None:
            actor = request.cookies.get("access_token")
        if actor not in self.actors:
            raise HTTPException(401, detail={"code": "native_authentication_required"})
        return deepcopy(self.actors[actor])

    def client(self):
        app = FastAPI()
        app.add_middleware(BrowserSecurityMiddleware, trusted_origins=[ORIGIN])
        app.include_router(create_identity_router(
            self.db, self.current_user, load_owner_policy=self.policy,
            owner_is_active=self.owner_is_active,
        ), prefix="/api")
        return AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN)

    async def enroll(self, credential=None, owner="owner-a"):
        credential = credential or WorkerCredential.generate()
        result = await self.service().enroll(self.actors[owner], credential.descriptor(self.policies[owner]["policy_ref"]))
        return credential, result


@pytest.mark.asyncio
async def test_worker_local_generation_and_verifier_only_enrollment():
    h = Harness()
    credential, result = await h.enroll()
    descriptor = credential.descriptor("a" * 64)
    raw = credential.authorization()["Authorization"].removeprefix("Bearer ")
    assert set(descriptor) == {"version", "credential_id", "verifier", "policy_ref"}
    assert descriptor["verifier"] == hashlib.sha256(raw.encode()).hexdigest()
    assert all(raw not in value for value in [repr(credential)])
    records = await h.db[IDENTITIES].find({"credential_id": credential.credential_id}).to_list(10)
    assert len(records) == 1 and records[0]["verifier"] == descriptor["verifier"]
    assert all(raw not in repr(value) for value in [records, result])
    assert "verifier" not in result and "token" not in result and "owner_id" not in result
    assert result["capabilities"] == sorted(CAPABILITIES)
    assert datetime.fromisoformat(result["expires_at"]) - h.now == timedelta(days=90)
    assert await h.db.list_collection_names() == [IDENTITIES]


@pytest.mark.asyncio
async def test_missing_policy_is_default_off_without_enrollment_side_effects():
    h = Harness()
    h.policies.clear()
    credential = WorkerCredential.generate()
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().enroll(h.actors["owner-a"], credential.descriptor("a" * 64))
    assert error.value.status_code == 503
    assert error.value.code == "observatory_service_disabled"
    assert await h.db[IDENTITIES].count_documents({}) == 0


def test_worker_private_storage_round_trip_and_stdlib_only_module():
    credential = WorkerCredential.generate()
    recovered = WorkerCredential.from_private_record(credential.private_record())
    assert recovered.authorization() == credential.authorization()
    assert recovered.descriptor("a" * 64) == credential.descriptor("a" * 64)
    import competitor_observatory.worker_identity as module
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imports.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
    assert imports <= {"__future__", "dataclasses", "hashlib", "re", "secrets"}


@pytest.mark.parametrize("record", [
    {}, {"version": True, "credential_id": "a" * 32, "token": "invalid"},
    {"version": 1, "credential_id": "a" * 32, "token": "invalid", "owner_id": "owner-a"},
    {"version": 1, "credential_id": "a" * 32, "token": None},
])
def test_invalid_private_records_fail_with_constant_safe_message(record):
    with pytest.raises(ValueError) as error:
        WorkerCredential.from_private_record(record)
    assert str(error.value) == "observatory_worker_credential_invalid"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"enabled": False}, {"enabled": 1}, {"owner_id": "owner-b"}, {"config_epoch": True},
    {"config_epoch": 0}, {"config_epoch": "1"}, {"policy_ref": "invalid"},
    {"configuration_sha256": "invalid"},
])
async def test_disabled_or_invalid_policy_never_installs_an_identity(change):
    h = Harness()
    h.policies["owner-a"].update(change)
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().enroll(h.actors["owner-a"], WorkerCredential.generate().descriptor("a" * 64))
    assert error.value.status_code == 503
    assert await h.db[IDENTITIES].count_documents({}) == 0


@pytest.mark.parametrize("change", [
    {"role": "user"}, {"role": "admin"}, {"disabled": True}, {"disabled": 0},
    {"is_active": False}, {"is_active": 1}, {"deleted_at": "synthetic"},
    {"_session_client": "amasi_mobile"}, {"_mobile_actor_id": "actor"},
    {"_delegated_actor_id": "actor"}, {"delegated": True}, {"created_by": "other-owner"},
    {"_mcp_subject": "subject"}, {"_service_principal": True},
])
def test_native_owner_guard_refuses_non_native_or_disabled_authority(change):
    with pytest.raises(ServiceIdentityError) as error:
        native_owner_id({"id": "owner-a", "role": "owner", **change})
    assert error.value.code == "observatory_owner_required" and error.value.status_code == 403


def test_native_owner_identifier_does_not_introduce_a_new_regex():
    assert native_owner_id({"id": "synthetic owner:@/تجريبي", "role": "owner"}) == "synthetic owner:@/تجريبي"


def test_identity_construction_does_not_read_policy_or_initialize_storage():
    events = []
    class Collection:
        def __getattr__(self, name):
            events.append(name)
            raise AssertionError("constructor must not perform storage work")
    class Database:
        def __getitem__(self, name):
            assert name == IDENTITIES
            return Collection()
    async def forbidden(owner):
        raise AssertionError("constructor must not read owner policy")
    IdentityService(Database(), load_owner_policy=forbidden, owner_is_active=forbidden)
    assert not events


@pytest.mark.asyncio
async def test_authentication_has_fixed_capabilities_and_never_returns_an_app_user():
    h = Harness()
    credential, _ = await h.enroll()
    second_app = h.service()
    for capability in CAPABILITIES:
        principal = await second_app.authenticate(credential.authorization()["Authorization"], capability=capability)
        assert principal.owner_id == "owner-a" and principal.capabilities == CAPABILITIES
        assert principal.config_epoch == 1 and principal.policy_ref == "a" * 64
        assert not isinstance(principal, dict) and not hasattr(principal, "role")
        with pytest.raises(ServiceIdentityError) as owner_error:
            native_owner_id(principal)
        assert owner_error.value.status_code == 403
    with pytest.raises(ServiceIdentityError) as error:
        await second_app.authenticate(credential.authorization()["Authorization"], capability="orders.write")
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_invalid_bearers_and_verifier_as_bearer_are_denied():
    h = Harness()
    credential, _ = await h.enroll()
    different = WorkerCredential.generate()
    record = credential.private_record()
    wrong_secret = {**record, "token": record["token"][:-1] + ("A" if record["token"][-1] != "A" else "B")}
    values = [None, "", "Bearer app.jwt.signature", "Bearer mcp-synthetic", "Basic invalid",
              different.authorization()["Authorization"], "Bearer " + credential.descriptor("a" * 64)["verifier"],
              WorkerCredential.from_private_record(wrong_secret).authorization()["Authorization"],
              credential.authorization()["Authorization"] + "x"]
    for value in values:
        with pytest.raises(ServiceIdentityError) as error:
            await h.service().authenticate(value, capability="observatory.probe")
        assert error.value.code == "observatory_service_credential_invalid" and error.value.status_code == 401


@pytest.mark.asyncio
async def test_cross_owner_metadata_and_revoke_are_isolated_even_with_same_config():
    h = Harness()
    one, _ = await h.enroll()
    two, _ = await h.enroll(owner="owner-b")
    listing = await h.service().list_metadata(h.actors["owner-b"])
    assert [row["credential_id"] for row in listing["identities"]] == [two.credential_id]
    assert h.policies["owner-a"]["configuration_sha256"] == h.policies["owner-b"]["configuration_sha256"]
    assert listing["identities"][0]["policy_ref"] != "a" * 64
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().revoke(h.actors["owner-b"], one.credential_id)
    assert error.value.status_code == 404
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().enroll(h.actors["owner-b"], WorkerCredential.generate().descriptor("a" * 64))
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_revocation_is_immediate_across_two_service_instances_and_policy_disable():
    h = Harness()
    credential, _ = await h.enroll()
    second_app = h.service()
    h.policies["owner-a"]["enabled"] = False
    listing = await second_app.list_metadata(h.actors["owner-a"])
    assert not listing["identities"][0]["active"] and not listing["identities"][0]["current_policy"]
    result = await h.service().revoke(h.actors["owner-a"], credential.credential_id)
    assert result["revoked"] and not result["active"]
    h.policies["owner-a"]["enabled"] = True
    with pytest.raises(ServiceIdentityError) as error:
        await second_app.authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_revocation_reports_current_binding_but_never_depends_on_healthy_policy():
    h = Harness()
    credential, _ = await h.enroll()
    revoked = await h.service().revoke(h.actors["owner-a"], credential.credential_id)
    assert revoked["current_policy"] and not revoked["active"]
    credential, _ = await h.enroll()
    async def broken_policy(owner):
        raise ValueError("synthetic private policy detail")
    h.policy = broken_policy
    revoked = await h.service().revoke(h.actors["owner-a"], credential.credential_id)
    assert revoked["revoked"] and not revoked["active"] and not revoked["current_policy"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("policy_ref", "d" * 64), ("config_epoch", 2), ("configuration_sha256", "d" * 64),
])
async def test_changed_policy_binding_is_rejected_and_metadata_is_non_current(field, value):
    h = Harness()
    credential, _ = await h.enroll()
    h.policies["owner-a"][field] = value
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
    assert error.value.status_code == 401
    listing = await h.service().list_metadata(h.actors["owner-a"])
    assert not listing["identities"][0]["active"] and not listing["identities"][0]["current_policy"]


@pytest.mark.asyncio
async def test_expiry_and_owner_deactivation_are_rechecked_per_request():
    h = Harness()
    credential, _ = await h.enroll()
    h.active["owner-a"] = False
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
    assert error.value.status_code == 401
    h.active["owner-a"] = True
    h.now += timedelta(days=90)
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
    assert error.value.status_code == 401
    assert not (await h.service().list_metadata(h.actors["owner-a"]))["identities"][0]["active"]


@pytest.mark.asyncio
async def test_concurrent_enrollment_is_atomic_bounded_and_duplicate_id_conflicts():
    h = Harness()
    credentials = [WorkerCredential.generate() for _ in range(12)]
    async def enroll(credential):
        try:
            return await h.service().enroll(h.actors["owner-a"], credential.descriptor("a" * 64))
        except ServiceIdentityError as error:
            return error
    results = await asyncio.gather(*(enroll(credential) for credential in credentials))
    assert sum(isinstance(result, dict) for result in results) == 4
    assert sum(isinstance(result, ServiceIdentityError) and result.code == "observatory_service_identity_capacity"
               for result in results) == 8
    assert await h.db[IDENTITIES].count_documents({"owner_id": "owner-a"}) == 4
    installed = next(credential for credential, result in zip(credentials, results) if isinstance(result, dict))
    for owner in ("owner-a", "owner-b"):
        with pytest.raises(ServiceIdentityError) as error:
            await h.service().enroll(h.actors[owner], installed.descriptor(h.policies[owner]["policy_ref"]))
        assert error.value.code == "observatory_service_identity_conflict"


@pytest.mark.asyncio
async def test_rotation_reuses_only_expired_or_revoked_slots_and_preserves_other_owner():
    h = Harness()
    one, _ = await h.enroll()
    two, _ = await h.enroll()
    other, _ = await h.enroll(owner="owner-b")
    await h.service().revoke(h.actors["owner-a"], one.credential_id)
    for _ in range(10):
        credential, _ = await h.enroll()
        await h.service().revoke(h.actors["owner-a"], credential.credential_id)
    assert await h.db[IDENTITIES].count_documents({"owner_id": "owner-a"}) <= 4
    assert (await h.service().authenticate(two.authorization()["Authorization"], capability="observatory.probe")).owner_id == "owner-a"
    assert (await h.service().authenticate(other.authorization()["Authorization"], capability="observatory.probe")).owner_id == "owner-b"
    with pytest.raises(ServiceIdentityError):
        await h.service().authenticate(one.authorization()["Authorization"], capability="observatory.probe")
    h.now += timedelta(days=91)
    await h.enroll()
    assert await h.db[IDENTITIES].count_documents({"owner_id": "owner-a"}) <= 4


@pytest.mark.asyncio
async def test_native_jwt_and_cookie_control_flows_and_csrf_middleware():
    h = Harness()
    credential = WorkerCredential.generate()
    payload = {"descriptor": credential.descriptor("a" * 64), "confirmation": "ENROLL_OBSERVATORY_WORKER"}
    async with h.client() as client:
        assigned = await client.post(CONTROL + "/enroll", headers={"Authorization": "Bearer native-owner-a"}, json=payload)
        assert assigned.status_code == 201 and assigned.json()["active"]
        client.cookies.set("access_token", "owner-a")
        listing = await client.get(CONTROL)
        assert listing.status_code == 200 and len(listing.json()["identities"]) == 1
        blocked = await client.post(CONTROL + "/" + credential.credential_id + "/revoke",
                                    headers={"Origin": "https://untrusted.example", "Sec-Fetch-Site": "cross-site"},
                                    json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
        assert blocked.status_code == 403 and blocked.json()["detail"]["code"] == "csrf_origin_denied"
        revoked = await client.post(CONTROL + "/" + credential.credential_id + "/revoke",
                                    headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
                                    json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
        assert revoked.status_code == 200 and revoked.json()["revoked"]
    for response in (assigned, listing, revoked):
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["vary"] == "Cookie, Authorization"


@pytest.mark.asyncio
async def test_service_header_cannot_inherit_native_cookie_control_authority():
    h = Harness()
    credential, _ = await h.enroll()
    async with h.client() as client:
        client.cookies.set("access_token", "owner-a")
        for method, path, payload in [
            ("GET", CONTROL, None),
            ("POST", CONTROL + "/enroll", {"descriptor": credential.descriptor("a" * 64), "confirmation": "ENROLL_OBSERVATORY_WORKER"}),
            ("POST", CONTROL + "/" + credential.credential_id + "/revoke", {"confirmation": "REVOKE_OBSERVATORY_WORKER"}),
        ]:
            response = await client.request(method, path, headers=credential.authorization(), json=payload)
            assert response.status_code == 403 and response.json()["detail"]["code"] == "observatory_owner_required"
    assert h.native_calls == 0


@pytest.mark.asyncio
async def test_http_worker_probe_contract_no_owner_selection_or_cookie_authority():
    h = Harness()
    async with h.client() as client:
        credential = WorkerCredential.generate()
        assigned = await client.post(CONTROL + "/enroll", headers={"Authorization": "Bearer native-owner-a"},
                                     json={"descriptor": credential.descriptor("a" * 64), "confirmation": "ENROLL_OBSERVATORY_WORKER"})
        assert assigned.status_code == 201
        probe = await client.get(PROBE, headers=credential.authorization())
        assert probe.status_code == 200
        assert probe.json() == {"authenticated": True, "capabilities": sorted(CAPABILITIES), "policy_ref": "a" * 64,
                                "config_epoch": 1, "configuration_sha256": "c" * 64,
                                "expires_at": assigned.json()["expires_at"]}
        assert (await client.get(PROBE + "?owner_id=owner-b", headers=credential.authorization())).status_code == 403
        assert (await client.get(PROBE, headers={"Authorization": "Bearer native-owner-a"})).status_code == 401
        client.cookies.set("access_token", "owner-a")
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 403
        client.cookies.clear()
        assert (await client.get("http://app.example" + PROBE, headers=credential.authorization())).status_code == 400


@pytest.mark.asyncio
async def test_http_validation_and_backend_failures_never_echo_secret_values(caplog, capsys):
    h = Harness()
    credential = WorkerCredential.generate()
    raw = credential.private_record()["token"]
    payload = {"descriptor": credential.descriptor("a" * 64), "confirmation": "ENROLL_OBSERVATORY_WORKER", "token": raw}
    async with h.client() as client:
        headers = {"Authorization": "Bearer native-owner-a"}
        responses = [await client.post(CONTROL + "/enroll", headers=headers, json=payload),
                     await client.post(CONTROL + "/enroll", headers=headers, content=b'{"token":',),
                     await client.post(CONTROL + "/enroll", headers={**headers, "Content-Type": "application/json"},
                                       content=json.dumps({"token": raw, "padding": "x" * 5000})),
                     await client.post(CONTROL + "/enroll", headers=headers,
                                       json={"descriptor": {**payload["descriptor"], "token": raw},
                                             "confirmation": "ENROLL_OBSERVATORY_WORKER"})]
        assert [response.status_code for response in responses] == [422, 415, 413, 422]
        async def failing_policy(owner):
            raise ValueError(raw)
        h.policy = failing_policy
        # A fresh router uses the failing external boundary, without reflecting it.
        async with h.client() as failing_client:
            responses.append(await failing_client.post(CONTROL + "/enroll", headers=headers,
                            json={"descriptor": payload["descriptor"], "confirmation": "ENROLL_OBSERVATORY_WORKER"}))
        assert responses[-1].status_code == 503
    captured = capsys.readouterr()
    assert all(raw not in value for value in [*(response.text for response in responses), caplog.text, captured.out, captured.err])


@pytest.mark.asyncio
async def test_http_staff_cannot_enroll_and_permission_precedes_policy_access():
    h = Harness()
    calls = []
    async def no_policy_access(owner):
        calls.append(owner)
        raise AssertionError("staff authorization must precede policy access")
    h.policy = no_policy_access
    async with h.client() as client:
        response = await client.post(CONTROL + "/enroll", headers={"Authorization": "Bearer native-staff"},
                        json={"descriptor": WorkerCredential.generate().descriptor("a" * 64), "confirmation": "ENROLL_OBSERVATORY_WORKER"})
    assert response.status_code == 403 and not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"version": True}, {"active": 1}, {"config_epoch": True}, {"capabilities": ["orders.write"]},
    {"verifier": "invalid"}, {"owner_id": "owner-b"},
])
async def test_tampered_identity_record_never_creates_authority(change):
    h = Harness()
    credential, _ = await h.enroll()
    await h.db[IDENTITIES].update_one({"credential_id": credential.credential_id}, {"$set": change})
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_future_or_overlong_expiry_record_cannot_extend_credential_authority():
    h = Harness()
    credential, _ = await h.enroll()
    for change in ({"expires_at": h.now + timedelta(days=91)},
                   {"created_at": h.now + timedelta(days=1), "expires_at": h.now + timedelta(days=90)}):
        await h.db[IDENTITIES].update_one({"credential_id": credential.credential_id}, {"$set": change})
        with pytest.raises(ServiceIdentityError) as error:
            await h.service().authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
        assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_two_application_instances_compete_for_same_public_id_without_overwrite():
    h = Harness()
    credential = WorkerCredential.generate()
    async def attempt(owner):
        try:
            await h.service().enroll(h.actors[owner], credential.descriptor(h.policies[owner]["policy_ref"]))
            return True
        except ServiceIdentityError as error:
            assert error.code == "observatory_service_identity_conflict"
            return False
    assert sum(await asyncio.gather(attempt("owner-a"), attempt("owner-b"))) == 1
    assert await h.db[IDENTITIES].count_documents({"credential_id": credential.credential_id}) == 1


@pytest.mark.asyncio
async def test_backend_failure_and_commit_before_lost_ack_are_sanitized_and_bounded(caplog, capsys):
    h = Harness()
    credential = WorkerCredential.generate()
    private_marker = credential.private_record()["token"]
    delegate = h.db[IDENTITIES]

    class LostAckCollection:
        def __getattr__(self, name):
            return getattr(delegate, name)

        async def find_one_and_update(self, *args, **kwargs):
            await delegate.find_one_and_update(*args, **kwargs)
            raise OSError(private_marker)

    service = h.service()
    service._identities = LostAckCollection()
    with pytest.raises(ServiceIdentityError) as error:
        await service.enroll(h.actors["owner-a"], credential.descriptor("a" * 64))
    assert error.value.code == "observatory_service_unavailable"
    assert await delegate.count_documents({"owner_id": "owner-a"}) == 1
    listing = await h.service().list_metadata(h.actors["owner-a"])
    assert listing["identities"][0]["credential_id"] == credential.credential_id
    assert listing["identities"][0]["active"]
    with pytest.raises(ServiceIdentityError) as conflict:
        await h.service().enroll(h.actors["owner-a"], credential.descriptor("a" * 64))
    assert conflict.value.code == "observatory_service_identity_conflict"
    captured = capsys.readouterr()
    assert all(private_marker not in value for value in [str(error.value), str(conflict.value), caplog.text,
                                                        captured.out, captured.err, repr(listing)])


@pytest.mark.asyncio
async def test_index_failure_never_falls_back_to_an_unbounded_or_non_unique_write():
    h = Harness()
    service = h.service()
    class BrokenIndex:
        async def create_index(self, *args, **kwargs):
            raise PermissionError("synthetic backend detail must not be returned")
    service._identities = BrokenIndex()
    with pytest.raises(ServiceIdentityError) as error:
        await service.enroll(h.actors["owner-a"], WorkerCredential.generate().descriptor("a" * 64))
    assert str(error.value) == "observatory_service_unavailable"
    assert await h.db[IDENTITIES].count_documents({}) == 0


@pytest.mark.parametrize("flags", [
    {}, {"disabled": None}, {"is_active": None}, {"disabled": None, "is_active": None},
    {"disabled": False, "is_active": None}, {"disabled": None, "is_active": True},
])
@pytest.mark.asyncio
async def test_nullable_native_owner_flags_preserve_legacy_compatibility(flags):
    h = Harness()
    h.actors["owner-a"].update(flags)
    assert native_owner_id(h.actors["owner-a"]) == "owner-a"
    credential, assigned = await h.enroll()
    assert assigned["active"]
    h.active["owner-a"] = False
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().enroll(h.actors["owner-a"], WorkerCredential.generate().descriptor("a" * 64))
    assert error.value.status_code == 403
    with pytest.raises(ServiceIdentityError) as error:
        await h.service().authenticate(credential.authorization()["Authorization"], capability="observatory.probe")
    assert error.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("repeated", ["confirmation", "nested_version"])
async def test_repeated_json_fields_are_rejected_before_enrollment(repeated):
    h = Harness()
    descriptor = json.dumps({"version": 1, "credential_id": "e" * 32,
                             "verifier": "f" * 64, "policy_ref": "a" * 64})
    confirmation = '"confirmation":"ENROLL_OBSERVATORY_WORKER"'
    if repeated == "confirmation":
        body = '{"descriptor":' + descriptor + ',' + confirmation + ',' + confirmation + '}'
    else:
        descriptor = descriptor.replace('"version": 1', '"version":1,"version":1')
        body = '{"descriptor":' + descriptor + ',' + confirmation + '}'
    async with h.client() as client:
        response = await client.post(CONTROL + "/enroll", content=body,
                        headers={"Authorization": "Bearer native-owner-a", "Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "observatory_service_request_invalid"}}
    assert await h.db[IDENTITIES].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e309"])
async def test_json_reader_rejects_nonfinite_values_without_reflecting_input(number):
    body = ('{"payload":{"value":' + number + '}}').encode()
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": [
        (b"content-type", b"application/json")]}, receive)
    with pytest.raises(HTTPException) as error:
        await _json_body(request, {"payload"})
    assert error.value.status_code == 422
    assert error.value.detail == {"code": "observatory_service_request_invalid"}
