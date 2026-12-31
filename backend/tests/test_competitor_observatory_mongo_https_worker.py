"""Verified local HTTPS, two actual route apps and an explicitly isolated Mongo RS.

Main's current_user body, its DB adapter, diagnostics, browser permissions/CSRF,
worker transport, queue, publication and Mongo transactions are actual code.
Only merchant observation facts are synthetic. This does not boot server.py,
consult dotenv, contact a shop, or qualify a Main deployment. A missing explicit
test Mongo is a skip that the CI zero-skip gate rejects.
"""
from __future__ import annotations

import asyncio
import ast
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import FastAPI, Request
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo.uri_parser import parse_uri

import auth
from browser_security import BrowserSecurityMiddleware
from observability_middleware import DiagnosticsMiddleware
from review_acceptance_config_guard import AcceptanceConfigDatabase
from competitor_observatory.config_store import load_runtime_configuration
from competitor_observatory.https_worker import (
    HTTPSWorkerClient, WorkerApproval, WorkerTransportError, configuration_descriptor,
)
from competitor_observatory.identity_routes import create_identity_router
from competitor_observatory.permissions import PAGE_ID
from competitor_observatory.policy_routes import create_policy_router
from competitor_observatory.remote_control import CONTROL, RemoteControl, control_id
from competitor_observatory.remote_jobs import RemoteJobs
from competitor_observatory.preview_queue import SLOTS as PREVIEW_SLOTS, WORKERS as PREVIEW_PERMITS
from competitor_observatory.routes import make_observatory_router
from competitor_observatory.service import ALERTS, RUNS, SNAPSHOTS, SOURCES
from competitor_observatory.service_auth import IDENTITIES
from competitor_observatory.worker_identity import WorkerCredential
from review_session_fence import ensure_review_session_storage
from tests.test_competitor_observatory_remote_validation import CONFIG, SOURCE, capture


BASE = "/api/competitor-observatory"
POLICY = BASE + "/service-policy"
IDENTITY = BASE + "/service-identities"
TEST_SECRET = "synthetic-local-https-observatory-owner-session-key"
URL = SOURCE["url"]


def main_current_user(db):
    """Compile only the trusted Main dependency, without its module/startup.

    The native bridge import and signed review-session copy remain Main's exact
    body. Its tracking-only branch is outside this observatory route fixture.
    """
    path = Path(__file__).resolve().parents[1] / "server.py"
    parsed = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    definitions = [node for node in parsed.body
                   if isinstance(node, ast.AsyncFunctionDef) and node.name == "current_user"]
    assert len(definitions) == 1 and not definitions[0].decorator_list
    isolated = ast.Module(body=[definitions[0]], type_ignores=[])
    namespace = {"Request": Request, "db": db,
                 "get_current_user_from_db": auth.get_current_user_from_db}
    exec(compile(ast.fix_missing_locations(isolated), str(path), "exec", dont_inherit=True), namespace)
    return namespace["current_user"]


def worker_config():
    config = deepcopy(CONFIG)
    config["profiles"][0]["sources"] = [{"url": URL, "scope": "Synthetic all products", "sort": "best_selling"}]
    return config


def observation(kind="collection", *, changed=False):
    result = capture(count=35)
    for product in result["products"]:
        product.update(price=109 if changed else 99, currency="SAR", availability="available",
                       rating=4.5, rating_count=10)
    facts = result["evidence"]["observation_facts"]
    if changed:
        result["products"].reverse()
        for rank, product in enumerate(result["products"], 1):
            product["rank"] = rank
        ids = [product["product_id"] for product in result["products"]]
        facts["dom_ids"] = facts["live_dom_ids"] = ids
        for index, page in enumerate(facts["pages"]):
            page["product_ids"] = ids[index * 20:(index + 1) * 20]
            page["count"] = len(page["product_ids"])
    if kind == "preview":
        result["sample"] = result.pop("products")[:6]
        result.update(profile_id="fixture", scope="Synthetic all products", scope_kind="global",
                      sort="best_selling", suggested_sources=[])
        facts["pages"] = facts["pages"][:1]
        facts["dom_ids"] = facts["live_dom_ids"] = facts["dom_ids"][:20]
        for state in facts["states"]:
            state.update(count=20, more=True, terminal=False, has_more=True)
        facts["end_reason"] = "preview_only"
    return result


def category_observation(url, *, preview=False, count=35):
    result = capture(category=True, count=count)
    result.update(url=url, profile_id='fixture', scope='Synthetic category', scope_kind='category',
                  source_values=['101'], sort='best_selling', suggested_sources=[])
    if preview:
        result['sample'] = result.pop('products')[:6]
        result['evidence']['observation_facts']['end_reason'] = 'preview_only'
    return result


def certificates(directory):
    """One ephemeral CA and one loopback server certificate; no trust bypass."""
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic observatory test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
              data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
              encipher_only=False, decipher_only=False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    server = (x509.CertificateBuilder().subject_name(server_name).issuer_name(ca_name)
              .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
              .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
              .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
              .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=True,
                  data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                  encipher_only=False, decipher_only=False), critical=True)
              .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                  x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                  x509.IPAddress(ipaddress.ip_address("::1"))]), critical=False)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
              .sign(ca_key, hashes.SHA256()))
    ca_path, cert_path, key_path = (directory / name for name in ("ca.pem", "server.pem", "server.key"))
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(server.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(server_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key_path.chmod(0o600)
    verify = ssl.create_default_context(cafile=str(ca_path))
    assert verify.verify_mode == ssl.CERT_REQUIRED and verify.check_hostname
    serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    serving.load_cert_chain(str(cert_path), str(key_path))
    return cert_path, key_path, verify, serving


def loopback_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


class TLSRelay:
    """Bounded HTTP/1 relay; can lose exactly one persisted result ACK.

    Both client-to-relay and relay-to-app links verify local CA certificates.
    It records instance/status only, never request credentials or body contents.
    """
    def __init__(self, verify, serving):
        self.verify, self.serving = verify, serving
        self.ports = []
        self.next_instance = 0
        self.calls = []
        self.pending = set()
        self.errors = []
        self.drop_result_ack = False
        self.lost_receipts = []

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0, ssl=self.serving)
        self.port = self.server.sockets[0].getsockname()[1]
        self.origin = f"https://127.0.0.1:{self.port}"

    async def close(self):
        if hasattr(self, "server"):
            self.server.close()
            await self.server.wait_closed()
        for task in tuple(self.pending):
            task.cancel()
        if self.pending:
            await asyncio.gather(*tuple(self.pending), return_exceptions=True)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.pending.add(task)
        upstream = None
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            lines = header.split(b"\r\n")
            method, target, _ = lines[0].split(b" ", 2)
            length = 0
            forwarded = [lines[0]]
            for line in lines[1:]:
                if not line:
                    continue
                key, value = line.split(b":", 1)
                if key.lower() == b"content-length":
                    length = int(value.strip())
                if key.lower() != b"connection":
                    forwarded.append(line)
            if not 0 <= length <= 12_020_000:
                raise ValueError("test request bound exceeded")
            body = await asyncio.wait_for(reader.readexactly(length), 15)
            instance = self.next_instance % 2
            self.next_instance += 1
            upstream_reader, upstream = await asyncio.open_connection("127.0.0.1", self.ports[instance],
                ssl=self.verify, server_hostname="127.0.0.1")
            upstream.write(b"\r\n".join(forwarded + [b"Connection: close", b"", b""]) + body)
            await upstream.drain()
            response = bytearray()
            while chunk := await asyncio.wait_for(upstream_reader.read(65_536), 30):
                response.extend(chunk)
                if len(response) > 12_020_000:
                    raise ValueError("test response bound exceeded")
            status = int(response.split(b" ", 2)[1])
            is_result = method == b"PUT" and target.split(b"?", 1)[0].endswith(b"/result")
            self.calls.append({"instance": instance, "result": is_result, "status": status})
            if is_result and status == 200 and self.drop_result_ack:
                receipt = json.loads(bytes(response).split(b"\r\n\r\n", 1)[1])
                if receipt.get("status") == "accepted":
                    self.drop_result_ack = False
                    self.lost_receipts.append(receipt)
                    # The real route completed its database commit. No HTTP ACK
                    # reaches the caller; the actual client must replay over TLS.
                    return
            writer.write(response)
            await writer.drain()
        except (asyncio.CancelledError, asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            self.errors.append(type(exc).__name__)
        finally:
            if upstream is not None:
                upstream.close()
                try:
                    await upstream.wait_closed()
                except (ConnectionError, ssl.SSLError):
                    pass
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, ssl.SSLError):
                pass
            self.pending.discard(task)


class HTTPSHarness:
    def __init__(self, mongo_uri, database, directory):
        self.mongo_uri, self.database = mongo_uri, database
        self.cert, self.key, self.verify, serving = certificates(directory)
        self.relay = TLSRelay(self.verify, serving)
        self.clients, self.servers, self.tasks = [], [], []
        self.native_calls = [0, 0]
        self.requests = []
        self.workers, self.credentials = [], []
        self.config = worker_config()

    async def start(self):
        await self.relay.start()
        for index in range(2):
            client = AsyncIOMotorClient(self.mongo_uri, directConnection=True, serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000, socketTimeoutMS=10000, maxPoolSize=8)
            self.clients.append(client)
            await self.start_instance(index)
        self.db = self.clients[0][self.database]
        self.users = {
            "owner-a": {"id": "owner-a", "role": "owner", "email": "owner-a@synthetic.invalid"},
            "owner-b": {"id": "owner-b", "role": "owner", "email": "owner-b@synthetic.invalid"},
            "staff": {"id": "staff", "role": "employee", "email": "staff@synthetic.invalid", "created_by": "owner-a",
                "web_page_access": {"owner_id": "owner-a", "revision": 1, "grants": [{"id": PAGE_ID, "mode": "write"}]}},
            "delegated": {"id": "delegated", "role": "owner", "email": "delegated@synthetic.invalid", "delegated": True},
        }
        await self.db.users.insert_many(deepcopy(list(self.users.values())))
        await ensure_review_session_storage(self.db)
        self.tokens = {}
        for owner in ("owner-a", "owner-b"):
            self.tokens[owner], _ = await auth.issue_authenticated_tokens(self.db, self.users[owner], mfa_verified=True)

    def app(self, index, db):
        from competitor_observatory.service_routes import create_worker_router
        db = AcceptanceConfigDatabase(db)
        app = FastAPI()
        app.add_middleware(DiagnosticsMiddleware)
        app.add_middleware(BrowserSecurityMiddleware, trusted_origins=[self.relay.origin])
        control = RemoteControl(db)
        current_user = main_current_user(db)

        async def native_user(request: Request):
            self.native_calls[index] += 1
            return await current_user(request)

        async def active_owner(owner):
            user = await db.users.find_one({"id": owner, "role": "owner"})
            return bool(user) and not auth.account_is_disabled(user)

        app.include_router(make_observatory_router(db, native_user), prefix="/api")
        app.include_router(create_policy_router(db, native_user, public_origin=self.relay.origin), prefix="/api")
        app.include_router(create_identity_router(db, native_user,
            load_owner_policy=control.load_owner_policy, owner_is_active=active_owner), prefix="/api")
        app.include_router(create_worker_router(db, load_owner_policy=control.load_owner_policy,
            owner_is_active=active_owner), prefix="/api")
        return app

    async def start_instance(self, index):
        sock = loopback_socket()
        port = sock.getsockname()[1]
        config = uvicorn.Config(self.app(index, self.clients[index][self.database]), host="127.0.0.1", port=port,
            ssl_certfile=str(self.cert), ssl_keyfile=str(self.key), log_config=None, log_level="critical",
            access_log=False, lifespan="on", timeout_graceful_shutdown=2)
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None
        task = asyncio.create_task(server.serve(sockets=[sock]))
        deadline = asyncio.get_running_loop().time() + 10
        while not server.started:
            if task.done():
                await task
                raise AssertionError("synthetic HTTPS app failed to start")
            assert asyncio.get_running_loop().time() < deadline, "synthetic HTTPS startup deadline"
            await asyncio.sleep(.01)
        if index < len(self.servers):
            self.servers[index], self.tasks[index], self.relay.ports[index] = server, task, port
        else:
            self.servers.append(server); self.tasks.append(task); self.relay.ports.append(port)

    async def restart(self, index):
        self.servers[index].should_exit = True
        await asyncio.wait_for(self.tasks[index], 5)
        self.clients[index].close()
        self.clients[index] = AsyncIOMotorClient(self.mongo_uri, directConnection=True, serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000, socketTimeoutMS=10000, maxPoolSize=8)
        await self.start_instance(index)
        self.db = self.clients[0][self.database]

    async def close(self):
        for request in self.requests:
            if not request.done():
                request.cancel()
        await asyncio.gather(*self.requests, return_exceptions=True)
        await asyncio.gather(*(worker.aclose() for worker in self.workers), return_exceptions=True)
        await self.relay.close()
        for server in self.servers:
            server.should_exit = True
        if self.tasks:
            await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 10)
        for client in self.clients:
            client.close()

    def browser(self, instance=None):
        origin = self.relay.origin if instance is None else f"https://127.0.0.1:{self.relay.ports[instance]}"
        return httpx.AsyncClient(base_url=origin, verify=self.verify, trust_env=False, timeout=15)

    def native(self, owner="owner-a", *, cookie=False, key=None, token=None):
        headers = {"Origin": self.relay.origin, "Sec-Fetch-Site": "same-origin"}
        token = token or self.tokens[owner]
        headers["Cookie" if cookie else "Authorization"] = "access_token=" + token if cookie else "Bearer " + token
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers

    async def approve(self, browser, owner="owner-a", *, config=None, epoch=0):
        response = await browser.put(POLICY, headers=self.native(owner), json={
            "descriptor": configuration_descriptor(self.config if config is None else config), "expected_epoch": epoch,
            "confirmation": "APPROVE_OBSERVATORY_POLICY"})
        assert response.status_code == 200, response.text
        return response.json()

    async def worker(self, browser, owner="owner-a", *, config=None):
        response = await browser.get(POLICY + "/descriptor", headers=self.native(owner, cookie=True))
        assert response.status_code == 200, response.text
        approval = WorkerApproval.from_record(response.json())
        credential = WorkerCredential.generate()
        enrolled = await browser.post(IDENTITY + "/enroll", headers=self.native(owner, cookie=True), json={
            "descriptor": credential.descriptor(approval.policy_ref), "confirmation": "ENROLL_OBSERVATORY_WORKER"})
        assert enrolled.status_code == 201, enrolled.text
        client = HTTPSWorkerClient(self.relay.origin, credential, approval, self.config if config is None else config, tls_context=self.verify)
        self.workers.append(client); self.credentials.append(credential)
        return client, credential

    async def claim(self, worker, kind):
        deadline = asyncio.get_running_loop().time() + 8
        while True:
            try:
                task = await worker.claim(kind, uuid4().hex)
            except WorkerTransportError as exc:
                raise AssertionError(f"remote {kind} claim failed: HTTP {exc.status_code}, {exc.code}") from None
            if task is not None:
                return task
            assert asyncio.get_running_loop().time() < deadline, "expected remote task was not claimed"
            await asyncio.sleep(.02)

    async def source(self, browser, worker):
        key = "synthetic-preview-" + uuid4().hex
        waiter = asyncio.create_task(browser.post(BASE + "/sources/preview", headers=self.native(key=key), json={"url": URL}))
        self.requests.append(waiter)
        task = await self.claim(worker, "preview")
        await worker.heartbeat(task)
        receipt = await worker.submit(task, result=observation("preview"))
        assert receipt["status"] == "accepted"
        preview = await asyncio.wait_for(waiter, 10)
        assert preview.status_code == 200 and preview.json()["sort_verified"] is True
        saved = await browser.post(BASE + "/sources", headers=self.native(key=key), json={"url": URL, "profile_id": "fixture"})
        assert saved.status_code == 201, saved.text
        return saved.json()

    async def queue(self, browser, source, *, key=None):
        response = await browser.post(BASE + f"/sources/{source['id']}/runs", headers=self.native(key=key or uuid4().hex), json={})
        assert response.status_code == 202, response.text
        return response.json()


@pytest_asyncio.fixture
async def https_cluster(monkeypatch, tmp_path, caplog):
    uri = os.environ.get("COMPETITOR_OBSERVATORY_TEST_MONGO_URL")
    if not uri:
        pytest.skip("Explicit loopback-only replica-set test Mongo is required; CI rejects skips")
    assert urlsplit(uri).scheme == "mongodb", "test Mongo requires the explicit local scheme"
    nodes = parse_uri(uri)["nodelist"]
    assert len(nodes) == 1 and nodes[0][0] in {"127.0.0.1", "localhost", "::1"}, "test Mongo must be one loopback node"
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    for variable in ("MONGO_URL", "MONGODB_URI", "DATABASE_URL", "COMPETITOR_OBSERVATORY_CONFIG"):
        monkeypatch.delenv(variable, raising=False)
    database = "obs_https_test_" + uuid4().hex
    control = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000, socketTimeoutMS=10000, maxPoolSize=4)
    cluster = HTTPSHarness(uri, database, tmp_path)
    try:
        hello = await control.admin.command("hello")
        assert hello.get("setName") and hello.get("isWritablePrimary"), "test Mongo must be a writable replica set"
        await cluster.start()
        yield cluster
        assert not cluster.relay.errors
        secrets = [TEST_SECRET, *cluster.tokens.values(),
            *(credential.authorization()["Authorization"][7:] for credential in cluster.credentials)]
        assert all(value not in caplog.text for value in secrets)
    finally:
        await cluster.close()
        try:
            assert database.startswith("obs_https_test_") and len(database) <= 63
            await control.drop_database(database)
        finally:
            control.close()


@pytest.mark.asyncio
async def test_verified_https_two_instances_use_native_auth_permissions_and_cookie_csrf(https_cluster):
    h = https_cluster
    # A default trust store must reject this ephemeral CA. All successful
    # requests below require that CA plus hostname verification, never verify=False.
    async with httpx.AsyncClient(base_url=h.relay.origin, verify=True, trust_env=False) as untrusted:
        with pytest.raises(httpx.ConnectError):
            await untrusted.get(POLICY)
    async with h.browser() as browser, h.browser(0) as app_a, h.browser(1) as app_b:
        for app in (app_a, app_b):
            initial = await app.get(POLICY, headers=h.native())
            assert initial.status_code == 200 and initial.json()["configured"] is False
            assert (await app.get(BASE + "/sources", headers=h.native())).status_code == 503
        approved = await h.approve(browser)
        for app in (app_a, app_b):
            current = await app.get(POLICY, headers=h.native(cookie=True))
            assert current.status_code == 200 and current.json()["config_epoch"] == 1
            assert current.json()["policy_ref"] == approved["policy_ref"]
            assert current.headers["cache-control"] == "private, no-store"
            assert "frame-ancestors 'none'" in current.headers["content-security-policy"]
            assert current.headers["strict-transport-security"].startswith("max-age=31536000")
        worker, credential = await h.worker(browser)
        assert (await worker.capabilities())["authenticated"] is True
        assert (await browser.get(BASE + "/sources", headers=credential.authorization())).status_code == 401
        for actor, client_type in (("staff", None), ("owner-a", "amasi_mobile"), ("delegated", None)):
            token = auth.create_access_token(actor, h.users[actor]["email"], mfa_verified=True, client_type=client_type)
            denied = await browser.get(POLICY, headers=h.native(token=token))
            assert denied.status_code == 403
            if actor == "staff":
                assert (await browser.get(BASE + "/sources", headers=h.native(token=token))).status_code == 200
        mixed = {**h.native(cookie=True), **credential.authorization()}
        changed = await browser.put(POLICY, headers=mixed, json={"descriptor": configuration_descriptor(h.config),
            "expected_epoch": 1, "confirmation": "APPROVE_OBSERVATORY_POLICY"})
        assert changed.status_code == 401
        extra = WorkerCredential.generate().descriptor(approved["policy_ref"])
        assert (await browser.post(IDENTITY + "/enroll", headers=mixed,
            json={"descriptor": extra, "confirmation": "ENROLL_OBSERVATORY_WORKER"})).status_code == 403
        csrf = {**h.native(cookie=True), "Origin": "https://untrusted.example", "Sec-Fetch-Site": "cross-site"}
        before = await h.db[CONTROL].find_one({"_id": control_id("owner-a")})
        denied = await browser.put(POLICY, headers=csrf, json={"descriptor": configuration_descriptor(h.config),
            "expected_epoch": 1, "confirmation": "APPROVE_OBSERVATORY_POLICY"})
        assert denied.status_code == 403 and denied.json()["detail"]["code"] == "csrf_origin_denied"
        assert await h.db[CONTROL].find_one({"_id": control_id("owner-a")}) == before
        assert all(calls > 0 for calls in h.native_calls)


@pytest.mark.asyncio
async def test_actual_https_preview_collection_first_baseline_and_lost_persisted_ack(https_cluster):
    h = https_cluster
    async with h.browser() as browser:
        await h.approve(browser)
        worker, _ = await h.worker(browser)
        source = await h.source(browser, worker)
        assert source["profile_id"] == "fixture" and source["sort"] == "best_selling"
        await h.approve(browser, owner="owner-b")
        other_owner, _ = await h.worker(browser, owner="owner-b")
        first = await h.queue(browser, source)
        assert await other_owner.claim("collection", uuid4().hex) is None
        task = await h.claim(worker, "collection")
        await worker.heartbeat(task)
        assert (await worker.submit(task, result=observation()))["status"] == "accepted"
        report = await browser.get(BASE + "/report", headers=h.native(), params={"source_id": source["id"]})
        assert report.status_code == 200
        assert report.json()["comparison"]["baseline_only"] is True
        assert len(report.json()["products"]) == 35
        assert all(row["previous_rank"] is None and row["delta_rank"] is None for row in report.json()["products"])
        other_report = await browser.get(BASE + "/report", headers=h.native("owner-b"))
        assert other_report.status_code == 200 and other_report.json()["products"] == []
        assert await h.db[SNAPSHOTS].count_documents({"user_id": "owner-a"}) == 1
        first_run = await h.db[RUNS].find_one({"_id": first["id"]})
        assert first_run["status"] == "succeeded"
        second = await h.queue(browser, source)
        changed_task = await h.claim(worker, "collection")
        h.relay.drop_result_ack = True
        accepted = await worker.submit(changed_task, result=observation(changed=True))
        assert accepted["status"] == "accepted" and h.relay.lost_receipts == [accepted]
        # Actual TLS EOF after a committed response, then replay to the other app.
        result_calls = [call for call in h.relay.calls if call["result"]][-2:]
        assert result_calls[0]["instance"] != result_calls[1]["instance"]
        assert [call["status"] for call in result_calls] == [200, 200]
        assert await h.db[SNAPSHOTS].count_documents({"user_id": "owner-a"}) == 2
        alerts = await h.db[ALERTS].find({"user_id": "owner-a", "run_id": second["id"]}).to_list(100)
        assert alerts and any(alert["type"] == "price_changes" for alert in alerts)
        source_row = await h.db[SOURCES].find_one({"_id": source["id"]})
        assert len(source_row["accepted_snapshots"]) == 2
        repeated = await worker.submit(changed_task, result=observation(changed=True))
        assert repeated == accepted
        assert await h.db[SNAPSHOTS].count_documents({"user_id": "owner-a"}) == 2
        assert await h.db[ALERTS].count_documents({"user_id": "owner-a", "run_id": second["id"]}) == len(alerts)
        for instance in (0, 1):
            async with h.browser(instance) as app:
                response = await app.get(BASE + "/report", headers=h.native(), params={"source_id": source["id"]})
                assert response.status_code == 200 and response.json()["comparison"]["baseline_only"] is False
        names = await h.db.list_collection_names()
        assert all(name.startswith("competitor_observatory_") or name in {"users", "order_review_auth_sessions_v2"} for name in names)


async def reject_result(worker, task, result=None, *, allow_invalid_evidence=False):
    try:
        receipt = await worker.submit(task, result=observation() if result is None else result)
    except WorkerTransportError as exc:
        statuses = {401, 403, 409, 410} | ({422} if allow_invalid_evidence else set())
        assert exc.status_code in statuses, exc.code
        return None
    assert receipt["status"] in {"failed", "rejected"} and receipt.get("reason_code")
    return receipt


@pytest.mark.asyncio
@pytest.mark.parametrize('slash', ['', '/'])
async def test_actual_https_category_alias_lifecycle_and_same_round_historical_proof(https_cluster, slash):
    h = https_cluster
    first_url = f'https://shop.example/category/one{slash}?sort=bestSell'
    alternate = f'https://shop.example/category/one{"" if slash else "/"}?sort=bestSell'
    config = worker_config()
    config['profiles'][0]['list_paths'].append('/category/[A-Za-z0-9]+/?')
    config['profiles'][0]['sources'] = [{'url': first_url, 'scope': 'Synthetic category', 'sort': 'best_selling'}]

    async with h.browser() as browser:
        await h.approve(browser, config=config)
        worker, _ = await h.worker(browser, config=config)

        async def native_preview_action(method, path, requested, actual, *, key, consume=True):
            waiter = asyncio.create_task(browser.request(method, BASE + path,
                headers=h.native(key=key), json={'url': requested}))
            h.requests.append(waiter)
            if consume:
                try:
                    task = await h.claim(worker, 'preview')
                except AssertionError:
                    if waiter.done():
                        response = await waiter
                        pytest.fail(f'native {method} {path} returned before preview: {response.status_code} {response.text}')
                    raise
                assert task['url'] == requested
                assert (await worker.submit(task, result=category_observation(actual, preview=True)))['status'] == 'accepted'
            response = await asyncio.wait_for(waiter, 10)
            assert response.status_code in {200, 201}, response.text
            return response.json()

        # Each verified logical preview is reused for its same-URL save, as in
        # the existing native source helper. Two global permits intentionally
        # retain receipts for 60s; a third fresh preview cannot be expected in 8s.
        first_key, second_key = uuid4().hex, uuid4().hex
        preview = await native_preview_action('POST', '/sources/preview', first_url, alternate, key=first_key)
        assert preview['url'] == first_url and preview['evidence']['document_url'] == alternate
        source = await native_preview_action('POST', '/sources', first_url, alternate, key=first_key, consume=False)
        first = await h.queue(browser, source)
        task = await h.claim(worker, 'collection')
        assert (await worker.submit(task, result=category_observation(alternate)))['status'] == 'accepted'
        initial = await h.db[RUNS].find_one({'_id': first['id']})
        assert 'evidence' not in initial  # Exercise the already-persisted old shape.

        updated = await native_preview_action('PATCH', f'/sources/{source["id"]}', alternate, first_url, key=second_key)
        duplicate = await native_preview_action('POST', '/sources', alternate, first_url, key=second_key, consume=False)
        for value in (updated, duplicate):
            assert (value['id'], value['url'], value['definition_key']) == (source['id'], first_url, source['definition_key'])
        assert await h.db[SOURCES].count_documents({'user_id': 'owner-a'}) == 1
        second = await h.queue(browser, source)
        task = await h.claim(worker, 'collection')
        assert task['source']['url'] == first_url
        assert (await worker.submit(task, result=category_observation(alternate, count=45)))['status'] == 'accepted'
        report = await browser.get(BASE + '/report', headers=h.native(), params={'source_id': source['id']})
        assert report.status_code == 200 and report.json()['comparison']['baseline_only'] is False

        async def own_round():
            response = await browser.get(BASE + '/runs', headers=h.native())
            assert response.status_code == 200
            return next(row for row in response.json()['runs'] if row['id'] == second['id'])

        assert (await own_round())['evidence']['batches'] == 3
        # Model an imported-content duplicate pointer in this disposable fixture.
        # Its three-page own observation must not borrow the older two-page proof.
        await h.db[RUNS].update_one({'_id': second['id']}, {'$set': {
            'duplicate_observation': True, 'snapshot_id': initial['snapshot_id']}})
        assert (await own_round())['evidence']['batches'] == 3
        await h.db[SNAPSHOTS].delete_many({'run_id': second['id'], 'user_id': 'owner-a'})
        assert 'evidence' not in await own_round()


@pytest.mark.asyncio
@pytest.mark.parametrize('hold_policy_lease', [False, True])
async def test_actual_https_active_policy_first_source_race_keeps_winner(https_cluster, monkeypatch, record_testsuite_property, hold_policy_lease):
    h = https_cluster
    urls = ['https://shop.example/category/one?sort=bestSell', 'https://shop.example/category/one/?sort=bestSell']
    config = worker_config()
    config['profiles'][0]['list_paths'].append('/category/[A-Za-z0-9]+/?')
    config['profiles'][0]['sources'] = [{'url': urls[0], 'scope': 'Synthetic category', 'sort': 'best_selling'}]
    from competitor_observatory.service import ObservatoryService
    original = ObservatoryService._write_source
    arrived, both = 0, asyncio.Event()
    acquire = RemoteControl.acquire
    denied = asyncio.Event()
    holding = False

    async def hold_first_real_mutation(self, owner, **kwargs):
        nonlocal holding
        ticket = await acquire(self, owner, **kwargs)
        if hold_policy_lease and owner == 'owner-a' and kwargs.get('kind') == 'mutation':
            if ticket is None:
                denied.set()
            elif not holding:
                holding = True
                # The actual Mongo-backed lease remains active. Let the other
                # original acquire return its legitimate busy result first.
                await asyncio.wait_for(denied.wait(), 5)
        return ticket

    async def concurrent_insert(self, owner, query, mutation, *, upsert=False):
        nonlocal arrived
        if upsert and mutation.get('$set', {}).get('url') in urls:
            arrived += 1
            if arrived == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 5)
        return await original(self, owner, query, mutation, upsert=upsert)

    monkeypatch.setattr(ObservatoryService, '_write_source', concurrent_insert)
    monkeypatch.setattr(RemoteControl, 'acquire', hold_first_real_mutation)
    async with h.browser() as browser:
        await h.approve(browser, config=config)
        worker, _ = await h.worker(browser, config=config)
        spare = None
        if hold_policy_lease:
            server_now = (await h.db.command('hello'))['localTime'].replace(tzinfo=timezone.utc)
            identity = uuid4().hex
            # One unrelated original native mutation occupies the other of the
            # two real mutation slots. The racing inserts contend for the last.
            spare = await acquire(RemoteControl(h.db), 'owner-a', credential_id='native-owner', kind='mutation',
                request_key=identity, candidate={'task_id': identity, 'nonce': uuid4().hex, 'attempt': 1,
                    'deadline': server_now + timedelta(seconds=15)},
                config_epoch=worker.approval.config_epoch, configuration_sha256=worker.approval.configuration_sha256)
            assert spare is not None
        keys = [uuid4().hex, uuid4().hex]
        requests = [asyncio.create_task(browser.post(BASE + '/sources', headers=h.native(key=key), json={'url': url}))
                    for key, url in zip(keys, urls)]
        h.requests.extend(requests)
        for _ in range(2):
            task = await h.claim(worker, 'preview')
            assert (await worker.submit(task, result=category_observation(task['url'], preview=True)))['status'] == 'accepted'
        responses = await asyncio.wait_for(asyncio.gather(*requests), 10)
        assert arrived == 2 and any(response.status_code == 201 for response in responses)
        for response in responses:
            assert response.status_code in {201, 409}, response.text
            if response.status_code == 409:
                assert response.json()['detail']['code'] == 'observatory_worker_policy_busy_or_changed'
        if hold_policy_lease:
            assert denied.is_set() and sorted(response.status_code for response in responses) == [201, 409]
            assert await RemoteControl(h.db).release('owner-a', spare)
        winner = next(response.json() for response in responses if response.status_code == 201)
        before = await h.db[SOURCES].find_one({'user_id': 'owner-a', 'id': winner['id']})
        assert before['remote_config_epoch'] == 1
        for key, url in zip(keys, urls):
            retried = await browser.post(BASE + '/sources', headers=h.native(key=key), json={'url': url})
            assert retried.status_code == 201, retried.text
            value = retried.json()
            assert (value['id'], value['url'], value['definition_key'], value['definition_started_at']) == (
                winner['id'], winner['url'], winner['definition_key'], winner['definition_started_at'])
        assert await h.db[SOURCES].count_documents({'user_id': 'owner-a'}) == 1
        assert await h.db[SOURCES].find_one({'_id': before['_id']}) == before
        record_testsuite_property('observatory_actual_first_save_race_' + ('busy' if hold_policy_lease else 'unforced'), json.dumps({
            'initial_statuses': [response.status_code for response in responses], 'both_previews_before_insert': arrived == 2,
            'active_policy_epoch': before['remote_config_epoch'], 'sources': 1, 'winner_boundary_preserved': True}))


@pytest.mark.asyncio
async def test_actual_https_native_patch_waits_for_retained_preview_receipts(https_cluster, record_testsuite_property):
    h = https_cluster
    async with h.browser() as browser:
        await h.approve(browser)
        worker, _ = await h.worker(browser)
        source = await h.source(browser, worker)
        second = asyncio.create_task(browser.post(BASE + '/sources/preview', headers=h.native(key=uuid4().hex), json={'url': URL}))
        h.requests.append(second)
        task = await h.claim(worker, 'preview')
        assert (await worker.submit(task, result=observation('preview')))['status'] == 'accepted'
        assert (await second).status_code == 200
        patch = asyncio.create_task(browser.patch(BASE + f'/sources/{source["id"]}', headers=h.native(key=uuid4().hex), json={'url': URL}))
        h.requests.append(patch)
        deadline = asyncio.get_running_loop().time() + 3
        while True:
            queued = await h.db[PREVIEW_SLOTS].find_one({'user_id': 'owner-a', 'state': 'queued'})
            if queued is not None:
                break
            assert not patch.done(), (await patch).text if patch.done() else ''
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(.01)
        now = (await h.db.command('hello'))['localTime']
        permits = await h.db[PREVIEW_PERMITS].find({'state': 'ready', 'lease_until': {'$gt': now}}).to_list(3)
        assert len(permits) == 2 and not patch.done()
        assert queued['url'] == URL and queued['remote_config_epoch'] == worker.approval.config_epoch
        assert queued['config_sha256'] == worker.approval.configuration_sha256
        assert await worker.claim('preview', uuid4().hex) is None
        assert not patch.done()
        record_testsuite_property('observatory_native_patch_backpressure', json.dumps({
            'native_patch_pending': not patch.done(), 'queued_URL_matches': queued['url'] == URL,
            'approved_epoch_matches': queued['remote_config_epoch'] == worker.approval.config_epoch,
            'ready_unexpired_global_receipts': len(permits), 'new_claim': None}))
        patch.cancel()
        await asyncio.gather(patch, return_exceptions=True)


@pytest.mark.asyncio
async def test_actual_https_archive_wins_live_duplicate_with_own_round_proof(https_cluster, monkeypatch, record_testsuite_property):
    h = https_cluster
    original = RemoteJobs._commit_collection
    entered, release = asyncio.Event(), asyncio.Event()
    staged_capture = {}

    async def after_durable_submission(self, service, owner, ticket, staged, result, code, receipt, session):
        stamp = staged['remote_submission_at'].replace(tzinfo=timezone.utc).isoformat()
        staged_capture.update(captured_at=stamp, products=deepcopy(result['products']), evidence=deepcopy(result['evidence']))
        entered.set()
        await asyncio.wait_for(release.wait(), 3)
        return await original(self, service, owner, ticket, staged, result, code, receipt, session)

    monkeypatch.setattr(RemoteJobs, '_commit_collection', after_durable_submission)
    async with h.browser() as browser:
        await h.approve(browser)
        worker, _ = await h.worker(browser)
        source = await h.source(browser, worker)
        queued = await h.queue(browser, source)
        task = await h.claim(worker, 'collection')
        submission = asyncio.create_task(worker.submit(task, result=observation()))
        h.requests.append(submission)
        await asyncio.wait_for(entered.wait(), 3)
        archived = {'schema_version': 1, 'snapshots': [{**staged_capture, 'source_id': source['id'],
            'definition_key': source['definition_key'], 'sort': 'best_selling', 'complete': True, 'sort_verified': True}]}
        preview = await browser.post(BASE + '/archive/preview', headers=h.native(), json={'archive': archived})
        assert preview.status_code == 200 and preview.json()['snapshot_count'] == 1, preview.text
        imported = await browser.post(BASE + '/archive/import', headers=h.native(), json={'preview_token': preview.json()['preview_token']})
        assert imported.status_code == 200 and imported.json()['imported_count'] == 1, imported.text
        release.set()
        assert (await asyncio.wait_for(submission, 10))['status'] == 'accepted'
        run = await h.db[RUNS].find_one({'_id': queued['id']})
        own = await h.db[SNAPSHOTS].find_one({'run_id': queued['id'], 'user_id': 'owner-a'})
        assert run['duplicate_observation'] is True and own['id'] != run['snapshot_id']
        assert own['captured_at'] == staged_capture['captured_at']
        native = await browser.get(BASE + '/runs', headers=h.native())
        visible = next(row for row in native.json()['runs'] if row['id'] == queued['id'])
        assert visible['evidence']['exhausted'] is True and visible['evidence']['batches'] == 2
        report = await browser.get(BASE + '/report', headers=h.native(), params={'source_id': source['id']})
        assert report.status_code == 200 and report.json()['comparison']['baseline_only'] is True
        assert all(row['previous_rank'] is None and row['delta_rank'] is None for row in report.json()['products'])
        await h.db[SNAPSHOTS].delete_one({'_id': own['_id'], 'run_id': queued['id']})
        missing = await browser.get(BASE + '/runs', headers=h.native())
        assert 'evidence' not in next(row for row in missing.json()['runs'] if row['id'] == queued['id'])
        record_testsuite_property('observatory_actual_archive_live_duplicate', json.dumps({
            'original_import_count': imported.json()['imported_count'], 'native_duplicate_observation': run['duplicate_observation'],
            'own_proof_shown': True, 'missing_own_proof_not_borrowed': True, 'report_baseline_only': True,
            'capture_time_from_original_durable_submission': True}))


async def assert_unpublished(h, source):
    assert await h.db[SNAPSHOTS].count_documents({"user_id": "owner-a", "qualified": True}) == 0
    row = await h.db[SOURCES].find_one({"_id": source["id"]})
    assert not row.get("accepted_snapshots") and not row.get("last_success_snapshot_id")


@pytest.mark.asyncio
async def test_two_https_worker_claims_and_fresh_app_restart_do_not_duplicate_publication(https_cluster):
    h = https_cluster
    async with h.browser() as browser:
        await h.approve(browser)
        a, _ = await h.worker(browser)
        b, _ = await h.worker(browser)
        source = await h.source(browser, a)
        run = await h.queue(browser, source)
        keys = [uuid4().hex, uuid4().hex]
        claims = await asyncio.gather(a.claim("collection", keys[0]), b.claim("collection", keys[1]))
        assert sum(task is not None for task in claims) == 1
        winner = next(index for index, task in enumerate(claims) if task is not None)
        worker, task = [a, b][winner], claims[winner]
        assert task["attempt"] == 1
        original_proof = worker.proof(task)
        await h.restart(0)
        recovered = await worker.claim("collection", keys[winner])
        assert recovered is not None and worker.proof(recovered) == original_proof
        await worker.heartbeat(recovered)
        receipt, duplicate = await asyncio.gather(worker.submit(recovered, result=observation()),
                                                 worker.submit(recovered, result=observation()))
        assert receipt["status"] == "accepted" and duplicate == receipt
        assert await h.db[SNAPSHOTS].count_documents({"user_id": "owner-a"}) == 1
        row = await h.db[SOURCES].find_one({"_id": source["id"]})
        assert len(row["accepted_snapshots"]) == 1
        completed = await h.db[RUNS].find_one({"_id": run["id"]})
        assert completed["status"] == "succeeded" and completed["attempts"] == 1
        assert await b.claim("collection", uuid4().hex) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disabled-owner", "revoked-identity"])
async def test_owner_or_identity_change_after_https_claim_rejects_inflight_result(https_cluster, change):
    h = https_cluster
    async with h.browser() as browser:
        await h.approve(browser)
        worker, credential = await h.worker(browser)
        source = await h.source(browser, worker)
        await h.queue(browser, source)
        task = await h.claim(worker, "collection")
        if change == "disabled-owner":
            await h.db.users.update_one({"id": "owner-a"}, {"$set": {"disabled": True}})
        else:
            revoked = await browser.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=h.native(cookie=True),
                                         json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
            assert revoked.status_code == 200 and revoked.json()["revoked"] is True
        await reject_result(worker, task)
        await assert_unpublished(h, source)
        for instance in (0, 1):
            async with h.browser(instance) as app:
                probe = await app.get(BASE + "/worker/capabilities", headers=credential.authorization())
                assert probe.status_code == 401


@pytest.mark.asyncio
async def test_incomplete_facts_over_verified_https_cannot_publish_a_snapshot(https_cluster):
    h = https_cluster
    async with h.browser() as browser:
        await h.approve(browser)
        worker, _ = await h.worker(browser)
        source = await h.source(browser, worker)
        await h.queue(browser, source)
        task = await h.claim(worker, "collection")
        incomplete = observation()
        incomplete["evidence"]["observation_facts"]["states"][-1]["more"] = True
        incomplete.update(complete=True, sort_verified=True)
        await reject_result(worker, task, incomplete, allow_invalid_evidence=True)
        await assert_unpublished(h, source)
        report = await browser.get(BASE + "/report", headers=h.native(), params={"source_id": source["id"]})
        assert report.status_code == 200 and report.json()["products"] == []


async def expire_exact_collection_attempt(h, task):
    """Advance only this test attempt's persisted leases using Mongo's clock.

    Production clocks, lease durations and admission code remain untouched.
    This is a deliberate test interruption, never a policy/worker authority bypass.
    """
    current = await h.db[CONTROL].find_one({"_id": control_id("owner-a")})
    slots = [(name, value) for name, value in current["slots"].items()
        if value.get("task_id") == task["id"] and value.get("attempt") == task["attempt"]
        and value.get("lease_token") == task["lease_token"] and value.get("nonce") == task["nonce"]]
    assert len(slots) == 1
    slot, ticket = slots[0]
    record_name = ticket["claim_record"]
    record = current["claims"][record_name]["ticket"]
    as_utc = lambda value: value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    deadline = datetime.fromisoformat(task["deadline"])
    server_now = as_utc((await h.db.command("hello"))["localTime"])
    original_run = await h.db[RUNS].find_one({"_id": ticket["backend_id"], "user_id": "owner-a"})
    original_source = await h.db[SOURCES].find_one({"id": ticket["source_id"], "user_id": "owner-a"})
    assert as_utc(ticket["deadline"]) == as_utc(record["deadline"]) == as_utc(original_run["remote_deadline"]) == deadline
    assert deadline > server_now
    assert as_utc(ticket["lease_until"]) == as_utc(record["lease_until"]) == as_utc(original_run["remote_lease_until"])
    assert as_utc(original_source["lock"]["remote_lease_until"]) == as_utc(ticket["lease_until"]) > server_now
    assert all(record[key] == task[key] for key in (
        "nonce", "attempt", "lease_token", "config_epoch", "configuration_sha256", "definition_key"))
    expired = {"$subtract": ["$$NOW", 1000]}
    control = await h.db[CONTROL].update_one({"_id": current["_id"],
        f"slots.{slot}.task_id": task["id"], f"slots.{slot}.attempt": task["attempt"],
        f"slots.{slot}.lease_token": task["lease_token"], f"slots.{slot}.state": "leased"},
        [{"$set": {f"slots.{slot}.lease_until": expired,
                   f"claims.{record_name}.ticket.lease_until": expired}}])
    run = await h.db[RUNS].update_one({"_id": ticket["backend_id"], "user_id": "owner-a", "status": "running",
        "remote_task_id": task["id"], "remote_attempt": task["attempt"], "remote_lease_token": task["lease_token"]},
        [{"$set": {"remote_lease_until": expired}}])
    source = await h.db[SOURCES].update_one({"id": ticket["source_id"], "user_id": "owner-a",
        "lock.remote_attempt": task["attempt"], "lock.token": task["lease_token"]},
        [{"$set": {"lock.remote_lease_until": expired}}])
    assert control.matched_count == run.matched_count == source.matched_count == 1
    after = await h.db[CONTROL].find_one({"_id": current["_id"]})
    after_run = await h.db[RUNS].find_one({"_id": ticket["backend_id"], "user_id": "owner-a"})
    after_source = await h.db[SOURCES].find_one({"id": ticket["source_id"], "user_id": "owner-a"})
    server_now = as_utc((await h.db.command("hello"))["localTime"])
    assert as_utc(after["slots"][slot]["lease_until"]) == as_utc(after["claims"][record_name]["ticket"]["lease_until"]) <= server_now
    assert as_utc(after_run["remote_lease_until"]) <= server_now
    assert as_utc(after_source["lock"]["remote_lease_until"]) <= server_now
    assert as_utc(after["slots"][slot]["deadline"]) == as_utc(after_run["remote_deadline"]) == deadline > server_now


@pytest.mark.asyncio
async def test_policy_requires_quiescence_then_rejects_old_https_result_after_cutover_and_aba(https_cluster):
    h = https_cluster
    async with h.browser() as browser:
        original = await h.approve(browser)
        old_worker, _ = await h.worker(browser)
        source = await h.source(browser, old_worker)
        await h.queue(browser, source)
        task = await h.claim(old_worker, "collection")
        changed = deepcopy(h.config)
        changed["profiles"][0]["store_name"] = "Synthetic alternative"
        denied = await browser.put(POLICY, headers=h.native(), json={
            "descriptor": configuration_descriptor(changed), "expected_epoch": 1,
            "confirmation": "APPROVE_OBSERVATORY_POLICY"})
        assert denied.status_code == 409
        await expire_exact_collection_attempt(h, task)
        second = await h.approve(browser, config=changed, epoch=1)
        assert second["config_epoch"] == 2 and second["configuration_sha256"] != original["configuration_sha256"]
        await reject_result(old_worker, task)
        third = await h.approve(browser, config=h.config, epoch=2)
        assert third["config_epoch"] == 3 and third["configuration_sha256"] == original["configuration_sha256"]
        assert third["policy_ref"] != original["policy_ref"]
        await reject_result(old_worker, task)
        old_credential = h.credentials[0]
        for instance in (0, 1):
            async with h.browser(instance) as app:
                stale = await app.put(BASE + f"/worker/tasks/{task['id']}/result", headers=old_credential.authorization(),
                    json={"claim": old_worker.proof(task), "result": observation()})
                assert stale.status_code == 401
        current_worker, _ = await h.worker(browser)
        assert (await current_worker.capabilities())["config_epoch"] == 3
        await assert_unpublished(h, source)


@pytest.mark.asyncio
async def test_expired_https_attempt_cannot_publish_over_a_new_worker_attempt(https_cluster):
    h = https_cluster
    async with h.browser() as browser:
        await h.approve(browser)
        old_worker, _ = await h.worker(browser)
        current_worker, _ = await h.worker(browser)
        source = await h.source(browser, old_worker)
        await h.queue(browser, source)
        old = await h.claim(old_worker, "collection")
        original_deadline = old["deadline"]
        renewed = await old_worker.heartbeat(old)
        assert renewed["deadline"] == original_deadline
        await expire_exact_collection_attempt(h, old)
        current = await h.claim(current_worker, "collection")
        assert current["attempt"] == old["attempt"] + 1 and current["lease_token"] != old["lease_token"]
        assert current["deadline"] == original_deadline
        await reject_result(old_worker, old)
        await assert_unpublished(h, source)
        accepted = await current_worker.submit(current, result=observation())
        assert accepted["status"] == "accepted"
        assert await current_worker.submit(current, result=observation()) == accepted
        await reject_result(old_worker, old)
        assert await h.db[SNAPSHOTS].count_documents({"user_id": "owner-a", "qualified": True}) == 1
        row = await h.db[SOURCES].find_one({"_id": source["id"]})
        assert len(row["accepted_snapshots"]) == 1


@pytest.mark.asyncio
async def test_actual_revoke_after_http_auth_before_transaction_fence_prevents_publication(https_cluster, monkeypatch):
    h = https_cluster
    async with h.browser() as browser, h.browser(1) as other_app:
        await h.approve(browser)
        worker, credential = await h.worker(browser)
        source = await h.source(browser, worker)
        await h.queue(browser, source)
        task = await h.claim(worker, "collection")
        entered, resume = asyncio.Event(), asyncio.Event()
        original = AsyncIOMotorCollection.update_one
        paused = False

        async def before_identity_write(collection, query, update, *args, **kwargs):
            nonlocal paused
            if (not paused and collection.database.name == h.database and collection.name == IDENTITIES
                    and query.get("credential_id") == credential.credential_id and kwargs.get("session") is not None):
                paused = True
                entered.set()
                await asyncio.wait_for(resume.wait(), 4)
            return await original(collection, query, update, *args, **kwargs)

        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", before_identity_write)
        submission = asyncio.create_task(worker.submit(task, result=observation()))
        h.requests.append(submission)
        try:
            await asyncio.wait_for(entered.wait(), 10)
            revoked = await other_app.post(IDENTITY + f"/{credential.credential_id}/revoke", headers=h.native(cookie=True),
                                          json={"confirmation": "REVOKE_OBSERVATORY_WORKER"})
            assert revoked.status_code == 200 and revoked.json()["revoked"] is True
        finally:
            resume.set()
        with pytest.raises(WorkerTransportError) as denied:
            await submission
        assert paused and denied.value.status_code in {401, 409}
        await assert_unpublished(h, source)
        assert not await h.db[RUNS].count_documents({"user_id": "owner-a", "remote_receipt.status": "accepted"})
