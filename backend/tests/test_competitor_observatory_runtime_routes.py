"""Owner-scoped runtime settings without a web filesystem or browser worker."""
import asyncio
from copy import deepcopy

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.config_store import publish_runtime_configuration
from competitor_observatory.permissions import PAGE_ID
from competitor_observatory.preview_queue import PreviewQueue
from competitor_observatory.routes import make_observatory_router


def settings(owner, host="catalog.example", times=None):
    return {
        "version": 1, "timezone": "Asia/Riyadh",
        "schedule_times": times or ["01:15"], "user_ids": [owner],
        "profiles": [{"id": "synthetic", "host": host, "allowed_hosts": [host],
                      "list_paths": [r"^/list/?$"], "name": "Synthetic catalogue",
                      "sources": [{"url": f"https://{host}/list", "scope": "Synthetic list"}]}],
    }


async def application(monkeypatch):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_CONFIG", raising=False)
    db = AsyncMongoMockClient().db
    await db.users.insert_many([{"id": "owner-a", "role": "owner"}, {"id": "owner-b", "role": "owner"}])
    actors = {
        "a": {"id": "owner-a", "role": "owner"},
        "b": {"id": "owner-b", "role": "owner"},
        "reader": {"id": "reader-a", "role": "user", "created_by": "owner-a",
                   "web_page_access": {"owner_id": "owner-a", "grants": [{"id": PAGE_ID, "mode": "read"}]}},
        "manager": {"id": "manager-a", "role": "user", "created_by": "owner-a",
                    "web_page_access": {"owner_id": "owner-a", "grants": [{"id": PAGE_ID, "mode": "write"}]}},
        "denied": {"id": "denied", "role": "viewer"},
    }

    async def current_user(request: Request):
        actor = actors.get(request.headers.get("actor"))
        if actor is None:
            raise HTTPException(401)
        return deepcopy(actor)

    app = FastAPI()
    app.include_router(make_observatory_router(db, current_user), prefix="/api")
    return db, AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_runtime_settings_apply_only_to_the_authenticated_owner_and_staff(monkeypatch):
    db, client = await application(monkeypatch)
    await publish_runtime_configuration(db, "owner-a", settings("owner-a"))
    await publish_runtime_configuration(db, "owner-b", settings("owner-b", "second.example", ["02:25"]))
    async with client:
        one, two, reader = await asyncio.gather(*[
            client.get("/api/competitor-observatory/sources", headers={"actor": actor})
            for actor in ("a", "b", "reader")
        ])
    assert one.status_code == two.status_code == reader.status_code == 200
    assert one.json()["schedule"]["times"] == reader.json()["schedule"]["times"] == ["01:15"]
    assert two.json()["schedule"]["times"] == ["02:25"]
    for response in (one, two, reader):
        assert response.headers["cache-control"] == "private, no-store"
        assert "_runtime_config_sha256" not in response.text
        assert "list_paths" not in response.text
        assert "profiles" not in response.json()


@pytest.mark.asyncio
async def test_runtime_config_change_replaces_only_that_owners_cached_service(monkeypatch):
    db, client = await application(monkeypatch)
    await publish_runtime_configuration(db, "owner-a", settings("owner-a"))
    await publish_runtime_configuration(db, "owner-b", settings("owner-b", "second.example", ["02:25"]))
    async with client:
        before = await client.get("/api/competitor-observatory/sources", headers={"actor": "a"})
        await publish_runtime_configuration(db, "owner-a", settings("owner-a", times=["04:35"]))
        after, other = await asyncio.gather(
            client.get("/api/competitor-observatory/sources", headers={"actor": "a"}),
            client.get("/api/competitor-observatory/sources", headers={"actor": "b"}),
        )
    assert before.json()["schedule"]["times"] == ["01:15"]
    assert after.json()["schedule"]["times"] == ["04:35"]
    assert other.json()["schedule"]["times"] == ["02:25"]


@pytest.mark.asyncio
async def test_web_preview_and_save_use_the_external_queue_without_starting_a_browser(monkeypatch):
    db, client = await application(monkeypatch)
    await publish_runtime_configuration(db, "owner-a", settings("owner-a"))
    calls = []

    async def queued(self, owner, url, config):
        calls.append((owner, url, config["preview_transport"], config["profiles"][0]["host"]))
        return {"supported": True, "url": url, "profile_id": "synthetic", "store_name": "Synthetic catalogue",
                "scope": "Synthetic list", "sort": "best_selling", "sort_verified": True,
                "sample": [], "suggested_sources": []}

    async def forbidden(*args, **kwargs):
        raise AssertionError("web process must not launch a browser")

    monkeypatch.setattr(PreviewQueue, "preview", queued)
    monkeypatch.setattr("competitor_observatory.preview.preview_in_worker", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    async with client:
        response = await client.post("/api/competitor-observatory/sources/preview", headers={"actor": "manager"},
                                     json={"url": "https://catalog.example/list"})
        saved = await client.post("/api/competitor-observatory/sources", headers={"actor": "manager"},
                                  json={"url": "https://catalog.example/list"})
    assert response.status_code == 200 and response.json()["sort_verified"]
    assert saved.status_code == 201 and saved.json()["user_id"] == "owner-a"
    assert calls == [("owner-a", "https://catalog.example/list", "mongo_queue", "catalog.example")] * 2
    assert await db.competitor_observatory_runs.count_documents({}) == 0
    assert await db.competitor_observatory_snapshots.count_documents({}) == 0


@pytest.mark.asyncio
async def test_unauthorized_requests_do_not_load_private_runtime_settings(monkeypatch):
    db, client = await application(monkeypatch)

    async def forbidden(*args, **kwargs):
        raise AssertionError("authorization must precede private settings")

    monkeypatch.setattr("competitor_observatory.config_store.load_runtime_configuration", forbidden)
    async with client:
        denied = await client.get("/api/competitor-observatory/sources", headers={"actor": "denied"})
        reader_write = await client.post("/api/competitor-observatory/sources/preview", headers={"actor": "reader"},
                                        json={"url": "https://catalog.example/list"})
        unsigned = await client.get("/api/competitor-observatory/sources")
    assert denied.status_code == reader_write.status_code == 403
    assert unsigned.status_code == 401


@pytest.mark.asyncio
async def test_runtime_configuration_failure_is_private_and_owner_local(monkeypatch):
    db, client = await application(monkeypatch)
    from competitor_observatory.config_store import load_runtime_configuration

    async def failing(database, owner):
        if owner == "owner-a":
            raise ValueError("synthetic-private-settings-do-not-echo")
        return await load_runtime_configuration(database, owner)

    monkeypatch.setattr("competitor_observatory.config_store.load_runtime_configuration", failing)
    async with client:
        bad = await client.get("/api/competitor-observatory/sources", headers={"actor": "a"})
        unaffected = await client.get("/api/competitor-observatory/sources", headers={"actor": "b"})
    assert bad.status_code == 503
    assert bad.json() == {"detail": {"code": "observatory_configuration_unavailable"}}
    assert "do-not-echo" not in bad.text
    assert unaffected.status_code == 200 and unaffected.json()["schedule"]["times"] == []
