"""Pure inventory transport contract; synthetic credentials and no source I/O."""
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import json

import pytest

from erp_order_source import financial_wire, inventory_wire as wire
from erp_order_source.config import SourceConfig


NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
CONFIG = SourceConfig("synthetic-inventory-owner", "inventory-fixture-v1", b"I" * 32)
SOURCE_A, DEPLOYMENT_M, READER = "a" * 40, "b" * 40, "c" * 64


def request(**changes):
    values = dict(**CONFIG.expected_scope(), request_id="1" * 64, requested_at=NOW.isoformat(),
                  expected_source_git_sha=SOURCE_A, expected_reader_sha256=READER)
    values.update(changes)
    return wire.make_request(**values)


def identity(*, deployment=True):
    return dict(source_git_sha=SOURCE_A, deployment_git_sha=DEPLOYMENT_M if deployment else None,
                deployment_identity_available=deployment, release_id="rg5-" + "d" * 64,
                protocol_version=5, verified_identity_available=True, reader_sha256=READER)


def profile(lifecycle=True):
    return dict(name="lifecycle-v3" if lifecycle else "legacy-v2",
                private_schema="amasi-pilot13-private-originals-v3" if lifecycle else "amasi-pilot13-private-originals-v2",
                helper_schema="pilot13-v2" if lifecycle else "pilot13-v1",
                lineage_version=1 if lifecycle else 0, source_pin_count=22 if lifecycle else 21)


ORIGINAL = b'{ "payload": {"n":{"$numberDouble":"1.0"}}, "hash_algorithm":"sha256" }\n'
MANIFEST = b'{"schema":"synthetic-native-manifest","bytes":77}\n'


def seal(*, req=None, original=ORIGINAL, manifest=MANIFEST, source_identity=None, selected_profile=None):
    req = req or request()
    return req, wire.seal_response(req, original, manifest, key_id=CONFIG.key_id, secret=CONFIG.secret,
        source_identity=source_identity or identity(), profile=selected_profile or profile(),
        observed_at=NOW.isoformat(), exported_at=NOW.isoformat())


def verify(raw, req=None, **changes):
    kwargs = dict(expected_request=req or request(), key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    kwargs.update(changes)
    return wire.verify_response(raw, **kwargs)


def resigned(value):
    unsigned = {key: item for key, item in value.items() if key != "signature"}
    value["signature"] = hmac.new(CONFIG.secret,
        (wire.RESPONSE_SCHEMA + "\n").encode("ascii") + wire.canonical(unsigned), hashlib.sha256).hexdigest()
    return wire.canonical(value)


@pytest.mark.parametrize("lifecycle", [False, True])
@pytest.mark.parametrize("deployment", [False, True])
def test_two_profiles_preserve_exact_original_bytes_and_independent_release_identities(lifecycle, deployment):
    req, raw = seal(source_identity=identity(deployment=deployment), selected_profile=profile(lifecycle))
    accepted = verify(raw, req)
    assert accepted["original_envelope_raw"] == ORIGINAL
    assert accepted["manifest_raw"] == MANIFEST
    metadata = accepted["response"]
    assert metadata["profile"] == profile(lifecycle)
    assert metadata["source_identity"] == identity(deployment=deployment)
    assert metadata["source_identity"]["source_git_sha"] != metadata["source_identity"]["deployment_git_sha"]
    assert metadata["original_envelope_raw"]["sha256"] == hashlib.sha256(ORIGINAL).hexdigest()
    assert metadata["original_envelope_raw"]["byte_count"] == len(ORIGINAL)
    assert len(raw) <= wire.MAX_RESPONSE_BYTES


def test_request_auth_uses_existing_headers_scope_nonce_and_exact_body_bytes():
    req = request()
    raw = b" \n" + wire.canonical(req) + b"\n"
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert {key.lower() for key in headers} == set(financial_wire.HEADER_NAMES)
    assert wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                               expected_scope=CONFIG.expected_scope(), now=NOW) == req
    with pytest.raises(wire.InventoryProtocolError):
        wire.verify_request(wire.canonical(req), headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                            expected_scope=CONFIG.expected_scope(), now=NOW)


def test_request_signature_matches_the_existing_hmac_pattern_with_fixed_inventory_context():
    raw = wire.canonical(request())
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    message = "\n".join(("mezan-erp-inventory-pilot13-request-auth-v1", "POST",
        "/api/internal/erp/inventory-pilot13", CONFIG.key_id, str(int(NOW.timestamp())),
        "1" * 64, hashlib.sha256(raw).hexdigest())).encode("ascii")
    assert headers["X-Mezan-ERP-Signature"] == hmac.new(CONFIG.secret, message, hashlib.sha256).hexdigest()
    assert wire.PURPOSE == "inventory-pilot13"


@pytest.mark.parametrize("field,value", [
    ("policy_sha256", "e" * 64), ("products", []), ("owner", "other"),
    ("date", "2027-01-01"), ("T", "any"), ("url", "https://example.invalid"),
    ("filter", {}), ("cohort", "all"), ("originals", False), ("lineage_version", True),
    ("requested_at", "2027-01-01T15:00:00+03:00"), ("requested_at", "2027-01-01T12:00:00"),
    ("expected_source_git_sha", "a" * 39), ("expected_reader_sha256", "C" * 64),
])
def test_request_is_closed_and_cannot_change_cohort_identity_or_clock(field, value):
    req = request()
    req[field] = value
    with pytest.raises(wire.InventoryProtocolError):
        wire.validate_request(req)


@pytest.mark.parametrize("field,value", [("mezan_owner_id", "other-owner"), ("tenant_id", "other-tenant"),
    ("company", "other-company"), ("salla_store_id", "123")])
def test_authenticated_request_requires_each_trusted_scope_value(field, value):
    req = request(**{field: value})
    raw = wire.canonical(req)
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.InventoryProtocolError):
        wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                            expected_scope=CONFIG.expected_scope(), now=NOW)


def test_existing_financial_signature_and_nonce_namespace_are_not_inventory_authority():
    financial = financial_wire.make_request(**CONFIG.expected_scope(), kind="collection",
        selection={"mode": "by_id", "event_ids": ["f" * 64]}, request_id="1" * 64,
        requested_at=NOW.isoformat())
    raw = financial_wire.canonical(financial)
    headers = financial_wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.InventoryProtocolError):
        wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                            expected_scope=CONFIG.expected_scope(), now=NOW)
    assert wire.nonce_claim_id(CONFIG.key_id, request()) != financial_wire.nonce_claim_id(CONFIG.key_id, financial)
    raw = wire.canonical(request())
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(financial_wire.FinancialProtocolError):
        financial_wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                                      expected_scope=CONFIG.expected_scope(), now=NOW)


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}',
    b'{"a":1.0}', b'\xff', b'', b'{}' + b' ' * wire.MAX_REQUEST_BYTES])
def test_invalid_or_oversized_request_json_is_rejected(raw):
    with pytest.raises(wire.InventoryProtocolError):
        wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)


@pytest.mark.parametrize("case", ["missing", "duplicate_case", "key", "stamp", "nonce", "signature"])
def test_malformed_or_changed_auth_headers_never_authenticate(case):
    raw = wire.canonical(request())
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    if case == "missing":
        del headers["X-Mezan-ERP-Nonce"]
    elif case == "duplicate_case":
        headers["x-mezan-erp-nonce"] = headers["X-Mezan-ERP-Nonce"]
    else:
        name, value = {"key": ("Key-Id", "another-fixture"), "stamp": ("Timestamp", "0"),
                       "nonce": ("Nonce", "2" * 64), "signature": ("Signature", "f" * 64)}[case]
        headers["X-Mezan-ERP-" + name] = value
    with pytest.raises(wire.InventoryProtocolError):
        wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                            expected_scope=CONFIG.expected_scope(), now=NOW)


def test_request_byte_cap_includes_whitespace_and_has_an_inclusive_boundary():
    raw = wire.canonical(request())
    raw += b" " * (wire.MAX_REQUEST_BYTES - len(raw))
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                               expected_scope=CONFIG.expected_scope(), now=NOW) == request()
    with pytest.raises(wire.InventoryProtocolError):
        wire.make_request_headers(raw + b" ", key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)


@pytest.mark.parametrize("seconds", [-31, 301])
def test_authenticated_request_and_response_expire_at_existing_time_bounds(seconds):
    raw = wire.canonical(request())
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    later = NOW + timedelta(seconds=seconds)
    with pytest.raises(wire.InventoryProtocolError):
        wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                            expected_scope=CONFIG.expected_scope(), now=later)
    _, sealed = seal()
    with pytest.raises(wire.InventoryProtocolError):
        verify(sealed, now=later)


@pytest.mark.parametrize("field,value", [
    ("deployment_git_sha", SOURCE_A), ("source_git_sha", "f" * 40), ("reader_sha256", "f" * 64),
    ("release_id", "not-a-release"), ("protocol_version", True), ("verified_identity_available", False),
    ("deployment_identity_available", True), ("policy_sha256", "f" * 64),
])
def test_release_metadata_cannot_fabricate_deployment_or_change_verified_source_pins(field, value):
    source = identity(deployment=False)
    source[field] = value
    with pytest.raises(wire.InventoryProtocolError):
        seal(source_identity=source)


@pytest.mark.parametrize("field,value", [("source_pin_count", 21), ("lineage_version", True),
    ("private_schema", "amasi-pilot13-private-originals-v2"), ("helper_schema", "pilot13-v1"),
    ("name", "unknown"), ("extra", True)])
def test_lifecycle_profile_requires_its_exact_schema_lineage_and_pin_contract(field, value):
    selected = profile()
    selected[field] = value
    with pytest.raises(wire.InventoryProtocolError):
        seal(selected_profile=selected)


@pytest.mark.parametrize("field,value", [("request_id", "2" * 64), ("mezan_owner_id", "another-owner"),
    ("expected_source_git_sha", "e" * 40), ("expected_reader_sha256", "f" * 64)])
def test_authenticated_response_is_bound_to_exact_request_and_expected_source(field, value):
    _, raw = seal()
    with pytest.raises(wire.InventoryProtocolError):
        verify(raw, request(**{field: value}))


def test_raw_byte_tampering_wrong_key_and_wrong_purpose_are_rejected():
    _, raw = seal()
    changed = json.loads(raw)
    changed["manifest_raw"]["sha256"] = "f" * 64
    with pytest.raises(wire.InventoryProtocolError):
        verify(wire.canonical(changed))
    with pytest.raises(wire.InventoryProtocolError):
        verify(raw, secret=b"J" * 32)
    changed = json.loads(raw)
    changed["purpose"] = financial_wire.PURPOSE
    with pytest.raises(wire.InventoryProtocolError):
        verify(resigned(changed))


@pytest.mark.parametrize("where", ["response", "request", "source_identity", "profile", "manifest_raw"])
def test_even_authenticated_unknown_schema_fields_are_rejected(where):
    _, raw = seal()
    changed = json.loads(raw)
    target = changed if where == "response" else changed[where]
    target["unreviewed"] = True
    with pytest.raises(wire.InventoryProtocolError):
        verify(resigned(changed))


@pytest.mark.parametrize("case", ["invalid_base64", "base64_whitespace", "noncanonical_padding", "length", "hash", "bool_length"])
def test_authenticated_blob_must_have_strict_base64_and_matching_decoded_length_and_hash(case):
    _, raw = seal(manifest=b"{}")
    changed = json.loads(raw)
    blob = changed["manifest_raw"]
    if case == "invalid_base64":
        blob["data"] = "@30="
    elif case == "base64_whitespace":
        blob["data"] += "\n"
    elif case == "noncanonical_padding":
        # Both decode to the same bytes in lenient parsers; only e30= is canonical.
        blob["data"] = "e31="
    elif case == "length":
        blob["byte_count"] += 1
    elif case == "hash":
        blob["sha256"] = "f" * 64
    else:
        blob["byte_count"] = True
    with pytest.raises(wire.InventoryProtocolError):
        verify(resigned(changed))


@pytest.mark.parametrize("native", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b'[]', b'\xff'])
def test_invalid_native_json_is_rejected_at_sealing_and_receiving(native):
    with pytest.raises(wire.InventoryProtocolError):
        seal(original=native)
    _, raw = seal()
    changed = json.loads(raw)
    changed["original_envelope_raw"] = dict(encoding="base64", data=base64.b64encode(native).decode("ascii"),
        byte_count=len(native), sha256=hashlib.sha256(native).hexdigest())
    with pytest.raises(wire.InventoryProtocolError):
        verify(resigned(changed))


def test_native_numeric_lexemes_and_noncanonical_json_spacing_remain_exact_bytes():
    original = b'{ "quantity": 1.2500, "tiny": 1e-20, "integer": 12345678901234567890 }\n'
    _, raw = seal(original=original)
    assert verify(raw)["original_envelope_raw"] == original


def test_complete_response_limit_accounts_for_base64_and_authentication_json_overhead():
    # Raw JSON fits the source reader budget; its encoding alone nearly fills
    # the transport budget, leaving insufficient room for authenticated metadata.
    original = b'{"padding":"' + b"x" * (3 * 1024 * 1024 - 80) + b'"}'
    assert len(original) < wire.MAX_ORIGINAL_BYTES
    assert len(base64.b64encode(original)) + len(base64.b64encode(MANIFEST)) < wire.MAX_RESPONSE_BYTES
    with pytest.raises(wire.InventoryProtocolError):
        seal(original=original)
    with pytest.raises(wire.InventoryProtocolError):
        verify(b" " * (wire.MAX_RESPONSE_BYTES + 1))


def test_inventory_can_transport_more_than_financial_cap_without_changing_financial_limits():
    original = b'{"padding":"' + b"x" * (300 * 1024) + b'"}'
    _, raw = seal(original=original)
    assert len(raw) > financial_wire.MAX_BYTES == 256 * 1024
    assert verify(raw)["original_envelope_raw"] == original
    with pytest.raises(financial_wire.FinancialProtocolError):
        financial_wire.decode(raw)


@pytest.mark.parametrize("case", ["depth", "nodes"])
def test_native_json_has_independent_explicit_structure_budgets(case):
    if case == "depth":
        native = b'{"data":' + b"[" * wire.MAX_NATIVE_DEPTH + b"0" + b"]" * wire.MAX_NATIVE_DEPTH + b"}"
    else:
        native = b'{"data":[' + b"0," * wire.MAX_NATIVE_NODES + b"0]}"
    assert len(native) < wire.MAX_ORIGINAL_BYTES
    with pytest.raises(wire.InventoryProtocolError):
        seal(original=native)


def test_protocol_budgets_and_existing_financial_depth_and_node_contract_are_independent():
    value = {"data": list(range(wire.MAX_PROTOCOL_NODES))}
    with pytest.raises(wire.InventoryProtocolError):
        wire.canonical(value)
    assert financial_wire.decode(financial_wire.canonical(value)) == value
    native = b'{"data":' + b"[" * 20 + b"0" + b"]" * 20 + b"}"
    _, raw = seal(original=native)
    assert verify(raw)["original_envelope_raw"] == native
    with pytest.raises(financial_wire.FinancialProtocolError):
        financial_wire.decode(native)
