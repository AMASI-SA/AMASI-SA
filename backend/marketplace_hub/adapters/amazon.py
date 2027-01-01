"""Amazon.sa Orders v2026-01-01 *synthetic* snapshot adapter.

There is deliberately no HTTP client, credential access, or operational writer.
The response is shaped like getOrder; supplementary options/return/cancellation
counts are explicitly separate Mezan simulation evidence, not Amazon fields.
See docs/marketplace-hub/AMAZON-SA.md for the capability and licensing boundary.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re


CHANNEL = "amazon_sa"
API_VERSION = "2026-01-01"
MARKETPLACE_ID = "A17E79C6D8DWNP"
SIMULATION_FORMAT = "mezan.amazon-sa.v1"

_STATUS = {
    "PENDING_AVAILABILITY": "pending", "PENDING": "pending",
    "UNSHIPPED": "confirmed", "PARTIALLY_SHIPPED": "partially_shipped",
    "SHIPPED": "shipped", "CANCELLED": "cancelled",
}


def _object(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"amazon_sa: invalid {field}")
    return value


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise ValueError(f"amazon_sa: invalid {field}")
    return value


def _quantity(value, field, *, positive=False):
    if type(value) is not int or not (int(positive) <= value <= 1_000_000):
        raise ValueError(f"amazon_sa: invalid {field}")
    return value


def _clock(value):
    try:
        result = datetime.fromisoformat(_text(value, "lastUpdatedTime").replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("amazon_sa: timezone-aware lastUpdatedTime required") from None
    return result.isoformat()


def _price(product, currency):
    if "price" not in product:
        return None
    price = _object(product["price"], "product.price")
    if "unitPrice" not in price:
        return None
    money = _object(price["unitPrice"], "unitPrice")
    if money.get("currencyCode") != currency:
        raise ValueError("amazon_sa: conflicting unit-price currency")
    amount = money.get("amount")
    if not isinstance(amount, str) or len(amount) > 50 or not re.fullmatch(r"\d+(?:\.\d+)?", amount):
        raise ValueError("amazon_sa: decimal-string price required")
    try:
        number = Decimal(amount)
        if not number.is_finite() or number < 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("amazon_sa: invalid unit price") from None
    return amount


def normalize(payload: dict, *, seller_id: str, event_id: str) -> dict:
    """Normalize an explicitly marked local synthetic getOrder snapshot.

    The caller supplies seller/event identity from its isolated staging scope.
    This does not parse ORDER_CHANGE notifications or establish API connectivity.
    Missing cumulative counts are rejected rather than presented as known zero.
    """
    payload = _object(payload, "simulation envelope")
    if payload.get("simulation") != SIMULATION_FORMAT or payload.get("api_version") != API_VERSION:
        raise ValueError("amazon_sa: explicit supported simulation envelope required")
    order = _object(_object(payload.get("response"), "response").get("order"), "order")
    sales = _object(order.get("salesChannel"), "salesChannel")
    if sales.get("channelName") != "AMAZON" or sales.get("marketplaceId") != MARKETPLACE_ID:
        raise ValueError("amazon_sa: Saudi Amazon marketplace required")
    evidence = _object(payload.get("synthetic_evidence"), "synthetic_evidence")
    currency = evidence.get("currency")
    if currency != "SAR":
        raise ValueError("amazon_sa: explicit SAR simulation currency required")
    cancelled = _object(evidence.get("cancelled_quantities"), "cancelled_quantities")
    returned = _object(evidence.get("returned_quantities"), "returned_quantities")
    options = _object(evidence.get("options"), "options")
    fulfillment = _object(order.get("fulfillment", {}), "fulfillment")
    raw_status = fulfillment.get("fulfillmentStatus")
    fulfilled_by = fulfillment.get("fulfilledBy")
    if raw_status is not None and not isinstance(raw_status, str):
        raise ValueError("amazon_sa: invalid fulfillmentStatus")
    if fulfilled_by is not None and not isinstance(fulfilled_by, str):
        raise ValueError("amazon_sa: invalid fulfilledBy")
    status = _STATUS.get(raw_status, "unknown")
    raw_lines = order.get("orderItems")
    if not isinstance(raw_lines, list) or not raw_lines or len(raw_lines) > 500:
        raise ValueError("amazon_sa: bounded nonempty orderItems required")
    seen = set()
    lines = []
    for raw in raw_lines:
        item = _object(raw, "order item")
        line_id = _text(item.get("orderItemId"), "orderItemId")
        if line_id in seen:
            raise ValueError("amazon_sa: duplicate orderItemId")
        seen.add(line_id)
        product = _object(item.get("product"), "product")
        quantity = _quantity(item.get("quantityOrdered"), "quantityOrdered", positive=True)
        item_fulfillment = _object(item.get("fulfillment"), "item fulfillment")
        shipped_quantity = _quantity(item_fulfillment.get("quantityFulfilled"), "quantityFulfilled")
        if "quantityUnfulfilled" in item_fulfillment:
            remaining = _quantity(item_fulfillment["quantityUnfulfilled"], "quantityUnfulfilled")
            if remaining > quantity:
                raise ValueError("amazon_sa: unfulfilled quantity exceeds ordered quantity")
        cancelled_quantity = _quantity(cancelled.get(line_id), "synthetic cancelled quantity")
        returned_quantity = _quantity(returned.get(line_id), "synthetic returned quantity")
        if shipped_quantity + cancelled_quantity > quantity or returned_quantity > shipped_quantity:
            raise ValueError("amazon_sa: inconsistent cumulative quantities")
        if status == "cancelled" and cancelled_quantity != quantity:
            raise ValueError("amazon_sa: cancelled snapshot needs full synthetic cancellation evidence")
        line_options = options.get(line_id)
        if not isinstance(line_options, list) or len(line_options) > 20:
            raise ValueError("amazon_sa: explicit bounded synthetic options required")
        safe_options = []
        for option in line_options:
            option = _object(option, "synthetic option")
            safe_options.append({"name": _text(option.get("name"), "option name"),
                                 "value": _text(option.get("value"), "option value")})
        lines.append({
            "external_line_id": line_id,
            "seller_sku": _text(product.get("sellerSku"), "sellerSku"),
            "variant_id": None,
            # ASIN is a catalogue identity, not proof of the seller's listing ID.
            "listing_id": None,
            "title": _text(product.get("title"), "product title"),
            "quantity": quantity, "shipped_quantity": shipped_quantity,
            "cancelled_quantity": cancelled_quantity, "returned_quantity": returned_quantity,
            "unit_price": _price(product, currency), "options": safe_options,
        })
    if any(set(values) != seen for values in (cancelled, returned, options)):
        raise ValueError("amazon_sa: synthetic line evidence must exactly cover orderItems")
    return {
        "channel": CHANNEL, "seller_id": _text(seller_id, "seller_id"),
        "external_order_id": _text(order.get("orderId"), "orderId"),
        "event_id": _text(event_id, "event_id"), "occurred_at": _clock(order.get("lastUpdatedTime")),
        "status": status, "currency": currency,
        "fulfillment": {"MERCHANT": "merchant", "AMAZON": "platform"}.get(fulfilled_by, "unknown"),
        "lines": lines,
    }


def synthetic_payload(scenario: str = "baseline") -> dict:
    """New deterministic simulation envelope; identifiers are never real orders.

    Supported examples: baseline, split_shipment, shipped, cancelled. Returns are
    intentionally absent from Amazon's FulfillmentStatus; the core stages its
    separate synthetic return scenario without inventing an Amazon API field.
    """
    states = {"baseline": ("UNSHIPPED", 0, 0), "split_shipment": ("PARTIALLY_SHIPPED", 1, 0),
              "shipped": ("SHIPPED", 2, 0), "cancelled": ("CANCELLED", 0, 2)}
    if scenario not in states:
        raise ValueError("amazon_sa: unsupported synthetic scenario")
    status, shipped, cancelled = states[scenario]
    return deepcopy({
        "simulation": SIMULATION_FORMAT, "api_version": API_VERSION,
        "response": {"order": {
            "orderId": "SYN-AMZ-ORDER-1", "createdTime": "2026-12-30T11:00:00Z",
            "lastUpdatedTime": "2026-12-30T12:00:00Z",
            "salesChannel": {"channelName": "AMAZON", "marketplaceId": MARKETPLACE_ID, "marketplaceName": "Amazon.sa"},
            "fulfillment": {"fulfillmentStatus": status, "fulfilledBy": "MERCHANT"},
            "orderItems": [{
                "orderItemId": "SYN-AMZ-LINE-1", "quantityOrdered": 2,
                "product": {"sellerSku": "SYN-AMZ-BLUE", "title": "منتج اصطناعي أزرق",
                            "price": {"unitPrice": {"amount": "57.50", "currencyCode": "SAR"}}},
                "fulfillment": {"quantityFulfilled": shipped, "quantityUnfulfilled": 2-shipped-cancelled},
            }],
        }},
        "synthetic_evidence": {
            "currency": "SAR", "cancelled_quantities": {"SYN-AMZ-LINE-1": cancelled},
            "returned_quantities": {"SYN-AMZ-LINE-1": 0},
            "options": {"SYN-AMZ-LINE-1": [{"name": "اللون", "value": "أزرق"}]},
        },
    })
