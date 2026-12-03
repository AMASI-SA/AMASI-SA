"""Owner-scoped complete catalog from the existing Salla metadata grant."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from bson import BSON
from pymongo.errors import DuplicateKeyError

from .readers import _resolve_salla_readers

_FRESHNESS = timedelta(days=7)
_LEASE = timedelta(minutes=20)
_TIMEOUT = 18 * 60
_MAX_PAGES = 1500
_PAGE_INTERVAL = 0.25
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


async def refresh_city_catalog(db, owner_id, country_code, country_id, token, *,
                               request=None, integration_reader=None):
    """Publish atomically only after every page and its country are verified."""
    from .order_options import OrderOptionsDenied, read_manual_country_choices

    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    rows = db.salla_assisted_city_catalogs
    query = {**_key(owner_id, country_code), "lease_token": token}

    async def load():
        countries = await read_manual_country_choices(
            db, owner_id, request=request, integration_reader=integration_reader,
        )
        if not any(row["code"] == country_code and row["id"] == country_id for row in countries):
            raise OrderOptionsDenied("salla_destination_country_ambiguous")
        return await _load_cities(db, owner_id, country_id, request)

    try:
        cities = await asyncio.wait_for(load(), timeout=_TIMEOUT)
    except Exception as exc:
        _logger.warning("salla city catalog refresh failed: %s", type(exc).__name__)
        update = {"refresh_state": "failed"}
    else:
        update = {"refresh_state": "complete", "country_id": country_id,
                  "complete_at": datetime.now(timezone.utc), "cities": cities}
    await rows.update_one(
        query,
        {"$set": {"lease_until": datetime.now(timezone.utc), **update},
         "$unset": {"lease_token": ""}},
    )
