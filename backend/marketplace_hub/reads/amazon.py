"""Official Orders v2026-01-01 read contract exercised ONLY with local fixtures.

No network module, credentials, account session, HTTP client factory, scheduler,
or operational writer is available here. Unknown native fields stay unknown.
See docs/marketplace-hub/OFFICIAL-READ-AMAZON.md for fixture provenance and gaps.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import re


API_VERSION = "2026-01-01"
READ_CONTRACT = "mezan.amazon.orders.read-fixture.v1"
SAUDI_MARKETPLACE_ID = "A17E79C6D8DWNP"
MAX_RESPONSE_BYTES = 128_000
_QUERY = (("includedData", "FULFILLMENT,PROCEEDS,CANCELLATION"),)
_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_PATH = re.compile(r"/orders/2026-01-01/orders/[A-Za-z0-9_-]{1,200}")
_STATUS = {"PENDING_AVAILABILITY": "pending", "PENDING": "pending", "UNSHIPPED": "confirmed",
           "PARTIALLY_SHIPPED": "partially_shipped", "SHIPPED": "shipped", "CANCELLED": "cancelled"}


class ReadError(ValueError):
    """Allowlisted error code without upstream response content or identifiers."""
    def __init__(self, code, *, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class FixtureReply:
    status_code: int
    body: bytes
    content_type: str = "application/json"

    @classmethod
    def from_json(cls, status_code, body):
        return cls(status_code, json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8"))


class FakeAmazonTransport:
    """A finite in-memory reply queue; never accepts a URL, header or credential.

    The exact class is required by read_order; arbitrary client implementations
    and subclasses are not accepted as replacements for this offline boundary.
    """
    def __init__(self, replies, *, max_requests=3):
        if type(max_requests) is not int or not 1 <= max_requests <= 8:
            raise ReadError("invalid_fixture_budget")
        if not isinstance(replies, (list, tuple)) or len(replies) > 8 or any(type(x) is not FixtureReply for x in replies):
            raise ReadError("invalid_fixture_replies")
        self._replies = tuple(replies)
        self._max_requests = max_requests
        self.requests = []

    def send(self, *, method, path, query):
        if method != "GET" or not isinstance(path, str) or not _PATH.fullmatch(path) or query != _QUERY:
            raise ReadError("operation_not_supported")
        if len(self.requests) >= self._max_requests:
            raise ReadError("fixture_request_budget")
        index = len(self.requests)
        if index >= len(self._replies):
            raise ReadError("fixture_response_missing")
        self.requests.append({"method": method, "path": path, "query": tuple(query)})
        return self._replies[index]


def _object(value):
    if not isinstance(value, dict):
        raise ReadError("invalid_response_shape")
    return value


def _text(value, *, optional=False, maximum=500):
    if optional and value is None:
        return None
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(x) < 32 for x in value)):
        raise ReadError("invalid_text")
    return value


def _timestamp(value):
    try:
        result = datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise ReadError("invalid_timestamp") from None


def _quantity(value, *, optional=False, positive=False):
    if optional and value is None:
        return None
    if type(value) is not int or not int(positive) <= value <= 100000:
        raise ReadError("invalid_quantity")
    return value


def _money(value):
    if value is None:
        return None
    value = _object(value)
    amount, currency = value.get("amount"), value.get("currencyCode")
    if (not isinstance(amount, str) or len(amount) > 30
            or re.fullmatch(r"\d+(?:\.\d+)?", amount) is None
            or not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None):
        raise ReadError("invalid_money")
    try:
        decimal = Decimal(amount)
        if not decimal.is_finite() or not 0 <= decimal <= Decimal("1000000000"):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ReadError("invalid_money") from None
    return {"amount": amount, "currency": currency}


def parse_get_order(body):
    """Project documented native fields; never supplies missing staging evidence.

    getOrder's published example is UK/GBP. A Saudi marketplace check is exposed
    explicitly; neither market nor currency is rewritten by this parser.
    """
    order = _object(_object(body).get("order"))
    sales = _object(order.get("salesChannel"))
    if sales.get("channelName") != "AMAZON":
        raise ReadError("amazon_channel_required")
    marketplace = _text(sales.get("marketplaceId"), optional=True)
    fulfillment = _object(order.get("fulfillment", {}))
    source_status = _text(fulfillment.get("fulfillmentStatus"), optional=True)
    fulfilled_by = _text(fulfillment.get("fulfilledBy"), optional=True)
    raw_lines = order.get("orderItems")
    if not isinstance(raw_lines, list) or not 1 <= len(raw_lines) <= 100:
        raise ReadError("invalid_lines")
    currencies = set()
    total = _money(_object(order.get("proceeds", {})).get("grandTotal"))
    if total:
        currencies.add(total["currency"])
    lines, gaps, seen = [], [], set()
    for index, source in enumerate(raw_lines):
        source = _object(source)
        line_id = _text(source.get("orderItemId"))
        if line_id in seen:
            raise ReadError("duplicate_line")
        seen.add(line_id)
        product = _object(source.get("product"))
        progress = _object(source.get("fulfillment", {}))
        quantity = _quantity(source.get("quantityOrdered"), positive=True)
        shipped = _quantity(progress.get("quantityFulfilled"), optional=True)
        unfulfilled = _quantity(progress.get("quantityUnfulfilled"), optional=True)
        if ((shipped is not None and shipped > quantity) or (unfulfilled is not None and unfulfilled > quantity)
                or (shipped is not None and unfulfilled is not None and shipped + unfulfilled > quantity)):
            raise ReadError("inconsistent_quantities")
        price = _money(_object(product.get("price", {})).get("unitPrice"))
        if price:
            currencies.add(price["currency"])
        line = {
            "external_line_id": line_id, "seller_sku": _text(product.get("sellerSku"), optional=True),
            "title": _text(product.get("title"), optional=True), "asin": _text(product.get("asin"), optional=True),
            "quantity": quantity, "shipped_quantity": shipped, "unfulfilled_quantity": unfulfilled,
            "unit_price": price["amount"] if price else None,
            "unit_price_currency": price["currency"] if price else None,
            "cancelled_quantity": None, "returned_quantity": None,
            "variant_id": None, "listing_id": None, "options": None,
        }
        for field in ("seller_sku", "title", "shipped_quantity", "unit_price", "cancelled_quantity",
                      "returned_quantity", "variant_id", "listing_id", "options"):
            if line[field] is None:
                gaps.append(f"lines.{index}.{field}")
        lines.append(line)
    if len(currencies) > 1:
        raise ReadError("currency_conflict")
    currency = next(iter(currencies), None)
    if currency is None:
        gaps.append("currency")
    if marketplace != SAUDI_MARKETPLACE_ID:
        gaps.append("saudi_marketplace")
    return {
        "read_contract": READ_CONTRACT, "api_version": API_VERSION,
        "provider": "amazon_sp_api", "target_channel": "amazon_sa",
        "external_order_id": _text(order.get("orderId")), "created_at": _timestamp(order.get("createdTime")),
        "occurred_at": _timestamp(order.get("lastUpdatedTime")), "marketplace_id": marketplace,
        "saudi_marketplace": marketplace == SAUDI_MARKETPLACE_ID, "currency": currency,
        "status": _STATUS.get(source_status, "unknown"), "source_status": source_status,
        "fulfillment": {"MERCHANT": "merchant", "AMAZON": "platform"}.get(fulfilled_by, "unknown"),
        "lines": lines, "gaps": gaps, "offline_fixture": True, "live_evidence": False,
    }


def _unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def read_order(transport, *, order_id):
    """One allowlisted GET against an injected finite fake; no automatic retry."""
    if type(transport) is not FakeAmazonTransport:
        raise ReadError("fake_transport_required")
    if not isinstance(order_id, str) or _ID.fullmatch(order_id) is None:
        raise ReadError("invalid_order_id")
    reply = transport.send(method="GET", path=f"/orders/{API_VERSION}/orders/{order_id}", query=_QUERY)
    if type(reply.status_code) is not int:
        raise ReadError("unexpected_read_status")
    if reply.status_code in {401, 403}:
        raise ReadError("authorization_unproven")
    if reply.status_code == 404:
        raise ReadError("order_not_found")
    if reply.status_code == 429:
        raise ReadError("rate_limited", retryable=True)
    if type(reply.status_code) is int and 500 <= reply.status_code <= 599:
        raise ReadError("provider_unavailable", retryable=True)
    if reply.status_code != 200:
        raise ReadError("unexpected_read_status")
    if not isinstance(reply.body, bytes) or len(reply.body) > MAX_RESPONSE_BYTES:
        raise ReadError("response_size_limit")
    if not isinstance(reply.content_type, str) or reply.content_type.split(";", 1)[0].strip().lower() != "application/json":
        raise ReadError("response_content_type")
    try:
        body = json.loads(reply.body.decode("utf-8"), object_pairs_hook=_unique_json_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ReadError("invalid_json") from None
    native = parse_get_order(body)
    if native["external_order_id"] != order_id:
        raise ReadError("response_order_mismatch")
    return native


def to_staging_event(native, *, seller_id, event_id, synthetic_context):
    """Explicit simulated enrichment; never claims native return/option evidence.

    The native country/currency/shipped quantity cannot be overridden here. The
    public UK example therefore cannot become a Saudi order via this function.
    The returned event is not written anywhere by this module.
    """
    if (not isinstance(native, dict) or native.get("read_contract") != READ_CONTRACT
            or native.get("offline_fixture") is not True or native.get("live_evidence") is not False):
        raise ReadError("native_fixture_required")
    if not native.get("saudi_marketplace") or native.get("marketplace_id") != SAUDI_MARKETPLACE_ID or native.get("currency") != "SAR":
        raise ReadError("saudi_scope_unproven")
    if not isinstance(synthetic_context, dict) or synthetic_context.get("synthetic") is not True:
        raise ReadError("explicit_synthetic_context_required")
    evidence = synthetic_context.get("lines")
    if not isinstance(evidence, dict) or set(evidence) != {line["external_line_id"] for line in native["lines"]}:
        raise ReadError("synthetic_context_incomplete")
    synthetic_fields, lines = [], []
    required = {"cancelled_quantity", "returned_quantity", "options", "variant_id", "listing_id"}
    for index, source in enumerate(native["lines"]):
        if any(source.get(field) is None for field in ("seller_sku", "title", "shipped_quantity")):
            raise ReadError("native_required_field_unknown")
        extra = evidence[source["external_line_id"]]
        if not isinstance(extra, dict) or set(extra) != required:
            raise ReadError("synthetic_context_incomplete")
        line = {field: deepcopy(source[field]) for field in (
            "external_line_id", "seller_sku", "title", "quantity", "shipped_quantity", "unit_price")}
        line.update(deepcopy(extra))
        synthetic_fields.extend(f"lines.{index}.{field}" for field in sorted(required))
        lines.append(line)
    from ..contract import ContractError, validate_event
    try:
        event = validate_event({"channel": "amazon_sa", "seller_id": seller_id, "event_id": event_id,
            "external_order_id": native["external_order_id"], "occurred_at": native["occurred_at"],
            "status": native["status"], "fulfillment": native["fulfillment"], "currency": native["currency"], "lines": lines})
    except ContractError:
        raise ReadError("synthetic_staging_contract_unproven") from None
    return {"event": event, "synthetic": True, "live_evidence": False,
            "synthetic_fields": synthetic_fields, "native_read_contract": READ_CONTRACT}
