"""Saudi Order V2 read provider with broker-supplied HTTP transport and secrets."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import re

import httpx

from ..reads.trendyol import ReadContractError, SOURCE_VERSION, parse_order_package
from .base import ProviderReadError, ReadPage

ORIGIN = "https://apigw.trendyol.com"
_TIMEOUT = httpx.Timeout(10.0, connect=5.0, pool=5.0).as_dict()
_MAX_BYTES = 2000000
_KNOWN_STATUSES = frozenset({"Created", "Picking", "Invoiced", "Shipped", "Cancelled", "Delivered", "UnDelivered", "Returned", "AtCollectionPoint", "UnSupplied", "UnPacked", "Awaiting", "Verified"})


def _secret(value):
    return isinstance(value, str) and 0 < len(value) <= 4096 and not any(ord(char) < 32 for char in value)


def _window(config):
    stamps = []
    try:
        for name in ("last_updated_after", "last_updated_before"):
            value = config.get(name)
            if not isinstance(value, str) or len(value) > 80:
                raise ValueError
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError
            stamps.append(stamp.astimezone(timezone.utc))
        if stamps[1] < stamps[0] or stamps[1] - stamps[0] > timedelta(days=14):
            raise ValueError
        values = tuple(int(stamp.timestamp() * 1000) for stamp in stamps)
        if any(value <= 0 or value > 253402300799999 for value in values):
            raise ValueError
        return values
    except (TypeError, ValueError, OverflowError, OSError):
        raise ProviderReadError("invalid_configuration") from None


def _integer(value, *, minimum=0, maximum=10000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProviderReadError("invalid_response")
    return value


def _retry_after(response):
    value = response.headers.get("retry-after")
    if value is None:
        return None
    if len(value) > 100 or any(ord(c) < 32 for c in value):
        return "invalid"
    value = value.strip()
    if value.isascii() and value.isdigit():
        return value
    try:
        if parsedate_to_datetime(value).utcoffset() is not None:
            return value
    except (TypeError, ValueError, OverflowError):
        pass
    return "invalid"


def _binding(seller, start, end, size):
    return sha256(json.dumps([seller, "SA", "v2", start, end, size], separators=(",", ":")).encode()).hexdigest()


def _cursor(value, binding, size):
    if value is None:
        return 0
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 300:
            raise ValueError
        raw = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if not isinstance(raw, dict) or set(raw) != {"page", "binding"} or raw["binding"] != binding:
            raise ValueError
        page = raw["page"]
        if type(page) is not int or page < 1 or page * size >= 10000:
            raise ValueError
        return page
    except (TypeError, ValueError, UnicodeError):
        raise ProviderReadError("invalid_configuration") from None


def _next_cursor(page, binding):
    return base64.urlsafe_b64encode(json.dumps({"page": page, "binding": binding}, separators=(",", ":")).encode()).decode().rstrip("=")


async def _read(client, *, seller, headers, auth, params):
    # Seller is validated before constructing the only available order-read URL.
    url = f"{ORIGIN}/integration/order/sellers/{seller}/v2/orders"
    request = httpx.Request("GET", url, headers=headers, params=params,
                            extensions={"timeout": dict(_TIMEOUT)})
    response = None
    try:
        response = await client.send(request, auth=auth, follow_redirects=False, stream=True)
        status = response.status_code
        if status == 401:
            raise ProviderReadError("authorization_expired")
        if status == 403:
            raise ProviderReadError("permission_missing")
        if status == 429:
            raise ProviderReadError("rate_limited", retryable=True, retry_after=_retry_after(response))
        if 500 <= status <= 599:
            raise ProviderReadError("provider_unavailable", retryable=True, retry_after=_retry_after(response))
        if status != 200:
            raise ProviderReadError("invalid_response")
        if response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
            raise ProviderReadError("invalid_response")
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            if len(raw) + len(chunk) > _MAX_BYTES:
                raise ProviderReadError("invalid_response")
            raw.extend(chunk)
        try:
            payload = json.loads(raw, parse_float=Decimal)
        except (TypeError, ValueError):
            raise ProviderReadError("invalid_response") from None
        if not isinstance(payload, dict):
            raise ProviderReadError("invalid_response")
        return payload
    except (httpx.TimeoutException, httpx.NetworkError):
        raise ProviderReadError("provider_unavailable", retryable=True) from None
    except httpx.HTTPError:
        raise ProviderReadError("provider_unavailable") from None
    finally:
        if response is not None:
            await response.aclose()


class TrendyolReadProvider:
    def __init__(self, client: httpx.AsyncClient, *, auth_client: httpx.AsyncClient | None = None):
        self.client = client
        # Basic authentication has no token-exchange operation. No auth client call.

    async def read_orders(self, config: dict, credentials: dict, *, cursor=None, limit=20) -> ReadPage:
        if not isinstance(config, dict):
            raise ProviderReadError("invalid_configuration")
        if config.get("enabled") is False:
            raise ProviderReadError("disabled")
        seller = config.get("seller_id")
        if (not isinstance(seller, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", seller)
                or config.get("country") != "SA" or config.get("order_version", "v2") != "v2"):
            raise ProviderReadError("invalid_configuration")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ProviderReadError("request_limit")
        start, end = _window(config)
        binding = _binding(seller, start, end, limit)
        page = _cursor(cursor, binding, limit)
        if not isinstance(credentials, dict) or not _secret(credentials.get("api_key")) or not _secret(credentials.get("api_secret")):
            raise ProviderReadError("credentials_missing")
        if ":" in credentials["api_key"]:
            raise ProviderReadError("credentials_missing")
        headers = {"Accept": "application/json", "storeFrontCode": "SA",
                   "User-Agent": f"{seller} - SelfIntegration"}
        payload = await _read(self.client, seller=seller, headers=headers,
                              auth=httpx.BasicAuth(credentials["api_key"], credentials["api_secret"]),
                              params={"page": page, "size": limit, "startDate": start, "endDate": end,
                                      "orderByField": "PackageLastModifiedDate", "orderByDirection": "ASC"})
        total = _integer(payload.get("totalElements"))
        pages = _integer(payload.get("totalPages"))
        actual_page = _integer(payload.get("page"))
        size = _integer(payload.get("size"), minimum=1, maximum=200)
        rows = payload.get("content")
        if (size != limit or actual_page != page or pages != ((total + limit - 1) // limit)
                or not isinstance(rows, list) or len(rows) > limit):
            raise ProviderReadError("invalid_response")
        expected_count = max(0, min(limit, total - page * limit))
        if len(rows) != expected_count or (total > 0 and page >= pages) or (total == 0 and page != 0):
            raise ProviderReadError("pagination_unproven")
        records, seen = [], set()
        gaps = {"native_packages_not_complete_orders", "date_window_not_qualified_incremental_update_cursor"}
        try:
            for raw in rows:
                native = parse_order_package(raw, supplier_id=seller)
                if native.package_id in seen:
                    raise ProviderReadError("invalid_response")
                seen.add(native.package_id)
                gaps.update(native.gaps)
                occurred = datetime.fromtimestamp(native.modified_ms / 1000, tz=timezone.utc).isoformat()
                records.append({"external_order_id": native.order_number, "package_id": str(native.package_id),
                                "status": native.source_status if native.source_status in _KNOWN_STATUSES else None, "currency": native.currency,
                                "occurred_at": occurred, "fulfillment": "unknown", "lines": [
                                    {"external_line_id": str(line.line_id), "seller_sku": line.seller_sku,
                                     "quantity": line.quantity, "shipped_quantity": None, "cancelled_quantity": None,
                                     "returned_quantity": None, "unit_price": str(line.unit_price) if line.unit_price is not None else None,
                                     "options": [{"name": name, "value": value} for name, value in line.observed_options] or None}
                                    for line in native.lines]})
        except (ReadContractError, TypeError, ValueError, ArithmeticError, OSError):
            raise ProviderReadError("invalid_response") from None
        complete = page + 1 >= pages
        return ReadPage(records=records, next_cursor=None if complete else _next_cursor(page + 1, binding),
                        complete=complete, gaps=tuple(sorted(gaps)), source_version=SOURCE_VERSION,
                        country_evidence="response_order_country_and_currency")
