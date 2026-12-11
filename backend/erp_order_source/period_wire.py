"""Pure authenticated period-inventory protocol; never a posting authority.

``complete`` proves bounded identity enumeration only. Native list headers do
not prove complete order items or payment eligibility. Every row retains that
distinction, including successful empty inventories. Keys belong to the ERP
service grant, never browser sessions, OAuth application keys or Salla tokens.
"""
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
from zoneinfo import ZoneInfo


REQUEST_SCHEMA = "mezan-erp-order-period-request-v1"
RESPONSE_SCHEMA = "mezan-erp-order-period-response-v1"
AUTH_SCHEMA = "mezan-erp-order-period-request-auth-v1"
PURPOSE = "erp_order_period_read"
SOURCE_PATH = "/api/internal/erp/order-period"
MAX_REQUEST_BYTES = 8192
MAX_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 5000
MAX_PAGES = 167
PAGE_SIZE = 30
MAX_PERIOD_DAYS = 31
MAX_AGE_SECONDS = 300
MAX_SKEW_SECONDS = 30
MAX_SCAN_SECONDS = 120
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
IDENTIFIER = re.compile(r"[1-9][0-9]{0,19}\Z")
TEXT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
MONEY = re.compile(r"-?(?:0|[1-9][0-9]{0,23})(?:\.[0-9]{1,12})?\Z")
SCOPE_FIELDS = frozenset(("tenant_id", "company", "mezan_owner_id", "salla_store_id"))
REQUEST_FIELDS = SCOPE_FIELDS | {"schema", "purpose", "period", "request_id", "requested_at"}
HEADER_NAMES = ("x-mezan-erp-key-id", "x-mezan-erp-timestamp",
                "x-mezan-erp-nonce", "x-mezan-erp-signature")
INCOMPLETE_REASONS = frozenset((
    "source_timeout", "source_unavailable", "source_binding_changed",
    "source_page_invalid", "source_pagination_inconsistent", "source_page_missing",
    "source_page_repeated", "source_duplicate_identity", "source_order_clock_invalid",
    "source_order_outside_period", "source_record_limit", "source_bytes_limit",
))
ROW_FIELDS = frozenset(("order_id", "reference_id", "created_at", "original_header",
                        "header_sha256", "source_revision", "financial_fields_valid",
                        "details_complete", "eligibility"))
HEADER_FIELDS = frozenset(("id", "reference_id", "currency", "total", "amounts", "exchange_rate",
                          "scope_exchange_rate", "payment_method", "payment_methods", "status", "draft",
                          "is_pending_payment", "date", "created_at", "payment_actions"))
INVENTORY_FIELDS = frozenset(("records", "pages", "reported_total", "observed_at",
                             "complete", "reason"))
RESPONSE_FIELDS = INVENTORY_FIELDS | {
    "schema", "purpose", "request", "key_id", "source", "observation",
    "timezone", "window_clock", "details_complete", "exported_at", "signature",
}


class PeriodProtocolError(ValueError):
    """A fixed diagnostic without upstream content, identities or credentials."""


def require(condition, code="erp_period_invalid"):
    if not condition:
        raise PeriodProtocolError(code)


def instant(value):
    try:
        require(type(value) is str and 10 < len(value) <= 40 and "T" in value)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(parsed.utcoffset() is not None)
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise PeriodProtocolError("erp_period_time_invalid") from None


def wall(value):
    require(isinstance(value, datetime) and value.utcoffset() is not None,
            "erp_period_clock_invalid")
    return value.astimezone(timezone.utc)


def _json_types(value):
    pending, visited = [(value, 0)], 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        require(depth <= 24 and visited <= 400000, "erp_period_structure_limit")
        if type(current) in (str, int, bool, type(None)):
            continue
        if type(current) is dict:
            require(all(type(k) is str for k in current), "erp_period_json_invalid")
            pending.extend((v, depth + 1) for v in current.values())
        elif type(current) is list:
            pending.extend((v, depth + 1) for v in current)
        else:
            raise PeriodProtocolError("erp_period_json_invalid")


def canonical(value, maximum=MAX_BYTES):
    _json_types(value)
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise PeriodProtocolError("erp_period_json_invalid") from None
    require(len(raw) <= maximum, "erp_period_bytes_limit")
    return raw


def _pairs(values):
    result = {}
    for key, value in values:
        require(key not in result, "erp_period_json_invalid")
        result[key] = value
    return result


def _constant(_value):
    raise PeriodProtocolError("erp_period_json_invalid")


def decode(raw, maximum=MAX_BYTES, *, native=False):
    require(type(raw) is bytes and 0 < len(raw) <= maximum, "erp_period_bytes_limit")
    try:
        # Preserve the lexical decimal value of native JSON numbers; never
        # round through a binary float. Our signed protocol forbids floats.
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                            parse_float=str if native else _constant, parse_constant=_constant)
        _json_types(result)
        return result
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise PeriodProtocolError("erp_period_json_invalid") from None


def period(value):
    require(type(value) is dict and set(value) == {"from", "to"}, "erp_period_range_invalid")
    try:
        require(all(type(v) is str and len(v) == 10 for v in value.values()))
        begin, end = date.fromisoformat(value["from"]), date.fromisoformat(value["to"])
        require(begin.isoformat() == value["from"] and end.isoformat() == value["to"]
                and 1 <= (end - begin).days + 1 <= MAX_PERIOD_DAYS)
    except (ValueError, TypeError):
        raise PeriodProtocolError("erp_period_range_invalid") from None
    return dict(value)


def _request(value):
    require(type(value) is dict and set(value) == REQUEST_FIELDS, "erp_period_request_invalid")
    require(value["schema"] == REQUEST_SCHEMA and value["purpose"] == PURPOSE)
    for name in SCOPE_FIELDS:
        item = value[name]
        require(type(item) is str and 0 < len(item) <= 256 and item == item.strip()
                and not any(ord(c) < 32 for c in item), "erp_period_scope_invalid")
    require(IDENTIFIER.fullmatch(value["salla_store_id"]) is not None)
    require(TEXT_ID.fullmatch(value["mezan_owner_id"]) is not None)
    require(type(value["request_id"]) is str and HEX64.fullmatch(value["request_id"]))
    period(value["period"])
    instant(value["requested_at"])
    return value


def make_period_request(*, tenant_id, company, mezan_owner_id, salla_store_id,
                        period, request_id, requested_at):
    return _request(dict(schema=REQUEST_SCHEMA, purpose=PURPOSE, tenant_id=tenant_id,
                         company=company, mezan_owner_id=mezan_owner_id,
                         salla_store_id=salla_store_id, period=period,
                         request_id=request_id, requested_at=requested_at))


def _key(key_id, secret):
    require(type(key_id) is str and TEXT_ID.fullmatch(key_id)
            and type(secret) is bytes and len(secret) == 32, "erp_period_configuration_invalid")


def _fresh(request, stamp, current):
    requested = instant(request["requested_at"])
    require(abs(requested.timestamp() - stamp) < 1
            and -MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= MAX_AGE_SECONDS,
            "erp_period_request_expired")


def _request_mac(raw, key_id, stamp, nonce, secret):
    message = "\n".join((AUTH_SCHEMA, "POST", SOURCE_PATH, key_id, str(stamp),
                          nonce, hashlib.sha256(raw).hexdigest())).encode("ascii")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def make_request_headers(raw, *, key_id, secret, now):
    _key(key_id, secret)
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    current = wall(now)
    stamp = int(current.timestamp())
    _fresh(request, stamp, current)
    return dict(zip(("X-Mezan-ERP-Key-Id", "X-Mezan-ERP-Timestamp", "X-Mezan-ERP-Nonce",
                     "X-Mezan-ERP-Signature"), (key_id, str(stamp), request["request_id"],
                     _request_mac(raw, key_id, stamp, request["request_id"], secret))))


def verify_request(raw, headers, *, key_id, secret, expected_scope, now):
    _key(key_id, secret)
    require(isinstance(headers, Mapping), "erp_period_unauthorized")
    selected = {}
    for name, value in headers.items():
        require(type(name) is str, "erp_period_unauthorized")
        name = name.lower()
        if name in HEADER_NAMES:
            require(name not in selected and type(value) is str, "erp_period_unauthorized")
            selected[name] = value
    require(set(selected) == set(HEADER_NAMES), "erp_period_unauthorized")
    kid, stamp, nonce, signature = (selected[k] for k in HEADER_NAMES)
    require(kid == key_id and re.fullmatch(r"[1-9][0-9]{0,11}", stamp)
            and HEX64.fullmatch(nonce) and HEX64.fullmatch(signature), "erp_period_unauthorized")
    require(type(raw) is bytes and 0 < len(raw) <= MAX_REQUEST_BYTES, "erp_period_unauthorized")
    require(hmac.compare_digest(signature, _request_mac(raw, key_id, int(stamp), nonce, secret)),
            "erp_period_unauthorized")
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    require(request["request_id"] == nonce, "erp_period_unauthorized")
    _fresh(request, int(stamp), wall(now))
    require(type(expected_scope) is dict and set(expected_scope) == SCOPE_FIELDS
            and all(request[k] == expected_scope[k] for k in SCOPE_FIELDS), "erp_period_scope_invalid")
    return request


def nonce_claim_id(key_id, request):
    _request(request)
    require(type(key_id) is str and TEXT_ID.fullmatch(key_id), "erp_period_configuration_invalid")
    return hashlib.sha256((AUTH_SCHEMA + "\n" + key_id + "\n" + request["request_id"]).encode("ascii")).hexdigest()


def header_digest(header):
    return hashlib.sha256(canonical(header, 65536)).hexdigest()


def page_digest(records):
    return hashlib.sha256(canonical({"ids": [r["order_id"] for r in records],
                                     "headers": [r["header_sha256"] for r in records]})).hexdigest()


def _inventory(value):
    require(type(value) is dict and set(value) == INVENTORY_FIELDS)
    require(type(value["records"]) is list and len(value["records"]) <= MAX_RECORDS)
    require(type(value["pages"]) is list and len(value["pages"]) <= MAX_PAGES)
    require(type(value["complete"]) is bool)
    require(type(value["reason"]) is str)
    require(value["reason"] == "complete" if value["complete"] else value["reason"] in INCOMPLETE_REASONS)
    reported = value["reported_total"]
    require(reported is None or (type(reported) is int and 0 <= reported <= 1000000000))
    instant(value["observed_at"])
    identifiers = set()
    for row in value["records"]:
        require(type(row) is dict and set(row) == ROW_FIELDS)
        require(type(row["order_id"]) is str and IDENTIFIER.fullmatch(row["order_id"]))
        require(row["order_id"] not in identifiers)
        identifiers.add(row["order_id"])
        require(row["reference_id"] is None or (type(row["reference_id"]) is str
                and IDENTIFIER.fullmatch(row["reference_id"])))
        instant(row["created_at"])
        require(type(row["original_header"]) is dict and row["details_complete"] is False
                and row["eligibility"] == "unknown" and type(row["financial_fields_valid"]) is bool)
        require(set(row["original_header"]) <= HEADER_FIELDS
                and row["original_header"].get("id") == row["order_id"]
                and row["original_header"].get("reference_id") == row["reference_id"])
        digest = header_digest(row["original_header"])
        require(row["header_sha256"] == digest
                and row["source_revision"] == "salla-period-header-sha256:" + digest)
    offset = 0
    for index, page in enumerate(value["pages"], 1):
        require(type(page) is dict and set(page) == {"page", "count", "total", "total_pages", "per_page", "sha256"})
        require(page["page"] == index and type(page["page"]) is int)
        require(all(type(page[k]) is int and page[k] >= 0 for k in ("count", "total", "total_pages", "per_page")))
        require(0 <= page["count"] <= PAGE_SIZE and 1 <= page["per_page"] <= PAGE_SIZE)
        require(page["total"] == reported)
        if page["total"] == 0:
            require(index == 1 and page["count"] == 0 and page["total_pages"] in (0, 1))
        else:
            require(page["total_pages"] == (page["total"] + page["per_page"] - 1) // page["per_page"]
                    and index <= page["total_pages"]
                    and page["count"] == min(page["per_page"], page["total"] - (index - 1) * page["per_page"]))
        if index > 1:
            previous = value["pages"][0]
            require(page["per_page"] == previous["per_page"] and page["total_pages"] == previous["total_pages"])
        require(type(page["sha256"]) is str and HEX64.fullmatch(page["sha256"]))
        page_rows = value["records"][offset:offset + page["count"]]
        require(len(page_rows) == page["count"] and page["sha256"] == page_digest(page_rows))
        offset += page["count"]
    require(offset == len(value["records"]))
    if value["complete"]:
        require(reported == len(value["records"]) and bool(value["pages"]))
        require(sum(p["count"] for p in value["pages"]) == reported)
        last = value["pages"][-1]
        require(last["total_pages"] == len(value["pages"]) or (reported == 0 and last["total_pages"] == 0))
        require(all(p["total"] == reported and p["total_pages"] == last["total_pages"]
                    and p["per_page"] == last["per_page"] for p in value["pages"]))
    return value


def _response_signature(unsigned, secret):
    return hmac.new(secret, (RESPONSE_SCHEMA + "\n").encode("ascii") + canonical(unsigned),
                    hashlib.sha256).hexdigest()


def seal_period_response(request, inventory, *, key_id, secret, exported_at):
    _key(key_id, secret)
    _request(request)
    _inventory(inventory)
    instant(exported_at)
    value = dict(inventory, schema=RESPONSE_SCHEMA, purpose=PURPOSE, request=request,
                 key_id=key_id, source="salla", observation="direct_order_period_headers",
                 timezone="Asia/Riyadh", window_clock="provider_order_created_at",
                 details_complete=False, exported_at=exported_at)
    value["signature"] = _response_signature(value, secret)
    return canonical(value)


def verify_period_response(raw, *, expected_request, key_id, secret, now):
    _key(key_id, secret)
    _request(expected_request)
    value = decode(raw)
    require(type(value) is dict and set(value) == RESPONSE_FIELDS)
    require(value["schema"] == RESPONSE_SCHEMA and value["purpose"] == PURPOSE
            and value["key_id"] == key_id and value["source"] == "salla"
            and value["observation"] == "direct_order_period_headers"
            and value["timezone"] == "Asia/Riyadh" and value["window_clock"] == "provider_order_created_at"
            and value["details_complete"] is False)
    signature = value["signature"]
    require(type(signature) is str and HEX64.fullmatch(signature))
    unsigned = {k: v for k, v in value.items() if k != "signature"}
    require(hmac.compare_digest(signature, _response_signature(unsigned, secret)), "erp_period_signature_invalid")
    require(_request(value["request"]) == expected_request, "erp_period_scope_invalid")
    _inventory({k: value[k] for k in INVENTORY_FIELDS})
    selected_period = expected_request["period"]
    for row in value["records"]:
        day = instant(row["created_at"]).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat()
        require(selected_period["from"] <= day <= selected_period["to"], "erp_period_range_invalid")
    current = instant(now) if type(now) is str else wall(now)
    requested, observed, exported = (instant(v) for v in (
        expected_request["requested_at"], value["observed_at"], value["exported_at"]))
    require(-MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= MAX_AGE_SECONDS
            and -MAX_SKEW_SECONDS <= (current - observed).total_seconds() <= MAX_AGE_SECONDS
            and observed >= requested - timedelta(seconds=MAX_SKEW_SECONDS)
            and exported >= observed and (current - exported).total_seconds() >= -MAX_SKEW_SECONDS,
            "erp_period_observation_expired")
    return value
