"""Pure, purpose-separated transport for the bounded pilot13 originals reader.

The producer owns HTTP cardinality checks and the existing durable nonce/rate
admission. This module performs no I/O, credential lookup or posting decision.
Both native JSON blobs retain their original bytes; native evidence semantics
belong to the source service and the receiver's approved evidence reader.
"""
import base64
import binascii
from collections.abc import Mapping
from datetime import timedelta
import hashlib
import hmac
import json
import re

from . import financial_wire as common


REQUEST_SCHEMA = "mezan-erp-inventory-pilot13-request-v1"
RESPONSE_SCHEMA = "mezan-erp-inventory-pilot13-response-v1"
AUTH_SCHEMA = "mezan-erp-inventory-pilot13-request-auth-v1"
PURPOSE = "inventory-pilot13"
SOURCE_PATH = "/api/internal/erp/inventory-pilot13"
MAX_REQUEST_BYTES = 8192
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_BYTES = MAX_RESPONSE_BYTES
MAX_ORIGINAL_BYTES = MAX_RESPONSE_BYTES
MAX_MANIFEST_BYTES = MAX_RESPONSE_BYTES
MAX_PROTOCOL_DEPTH = 12
MAX_PROTOCOL_NODES = 2048
MAX_NATIVE_DEPTH = 48
MAX_NATIVE_NODES = 200000
MAX_AGE_SECONDS, MAX_SKEW_SECONDS = common.MAX_AGE_SECONDS, common.MAX_SKEW_SECONDS
SCOPE_FIELDS, HEADER_NAMES, HEX64 = common.SCOPE_FIELDS, common.HEADER_NAMES, common.HEX64
GIT_SHA = re.compile(r"[a-f0-9]{40}\Z", re.ASCII)
RELEASE_ID = re.compile(r"rg5-[a-f0-9]{64}\Z", re.ASCII)
REQUEST_FIELDS = SCOPE_FIELDS | {"schema", "purpose", "request_id", "requested_at", "cohort", "originals",
    "lineage_version", "expected_source_git_sha", "expected_reader_sha256"}
RESPONSE_FIELDS = frozenset({"schema", "purpose", "request", "key_id", "source", "observation",
    "source_identity", "profile", "original_envelope_raw", "manifest_raw", "observed_at", "exported_at", "signature"})
IDENTITY_FIELDS = frozenset({"source_git_sha", "deployment_git_sha", "deployment_identity_available",
    "release_id", "protocol_version", "verified_identity_available", "reader_sha256"})
PROFILE_FIELDS = frozenset({"name", "private_schema", "helper_schema", "lineage_version", "source_pin_count"})
BLOB_FIELDS = frozenset({"encoding", "data", "byte_count", "sha256"})
SUPPORTED_PROFILES = {
    "legacy-v2": {"name": "legacy-v2", "private_schema": "amasi-pilot13-private-originals-v2",
                  "helper_schema": "pilot13-v1", "lineage_version": 0, "source_pin_count": 21},
    "lifecycle-v3": {"name": "lifecycle-v3", "private_schema": "amasi-pilot13-private-originals-v3",
                     "helper_schema": "pilot13-v2", "lineage_version": 1, "source_pin_count": 22},
}


class InventoryProtocolError(ValueError):
    """Fixed diagnostics without credentials, native evidence or upstream text."""


def require(ok, code="erp_inventory_invalid"):
    if not ok:
        raise InventoryProtocolError(code)


def _json_types(value, *, native=False):
    maximum_depth = MAX_NATIVE_DEPTH if native else MAX_PROTOCOL_DEPTH
    maximum_nodes = MAX_NATIVE_NODES if native else MAX_PROTOCOL_NODES
    pending, visited = [(value, 0)], 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        require(depth <= maximum_depth and visited <= maximum_nodes, "erp_inventory_structure_limit")
        if type(current) in (str, int, bool, type(None)):
            continue
        if type(current) is dict:
            require(all(type(key) is str for key in current), "erp_inventory_json_invalid")
            pending.extend((item, depth + 1) for item in current.values())
        elif type(current) is list:
            pending.extend((item, depth + 1) for item in current)
        else:
            raise InventoryProtocolError("erp_inventory_json_invalid")


def canonical(value, maximum=MAX_RESPONSE_BYTES):
    _json_types(value)
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise InventoryProtocolError("erp_inventory_json_invalid") from None
    require(len(raw) <= maximum, "erp_inventory_bytes_limit")
    return raw


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "erp_inventory_json_invalid")
        result[key] = value
    return result


def _constant(_value):
    raise InventoryProtocolError("erp_inventory_json_invalid")


def _decode(raw, maximum, *, native=False):
    require(type(raw) is bytes and 0 < len(raw) <= maximum, "erp_inventory_bytes_limit")
    try:
        # Native decimal tokens are inspected lexically only. They never pass
        # through binary floats or replace the retained authenticated bytes.
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_float=str if native else _constant, parse_constant=_constant)
        _json_types(value, native=native)
        return value
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise InventoryProtocolError("erp_inventory_json_invalid") from None


def decode(raw, maximum=MAX_RESPONSE_BYTES):
    return _decode(raw, maximum)


def _native_json(raw, maximum):
    require(type(_decode(raw, maximum, native=True)) is dict, "erp_inventory_blob_invalid")


def _key(key_id, secret):
    try:
        common._key(key_id, secret)
    except common.FinancialProtocolError:
        raise InventoryProtocolError("erp_inventory_configuration_invalid") from None


def _scope(value):
    try:
        common._scope(value)
    except common.FinancialProtocolError:
        raise InventoryProtocolError("erp_inventory_scope_invalid") from None


def instant(value):
    require(type(value) is str and value.endswith(("Z", "+00:00")), "erp_inventory_time_invalid")
    try:
        return common.instant(value)
    except common.FinancialProtocolError:
        raise InventoryProtocolError("erp_inventory_time_invalid") from None


def wall(value):
    try:
        return common.wall(value)
    except common.FinancialProtocolError:
        raise InventoryProtocolError("erp_inventory_time_invalid") from None


def utc_text(value):
    return wall(value).isoformat(timespec="microseconds")


def _request(value):
    require(type(value) is dict and set(value) == REQUEST_FIELDS)
    require(value["schema"] == REQUEST_SCHEMA and value["purpose"] == PURPOSE)
    _scope({key: value[key] for key in SCOPE_FIELDS})
    require(value["cohort"] == "pilot13" and value["originals"] is True
            and type(value["lineage_version"]) is int and value["lineage_version"] == 1)
    require(type(value["request_id"]) is str and HEX64.fullmatch(value["request_id"]))
    require(type(value["expected_source_git_sha"]) is str and GIT_SHA.fullmatch(value["expected_source_git_sha"]))
    require(type(value["expected_reader_sha256"]) is str and HEX64.fullmatch(value["expected_reader_sha256"]))
    instant(value["requested_at"])
    return value


def validate_request(value):
    return _request(value)


def make_request(*, tenant_id, company, mezan_owner_id, salla_store_id, request_id, requested_at,
                 expected_source_git_sha, expected_reader_sha256):
    return _request(dict(schema=REQUEST_SCHEMA, purpose=PURPOSE, tenant_id=tenant_id, company=company,
        mezan_owner_id=mezan_owner_id, salla_store_id=salla_store_id, request_id=request_id,
        requested_at=requested_at, cohort="pilot13", originals=True, lineage_version=1,
        expected_source_git_sha=expected_source_git_sha, expected_reader_sha256=expected_reader_sha256))


def _fresh(request, stamp, current):
    requested = instant(request["requested_at"])
    require(abs(requested.timestamp() - stamp) < 1
            and -MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= MAX_AGE_SECONDS,
            "erp_inventory_request_expired")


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
    return dict(zip(("X-Mezan-ERP-Key-Id", "X-Mezan-ERP-Timestamp", "X-Mezan-ERP-Nonce", "X-Mezan-ERP-Signature"),
        (key_id, str(stamp), request["request_id"], _mac(raw, key_id, stamp, request["request_id"], secret))))


def verify_request(raw, headers, *, key_id, secret, expected_scope, now):
    _key(key_id, secret)
    require(type(raw) is bytes and 0 < len(raw) <= MAX_REQUEST_BYTES, "erp_inventory_bytes_limit")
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
    require(hmac.compare_digest(signature, _mac(raw, key_id, int(stamp), nonce, secret)), "erp_inventory_unauthorized")
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    require(request["request_id"] == nonce)
    _fresh(request, int(stamp), wall(now))
    _scope(expected_scope)
    require(all(request[key] == expected_scope[key] for key in SCOPE_FIELDS), "erp_inventory_scope_invalid")
    return request


def nonce_claim_id(key_id, request):
    _request(request)
    require(type(key_id) is str and common.TEXT_ID.fullmatch(key_id), "erp_inventory_configuration_invalid")
    return hashlib.sha256((AUTH_SCHEMA + "\n" + key_id + "\n" + request["request_id"]).encode("ascii")).hexdigest()


def _source_identity(value, request):
    require(type(value) is dict and set(value) == IDENTITY_FIELDS)
    require(value["verified_identity_available"] is True and type(value["protocol_version"]) is int
            and value["protocol_version"] == 5)
    require(value["source_git_sha"] == request["expected_source_git_sha"]
            and value["reader_sha256"] == request["expected_reader_sha256"])
    require(type(value["release_id"]) is str and RELEASE_ID.fullmatch(value["release_id"]))
    deployment = value["deployment_git_sha"]
    require((deployment is None and value["deployment_identity_available"] is False)
            or (type(deployment) is str and GIT_SHA.fullmatch(deployment)
                and value["deployment_identity_available"] is True))


def _profile(value):
    require(type(value) is dict and set(value) == PROFILE_FIELDS)
    require(type(value["name"]) is str and value["name"] in SUPPORTED_PROFILES)
    require(type(value["lineage_version"]) is int and type(value["source_pin_count"]) is int
            and value == SUPPORTED_PROFILES[value["name"]])


def _pack_blob(raw, maximum):
    _native_json(raw, maximum)
    return {"encoding": "base64", "data": base64.b64encode(raw).decode("ascii"),
            "byte_count": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _unpack_blob(value, maximum):
    require(type(value) is dict and set(value) == BLOB_FIELDS, "erp_inventory_blob_invalid")
    require(value["encoding"] == "base64" and type(value["byte_count"]) is int
            and 0 < value["byte_count"] <= maximum, "erp_inventory_blob_invalid")
    require(type(value["data"]) is str and value["data"].isascii()
            and len(value["data"]) == 4 * ((value["byte_count"] + 2) // 3)
            and type(value["sha256"]) is str and HEX64.fullmatch(value["sha256"]), "erp_inventory_blob_invalid")
    try:
        raw = base64.b64decode(value["data"], validate=True)
    except (ValueError, binascii.Error):
        raise InventoryProtocolError("erp_inventory_blob_invalid") from None
    require(len(raw) == value["byte_count"] and base64.b64encode(raw).decode("ascii") == value["data"]
            and hmac.compare_digest(hashlib.sha256(raw).hexdigest(), value["sha256"]), "erp_inventory_blob_invalid")
    _native_json(raw, maximum)
    return raw


def _response_mac(unsigned, secret):
    return hmac.new(secret, (RESPONSE_SCHEMA + "\n").encode("ascii") + canonical(unsigned), hashlib.sha256).hexdigest()


def seal_response(request, original_envelope_raw, manifest_raw, *, key_id, secret,
                  source_identity, profile, observed_at, exported_at):
    _key(key_id, secret)
    _request(request)
    _source_identity(source_identity, request)
    _profile(profile)
    require(instant(exported_at) >= instant(observed_at)
            >= instant(request["requested_at"]) - timedelta(seconds=MAX_SKEW_SECONDS), "erp_inventory_time_invalid")
    require(type(original_envelope_raw) is bytes and type(manifest_raw) is bytes, "erp_inventory_blob_invalid")
    require(sum(4 * ((len(raw) + 2) // 3) for raw in (original_envelope_raw, manifest_raw)) < MAX_RESPONSE_BYTES,
            "erp_inventory_bytes_limit")
    value = dict(schema=RESPONSE_SCHEMA, purpose=PURPOSE, key_id=key_id, request=request,
        source="mezan", observation="bounded_pilot13_originals", source_identity=source_identity, profile=profile,
        original_envelope_raw=_pack_blob(original_envelope_raw, MAX_ORIGINAL_BYTES),
        manifest_raw=_pack_blob(manifest_raw, MAX_MANIFEST_BYTES), observed_at=observed_at, exported_at=exported_at)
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
    require(hmac.compare_digest(signature, _response_mac(unsigned, secret)), "erp_inventory_signature_invalid")
    require(value["schema"] == RESPONSE_SCHEMA and value["purpose"] == PURPOSE and value["key_id"] == key_id
            and value["source"] == "mezan" and value["observation"] == "bounded_pilot13_originals"
            and _request(value["request"]) == expected_request, "erp_inventory_scope_invalid")
    _source_identity(value["source_identity"], expected_request)
    _profile(value["profile"])
    current = instant(now) if type(now) is str else wall(now)
    requested, observed, exported = (instant(item) for item in
        (expected_request["requested_at"], value["observed_at"], value["exported_at"]))
    require(-MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= MAX_AGE_SECONDS
            and -MAX_SKEW_SECONDS <= (current - observed).total_seconds() <= MAX_AGE_SECONDS
            and observed >= requested - timedelta(seconds=MAX_SKEW_SECONDS) and exported >= observed
            and (current - exported).total_seconds() >= -MAX_SKEW_SECONDS, "erp_inventory_observation_expired")
    return {"original_envelope_raw": _unpack_blob(value["original_envelope_raw"], MAX_ORIGINAL_BYTES),
            "manifest_raw": _unpack_blob(value["manifest_raw"], MAX_MANIFEST_BYTES), "response": value}
