"""Purpose-specific request authentication for the original-order source.

This pure module handles no credentials outside its explicit trusted arguments,
no HTTP, nonce storage, persistence or financial authority. The HTTP producer
must separately check method/path/query/header cardinality and atomically claim
the authenticated nonce before reading the source. Its HMAC key is dedicated to
this ERP connection; neither Salla nor WhatsApp/session credentials may be used.
"""
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import hmac
import re

if __package__:
    from . import order_source_wire as wire
else:
    import order_source_wire as wire


AUTH_SCHEMA = "mezan-erp-original-order-request-auth-v1"
SOURCE_PATH = "/api/internal/erp/original-order"
MAX_REQUEST_BYTES = 8192
SCOPE_FIELDS = frozenset(("tenant_id", "company", "mezan_owner_id", "salla_store_id"))
HEADER_NAMES = ("x-mezan-erp-key-id", "x-mezan-erp-timestamp",
                "x-mezan-erp-nonce", "x-mezan-erp-signature")


class AuthError(ValueError):
    """Fixed, credential- and payload-free authentication diagnostic."""


def _require(ok, code="erp_source_auth_invalid"):
    if not ok:
        raise AuthError(code)


def _now(value):
    _require(isinstance(value, datetime) and value.utcoffset() is not None,
             "erp_source_auth_clock_invalid")
    return value.astimezone(timezone.utc)


def _key(key_id, secret):
    try:
        wire._key(secret, key_id)
    except wire.SourceTransportError:
        raise AuthError("erp_source_auth_configuration_invalid") from None


def _request(body):
    _require(type(body) is bytes and 0 < len(body) <= MAX_REQUEST_BYTES,
             "erp_source_request_invalid")
    try:
        return wire._request(wire._decode(body))
    except (wire.SourceTransportError, ValueError, TypeError, OverflowError):
        raise AuthError("erp_source_request_invalid") from None


def _fresh(request, timestamp, now):
    try:
        requested = wire._instant(request["requested_at"])
    except wire.SourceTransportError:
        raise AuthError("erp_source_request_invalid") from None
    _require(abs(requested.timestamp() - timestamp) < 1,
             "erp_source_request_expired")
    for age in ((now - requested).total_seconds(), now.timestamp() - timestamp):
        _require(-wire.MAX_CLOCK_SKEW_SECONDS <= age <= wire.MAX_REQUEST_AGE_SECONDS,
                 "erp_source_request_expired")


def _mac(body, key_id, timestamp, nonce, secret):
    message = "\n".join((AUTH_SCHEMA, "POST", SOURCE_PATH, key_id,
                          str(timestamp), nonce, hashlib.sha256(body).hexdigest()))
    return hmac.new(secret, message.encode("ascii"), hashlib.sha256).hexdigest()


def make_request_headers(body, *, key_id, secret, now):
    """Sign the exact retained request bytes; never select a remote endpoint."""
    _key(key_id, secret)
    current = _now(now)
    request = _request(body)
    timestamp = int(current.timestamp())
    _fresh(request, timestamp, current)
    return {
        "X-Mezan-ERP-Key-Id": key_id,
        "X-Mezan-ERP-Timestamp": str(timestamp),
        "X-Mezan-ERP-Nonce": request["request_id"],
        "X-Mezan-ERP-Signature": _mac(body, key_id, timestamp, request["request_id"], secret),
    }


def verify_request(body, headers, *, key_id, secret, expected_scope, now):
    """Return one authenticated request; nonce claiming belongs to the producer."""
    _key(key_id, secret)
    current = _now(now)
    _require(type(body) is bytes and 0 < len(body) <= MAX_REQUEST_BYTES,
             "erp_source_request_invalid")
    _require(isinstance(headers, Mapping))
    normalized = {}
    for name, value in headers.items():
        _require(type(name) is str)
        lower = name.lower()
        if lower in HEADER_NAMES:
            _require(lower not in normalized and type(value) is str)
            normalized[lower] = value
    _require(set(normalized) == set(HEADER_NAMES))
    supplied_key, stamp, nonce, signature = (normalized[name] for name in HEADER_NAMES)
    _require(supplied_key == key_id and re.fullmatch(r"[1-9][0-9]{0,11}", stamp)
             and wire.HEX64.fullmatch(nonce) and wire.HEX64.fullmatch(signature))
    timestamp = int(stamp)
    _require(hmac.compare_digest(signature, _mac(body, key_id, timestamp, nonce, secret)))
    request = _request(body)
    _require(request["request_id"] == nonce)
    _fresh(request, timestamp, current)
    _require(type(expected_scope) is dict and set(expected_scope) == SCOPE_FIELDS
             and all(type(value) is str and value and value == value.strip()
                     for value in expected_scope.values()), "erp_source_auth_configuration_invalid")
    _require(all(request[field] == expected_scope[field] for field in SCOPE_FIELDS),
             "erp_source_scope_invalid")
    return request


def nonce_claim_id(key_id, request):
    """Opaque Mongo identity; no owner, raw request or signing key is persisted."""
    _require(type(key_id) is str and wire.TOKEN.fullmatch(key_id),
             "erp_source_auth_configuration_invalid")
    try:
        request = wire._request(request)
    except wire.SourceTransportError:
        raise AuthError("erp_source_request_invalid") from None
    return hashlib.sha256((AUTH_SCHEMA + "\n" + key_id + "\n" + request["request_id"]).encode("ascii")).hexdigest()
