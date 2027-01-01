"""Synthetic HMAC edge over the actual read-only pilot snapshot and MongoDB."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

from bson import json_util
from fastapi import APIRouter, FastAPI
import httpx
import pytest

import inventory_pilot_handoff as pilot
from erp_order_source import inventory_wire as wire
from erp_order_source.config import SourceConfig
from erp_order_source.inventory_routes import (
    make_erp_inventory_source_router, mount_erp_inventory_source_if_enabled,
)
from erp_order_source.inventory_service import InventorySourceService
from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES, MAX_REQUESTS_PER_WINDOW
from inventory_reservation_lifecycle import consume_inventory_reservations
from .test_customer_return_restock import isolated
from .test_inventory_pilot_lifecycle_compatibility import seed


CONFIG = SourceConfig("test", "inventory-public-fixture-2703", bytes(range(32)))
SOURCE_A = "a" * 40
RELEASE = {"source_git_sha": SOURCE_A, "release_id": "rg5-" + "b" * 64,
           "protocol_version": 5, "verified_identity_available": True}


@pytest.fixture(autouse=True)
def synthetic_release(monkeypatch):
    monkeypatch.setattr("release_identity.BOOT_RELEASE_IDENTITY", deepcopy(RELEASE))


def request(nonce=1, **changes):
    values = {**CONFIG.expected_scope(), "request_id": f"{nonce:064x}",
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "expected_source_git_sha": SOURCE_A,
        "expected_reader_sha256": sha256(Path(pilot.__file__).read_bytes()).hexdigest(), **changes}
    return wire.make_request(**values)


def app_for(db, *, reader=None, config=CONFIG):
    server, api = FastAPI(), APIRouter(prefix="/api")
    api.include_router(make_erp_inventory_source_router(
        InventorySourceService(db, config, handoff_reader=reader), MongoSourceMetadata(db)))
    server.include_router(api)
    return server


def signed(raw, expected):
    # Allows authenticated malformed bodies to reach the closed request parser.
    stamp = int(datetime.fromisoformat(expected["requested_at"]).timestamp())
    return {"X-Mezan-ERP-Key-Id": CONFIG.key_id, "X-Mezan-ERP-Timestamp": str(stamp),
        "X-Mezan-ERP-Nonce": expected["request_id"], "Content-Type": "application/json",
        "X-Mezan-ERP-Signature": wire._mac(raw, CONFIG.key_id, stamp, expected["request_id"], CONFIG.secret)}


async def send(server, expected=None, *, raw=None, headers=None, path=wire.SOURCE_PATH):
    expected = expected or request()
    raw = wire.canonical(expected) if raw is None else raw
    headers = signed(raw, expected) if headers is None else headers
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="https://synthetic.invalid") as api:
        return await api.post(path, content=raw, headers=headers)


async def prepare(db, *, reserve=True):
    result = await seed(db, reserve=reserve)
    await db.users.update_one({"id": CONFIG.owner_id}, {"$set": {"is_active": True}})
    return result


async def business_state(db):
    result = {}
    for name in sorted(await db.list_collection_names()):
        if name not in {NONCES, RATES}:
            docs = await db[name].find({}).sort("_id", 1).to_list(1000)
            result[name] = json_util.dumps(docs, json_options=json_util.CANONICAL_JSON_OPTIONS, sort_keys=True)
    return result


@pytest.mark.parametrize("reserve", [False, True])
def test_authenticated_originals_are_forwarded_exactly_with_native_profile_and_unknown_deployment(reserve):
    async def scenario(db, unused):
        await prepare(db, reserve=reserve)
        if reserve:
            await consume_inventory_reservations(db, user_id="test", order_numbers=["order"], actor_id="test",
                batch_id="partial", line_quantities={"order": {"line": 2}})
        await db.users.insert_one({"id": "other-owner", "role": "owner", "is_active": True})
        await db.warehouse_location_events.insert_one({"id": "other-event", "user_id": "other-owner",
            "event_type": "private", "private_note": "OTHER_OWNER_PRIVATE"})
        captured = {}

        async def capture(*args, **kwargs):
            value = await pilot.read_handoff_bytes(*args, **kwargs)
            captured.update(value)
            return value

        before = await business_state(db)
        expected = request()
        response = await send(app_for(db, reader=capture), expected)
        assert response.status_code == 200, response.text[:150]
        assert "no-store" in response.headers["cache-control"]
        assert response.headers["x-content-type-options"] == "nosniff"
        verified = wire.verify_response(response.content, expected_request=expected,
            key_id=CONFIG.key_id, secret=CONFIG.secret, now=datetime.now(timezone.utc))
        original = verified["original_envelope_raw"]
        assert original == captured["original_envelope_raw"]
        assert verified["manifest_raw"] == json.dumps(captured["manifest_fields"], sort_keys=True,
            ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        manifest = json.loads(verified["manifest_raw"])
        envelope = json_util.loads(original)
        assert manifest["sha256"] == sha256(original).hexdigest()
        assert manifest["bytes"] == len(original)
        assert manifest["payload_sha256"] == envelope["payload_sha256"]
        assert manifest["atClusterTime"] == {"$timestamp": {
            "t": envelope["payload"]["metadata"]["atClusterTime"].time,
            "i": envelope["payload"]["metadata"]["atClusterTime"].inc}}
        identity = verified["response"]["source_identity"]
        assert identity["source_git_sha"] == SOURCE_A
        assert identity["deployment_git_sha"] is None and identity["deployment_identity_available"] is False
        assert identity["release_id"] == RELEASE["release_id"]
        assert verified["response"]["profile"]["name"] == ("lifecycle-v3" if reserve else "legacy-v2")
        assert len(manifest["source_file_pins"]) == (22 if reserve else 21)
        assert envelope["payload"]["metadata"]["owner_id"] == CONFIG.owner_id
        assert b"OTHER_OWNER_PRIVATE" not in original
        assert len(response.content) <= wire.MAX_RESPONSE_BYTES
        assert await business_state(db) == before
        assert await db[NONCES].count_documents({}) == await db[RATES].count_documents({}) == 1
        assert CONFIG.secret.hex() not in response.text
    isolated(scenario)


def test_paused_financial_and_physical_controls_do_not_block_read_only_source():
    async def scenario(db, unused):
        await prepare(db)
        await db.mz2_atomic_owners.update_one({"_id": "test"}, {"$set": {
            "writes_paused": True, "physical_inventory_writes_paused": True, "inventory_control_revision": 2}})
        before = await business_state(db)
        response = await send(app_for(db))
        assert response.status_code == 200
        assert await business_state(db) == before
    isolated(scenario)


@pytest.mark.parametrize("change", ["inactive", "staff", "missing"])
def test_owner_is_rechecked_inside_actual_snapshot_after_service_creation(change):
    async def scenario(db, unused):
        await prepare(db)
        server = app_for(db)
        if change == "inactive":
            await db.users.update_one({"id": "test"}, {"$set": {"is_active": False}})
        elif change == "staff":
            await db.users.update_one({"id": "test"}, {"$set": {"role": "staff"}})
        else:
            await db.users.delete_one({"id": "test"})
        before = await business_state(db)
        response = await send(server)
        assert response.status_code == 503
        assert response.json() == {"detail": "erp_inventory_unavailable"}
        assert await business_state(db) == before
    isolated(scenario)


@pytest.mark.parametrize("change", ["cookie", "authorization", "query", "encoded_path", "duplicate",
    "bad_signature", "extra_field", "purpose", "owner_scope", "expired", "oversize", "huge_content_length"])
def test_invalid_auth_path_and_closed_request_never_claim_nonce_or_read_business(change):
    async def scenario(db, unused):
        expected = request()
        value = deepcopy(expected)
        if change == "extra_field":
            value["selection"] = {"owner_id": "other-owner"}
        elif change == "purpose":
            value["purpose"] = "financial-events"
        elif change == "owner_scope":
            value["mezan_owner_id"] = "other-owner"
        elif change == "expired":
            value["requested_at"] = (datetime.now(timezone.utc) - timedelta(seconds=wire.MAX_AGE_SECONDS + 10)).isoformat()
        raw = wire.canonical(value)
        headers, path = signed(raw, value), wire.SOURCE_PATH
        if change in {"cookie", "authorization"}:
            headers[change] = "synthetic-not-accepted"
        elif change == "query":
            path += "?owner=test"
        elif change == "encoded_path":
            path = path.replace("inventory", "%69nventory", 1)
        elif change == "duplicate":
            headers = [*headers.items(), ("x-mezan-erp-signature", headers["X-Mezan-ERP-Signature"])]
        elif change == "bad_signature":
            headers["X-Mezan-ERP-Signature"] = "0" * 64
        elif change == "oversize":
            raw += b" " * (wire.MAX_REQUEST_BYTES + 1 - len(raw))
        elif change == "huge_content_length":
            headers["Content-Length"] = "9" * 4301
        response = await send(app_for(db), expected, raw=raw, headers=headers, path=path)
        assert response.status_code == 401
        assert response.json() == {"detail": "erp_inventory_unauthorized"}
        assert await db.list_collection_names() == []
    isolated(scenario)


def test_existing_durable_nonce_and_rate_admission_are_the_only_writes(monkeypatch):
    # Fix this test's bucket across a minute boundary; Mongo still owns the
    # real nonce uniqueness and atomic rate increments with its normal limit.
    monkeypatch.setattr("erp_order_source.metadata.WINDOW_SECONDS", 2**31)
    async def scenario(db, unused):
        await prepare(db)
        before = await business_state(db)
        server = app_for(db)
        first = request()
        assert (await send(server, first)).status_code == 200
        assert (await send(server, first)).status_code == 401
        for nonce in range(2, MAX_REQUESTS_PER_WINDOW + 1):
            assert (await send(server, request(nonce))).status_code == 200
        assert (await send(server, request(MAX_REQUESTS_PER_WINDOW + 1))).status_code == 429
        assert await business_state(db) == before
        assert await db[NONCES].count_documents({}) == MAX_REQUESTS_PER_WINDOW + 1
        assert (await db[RATES].find_one({}))["count"] == MAX_REQUESTS_PER_WINDOW + 1
    isolated(scenario)


@pytest.mark.parametrize("change", ["release", "source_pin", "reader_pin", "profile", "manifest_hash", "owner_payload",
    "availability_integer", "cluster_float", "release_flag_integer", "release_version_float"])
def test_native_release_source_profile_and_manifest_drift_fail_closed(change, monkeypatch):
    async def scenario(db, unused):
        await prepare(db)
        expected = request()
        if change == "release":
            monkeypatch.setattr("release_identity.BOOT_RELEASE_IDENTITY", {**RELEASE, "verified_identity_available": False})
        elif change == "source_pin":
            expected["expected_source_git_sha"] = "c" * 40
        elif change == "reader_pin":
            expected["expected_reader_sha256"] = "d" * 64

        async def changed(*args, **kwargs):
            result = await pilot.read_handoff_bytes(*args, **kwargs)
            if change == "profile":
                result["profile"]["source_pin_count"] = 23
            elif change == "manifest_hash":
                result["manifest_fields"]["sha256"] = "0" * 64
            elif change == "availability_integer":
                result["manifest_fields"]["deployment_identity_available"] = 0
            elif change == "cluster_float":
                result["manifest_fields"]["atClusterTime"]["$timestamp"]["t"] = float(
                    result["manifest_fields"]["atClusterTime"]["$timestamp"]["t"])
            elif change == "release_flag_integer":
                result["manifest_fields"]["release"]["verified_identity_available"] = 1
            elif change == "release_version_float":
                result["manifest_fields"]["release"]["protocol_version"] = 5.0
            elif change == "owner_payload":
                native = json_util.loads(result["original_envelope_raw"])
                native["payload"]["metadata"]["owner_id"] = "other-owner"
                native["payload_sha256"] = sha256(pilot._canonical(native["payload"])).hexdigest()
                result["original_envelope_raw"] = pilot._canonical(native)
                result["manifest_fields"].update(sha256=sha256(result["original_envelope_raw"]).hexdigest(),
                    bytes=len(result["original_envelope_raw"]), payload_sha256=native["payload_sha256"])
            return result

        before = await business_state(db)
        response = await send(app_for(db, reader=changed), expected)
        unresolved = change in {"release", "source_pin", "reader_pin"}
        assert response.status_code == (409 if unresolved else 503)
        assert response.json() == {"detail": "erp_inventory_evidence_unresolved" if unresolved else "erp_inventory_unavailable"}
        assert await business_state(db) == before
    isolated(scenario)


def test_four_mib_limit_includes_base64_and_authenticated_response_overhead():
    async def scenario(db, unused):
        sku, _, _ = await prepare(db)
        await db.warehouse_locations.update_one({"id": sku}, {"$set": {"display_code": "X" * 1_650_000}})
        sizes = []

        async def capture(*args, **kwargs):
            result = await pilot.read_handoff_bytes(*args, **kwargs)
            sizes.append(len(result["original_envelope_raw"]))
            return result

        before = await business_state(db)
        response = await send(app_for(db, reader=capture))
        assert sizes and 3 * 1024 * 1024 < sizes[0] < wire.MAX_RESPONSE_BYTES
        assert response.status_code == 413
        assert response.json() == {"detail": "erp_inventory_evidence_limit"}
        assert await business_state(db) == before
    isolated(scenario)


@pytest.mark.parametrize("change", ["overflow", "unresolved"])
def test_actual_native_helper_limit_and_inconsistent_history_retain_distinct_http_status(change):
    async def scenario(db, unused):
        sku, _, _ = await prepare(db)
        if change == "overflow":
            await db.warehouse_locations.update_one({"id": sku}, {"$set": {"display_code": "X" * 2_300_000}})
        else:
            await db.mezan_inventory_reservations_v2.update_one({"order_number": "order"}, {"$set": {
                "issued_quantity": 1}})
        before = await business_state(db)
        response = await send(app_for(db))
        assert response.status_code == (413 if change == "overflow" else 409)
        assert response.json() == {"detail": "erp_inventory_evidence_limit" if change == "overflow"
                                   else "erp_inventory_evidence_unresolved"}
        assert await business_state(db) == before
    isolated(scenario)


def test_bounded_helper_timeout_and_private_errors_are_sanitized(monkeypatch, caplog, capsys):
    async def scenario(db, unused):
        await prepare(db)
        before = await business_state(db)

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.1)
            return await pilot.read_handoff_bytes(*args, **kwargs)

        monkeypatch.setattr("erp_order_source.inventory_service.HANDOFF_TIMEOUT_SECONDS", 0.01)
        assert (await send(app_for(db, reader=slow))).status_code == 503

        async def private(*args, **kwargs):
            raise RuntimeError("PRIVATE_PROVIDER_DIAGNOSTIC " + CONFIG.secret.hex())

        response = await send(app_for(db, reader=private), request(2))
        assert response.status_code == 503
        assert "PRIVATE_PROVIDER_DIAGNOSTIC" not in response.text
        assert CONFIG.secret.hex() not in response.text
        assert await business_state(db) == before
    isolated(scenario)
    captured = capsys.readouterr()
    assert "PRIVATE_PROVIDER_DIAGNOSTIC" not in captured.out + captured.err + caplog.text
    assert CONFIG.secret.hex() not in captured.out + captured.err + caplog.text


def test_default_off_mount_is_inert_and_explicit_enable_requires_existing_valid_source_config():
    class NoDatabaseAccess:
        def __getattr__(self, name):
            raise AssertionError("disabled factory accessed database")

        def __getitem__(self, name):
            raise AssertionError("disabled factory accessed database")

    router = APIRouter(prefix="/api")
    assert mount_erp_inventory_source_if_enabled(router, NoDatabaseAccess(), {}) is False
    assert router.routes == []
    assert mount_erp_inventory_source_if_enabled(router, NoDatabaseAccess(), {
        "MEZAN_ERP_INVENTORY_SOURCE_ENABLED": "0", "MEZAN_ERP_SOURCE_ENABLED": "invalid"}) is False
    with pytest.raises(ValueError, match="configuration_invalid"):
        mount_erp_inventory_source_if_enabled(router, NoDatabaseAccess(), {"MEZAN_ERP_INVENTORY_SOURCE_ENABLED": "true"})
    with pytest.raises(ValueError, match="configuration_invalid"):
        mount_erp_inventory_source_if_enabled(router, NoDatabaseAccess(), {"MEZAN_ERP_INVENTORY_SOURCE_ENABLED": "1"})


def test_explicit_source_mount_adds_only_inventory_path_without_financial_activation_or_startup_writes():
    async def scenario(db, unused):
        await prepare(db)
        before = await business_state(db)
        server, api = FastAPI(), APIRouter(prefix="/api")
        env = {"MEZAN_ERP_INVENTORY_SOURCE_ENABLED": "1", "MEZAN_ERP_SOURCE_ENABLED": "1",
            "MEZAN_ERP_SOURCE_OWNER_ID": CONFIG.owner_id, "MEZAN_ERP_SOURCE_KEY_ID": CONFIG.key_id,
            "MEZAN_ERP_SOURCE_HMAC_KEY": CONFIG.secret.hex(), "MEZAN_ERP_SOURCE_TENANT_ID": CONFIG.tenant_id,
            "MEZAN_ERP_SOURCE_COMPANY": CONFIG.company, "MEZAN_ERP_SOURCE_STORE_ID": CONFIG.store_id,
            "MEZAN_ERP_FINANCIAL_SOURCE_ENABLED": "0"}
        assert mount_erp_inventory_source_if_enabled(api, db, env) is True
        assert await db[NONCES].count_documents({}) == await db[RATES].count_documents({}) == 0
        assert await business_state(db) == before
        server.include_router(api)
        assert (await send(server)).status_code == 200
        assert (await send(server, request(2), path="/api/internal/erp/financial-events")).status_code == 404
        assert (await send(server, request(3), path="/api/internal/erp/original-order")).status_code == 404
        assert await business_state(db) == before
    isolated(scenario)
