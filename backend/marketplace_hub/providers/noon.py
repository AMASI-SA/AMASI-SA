"""Operable, bounded Noon FBPI reads using broker-supplied HTTP clients.

No client/transport is constructed here. The broker owns enablement, per-channel
stops, secret resolution and retry. No provider payload or credential is logged.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
import re
import time
from uuid import uuid4

import httpx
import jwt

from ..reads.noon import ReadContractError, SOURCE_VERSION, parse_fbpi_order
from .base import ProviderReadError, ReadPage

ORIGIN = "https://noon-api-gateway.noon.partners"
AUTH_PATH = "/identity/public/v1/api/login"
READ_PATH = "/fbpi/v1/fbpi-orders/list"
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TIMEOUT = httpx.Timeout(10.0, connect=5.0, pool=5.0).as_dict()
_MAX_BYTES = 2000000


def _private_text(value, *, maximum=10000):
    return isinstance(value, str) and 0 < len(value) <= maximum and not any(ord(char) < 32 for char in value)


def _stamp(value):
    try:
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError
        return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError):
        raise ProviderReadError("invalid_configuration") from None


def _window(config):
    start = _stamp(config.get("last_updated_after"))
    end = _stamp(config.get("last_updated_before"))
    if end < start or end - start > timedelta(days=14):
        raise ProviderReadError("invalid_configuration")
    return start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")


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


async def _exchange(client, *, method, path, headers, body, json_required, params=None):
    # Authentication creates a session, never a commerce/financial object.
    if (method, path) not in {("POST", AUTH_PATH), ("POST", READ_PATH)}:
        raise ProviderReadError("invalid_configuration")
    request = httpx.Request(method, ORIGIN + path, headers=headers, json=body, params=params,
                            extensions={"timeout": dict(_TIMEOUT)})
    response = None
    try:
        response = await client.send(request, auth=None, follow_redirects=False, stream=True)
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
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            if len(raw) + len(chunk) > _MAX_BYTES:
                raise ProviderReadError("invalid_response")
            raw.extend(chunk)
        cookies = httpx.Cookies(response.cookies)
        if not json_required:
            return None, cookies
        if response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
            raise ProviderReadError("invalid_response")
        try:
            payload = json.loads(raw, parse_float=Decimal)
        except (TypeError, ValueError):
            raise ProviderReadError("invalid_response") from None
        if not isinstance(payload, dict):
            raise ProviderReadError("invalid_response")
        return payload, cookies
    except (httpx.TimeoutException, httpx.NetworkError):
        raise ProviderReadError("provider_unavailable", retryable=True) from None
    except httpx.HTTPError:
        raise ProviderReadError("provider_unavailable") from None
    finally:
        if response is not None:
            await response.aclose()


class NoonReadProvider:
    def __init__(self, client: httpx.AsyncClient, *, auth_client: httpx.AsyncClient | None = None):
        self.client = client
        self.auth_client = auth_client if auth_client is not None else client

    async def _session_headers(self, credentials):
        if not isinstance(credentials, dict):
            raise ProviderReadError("credentials_missing")
        base = {"Accept": "application/json", "User-Agent": "MezanMarketplaceHub/1.0"}
        if "session_cookie" in credentials:
            cookie = credentials.get("session_cookie")
            if not _private_text(cookie, maximum=4096):
                raise ProviderReadError("credentials_missing")
            if credentials.get("session_expires_at") is not None:
                try:
                    expiry = _stamp(credentials["session_expires_at"])
                except ProviderReadError:
                    raise ProviderReadError("credentials_missing") from None
                if expiry <= datetime.now(timezone.utc):
                    raise ProviderReadError("authorization_expired")
            # Explicit session mode never falls back to key authentication.
            return {**base, "Cookie": cookie}
        key_id, private_key, project = (credentials.get(key) for key in ("key_id", "private_key", "project_code"))
        if not _private_text(key_id, maximum=300) or not _private_text(project, maximum=128) or not isinstance(private_key, str) or not 1 <= len(private_key) <= 20000:
            raise ProviderReadError("credentials_missing")
        try:
            token = jwt.encode({"sub": key_id, "iat": int(time.time()), "jti": str(uuid4())}, private_key, algorithm="RS256")
        except (ValueError, TypeError, jwt.PyJWTError):
            raise ProviderReadError("credentials_missing") from None
        _, cookies = await _exchange(self.auth_client, method="POST", path=AUTH_PATH, headers=base,
                                     body={"token": token, "default_project_code": project}, json_required=False)
        # Use only cookies scoped by the response to this exact official read URL.
        cookie_request = httpx.Request("POST", ORIGIN + READ_PATH)
        cookies.set_cookie_header(cookie_request)
        cookie = cookie_request.headers.get("cookie")
        if not cookie or not _private_text(cookie, maximum=4096):
            raise ProviderReadError("authorization_expired")
        return {**base, "Cookie": cookie}

    async def read_orders(self, config: dict, credentials: dict, *, cursor=None, limit=20) -> ReadPage:
        if not isinstance(config, dict):
            raise ProviderReadError("invalid_configuration")
        if config.get("enabled") is False:
            raise ProviderReadError("disabled")
        if config.get("country") != "SA":
            raise ProviderReadError("invalid_configuration")
        if config.get("fulfillment_model") != "FBPI":
            raise ProviderReadError("contract_unproven")
        warehouse, merchant = config.get("warehouse_code"), config.get("merchant_code")
        if not isinstance(warehouse, str) or not _ID.fullmatch(warehouse) or not isinstance(merchant, str) or not _ID.fullmatch(merchant):
            raise ProviderReadError("invalid_configuration")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ProviderReadError("request_limit")
        start, end = _window(config)
        if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048 or any(ord(c) < 32 for c in cursor)):
            raise ProviderReadError("invalid_configuration")
        headers = await self._session_headers(credentials)
        # The documented POST is a read RPC; no undocumented page-size field.
        body = {"warehouse_code": warehouse, "created_after": start, "created_before": end}
        payload, _ = await _exchange(self.client, method="POST", path=READ_PATH,
                                     headers=headers, body=body, json_required=True,
                                     params={"next_token": cursor or ""})
        rows = payload.get("orders")
        token = payload.get("next_token")
        if not isinstance(rows, list) or len(rows) > 50 or not isinstance(token, str) or len(token) > 2048 or any(ord(c) < 32 for c in token):
            raise ProviderReadError("invalid_response")
        if len(rows) > limit:
            raise ProviderReadError("request_limit")
        if token and token == cursor:
            raise ProviderReadError("pagination_unproven")
        records, seen, gaps = [], set(), {"pagination_termination_unverified", "created_date_filter_not_update_cursor", "native_fields_incomplete_for_operational_order", "order_status_not_in_response", "unit_price_not_documented"}
        try:
            for raw in rows:
                row = parse_fbpi_order(raw, merchant_code=merchant, warehouse_code=warehouse)
                created = datetime.fromisoformat(row.created_at)
                if not datetime.fromisoformat(start.replace("Z", "+00:00")) <= created <= datetime.fromisoformat(end.replace("Z", "+00:00")):
                    raise ProviderReadError("invalid_response")
                if row.fbpi_order_id in seen:
                    raise ProviderReadError("invalid_response")
                seen.add(row.fbpi_order_id)
                gaps.update(row.gaps)
                records.append({"external_order_id": row.fbpi_order_id, "package_id": None,
                                "status": None, "currency": row.currency, "occurred_at": row.created_at,
                                "fulfillment": "merchant", "lines": [
                                    {"external_line_id": item.marketplace_item_id, "seller_sku": item.partner_sku,
                                     "quantity": None, "shipped_quantity": None, "cancelled_quantity": None,
                                     "returned_quantity": None, "unit_price": None, "options": None}
                                    for item in row.items]})
        except (ReadContractError, TypeError, ValueError, ArithmeticError):
            raise ProviderReadError("invalid_response") from None
        return ReadPage(records=records, next_cursor=token or None, complete=None,
                        gaps=tuple(sorted(gaps)), source_version=SOURCE_VERSION,
                        country_evidence="response_marketplace_and_customer_country")

