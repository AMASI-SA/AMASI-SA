"""Public FBPI v1 read contracts exercised through an injected fake transport.

This module cannot create a network transport or authenticate a seller. Native
DTOs deliberately retain gaps that prevent conversion to staged order events.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import re

import httpx

SOURCE_VERSION = "noon FBPI v1; public schema reviewed 2026-12-30"
SOURCE_URL = "https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-get-fbpi-order.md"
LIST_SOURCE_URL = "https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-list-fbpi-orders.md"
LIVE_SUPPORTED = False
_LIST_PATH = "/fbpi/v1/fbpi-orders/list"
_GET_PATH = re.compile(r"/fbpi/v1/fbpi-order/[A-Za-z0-9_-]{1,128}/get")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MP_STATUSES = frozenset({"MP_ITEM_STATUS_UNSPECIFIED", "MP_ITEM_STATUS_CONFIRMED", "MP_ITEM_STATUS_CANCELLED"})
_INTEGRATION_STATUSES = frozenset({"INTEGRATION_ITEM_STATUS_UNSPECIFIED", "INTEGRATION_ITEM_STATUS_ACKNOWLEDGED", "INTEGRATION_ITEM_STATUS_OUT_OF_STOCK", "INTEGRATION_ITEM_STATUS_SHIPPED"})
_DELIVERY_STATUSES = frozenset({"DELIVERY_STATUS_UNSPECIFIED", "DELIVERY_STATUS_DELIVERED", "DELIVERY_STATUS_UNDELIVERED"})


class ReadContractError(ValueError):
    """Fixed public code, never a response body or credential."""


def _text(value, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 300 or value != value.strip() or any(ord(c) < 32 for c in value):
        raise ReadContractError("noon_invalid_text")
    return value


def _id(value):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ReadContractError("noon_invalid_identifier")
    return value


def _timestamp(value):
    try:
        result = datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
        if result.utcoffset() is None:
            raise ValueError
        return result.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError):
        raise ReadContractError("noon_timestamp_unproven") from None


def _money(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ReadContractError("noon_invalid_money")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or result > Decimal("1000000000"):
        raise ReadContractError("noon_invalid_money")
    return result


@dataclass(frozen=True)
class FbpiItem:
    marketplace_item_id: str
    partner_sku: str
    marketplace_status: str | None
    integration_status: str | None
    delivery_status: str | None
    delivered_invoice_price: Decimal | None
    delivered_at: str | None
    quantity: None = None
    variant_id: None = None
    options: None = None


@dataclass(frozen=True)
class FbpiOrder:
    fbpi_order_id: str
    marketplace_order_id: str
    merchant_code: str
    warehouse_code: str
    country: str
    currency: str
    created_at: str
    items: tuple[FbpiItem, ...]
    gaps: tuple[str, ...]
    fulfillment_model: str = "FBPI"
    source_version: str = SOURCE_VERSION
    canonical_event_supported: bool = False


@dataclass(frozen=True)
class FbpiOrderPage:
    orders: tuple[FbpiOrder, ...]
    next_token: str
    # The public schema does not define an authoritative terminal-token shape.
    completion_proven: bool = False
    gaps: tuple[str, ...] = ("pagination_termination_unverified",)


def parse_fbpi_order(payload, *, merchant_code, warehouse_code):
    if not isinstance(payload, dict):
        raise ReadContractError("noon_invalid_order")
    if payload.get("mp_code") != "noon":
        raise ReadContractError("noon_marketplace_unqualified")
    if payload.get("mp_country_code") not in ("sa", "SA") or payload.get("customer_country_code") not in ("sa", "SA"):
        raise ReadContractError("noon_saudi_market_unqualified")
    if payload.get("currency_code") != "SAR":
        raise ReadContractError("noon_saudi_currency_unproven")
    if payload.get("merchant_code") != merchant_code or payload.get("warehouse_code") != warehouse_code:
        raise ReadContractError("noon_account_scope_mismatch")
    source_items = payload.get("items")
    if not isinstance(source_items, list) or not 1 <= len(source_items) <= 1000:
        raise ReadContractError("noon_invalid_items")
    gaps = {"order_update_sequence_unavailable", "source_event_id_unavailable", "line_quantities_unavailable", "cumulative_lifecycle_quantities_unavailable", "variant_options_unavailable"}
    items, seen = [], set()
    for item in source_items:
        if not isinstance(item, dict):
            raise ReadContractError("noon_invalid_item")
        item_id = _text(item.get("mp_item_nr"))
        if item_id in seen:
            raise ReadContractError("noon_duplicate_item")
        seen.add(item_id)
        states = []
        for name, allowed in (("mp_status", _MP_STATUSES), ("integration_status", _INTEGRATION_STATUSES), ("delivery_status", _DELIVERY_STATUSES)):
            raw = item.get(name)
            if raw is not None and not isinstance(raw, str):
                raise ReadContractError("noon_invalid_item_status")
            state = raw if raw in allowed else None
            if state is None or raw.endswith("UNSPECIFIED"):
                gaps.add("item_status_unproven")
            states.append(state)
        amount = _money(item.get("delivered_invoice_price"))
        if amount is None:
            gaps.add("delivered_invoice_price_unavailable")
        delivered = item.get("delivered_at")
        items.append(FbpiItem(item_id, _text(item.get("partner_sku")), *states, amount,
                              _timestamp(delivered) if delivered is not None else None))
    return FbpiOrder(_text(payload.get("fbpi_order_nr")), _text(payload.get("mp_order_nr")),
                     merchant_code, warehouse_code, "SA", "SAR", _timestamp(payload.get("order_created_at")),
                     tuple(items), tuple(sorted(gaps)))


class NoonReadClient:
    """Only two documented FBPI reads, with no live transport option."""

    def __init__(self, *, transport, warehouse_code, merchant_code, api_version="v1"):
        if type(transport) is not httpx.MockTransport:
            raise ReadContractError("offline_mock_transport_required")
        if api_version != "v1":
            raise ReadContractError("noon_unsupported_api_version")
        self.transport = transport
        self.warehouse_code = _id(warehouse_code)
        self.merchant_code = _id(merchant_code)

    async def _read(self, method, path, *, params=None, body=None):
        if type(self.transport) is not httpx.MockTransport:
            raise ReadContractError("offline_mock_transport_required")
        if not ((method == "GET" and _GET_PATH.fullmatch(path)) or (method == "POST" and path == _LIST_PATH)):
            raise ReadContractError("noon_operation_not_allowlisted")
        try:
            async with httpx.AsyncClient(transport=self.transport, base_url="https://noon.offline.invalid", trust_env=False, follow_redirects=False) as client:
                response = await client.request(method, path, params=params, json=body,
                                                headers={"User-Agent": "MezanOfflineReadContract/1.0", "Accept": "application/json"})
        except httpx.HTTPError:
            raise ReadContractError("noon_fake_transport_error") from None
        if response.status_code == 429:
            raise ReadContractError("noon_rate_limited")
        if response.status_code != 200:
            raise ReadContractError("noon_read_refused")
        if response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json" or len(response.content) > 2000000:
            raise ReadContractError("noon_invalid_response")
        try:
            payload = json.loads(response.content, parse_float=Decimal)
        except (ValueError, TypeError):
            raise ReadContractError("noon_invalid_json") from None
        if not isinstance(payload, dict):
            raise ReadContractError("noon_invalid_response")
        return payload

    async def get_fbpi_order(self, fbpi_order_nr):
        order_id = _id(fbpi_order_nr)
        payload = await self._read("GET", f"/fbpi/v1/fbpi-order/{order_id}/get")
        result = parse_fbpi_order(payload, merchant_code=self.merchant_code, warehouse_code=self.warehouse_code)
        if result.fbpi_order_id != order_id:
            raise ReadContractError("noon_order_identity_mismatch")
        return result

    async def list_fbpi_order_page(self, *, next_token="", created_after=None, created_before=None):
        if not isinstance(next_token, str) or len(next_token) > 2048 or any(ord(c) < 32 for c in next_token):
            raise ReadContractError("noon_invalid_cursor")
        body = {"warehouse_code": self.warehouse_code}
        for key, value in (("created_after", created_after), ("created_before", created_before)):
            if value is not None:
                body[key] = _timestamp(value).replace("+00:00", "Z")
        if (created_after is not None and created_before is not None
                and datetime.fromisoformat(body["created_after"].replace("Z", "+00:00"))
                > datetime.fromisoformat(body["created_before"].replace("Z", "+00:00"))):
            raise ReadContractError("noon_invalid_date_window")
        payload = await self._read("POST", _LIST_PATH, params={"next_token": next_token}, body=body)
        token = payload.get("next_token")
        if not isinstance(token, str) or len(token) > 2048 or any(ord(c) < 32 for c in token):
            raise ReadContractError("noon_invalid_cursor")
        if token and token == next_token:
            raise ReadContractError("noon_cursor_not_advanced")
        rows = payload.get("orders")
        if not isinstance(rows, list) or len(rows) > 50:
            raise ReadContractError("noon_invalid_page")
        orders = tuple(parse_fbpi_order(row, merchant_code=self.merchant_code, warehouse_code=self.warehouse_code) for row in rows)
        if len({row.fbpi_order_id for row in orders}) != len(orders):
            raise ReadContractError("noon_duplicate_order")
        return FbpiOrderPage(orders, token)

    async def get_fbn_orders(self):
        # FBPI contracts cannot be relabelled as platform-warehouse FBN reads.
        raise ReadContractError("noon_fbn_read_contract_unverified")
