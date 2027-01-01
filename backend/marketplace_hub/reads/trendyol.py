"""Current International/Gulf read contracts over an injected MockTransport.

Product V2, Order V2 and the separately documented cursor stream stay distinct.
No credentials, default network transport or canonical-order inference exist.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
import re

import httpx

SOURCE_VERSION = "Trendyol International docs v3.0; Product V2 / Order V2; reviewed 2026-12-30"
PRODUCT_SOURCE_URL = "https://developers.trendyol.com/v3.0/docs/product-filter-base-information-v2"
ORDER_SOURCE_URL = "https://developers.trendyol.com/v3.0/docs/2-get-shipment-packages"
STREAM_SOURCE_URL = "https://developers.trendyol.com/v3.0/docs/get-shipment-packages-stream"
LIVE_SUPPORTED = False
_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_STATUSES = frozenset({"Created", "Picking", "Invoiced", "Shipped", "Cancelled", "Delivered", "UnDelivered", "Returned", "AtCollectionPoint", "UnSupplied", "UnPacked", "Awaiting", "Verified"})


class ReadContractError(ValueError):
    """Fixed code only; provider error bodies are not propagated."""


def _text(value, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 300 or value != value.strip() or any(ord(c) < 32 for c in value):
        raise ReadContractError("trendyol_invalid_text")
    return value


def _integer(value, *, minimum=0, maximum=253402300799999):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ReadContractError("trendyol_invalid_integer")
    return value


def _money(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ReadContractError("trendyol_invalid_money")
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000"):
        raise ReadContractError("trendyol_invalid_money")
    return amount


@dataclass(frozen=True)
class ProductStatus:
    barcode: str
    approved: bool
    approved_date_ms: int | None
    archived: bool
    listing_id: str
    content_id: int
    requested_storefront: str = "SA"
    country_evidence: str = "request_context_only"
    currency: None = None
    gaps: tuple[str, ...] = ("response_market_not_attested", "price_stock_options_not_in_status_response", "seller_authorization_unverified")
    source_version: str = SOURCE_VERSION


@dataclass(frozen=True)
class PackageLine:
    line_id: int
    seller_sku: str
    barcode: str
    quantity: int
    source_status: str | None
    currency: str | None
    unit_price: Decimal | None
    observed_options: tuple[tuple[str, str], ...]
    variant_id: None = None
    shipped_quantity: None = None
    cancelled_quantity: None = None
    returned_quantity: None = None


@dataclass(frozen=True)
class OrderPackage:
    order_number: str
    package_id: int
    supplier_id: str
    country: str
    currency: str
    source_status: str | None
    modified_ms: int
    lines: tuple[PackageLine, ...]
    gaps: tuple[str, ...]
    source_version: str = SOURCE_VERSION
    canonical_event_supported: bool = False


def parse_order_package(payload, *, supplier_id):
    if not isinstance(payload, dict):
        raise ReadContractError("trendyol_invalid_package")
    # The published RO/TRY example is intentionally rejected, not relabelled SA.
    country = payload.get("orderCountryCode")
    if country != "SA":
        raise ReadContractError("trendyol_saudi_market_unqualified")
    if payload.get("currencyCode") != "SAR":
        raise ReadContractError("trendyol_saudi_currency_unproven")
    actual_supplier = _integer(payload.get("supplierId"), minimum=1)
    if str(actual_supplier) != supplier_id:
        raise ReadContractError("trendyol_seller_scope_mismatch")
    gaps = {"package_not_complete_order", "source_event_id_unavailable", "cumulative_lifecycle_quantities_unavailable", "variant_mapping_unqualified", "fulfillment_mode_unqualified"}
    rows = payload.get("lines")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        raise ReadContractError("trendyol_invalid_lines")
    lines, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ReadContractError("trendyol_invalid_line")
        line_id = _integer(row.get("lineId"), minimum=1)
        if line_id in seen:
            raise ReadContractError("trendyol_duplicate_line")
        seen.add(line_id)
        currency = _text(row.get("currencyCode"), optional=True)
        if currency is None:
            gaps.add("line_currency_unavailable")
        elif currency != "SAR":
            raise ReadContractError("trendyol_line_currency_mismatch")
        price = _money(row.get("lineUnitPrice"))
        if price is None:
            gaps.add("line_price_unavailable")
        options = []
        for name in ("productColor", "productSize"):
            value = row.get(name)
            if value is not None:
                options.append((name, _text(value)))
        if not options:
            gaps.add("line_options_unavailable")
        status = _text(row.get("orderLineItemStatusName"), optional=True)
        if status not in _STATUSES:
            gaps.add("line_status_unproven")
        lines.append(PackageLine(line_id, _text(row.get("stockCode")), _text(row.get("barcode")),
                                 _integer(row.get("quantity"), minimum=1, maximum=100000), status,
                                 currency, price, tuple(options)))
    status = _text(payload.get("shipmentPackageStatus"), optional=True)
    if status not in _STATUSES:
        gaps.add("package_status_unproven")
    alias = payload.get("status")
    if alias is not None and alias != status:
        raise ReadContractError("trendyol_status_alias_conflict")
    return OrderPackage(_text(payload.get("orderNumber")), _integer(payload.get("shipmentPackageId"), minimum=1),
                        supplier_id, "SA", "SAR", status, _integer(payload.get("lastModifiedDate"), minimum=1),
                        tuple(lines), tuple(sorted(gaps)))


class TrendyolReadClient:
    def __init__(self, *, transport, seller_id, storefront="SA", order_version="v2", product_version="v2"):
        if type(transport) is not httpx.MockTransport:
            raise ReadContractError("offline_mock_transport_required")
        if storefront != "SA":
            raise ReadContractError("trendyol_unsupported_storefront")
        if order_version != "v2" or product_version != "v2":
            raise ReadContractError("trendyol_unsupported_api_version")
        if not isinstance(seller_id, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", seller_id):
            raise ReadContractError("trendyol_invalid_seller_id")
        self.transport, self.seller_id = transport, seller_id
        self.order_path = f"/integration/order/sellers/{seller_id}/v2/orders"
        # Current stream has its own documented path, without an invented v2 segment.
        self.stream_path = f"/integration/order/sellers/{seller_id}/orders/stream"
        self.product_prefix = f"/integration/product/sellers/{seller_id}/product/"

    async def _read(self, method, path, *, params=None):
        if type(self.transport) is not httpx.MockTransport:
            raise ReadContractError("offline_mock_transport_required")
        is_product = path.startswith(self.product_prefix) and _ID.fullmatch(path[len(self.product_prefix):])
        if method != "GET" or not (path in {self.order_path, self.stream_path} or is_product):
            raise ReadContractError("trendyol_operation_not_allowlisted")
        try:
            async with httpx.AsyncClient(transport=self.transport, base_url="https://trendyol.offline.invalid", trust_env=False, follow_redirects=False) as client:
                response = await client.get(path, params=params, headers={"storeFrontCode": "SA", "Accept-Language": "en", "User-Agent": "MezanOfflineReadContract/1.0", "Accept": "application/json"})
        except httpx.HTTPError:
            raise ReadContractError("trendyol_fake_transport_error") from None
        if response.status_code == 429:
            raise ReadContractError("trendyol_rate_limited")
        if response.status_code != 200:
            raise ReadContractError("trendyol_read_refused")
        if response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json" or len(response.content) > 2000000:
            raise ReadContractError("trendyol_invalid_response")
        try:
            payload = json.loads(response.content, parse_float=Decimal)
        except (TypeError, ValueError):
            raise ReadContractError("trendyol_invalid_json") from None
        if not isinstance(payload, dict):
            raise ReadContractError("trendyol_invalid_response")
        return payload

    async def get_product_status(self, barcode):
        if not isinstance(barcode, str) or not _ID.fullmatch(barcode):
            raise ReadContractError("trendyol_invalid_barcode")
        payload = await self._read("GET", self.product_prefix + barcode)
        if payload.get("barcode") != barcode:
            raise ReadContractError("trendyol_barcode_identity_mismatch")
        if type(payload.get("approved")) is not bool or type(payload.get("archived")) is not bool:
            raise ReadContractError("trendyol_invalid_product_status")
        date = payload.get("approvedDate")
        return ProductStatus(barcode, payload["approved"], _integer(date, minimum=1) if date is not None else None,
                             payload["archived"], _text(payload.get("listingId")), _integer(payload.get("contentId"), minimum=1))

    @staticmethod
    def _window(start, end, max_pages):
        _integer(start, minimum=1)
        _integer(end, minimum=1)
        _integer(max_pages, minimum=1, maximum=50)
        if end < start or end - start > 14 * 24 * 60 * 60 * 1000:
            raise ReadContractError("trendyol_invalid_date_window")

    async def list_order_packages(self, *, start_ms, end_ms, max_pages=4):
        self._window(start_ms, end_ms, max_pages)
        packages, identities, expected = [], set(), None
        for page in range(max_pages):
            payload = await self._read("GET", self.order_path, params={"page": page, "size": 50, "startDate": start_ms, "endDate": end_ms})
            total = _integer(payload.get("totalElements"), maximum=10000)
            pages = _integer(payload.get("totalPages"), maximum=10000)
            if expected is None:
                expected = (total, pages)
            response_page = _integer(payload.get("page"), maximum=10000)
            if expected != (total, pages) or response_page != page:
                raise ReadContractError("trendyol_page_identity_mismatch")
            size = _integer(payload.get("size"), minimum=1, maximum=200)
            rows = payload.get("content")
            if not isinstance(rows, list) or len(rows) > size or (total > 0 and pages <= page):
                raise ReadContractError("trendyol_invalid_page")
            for row in rows:
                parsed = parse_order_package(row, supplier_id=self.seller_id)
                if parsed.package_id in identities:
                    raise ReadContractError("trendyol_duplicate_package")
                identities.add(parsed.package_id)
                packages.append(parsed)
            if page + 1 >= pages:
                if len(packages) != total:
                    raise ReadContractError("trendyol_incomplete_page_set")
                return tuple(packages)
        raise ReadContractError("trendyol_page_budget_exhausted")

    async def stream_order_packages(self, *, start_ms, end_ms, max_pages=4):
        self._window(start_ms, end_ms, max_pages)
        packages, seen_cursors, identities, cursor = [], set(), set(), None
        for _ in range(max_pages):
            params = {"lastModifiedStartDate": start_ms, "lastModifiedEndDate": end_ms, "size": 50}
            if cursor is not None:
                params["nextCursor"] = cursor
            payload = await self._read("GET", self.stream_path, params=params)
            if type(payload.get("hasMore")) is not bool:
                raise ReadContractError("trendyol_invalid_cursor_state")
            size = _integer(payload.get("size"), minimum=1, maximum=200)
            rows = payload.get("content")
            if not isinstance(rows, list) or len(rows) > size:
                raise ReadContractError("trendyol_invalid_page")
            for row in rows:
                parsed = parse_order_package(row, supplier_id=self.seller_id)
                if parsed.package_id in identities:
                    raise ReadContractError("trendyol_duplicate_package")
                identities.add(parsed.package_id)
                packages.append(parsed)
            if not payload["hasMore"]:
                return tuple(packages)
            cursor = payload.get("nextCursor")
            if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048 or any(ord(c) < 32 for c in cursor) or cursor in seen_cursors:
                raise ReadContractError("trendyol_invalid_or_repeated_cursor")
            seen_cursors.add(cursor)
        raise ReadContractError("trendyol_cursor_budget_exhausted")
