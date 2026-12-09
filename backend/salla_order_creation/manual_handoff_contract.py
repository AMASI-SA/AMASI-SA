"""Closed, non-PII WhatsApp handoff contract and exact cart projections.

Private option VALUES never cross the bot handoff boundary. The owner must
review those fields explicitly; the final native order must still equal the
owner-approved quote, including its private values. Labels are never IDs.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re

SCHEMA = "amasi_sales_handoff_v2"
PATH = "/api/internal/whatsapp/sales-handoffs/record"
MAX_BODY = 16384
RETENTION = 90 * 86400
ID = re.compile(r"[1-9][0-9]{0,15}\Z", re.ASCII)
HEX = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
INTENT = re.compile(r"manual-[a-f0-9]{32}\Z", re.ASCII)
STRATEGIES = frozenset(("regular_candidate", "coupon_candidate", "shipping_candidate", "mixed_candidate", "unknown"))


class HandoffDenied(ValueError):
    def __init__(self, code="sales_handoff_unverified", status=409):
        self.code, self.status = code, status
        super().__init__(code)


def wire(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(value):
    return hashlib.sha256(wire(value)).hexdigest()


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise HandoffDenied("invalid_sales_handoff", 400)
        result[key] = value
    return result


def identifier(value):
    if type(value) is int:
        value = str(value)
    if type(value) is not str or ID.fullmatch(value) is None:
        raise HandoffDenied("sales_handoff_cart_unverified")
    return value


def canonical_lines(lines):
    if type(lines) is not list or not 1 <= len(lines) <= 10:
        raise HandoffDenied("invalid_sales_handoff", 400)
    result, seen, quantities = [], set(), {}
    for row in lines:
        if (type(row) is not dict or set(row) != {"product_id", "quantity", "options", "private_option_ids"}
                or type(row["product_id"]) is not str or ID.fullmatch(row["product_id"]) is None
                or type(row["quantity"]) is not int or not 1 <= row["quantity"] <= 99
                or type(row["options"]) is not list or len(row["options"]) > 8
                or type(row["private_option_ids"]) is not list or len(row["private_option_ids"]) > 8):
            raise HandoffDenied("invalid_sales_handoff", 400)
        options, option_ids, choices = [], set(), set()
        for option in row["options"]:
            if (type(option) is not dict or set(option) != {"option_id", "choice_ids"}
                    or type(option["option_id"]) is not str or ID.fullmatch(option["option_id"]) is None
                    or option["option_id"] in option_ids
                    or type(option["choice_ids"]) is not list or not 1 <= len(option["choice_ids"]) <= 8
                    or any(type(v) is not str or ID.fullmatch(v) is None for v in option["choice_ids"])
                    or len(set(option["choice_ids"])) != len(option["choice_ids"])
                    or choices.intersection(option["choice_ids"])):
                raise HandoffDenied("invalid_sales_handoff", 400)
            option_ids.add(option["option_id"])
            choices.update(option["choice_ids"])
            options.append({"option_id": option["option_id"], "choice_ids": sorted(option["choice_ids"])})
        private = row["private_option_ids"]
        if (len(choices) > 8 or any(type(v) is not str or ID.fullmatch(v) is None for v in private)
                or len(set(private)) != len(private) or option_ids.intersection(private)):
            raise HandoffDenied("invalid_sales_handoff", 400)
        clean = {"product_id": row["product_id"], "quantity": row["quantity"],
                 "options": sorted(options, key=lambda v: v["option_id"]), "private_option_ids": sorted(private)}
        identity = digest({k: v for k, v in clean.items() if k != "quantity"})
        quantities[clean["product_id"]] = quantities.get(clean["product_id"], 0) + clean["quantity"]
        if identity in seen or quantities[clean["product_id"]] > 99:
            raise HandoffDenied("invalid_sales_handoff", 400)
        seen.add(identity)
        result.append(clean)
    return sorted(result, key=wire)


def parse_handoff(body, *, now):
    try:
        if type(body) is not bytes or not 0 < len(body) <= MAX_BODY:
            raise ValueError()
        value = json.loads(body, object_pairs_hook=unique_json, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(value) is not dict or set(value) != {"schema", "handoff_ref", "observed_at", "retention_until", "strategy", "lines"}
                or value["schema"] != SCHEMA or type(value["handoff_ref"]) is not str
                or HEX.fullmatch(value["handoff_ref"]) is None or value["strategy"] not in STRATEGIES
                or any(type(value[k]) is not int or not 0 < value[k] < 253402300799 for k in ("observed_at", "retention_until"))
                or value["observed_at"] > now + 60 or value["retention_until"] <= now
                or value["retention_until"] != value["observed_at"] + RETENTION):
            raise ValueError()
        return {**value, "lines": canonical_lines(value["lines"])}
    except (TypeError, ValueError, KeyError, UnicodeError):
        raise HandoffDenied("invalid_sales_handoff", 400) from None


def quote_cart(order, product_evidence):
    """Only live catalog validation may classify private versus choice options."""
    if len(order.products) != len(product_evidence):
        raise HandoffDenied("sales_handoff_cart_unverified")
    lines = []
    for product, evidence in zip(order.products, product_evidence):
        if (product.identifier_type != "id" or str(evidence.get("product_id")) != str(product.identifier)
                or evidence.get("quantity") != product.quantity):
            raise HandoffDenied("sales_handoff_cart_unverified")
        private = sorted(identifier(v) for v in evidence.get("selected_text_option_ids", []))
        options = [{"option_id": str(option.id), "choice_ids": list(option.value)}
                   for option in product.options if str(option.id) not in private]
        if set(private) != {str(option.id) for option in product.options if str(option.id) in private}:
            raise HandoffDenied("sales_handoff_cart_unverified")
        lines.append({"product_id": str(product.identifier), "quantity": product.quantity,
                      "options": options, "private_option_ids": private})
    return canonical_lines(lines)


def handoff_cart_matches(source, selected):
    """Machine-exact catalog choices; private applicability is owner-attested.

The bot declares the complete available private option IDs, never whether an
optional field was filled. The live catalog still enforces required/visible
fields. A selected private ID not declared by the handoff is always rejected.
"""
    def core(line):
        return digest({key: value for key, value in line.items() if key != "private_option_ids"})
    source_by_core = {core(line): line for line in source}
    if len(source) != len(selected) or len(source_by_core) != len(source):
        return False
    found = set()
    for line in selected:
        key = core(line)
        if key in found or key not in source_by_core:
            return False
        found.add(key)
        if not set(line["private_option_ids"]).issubset(source_by_core[key]["private_option_ids"]):
            return False
    return True


def _field(row, name, default=None):
    return row.get(name, default) if isinstance(row, dict) else getattr(row, name, default)


def _native_option(row, private_ids):
    if type(row) is not dict:
        raise HandoffDenied("sales_handoff_native_options_unverified")
    raw = row.get("raw", row)
    if type(raw) is not dict:
        raise HandoffDenied("sales_handoff_native_options_unverified")
    oid = identifier(raw.get("option_id", raw.get("id")))
    candidates = [raw[k] for k in ("values", "value", "selected", "choice", "answer")
                  if raw.get(k) not in (None, "", [])]
    if not candidates:
        raise HandoffDenied("sales_handoff_native_options_unverified")
    # Salla's selected values list carries the authoritative selection IDs.
    value = candidates[0]
    if oid in private_ids:
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if isinstance(value, dict):
            value = value.get("value", value.get("text"))
        if type(value) is not str or not value.strip():
            raise HandoffDenied("sales_handoff_native_options_unverified")
        return oid, [value.strip()]
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        if raw.get("type") not in ("select", "radio", "image", "button", "checkbox"):
            raise HandoffDenied("sales_handoff_native_options_unverified")
        value = [value]
    ids = []
    for choice in value:
        if isinstance(choice, dict):
            choice = choice.get("choice_id", choice.get("value_id", choice.get("id")))
        ids.append(identifier(choice))
    if not ids or len(ids) != len(set(ids)):
        raise HandoffDenied("sales_handoff_native_options_unverified")
    return oid, sorted(ids)


def _private_by_product(lines):
    result = {}
    for line in lines:
        result.setdefault(line["product_id"], set()).update(line["private_option_ids"])
    return result


def approved_cart_snapshot(approved, lines):
    private_by_product = _private_by_product(lines)
    return sorted([{"product_id": str(product.identifier), "quantity": product.quantity,
                    "options": sorted([{"id": str(o.id), "values": list(o.value)
                                         if str(o.id) in private_by_product.get(str(product.identifier), set()) else sorted(o.value)}
                                        for o in product.options], key=lambda o: o["id"])}
                   for product in approved.products], key=wire)


def native_cart_snapshot(order, lines):
    items = _field(order, "items")
    if type(items) is not list or not 1 <= len(items) <= 10:
        raise HandoffDenied("sales_handoff_native_options_unverified")
    private_by_product, actual = _private_by_product(lines), []
    for item in items:
        product = identifier(_field(item, "product_id"))
        quantity = _field(item, "quantity")
        if (type(quantity) not in (int, float) or not math.isfinite(quantity)
                or int(quantity) != quantity or not 1 <= quantity <= 99
                or _field(item, "custom_fields", [])):
            raise HandoffDenied("sales_handoff_native_options_unverified")
        raw_options = _field(item, "options_raw", [])
        if type(raw_options) is not list:
            raise HandoffDenied("sales_handoff_native_options_unverified")
        seen, options = set(), []
        for raw in raw_options:
            oid, values = _native_option(raw, private_by_product.get(product, set()))
            if oid in seen:
                raise HandoffDenied("sales_handoff_native_options_unverified")
            seen.add(oid)
            options.append({"id": oid, "values": values})
        actual.append({"product_id": product, "quantity": int(quantity),
                       "options": sorted(options, key=lambda o: o["id"])})
    return sorted(actual, key=wire)


def native_order_matches(order, approved, lines):
    """Exact approved quote ↔ native order, without names/labels or guessed joins."""
    try:
        return approved_cart_snapshot(approved, lines) == native_cart_snapshot(order, lines)
    except (ValueError, TypeError, AttributeError, KeyError):
        return False


def private_cart_commitment(secret, owner, snapshot):
    """Purpose-derived HMAC: even low-entropy engraving names are not plain hashes."""
    if type(secret) is not bytes or not 32 <= len(secret) <= 128:
        raise HandoffDenied("sales_handoff_key_unavailable", 503)
    key = hmac.new(secret, b"amasi_sales_handoff_v2/approved_native_cart", hashlib.sha256).digest()
    return hmac.new(key, wire([owner, snapshot]), hashlib.sha256).hexdigest()


def linked_native_cart_matches(order, link, *, secret, owner):
    try:
        expected = link.get("native_cart_commitment")
        if type(expected) is not str or HEX.fullmatch(expected) is None or link.get("owner_id") != owner:
            return False
        actual = private_cart_commitment(secret, owner, native_cart_snapshot(order, link["lines"]))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, AttributeError, KeyError):
        return False
