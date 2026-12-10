"""Exact, bounded, GET-only provider reads for WhatsApp order details.

The cached canonical order is only an ID locator. Existing access tokens are
used without refresh, retries, provider writes or persisted customer data.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

import httpx
from salla_integration.crypto import decrypt_token

from .whatsapp_order_details_projection import DetailsUnavailable, order_details_fact
from .whatsapp_stage_projection import ORDER_REF

MAX_PROVIDER_SECONDS = 4.0
MAX_OPTIONAL_SHIPPING_SECONDS = 1.0
MAX_SHIPMENTS = 30
MAX_PROVIDER_RESPONSE_BYTES = 1024 * 1024
SALLA_API_BASE = "https://api.salla.dev/admin/v2"
_ID = re.compile(r"[1-9][0-9]{0,19}\Z", re.ASCII)


class OrderDetailsNotFound(LookupError):
    pass


def _id(value):
    if type(value) is int and value > 0:
        value = str(value)
    return value if type(value) is str and _ID.fullmatch(value) else None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_provider_field")
        result[key] = value
    return result


async def _read_source(db, owner, method, path, *, params=None):
    if (method != "GET" or type(path) is not str
            or (path not in {"/orders", "/orders/items", "/shipments"}
                and re.fullmatch(r"/orders/[1-9][0-9]{0,19}", path, re.ASCII) is None)):
        raise DetailsUnavailable("details_unavailable")
    if path == "/orders":
        if (type(params) is not dict or set(params) != {"reference_id", "per_page"}
                or type(params["reference_id"]) is not str
                or ORDER_REF.fullmatch(params["reference_id"]) is None or params["per_page"] != 2):
            raise DetailsUnavailable("details_unavailable")
    elif path in {"/orders/items", "/shipments"}:
        fields = {"order_id"} if path == "/orders/items" else {"order_id", "per_page"}
        if (type(params) is not dict or set(params) != fields
                or type(params["order_id"]) is not str or _id(params["order_id"]) is None
                or (path == "/shipments" and (type(params["per_page"]) is not int
                                               or params["per_page"] != MAX_SHIPMENTS))):
            raise DetailsUnavailable("details_unavailable")
    elif params is not None:
        raise DetailsUnavailable("details_unavailable")
    integration = await db.salla_integrations.find_one(
        {"user_id": owner}, {"_id": 0, "access_token_encrypted": 1, "status": 1})
    if type(integration) is not dict or integration.get("status") != "connected":
        raise DetailsUnavailable("details_unavailable")
    try:
        encrypted = integration.get("access_token_encrypted")
        if type(encrypted) is str:
            encrypted = encrypted.encode()
        token = decrypt_token(encrypted)
    except Exception:
        raise DetailsUnavailable("details_unavailable") from None
    if type(token) is not str or not token:
        raise DetailsUnavailable("details_unavailable")
    async with httpx.AsyncClient(timeout=MAX_PROVIDER_SECONDS, follow_redirects=False) as client:
        async with client.stream("GET", SALLA_API_BASE + path, params=params,
                                 headers={"Authorization": "Bearer " + token, "Accept": "application/json"}) as response:
            if response.status_code == 404:
                return {"success": False, "status": 404}
            if response.status_code != 200:
                raise DetailsUnavailable("details_unavailable")
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_PROVIDER_RESPONSE_BYTES:
                    raise DetailsUnavailable("details_unavailable")
                chunks.append(chunk)
    try:
        return json.loads(b"".join(chunks), object_pairs_hook=_unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_constant")))
    except (ValueError, UnicodeError, RecursionError):
        raise DetailsUnavailable("details_unavailable") from None


def _collection_rows(response, *, pagination_required=False):
    if type(response) is not dict or type(response.get("data")) is not list:
        raise DetailsUnavailable("details_unavailable")
    rows = response["data"]
    if any(type(row) is not dict for row in rows):
        raise DetailsUnavailable("details_unavailable")
    # The order-items endpoint documents an unpaginated list. Shipments are
    # paginated; never treat the first bounded page as the complete history.
    if "pagination" not in response:
        if pagination_required:
            raise DetailsUnavailable("details_unavailable")
        return rows
    pagination = response["pagination"]
    if (type(pagination) is not dict or type(pagination.get("total")) is not int
            or pagination["total"] != len(rows)):
        raise DetailsUnavailable("details_unavailable")
    for field, allowed in (("count", {len(rows)}), ("currentPage", {1}), ("current_page", {1}),
                           ("page", {1}), ("totalPages", {1} if rows else {0, 1}),
                           ("total_pages", {1} if rows else {0, 1}),
                           ("last_page", {1} if rows else {0, 1})):
        if field in pagination and (type(pagination[field]) is not int or pagination[field] not in allowed):
            raise DetailsUnavailable("details_unavailable")
    for field in ("perPage", "per_page"):
        if field in pagination and (type(pagination[field]) is not int
                                    or pagination[field] < max(1, len(rows))):
            raise DetailsUnavailable("details_unavailable")
    for aliases in (("currentPage", "current_page", "page"),
                    ("totalPages", "total_pages", "last_page"), ("perPage", "per_page")):
        values = [pagination[key] for key in aliases if key in pagination]
        if values and any(value != values[0] for value in values[1:]):
            raise DetailsUnavailable("details_unavailable")
    if any(pagination.get(field) not in (None, "") for field in (
            "next_page_url", "prev_page_url", "previous_page_url", "nextPage", "next_page")):
        raise DetailsUnavailable("details_unavailable")
    if "links" in pagination:
        links = pagination["links"]
        # Salla also returns [] when no page link exists.
        if not (type(links) is list and not links) and (type(links) is not dict
                or any(links.get(key) not in (None, "") for key in ("next", "previous", "prev"))):
            raise DetailsUnavailable("details_unavailable")
    return rows


def _verify_collection_identity(rows, locator, order_number, *, required=False):
    seen = set()
    for row in rows:
        # Item responses do not document order identity, but any identity
        # supplied must agree with the exact, already verified query target.
        for field, expected in (("order_id", locator), ("order_reference_id", order_number)):
            if (required or field in row) and _id(row.get(field)) != expected:
                raise DetailsUnavailable("details_unavailable")
        if required or "id" in row:
            entry_id = _id(row.get("id"))
            if entry_id is None or entry_id in seen:
                raise DetailsUnavailable("details_unavailable")
            seen.add(entry_id)


def make_live_order_details_reader(db, fixed_owner_id, *, read_source=None, now_fn=None):
    if type(fixed_owner_id) is not str or not fixed_owner_id.strip():
        raise ValueError("order_details_owner_required")
    source = read_source or _read_source
    clock = now_fn or (lambda: int(time.time()))
    if not callable(source) or not callable(clock):
        raise ValueError("order_details_reader_required")

    async def fetch(path, **kwargs):
        response = await source(db, fixed_owner_id, "GET", path, **kwargs)
        if (type(response) is not dict or type(response.get("status")) is not int
                or type(response.get("success")) is not bool):
            raise DetailsUnavailable("details_unavailable")
        if response["status"] == 404 and response["success"] is False:
            return None
        if response["status"] != 200 or response["success"] is not True:
            raise DetailsUnavailable("details_unavailable")
        return response

    async def obtain(dto, order_number):
        locator = _id(getattr(dto, "order_id", None))
        if locator == order_number:
            locator = None  # Canonical fallback is not a provider ID.
        if locator is not None:
            response = await fetch("/orders/" + locator)
            if response is not None:
                row = response.get("data")
                if (type(row) is not dict or _id(row.get("id")) != locator
                        or _id(row.get("reference_id")) != order_number):
                    raise DetailsUnavailable("details_unavailable")
                return row
            # A missing cached provider ID is not proof the exact reference
            # is missing. Resolve the customer reference once, without retry.
        response = await fetch("/orders", params={"reference_id": order_number, "per_page": 2})
        if response is None:
            raise DetailsUnavailable("details_unavailable")
        rows, pagination = response.get("data"), response.get("pagination")
        if type(rows) is not list or type(pagination) is not dict or type(pagination.get("total")) is not int:
            raise DetailsUnavailable("details_unavailable")
        if pagination["total"] == 0 and not rows:
            raise OrderDetailsNotFound("order_not_found")
        if len(rows) != 1 or pagination["total"] != 1 or type(rows[0]) is not dict:
            raise DetailsUnavailable("details_unavailable")
        locator = _id(rows[0].get("id"))
        if locator is None or _id(rows[0].get("reference_id")) != order_number:
            raise DetailsUnavailable("details_unavailable")
        response = await fetch("/orders/" + locator)
        if response is None:
            # Deletion/race after discovery is unavailable; never label a
            # stale/inconsistent observation as a proven absent reference.
            raise DetailsUnavailable("details_unavailable")
        row = response.get("data")
        if (type(row) is not dict or _id(row.get("id")) != locator
                or _id(row.get("reference_id")) != order_number):
            raise DetailsUnavailable("details_unavailable")
        return row

    async def optional_shipments(locator, order_number, deadline):
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return []
        try:
            response = await asyncio.wait_for(
                fetch("/shipments", params={"order_id": locator, "per_page": MAX_SHIPMENTS}),
                timeout=min(MAX_OPTIONAL_SHIPPING_SECONDS, remaining / 2))
            rows = _collection_rows(response, pagination_required=True)
            if len(rows) > MAX_SHIPMENTS:
                raise DetailsUnavailable("details_unavailable")
            _verify_collection_identity(rows, locator, order_number, required=True)
            return rows
        except Exception:
            # Shipping has its own scope. An unavailable/partial shipment
            # read cannot erase verified items or revive an embedded old AWB.
            return []

    async def obtain_details(dto, order_number, deadline):
        row = await obtain(dto, order_number)
        locator = _id(row["id"])
        shipping_task = asyncio.create_task(optional_shipments(locator, order_number, deadline))
        try:
            response = await fetch("/orders/items", params={"order_id": locator})
            items = _collection_rows(response)
            _verify_collection_identity(items, locator, order_number)
            shipments = await shipping_task
        finally:
            if not shipping_task.done():
                shipping_task.cancel()
            await asyncio.gather(shipping_task, return_exceptions=True)
        # Since September 2026 the ordinary order GET is a light header.
        # Only the dedicated current collections supply contents and shipping,
        # even if an older/expanded envelope happens to include those fields.
        return {"id": row["id"], "reference_id": row["reference_id"],
                "status": row.get("status"), "items": items, "shipments": shipments}

    async def read(dto, *, order_number):
        if (type(order_number) is not str or ORDER_REF.fullmatch(order_number) is None
                or (dto is not None and getattr(dto, "order_number", None) != order_number)):
            raise DetailsUnavailable("details_unavailable")
        started = clock()
        deadline = asyncio.get_running_loop().time() + MAX_PROVIDER_SECONDS
        try:
            row = await asyncio.wait_for(obtain_details(dto, order_number, deadline), timeout=MAX_PROVIDER_SECONDS)
            checked = clock()
            if (type(started) is not int or type(checked) is not int
                    or not 0 <= checked - started <= MAX_PROVIDER_SECONDS + 1):
                raise DetailsUnavailable("details_unavailable")
            return order_details_fact(row, order_number=order_number, source_checked_at=checked)
        except OrderDetailsNotFound:
            raise
        except Exception:
            raise DetailsUnavailable("details_unavailable") from None

    return read
