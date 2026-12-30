from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient
from openpyxl import load_workbook

from competitor_observatory.permissions import PAGE_ID
from competitor_observatory.routes import make_observatory_router
from competitor_observatory.service import ObservatoryService


class SyntheticCollector:
    def __init__(self):
        self.calls = 0
        self.previews = 0
        self.complete = True
        self.products = [
            {"product_id": "p1", "title": "قطعة اصطناعية أولى", "url": "https://catalog.example/p1", "image_url": None,
             "rank": 1, "price": 20, "currency": "SAR", "availability": None, "rating": None, "rating_count": None},
            {"product_id": "p2", "title": "قطعة اصطناعية ثانية", "url": "https://catalog.example/p2", "image_url": None,
             "rank": 2, "price": 25, "currency": "SAR", "availability": "available", "rating": 4.5, "rating_count": 10},
        ]

    async def preview_source(self, url, config):
        self.previews += 1
        return {"supported": True, "url": url, "profile_id": "synthetic", "store_name": "متجر اصطناعي",
                "scope": "قائمة تجريبية", "sort": "best_selling", "sort_verified": True,
                "sample": deepcopy(self.products), "suggested_sources": []}

    async def collect_source(self, source, config):
        self.calls += 1
        return {"products": deepcopy(self.products), "complete": self.complete, "sort_verified": True,
                "evidence": {"exhausted": self.complete}}


def staff(mode):
    return {"id": "staff-" + mode, "created_by": "owner-a", "role": "user",
            "web_page_access": {"owner_id": "owner-a", "grants": [{"id": PAGE_ID, "mode": mode}]}}


async def fixture():
    db = AsyncMongoMockClient().db
    await db.users.insert_many([{"id": "owner-a", "role": "owner"}, {"id": "owner-b", "role": "owner"}])
    collector = SyntheticCollector()
    service = ObservatoryService(db, collector=collector, config={"profiles": [], "schedule_times": []})
    actors = {"owner-a": {"id": "owner-a", "role": "owner"}, "owner-b": {"id": "owner-b", "role": "owner"},
              "reader": staff("read"), "manager": staff("write"), "denied": {"id": "no", "role": "viewer"}}

    async def current_user(request: Request):
        actor = actors.get(request.headers.get("actor"))
        if not actor:
            raise HTTPException(401)
        return actor

    app = FastAPI()
    app.include_router(make_observatory_router(db, current_user, service=service), prefix="/api")
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    return db, collector, service, client


@pytest.mark.asyncio
async def test_http_workflow_jobs_reports_history_flags_exports_and_isolation():
    db, collector, service, client = await fixture()
    async with client:
        client.headers["actor"] = "manager"
        created = await client.post("/api/competitor-observatory/sources", json={"url": "https://catalog.example/list"})
        assert created.status_code == 201, created.text
        source = created.json()
        source_id = source["id"]
        assert source["user_id"] == "owner-a"
        queued = await client.post(f"/api/competitor-observatory/sources/{source_id}/runs", headers={"Idempotency-Key": "round-one"})
        again = await client.post(f"/api/competitor-observatory/sources/{source_id}/runs", headers={"Idempotency-Key": "round-one"})
        assert queued.status_code == again.status_code == 202
        assert queued.json()["id"] == again.json()["id"]
        assert collector.calls == 0  # The web request never performs the collection.
        await service.run_pending(user_id="owner-a", now=datetime(2026, 1, 1, 12, tzinfo=timezone.utc))
        initial = (await client.get("/api/competitor-observatory/report")).json()
        assert initial["comparison"]["baseline_only"]
        assert all(row["delta_rank"] is None for row in initial["products"])
        collector.complete = False
        partial = await client.post(f"/api/competitor-observatory/sources/{source_id}/runs", headers={"Idempotency-Key": "round-partial"})
        await service.run_pending(user_id="owner-a", now=datetime(2026, 1, 1, 18, tzinfo=timezone.utc))
        after_partial = (await client.get("/api/competitor-observatory/report")).json()
        assert after_partial["comparison"]["current_at"] == initial["comparison"]["current_at"]
        assert after_partial["comparison"]["baseline_only"]
        alerts = (await client.get("/api/competitor-observatory/alerts")).json()["alerts"]
        assert {item["type"] for item in alerts if item["run_id"] == partial.json()["id"]} == {"collection_failure"}
        collector.complete = True
        collector.products.reverse()
        for index, product in enumerate(collector.products, 1):
            product["rank"] = index
        collector.products[0]["price"] = 23
        await client.post(f"/api/competitor-observatory/sources/{source_id}/runs", headers={"Idempotency-Key": "round-two"})
        await service.run_pending(user_id="owner-a", now=datetime(2026, 1, 1, 20, tzinfo=timezone.utc))
        response = await client.get("/api/competitor-observatory/report", params={"user_id": "owner-b"})
        report = response.json()
        assert response.headers["cache-control"] == "private, no-store"
        assert {row["source_id"] for row in report["products"]} == {source_id}
        assert report["products"][0]["delta_rank"] == 1
        assert report["products"][0]["price_delta"] == -2
        assert report["comparison"]["gap_hours"] == 8
        path = f"/api/competitor-observatory/products/{source_id}/p2"
        result = await client.patch(path + "/flags", json={"favorite": True, "candidate": True})
        assert result.status_code == 200
        assert len((await client.get("/api/competitor-observatory/report?filter=favorites")).json()["products"]) == 1
        history = (await client.get(path + "/history")).json()
        assert [point["rank"] for point in history["points"]] == [2, 1]
        exported = await client.get("/api/competitor-observatory/export.xlsx")
        assert exported.status_code == 200
        assert "private, no-store" == exported.headers["cache-control"]
        wb = load_workbook(BytesIO(exported.content))
        assert wb["مرصد المنتجات"]["D2"].value == 1
        assert (await client.get("/api/competitor-observatory/export.pdf")).content.startswith(b"%PDF-")
        client.headers["actor"] = "owner-b"
        assert (await client.get("/api/competitor-observatory/report")).json()["products"] == []
        assert (await client.patch(f"/api/competitor-observatory/sources/{source_id}", json={"enabled": False})).status_code == 404
        assert (await client.get(path + "/history")).status_code == 404
        assert set(await db.list_collection_names()) <= {"users", "competitor_observatory_sources", "competitor_observatory_runs",
            "competitor_observatory_snapshots", "competitor_observatory_flags", "competitor_observatory_alerts", "competitor_observatory_imports"}


@pytest.mark.asyncio
async def test_reader_and_denied_identity_cannot_trigger_network_or_mutate():
    db, collector, service, client = await fixture()
    async with client:
        assert (await client.get("/api/competitor-observatory/report")).status_code == 401
        client.headers["actor"] = "reader"
        assert (await client.get("/api/competitor-observatory/sources")).status_code == 200
        assert (await client.post("/api/competitor-observatory/sources/preview", json={"url": "https://catalog.example/list"})).status_code == 403
        assert collector.previews == 0
        assert (await client.post("/api/competitor-observatory/archive/preview", json={"archive": {}})).status_code == 403
        client.headers["actor"] = "denied"
        assert (await client.get("/api/competitor-observatory/report")).status_code == 403
        assert await db.competitor_observatory_runs.count_documents({}) == 0


@pytest.mark.asyncio
async def test_strict_payloads_timezone_validation_and_archive_preview_before_import():
    db, collector, service, client = await fixture()
    async with client:
        client.headers["actor"] = "owner-a"
        assert (await client.post("/api/competitor-observatory/sources", json={
            "url": "https://catalog.example/list", "user_id": "owner-b"})).status_code == 422
        assert (await client.patch("/api/competitor-observatory/sources/id", json={"enabled": "false"})).status_code == 422
        assert (await client.get("/api/competitor-observatory/report?comparison=custom")).status_code == 422
        assert (await client.get("/api/competitor-observatory/report?baseline_at=2026-01-01T12:00:00")).status_code == 422
        assert (await client.post("/api/competitor-observatory/archive/import", json={"preview_token": "not-a-real-preview"})).status_code == 409
        preview = await client.post("/api/competitor-observatory/archive/preview", json={"archive": {"old_format": True}})
        assert preview.status_code == 200 and preview.json()["compatible"] is False
        assert await db.competitor_observatory_snapshots.count_documents({}) == 0
        assert (await client.post("/api/competitor-observatory/worker/run")).status_code == 404


@pytest.mark.asyncio
async def test_batch_preserves_successes_and_reports_worker_or_validation_failures():
    from competitor_observatory.preview import PreviewWorkerError

    db, collector, service, client = await fixture()
    original = collector.preview_source

    async def preview(url, config):
        if url.endswith("busy"):
            raise PreviewWorkerError("preview_worker_busy")
        if url.endswith("invalid"):
            raise ValueError("invalid")
        return await original(url, config)

    collector.preview_source = preview
    async with client:
        client.headers["actor"] = "manager"
        result = await client.post("/api/competitor-observatory/sources/batch", json={"sources": [
            {"url": "https://catalog.example/list"}, {"url": "https://catalog.example/busy"},
            {"url": "https://catalog.example/invalid"},
        ]})
        assert result.status_code == 201
        assert len(result.json()["sources"]) == 1
        assert result.json()["errors"] == [{"index": 1, "code": "preview_worker_busy"},
                                           {"index": 2, "code": "observatory_invalid_request"}]
        assert await db.competitor_observatory_sources.count_documents({"user_id": "owner-a"}) == 1
