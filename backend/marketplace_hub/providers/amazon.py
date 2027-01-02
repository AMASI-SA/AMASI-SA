"""Official Saudi SP-API read provider with injected, separately gated clients.

Only LWA refresh-token exchange and one Orders v2026-01-01 search GET are
implemented. This module creates no client, retries, storage, or simulation.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json

import httpx

from ..reads.amazon import ReadError, parse_get_order
from .base import ProviderReadError, ReadPage


SPAPI_ORIGIN = "https://sellingpartnerapi-eu.amazon.com"
AUTH_ORIGIN = "https://api.amazon.com"
MARKETPLACE_ID = "A17E79C6D8DWNP"
SOURCE_VERSION = "amazon.sp-api.orders.2026-01-01"
SEARCH_PATH = "/orders/2026-01-01/orders"
MAX_RESPONSE_BYTES = 1_048_576
MAX_AUTH_BYTES = 16_384
MAX_CURSOR_CHARS = 8192
_INCLUDED_DATA = "FULFILLMENT,PROCEEDS,CANCELLATION"
_LINE_FIELDS = ("external_line_id", "seller_sku", "quantity", "shipped_quantity", "cancelled_quantity",
                "returned_quantity", "unit_price", "options")


def _text(value, *, maximum=200, code="invalid_configuration"):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or len(value) > maximum or any(ord(char) < 32 for char in value)):
        raise ProviderReadError(code)
    return value


def _date(value, *, code="invalid_configuration"):
    try:
        parsed = datetime.fromisoformat(_text(value, maximum=80, code=code).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise ProviderReadError(code) from None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _json(data):
    try:
        result = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, UnicodeDecodeError, RecursionError, TypeError):
        raise ProviderReadError("invalid_response") from None


def _check_client(client, origin):
    if not isinstance(client, httpx.AsyncClient) or client.is_closed:
        raise ProviderReadError("invalid_configuration")
    url = client.base_url
    if (url.scheme != "https" or url.host != httpx.URL(origin).host or url.port not in {None, 443}
            or url.path not in {"", "/"} or url.query or url.fragment or url.username or url.password):
        raise ProviderReadError("invalid_configuration")


def _retry_after(value):
    if not isinstance(value, str) or len(value) > 128:
        return None
    try:
        if value.strip().isdecimal():
            seconds = int(value.strip())
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return None
            seconds = max(0, (date - datetime.now(timezone.utc)).total_seconds())
        return min(seconds, 3600)
    except (ValueError, TypeError, OverflowError):
        return None


def _expired_error(body):
    # 403 is ambiguous in SP-API. Only an explicit expiry indication is
    # classified as expired; generic access denial remains a permission issue.
    if not isinstance(body, dict) or not isinstance(body.get("errors"), list):
        return False
    for error in body["errors"][:5]:
        if not isinstance(error, dict):
            continue
        code, message = error.get("code"), error.get("message")
        if isinstance(code, str) and code.casefold() in {"expiredtoken", "expiredaccesstoken", "accesstokenexpired"}:
            return True
        if isinstance(message, str) and len(message) <= 2000 and "token" in message.casefold() and "expired" in message.casefold():
            return True
    return False


async def _request_json(client, method, url, *, auth=False, cursor_request=False, **kwargs):
    """Keep injected request/response hooks active; bound bytes and redirects."""
    try:
        async with client.stream(method, url, follow_redirects=False, timeout=10.0, **kwargs) as response:
            status = response.status_code
            retry_after = _retry_after(response.headers.get("Retry-After"))
            if status == 401:
                raise ProviderReadError("authorization_expired")
            if status == 400 and cursor_request:
                raise ProviderReadError("pagination_unproven")
            if status == 429:
                raise ProviderReadError("rate_limited", retryable=True, retry_after=retry_after)
            if 500 <= status <= 599:
                raise ProviderReadError("provider_unavailable", retryable=True, retry_after=retry_after)
            if status not in {200, 403} and not (auth and status == 400):
                raise ProviderReadError("invalid_response")
            maximum = 8192 if status == 403 else (MAX_AUTH_BYTES if auth else MAX_RESPONSE_BYTES)
            content_length = response.headers.get("Content-Length")
            if content_length is not None and (not content_length.isdecimal() or int(content_length) > maximum):
                raise ProviderReadError("permission_missing" if status == 403 else "invalid_response")
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16384):
                data.extend(chunk)
                if len(data) > maximum:
                    raise ProviderReadError("permission_missing" if status == 403 else "invalid_response")
            if status == 403:
                try:
                    error_body = _json(bytes(data))
                except ProviderReadError:
                    error_body = None
                raise ProviderReadError("authorization_expired" if _expired_error(error_body) else "permission_missing")
            if response.headers.get("Content-Type", "").split(";", 1)[0].strip().casefold() != "application/json":
                raise ProviderReadError("invalid_response")
            result = _json(bytes(data))
            if auth and status == 400:
                oauth_error = result.get("error")
                code = {"invalid_grant": "authorization_expired", "invalid_client": "invalid_configuration",
                        "invalid_request": "invalid_configuration", "unauthorized_client": "permission_missing",
                        "invalid_scope": "permission_missing"}.get(oauth_error) if isinstance(oauth_error, str) else None
                raise ProviderReadError(code or "invalid_response")
            return result
    except httpx.HTTPError:
        raise ProviderReadError("provider_unavailable", retryable=True) from None


def _scope_hash(config, after, before, limit):
    payload = {"version": SOURCE_VERSION, "seller_id": config["seller_id"], "region": "SA",
               "after": after, "configured_before": before, "limit": limit}
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _encode_cursor(token, cutoff, scope_hash):
    data = json.dumps({"v": 1, "t": token, "c": cutoff, "s": scope_hash}, sort_keys=True, separators=(",", ":")).encode()
    result = "amz2026." + base64.urlsafe_b64encode(data).decode().rstrip("=")
    if len(result) > MAX_CURSOR_CHARS:
        raise ProviderReadError("pagination_unproven")
    return result


def _decode_cursor(cursor, scope_hash):
    try:
        if not isinstance(cursor, str) or not cursor.startswith("amz2026.") or len(cursor) > MAX_CURSOR_CHARS:
            raise ValueError
        encoded = cursor[len("amz2026."):]
        data = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        payload = _json(data)
        if set(payload) != {"v", "t", "c", "s"} or payload["v"] != 1 or payload["s"] != scope_hash:
            raise ValueError
        token = _text(payload["t"], maximum=4096, code="pagination_unproven")
        cutoff = _date(payload["c"], code="pagination_unproven")
        return token, cutoff
    except (ValueError, ProviderReadError):
        raise ProviderReadError("pagination_unproven") from None


class AmazonReadProvider:
    def __init__(self, client: httpx.AsyncClient, *, auth_client: httpx.AsyncClient | None = None):
        self.client = client
        self.auth_client = auth_client

    async def read_orders(self, config: dict, credentials: dict, *, cursor=None, limit=20) -> ReadPage:
        _check_client(self.client, SPAPI_ORIGIN)
        _check_client(self.auth_client, AUTH_ORIGIN)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ProviderReadError("request_limit")
        if not isinstance(config, dict) or config.get("region") != "SA":
            raise ProviderReadError("invalid_configuration")
        seller = _text(config.get("seller_id"))
        after = _date(config.get("last_updated_after"))
        before = _date(config["last_updated_before"]) if config.get("last_updated_before") is not None else None
        now = datetime.now(timezone.utc)
        if datetime.fromisoformat(after) > now:
            raise ProviderReadError("invalid_configuration")
        if before is not None and (before < after or datetime.fromisoformat(before) > now - timedelta(minutes=2)):
            raise ProviderReadError("invalid_configuration")
        if not isinstance(credentials, dict):
            raise ProviderReadError("credentials_missing")
        private = {field: _text(credentials.get(field), maximum=2048, code="credentials_missing")
                   for field in ("refresh_token", "client_id", "client_secret")}
        scope_hash = _scope_hash({"seller_id": seller}, after, before, limit)
        native_cursor, cursor_cutoff = _decode_cursor(cursor, scope_hash) if cursor is not None else (None, None)
        if cursor_cutoff is not None and (cursor_cutoff < after or (before is not None and cursor_cutoff != before)):
            raise ProviderReadError("pagination_unproven")

        authorization = await _request_json(self.auth_client, "POST", AUTH_ORIGIN + "/auth/o2/token", auth=True,
            data={"grant_type": "refresh_token", **private}, headers={"Accept": "application/json"})
        access_token = _text(authorization.get("access_token"), maximum=2048, code="invalid_response")
        expires = authorization.get("expires_in")
        if not isinstance(authorization.get("token_type"), str) or authorization["token_type"].casefold() != "bearer":
            raise ProviderReadError("invalid_response")
        if type(expires) is not int or expires <= 0:
            raise ProviderReadError("authorization_expired")
        query = {"marketplaceIds": MARKETPLACE_ID, "lastUpdatedAfter": after,
                 "maxResultsPerPage": str(limit), "includedData": _INCLUDED_DATA}
        # The official model requires preserving all original parameters across
        # pages. A response-derived cutoff is NOT added to an originally omitted
        # lastUpdatedBefore parameter; it is only retained as validation evidence.
        if before is not None:
            query["lastUpdatedBefore"] = before
        if native_cursor is not None:
            query["paginationToken"] = native_cursor
        body = await _request_json(self.client, "GET", SPAPI_ORIGIN + SEARCH_PATH, params=query, cursor_request=native_cursor is not None,
            headers={"x-amz-access-token": access_token, "x-amz-date": now.strftime("%Y%m%dT%H%M%SZ"),
                     "User-Agent": "MezanMarketplaceHub/0.1 (Language=Python)", "Accept": "application/json"})
        orders = body.get("orders")
        if not isinstance(orders, list) or len(orders) > limit:
            raise ProviderReadError("invalid_response")
        reported_cutoff = _date(body["lastUpdatedBefore"], code="invalid_response") if "lastUpdatedBefore" in body else None
        cutoff = before or cursor_cutoff or reported_cutoff
        if (reported_cutoff is not None and (reported_cutoff < after or (cutoff is not None and reported_cutoff != cutoff))):
            raise ProviderReadError("invalid_response")
        records, gaps, seen = [], [], set()
        for index, order in enumerate(orders):
            try:
                native = parse_get_order({"order": order})
            except (ReadError, ValueError, TypeError, KeyError):
                raise ProviderReadError("invalid_response") from None
            if not native["saudi_marketplace"] or native["external_order_id"] in seen:
                raise ProviderReadError("invalid_response")
            seen.add(native["external_order_id"])
            if native["occurred_at"] < after or (cutoff is not None and native["occurred_at"] > cutoff):
                raise ProviderReadError("invalid_response")
            records.append({field: native[field] for field in ("external_order_id", "status", "currency", "occurred_at", "fulfillment")}
                           | {"lines": [{field: line[field] for field in _LINE_FIELDS} for line in native["lines"]]})
            gaps.extend(f"records.{index}.{gap}" for gap in native["gaps"])
            if native["currency"] not in {None, "SAR"}:
                gaps.append(f"records.{index}.saudi_currency_unproven")
        next_cursor = None
        if "pagination" in body:
            pagination = body["pagination"]
            if not isinstance(pagination, dict):
                raise ProviderReadError("pagination_unproven")
            token = _text(pagination.get("nextToken"), maximum=4096, code="pagination_unproven")
            if token == native_cursor or cutoff is None:
                raise ProviderReadError("pagination_unproven")
            next_cursor = _encode_cursor(token, cutoff, scope_hash)
        evidence = "response_marketplace_id" if records else "requested_marketplace_id"
        return ReadPage(records=records, next_cursor=next_cursor, complete=next_cursor is None,
                        gaps=tuple(sorted(set(gaps))), source_version=SOURCE_VERSION,
                        country_evidence=f"{evidence}:{MARKETPLACE_ID}")
