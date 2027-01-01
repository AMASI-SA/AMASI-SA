"""Offline synthetic order adapter for Trendyol Gulf / KSA.

This schema is owned by Mezan, not a promise about the marketplace's wire
format. No credentials, HTTP client, or provider write path exists here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

CHANNEL = "trendyol_ksa"
SCHEMA = "mezan.trendyol_ksa.synthetic.v1"
LIVE_SUPPORTED = False
_STATUSES = frozenset({
    "pending", "confirmed", "partially_shipped", "shipped", "cancelled",
    "partially_returned", "returned", "unknown",
})


def _text(value, field, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError(f"invalid {field}")
    if value != value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f"invalid {field}")
    return value


def _counter(value, field, *, positive=False):
    if type(value) is not int or value < (1 if positive else 0) or value > 100000:
        raise ValueError(f"invalid {field}")
    return value


def _money(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 32:
        raise ValueError("invalid unit_price")
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("invalid unit_price") from error
    if (
        not amount.is_finite() or amount < 0 or amount > Decimal("1000000000")
        or amount.as_tuple().exponent < -2
    ):
        raise ValueError("invalid unit_price")
    return format(amount, ".2f")


def normalize(payload: dict, *, seller_id: str, event_id: str) -> dict:
    """Convert only an explicitly marked SA synthetic fixture to the shared seam."""
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != SCHEMA
        or payload.get("synthetic") is not True
        or payload.get("country_code") != "SA"
    ):
        raise ValueError("only the documented SA synthetic schema is supported")
    seller = _text(seller_id, "seller_id")
    event = _text(event_id, "event_id")
    order = payload.get("order")
    if not isinstance(order, dict) or order.get("currency") != "SAR":
        raise ValueError("invalid Saudi order or currency")
    occurred = _text(order.get("updated_at"), "updated_at")
    try:
        timestamp = datetime.fromisoformat(occurred.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("invalid updated_at") from error
    if timestamp.utcoffset() is None:
        raise ValueError("updated_at must include timezone")
    fulfillment = order.get("fulfillment", "unknown")
    if fulfillment not in {"merchant", "platform", "unknown"}:
        raise ValueError("invalid fulfillment")
    source_lines = order.get("lines")
    if not isinstance(source_lines, list) or not 1 <= len(source_lines) <= 100:
        raise ValueError("invalid lines")
    lines, seen = [], set()
    for source in source_lines:
        if not isinstance(source, dict):
            raise ValueError("invalid line")
        identity = _text(source.get("id"), "line id")
        if identity in seen:
            raise ValueError("duplicate external line identity")
        seen.add(identity)
        quantity = _counter(source.get("quantity"), "quantity", positive=True)
        shipped = _counter(source.get("shipped_quantity"), "shipped_quantity")
        cancelled = _counter(source.get("cancelled_quantity"), "cancelled_quantity")
        returned = _counter(source.get("returned_quantity"), "returned_quantity")
        if shipped + cancelled > quantity or returned > shipped:
            raise ValueError("inconsistent fulfillment counters")
        source_options = source.get("options", [])
        if not isinstance(source_options, list) or len(source_options) > 20:
            raise ValueError("invalid options")
        options = []
        for option in source_options:
            if not isinstance(option, dict):
                raise ValueError("invalid option")
            options.append({
                "name": _text(option.get("name"), "option name"),
                "value": _text(option.get("value"), "option value"),
            })
        lines.append({
            "external_line_id": identity,
            "seller_sku": _text(source.get("seller_sku"), "seller_sku"),
            "variant_id": _text(source.get("variant_id"), "variant_id", optional=True),
            "listing_id": _text(source.get("listing_id"), "listing_id", optional=True),
            "title": _text(source.get("title"), "title"),
            "quantity": quantity,
            "shipped_quantity": shipped,
            "cancelled_quantity": cancelled,
            "returned_quantity": returned,
            "unit_price": _money(source.get("unit_price")),
            "options": options,
        })
    source_status = order.get("status")
    status = source_status if isinstance(source_status, str) and source_status in _STATUSES else "unknown"
    return {
        "channel": CHANNEL,
        "seller_id": seller,
        "external_order_id": _text(order.get("id"), "order id"),
        "event_id": event,
        "occurred_at": timestamp.astimezone(timezone.utc).isoformat(),
        "status": status,
        "currency": "SAR",
        "fulfillment": fulfillment,
        "lines": lines,
    }


def synthetic_payload(scenario: str = "baseline") -> dict:
    """Fresh deterministic Mezan fixture; it is never a provider connection test."""
    lifecycle = {
        "baseline": ("confirmed", 0, 0, 0),
        "split_shipment": ("partially_shipped", 1, 0, 0),
        "partial_return": ("partially_returned", 2, 0, 1),
        "cancelled": ("cancelled", 0, 2, 0),
        "unknown_status": ("synthetic-new-status", 0, 0, 0),
        "unmatched_variant": ("confirmed", 0, 0, 0),
    }
    if scenario not in lifecycle:
        raise ValueError("unsupported synthetic scenario")
    status, shipped, cancelled, returned = lifecycle[scenario]
    return {
        "schema": SCHEMA,
        "synthetic": True,
        "country_code": "SA",
        "order": {
            "id": "SYN-ORDER-1001",
            "updated_at": "2026-12-30T12:00:00+00:00",
            "status": status,
            "currency": "SAR",
            "fulfillment": "merchant",
            "lines": [{
                "id": "SYN-LINE-1",
                "seller_sku": "SYN-SKU-BLUE",
                "variant_id": "SYN-VARIANT-UNKNOWN" if scenario == "unmatched_variant" else "SYN-VARIANT-BLUE",
                "listing_id": "SYN-LISTING-BLUE",
                "title": "منتج تجريبي أزرق",
                "quantity": 2,
                "shipped_quantity": shipped,
                "cancelled_quantity": cancelled,
                "returned_quantity": returned,
                "unit_price": "49.90",
                "options": [{"name": "اللون", "value": "أزرق"}],
            }],
        },
    }
