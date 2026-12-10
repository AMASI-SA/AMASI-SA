"""Bounded customer-facing details from one freshly verified Salla order.

This is a pure allowlist projection. It never accesses customer/contact,
address, payment or staff-note fields, and is not a model/tool input. Selected
product customization is owner-authorized for this separate exact-number route.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import datetime, timezone
from html.parser import HTMLParser

from salla_shipping import extract_shipping
from .service import _provider_status_native
from .whatsapp_stage_projection import ORDER_REF, STAGES

SCHEMA = "amasi_order_details_by_number_v1"
MAX_RESPONSE_BYTES = 128 * 1024
MAX_ITEMS = 30
MAX_OPTIONS = 12
_LINK = re.compile(r"(?:https?\s*:|www\.|\b[a-z][a-z0-9+.-]*://|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b)", re.I)
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d[\s().-]*){7,}(?!\d)")
_TRACKING = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{1,79}\Z", re.ASCII)
_PRIVATE_LABELS = ("mobile", "phone", "email", "address", "staff", "note", "customer id",
                   "جوال", "هاتف", "تلفون", "ايميل", "بريد", "عنوان", "ملاحظه", "ملاحظات",
                   "موظف", "مدينه", "عميل")


class DetailsUnavailable(ValueError):
    """A fixed failure code, never a provider payload or customer field."""


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1
        elif tag in ("p", "div", "li"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _text(value, limit, *, reject_contact=True):
    if type(value) is not str or not value.strip() or len(value) > 8192:
        return None, False
    if _LINK.search(value) or (reject_contact and (_EMAIL.search(value) or _PHONE.search(value))):
        return None, False
    parser = _PlainText()
    try:
        parser.feed(value)
        parser.close()
    except Exception:
        return None, False
    plain = "".join(parser.parts)
    plain = "".join(" " if char.isspace() else char for char in plain
                    if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf"))
    plain = " ".join(plain.split())
    if not plain or _LINK.search(plain) or (reject_contact and (_EMAIL.search(plain) or _PHONE.search(plain))):
        return None, False
    complete = plain == value
    if len(plain) > limit:
        plain, complete = plain[:limit - 1] + "…", False
    return plain, complete


def _label(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    value = "".join(c for c in value if not ("\u064b" <= c <= "\u065f") and c != "ـ")
    return value.translate(str.maketrans("أإآةى", "اااهي"))


def _option_value(value, depth=0):
    if depth > 4:
        return None
    if type(value) is str:
        return value
    if type(value) in (int, float) and not isinstance(value, bool):
        return str(value) if math.isfinite(value) else None
    if type(value) is bool:
        return "نعم" if value else "لا"
    if type(value) is dict:
        for key in ("value", "name", "label", "text", "option_value", "title"):
            candidate = value.get(key)
            if candidate not in (None, "", [], {}):
                return _option_value(candidate, depth + 1)
    if type(value) is list and 0 < len(value) <= MAX_OPTIONS:
        values = [_option_value(entry, depth + 1) for entry in value]
        if all(type(entry) is str and entry for entry in values):
            return " / ".join(values)
    return None


def _options(item):
    raw = []
    for field in ("options", "choices", "selected_options", "customer_options", "product_options", "attributes"):
        if field in item:
            raw = item[field]
            break
    if raw is None:
        return [], False
    if type(raw) is dict:
        # A single named option is distinct from a label-to-value mapping.
        if any(k in raw for k in ("name", "label", "title", "question", "key", "option")):
            raw = [raw]
        else:
            raw = [{"name": key, "value": value} for key, value in list(raw.items())[:MAX_OPTIONS + 1]]
    if type(raw) is not list:
        return [], False
    complete = len(raw) <= MAX_OPTIONS
    result = []
    for option in raw[:MAX_OPTIONS]:
        if type(option) is not dict:
            complete = False
            continue
        name = next((option[k] for k in ("name", "label", "title", "question", "key", "option")
                     if option.get(k) not in (None, "")), None)
        name, name_ok = _text(name, 120)
        if name is None or any(token in _label(name) for token in _PRIVATE_LABELS):
            complete = False
            continue
        value = next((option[k] for k in ("value", "values", "selected", "choice", "answer", "option_value", "text")
                      if option.get(k) not in (None, "", [], {})), None)
        value, value_ok = _text(_option_value(value), 160)
        if value is None:
            complete = False
            continue
        complete = complete and name_ok and value_ok
        result.append({"name": name, "value": value})
    return result, complete


def _quantity(value):
    if type(value) is str and re.fullmatch(r"[0-9]{1,3}", value, re.ASCII):
        value = int(value)
    if type(value) is float and math.isfinite(value) and value.is_integer():
        value = int(value)
    return value if type(value) is int and 1 <= value <= 999 else None


def _items(row):
    raw = row.get("items", row.get("products", row.get("line_items")))
    if type(raw) is not list or not raw:
        return [], False
    complete = len(raw) <= MAX_ITEMS
    result = []
    for item in raw[:MAX_ITEMS]:
        if type(item) is not dict:
            complete = False
            continue
        product = item.get("product") if type(item.get("product")) is dict else {}
        name, name_ok = _text(item.get("name") or item.get("product_name") or product.get("name"), 200)
        quantity = _quantity(item.get("quantity", item.get("qty")))
        if name is None or quantity is None:
            complete = False
            continue
        options, options_ok = _options(item)
        complete = complete and name_ok and options_ok
        result.append({"name": name, "quantity": quantity, "options": options})
    return result, complete


def _shipping(row):
    observation = extract_shipping(row) or {}
    company, _ = _text(observation.get("company_name"), 120)
    tracking = observation.get("tracking_number")
    if type(tracking) is not str or not _TRACKING.fullmatch(tracking):
        tracking = None
    shipments = row.get("shipments")
    if type(shipments) is list and len(shipments) > 1:
        observations = []
        for shipment in shipments:
            if type(shipment) is not dict:
                continue
            status = shipment.get("status")
            status = status.get("slug") or status.get("name") if type(status) is dict else status
            if str(status or "").casefold() in ("cancelled", "canceled", "void", "deleted"):
                continue
            if str(shipment.get("type") or "").casefold() in ("return", "return_shipment", "reverse"):
                continue
            # The schema cannot represent several active packages. Never
            # silently choose the first of conflicting carrier/waybill facts.
            detail = extract_shipping(dict(row, shipments=[shipment])) or {}
            observations.append(detail)
        if len(observations) > 1:
            if len({entry.get("company_name") for entry in observations}) != 1:
                company = None
            if len({entry.get("tracking_number") for entry in observations}) != 1:
                tracking = None
    return company, tracking


def order_details_fact(row, *, order_number, source_checked_at):
    """Whitelist only a fresh, exact provider record; never use cached contents."""
    if (type(row) is not dict or type(order_number) is not str
            or ORDER_REF.fullmatch(order_number) is None
            or type(source_checked_at) is not int or source_checked_at <= 0
            or type(row.get("reference_id")) not in (str, int)
            or str(row["reference_id"]) != order_number):
        raise DetailsUnavailable("details_unavailable")
    native = _provider_status_native(row)
    if native not in STAGES:
        raise DetailsUnavailable("details_unavailable")
    stage, description = STAGES[native]
    items, complete = _items(row)
    company, tracking = _shipping(row)
    try:
        checked = datetime.fromtimestamp(source_checked_at, timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        raise DetailsUnavailable("details_unavailable") from None
    result = {"schema": SCHEMA, "order_number": order_number,
              "stage": stage, "stage_description_ar": description,
              "source_checked_at_utc": checked, "items": items, "items_complete": complete,
              "shipping_company": company, "tracking_number": tracking,
              "order_changes_allowed": False}
    # Bound even ASCII-escaped transport serialization. Tail omission is
    # explicit, never presented as the complete contents of the order.
    while len(json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()) > MAX_RESPONSE_BYTES:
        result["items"].pop()
        result["items_complete"] = False
    return result
