"""Owner-scoped complete catalog from the existing Salla metadata grant."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from bson import BSON
from pymongo.errors import DuplicateKeyError

from .readers import _resolve_salla_readers

_FRESHNESS = timedelta(days=7)
_LEASE = timedelta(minutes=5)
_LEASE_RENEW_SECONDS = 60
# Salla returned 1,356 pages for Saudi Arabia. Keep this background-only
# budget separate from the short order and destination read deadlines.
_TIMEOUT = 60 * 60
_MAX_PAGES = 1500
_PAGE_INTERVAL = 0.65
_TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_RETRY_DELAYS = (2, 5, 10)
_RATE_LIMIT_DELAYS = (10, 30, 60)
_MAX_CITIES = 30_000
_MAX_BYTES = 12 * 1024 * 1024
_logger = logging.getLogger(__name__)


def _key(owner_id, country_code):
    return {"_id": f"{owner_id}:{country_code}"}


async def read_city_catalog(db, owner_id, country_code, country_id):
    rows = getattr(db, "salla_assisted_city_catalogs", None)
    if rows is None:
        return None
    doc = await rows.find_one(
        {**_key(owner_id, country_code), "country_id": country_id,
         "complete_at": {"$gte": datetime.now(timezone.utc) - _FRESHNESS}},
        {"_id": 0, "cities": 1},
    )
    if doc is None:
        return None
    # BSON decodes large provider IDs as Int64; callers accept Python ints.
    return [{**row, "id": int(row["id"]), "country_id": int(row["country_id"])}
            for row in doc["cities"]]


async def claim_city_catalog_refresh(db, owner_id, country_code):
    """One refresh per merchant and country, including across web workers."""
    now = datetime.now(timezone.utc)
    token = uuid4().hex
    try:
        await db.salla_assisted_city_catalogs.update_one(
            {**_key(owner_id, country_code), "lease_until": {"$lte": now}},
            {"$set": {"lease_until": now + _LEASE, "lease_token": token, "refresh_state": "running"}},
            upsert=True,
        )
    except DuplicateKeyError:
        return None
    return token


async def _load_cities(db, owner_id, country_id, request):
    from .order_options import OrderOptionsDenied, _manual_location_id, _metadata, _name

    cities = []
    async for page, row in _metadata(
        db, owner_id, f"/countries/{country_id}/cities", request, per_page=60,
        parent=("country", country_id), max_pages=_MAX_PAGES, inter_page_delay=_PAGE_INTERVAL,
        include_page=True,
    ):
        if (not _manual_location_id(row["id"]) or type(row.get("country_id")) is not int
                or row["country_id"] != country_id):
            raise OrderOptionsDenied("salla_destination_metadata_invalid")
        names = {key: row[key].strip() for key in ("name", "name_en") if _name(row.get(key))}
        if not names or len(cities) >= _MAX_CITIES:
            raise OrderOptionsDenied("salla_destination_metadata_invalid")
        cities.append({"id": row["id"], "country_id": country_id, "page": page, **names})
    if not cities or len(BSON.encode({"cities": cities})) > _MAX_BYTES:
        raise OrderOptionsDenied("salla_destination_metadata_invalid")
    return cities


async def recheck_city_catalog_entry(db, owner_id, country_id, city, request):
    from .order_options import OrderOptionsDenied, _metadata, _name

    found = False
    async for row in _metadata(
        db, owner_id, f"/countries/{country_id}/cities", request, per_page=60,
        parent=("country", country_id), max_pages=_MAX_PAGES, only_page=city["page"],
    ):
        if row["id"] == city["id"]:
            found = (type(row.get("country_id")) is int and row["country_id"] == country_id
                     and all(_name(row.get(key)) == _name(city.get(key))
                             for key in ("name", "name_en")))
    if not found:
        raise OrderOptionsDenied("salla_destination_city_catalog_stale")


async def _retry_page(request, db, owner_id, path, params):
    for attempt in range(len(_RETRY_DELAYS) + 1):
        try:
            return await request(db, owner_id, "GET", path, params=params)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            transient = ((type(status) is int and status in _TRANSIENT_HTTP_STATUSES)
                         or isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)))
            if not transient or attempt == len(_RETRY_DELAYS):
                raise
            delays = _RATE_LIMIT_DELAYS if status == 429 else _RETRY_DELAYS
            await asyncio.sleep(delays[attempt])


async def refresh_city_catalog(db, owner_id, country_code, country_id, token, *,
                               request=None, integration_reader=None):
    """Publish atomically only after every page and its country are verified."""
    from .order_options import (
        DestinationPaginationDenied, OrderOptionsDenied, read_manual_country_choices,
    )

    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    rows = db.salla_assisted_city_catalogs
    query = {**_key(owner_id, country_code), "lease_token": token}
    loop = asyncio.get_running_loop()
    next_renewal = loop.time() + _LEASE_RENEW_SECONDS
    requested_page = 0

    async def read_page(db, owner_id, _method, path, *, params):
        nonlocal next_renewal, requested_page
        requested_page = params["page"]
        if loop.time() >= next_renewal:
            result = await rows.update_one(
                query, {"$set": {"lease_until": datetime.now(timezone.utc) + _LEASE}},
            )
            if not result.matched_count:
                raise OrderOptionsDenied("salla_city_catalog_lease_lost")
            next_renewal = loop.time() + _LEASE_RENEW_SECONDS
        return await _retry_page(request, db, owner_id, path, params)

    async def load():
        countries = await read_manual_country_choices(
            db, owner_id, request=request, integration_reader=integration_reader,
        )
        if not any(row["code"] == country_code and row["id"] == country_id for row in countries):
            raise OrderOptionsDenied("salla_destination_country_ambiguous")
        return await _load_cities(db, owner_id, country_id, read_page)

    try:
        cities = await asyncio.wait_for(load(), timeout=_TIMEOUT)
    except Exception as exc:
        reason = exc.diagnostic["reason"] if isinstance(exc, DestinationPaginationDenied) else None
        status = getattr(exc, "status_code", None)
        _logger.warning("salla city catalog refresh failed country=%s page=%d kind=%s "
                        "pagination_reason=%s provider_status=%s",
                        country_code, requested_page, type(exc).__name__, reason,
                        status if type(status) is int else None)
        update = {"refresh_state": "failed"}
    else:
        update = {"refresh_state": "complete", "country_id": country_id,
                  "complete_at": datetime.now(timezone.utc), "cities": cities}
    await rows.update_one(
        query,
        {"$set": {"lease_until": datetime.now(timezone.utc), **update},
         "$unset": {"lease_token": ""}},
    )
