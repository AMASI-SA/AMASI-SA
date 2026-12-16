"""Pure v1 financial-event wire. No URL selection, I/O or posting authority.

This contract exports existing original approvals, never aggregate balances.
The first producer supports manual bank receipt collections only. Independent
future event kinds are named, but are explicitly unsupported by this version's
producer. A page is not a complete financial history: window callers replay
their business-cutoff window and deduplicate original event IDs/revisions.
"""
import base64
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import re


REQUEST_SCHEMA = "mezan-erp-financial-events-request-v1"
RESPONSE_SCHEMA = "mezan-erp-financial-events-response-v1"
AUTH_SCHEMA = "mezan-erp-financial-events-request-auth-v1"
CURSOR_SCHEMA = "mezan-erp-financial-events-cursor-v1"
PURPOSE = "erp_financial_events_read"
SOURCE_PATH = "/api/internal/erp/financial-events"
MAX_REQUEST_BYTES = 16384
MAX_BYTES = 256 * 1024
MAX_RECORDS = 50
MAX_AGE_SECONDS = 300
MAX_SKEW_SECONDS = 30
CURSOR_SECONDS = 3600
MAX_WINDOW_DAYS = 31
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
TEXT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z", re.ASCII)
CURSOR = re.compile(r"[A-Za-z0-9_-]{1,6000}\Z", re.ASCII)
MONEY = re.compile(r"(?:0|[1-9][0-9]{0,14})\.[0-9]{2}\Z", re.ASCII)
SCOPE_FIELDS = frozenset({"tenant_id", "company", "mezan_owner_id", "salla_store_id"})
REQUEST_FIELDS = SCOPE_FIELDS | {"schema", "purpose", "kind", "selection", "request_id", "requested_at"}
HEADER_NAMES = ("x-mezan-erp-key-id", "x-mezan-erp-timestamp", "x-mezan-erp-nonce", "x-mezan-erp-signature")
EVENT_KINDS = frozenset({"sale", "capture", "collection", "remittance", "credit", "refund",
                         "provider_settlement", "supplier_invoice", "expense"})
DIAGNOSTICS = frozenset({"scope_invalid", "decision_invalid", "decision_identity_invalid",
    "approval_evidence_missing", "amount_invalid", "currency_unsupported", "payment_method_unsupported",
    "destination_missing", "party_missing", "order_identity_missing", "event_not_found",
    "record_too_large", "kind_unsupported", "index_not_ready", "event_outside_window", "transfer_identity_unproven"})
EVENT_FIELDS = frozenset({"event_id", "kind", "source_namespace", "source_record_id", "revision",
    "amount", "currency", "accounting_currency", "exchange_rate_to_sar", "amount_sar", "approved_at",
    "executed_at", "time_basis", "order", "party", "destination", "original_reference", "basis"})
RESPONSE_FIELDS = frozenset({"schema", "purpose", "request", "key_id", "source", "authority",
    "results", "coverage", "observed_at", "exported_at", "signature"})


class FinancialProtocolError(ValueError):
    """Fixed diagnostics only; never source payloads, credentials or exceptions."""


def require(ok, code="erp_financial_invalid"):
    if not ok:
        raise FinancialProtocolError(code)


def text(value, maximum=256):
    require(type(value) is str and 0 < len(value) <= maximum and value == value.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))
    return value


def instant(value):
    require(type(value) is str and 10 < len(value) <= 40 and "T" in value)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(parsed.utcoffset() is not None)
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise FinancialProtocolError("erp_financial_time_invalid") from None


def wall(value):
    require(isinstance(value, datetime) and value.utcoffset() is not None)
    return value.astimezone(timezone.utc)


def utc_text(value):
    return wall(value).isoformat(timespec="microseconds")


def _json_types(value):
    pending, visited = [(value, 0)], 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        require(depth <= 12 and visited <= 30000)
        if type(current) in (str, int, bool, type(None)):
            continue
        if type(current) is dict:
            require(all(type(key) is str for key in current))
            pending.extend((v, depth + 1) for v in current.values())
        elif type(current) is list:
            pending.extend((v, depth + 1) for v in current)
        else:
            raise FinancialProtocolError("erp_financial_json_invalid")


def canonical(value, maximum=MAX_BYTES):
    _json_types(value)
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise FinancialProtocolError("erp_financial_json_invalid") from None
    require(len(raw) <= maximum, "erp_financial_bytes_limit")
    return raw


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "erp_financial_json_invalid")
        result[key] = value
    return result


def _constant(_value):
    raise FinancialProtocolError("erp_financial_json_invalid")


def decode(raw, maximum=MAX_BYTES):
    require(type(raw) is bytes and 0 < len(raw) <= maximum, "erp_financial_bytes_limit")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_float=_constant, parse_constant=_constant)
        _json_types(value)
        return value
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise FinancialProtocolError("erp_financial_json_invalid") from None


def _scope(value):
    require(type(value) is dict and set(value) == SCOPE_FIELDS)
    for item in value.values():
        text(item)
    require(TEXT_ID.fullmatch(value["mezan_owner_id"]) is not None)
    require(re.fullmatch(r"[1-9][0-9]{0,19}", value["salla_store_id"]) is not None)


def _window(value):
    require(type(value) is dict and set(value) == {"from", "to"})
    begin, end = instant(value["from"]), instant(value["to"])
    # The original approval writer uses UTC ISO timestamps. Canonical fixed
    # microseconds make indexed string ordering unambiguous and reproducible.
    require(utc_text(begin) == value["from"] and utc_text(end) == value["to"]
            and timedelta(0) <= end - begin <= timedelta(days=MAX_WINDOW_DAYS))


def _request(value):
    require(type(value) is dict and set(value) == REQUEST_FIELDS)
    require(value["schema"] == REQUEST_SCHEMA and value["purpose"] == PURPOSE)
    _scope({key: value[key] for key in SCOPE_FIELDS})
    require(value["kind"] in EVENT_KINDS)
    require(type(value["request_id"]) is str and HEX64.fullmatch(value["request_id"]))
    instant(value["requested_at"])
    selection = value["selection"]
    require(type(selection) is dict)
    if selection.get("mode") == "by_id":
        require(set(selection) == {"mode", "event_ids"})
        ids = selection["event_ids"]
        require(type(ids) is list and 1 <= len(ids) <= MAX_RECORDS
                and all(type(item) is str and HEX64.fullmatch(item) for item in ids)
                and len(set(ids)) == len(ids))
    else:
        require(set(selection) == {"mode", "window", "limit", "cursor"}
                and selection.get("mode") == "window_replay")
        _window(selection["window"])
        require(type(selection["limit"]) is int and 1 <= selection["limit"] <= MAX_RECORDS)
        token = selection["cursor"]
        require(token is None or (type(token) is str and CURSOR.fullmatch(token)))
    return value


def make_request(*, tenant_id, company, mezan_owner_id, salla_store_id, kind, selection,
                 request_id, requested_at):
    return _request(dict(schema=REQUEST_SCHEMA, purpose=PURPOSE, tenant_id=tenant_id, company=company,
        mezan_owner_id=mezan_owner_id, salla_store_id=salla_store_id, kind=kind,
        selection=selection, request_id=request_id, requested_at=requested_at))


def _key(key_id, secret):
    require(type(key_id) is str and TEXT_ID.fullmatch(key_id) and type(secret) is bytes and len(secret) == 32,
            "erp_financial_configuration_invalid")


def _fresh(request, stamp, current):
    requested = instant(request["requested_at"])
    require(abs(requested.timestamp() - stamp) < 1
            and -MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= MAX_AGE_SECONDS,
            "erp_financial_request_expired")


def _mac(raw, key_id, stamp, nonce, secret):
    message = "\n".join((AUTH_SCHEMA, "POST", SOURCE_PATH, key_id, str(stamp), nonce,
                          hashlib.sha256(raw).hexdigest())).encode("ascii")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def make_request_headers(raw, *, key_id, secret, now):
    _key(key_id, secret)
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    current = wall(now)
    stamp = int(current.timestamp())
    _fresh(request, stamp, current)
    return dict(zip(("X-Mezan-ERP-Key-Id", "X-Mezan-ERP-Timestamp", "X-Mezan-ERP-Nonce",
                     "X-Mezan-ERP-Signature"), (key_id, str(stamp), request["request_id"],
                       _mac(raw, key_id, stamp, request["request_id"], secret))))


def verify_request(raw, headers, *, key_id, secret, expected_scope, now):
    _key(key_id, secret)
    require(isinstance(headers, Mapping))
    selected = {}
    for name, value in headers.items():
        require(type(name) is str)
        lower = name.lower()
        if lower in HEADER_NAMES:
            require(lower not in selected and type(value) is str)
            selected[lower] = value
    require(set(selected) == set(HEADER_NAMES))
    kid, stamp, nonce, signature = (selected[name] for name in HEADER_NAMES)
    require(kid == key_id and re.fullmatch(r"[1-9][0-9]{0,11}", stamp)
            and HEX64.fullmatch(nonce) and HEX64.fullmatch(signature))
    require(type(raw) is bytes and 0 < len(raw) <= MAX_REQUEST_BYTES)
    require(hmac.compare_digest(signature, _mac(raw, key_id, int(stamp), nonce, secret)))
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    require(request["request_id"] == nonce)
    _fresh(request, int(stamp), wall(now))
    _scope(expected_scope)
    require(all(request[key] == expected_scope[key] for key in SCOPE_FIELDS), "erp_financial_scope_invalid")
    return request


def nonce_claim_id(key_id, request):
    _request(request)
    require(type(key_id) is str and TEXT_ID.fullmatch(key_id))
    return hashlib.sha256((AUTH_SCHEMA + "\n" + key_id + "\n" + request["request_id"]).encode("ascii")).hexdigest()


def _cursor_binding(request):
    _request(request)
    selection = request["selection"]
    require(selection["mode"] == "window_replay")
    return {**{key: request[key] for key in SCOPE_FIELDS}, "kind": request["kind"],
            "window": selection["window"], "limit": selection["limit"]}


def _after(value, window):
    require(type(value) is dict and set(value) == {"at", "id"})
    # This is a signed physical index position, not monetary evidence. An
    # invalid source timestamp still needs a cursor so one damaged event cannot
    # stop later valid rows. Ready events retain strict aware-time validation.
    at = text(value["at"], 40)
    lower = min(window["from"], instant(window["from"]).isoformat())
    upper = max(window["to"], instant(window["to"]).isoformat())
    require(lower <= at <= upper)
    text(value["id"], 200)


def seal_cursor(request, after, *, key_id, secret, now):
    _key(key_id, secret)
    binding = _cursor_binding(request)
    _after(after, binding["window"])
    value = {"schema": CURSOR_SCHEMA, "key_id": key_id, "binding": binding,
             "after": after, "expires_at": utc_text(wall(now) + timedelta(seconds=CURSOR_SECONDS))}
    value["signature"] = hmac.new(secret, (CURSOR_SCHEMA + "\n").encode() + canonical(value), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(canonical(value)).rstrip(b"=").decode("ascii")


def verify_cursor(token, request, *, key_id, secret, now):
    _key(key_id, secret)
    require(type(token) is str and CURSOR.fullmatch(token))
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
    except (ValueError, TypeError):
        raise FinancialProtocolError("erp_financial_cursor_invalid") from None
    value = decode(raw, 8192)
    require(type(value) is dict and set(value) == {"schema", "key_id", "binding", "after", "expires_at", "signature"})
    signature = value["signature"]
    require(type(signature) is str and HEX64.fullmatch(signature))
    unsigned = {key: item for key, item in value.items() if key != "signature"}
    require(hmac.compare_digest(signature, hmac.new(secret, (CURSOR_SCHEMA + "\n").encode()
            + canonical(unsigned), hashlib.sha256).hexdigest()), "erp_financial_cursor_invalid")
    require(value["schema"] == CURSOR_SCHEMA and value["key_id"] == key_id
            and value["binding"] == _cursor_binding(request), "erp_financial_cursor_invalid")
    expiry, current = instant(value["expires_at"]), wall(now)
    require(timedelta(0) < expiry - current <= timedelta(seconds=CURSOR_SECONDS + MAX_SKEW_SECONDS),
            "erp_financial_cursor_expired")
    _after(value["after"], value["binding"]["window"])
    return value["after"]


def _event(value):
    require(type(value) is dict and set(value) == EVENT_FIELDS)
    identifier, revision = value["source_record_id"], value["revision"]
    require(type(identifier) is str and HEX64.fullmatch(identifier)
            and type(revision) is str and HEX64.fullmatch(revision))
    require(value["event_id"] == "mezan:manual-receipt:" + identifier
            and value["kind"] == "collection" and value["source_namespace"] == "operational_driver_review_events_v1")
    amount = value["amount"]
    require(type(amount) is str and MONEY.fullmatch(amount) and Decimal(amount) > 0)
    require(value["currency"] == value["accounting_currency"] == "SAR"
            and value["exchange_rate_to_sar"] == "1" and value["amount_sar"] == amount)
    instant(value["approved_at"])
    require(value["executed_at"] is None and value["time_basis"] == "approval")
    for key, fields in (("order", {"id", "number"}), ("party", {"type", "id"}),
                        ("destination", {"type", "id"})):
        node = value[key]
        require(type(node) is dict and set(node) == fields)
        require(all(type(item) is str and TEXT_ID.fullmatch(item) for item in node.values()))
    require(value["party"]["type"] == "store_driver" and value["destination"]["type"] == "bank")
    ref = value["original_reference"]
    require(type(ref) is dict and set(ref) == {"namespace", "id", "revision", "assignment_id"}
            and ref["namespace"] == "store_delivery_payment_reviews"
            and all(type(ref[key]) is str and TEXT_ID.fullmatch(ref[key]) for key in ("id", "assignment_id"))
            and type(ref["revision"]) is str and re.fullmatch(r"[1-9][0-9]{0,11}", ref["revision"]))
    basis = value["basis"]
    require(type(basis) is dict and set(basis) == {"policy", "kind", "approved_by"}
            and basis["policy"] == "employee_manual_receipt_approval_v1"
            and basis["kind"] == "employee_manual_attestation"
            and type(basis["approved_by"]) is str and TEXT_ID.fullmatch(basis["approved_by"]))


def _page(value, request):
    require(type(value) is dict and set(value) == {"results", "coverage"})
    rows, coverage = value["results"], value["coverage"]
    require(type(rows) is list and len(rows) <= MAX_RECORDS)
    require(type(coverage) is dict and set(coverage) == {"mode", "reason", "next_cursor", "replay_required", "discovery_complete"}
            and coverage["mode"] == request["selection"]["mode"]
            and coverage["replay_required"] is True and coverage["discovery_complete"] is False)
    reason, token = coverage["reason"], coverage["next_cursor"]
    require(reason in {"selected_ids", "page_end", "more", "kind_unsupported", "index_not_ready"})
    require((type(token) is str and CURSOR.fullmatch(token)) if reason == "more" else token is None)
    identifiers = []
    for row in rows:
        require(type(row) is dict)
        if row.get("status") == "ready":
            require(set(row) == {"status", "event"})
            _event(row["event"])
            require(row["event"]["kind"] == request["kind"])
            identifiers.append(row["event"]["source_record_id"])
            if request["selection"]["mode"] == "window_replay":
                at = instant(row["event"]["approved_at"])
                window = request["selection"]["window"]
                require(instant(window["from"]) <= at <= instant(window["to"]))
        else:
            require(set(row) == {"status", "source_record_id", "code"} and row["status"] == "diagnostic"
                    and row["code"] in DIAGNOSTICS)
            identifier = row["source_record_id"]
            require(identifier is None or (type(identifier) is str and HEX64.fullmatch(identifier)))
            identifiers.append(identifier)
    real_ids = [item for item in identifiers if item is not None]
    require(len(real_ids) == len(set(real_ids)))
    if coverage["mode"] == "by_id":
        require(reason in {"selected_ids", "kind_unsupported"} and token is None
                and identifiers == request["selection"]["event_ids"])
    else:
        require(reason != "selected_ids" and len(rows) <= request["selection"]["limit"])


def _response_mac(unsigned, secret):
    return hmac.new(secret, (RESPONSE_SCHEMA + "\n").encode() + canonical(unsigned), hashlib.sha256).hexdigest()


def seal_response(request, page, *, key_id, secret, observed_at, exported_at):
    _key(key_id, secret)
    _request(request)
    _page(page, request)
    require(instant(exported_at) >= instant(observed_at))
    value = dict(page, schema=RESPONSE_SCHEMA, purpose=PURPOSE, request=request, key_id=key_id,
                 source="mezan", authority="original_employee_manual_approval",
                 observed_at=observed_at, exported_at=exported_at)
    value["signature"] = _response_mac(value, secret)
    return canonical(value)


def verify_response(raw, *, expected_request, key_id, secret, now):
    _key(key_id, secret)
    _request(expected_request)
    value = decode(raw)
    require(type(value) is dict and set(value) == RESPONSE_FIELDS)
    signature = value["signature"]
    require(type(signature) is str and HEX64.fullmatch(signature))
    unsigned = {key: item for key, item in value.items() if key != "signature"}
    require(hmac.compare_digest(signature, _response_mac(unsigned, secret)), "erp_financial_signature_invalid")
    require(value["schema"] == RESPONSE_SCHEMA and value["purpose"] == PURPOSE and value["key_id"] == key_id
            and value["source"] == "mezan" and value["authority"] == "original_employee_manual_approval"
            and _request(value["request"]) == expected_request, "erp_financial_scope_invalid")
    _page({key: value[key] for key in ("results", "coverage")}, expected_request)
    current = instant(now) if type(now) is str else wall(now)
    requested, observed, exported = (instant(item) for item in
        (expected_request["requested_at"], value["observed_at"], value["exported_at"]))
    require(-MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= MAX_AGE_SECONDS
            and -MAX_SKEW_SECONDS <= (current - observed).total_seconds() <= MAX_AGE_SECONDS
            and observed >= requested - timedelta(seconds=MAX_SKEW_SECONDS) and exported >= observed
            and (current - exported).total_seconds() >= -MAX_SKEW_SECONDS, "erp_financial_observation_expired")
    return value
