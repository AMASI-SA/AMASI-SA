from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest

from integrations_control_center import snapchat_native_data_common as common
from integrations_control_center import snapchat_native_data_sync as native
from integrations_control_center.catalog import PROVIDER_BY_ID
from integrations_control_center.models import SnapchatAnalyticsSyncResponse
from integrations_control_center.snapchat_catalog_native import install_snapchat_native_catalog
from integrations_control_center.snapchat_connections import install_snapchat_connection_actions
from integrations_control_center.snapchat_native_data_routes import (
    attach_snapchat_native_data_routes,
    install_snapchat_native_data_actions,
)

NOW = datetime(2026, 7, 30, 0, 0, tzinfo=timezone.utc)


def _matches(row, query):
    for key, condition in query.items():
        value = row.get(key)
        if isinstance(condition, dict):
            for operator, expected in condition.items():
                if operator == "$gt" and not (value is not None and value > expected):
                    return False
                if operator == "$gte" and not (value is not None and value >= expected):
                    return False
                if operator == "$in" and value not in expected:
                    return False
        elif value != condition:
            return False
    return True


class FakeResult:
    matched_count = 1
    modified_count = 1


class FakeCursor:
    def __init__(self, rows):
        self.rows = deepcopy(list(rows))

    def sort(self, key_or_list, direction=None):
        specs = key_or_list if isinstance(key_or_list, list) else [(key_or_list, direction)]
        for key, order in reversed(specs):
            self.rows.sort(key=lambda row: str(row.get(key) or ""), reverse=order < 0)
        return self

    def limit(self, value):
        self.rows = self.rows[:value]
        return self

    async def to_list(self, length):
        return deepcopy(self.rows[:length])

    def __aiter__(self):
        self._iterator = iter(self.rows)
        return self

    async def __anext__(self):
        try:
            return deepcopy(next(self._iterator))
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class FakeCollection:
    def __init__(self, name, db):
        self.name, self.db = name, db

    @property
    def rows(self):
        return self.db.rows.setdefault(self.name, [])

    async def create_index(self, *args, **kwargs):
        self.db.indexes.append((self.name, deepcopy(args), deepcopy(kwargs)))
        return kwargs.get("name")

    async def find_one(self, query, projection=None, sort=None):
        rows = [row for row in self.rows if _matches(row, query)]
        if sort:
            rows = FakeCursor(rows).sort(sort).rows
        return deepcopy(rows[0]) if rows else None

    def find(self, query, projection=None):
        return FakeCursor(row for row in self.rows if _matches(row, query))

    async def count_documents(self, query):
        return sum(_matches(row, query) for row in self.rows)

    async def insert_one(self, document):
        safe = deepcopy(document)
        self.rows.append(safe)
        self.db.writes.append((self.name, "insert_one", safe))
        return object()

    async def update_one(self, query, update, upsert=False):
        target = next((row for row in self.rows if _matches(row, query)), None)
        inserted = False
        if target is None and upsert:
            target = {key: deepcopy(value) for key, value in query.items() if not isinstance(value, dict)}
            self.rows.append(target)
            inserted = True
        if target is not None:
            if inserted:
                target.update(deepcopy(update.get("$setOnInsert") or {}))
            target.update(deepcopy(update.get("$set") or {}))
        self.db.writes.append((self.name, "update_one", {"query": deepcopy(query), "update": deepcopy(update)}))
        return FakeResult()


class FakeDB:
    def __init__(self, rows=None):
        self.rows = deepcopy(rows or {})
        self.writes, self.indexes = [], []

    def __getitem__(self, name):
        return FakeCollection(name, self)

    def __getattr__(self, name):
        return FakeCollection(name, self)


class FakeResponse:
    def __init__(self, payload, status_code=200, *, headers=None):
        self.payload, self.status_code, self.text = payload, status_code, repr(payload)
        self.headers = dict(headers or {})

    def json(self):
        return deepcopy(self.payload)


class ProviderClient:
    calls = []
    omit_purchase_for_second_campaign = False

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        type(self).calls.append((url, deepcopy(kwargs)))
        path = urlsplit(url).path
        if path.endswith("/campaigns"):
            return FakeResponse({"request_status": "SUCCESS", "campaigns": [{"campaign": {
                "id": "campaign-1", "name": "Amasi Campaign", "status": "ACTIVE",
                "daily_budget_micro": 100_000_000,
            }}]})
        if path.endswith("/adsquads"):
            return FakeResponse({"request_status": "SUCCESS", "adsquads": [{"adsquad": {
                "id": "squad-1", "campaign_id": "campaign-1", "name": "Amasi Squad",
                "status": "ACTIVE", "daily_budget_micro": 50_000_000,
            }}]})
        if path.endswith("/ads"):
            return FakeResponse({"request_status": "SUCCESS", "ads": [{"ad": {
                "id": "ad-1", "ad_squad_id": "squad-1", "creative_id": "creative-1",
                "name": "Amasi Ad", "status": "ACTIVE",
            }}]})
        if path.endswith("/creatives"):
            return FakeResponse({"request_status": "SUCCESS", "creatives": [{"creative": {
                "id": "creative-1", "name": "Amasi Creative", "type": "SNAP_AD",
            }}]})
        if path.endswith("/stats"):
            campaigns = [{
                "id": "campaign-1",
                "timeseries": [{
                    "start_time": "2026-07-29T00:00:00+03:00",
                    "end_time": "2026-07-30T00:00:00+03:00",
                    "stats": {
                        "impressions": 1000, "swipes": 50, "spend": 5_000_000,
                        "video_views": 700, "view_completion": 400,
                        "conversion_purchases": 2,
                        "conversion_purchases_value": 10_000_000,
                    },
                }],
            }]
            if type(self).omit_purchase_for_second_campaign:
                campaigns.append({
                    "id": "campaign-2",
                    "timeseries": [{
                        "start_time": "2026-07-29T00:00:00+03:00",
                        "end_time": "2026-07-30T00:00:00+03:00",
                        "stats": {
                            "impressions": 500, "swipes": 10, "spend": 1_000_000,
                            "video_views": 200, "view_completion": 100,
                        },
                    }],
                })
            return FakeResponse({
                "request_status": "SUCCESS",
                "timeseries_stats": [{"timeseries_stat": {
                    "breakdown_stats": {"campaign": campaigns}
                }}],
            })
        raise AssertionError(f"unexpected provider URL: {url}")


class UnauthorizedClient(ProviderClient):
    async def get(self, url, **kwargs):
        type(self).calls.append((url, deepcopy(kwargs)))
        return FakeResponse({"request_status": "FAILURE"}, status_code=401)

    async def post(self, url, **kwargs):
        type(self).calls.append((url, deepcopy(kwargs)))
        return FakeResponse({
            "access_token": "refreshed-access",
            "refresh_token": "refreshed-refresh",
            "expires_in": 3600,
        })


class SevenDayWindowClient(ProviderClient):
    async def get(self, url, **kwargs):
        path = urlsplit(url).path
        if path.endswith("/stats"):
            type(self).calls.append((url, deepcopy(kwargs)))
            params = kwargs["params"]
            start = datetime.fromisoformat(params["start_time"])
            end = datetime.fromisoformat(params["end_time"])
            assert timedelta(0) < end - start <= timedelta(days=7)
            return FakeResponse({
                "request_status": "SUCCESS",
                "timeseries_stats": [],
            })
        return await super().get(url, **kwargs)


def _db():
    return FakeDB({
        "mezan_snapchat_oauth_credentials_v2": [{
            "user_id": "owner-1", "provider": "snapchat_ads",
            "access_token_ciphertext": b"access-ciphertext",
            "refresh_token_ciphertext": b"refresh-ciphertext",
            "access_token_expires_at": NOW + timedelta(hours=1),
            "scope": ["snapchat-marketing-api", "snapchat-offline-conversions-api"],
        }],
        "mezan_integration_accounts_v2": [{
            "user_id": "owner-1", "provider": "snapchat_ads",
            "mezan_integration_account_id": "snap-v2-account-1",
            "external_account_id": "account-1", "ad_account_id": "account-1",
            "display_name": "Amasi Snapchat", "currency": "SAR",
            "timezone": "Asia/Riyadh", "connection_status": "connected",
            "connection_provenance": "api_connection", "last_sync_at": None,
        }],
        "mezan_integrations_v2": [{
            "user_id": "owner-1", "provider": "snapchat_ads",
            "connection_status": "connected", "connection_provenance": "api_connection",
            "has_data": True,
        }],
    })


def _configure(monkeypatch):
    monkeypatch.setenv(common.SNAPCHAT_NATIVE_SYNC_ENABLED_ENV, "true")
    monkeypatch.setenv("SNAPCHAT_MARKETING_CLIENT_ID", "client-id")
    monkeypatch.setenv("SNAPCHAT_MARKETING_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("SNAPCHAT_MARKETING_REDIRECT_URI", "https://mezansalla.com/api/integrations-v2/snapchat/callback")
    monkeypatch.setenv("SNAPCHAT_TOKEN_ENC_KEY", "unused-in-test")
    monkeypatch.setenv("JWT_SECRET", "state-secret")
    monkeypatch.setattr(common, "decrypt_snapchat_token", lambda value: "access-secret" if value == b"access-ciphertext" else "refresh-secret")
    monkeypatch.setattr(common, "encrypt_snapchat_token", lambda value: b"opaque-ciphertext" if value else None)


@pytest.mark.asyncio
async def test_native_sync_reads_v2_and_writes_only_native_analytics(monkeypatch):
    _configure(monkeypatch)
    ProviderClient.calls = []
    ProviderClient.omit_purchase_for_second_campaign = False
    monkeypatch.setattr(native.httpx, "AsyncClient", ProviderClient)
    db = _db()
    result = await native.SnapchatNativeDataSync(db, now=lambda: NOW).run(
        "owner-1", native.SnapchatNativeSyncInput(from_date="2026-07-29", to_date="2026-07-29")
    )
    assert result["sync_status"] == "complete"
    assert result["rows_saved"] == 6
    assert result["provider_calls"] == 5
    assert result["provider_write_reached"] is False
    assert result["campaign_write_reached"] is False
    assert result["accounting_write_reached"] is False
    assert result["qoyod_write_reached"] is False
    write_collections = {name for name, _, _ in db.writes}
    assert write_collections <= {
        "mezan_snapchat_entities_v2",
        "mezan_snapchat_performance_daily_v2",
        "mezan_integration_accounts_v2",
    }
    assert not {
        "snapchat_connections", "snapchat_ad_accounts", "snapchat_account_daily",
        "snapchat_daily_stats", "daily_costs", "ad_account_ledger", "campaigns",
    } & write_collections
    facts = db.rows["mezan_snapchat_performance_daily_v2"]
    campaign = next(row for row in facts if row["entity_type"] == "campaign")
    account = next(row for row in facts if row["entity_type"] == "ad_account")
    assert campaign["spend_sar"] == 5
    assert campaign["purchase_value_sar"] == 10
    assert campaign["computed"]["roas"] == 2
    assert account["metrics"]["conversion_purchases"] == 2
    assert "access-secret" not in repr(db.rows)
    assert "refresh-secret" not in repr(db.rows)


@pytest.mark.asyncio
async def test_account_aggregate_keeps_missing_conversions_unknown(monkeypatch):
    _configure(monkeypatch)
    ProviderClient.omit_purchase_for_second_campaign = True
    monkeypatch.setattr(native.httpx, "AsyncClient", ProviderClient)
    db = _db()
    await native.SnapchatNativeDataSync(db, now=lambda: NOW).run(
        "owner-1",
        native.SnapchatNativeSyncInput(
            from_date="2026-07-29",
            to_date="2026-07-29",
        ),
    )
    account = next(
        row
        for row in db.rows["mezan_snapchat_performance_daily_v2"]
        if row["entity_type"] == "ad_account"
    )
    assert account["metrics"]["spend"] == 6_000_000
    assert account["metrics"]["conversion_purchases"] is None
    assert account["metrics"]["conversion_purchases_value"] is None
    assert account["computed"]["roas"] is None


@pytest.mark.asyncio
async def test_thirty_day_hourly_sync_uses_adjacent_seven_day_windows(
    monkeypatch,
):
    _configure(monkeypatch)
    SevenDayWindowClient.calls = []
    monkeypatch.setattr(native.httpx, "AsyncClient", SevenDayWindowClient)

    result = await native.SnapchatNativeDataSync(
        _db(),
        now=lambda: NOW,
    ).run(
        "owner-1",
        native.SnapchatNativeSyncInput(
            from_date="2026-07-01",
            to_date="2026-07-30",
        ),
    )

    stats_calls = [
        kwargs["params"]
        for url, kwargs in SevenDayWindowClient.calls
        if urlsplit(url).path.endswith("/stats")
    ]
    assert result["sync_status"] == "complete"
    assert result["provider_calls"] == 9
    assert [
        (params["start_time"], params["end_time"])
        for params in stats_calls
    ] == [
        ("2026-07-01T00:00:00+03:00", "2026-07-08T00:00:00+03:00"),
        ("2026-07-08T00:00:00+03:00", "2026-07-15T00:00:00+03:00"),
        ("2026-07-15T00:00:00+03:00", "2026-07-22T00:00:00+03:00"),
        ("2026-07-22T00:00:00+03:00", "2026-07-29T00:00:00+03:00"),
        ("2026-07-29T00:00:00+03:00", "2026-07-31T00:00:00+03:00"),
    ]


@pytest.mark.asyncio
async def test_executor_audits_native_provenance_and_safe_contract(monkeypatch):
    _configure(monkeypatch)
    ProviderClient.omit_purchase_for_second_campaign = False
    monkeypatch.setattr(native.httpx, "AsyncClient", ProviderClient)
    db = _db()
    result = await native.execute_snapchat_native_sync(
        db, "owner-1",
        native.SnapchatNativeSyncInput(from_date="2026-07-29", to_date="2026-07-29"),
        now=lambda: NOW,
        parent_run_id="parent-run-1",
    )
    SnapchatAnalyticsSyncResponse.model_validate(result)
    assert result["status"] == "complete"
    assert result["source_only"] is True
    run = db.rows["mezan_integration_sync_runs_v2"][0]
    assert run["parent_run_id"] == "parent-run-1"
    assert run["worker_started_at"] == NOW.isoformat()
    assert run["worker_heartbeat_at"] == NOW.isoformat()
    assert run["summary"]["legacy_collection_read"] is False
    assert run["summary"]["legacy_collection_write"] is False
    assert run["summary"]["campaign_write_reached"] is False
    integration = db.rows["mezan_integrations_v2"][0]
    assert integration["connection_provenance"] == "api_connection"
    assert integration["source_mode"] == common.SNAPCHAT_NATIVE_SYNC_SOURCE_MODE


@pytest.mark.asyncio
async def test_401_marks_reauth_and_writes_no_native_facts(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(native.httpx, "AsyncClient", UnauthorizedClient)
    db = _db()
    with pytest.raises(native.SnapchatNativeSyncError) as exc:
        await native.execute_snapchat_native_sync(
            db, "owner-1", native.SnapchatNativeSyncInput(days=1), now=lambda: NOW
        )
    assert exc.value.code == "snapchat_needs_reauth"
    assert db.rows.get("mezan_snapchat_entities_v2", []) == []
    assert db.rows.get("mezan_snapchat_performance_daily_v2", []) == []
    assert db.rows["mezan_integrations_v2"][0]["connection_status"] == "needs_reauth"


def test_native_action_requires_proven_api_connection(monkeypatch):
    _configure(monkeypatch)
    install_snapchat_native_catalog()
    install_snapchat_connection_actions()
    install_snapchat_native_data_actions()
    from integrations_control_center import service as service_module
    definition = PROVIDER_BY_ID["snapchat_ads"]
    enabled = service_module._actions(definition, {
        "connection_status": "connected", "connection_provenance": "api_connection",
        "accounts": [{"external_account_id": "account-1"}],
    })
    assert enabled["sync_data"]["enabled"] is True
    legacy = service_module._actions(definition, {
        "connection_status": "connected", "connection_provenance": "legacy_integration",
        "accounts": [{"external_account_id": "account-1"}],
    })
    assert legacy["sync_data"]["enabled"] is False


def test_native_route_has_exact_sync_contract(monkeypatch):
    _configure(monkeypatch)
    from fastapi import APIRouter, HTTPException
    router = APIRouter(prefix="/integrations-v2")
    async def current_user():
        return {"id": "employee-1", "role": "admin"}
    def require_owner(user):
        if user.get("role") != "owner":
            raise HTTPException(status_code=403, detail={"code": "owner_only"})
        return user
    attach_snapchat_native_data_routes(router, _db(), current_user, require_owner)
    route = next(row for row in router.routes if row.name == "sync_snapchat_native_data")
    assert route.path == "/integrations-v2/snapchat_ads/sync"


class _RateLimitClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def get(self, url, *, headers, params):
        self.calls.append({"url": url, "headers": headers, "params": params})
        return self.responses.pop(0)


@pytest.mark.asyncio
async def test_get_json_paces_and_retries_429_without_changing_payload(monkeypatch):
    sleeps = []

    async def no_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(common.asyncio, "sleep", no_sleep)
    client = _RateLimitClient([
        FakeResponse(
            {"error": {"code": "rate_limited"}},
            429,
            headers={"Retry-After": "0.5"},
        ),
        FakeResponse({"request_status": "SUCCESS", "value": 7}),
    ])
    context = common.SnapchatSyncContext(object(), "owner-1")

    payload = await context.get_json(
        client,
        "https://adsapi.snapchat.com/v1/adaccounts/account-1/stats",
        headers={"Authorization": "Bearer token"},
        params={"granularity": "HOUR"},
    )

    assert payload == {"request_status": "SUCCESS", "value": 7}
    assert context.provider_calls == 2
    assert len(client.calls) == 2
    assert any(delay == 0.5 for delay in sleeps)


@pytest.mark.asyncio
async def test_exhausted_429_is_retryable_and_never_leaks_provider_secret(
    monkeypatch,
):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(common.asyncio, "sleep", no_sleep)
    secret = "Bearer provider-secret-must-not-leak"
    client = _RateLimitClient([
        FakeResponse(
            {"error": {"code": "rate_limited", "message": secret}},
            429,
        )
        for _ in range(common.SNAPCHAT_HTTP_429_MAX_RETRIES + 1)
    ])
    context = common.SnapchatSyncContext(object(), "owner-1")

    with pytest.raises(common.SnapchatNativeSyncError) as raised:
        await context.get_json(
            client,
            "https://adsapi.snapchat.com/v1/adaccounts/account-1/stats",
            headers={"Authorization": "Bearer token"},
            params=None,
        )

    error = raised.value
    assert error.code == "snapchat_provider_http_429"
    assert error.retryable is True
    assert context.provider_calls == common.SNAPCHAT_HTTP_429_MAX_RETRIES + 1
    assert secret not in error.message
    assert secret not in repr(error.result)


class _RefreshAwareClient:
    def __init__(self):
        self.authorization_headers = []

    async def get(self, _url, **kwargs):
        authorization = kwargs["headers"]["Authorization"]
        self.authorization_headers.append(authorization)
        if authorization == "Bearer stale-access":
            return FakeResponse(
                {"request_status": "FAILURE"},
                status_code=401,
            )
        assert authorization == "Bearer refreshed-access"
        return FakeResponse({
            "request_status": "SUCCESS",
            "value": 7,
        })


@pytest.mark.asyncio
async def test_refreshed_access_token_is_reused_across_request_headers(
    monkeypatch,
):
    client = _RefreshAwareClient()
    context = common.SnapchatSyncContext(object(), "owner-1")
    refresh_forces = []

    async def refresh_access_token(*, force_refresh=False):
        refresh_forces.append(force_refresh)
        return "refreshed-access"

    monkeypatch.setattr(context, "access_token", refresh_access_token)
    endpoint = "https://adsapi.snapchat.com/v1/adaccounts/account-1/stats"

    await context.get_json(
        client,
        endpoint,
        headers={"Authorization": "Bearer stale-access"},
    )
    await context.get_json(
        client,
        endpoint,
        headers={"Authorization": "Bearer stale-access"},
    )

    assert refresh_forces == [True]
    assert client.authorization_headers == [
        "Bearer stale-access",
        "Bearer refreshed-access",
        "Bearer refreshed-access",
    ]


# Captured-catalogue metadata is optional and never saved-inventory or money proof.
def _captured_catalog_packets(campaigns=1, squads=1):
    def packet(rows):
        return {"rows": rows, "coverage": {"status": "complete",
            "data_state": "confirmed_data" if rows else "confirmed_no_data",
            "expected_requests": 1, "completed_requests": 1, "rows_received": len(rows)}}
    parents = [{"ad_account_id": "account-1", "entity_type": "campaign", "external_id": f"campaign-{i}",
        "campaign_id": None, "ad_squad_id": None, "status": "ACTIVE", "raw": {"daily_budget_micro": 1000000}}
        for i in range(campaigns)]
    children = [{"ad_account_id": "account-1", "entity_type": "ad_squad", "external_id": f"squad-{i}",
        "campaign_id": "campaign-0", "ad_squad_id": None, "status": "ACTIVE", "raw": {"lifetime_budget_micro": 1000000}}
        for i in range(squads)]
    return {"campaign": packet(parents), "ad_squad": packet(children), "ad": packet([])}


def _assert_captured_catalog_limits(value):
    assert value["meaning"] == "captured_catalog_generation_only"
    for key in ("persisted_inventory_complete", "provider_atomicity_proven", "all_account_completeness_proven",
                "budget_ownership_complete", "authority_eligible"):
        assert value[key] is False
    assert value["committed_remaining_native"] is None
    assert value["reporting_lag_buffer_native"] is None
    assert "complete" not in value


async def _invoke_captured_catalog(monkeypatch, packets=None, *, api_failure=None, save_failure=None,
                                   overwrite=False, cancel_at=None):
    import asyncio
    from types import SimpleNamespace
    from snapchat_v2 import sync_pipeline as pipeline
    packets = packets if packets is not None else _captured_catalog_packets()
    events, stored = [], {}

    async def stage(*args, **kwargs):
        events.append(("stage", args[2]))

    async def save(db, **kwargs):
        kind = kwargs["entity_type"]
        events.append(("save", kind))
        if cancel_at == "save" and kind == "campaign":
            raise asyncio.CancelledError()
        if kind == save_failure:
            stored[kind] = "partially_written"
            raise RuntimeError("synthetic_save_failure")
        stored[kind] = kwargs["rows"]
        if overwrite and kind == "campaign":
            kwargs["rows"][0]["raw"]["daily_budget_micro"] = 9999999
            stored[kind] = [{"external_id": "other-run"}]
        return {"rows_received": len(kwargs["rows"]), "rows_saved": len(kwargs["rows"]), "rows_staled": 0}

    async def level(*args, **kwargs):
        events.append(("status", args[3]))

    class Client:
        async def fetch_entities(self, account_id, kind):
            assert account_id == "account-1"
            events.append(("fetch", kind))
            if cancel_at == "fetch" and kind == "campaign":
                raise asyncio.CancelledError()
            if kind == api_failure:
                raise ValueError("synthetic_api_failure")
            # No deepcopy before the product seam; poisoned input belongs to it.
            return packets[kind]

    monkeypatch.setattr(pipeline, "update_sync_stage", stage)
    monkeypatch.setattr(pipeline, "sync_entities", save)
    monkeypatch.setattr(pipeline, "set_level_status", level)
    worker = SimpleNamespace(db=stored, now=lambda: NOW)
    result = await pipeline.SnapchatV2SyncPipeline._sync_identities(worker, Client(),
        user_id="owner-1", account_id="account-1", sync_run_id="run-1")
    return result, events, stored


@pytest.mark.asyncio
async def test_captured_catalog_preserves_original_sequence_and_non_authority(monkeypatch):
    (summary, errors), events, _ = await _invoke_captured_catalog(monkeypatch)
    assert not errors
    assert [event for event in events if event[0] in {"fetch", "save"}] == [
        ("fetch", "campaign"), ("save", "campaign"), ("fetch", "ad_squad"),
        ("save", "ad_squad"), ("fetch", "ad"), ("save", "ad")]
    assert summary["campaign"]["rows_saved"] == summary["ad_squad"]["rows_saved"] == 1
    value = summary["captured_catalog_generation"]
    _assert_captured_catalog_limits(value)
    assert value["api_capture"]["status"] == "captured"
    assert value["scope"] == {"user_id": "owner-1", "ad_account_id": "account-1",
        "sync_run_id": "run-1", "required_entity_types": ["campaign", "ad_squad"]}
    assert value["hierarchy_structure_status"] == "validated"
    assert len(value["api_capture"]["generation_digest"]) == 64


@pytest.mark.asyncio
async def test_captured_catalog_separates_capture_from_partial_persistence(monkeypatch):
    (summary, errors), _, stored = await _invoke_captured_catalog(monkeypatch, save_failure="campaign")
    assert stored["campaign"] == "partially_written" and errors[0]["level"] == "campaign"
    assert summary["campaign"] == {"rows_saved": 0,
        "coverage": {"status": "incomplete", "data_state": "unknown_incomplete"}}
    value = summary["captured_catalog_generation"]
    _assert_captured_catalog_limits(value)
    assert value["api_capture"]["entity_types"]["campaign"]["status"] == "captured"
    assert value["persistence"]["entity_types"]["campaign"]["status"] == "failed"


@pytest.mark.asyncio
async def test_captured_catalog_digest_is_frozen_before_that_response_save(monkeypatch):
    (normal, _), _, _ = await _invoke_captured_catalog(monkeypatch)
    (changed, _), _, stored = await _invoke_captured_catalog(monkeypatch, overwrite=True)
    assert stored["campaign"] == [{"external_id": "other-run"}]
    assert normal["captured_catalog_generation"]["api_capture"]["generation_digest"] == changed["captured_catalog_generation"]["api_capture"]["generation_digest"]
    assert changed["captured_catalog_generation"]["persisted_inventory_complete"] is False


@pytest.mark.asyncio
async def test_captured_catalog_later_api_failure_cannot_publish_positive_prefix(monkeypatch):
    (summary, errors), _, _ = await _invoke_captured_catalog(monkeypatch, api_failure="ad_squad")
    assert errors[0]["level"] == "ad_squad"
    value = summary["captured_catalog_generation"]
    _assert_captured_catalog_limits(value)
    assert value["api_capture"]["status"] == "partial"
    assert value["api_capture"]["generation_digest"] is None
    assert value["api_capture"]["entity_types"]["campaign"]["canonical_digest"] is not None
    assert value["api_capture"]["entity_types"]["ad_squad"]["row_count"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at", ["fetch", "save"])
async def test_captured_catalog_keeps_original_cancellation(monkeypatch, cancel_at):
    import asyncio
    with pytest.raises(asyncio.CancelledError):
        await _invoke_captured_catalog(monkeypatch, cancel_at=cancel_at)


@pytest.mark.parametrize("case", ["empty", "missing_coverage", "wrong_count", "boolean_count",
    "duplicate", "orphan", "account", "run", "malformed", "campaign_with_squad", "overflow"])
def test_captured_catalog_complete_empty_and_invalid_generation_boundaries(case):
    from snapchat_v2 import sync_pipeline as pipeline
    packets = _captured_catalog_packets(0, 0) if case == "empty" else _captured_catalog_packets()
    if case == "missing_coverage":
        packets["campaign"].pop("coverage")
    elif case == "wrong_count":
        packets["campaign"]["coverage"]["rows_received"] = 2
    elif case == "boolean_count":
        packets["campaign"]["coverage"]["expected_requests"] = True
    elif case == "duplicate":
        packets["campaign"]["rows"].append(packets["campaign"]["rows"][0])
        packets["campaign"]["coverage"]["rows_received"] = 2
    elif case == "orphan":
        packets["ad_squad"]["rows"][0]["campaign_id"] = "missing-parent"
    elif case == "account":
        packets["campaign"]["rows"][0]["ad_account_id"] = "other-account"
    elif case == "run":
        packets["campaign"]["sync_run_id"] = "other-run"
    elif case == "malformed":
        packets["campaign"]["rows"][0] = None
    elif case == "campaign_with_squad":
        packets["campaign"]["rows"][0]["ad_squad_id"] = "unexpected-child"
    elif case == "overflow":
        packets = _captured_catalog_packets(500, 1)
    capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", "run-1")
    for kind in ("campaign", "ad_squad"):
        capture.capture(kind, packets[kind])
    value = capture.snapshot()
    _assert_captured_catalog_limits(value)
    if case == "empty":
        assert value["api_capture"]["status"] == "captured"
        assert all(part["row_count"] == 0 for part in value["api_capture"]["entity_types"].values())
    else:
        assert value["api_capture"]["status"] != "captured"
        assert value["api_capture"]["generation_digest"] is None


@pytest.mark.parametrize("bad", ["large", "nan", "inf", "nested", "opaque", "bool"])
def test_captured_catalog_rejects_input_before_copy_or_serialization(monkeypatch, bad):
    from snapchat_v2 import sync_pipeline as pipeline

    class Poison:
        def __deepcopy__(self, memo):
            raise AssertionError("Optional capture must not copy arbitrary input")
        def __repr__(self):
            raise AssertionError("Optional capture must not stringify arbitrary input")

    packet = _captured_catalog_packets()["campaign"]
    raw = packet["rows"][0]["raw"]
    raw["daily_budget_micro"] = {"large": "1" * 131073, "nan": float("nan"), "inf": float("inf"),
        "nested": {"nested": [0]}, "opaque": Poison(), "bool": True}[bad]
    capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", "run-1")
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Canonical serializer reached malformed input")
    with monkeypatch.context() as scoped:
        scoped.setattr(pipeline.json, "dumps", forbidden)
        capture.capture("campaign", packet)
    assert not calls
    assert capture.snapshot()["api_capture"]["generation_digest"] is None


def test_captured_catalog_ignores_unselected_extras_and_binds_missing_zero_and_run():
    from snapchat_v2 import sync_pipeline as pipeline
    def result(packets, run="run-1"):
        capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", run)
        for kind in ("campaign", "ad_squad"):
            capture.capture(kind, packets[kind])
        return capture.snapshot()
    packets = _captured_catalog_packets()
    baseline = result(packets)
    packets["campaign"]["rows"][0]["ignored_provider_extra"] = object()
    assert baseline == result(packets)
    assert baseline["api_capture"]["generation_digest"] != result(packets, "run-2")["api_capture"]["generation_digest"]
    packets["campaign"]["rows"][0]["raw"].pop("daily_budget_micro")
    missing = result(packets)["api_capture"]["generation_digest"]
    packets["campaign"]["rows"][0]["raw"]["daily_budget_micro"] = 0
    assert result(packets)["api_capture"]["generation_digest"] != missing


def test_captured_catalog_bounded_maximum_rows_and_output():
    import json
    from snapchat_v2 import sync_pipeline as pipeline
    capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", "run-1")
    packets = _captured_catalog_packets(250, 250)
    for kind in ("campaign", "ad_squad"):
        capture.capture(kind, packets[kind])
    value = capture.snapshot()
    assert value["api_capture"]["status"] == "captured"
    assert len(json.dumps(value).encode()) <= 65536


@pytest.mark.parametrize("field", ["entity_type", "campaign_id", "ad_squad_id", "status"])
def test_captured_catalog_checks_identity_types_before_equality(field):
    from snapchat_v2 import sync_pipeline as pipeline
    class PoisonEquality:
        def __eq__(self, other):
            raise AssertionError("Unvalidated input equality was evaluated")
    packet = _captured_catalog_packets()["campaign"]
    packet["rows"][0][field] = PoisonEquality()
    capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", "run-1")
    capture.capture("campaign", packet)
    assert capture.snapshot()["api_capture"]["status"] == "invalid"


@pytest.mark.parametrize("boundary", ["canonical_bytes", "nodes"])
def test_captured_catalog_checks_cumulative_input_budget_before_serialization(monkeypatch, boundary):
    from snapchat_v2 import sync_pipeline as pipeline
    packet = _captured_catalog_packets(500, 0)["campaign"]
    if boundary == "canonical_bytes":
        for index, row in enumerate(packet["rows"]):
            row["external_id"] = (f"campaign-{index}-" + "x" * 128)[:128]
            row["status"] = "S" * 128
            row["raw"] = {key: "1" * 128 for key in pipeline._CapturedCatalogGeneration.RAW_FIELDS}
    else:
        monkeypatch.setattr(pipeline._CapturedCatalogGeneration, "MAX_NODES", 100)
    capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", "run-1")
    def forbidden(*args, **kwargs):
        raise AssertionError("Serializer reached an over-budget input")
    with monkeypatch.context() as scoped:
        scoped.setattr(pipeline.json, "dumps", forbidden)
        capture.capture("campaign", packet)
    assert capture.snapshot()["api_capture"]["status"] == "capacity_unavailable"


@pytest.mark.asyncio
async def test_captured_catalog_optional_unavailable_does_not_prevent_original_saves(monkeypatch):
    from snapchat_v2 import sync_pipeline as pipeline
    packets = _captured_catalog_packets()
    packets["campaign"]["rows"][0]["raw"]["daily_budget_micro"] = float("nan")
    original = pipeline.json.dumps
    def guarded(value, *args, **kwargs):
        assert not (type(value) is dict and "rows" in value), "Invalid generation was serialized"
        return original(value, *args, **kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(pipeline.json, "dumps", guarded)
        (summary, errors), events, _ = await _invoke_captured_catalog(scoped, packets)
    assert not errors and summary["campaign"]["rows_saved"] == 1
    assert [e[1] for e in events if e[0] == "save"] == ["campaign", "ad_squad", "ad"]
    assert summary["captured_catalog_generation"]["api_capture"]["status"] == "invalid"


@pytest.mark.parametrize("text", ['"\\', "\x7f", "é", "😀"])
def test_captured_catalog_json_string_escape_budget_matches_canonical_output(text):
    from snapchat_v2 import sync_pipeline as pipeline
    packets = _captured_catalog_packets()
    packets["campaign"]["rows"][0]["raw"]["start_time"] = text * 8
    capture = pipeline._CapturedCatalogGeneration("owner-1", "account-1", "run-1")
    for kind in ("campaign", "ad_squad"):
        capture.capture(kind, packets[kind])
    assert capture.snapshot()["api_capture"]["status"] == "captured"


@pytest.mark.asyncio
async def test_captured_catalog_output_capacity_keeps_original_save_results(monkeypatch):
    from snapchat_v2 import sync_pipeline as pipeline
    monkeypatch.setattr(pipeline._CapturedCatalogGeneration, "MAX_OUTPUT_BYTES", 1)
    (summary, errors), events, _ = await _invoke_captured_catalog(monkeypatch)
    assert not errors and summary["campaign"]["rows_saved"] == 1
    assert len([event for event in events if event[0] == "save"]) == 3
    value = summary["captured_catalog_generation"]
    _assert_captured_catalog_limits(value)
    assert value["api_capture"]["status"] == "capacity_unavailable"
    assert value["api_capture"]["generation_digest"] is None


@pytest.mark.asyncio
async def test_captured_catalog_serialization_failure_is_optional(monkeypatch):
    from snapchat_v2 import sync_pipeline as pipeline
    original = pipeline.json.dumps
    def failed_packet(value, *args, **kwargs):
        if type(value) is dict and "rows" in value:
            raise TypeError("synthetic serialization failure")
        return original(value, *args, **kwargs)
    monkeypatch.setattr(pipeline.json, "dumps", failed_packet)
    (summary, errors), events, _ = await _invoke_captured_catalog(monkeypatch)
    assert not errors and summary["campaign"]["rows_saved"] == 1
    assert len([event for event in events if event[0] == "save"]) == 3
    assert summary["captured_catalog_generation"]["api_capture"]["status"] == "invalid"


@pytest.mark.asyncio
async def test_captured_catalog_metadata_does_not_change_original_empty_hierarchy_proof(monkeypatch):
    from snapchat_v2.empty_hierarchy import empty_hierarchy_proof
    packets = _captured_catalog_packets(0, 0)
    (summary, errors), _, _ = await _invoke_captured_catalog(monkeypatch, packets)
    assert not errors
    account = {"ad_account_id": "account-1", "currency": "SAR", "timezone": "Asia/Riyadh"}
    old = {kind: summary[kind] for kind in ("campaign", "ad_squad", "ad")}
    before = empty_hierarchy_proof(account, [NOW.date()], "conversion", packets["campaign"], old)
    after = empty_hierarchy_proof(account, [NOW.date()], "conversion", packets["campaign"], summary)
    assert before is not None and before == after


@pytest.mark.asyncio
@pytest.mark.parametrize("capture_status", ["captured", "invalid", "capacity_unavailable"])
async def test_captured_catalog_status_is_not_a_fourth_sync_entity(capture_status):
    from snapchat_v2.sync_runs import LEVEL_STATUS_FIELDS, SNAPCHAT_SYNC_RUNS_COLLECTION, complete_sync_run
    class RunCollection:
        update = None
        async def find_one(self, query, projection):
            return {field: "complete" for field in LEVEL_STATUS_FIELDS.values()}
        async def update_one(self, query, update):
            self.update = update
    collection = RunCollection()
    summary = {"identity": {"captured_catalog_generation": {"api_capture": {"status": capture_status}}}}
    await complete_sync_run({SNAPCHAT_SYNC_RUNS_COLLECTION: collection}, "run-1", summary=summary, now=lambda: NOW)
    assert collection.update["$set"]["status"] == "complete"
    assert collection.update["$set"]["summary"] == summary
