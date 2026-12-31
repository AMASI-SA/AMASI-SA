"""Real loopback Mongo + ASGI web + separate worker; only the browser is fake.

No server.py import, listening HTTP server, external store request or production
credential fallback is involved. The child entry point is test-only and refuses
anything except the explicit loopback Mongo and our generated database names.
"""
from __future__ import annotations

import asyncio
import builtins
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import signal
import sys
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.uri_parser import parse_uri

from competitor_observatory import preview, preview_queue
from competitor_observatory.config_store import load_runtime_configuration, publish_runtime_configuration
from competitor_observatory.preview import PreviewWorkerError
from competitor_observatory.preview_queue import PreviewQueue
from competitor_observatory.routes import make_observatory_router
from competitor_observatory.service import RUNS, SNAPSHOTS, SOURCES


_SPAWN_TEST_WORKER = asyncio.create_subprocess_exec
_TEST_MONGO_ENV = "COMPETITOR_OBSERVATORY_TEST_MONGO_URL"
_TEST_DB_ENV = "COMPETITOR_OBSERVATORY_INTEGRATION_TEST_DB"
_DB_PATTERN = re.compile(r"co_runtime_it_[0-9a-f]{32}")
_OWNERS = ("integration-owner-a", "integration-owner-b")
_EVENTS = "integration_browser_events"
_CONTROLS = "integration_browser_controls"
_PROFILE_MARKER = ".synthetic-worker-selector-v1"
_SECRET_MARKER = "synthetic-private-worker-value"
# True-loopback CI keeps the original 30s bound. A developer exercising an
# explicitly forwarded loopback test server can opt into a longer, still
# bounded request deadline without weakening the queue's production limit.
_TIMEOUT = int(os.environ.get("COMPETITOR_OBSERVATORY_INTEGRATION_TIMEOUT_SECONDS", "30"))
if not 30 <= _TIMEOUT <= 180:
    raise ValueError("Integration request timeout must be between 30 and 180 seconds")
_REQUEST_BOUND = max(45, _TIMEOUT + 15)
_PARALLEL_BOUND = max(60, _TIMEOUT + 30)


def _loopback_uri():
    value = os.environ.get(_TEST_MONGO_ENV)
    if not value:
        return None
    try:
        if urlsplit(value).scheme != "mongodb":
            raise ValueError
        parsed = parse_uri(value)
        nodes = parsed["nodelist"]
        if len(nodes) != 1 or nodes[0][0] not in {"127.0.0.1", "localhost", "::1"} or parsed.get("database"):
            raise ValueError
    except Exception:
        raise AssertionError("An explicit loopback-only disposable Mongo URI without a database is required") from None
    return value


def _configuration(marker=_PROFILE_MARKER):
    return {"version": 1, "user_ids": list(_OWNERS), "timezone": "Asia/Riyadh", "schedule_times": [],
            "mongo_url": _SECRET_MARKER, "operator_token": _SECRET_MARKER,
            "profiles": [{"id": "integration-synthetic", "host": "catalog.example",
                          "store_name": "Synthetic catalogue", "allowed_hosts": ["catalog.example"],
                          "list_paths": [r"^/list/?$"], "entry_paths": ["/"], "default_list_path": "/list",
                          "selectors": {"title": marker}, "max_seconds": 60,
                          "_private_probe_dir": "/private/synthetic-must-not-reach-child",
                          "sources": [{"url": "https://catalog.example/list", "scope": "Synthetic list"}]}]}


def _url(tag):
    return "https://catalog.example/list?intent=" + tag


def _headers(owner_index, key):
    return {"actor": str(owner_index), "Idempotency-Key": key}


def _keys(value):
    if isinstance(value, dict):
        return set(value) | set().union(*(_keys(item) for item in value.values()), set())
    if isinstance(value, list):
        return set().union(*(_keys(item) for item in value), set())
    return set()


async def _until(predicate, *, timeout=45):
    async def poll():
        while not await predicate():
            await asyncio.sleep(.1)
    await asyncio.wait_for(poll(), timeout)


async def _stop_process(process, *, crash=False):
    if process.returncode is None:
        try:
            if os.name == "nt":
                # Windows venv Python may be a launcher plus interpreter. Stop
                # this explicitly owned tree, never unrelated Python processes.
                taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
                cleanup = await _SPAWN_TEST_WORKER(str(taskkill), "/PID", str(process.pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=0x08000000)
                await asyncio.wait_for(cleanup.wait(), 10)
            else:
                process.kill() if crash else process.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), 10)
        except asyncio.TimeoutError:
            process.kill()
            await asyncio.wait_for(process.wait(), 10)


class _Runtime:
    def __init__(self, uri, database, client):
        self.uri, self.database, self.client = uri, database, client
        self.db = client[database]
        self.processes, self.requests = [], []
        self.http = None
        self.spawn_attempts = 0
        self.browser_import_attempts = 0

    async def start_worker(self, config, *, request_timeout=_TIMEOUT, lease_seconds=5):
        # Only this explicit test launcher retains the original spawn callable.
        # The web app's create_subprocess_exec is replaced with a hard failure.
        env = {key: value for key, value in os.environ.items() if key.upper() in {
            "SYSTEMROOT", "WINDIR", "PATH", "HOME", "USERPROFILE", "TEMP", "TMP", "LOCALAPPDATA"}}
        env.update({_TEST_MONGO_ENV: self.uri, _TEST_DB_ENV: self.database,
                    "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                    "COMPETITOR_OBSERVATORY_WORKER_PYTHON": sys.executable,
                    "COMPETITOR_OBSERVATORY_MONGO_URL": self.uri,
                    "COMPETITOR_OBSERVATORY_DB_NAME": self.database,
                    "MONGO_URL": _SECRET_MARKER, "JWT_SECRET": _SECRET_MARKER})
        process = None
        try:
            process = await _SPAWN_TEST_WORKER(
                sys.executable, "-B", str(Path(__file__).resolve()), "--synthetic-preview-worker",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=env,
                cwd=str(Path(__file__).resolve().parents[1]),
                **({"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}))
            # Register ownership before any startup handshake can fail.
            self.processes.append(process)
            payload = {"config": config, "request_timeout": request_timeout, "lease_seconds": lease_seconds}
            process.stdin.write(json.dumps(payload).encode("utf-8"))
            await process.stdin.drain()
            process.stdin.close()
            raw = await asyncio.wait_for(process.stdout.readline(), 30)
            assert json.loads(raw) == {"ready": True}, "Synthetic worker failed its bounded startup handshake"
            assert process.returncode is None
            return process
        except BaseException:
            if process is not None:
                await _stop_process(process, crash=True)
            raise

    def post(self, path, *, owner, key, url):
        task = asyncio.create_task(self.http.post(path, headers=_headers(owner, key), json={"url": url}))
        self.requests.append(task)
        return task

    async def events(self, tag):
        return await self.db[_EVENTS].find({"tag": tag}).sort("_id", 1).to_list(20)

    async def wait_for_events(self, tag, count=1):
        async def enough():
            return await self.db[_EVENTS].count_documents({"tag": tag}) >= count
        await _until(enough)
        return await self.events(tag)


@pytest_asyncio.fixture
async def runtime(monkeypatch):
    uri = _loopback_uri()
    if uri is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("CI must supply the explicit loopback Mongo service; integration cannot be skipped")
        pytest.skip("Local integration requires the explicit loopback-only test Mongo service")
    database = "co_runtime_it_" + uuid4().hex
    assert _DB_PATTERN.fullmatch(database) and len(database.encode()) < 63
    client, state = None, None
    try:
        client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=10000,
                                   connectTimeoutMS=10000, socketTimeoutMS=20000, maxPoolSize=8)
        try:
            await asyncio.wait_for(client.admin.command("ping"), 15)
        except Exception:
            raise AssertionError("Explicit loopback Mongo was provided but is unavailable") from None
        state = _Runtime(uri, database, client)
        monkeypatch.delenv("COMPETITOR_OBSERVATORY_CONFIG", raising=False)
        monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
        monkeypatch.delenv("COMPETITOR_OBSERVATORY_MONGO_URL", raising=False)
        monkeypatch.delenv("COMPETITOR_OBSERVATORY_DB_NAME", raising=False)
        monkeypatch.setattr(preview_queue, "REQUEST_TIMEOUT_SECONDS", _TIMEOUT)
        monkeypatch.setattr(preview_queue, "POLL_SECONDS", .1)
        monkeypatch.setattr(preview_queue, "MAX_POLL_SECONDS", .25)
        await state.db.users.insert_many([{"id": owner, "role": "owner"} for owner in _OWNERS])

        async def current_user(request: Request):
            try:
                owner = _OWNERS[int(request.headers["actor"])]
            except (KeyError, ValueError, IndexError):
                raise HTTPException(401) from None
            return {"id": owner, "role": "owner"}

        app = FastAPI()
        app.include_router(make_observatory_router(state.db, current_user), prefix="/api")
        state.http = AsyncClient(transport=ASGITransport(app=app), base_url="http://synthetic-asgi")

        async def forbidden_spawn(*args, **kwargs):
            state.spawn_attempts += 1
            raise AssertionError("The web process must never spawn a browser or local preview worker")

        async def forbidden_preview(*args, **kwargs):
            raise AssertionError("Web preview must use the external queue")

        original_import = builtins.__import__

        def no_web_browser_import(name, *args, **kwargs):
            if name == "playwright" or name.startswith("playwright."):
                state.browser_import_attempts += 1
                raise AssertionError("Playwright is unavailable to the synthetic web process")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden_spawn)
        monkeypatch.setattr(preview, "preview_in_worker", forbidden_preview)
        monkeypatch.setattr(builtins, "__import__", no_web_browser_import)
        yield state
        assert state.spawn_attempts == state.browser_import_attempts == 0
    finally:
        # Cancel HTTP waiters, then stop every owned process, then drop ONLY our
        # generated database. Never touch the test server/container/tunnel.
        if state is not None:
            for task in state.requests:
                if not task.done():
                    task.cancel()
            if state.requests:
                await asyncio.gather(*state.requests, return_exceptions=True)
            for process in state.processes:
                await _stop_process(process)
            if state.http is not None:
                await state.http.aclose()
        if client is not None:
            try:
                assert _DB_PATTERN.fullmatch(database) and len(database.encode()) < 63
                await asyncio.wait_for(client.drop_database(database), 20)
            finally:
                client.close()


async def _publish_both(runtime, config):
    for owner in _OWNERS:
        await publish_runtime_configuration(runtime.db, owner, config)
    web = await load_runtime_configuration(runtime.db, _OWNERS[0])
    encoded = json.dumps(web)
    assert _PROFILE_MARKER not in encoded and _SECRET_MARKER not in encoded
    assert "selectors" not in _keys(web) and "user_ids" not in _keys(web)
    assert web["preview_transport"] == "mongo_queue"
    return web


@pytest.mark.asyncio
async def test_actual_mongo_http_preview_save_owner_isolation_and_filtered_external_worker(runtime):
    config = _configuration()
    await _publish_both(runtime, config)
    await runtime.start_worker(config)
    path = "/api/competitor-observatory/sources/preview"
    # Same intent key is independent across the two authenticated owners.
    one, two = await asyncio.wait_for(asyncio.gather(
        runtime.post(path, owner=0, key="shared-intent", url=_url("alpha")),
        runtime.post(path, owner=1, key="shared-intent", url=_url("beta"))), _PARALLEL_BOUND)
    assert one.status_code == two.status_code == 200
    assert one.json()["sample"][0]["product_id"] == "synthetic-alpha"
    assert two.json()["sample"][0]["product_id"] == "synthetic-beta"
    assert await runtime.db[SOURCES].count_documents({}) == 0
    assert await runtime.db[RUNS].count_documents({}) == await runtime.db[SNAPSHOTS].count_documents({}) == 0
    for response in (one, two):
        assert response.headers["cache-control"] == "private, no-store"
        assert _SECRET_MARKER not in response.text and _PROFILE_MARKER not in response.text

    saved_a, saved_b = await asyncio.wait_for(asyncio.gather(
        runtime.post("/api/competitor-observatory/sources", owner=0, key="shared-intent", url=_url("alpha")),
        runtime.post("/api/competitor-observatory/sources", owner=1, key="shared-intent", url=_url("beta"))), _PARALLEL_BOUND)
    assert saved_a.status_code == saved_b.status_code == 201
    assert saved_a.json()["user_id"] == _OWNERS[0] and saved_b.json()["user_id"] == _OWNERS[1]
    assert len(await runtime.events("alpha")) == len(await runtime.events("beta")) == 1
    for owner, saved in enumerate((saved_a, saved_b)):
        sources = await runtime.http.get("/api/competitor-observatory/sources", headers={"actor": str(owner)})
        assert sources.status_code == 200 and [s["id"] for s in sources.json()["sources"]] == [saved.json()["id"]]
    denied = await runtime.http.get("/api/competitor-observatory/report", headers={"actor": "1"},
                                    params={"source_id": saved_a.json()["id"]})
    assert denied.status_code == 404
    conflict = await runtime.post(path, owner=0, key="shared-intent", url=_url("different"))
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "preview_request_key_conflict"
    assert await runtime.db[RUNS].count_documents({}) == await runtime.db[SNAPSHOTS].count_documents({}) == 0
    events = await runtime.db[_EVENTS].find({}).to_list(10)
    assert len(events) == 2
    assert all(e["environment_safe"] and e["stdin_safe"] and e["selector"] == _PROFILE_MARKER for e in events)


@pytest.mark.asyncio
async def test_actual_mongo_http_bounded_outage_then_worker_restart_recovers_original_waiter(runtime, monkeypatch):
    config = _configuration()
    await _publish_both(runtime, config)
    monkeypatch.setattr(preview_queue, "REQUEST_TIMEOUT_SECONDS", 6)
    started = time.monotonic()
    absent = await asyncio.wait_for(runtime.post("/api/competitor-observatory/sources/preview",
        owner=0, key="outage-intent", url=_url("outage")), 20)
    assert absent.status_code == 503 and absent.json()["detail"]["code"] == "preview_worker_timeout"
    assert time.monotonic() - started < 20
    assert await runtime.db[preview_queue.WORKERS].count_documents({}) == 0
    assert await runtime.db[_EVENTS].count_documents({}) == 0
    monkeypatch.setattr(preview_queue, "REQUEST_TIMEOUT_SECONDS", _TIMEOUT)
    process = await runtime.start_worker(config)
    # An expired logical intent retains its safe outcome instead of silently
    # starting another browser. A new explicit intent can recover normally.
    repeated = await asyncio.wait_for(runtime.post("/api/competitor-observatory/sources/preview",
        owner=0, key="outage-intent", url=_url("outage")), 20)
    assert repeated.status_code == 503 and repeated.json()["detail"]["code"] == "preview_worker_timeout"
    assert await runtime.db[_EVENTS].count_documents({"tag": "outage"}) == 0
    recovered = await asyncio.wait_for(runtime.post("/api/competitor-observatory/sources/preview",
        owner=0, key="new-outage-intent", url=_url("outage")), _REQUEST_BOUND)
    assert recovered.status_code == 200

    await runtime.db[_CONTROLS].update_one({"_id": "restart"}, {"$set": {"hold": True}}, upsert=True)
    original = runtime.post("/api/competitor-observatory/sources/preview", owner=0,
                            key="restart-intent", url=_url("restart"))
    await runtime.wait_for_events("restart")
    await _stop_process(process, crash=True)
    await runtime.db[_CONTROLS].update_one({"_id": "restart"}, {"$set": {"hold": False}})
    await runtime.start_worker(config)
    response = await asyncio.wait_for(original, _REQUEST_BOUND)
    assert response.status_code == 200, {"response": response.json(), "events": await runtime.events("restart")}
    assert response.json()["sample"][0]["product_id"] == "synthetic-restart"
    assert len(await runtime.events("restart")) == 2, "The abandoned lease must be retried once by the replacement process"
    assert await runtime.db[RUNS].count_documents({}) == await runtime.db[SNAPSHOTS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_actual_mongo_http_stale_web_and_worker_policy_rejected_then_new_worker_succeeds(runtime):
    config = _configuration()
    old_runtime = await _publish_both(runtime, config)
    process = await runtime.start_worker(config)
    changed = _configuration(".synthetic-worker-selector-v2")
    await _publish_both(runtime, changed)
    current = await load_runtime_configuration(runtime.db, _OWNERS[0])
    assert current["_web_policy_sha256"] == old_runtime["_web_policy_sha256"]
    assert current["_runtime_config_sha256"] != old_runtime["_runtime_config_sha256"]
    with pytest.raises(PreviewWorkerError) as error:
        await PreviewQueue(runtime.db).preview(_OWNERS[0], _url("stale"), old_runtime, request_key="stale-web-intent")
    assert error.value.code == "preview_configuration_changed"
    rejected = await asyncio.wait_for(runtime.post("/api/competitor-observatory/sources/preview",
        owner=0, key="stale-worker-intent", url=_url("stale")), _REQUEST_BOUND)
    assert rejected.status_code == 503 and rejected.json()["detail"]["code"] == "preview_configuration_changed"
    assert await runtime.db[_EVENTS].count_documents({}) == 0
    await _stop_process(process)
    await runtime.start_worker(changed)
    fresh = await asyncio.wait_for(runtime.post("/api/competitor-observatory/sources/preview",
        owner=0, key="fresh-worker-intent", url=_url("fresh")), _REQUEST_BOUND)
    assert fresh.status_code == 200, {"response": fresh.json(), "events": await runtime.events("fresh")}
    assert fresh.json()["sample"][0]["product_id"] == "synthetic-fresh"
    event = (await runtime.events("fresh"))[0]
    assert event["selector"] == ".synthetic-worker-selector-v2" and event["environment_safe"] and event["stdin_safe"]
    assert await runtime.db[SOURCES].count_documents({}) == 0
    assert await runtime.db[RUNS].count_documents({}) == await runtime.db[SNAPSHOTS].count_documents({}) == 0


async def _synthetic_worker_main():
    uri, database = _loopback_uri(), os.environ.get(_TEST_DB_ENV, "")
    if uri is None or not _DB_PATTERN.fullmatch(database) or len(database.encode()) >= 63:
        return 2
    payload = json.loads(sys.stdin.buffer.read(300_001))
    config = payload["config"]
    preview_queue.REQUEST_TIMEOUT_SECONDS = payload["request_timeout"]
    preview_queue.WORKER_LEASE_SECONDS = payload["lease_seconds"]
    preview_queue.WORKER_POLL_SECONDS = .2
    preview_queue.POLL_SECONDS = .1
    preview_queue.MAX_POLL_SECONDS = .25
    client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=10000,
                               connectTimeoutMS=10000, socketTimeoutMS=20000, maxPoolSize=6)
    db = client[database]
    stop = asyncio.Event()
    owned_boundaries = set()

    class BoundaryProcess:
        """Only this process boundary is synthetic; exchange/filtering is real."""
        def __init__(self, environment):
            self.environment, self.returncode = environment, None
            self.stdout, self.done = asyncio.StreamReader(), asyncio.Event()
            self.data, self.task = bytearray(), None
            self.stdin = self
            owned_boundaries.add(self)

        def write(self, raw):
            self.data.extend(raw)

        async def drain(self):
            pass

        def close(self):
            self.task = asyncio.create_task(self.finish())

        async def finish(self):
            try:
                request = json.loads(self.data)
                profile = request["config"]["profiles"][0]
                tag = parse_qs(urlsplit(request["url"]).query).get("intent", ["default"])[0]
                environment_safe = not any("MONGO" in key or "JWT" in key or "DB_NAME" in key for key in self.environment)
                environment_safe = environment_safe and uri not in self.environment.values() and database not in self.environment.values()
                encoded = json.dumps(request["config"])
                stdin_safe = not {"user_ids", "user_id", "operator_token", "mongo_url", "_private_probe_dir"} & _keys(request["config"])
                stdin_safe = bool(stdin_safe and _SECRET_MARKER not in encoded and uri not in encoded and database not in encoded)
                await db[_EVENTS].insert_one({"tag": tag, "worker_pid": os.getpid(), "environment_safe": environment_safe,
                    "stdin_safe": stdin_safe, "selector": profile.get("selectors", {}).get("title")})
                assert environment_safe and stdin_safe
                while (await db[_CONTROLS].find_one({"_id": tag}) or {}).get("hold"):
                    await asyncio.sleep(.1)
                response = {"supported": True, "sort_verified": True, "sort": "best_selling", "url": request["url"],
                    "profile_id": profile["id"], "store_name": "Synthetic catalogue", "scope": "Synthetic " + tag,
                    "scope_kind": "global", "source_values": [], "suggested_sources": [], "evidence": {"synthetic_boundary": True},
                    "sample": [{"product_id": "synthetic-" + tag, "title": "Synthetic " + tag, "rank": 1,
                                "url": "https://catalog.example/product/" + tag,
                                "image_url": "https://catalog.example/image.png"}]}
                self.stdout.feed_data(json.dumps(response).encode())
                self.returncode = 0
            except asyncio.CancelledError:
                self.returncode = -15
                raise
            except Exception:
                self.returncode = 2
            finally:
                self.stdout.feed_eof()
                self.done.set()
                owned_boundaries.discard(self)

        async def wait(self):
            await self.done.wait()
            return self.returncode

    async def browser_boundary(*args, **kwargs):
        assert args == (sys.executable, "-m", "competitor_observatory.preview", "--worker")
        return BoundaryProcess(kwargs["env"])

    async def terminate_boundary(process):
        if process.task is not None and not process.task.done():
            process.task.cancel()
            await asyncio.gather(process.task, return_exceptions=True)
        elif not process.done.is_set():
            process.returncode = -15
            process.stdout.feed_eof()
            process.done.set()

    # Real preview bridge builds its minimal environment and JSON request. Only
    # the final OS/browser boundary and its corresponding cleanup are replaced.
    asyncio.create_subprocess_exec = browser_boundary
    preview._terminate = terminate_boundary
    try:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        queue = PreviewQueue(db)
        await queue.initialize()
        print(json.dumps({"ready": True}), flush=True)
        while not stop.is_set():
            await queue.run_pending(config["user_ids"], config, limit=2)
            try:
                await asyncio.wait_for(stop.wait(), .05)
            except asyncio.TimeoutError:
                pass
        return 0
    finally:
        for boundary in tuple(owned_boundaries):
            await terminate_boundary(boundary)
        client.close()


if __name__ == "__main__":
    if sys.argv[1:] != ["--synthetic-preview-worker"]:
        raise SystemExit(2)
    try:
        raise SystemExit(asyncio.run(_synthetic_worker_main()))
    except Exception:
        print(json.dumps({"error": "synthetic_worker_failed"}), flush=True)
        raise SystemExit(1)
