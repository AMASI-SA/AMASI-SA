"""Large provider catalogs stay off the request path, with fresh city rechecks."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from mongomock_motor import AsyncMongoMockClient

from salla_order_creation import city_catalog, order_options


class Provider:
    def __init__(self, total=1356):
        self.total = total
        self.calls = []
        self.wrong = None

    async def integration(self, db, owner):
        return {"status": "connected", "scope": "metadata.read"}

    async def request(self, db, owner, method, path, *, params):
        assert method == "GET"
        page = params["page"]
        self.calls.append((owner, path, page))
        if path == "/countries":
            return {"data": [{"id": 100, "code": "SA", "name": "السعودية"}]}
        if path == "/cities/4294967296/districts":
            return {"data": []}
        assert path == "/countries/100/cities"
        return {
            "country": {"id": 100},
            "data": [{
                "id": 4294967296 if page == self.total else 100 + page,
                "country_id": 999 if page == self.wrong else 100,
                "name": "الرياض" if page == self.total else f"مدينة {page}",
                "name_en": "Riyadh" if page == self.total else f"City {page}",
            }],
            "pagination": {"currentPage": page, "totalPages": self.total},
        }

    def readers(self):
        return {"request": self.request, "integration_reader": self.integration}


def test_large_catalog_is_published_once_and_selected_city_is_rechecked(monkeypatch):
    monkeypatch.setattr(city_catalog, "_PAGE_INTERVAL", 0)
    db = AsyncMongoMockClient().test
    provider = Provider()

    async def exercise():
        readers = provider.readers()
        with pytest.raises(order_options.DestinationPaginationDenied) as denied:
            await order_options.resolve_private_destination(
                db, "owner", country_code="SA", city_name="الرياض", **readers,
            )
        assert denied.value.diagnostic["reason"] == "page_limit"
        assert len(provider.calls) == 2

        first, second = await asyncio.gather(*[
            city_catalog.claim_city_catalog_refresh(db, "owner", "SA") for _ in range(2)
        ])
        assert bool(first) != bool(second)
        await city_catalog.refresh_city_catalog(db, "owner", "SA", 100, first or second, **readers)
        assert await city_catalog.read_city_catalog(db, "foreign", "SA", 100) is None
        assert await city_catalog.read_city_catalog(db, "owner", "SA", 999) is None
        provider.calls.clear()

        choices = await order_options.read_manual_city_choices(
            db, "owner", country_code="SA", country_id=100, **readers,
        )
        assert len(choices) == provider.total
        assert choices[-1]["id"] == 4294967296
        assert provider.calls == [("owner", "/countries", 1)]
        provider.calls.clear()
        private = await order_options.resolve_private_destination(
            db, "owner", country_code="SA", city_name="Riyadh", **readers,
        )
        assert private["city_id"] == 4294967296
        assert provider.calls == [
            ("owner", "/countries", 1), ("owner", "/countries/100/cities", 1356),
        ]
        manual = await order_options.resolve_selected_destination(
            db, "owner", country_code="SA", country_id=100, city_id=4294967296,
            district_id=None, **readers,
        )
        assert manual == private
        provider.wrong = 1356
        with pytest.raises(order_options.OrderOptionsDenied, match="city_catalog_stale"):
            await order_options.resolve_private_destination(
                db, "owner", country_code="SA", city_name="الرياض", **readers,
            )

    asyncio.run(exercise())


def test_partial_refresh_never_overwrites_a_complete_snapshot(monkeypatch):
    monkeypatch.setattr(city_catalog, "_PAGE_INTERVAL", 0)
    db = AsyncMongoMockClient().test
    provider = Provider(total=2)

    async def exercise():
        first = await city_catalog.claim_city_catalog_refresh(db, "owner", "SA")
        await city_catalog.refresh_city_catalog(db, "owner", "SA", 100, first, **provider.readers())
        old = await city_catalog.read_city_catalog(db, "owner", "SA", 100)
        assert len(old) == 2
        provider.wrong = 2
        second = await city_catalog.claim_city_catalog_refresh(db, "owner", "SA")
        await city_catalog.refresh_city_catalog(db, "owner", "SA", 100, second, **provider.readers())
        assert await city_catalog.read_city_catalog(db, "owner", "SA", 100) == old
        row = await db.salla_assisted_city_catalogs.find_one({"_id": "owner:SA"})
        assert row["refresh_state"] == "failed"
        await db.salla_assisted_city_catalogs.update_one(
            {"_id": "owner:SA"},
            {"$set": {"complete_at": datetime.now(timezone.utc) - timedelta(days=8)}},
        )
        assert await city_catalog.read_city_catalog(db, "owner", "SA", 100) is None

    asyncio.run(exercise())


def test_refresh_retries_temporary_provider_page_without_restarting(monkeypatch):
    monkeypatch.setattr(city_catalog, "_PAGE_INTERVAL", 0)
    monkeypatch.setattr(city_catalog, "_RATE_LIMIT_DELAYS", (0, 0, 0))
    db = AsyncMongoMockClient().test
    provider = Provider(total=3)
    page_attempts = []

    class RateLimited(Exception):
        status_code = 429

    async def request(db, owner, method, path, *, params):
        if path.endswith("/cities"):
            page = params["page"]
            page_attempts.append(page)
            if page == 2 and page_attempts.count(2) == 1:
                raise RateLimited()
        return await provider.request(db, owner, method, path, params=params)

    async def exercise():
        token = await city_catalog.claim_city_catalog_refresh(db, "owner", "SA")
        await city_catalog.refresh_city_catalog(
            db, "owner", "SA", 100, token, request=request,
            integration_reader=provider.integration,
        )
        assert page_attempts == [1, 2, 2, 3]
        assert len(await city_catalog.read_city_catalog(db, "owner", "SA", 100)) == 3

    asyncio.run(exercise())
