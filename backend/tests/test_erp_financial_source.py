"""Actual ASGI authentication/service boundary with synthetic saved decisions."""
import asyncio
from copy import deepcopy
from datetime import timedelta

from fastapi import APIRouter, FastAPI
import httpx
import pytest

from erp_order_source import financial_wire as wire
from erp_order_source.financial_routes import make_financial_source_router, mount_erp_financial_source_if_enabled
from erp_order_source.financial_service import FinancialSourceService
from erp_order_source.financial_reader import MongoFinancialEventReader, DISCOVERY_INDEX_KEYS, DISCOVERY_INDEX_NAME
from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES
from test_erp_financial_projection import decision, OWNER, PRIVATE
from test_erp_financial_wire import CONFIG, NOW, request
from test_erp_order_source import Database


class SavedDecisions:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.after_read = None
        self.index_ready = False

    async def by_ids(self, owner, identities):
        self.calls.append(("by_id", owner, tuple(identities)))
        result = [{"_id": row["_id"], "at": row.get("at"), "source": deepcopy(row)} for row in self.rows
                  if row["user_id"] == owner and row["_id"] in identities]
        if self.after_read:
            self.after_read()
        return result

    async def discovery_index_ready(self):
        self.calls.append(("index",))
        return self.index_ready

    async def window(self, owner, selection, after):
        raise AssertionError("unready window must not scan")


def database():
    db = Database(None)
    db.users.rows[0]["id"] = OWNER
    db.salla_integrations.rows[0].update(user_id=OWNER, expires_at=NOW - timedelta(days=2))
    # Local financial decisions do not need a provider token or revision.
    db.salla_integrations.rows[0].pop("access_token_encrypted")
    db.salla_integrations.rows[0].pop("token_revision")
    return db


def make_app(db, reader, *, window_index_ready=False):
    app, api = FastAPI(), APIRouter(prefix="/api")
    service = FinancialSourceService(db, CONFIG, clock=lambda: NOW, reader=reader,
                                     window_index_ready=window_index_ready)
    api.include_router(make_financial_source_router(service, MongoSourceMetadata(db)))
    app.include_router(api)
    return app


async def send(app, req=None, *, headers_extra=None, path=None):
    req = req or request()
    body = wire.canonical(req, wire.MAX_REQUEST_BYTES)
    headers = wire.make_request_headers(body, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    headers["Content-Type"] = "application/json"
    if headers_extra:
        headers.update(headers_extra)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://synthetic.invalid") as client:
        return await client.post(path or wire.SOURCE_PATH, content=body, headers=headers)


def test_local_approved_bank_event_is_signed_with_expired_absent_oauth_and_no_business_writes(capsys, caplog):
    async def scenario():
        db, reader = database(), SavedDecisions([decision()])
        before = deepcopy((db.users.rows, db.salla_integrations.rows, reader.rows))
        response = await send(make_app(db, reader))
        assert response.status_code == 200, response.text
        accepted = wire.verify_response(response.content, expected_request=request(),
                                         key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
        assert accepted["results"][0]["code"] == "transfer_identity_unproven"
        assert "no-store" in response.headers["cache-control"]
        assert set(db.writes) == {NONCES, RATES}
        assert before == (db.users.rows, db.salla_integrations.rows, reader.rows)
        assert reader.calls == [("by_id", OWNER, (decision()["_id"],))]
        assert PRIVATE not in response.text and CONFIG.secret.hex() not in response.text
    asyncio.run(scenario())
    captured = capsys.readouterr()
    assert PRIVATE not in captured.out + captured.err + caplog.text


def test_real_original_writer_seal_and_projection_use_the_same_bytes():
    from operational_manual_receipt_review import decision_seal
    row = decision()
    assert decision_seal(row) == row["seal"]


def test_invalid_event_and_missing_or_foreign_event_do_not_discard_a_valid_approval():
    async def scenario():
        good, bad, foreign = decision(), decision(id="review-bad"), decision(id="review-foreign")
        bad["review_snapshot"]["amount"] = "999.00"  # original seal is no longer valid
        foreign["user_id"] = "foreign-owner"
        missing = "f" * 64
        req = request(selection={"mode": "by_id", "event_ids": [bad["_id"], missing, foreign["_id"], good["_id"]]})
        db = database()
        response = await send(make_app(db, SavedDecisions([good, bad, foreign])), req)
        assert response.status_code == 200
        rows = wire.verify_response(response.content, expected_request=req,
            key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)["results"]
        assert [row.get("code", row["status"]) for row in rows] == ["decision_invalid", "event_not_found", "event_not_found", "transfer_identity_unproven"]
        assert PRIVATE not in response.text
    asyncio.run(scenario())


@pytest.mark.parametrize("mutation", ["bad_signature", "wrong_scope", "cookie", "authorization", "query"])
def test_invalid_auth_and_envelope_never_read_business_or_claim_nonce(mutation):
    async def scenario():
        db, reader = database(), SavedDecisions([decision()])
        req = request()
        if mutation == "wrong_scope":
            req["company"] = "wrong-company"
        extra = {"bad_signature": {"X-Mezan-ERP-Signature": "f" * 64}, "cookie": {"Cookie": "session=private"},
                 "authorization": {"Authorization": "Bearer private"}}.get(mutation)
        response = await send(make_app(db, reader), req, headers_extra=extra,
                              path=wire.SOURCE_PATH + "?offset=0" if mutation == "query" else None)
        assert response.status_code == 401
        assert not db.reads and not db.writes and not reader.calls
    asyncio.run(scenario())


def test_durable_nonce_replay_between_independent_service_instances_reads_once():
    async def scenario():
        db, reader = database(), SavedDecisions([decision()])
        apps = [make_app(db, reader), make_app(db, reader)]
        responses = await asyncio.gather(*(send(apps[i % 2]) for i in range(10)))
        assert sorted(response.status_code for response in responses) == [200] + [401] * 9
        assert len(reader.calls) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize("mutation", ["disabled", "duplicate_owner", "duplicate_store", "disconnected", "revoked_after_read"])
def test_local_financial_binding_does_not_weaken_owner_store_or_revocation_checks(mutation):
    async def scenario():
        db, reader = database(), SavedDecisions([decision()])
        if mutation == "disabled":
            db.users.rows[0]["disabled"] = True
        elif mutation == "duplicate_owner":
            db.users.rows.append(deepcopy(db.users.rows[0]))
        elif mutation == "duplicate_store":
            db.salla_integrations.rows.append({**db.salla_integrations.rows[0], "_id": "other", "user_id": "other-owner"})
        elif mutation == "disconnected":
            db.salla_integrations.rows[0]["status"] = "needs_reauth"
        else:
            reader.after_read = lambda: db.users.rows[0].update(disabled=True)
        response = await send(make_app(db, reader))
        assert response.status_code == 503 and '"signature"' not in response.text
        assert PRIVATE not in response.text
    asyncio.run(scenario())


def test_provider_credential_refresh_during_local_read_does_not_revoke_financial_authority():
    async def scenario():
        db, reader = database(), SavedDecisions([decision()])
        reader.after_read = lambda: db.salla_integrations.rows[0].update(
            expires_at=NOW + timedelta(days=1), updated_at=NOW, token_revision="new-private-token-revision")
        assert (await send(make_app(db, reader))).status_code == 200
    asyncio.run(scenario())


@pytest.mark.parametrize("enabled,ready", [(False, True), (True, False)])
def test_window_mode_requires_both_explicit_gate_and_existing_correct_index(enabled, ready):
    async def scenario():
        reader = SavedDecisions([decision()])
        reader.index_ready = ready
        req = request(selection={"mode": "window_replay", "window": {
            "from": "2026-12-15T00:00:00.000000+00:00", "to": "2026-12-15T21:00:00.000000+00:00"},
            "limit": 50, "cursor": None})
        response = await send(make_app(database(), reader, window_index_ready=enabled), req)
        assert response.status_code == 200
        assert response.json()["results"] == []
        assert response.json()["coverage"]["reason"] == "index_not_ready"
        assert not any(call[0] == "by_id" for call in reader.calls)
    asyncio.run(scenario())


def test_default_off_mount_performs_no_database_access():
    class NoDatabase:
        def __getattr__(self, key):
            raise AssertionError("off mount touched database")
        def __getitem__(self, key):
            raise AssertionError("off mount touched database")
    router = APIRouter(prefix="/api")
    assert mount_erp_financial_source_if_enabled(router, NoDatabase(), env={}) is False
    assert not router.routes


def test_discovery_index_metadata_uses_the_actual_motor_signature_and_only_an_exact_complete_index():
    class Indexes:
        info = {}
        # PyMongo4.18.3/Motor3.7.1 accept session/comment, not maxTimeMS.
        async def index_information(self, session=None, comment=None):
            return deepcopy(self.info)
    class MetadataDatabase:
        def __init__(self):
            self.indexes = Indexes()
        def __getitem__(self, name):
            assert name == "operational_driver_review_events_v1"
            return self.indexes
    async def scenario():
        db = MetadataDatabase()
        reader = MongoFinancialEventReader(db)
        assert await reader.discovery_index_ready() is False
        for extra in ({}, {"sparse": True}, {"partialFilterExpression": {"decision": "approved"}},
                      {"hidden": True}, {"expireAfterSeconds": 0}, {"collation": {"locale": "en"}}):
            db.indexes.info = {DISCOVERY_INDEX_NAME: {"key": DISCOVERY_INDEX_KEYS, **extra}}
            assert await reader.discovery_index_ready() is (not extra)
    asyncio.run(scenario())
