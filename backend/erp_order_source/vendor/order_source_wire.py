"""Pure, request-bound wire contract shared by the ERP receiver and Mezan producer.

This is a candidate wire contract, not a deployed Mezan endpoint or a network
client. A producer must authenticate a purpose-specific ERP request and obtain
one complete Salla order using that configured owner's *and store's* credential.
Only that exact observation may be signed. No display DTO or aggregate balance
can substitute for it. The signing secret is provisioned separately for this
purpose; WhatsApp, user-session and Salla access tokens must never be reused.

The consumer supplies its locally retained request and pinned signing key. The
response cannot select a URL, tenant, company, mapping, posting policy or key.
Signatures bind the original payload, scope, request nonce, source revision and
observation time together. Freshness is about the source observation, never an
extra requirement for the order's payment/capture/fulfilment time.

Everything here is in-memory and side-effect free. Verification/preflight does
not consume a durable nonce, advance a cursor, prepare masters, post invoices or
confirm production readiness. The future durable intake must retain the request
and accepted revision/digest, reject conflicting/replayed revisions, and use the
existing source manifest/outbox for financial idempotency. Callers must not log
returned original orders or preflight master requirements, which contain PII.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re


REQUEST_SCHEMA = "mezan-erp-original-order-request-v1"
RESPONSE_SCHEMA = "mezan-erp-original-order-response-v1"
PURPOSE = "erp_original_order_read"
SOURCE = "salla"
OBSERVATION = "direct_order_read"
MAX_BYTES = 2_000_000
MAX_DEPTH = 32
MAX_OBSERVATION_AGE_SECONDS = 300
MAX_REQUEST_AGE_SECONDS = 300
MAX_CLOCK_SKEW_SECONDS = 30
REQUEST_FIELDS = frozenset(("schema", "purpose", "tenant_id", "company", "mezan_owner_id",
    "salla_store_id", "order_id", "request_id", "requested_at"))
RESPONSE_FIELDS = frozenset(("schema", "purpose", "key_id", "request", "source",
    "observation", "source_revision", "observed_at", "exported_at", "order_sha256",
    "original_order", "signature"))
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


class SourceTransportError(ValueError):
    """Fixed diagnostic code only; do not disclose untrusted payload values."""


def _require(condition, code):
    if not condition:
        raise SourceTransportError(code)


def _text(value, code, maximum=256):
    _require(type(value) is str and 0 < len(value) <= maximum and value == value.strip()
        and not any(ord(c) < 32 or ord(c) == 127 for c in value), code)
    return value


def _identifier(value):
    if type(value) is int:
        _require(value > 0, "source_order_identity_invalid")
        value = str(value)
    return _text(value, "source_order_identity_invalid")


def _instant(value):
    _require(type(value) is str and 0 < len(value) <= 64, "source_timestamp_invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        _require(result.utcoffset() is not None, "source_timestamp_invalid")
        return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise SourceTransportError("source_timestamp_invalid") from None


def _json_bytes(value):
    # Signature/digest canonicalization is part of this versioned contract.
    try:
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("ascii")
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise SourceTransportError("source_json_invalid") from None
    _require(len(raw) <= MAX_BYTES, "source_response_too_large")
    return raw


def _no_duplicate_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "source_json_duplicate_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise SourceTransportError("source_json_invalid")


def _decode(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "source_response_size_invalid")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_pairs,
                           parse_constant=_reject_constant)
    except SourceTransportError:
        raise
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise SourceTransportError("source_json_invalid") from None
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        _require(depth <= MAX_DEPTH, "source_json_depth_exceeded")
        if type(item) is dict:
            pending.extend((child, depth + 1) for child in item.values())
        elif type(item) is list:
            pending.extend((child, depth + 1) for child in item)
    return value


def _request(value):
    _require(type(value) is dict and set(value) == REQUEST_FIELDS, "source_request_shape_invalid")
    _require(value["schema"] == REQUEST_SCHEMA and value["purpose"] == PURPOSE,
             "source_request_purpose_invalid")
    for field in ("tenant_id", "company", "mezan_owner_id", "salla_store_id", "order_id"):
        _text(value[field], "source_request_identity_invalid")
    _require(type(value["request_id"]) is str and HEX64.fullmatch(value["request_id"]),
             "source_request_nonce_invalid")
    _instant(value["requested_at"])
    return deepcopy(value)


def make_source_request(*, tenant_id, company, mezan_owner_id, salla_store_id,
                        order_id, request_id, requested_at):
    """Build an expectation from trusted server config and a fresh 32-byte nonce.

    Generate ``request_id`` with a CSPRNG outside this pure module, keep this
    exact object locally, and authenticate its delivery in the future endpoint.
    A remote response must never provide the consumer's expected request.
    """
    return _request(dict(schema=REQUEST_SCHEMA, purpose=PURPOSE, tenant_id=tenant_id,
        company=company, mezan_owner_id=mezan_owner_id, salla_store_id=salla_store_id,
        order_id=order_id, request_id=request_id, requested_at=requested_at))


def _key(secret, key_id):
    _require(type(secret) is bytes and 32 <= len(secret) <= 128, "source_signing_key_invalid")
    _require(type(key_id) is str and TOKEN.fullmatch(key_id), "source_signing_key_id_invalid")


def _signature(unsigned, secret):
    return hmac.new(secret, RESPONSE_SCHEMA.encode("ascii") + b"\n" + _json_bytes(unsigned),
                    hashlib.sha256).hexdigest()


def _identity(raw, request):
    _require(type(raw) is dict and _identifier(raw.get("id")) == request["order_id"],
             "source_order_scope_mismatch")
    # Original order shapes may omit store identity. Authority is the signed,
    # credential-bound scope. An explicit native store/merchant ID may never
    # contradict it, or be silently discarded by the financial consumer.
    for field in ("merchant", "store"):
        if field in raw:
            value = raw[field]
            if type(value) is dict and "id" in value:
                _require(_identifier(value["id"]) == request["salla_store_id"],
                         "source_store_scope_mismatch")
            elif type(value) in (str, int):
                _require(_identifier(value) == request["salla_store_id"],
                         "source_store_scope_mismatch")
    for field in ("merchant_id", "store_id"):
        if field in raw:
            _require(_identifier(raw[field]) == request["salla_store_id"],
                     "source_store_scope_mismatch")


def seal_source_response(request, original_order, *, source_revision, observed_at,
                         exported_at, key_id, secret):
    """Pure producer helper; the eventual authenticated endpoint owns its trust.

    ``source_revision`` is an opaque version of the complete original snapshot,
    not a guessed order timestamp and not a consumer-controlled monotonic counter.
    Do not use this helper to bless a display projection or stale stored order.
    """
    request = _request(request)
    _key(secret, key_id)
    _text(source_revision, "source_revision_invalid")
    _instant(observed_at)
    _instant(exported_at)
    # Round-trip through the same parser to reject invalid nested data and to
    # decouple the signed object from a caller's later in-memory mutations.
    original_order = _decode(_json_bytes(original_order))
    _identity(original_order, request)
    value = dict(schema=RESPONSE_SCHEMA, purpose=PURPOSE, key_id=key_id,
        request=request, source=SOURCE, observation=OBSERVATION,
        source_revision=source_revision, observed_at=observed_at, exported_at=exported_at,
        order_sha256=hashlib.sha256(_json_bytes(original_order)).hexdigest(),
        original_order=original_order)
    value["signature"] = _signature(value, secret)
    return _json_bytes(value)


def verify_source_response(response_bytes, *, expected_request, key_id, secret, now):
    """Verify the pinned source and return one detached original observation.

    The returned raw order is not a posting authorization. Unknown payment
    amounts stay absent; the existing paid predicate makes that decision later.
    """
    expected = _request(expected_request)
    _key(secret, key_id)
    current = _instant(now)
    value = _decode(response_bytes)
    _require(type(value) is dict and set(value) == RESPONSE_FIELDS,
             "source_response_shape_invalid")
    _require(value["schema"] == RESPONSE_SCHEMA and value["purpose"] == PURPOSE
        and value["source"] == SOURCE and value["observation"] == OBSERVATION,
        "source_response_purpose_invalid")
    _require(value["key_id"] == key_id, "source_signing_key_mismatch")
    _require(type(value["signature"]) is str and HEX64.fullmatch(value["signature"]),
             "source_signature_invalid")
    unsigned = {k: v for k, v in value.items() if k != "signature"}
    _require(hmac.compare_digest(value["signature"], _signature(unsigned, secret)),
             "source_signature_invalid")
    _require(_request(value["request"]) == expected, "source_request_scope_mismatch")
    _text(value["source_revision"], "source_revision_invalid")
    _require(type(value["order_sha256"]) is str and HEX64.fullmatch(value["order_sha256"]),
             "source_payload_digest_invalid")
    _require(hmac.compare_digest(value["order_sha256"],
        hashlib.sha256(_json_bytes(value["original_order"])).hexdigest()),
        "source_payload_digest_invalid")
    _identity(value["original_order"], expected)
    requested = _instant(expected["requested_at"])
    observed, exported = _instant(value["observed_at"]), _instant(value["exported_at"])
    request_age, observation_age = (current - requested).total_seconds(), (current - observed).total_seconds()
    _require(-MAX_CLOCK_SKEW_SECONDS <= request_age <= MAX_REQUEST_AGE_SECONDS,
             "source_request_expired")
    _require(-MAX_CLOCK_SKEW_SECONDS <= observation_age <= MAX_OBSERVATION_AGE_SECONDS,
             "source_observation_expired")
    _require((observed - requested).total_seconds() >= -MAX_CLOCK_SKEW_SECONDS
        and (exported - observed).total_seconds() >= 0
        and (current - exported).total_seconds() >= -MAX_CLOCK_SKEW_SECONDS,
        "source_observation_sequence_invalid")
    return dict(original_order=deepcopy(value["original_order"]),
        provenance=dict(schema=RESPONSE_SCHEMA, purpose=PURPOSE, source=SOURCE,
            observation=OBSERVATION, key_id=key_id, request_id=expected["request_id"],
            tenant_id=expected["tenant_id"], company=expected["company"],
            mezan_owner_id=expected["mezan_owner_id"], salla_store_id=expected["salla_store_id"],
            order_id=expected["order_id"], source_revision=value["source_revision"],
            order_sha256=value["order_sha256"], observed_at=value["observed_at"],
            exported_at=value["exported_at"]))

