"""Actual ASGI, encrypted-token and loopback source contracts; synthetic data."""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI
import httpx
from pymongo.errors import DuplicateKeyError
import pytest

from erp_order_source import mount_erp_order_source_if_enabled
from erp_order_source.config import COMPANY, STORE_ID, SourceConfig, read_config
from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES
from erp_order_source.routes import make_erp_order_source_router
from erp_order_source.service import OriginalSourceService
from erp_order_source.vendor.order_source_request_auth import SOURCE_PATH, make_request_headers
from erp_order_source.vendor.order_source_wire import make_source_request, verify_source_response
from erp_order_source.countdown_reader import CountdownReader as SallaOriginalOrderReader
from erp_order_source.vendor.salla_original_order_reader import _exchange


NOW = datetime(2026, 12, 10, 19, 30, tzinfo=timezone.utc)
OWNER = "synthetic-owner-2341"
ORDER_ID = "60001"
TOKEN = "synthetic_ERP_Salla_access_token_2341_only"
PRIVATE = "SYNTHETIC_PRIVATE_BUYER_MARKER_2341"
CONFIG = SourceConfig(OWNER, "erp-source-test-v1", b"E" * 32)


def _matches(row, query):
    for key, value in query.items():
        current = row.get(key)
        if isinstance(value, dict) and "$in" in value:
            if current not in value["$in"]:
                return False
        elif current != value:
            return False
    return True


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.maximum = len(rows)

    def limit(self, count):
        self.maximum = count
        return self

    async def to_list(self, length):
        return deepcopy(self.rows[:min(length, self.maximum)])


class Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.rows = []
        self.indexes = {}
        self.lock = asyncio.Lock()

    def find(self, query, projection=None, **kwargs):
        self.db.reads.append(self.name)
        if self.db.read_error:
            raise RuntimeError(TOKEN + PRIVATE)
        rows = [row for row in self.rows if _matches(row, query)]
        if projection:
            rows = [{k: deepcopy(v) for k, v in row.items() if projection.get(k)} for row in rows]
        return Cursor(rows)

    def _write(self):
        if self.name not in (NONCES, RATES):
            raise AssertionError("business write attempted")
        self.db.writes.append(self.name)
        if self.db.write_error:
            raise RuntimeError(TOKEN + PRIVATE)

    async def create_index(self, field, **kwargs):
        self._write()
        self.indexes[kwargs["name"]] = {"field": field, **kwargs}
        return kwargs["name"]

    async def insert_one(self, value):
        self._write()
        async with self.lock:
            if any(row["_id"] == value["_id"] for row in self.rows):
                raise DuplicateKeyError("synthetic duplicate")
            self.rows.append(deepcopy(value))
            return SimpleNamespace(acknowledged=True)

    async def find_one_and_update(self, query, update, *, upsert, return_document):
        self._write()
        async with self.lock:
            row = next((row for row in self.rows if _matches(row, query)), None)
            if row is None:
                if not upsert:
                    return None
                row = {**query, **deepcopy(update.get("$setOnInsert", {}))}
                self.rows.append(row)
            for key, value in update.get("$inc", {}).items():
                row[key] = row.get(key, 0) + value
            return deepcopy(row)


class Database:
    def __init__(self, encrypted):
        self.collections = {}
        self.reads, self.writes = [], []
        self.read_error = self.write_error = False
        self.users.rows = [{"_id": "user-2341", "id": OWNER, "role": "owner", "is_active": True}]
        self.salla_integrations.rows = [{
            "_id": "integration-2341", "user_id": OWNER, "store_id": STORE_ID,
            "status": "connected", "token_revision": "synthetic-revision-1",
            "access_token_encrypted": encrypted, "expires_at": NOW + timedelta(days=2),
            "install_mode": "easy_mode",
        }]

    def __getitem__(self, name):
        if name not in self.collections:
            self.collections[name] = Collection(self, name)
        return self.collections[name]

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]


class Provider:
    def __init__(self):
        self.requests = []
        self.mode = "normal"
        self.on_last_header = None
        self.header_count = 0
        self.item_count = 0
        self.header = {
            "id": int(ORDER_ID), "reference_id": "60002", "store_id": int(STORE_ID),
            "currency": "SAR", "payment_method": "mada", "status": {"slug": "under_review"},
            "amounts": {"total": {"amount": "176.12", "currency": "SAR"},
                        "tax": {"percent": "15", "amount": {"amount": "22.97", "currency": "SAR"}}},
            "payment_actions": {"remaining_action": {"paid_amount": {"amount": "176.12", "currency": "SAR"},
                                                       "has_remaining_amount": False}},
            "customer": {"id": "fixture-buyer", "name": PRIVATE},
        }
        self.items = [{"id": 60003, "order_id": int(ORDER_ID), "quantity": 1,
                       "amounts": {"price_without_tax": {"amount": "153.15", "currency": "SAR"},
                                   "total": {"amount": "176.12", "currency": "SAR"}},
                       "name": "Synthetic item"}]

    def payload(self, path):
        url = urlsplit(path)
        if url.path == "/admin/v2/store/info":
            data = {"id": 999 if self.mode == "wrong_store" else int(STORE_ID)}
        elif url.path == "/admin/v2/orders/" + ORDER_ID:
            self.header_count += 1
            data = deepcopy(self.header)
            if self.mode == "header_items":
                data["items"] = []
            if self.mode == "deadline":
                data["pending_payment_ends_at"] = 100 + self.header_count
            if self.mode == "changed_header" and self.header_count == 2:
                data["currency"] = "USD"
            if self.mode == "wrong_order":
                data["id"] = 777
            if self.header_count == 3 and self.on_last_header:
                self.on_last_header()
        elif url.path == "/admin/v2/orders/items":
            assert parse_qs(url.query)["order_id"] == [ORDER_ID]
            self.item_count += 1
            data = deepcopy(self.items)
            if self.mode == "changed_items" and self.item_count == 2:
                data[0]["quantity"] = 2
        else:
            raise AssertionError("unapproved synthetic provider request")
        payload = {"status": 200, "success": True, "data": data}
        if self.mode == "partial_items" and url.path.endswith("/items"):
            payload["pagination"] = {"count": 1, "total": 20, "perPage": 60,
                                     "currentPage": 1, "totalPages": 1, "links": {}}
        return payload


@contextmanager
def loopback_provider():
    provider = Provider()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers.get("Authorization") == "Bearer " + TOKEN
            provider.requests.append((self.command, self.path))
            if provider.mode == "redirect":
                self.send_response(302)
                self.send_header("Location", "https://untrusted.invalid/never-follow")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = json.dumps(provider.payload(self.path)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()

    def http_get(path, *, headers, timeout, max_bytes):
        connection = http.client.HTTPConnection(*server.server_address, timeout=timeout)
        return _exchange(connection, path, headers, timeout=timeout, max_bytes=max_bytes)

    def reader_factory(**kwargs):
        return SallaOriginalOrderReader(http_get=http_get, **kwargs)

    try:
        yield provider, reader_factory
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def request_bytes(*, nonce=1, updates=None, requested_at=NOW):
    request = make_source_request(**CONFIG.expected_scope(), order_id=ORDER_ID,
                                  request_id=f"{nonce:064x}", requested_at=requested_at.isoformat())
    if updates:
        request.update(updates)
    body = json.dumps(request, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    headers = make_request_headers(body, key_id=CONFIG.key_id, secret=CONFIG.secret, now=requested_at)
    headers["Content-Type"] = "application/json"
    return request, body, headers


def make_app(db, factory, fernet, *, clock=None, decrypt=None):
    app, api = FastAPI(), APIRouter(prefix="/api")
    service = OriginalSourceService(db, CONFIG, reader_factory=factory,
                                    decrypt=decrypt or (lambda raw: fernet.decrypt(raw).decode()),
                                    clock=clock or (lambda: NOW))
    api.include_router(make_erp_order_source_router(service, MongoSourceMetadata(db)))
    app.include_router(api)
    return app


async def send(app, body, headers, *, path=SOURCE_PATH):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://fixture.invalid") as client:
        return await client.post(path, content=body, headers=headers)


def environment():
    return {"MEZAN_ERP_SOURCE_ENABLED": "1", "MEZAN_ERP_SOURCE_OWNER_ID": OWNER,
            "MEZAN_ERP_SOURCE_KEY_ID": CONFIG.key_id, "MEZAN_ERP_SOURCE_HMAC_KEY": CONFIG.secret.hex(),
            "MEZAN_ERP_SOURCE_TENANT_ID": "amasi", "MEZAN_ERP_SOURCE_COMPANY": COMPANY,
            "MEZAN_ERP_SOURCE_STORE_ID": STORE_ID}


def test_default_off_never_reads_database():
    class NoDatabase:
        def __getattr__(self, name):
            raise AssertionError("feature-off database access")

    from fastapi import APIRouter
    router = APIRouter(prefix="/api")
    assert mount_erp_order_source_if_enabled(router, NoDatabase(), env={}) is False
    assert router.routes == []


def test_mount_is_independent_and_performs_no_reads_or_writes():
    fernet = Fernet(Fernet.generate_key())
    db = Database(fernet.encrypt(TOKEN.encode()))
    api = APIRouter(prefix="/api")
    assert mount_erp_order_source_if_enabled(api, db, env=environment()) is True
    assert db.reads == db.writes == []
    app = FastAPI()
    app.include_router(api)
    response = asyncio.run(send(app, b"{}", {"Content-Type": "application/json"}))
    assert response.status_code == 401
    assert db.reads == db.writes == []


@pytest.mark.parametrize("field,value", [
    ("MEZAN_ERP_SOURCE_ENABLED", "yes"), ("MEZAN_ERP_SOURCE_OWNER_ID", ""),
    ("MEZAN_ERP_SOURCE_HMAC_KEY", "wrong"), ("MEZAN_ERP_SOURCE_TENANT_ID", "other"),
    ("MEZAN_ERP_SOURCE_STORE_ID", "999"), ("MEZAN_ERP_SOURCE_COMPANY", "other"),
])
def test_invalid_enabled_config_refuses_without_secret(field, value):
    env = environment()
    env[field] = value
    with pytest.raises(ValueError, match="^erp_source_configuration_invalid$"):
        read_config(env)
    assert TOKEN not in repr(CONFIG) and CONFIG.secret.hex() not in repr(CONFIG)


def test_complete_original_round_trip_is_signed_and_business_state_unchanged(capsys, caplog):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        before = deepcopy((db.users.rows, db.salla_integrations.rows))
        request, body, headers = request_bytes()
        response = await send(make_app(db, factory, fernet), body, headers)
        assert response.status_code == 200
        verified = verify_source_response(response.content, expected_request=request,
            key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW.isoformat())
        assert verified["original_order"] == {**provider.header, "items": provider.items}
        assert verified["original_order"]["payment_actions"]["remaining_action"]["paid_amount"]["amount"] == "176.12"
        assert TOKEN not in response.text and CONFIG.secret.hex() not in response.text
        assert "no-store" in response.headers["cache-control"]
        assert response.headers["content-type"] == "application/json"
        assert (db.users.rows, db.salla_integrations.rows) == before
        assert set(db.writes) == {NONCES, RATES}
        assert len(provider.requests) == 6 and {m for m, _ in provider.requests} == {"GET"}
        assert not any("oauth" in path for _, path in provider.requests)
        assert len(db[NONCES].rows) == 1 and db[RATES].rows[0]["count"] == 1
        stored = repr((db[NONCES].rows, db[RATES].rows))
        assert OWNER not in stored and TOKEN not in stored and PRIVATE not in stored
        assert request["request_id"] not in stored
    with loopback_provider() as (provider, factory):
        asyncio.run(exercise(provider, factory))
    assert TOKEN not in caplog.text and PRIVATE not in caplog.text
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err and PRIVATE not in captured.out + captured.err


@pytest.mark.parametrize("change", ["signature", "key", "nonce", "store", "owner", "tenant", "company", "expired", "future"])
def test_wrong_auth_or_scope_never_reads_source_or_claims_nonce(change):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        updates = {"store": {"salla_store_id": "777"}, "owner": {"mezan_owner_id": "untrusted-owner"},
                   "tenant": {"tenant_id": "other"}, "company": {"company": "other"}}.get(change)
        at = NOW - timedelta(seconds=301) if change == "expired" else NOW + timedelta(seconds=31) if change == "future" else NOW
        _, body, headers = request_bytes(updates=updates, requested_at=at)
        if change in ("signature", "nonce"):
            headers["X-Mezan-ERP-" + change.title()] = "f" * 64
        elif change == "key":
            headers["X-Mezan-ERP-Key-Id"] = "wrong"
        response = await send(make_app(db, factory, fernet), body, headers)
        assert "X-Mezan-Erp-Observation-Field" not in response.headers
        assert "X-Mezan-Erp-Observation-Stage" not in response.headers
        assert response.status_code == 401 and response.json() == {"detail": "erp_source_unauthorized"}
        assert not provider.requests and not db.reads and not db.writes
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


@pytest.mark.parametrize("change", ["duplicate_auth", "duplicate_type", "cookie", "authorization", "query", "encoding", "wrong_type", "oversize"])
def test_http_envelope_is_strict_before_database_access(change):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        _, body, headers = request_bytes()
        path = SOURCE_PATH
        if change == "duplicate_auth":
            headers = [*headers.items(), ("x-mezan-erp-nonce", "0" * 64)]
        elif change == "duplicate_type":
            headers = [*headers.items(), ("content-type", "application/json")]
        elif change == "cookie":
            headers["Cookie"] = "access_token=" + TOKEN
        elif change == "authorization":
            headers["Authorization"] = "Bearer " + TOKEN
        elif change == "query":
            path += "?order_id=777"
        elif change == "encoding":
            headers["Content-Encoding"] = "gzip"
        elif change == "wrong_type":
            headers["Content-Type"] = "text/plain"
        else:
            body = b"x" * 8193
        response = await send(make_app(db, factory, fernet), body, headers, path=path)
        assert response.status_code == 401 and "no-store" in response.headers["cache-control"]
        assert not provider.requests and not db.reads and not db.writes
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


@pytest.mark.parametrize("change", ["disabled", "not_active", "deleted", "not_owner", "duplicate_owner", "wrong_store", "duplicate_integration", "ambiguous_store", "expired", "disconnected", "no_revision"])
def test_real_owner_and_store_binding_are_required_before_provider(change):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        owner, integration = db.users.rows[0], db.salla_integrations.rows[0]
        if change == "disabled": owner["disabled"] = True
        elif change == "not_active": owner["is_active"] = False
        elif change == "deleted": owner["deleted_at"] = NOW
        elif change == "not_owner": owner["role"] = "employee"
        elif change == "duplicate_owner": db.users.rows.append(deepcopy(owner))
        elif change == "wrong_store": integration["store_id"] = "777"
        elif change == "duplicate_integration": db.salla_integrations.rows.append(deepcopy(integration))
        elif change == "ambiguous_store":
            duplicate = {**integration, "_id": "another-row", "user_id": "another-owner"}
            db.salla_integrations.rows.append(duplicate)
        elif change == "expired": integration["expires_at"] = NOW
        elif change == "disconnected": integration["status"] = "needs_reauth"
        else: integration.pop("token_revision")
        _, body, headers = request_bytes()
        response = await send(make_app(db, factory, fernet), body, headers)
        assert response.status_code == 503 and response.json() == {"detail": "erp_source_unavailable"}
        assert not provider.requests and set(db.writes) <= {NONCES, RATES}
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


@pytest.mark.parametrize("mode", ["wrong_store", "wrong_order", "header_items", "deadline", "changed_header", "changed_items", "partial_items", "redirect"])
def test_complete_provider_evidence_is_required_before_signing(mode):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        provider.mode = mode
        _, body, headers = request_bytes()
        response = await send(make_app(db, factory, fernet), body, headers)
        assert response.status_code == 503 and response.json() == {"detail": "erp_source_unavailable"}
        assert PRIVATE not in response.text and TOKEN not in response.text and '"signature"' not in response.text
        expected = {"changed_header": "header", "changed_items": "items",
                    "header_items": "header_items", "deadline": "deadline"}.get(mode)
        assert response.headers.get("X-Mezan-Erp-Observation-Stage") == expected
        assert response.headers.get("X-Mezan-Erp-Observation-Field") == ("currency" if mode == "changed_header" else None)
        if expected:
            assert response.headers["X-Mezan-Erp-Source-Diagnostic"] == "observation_changed"
        if mode == "redirect": assert len(provider.requests) == 1
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


@pytest.mark.parametrize("change", ["revision", "token", "owner_disabled", "store", "expired", "new_binding"])
def test_binding_changes_during_read_prevent_signed_response(change):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        def alter():
            row = db.salla_integrations.rows[0]
            if change == "revision": row["token_revision"] = "revision-2"
            elif change == "token": row["access_token_encrypted"] = fernet.encrypt(TOKEN.encode())
            elif change == "owner_disabled": db.users.rows[0]["disabled"] = True
            elif change == "store": row["store_id"] = "777"
            elif change == "expired": row["expires_at"] = NOW
            else: db.salla_integrations.rows.append({**row, "_id": "new-binding", "user_id": "other-owner"})
        provider.on_last_header = alter
        _, body, headers = request_bytes()
        response = await send(make_app(db, factory, fernet), body, headers)
        assert response.status_code == 503 and response.json() == {"detail": "erp_source_unavailable"}
        assert len(provider.requests) == 6 and PRIVATE not in response.text and TOKEN not in response.text
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


def test_authentication_replay_is_atomic_and_fresh_requests_observe_again():
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        app = make_app(db, factory, fernet)
        _, body, headers = request_bytes()
        responses = await asyncio.gather(*(send(app, body, headers) for _ in range(8)))
        assert sorted(response.status_code for response in responses) == [200, *([401] * 7)]
        assert len(provider.requests) == 6
        _, next_body, next_headers = request_bytes(nonce=2)
        response = await send(app, next_body, next_headers)
        assert response.status_code == 200 and len(provider.requests) == 12
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


def test_rate_limit_is_shared_and_applies_before_source_read():
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        apps = [make_app(db, factory, fernet), make_app(db, factory, fernet)]
        responses = []
        for nonce in range(1, 8):
            _, body, headers = request_bytes(nonce=nonce)
            responses.append(await send(apps[nonce % 2], body, headers))
        assert [r.status_code for r in responses] == [200] * 6 + [429]
        assert len(provider.requests) == 36 and db[RATES].rows[0]["count"] == 7
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


@pytest.mark.parametrize("boundary", ["metadata", "binding", "decrypt", "reader"])
def test_private_exceptions_are_contained(boundary, capsys, caplog):
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        def secret_failure(*args, **kwargs):
            raise SystemExit(TOKEN + PRIVATE)
        db.write_error = boundary == "metadata"
        db.read_error = boundary == "binding"
        decrypt = secret_failure if boundary == "decrypt" else None
        if boundary == "reader": factory = secret_failure
        _, body, headers = request_bytes()
        response = await send(make_app(db, factory, fernet, decrypt=decrypt), body, headers)
        assert response.status_code == 503 and response.json() == {"detail": "erp_source_unavailable"}
        assert not provider.requests
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err + caplog.text
    assert PRIVATE not in captured.out + captured.err + caplog.text


def test_unpaid_order_and_missing_phone_remain_original_source_facts():
    async def exercise(provider, factory):
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        provider.header["payment_actions"]["remaining_action"] = {"has_remaining_amount": True}
        _, body, headers = request_bytes()
        response = await send(make_app(db, factory, fernet), body, headers)
        assert response.status_code == 200
        order = response.json()["original_order"]
        assert order["payment_actions"]["remaining_action"] == {"has_remaining_amount": True}
        assert "phone" not in order["customer"]
    with loopback_provider() as pair:
        asyncio.run(exercise(*pair))


@pytest.mark.parametrize("seconds,change,expected", [
    ((75119, 75118, 75117), None, 200),
    ((75119, 75118, 75117), "amount", 503),
    ((75119, 75118, 75117), "changed_items", 503),
    ((75119, 75118, 75117), "changed_header", 503),
    ((75119, 75118, 75119), None, 503),
    ((75119, 75118, 75000), None, 503),
    ((75119, 75118, None), None, 503),
    ((2, 1, 0), None, 503),
])
def test_countdown_requires_stable_deadline_and_business_fields(seconds, change, expected):
    with loopback_provider() as (provider, factory):
        provider.mode = change
        original = provider.payload
        tick = [0]

        def payload(path):
            value = original(path)
            if path.endswith("?format=light"):
                index = provider.header_count - 1
                value["data"]["pending_payment_ends_at"] = seconds[index]
                if change == "amount" and index == 2:
                    value["data"]["payment_actions"]["remaining_action"]["paid_amount"]["amount"] = "0"
            elif "/orders/items?" in path:
                tick[0] += 1
            return value

        provider.payload = payload
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        app = make_app(db, lambda **kw: factory(monotonic=lambda: tick[0], **kw), fernet)
        request, body, headers = request_bytes()
        response = asyncio.run(send(app, body, headers))
        assert response.status_code == expected
        if expected == 200:
            verified = verify_source_response(response.content, expected_request=request,
                key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW.isoformat())
            assert verified["original_order"] == {
                **provider.header, "pending_payment_ends_at": seconds[0], "items": provider.items}
            assert len(provider.requests) == 6
        else:
            assert "signature" not in response.text


@pytest.mark.parametrize("before,after,code", [
    ({"read": False}, {"read": 0}, "read"),
    ({"private-key": "private"}, {}, "other"),
    ({"amounts": {"total": 1}}, {"amounts": {"total": 2}}, "amounts"),
    ({"urls": None}, {}, "urls"),
    ({"read": False}, {"read": True, "status": "changed"}, "multiple"),
])
def test_header_field_is_bounded(before, after, code):
    from erp_order_source.countdown_reader import _changed_field
    from erp_order_source.service import SourceUnavailable
    assert _changed_field(before, after) == code
    assert SourceUnavailable("blocked", diagnostic="observation_changed",
                             stage="header", field="private-key").field is None


@pytest.mark.parametrize("change", [
    "rotate", "host", "scheme", "credentials", "missing", "new_key", "null",
    "nested", "amount", "payment", "status", "items", "third", "malformed",
])
def test_navigation_rotation_preserves_first_signed_observation(change):
    with loopback_provider() as (provider, factory):
        provider.header["urls"] = {"admin": "https://shop.test/orders/a?sig=one",
                                   "gift_confirmation": None}
        original = provider.payload
        if change == "items":
            provider.mode = "changed_items"

        def payload(path):
            value = original(path)
            if not path.endswith("?format=light") or provider.header_count == 1:
                return value
            data = value["data"]
            links = data["urls"]
            links["admin"] = "https://shop.test/orders/b?sig=" + str(provider.header_count)
            if change == "host":
                links["admin"] = "https://other.test/orders/a"
            elif change == "scheme":
                links["admin"] = "http://shop.test/orders/a"
            elif change == "credentials":
                links["admin"] = "https://buyer@shop.test/orders/a"
            elif change == "malformed":
                links["admin"] = "https://[invalid"
            elif change == "missing":
                del links["admin"]
            elif change == "new_key":
                links["extra"] = None
            elif change == "null":
                links["admin"] = None
            elif change == "nested":
                links["admin"] = {"amount": 1}
            elif change == "amount" or (change == "third" and provider.header_count == 3):
                data["amounts"]["total"]["amount"] = "0"
            elif change == "payment":
                data["payment_actions"] = {}
            elif change == "status":
                data["status"]["slug"] = "cancelled"
            return value

        provider.payload = payload
        fernet = Fernet(Fernet.generate_key())
        db = Database(fernet.encrypt(TOKEN.encode()))
        request, body, headers = request_bytes()
        response = asyncio.run(send(make_app(db, factory, fernet), body, headers))
        if change == "rotate":
            assert response.status_code == 200
            verified = verify_source_response(response.content, expected_request=request,
                key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW.isoformat())
            assert verified["original_order"] == {**provider.header, "items": provider.items}
            assert (provider.header_count, provider.item_count) == (3, 2)
        else:
            assert response.status_code == 503
            assert response.json() == {"detail": "erp_source_unavailable"}
            assert "shop.test" not in str(response.headers)
