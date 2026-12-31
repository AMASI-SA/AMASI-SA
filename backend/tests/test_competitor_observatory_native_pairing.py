"""Actual native JWT/session + browser-CSRF boundary on synthetic ASGI/MongoMock.

This mounts the real policy/identity routers, auth parser and security middleware.
It does not import Main server.py, read dotenv/private operator configuration,
create a real Mongo client, serve TLS, or qualify the production router mount.
"""
from copy import deepcopy
from datetime import datetime, timezone
import socket

import mongomock
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI, Request
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient, AsyncMongoMockCollection

import auth
from browser_security import BrowserSecurityMiddleware
from competitor_observatory.config_store import SETTINGS
from competitor_observatory.identity_routes import create_identity_router
from competitor_observatory.permissions import PAGE_ID, observation_scope
from competitor_observatory.policy_routes import create_policy_router
from competitor_observatory.remote_control import CONTROL, RemoteControl
from competitor_observatory.service_auth import CAPABILITIES, IDENTITIES
from competitor_observatory.worker_identity import WorkerCredential
from review_session_fence import SESSIONS, ensure_review_session_storage


ORIGIN = "https://observatory-app.example"
BASE = "/api/competitor-observatory"
POLICY = BASE + "/service-policy"
IDENTITY = BASE + "/service-identities"
PROBE = BASE + "/worker/capabilities"
NATIVE_PROBE = BASE + "/sources"
TEST_JWT_SECRET = "synthetic-observatory-native-pairing-only-signing-key"


def policy_descriptor():
    return {"version": 1, "worker_config_sha256": "f" * 64, "web_policy": {
        "version": 1, "timezone": "Asia/Riyadh", "schedule_times": ["15:00", "23:00"],
        "profiles": [{"id": "synthetic", "host": "catalog.example", "store_name": "Synthetic store",
            "allowed_hosts": ["catalog.example"], "list_paths": [r"/products"],
            "sources": [{"url": "https://catalog.example/products", "scope": "Synthetic list",
                         "sort": "best_selling"}]}],
    }}


class SessionCollection:
    """Normalize MongoMock's synchronous with_options return to Motor's API.

    Session logic, index definitions and predicates remain actual application
    code. MongoMock cannot qualify majority/journal persistence or a replica set.
    """

    def __init__(self, database, collection):
        self.database, self.collection = database, collection

    def with_options(self, **options):
        return AsyncMongoMockCollection(self.database, self.collection.with_options(**options))

    def __getattr__(self, name):
        return getattr(self.collection, name)


class PairingDatabase:
    def __init__(self, database):
        self.database = database

    def __getitem__(self, name):
        collection = self.database[name]
        return SessionCollection(self.database, collection) if name == SESSIONS else collection

    def __getattr__(self, name):
        return getattr(self.database, name)


class NativePairingHarness:
    def __init__(self):
        self.mongo = AsyncMongoMockClient(tz_aware=True)
        self.db = PairingDatabase(self.mongo.observatory_native_pairing_test)
        self.native_calls = 0
        self.control = RemoteControl(self.db)
        self.users = {
            "owner-a": {"id": "owner-a", "role": "owner"},
            "owner-b": {"id": "owner-b", "role": "owner"},
            "staff": {"id": "staff", "role": "employee", "created_by": "owner-a", "web_page_access": {
                "owner_id": "owner-a", "revision": 1, "grants": [{"id": PAGE_ID, "mode": "write"}]}},
            "legacy-staff": {"id": "legacy-staff", "role": "employee", "created_by": "owner-a"},
            "delegated": {"id": "delegated", "role": "owner", "delegated": True},
            "delegated-actor": {"id": "delegated-actor", "role": "owner", "_delegated_actor_id": "staff"},
            "foreign-created-owner": {"id": "foreign-created-owner", "role": "owner", "created_by": "owner-a"},
            "disabled": {"id": "disabled", "role": "owner", "disabled": True},
            "inactive": {"id": "inactive", "role": "owner", "is_active": False},
            "deleted": {"id": "deleted", "role": "owner", "deleted_at": "2026-01-01T00:00:00Z"},
        }
        for user in self.users.values():
            user.setdefault("disabled", False)
            user.setdefault("is_active", True)
            user["email"] = user["id"] + "@synthetic.invalid"
        self.app = FastAPI()
        self.app.add_middleware(BrowserSecurityMiddleware, trusted_origins=[ORIGIN])

        async def native_user(request: Request):
            self.native_calls += 1
            return await auth.get_current_user_from_db(request, self.db)

        async def owner_is_active(owner):
            row = await self.db.users.find_one({"id": owner, "role": "owner"})
            return bool(row) and not auth.account_is_disabled(row)

        self.app.include_router(create_policy_router(self.db, native_user, public_origin=ORIGIN), prefix="/api")
        self.app.include_router(create_identity_router(
            self.db, native_user, load_owner_policy=self.control.load_owner_policy,
            owner_is_active=owner_is_active,
        ), prefix="/api")

        @self.app.get(NATIVE_PROBE)
        async def ordinary_native_permission_probe(user=Depends(native_user)):
            # Synthetic read endpoint; both admission helpers are actual application code.
            return {"authenticated": True, "actor_id": user["id"],
                    "owner_id": await observation_scope(self.db, user),
                    "native_family": user.get("_review_session") is not None,
                    "session_client": user.get("_session_client")}

    async def seed(self):
        await self.db.users.insert_many(deepcopy(list(self.users.values())))
        await ensure_review_session_storage(self.db)
        self.issued = {}
        for owner in ("owner-a", "owner-b"):
            access, _refresh = await auth.issue_authenticated_tokens(
                self.db, self.users[owner], mfa_verified=True,
            )
            self.issued[owner] = access

    def headers(self, mode="jwt", owner="owner-a", *, token=None):
        if token is None:
            token = auth.create_access_token(owner, self.users[owner]["email"], mfa_verified=True) \
                if mode == "legacy-jwt" else self.issued[owner]
        headers = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
        headers["Cookie" if mode == "cookie" else "Authorization"] = \
            "access_token=" + token if mode == "cookie" else "Bearer " + token
        return headers

    def client(self):
        return AsyncClient(transport=ASGITransport(app=self.app), base_url=ORIGIN)

    async def approve(self, client, headers=None):
        response = await client.put(POLICY, headers=headers or self.headers(), json={
            "descriptor": policy_descriptor(), "expected_epoch": 0,
            "confirmation": "APPROVE_OBSERVATORY_POLICY",
        })
        assert response.status_code == 200, response.text
        assert response.json()["configured"] is True and response.json()["enabled"] is True
        return response.json()

    async def enroll(self, client, policy, headers=None):
        credential = WorkerCredential.generate()
        response = await client.post(IDENTITY + "/enroll", headers=headers or self.headers(), json={
            "descriptor": credential.descriptor(policy["policy_ref"]),
            "confirmation": "ENROLL_OBSERVATORY_WORKER",
        })
        assert response.status_code == 201, response.text
        return credential, response

    async def snapshot(self):
        rows = {}
        for name in sorted(await self.db.list_collection_names()):
            values = await self.db[name].find({}).sort("_id", 1).to_list(None)
            if values:
                rows[name] = values
        return rows


@pytest_asyncio.fixture
async def native_pairing(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    for variable in ("MONGO_URL", "MONGODB_URI", "DATABASE_URL", "COMPETITOR_OBSERVATORY_CONFIG",
                     "COMPETITOR_OBSERVATORY_TEST_MONGO_URL"):
        monkeypatch.delenv(variable, raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("native pairing tests must use ASGI and MongoMock only")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    # MongoMock's TTL clock otherwise calls deprecated datetime.utcnow on 3.12+.
    # Retain its expected naive UTC clock without filtering application warnings.
    monkeypatch.setattr(mongomock, "utcnow", lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    harness = NativePairingHarness()
    await harness.seed()
    try:
        yield harness
    finally:
        harness.mongo.close()


def assert_private_browser_response(response):
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie, Authorization"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["strict-transport-security"].startswith("max-age=31536000")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["jwt", "cookie", "legacy-jwt"])
async def test_real_native_owner_approval_download_enrollment_and_dedicated_probe(native_pairing, mode):
    h = native_pairing
    headers = h.headers(mode)
    async with h.client() as client:
        initial = await client.get(POLICY, headers=headers)
        assert initial.status_code == 200 and initial.json()["configured"] is False
        assert await h.db[IDENTITIES].count_documents({}) == 0
        assert await h.db[CONTROL].count_documents({}) == 0
        native = await client.get(NATIVE_PROBE, headers=headers)
        assert native.status_code == 200
        assert native.json() == {"authenticated": True, "actor_id": "owner-a", "owner_id": "owner-a",
                                 "native_family": mode != "legacy-jwt", "session_client": None}
        assert await h.db[SESSIONS].count_documents({"actor_id": "owner-a", "state": "active"}) == 1
        approved = await h.approve(client, headers)
        downloaded = await client.get(POLICY + "/descriptor", headers=headers)
        assert downloaded.status_code == 200
        assert downloaded.json() == {"version": 1, "api_origin": ORIGIN,
            **{key: approved[key] for key in ("policy_ref", "config_epoch", "configuration_sha256")}}
        assert "attachment" in downloaded.headers["content-disposition"]
        assert_private_browser_response(downloaded)
        credential, enrolled = await h.enroll(client, approved, headers)
        assert_private_browser_response(enrolled)
        assert enrolled.json()["active"] is True
        assert not {"token", "verifier", "owner_id"} & set(enrolled.json())
        raw = credential.authorization()["Authorization"].removeprefix("Bearer ")
        for response in (initial, downloaded, enrolled):
            assert raw not in response.text and TEST_JWT_SECRET not in response.text
        stored = await h.db[IDENTITIES].find_one({"credential_id": credential.credential_id})
        assert stored["owner_id"] == "owner-a"
        assert stored["verifier"] == credential.descriptor(approved["policy_ref"])["verifier"]
        assert raw not in repr(stored)
        probe = await client.get(PROBE, headers=credential.authorization())
        assert probe.status_code == 200 and probe.json()["authenticated"] is True
        assert probe.json()["capabilities"] == sorted(CAPABILITIES)
        assert all(probe.json()[key] == approved[key] for key in ("policy_ref", "config_epoch", "configuration_sha256"))
        assert_private_browser_response(probe)

        # This goes through the real native JWT decoder, not a test denial stub.
        calls = h.native_calls
        native_with_worker = await client.get(NATIVE_PROBE, headers=credential.authorization())
        assert native_with_worker.status_code == 401 and h.native_calls == calls + 1
        assert (await client.get(PROBE, headers=headers)).status_code in {401, 403}
        revoked = await client.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=headers,
                                    json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
        assert revoked.status_code == 200 and revoked.json()["revoked"] is True
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 401
        assert set(await h.db.list_collection_names()) <= {"users", SESSIONS, CONTROL, SETTINGS, IDENTITIES}


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
async def test_dedicated_bearer_never_inherits_owner_cookie_for_pairing_controls(native_pairing, scheme):
    h = native_pairing
    async with h.client() as client:
        approved = await h.approve(client)
        credential, _ = await h.enroll(client, approved)
        headers = {**h.headers("cookie"), "Authorization": scheme + " " + credential.authorization()["Authorization"][7:]}
        before = await h.snapshot()
        calls = h.native_calls
        changed = await client.put(POLICY, headers=headers, json={"descriptor": policy_descriptor(),
            "expected_epoch": 1, "confirmation": "APPROVE_OBSERVATORY_POLICY"})
        enrolled = await client.post(IDENTITY + "/enroll", headers=headers, json={
            "descriptor": WorkerCredential.generate().descriptor(approved["policy_ref"]),
            "confirmation": "ENROLL_OBSERVATORY_WORKER"})
        revoked = await client.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=headers,
                                   json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
        assert changed.status_code == 401
        assert enrolled.status_code == revoked.status_code == 403
        assert h.native_calls == calls
        assert await h.snapshot() == before
        if scheme == "Bearer":
            native = await client.get(NATIVE_PROBE, headers=headers)
            assert native.status_code == 401 and h.native_calls == calls + 1
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 200


DENIED_ACTORS = [
    ("staff", None, True, 403), ("legacy-staff", None, True, 403),
    ("owner-a", "amasi_mobile", True, 403), ("delegated", None, True, 403),
    ("delegated-actor", None, True, 403), ("foreign-created-owner", None, True, 403),
    ("disabled", None, True, 401), ("inactive", None, True, 401),
    ("deleted", None, True, 401), ("owner-a", None, False, 401),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["jwt", "cookie"])
@pytest.mark.parametrize("actor,client_type,mfa,status", DENIED_ACTORS,
    ids=["managed-staff-write-grant", "legacy-staff", "signed-mobile-owner", "delegated-owner",
         "delegated-actor", "foreign-created-owner", "disabled", "inactive", "deleted", "owner-without-mfa"])
async def test_actual_native_auth_denies_non_owner_web_authority_before_pairing_writes(
        native_pairing, mode, actor, client_type, mfa, status):
    h = native_pairing
    token = auth.create_access_token(actor, h.users[actor]["email"], mfa_verified=mfa, client_type=client_type)
    headers = h.headers(mode, token=token)
    async with h.client() as client:
        approved = await h.approve(client)
        credential, _ = await h.enroll(client, approved)
        if actor == "staff":
            normal = await client.get(NATIVE_PROBE, headers=headers)
            assert normal.status_code == 200
            assert normal.json()["actor_id"] == "staff" and normal.json()["owner_id"] == "owner-a"
        if client_type:
            normal = await client.get(NATIVE_PROBE, headers=headers)
            assert normal.status_code == 200 and normal.json()["session_client"] == "amasi_mobile"
        before = await h.snapshot()
        responses = [
            await client.get(POLICY, headers=headers),
            await client.get(POLICY + "/descriptor", headers=headers),
            await client.put(POLICY, headers=headers, json={"descriptor": policy_descriptor(),
                "expected_epoch": 1, "confirmation": "APPROVE_OBSERVATORY_POLICY"}),
            await client.get(IDENTITY, headers=headers),
            await client.post(IDENTITY + "/enroll", headers=headers, json={
                "descriptor": WorkerCredential.generate().descriptor(approved["policy_ref"]),
                "confirmation": "ENROLL_OBSERVATORY_WORKER"}),
            await client.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=headers,
                              json={"confirmation": "REVOKE_OBSERVATORY_WORKER"}),
        ]
        assert [response.status_code for response in responses] == [status] * len(responses)
        assert await h.snapshot() == before
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["jwt", "cookie"])
async def test_actual_native_login_family_revocation_blocks_policy_and_enrollment(native_pairing, mode):
    h = native_pairing
    async with h.client() as client:
        approved = await h.approve(client)
        session = await h.db[SESSIONS].find_one({"actor_id": "owner-a", "state": "active"})
        assert session is not None
        await h.db[SESSIONS].update_one({"_id": session["_id"]}, {"$set": {"state": "revoked"}})
        before = await h.snapshot()
        headers = h.headers(mode)
        responses = [await client.get(NATIVE_PROBE, headers=headers), await client.get(POLICY, headers=headers),
            await client.put(POLICY, headers=headers, json={"descriptor": policy_descriptor(),
                "expected_epoch": 1, "confirmation": "APPROVE_OBSERVATORY_POLICY"}),
            await client.post(IDENTITY + "/enroll", headers=headers, json={
                "descriptor": WorkerCredential.generate().descriptor(approved["policy_ref"]),
                "confirmation": "ENROLL_OBSERVATORY_WORKER"})]
        assert [response.status_code for response in responses] == [401] * len(responses)
        assert all(response.json()["detail"]["code"] == "review_session_revoked" for response in responses)
        assert await h.snapshot() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["https://untrusted.example", None], ids=["untrusted-origin", "cross-site-without-origin"])
async def test_real_browser_middleware_denies_cross_origin_cookie_pairing_mutations(native_pairing, origin):
    h = native_pairing
    async with h.client() as client:
        approved = await h.approve(client)
        credential, _ = await h.enroll(client, approved)
        headers = {**h.headers("cookie"), "Sec-Fetch-Site": "cross-site"}
        if origin is None:
            headers.pop("Origin")
        else:
            headers["Origin"] = origin
        before = await h.snapshot()
        calls = h.native_calls
        responses = [
            await client.put(POLICY, headers=headers, json={"descriptor": policy_descriptor(),
                "expected_epoch": 1, "confirmation": "APPROVE_OBSERVATORY_POLICY"}),
            await client.post(IDENTITY + "/enroll", headers=headers, json={
                "descriptor": WorkerCredential.generate().descriptor(approved["policy_ref"]),
                "confirmation": "ENROLL_OBSERVATORY_WORKER"}),
            await client.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=headers,
                              json={"confirmation": "REVOKE_OBSERVATORY_WORKER"}),
        ]
        assert [response.status_code for response in responses] == [403] * len(responses)
        assert all(response.json()["detail"]["code"] == "csrf_origin_denied" for response in responses)
        assert h.native_calls == calls
        assert await h.snapshot() == before
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 200


@pytest.mark.asyncio
async def test_distinct_real_native_owners_cannot_reuse_or_revoke_each_others_pairing(native_pairing):
    h = native_pairing
    async with h.client() as client:
        a = await h.approve(client)
        b = await h.approve(client, h.headers(owner="owner-b"))
        assert a["configuration_sha256"] == b["configuration_sha256"]
        assert a["policy_ref"] != b["policy_ref"]
        credential, _ = await h.enroll(client, a)
        before = await h.snapshot()
        b_headers = h.headers(owner="owner-b")
        metadata = await client.get(IDENTITY, headers=b_headers)
        assert metadata.status_code == 200 and metadata.json()["identities"] == []
        imported = await client.post(IDENTITY + "/enroll", headers=b_headers, json={
            "descriptor": credential.descriptor(a["policy_ref"]), "confirmation": "ENROLL_OBSERVATORY_WORKER"})
        revoked = await client.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=b_headers,
                                   json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
        assert imported.status_code == 409 and revoked.status_code == 404
        assert await h.snapshot() == before
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 200


@pytest.mark.asyncio
async def test_disabling_the_native_owner_invalidates_existing_dedicated_probe(native_pairing):
    h = native_pairing
    async with h.client() as client:
        approved = await h.approve(client)
        credential, _ = await h.enroll(client, approved)
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 200
        await h.db.users.update_one({"id": "owner-a"}, {"$set": {"disabled": True}})
        before = await h.snapshot()
        assert (await client.get(POLICY, headers=h.headers())).status_code == 401
        assert (await client.get(PROBE, headers=credential.authorization())).status_code == 401
        assert await h.snapshot() == before
