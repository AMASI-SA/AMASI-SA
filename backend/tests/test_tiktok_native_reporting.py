from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from integrations_control_center import tiktok_native_reporting as reporting
from integrations_control_center import tiktok_native_reporting_routes as routes


class FakeResult:
    def __init__(self, modified_count=1):
        self.modified_count = modified_count


def _matches(row, query):
    for key, expected in query.items():
        actual = row.get(key)
        if isinstance(expected, dict):
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$gt" in expected and not (actual is not None and actual > expected["$gt"]):
                return False
            continue
        if actual != expected:
            return False
    return True


class FakeCursor:
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    def sort(self, key, direction=1):
        reverse = direction < 0
        self.rows.sort(key=lambda row: str(row.get(key) or ""), reverse=reverse)
        return self

    def limit(self, size):
        self.rows = self.rows[:size]
        return self

    async def to_list(self, length=None):
        return deepcopy(self.rows[:length] if length else self.rows)


class FakeCollection:
    def __init__(self, name, db):
        self.name = name
        self.db = db

    @property
    def rows(self):
        return self.db.rows.setdefault(self.name, [])

    async def create_index(self, *args, **kwargs):
        self.db.indexes.append((self.name, deepcopy(args), deepcopy(kwargs)))
        return kwargs.get("name")

    async def insert_one(self, document):
        self.rows.append(deepcopy(document))
        self.db.writes.append((self.name, "insert_one", deepcopy(document)))
        return object()

    async def insert_many(self, documents):
        docs = deepcopy(list(documents))
        self.rows.extend(docs)
        self.db.writes.append((self.name, "insert_many", docs))
        return object()

    async def find_one(self, query, projection=None, sort=None):
        rows = [row for row in self.rows if _matches(row, query)]
        if sort:
            for key, direction in reversed(sort):
                rows.sort(
                    key=lambda row: str(row.get(key) or ""),
                    reverse=direction < 0,
                )
        return deepcopy(rows[0]) if rows else None

    def find(self, query, projection=None):
        return FakeCursor([row for row in self.rows if _matches(row, query)])

    async def update_one(self, query, update, upsert=False):
        target = next((row for row in self.rows if _matches(row, query)), None)
        if target is None and upsert:
            target = {
                key: deepcopy(value)
                for key, value in query.items()
                if not isinstance(value, dict)
            }
            target.update(deepcopy(update.get("$setOnInsert") or {}))
            self.rows.append(target)
        if target is not None:
            target.update(deepcopy(update.get("$set") or {}))
        self.db.writes.append(
            (
                self.name,
                "update_one",
                {"query": deepcopy(query), "update": deepcopy(update)},
            )
        )
        return FakeResult(1 if target is not None else 0)


class FakeDB:
    def __init__(self):
        self.rows = {}
        self.writes = []
        self.indexes = []

    def __getitem__(self, name):
        return FakeCollection(name, self)

    def __getattr__(self, name):
        return FakeCollection(name, self)


class FakeResponse:
    status_code = 200

    def json(self):
        return {
            "code": 0,
            "message": "OK",
            "request_id": "tt-request-1",
            "data": {
                "page_info": {"page": 1, "total_page": 1, "total_number": 1},
                "list": [
                    {
                        "dimensions": {"advertiser_id": "700000000001"},
                        "metrics": {
                            "spend": "100.223069",
                            "impressions": "12000",
                            "clicks": "420",
                            "conversion": "18",
                        },
                    }
                ]
            },
        }


class FakeHttpClient:
    calls = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        type(self).calls.append((url, deepcopy(kwargs)))
        return FakeResponse()


class FakeBackgroundTasks:
    def __init__(self):
        self.tasks = []

    def add_task(self, func, *args, **kwargs):
        self.tasks.append((func, args, kwargs))


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("TIKTOK_MARKETING_APP_ID", "app-123")
    monkeypatch.setenv("TIKTOK_MARKETING_APP_SECRET", "secret-456")
    monkeypatch.setenv("TIKTOK_TOKEN_ENC_KEY", "test-key")
    monkeypatch.setenv("JWT_SECRET", "state-secret")
    monkeypatch.setenv(
        "TIKTOK_MARKETING_REDIRECT_URI",
        "https://mezansalla.com/api/integrations-v2/tiktok/callback",
    )
    monkeypatch.setenv("TIKTOK_NATIVE_REPORTING_SYNC_ENABLED", "true")
    monkeypatch.setenv("TIKTOK_USD_TO_SAR_RATE", "3.75")

    async def authorized_fixture(db, owner, token, observed_at):
        return {"status": "complete", "authorized_accounts": 1,
                "account_ids": ["700000000001"]}

    # Existing reporting tests isolate the reporting API; dynamic advertiser
    # discovery is independently tested in test_tiktok_multi_advertiser.py.
    monkeypatch.setattr(reporting, "refresh_tiktok_authorized_accounts", authorized_fixture)


@pytest.mark.asyncio
async def test_native_reporting_persists_only_source_rows(configured, monkeypatch):
    db = FakeDB()
    db.rows["mezan_tiktok_oauth_credentials_v2"] = [
        {
            "user_id": "owner-1",
            "provider": "tiktok_ads",
            "access_token_ciphertext": b"encrypted-token",
        }
    ]
    db.rows["mezan_integration_accounts_v2"] = [
        {
            "user_id": "owner-1",
            "provider": "tiktok_ads",
            "external_account_id": "700000000001",
            "ad_account_id": "700000000001",
            "display_name": "Amasi TikTok",
            "currency": "USD",
            "timezone": "Asia/Riyadh",
            "connection_status": "connected",
            "connection_provenance": "api_connection",
        }
    ]
    monkeypatch.setattr(reporting, "decrypt_tiktok_token", lambda value: "token")
    monkeypatch.setattr(reporting.httpx, "AsyncClient", FakeHttpClient)
    FakeHttpClient.calls = []

    result = await reporting.run_tiktok_reporting_sync(
        db,
        "owner-1",
        reporting.TikTokReportingSyncInput(days=1),
        now=lambda: datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc),
    )

    assert result["status"] == "complete"
    assert result["accounts_attempted"] == 1
    assert result["accounts_complete"] == 1
    assert result["rows_saved"] == 1
    assert result["source_only"] is True
    assert result["provider_write_reached"] is False
    assert result["campaign_write_reached"] is False
    assert result["accounting_write_reached"] is False
    assert result["qoyod_write_reached"] is False

    row = db.rows[reporting.TIKTOK_REPORTING_COLLECTION][0]
    assert row["date"] == "2026-07-30"
    assert row["spend_native"] == pytest.approx(100.223069)
    assert row["spend_sar"] == 375.84
    assert row["impressions"] == 12000
    assert row["clicks"] == 420
    assert row["conversions"] == 18
    assert row["accounting_eligible"] is False
    assert row["source_only"] is True

    written_collections = {name for name, _, _ in db.writes}
    assert "tiktok_ads_daily" not in written_collections
    assert "ads_daily" not in written_collections
    assert "general_ledger" not in written_collections
    assert "qoyod_invoices" not in written_collections
    assert reporting.TIKTOK_REPORTING_COLLECTION in written_collections
    assert FakeHttpClient.calls[0][1]["headers"] == {"Access-Token": "token"}


@pytest.mark.asyncio
async def test_reporting_fails_closed_when_safety_flag_is_off(configured, monkeypatch):
    monkeypatch.setenv("TIKTOK_NATIVE_REPORTING_SYNC_ENABLED", "false")
    with pytest.raises(reporting.TikTokReportingError) as exc_info:
        await reporting.run_tiktok_reporting_sync(
            FakeDB(),
            "owner-1",
            reporting.TikTokReportingSyncInput(days=1),
        )
    assert exc_info.value.code == "tiktok_reporting_disabled"
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_async_job_persists_terminal_result(configured, monkeypatch):
    db = FakeDB()
    background = FakeBackgroundTasks()

    async def fake_sync(db_value, user_id, payload):
        assert db_value is db
        assert user_id == "owner-1"
        assert payload.days == 7
        return {
            "provider": "tiktok_ads",
            "status": "complete",
            "date_from": "2026-07-24",
            "date_to": "2026-07-30",
            "accounts_attempted": 1,
            "accounts_complete": 1,
            "rows_saved": 7,
            "errors_count": 0,
            "source_only": True,
            "provider_write_reached": False,
            "campaign_write_reached": False,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        }

    monkeypatch.setattr(routes, "run_tiktok_reporting_sync", fake_sync)
    result = await routes.start_tiktok_reporting_job(
        db,
        "owner-1",
        reporting.TikTokReportingSyncInput(days=7),
        background,
    )
    assert result["status"] == "queued"
    assert result["source_only"] is True
    assert len(background.tasks) == 1

    func, args, kwargs = background.tasks[0]
    await func(*args, **kwargs)
    run = db.rows["mezan_integration_sync_runs_v2"][0]
    assert run["status"] == "complete"
    assert run["summary"]["rows_saved"] == 7
    assert run["summary"]["accounting_write_reached"] is False
    assert run["summary"]["qoyod_write_reached"] is False


@pytest.mark.asyncio
async def test_active_job_is_reused(configured):
    db = FakeDB()
    now = routes._iso()
    db.rows["mezan_integration_sync_runs_v2"] = [
        {
            "run_id": "existing-run",
            "user_id": "owner-1",
            "provider": "tiktok_ads",
            "run_type": routes.TIKTOK_REPORTING_RUN_TYPE,
            "status": "running",
            "created_at": now,
            "started_at": now,
            "finished_at": None,
            "summary": {"requested_days": 30},
            "error": None,
        }
    ]
    background = FakeBackgroundTasks()
    result = await routes.start_tiktok_reporting_job(
        db,
        "owner-1",
        reporting.TikTokReportingSyncInput(days=30),
        background,
    )
    assert result["run_id"] == "existing-run"
    assert result["status"] == "running"
    assert background.tasks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["empty", "explicit_zero", "missing_list", "wrong_identity"])
async def test_daily_proof_preview_distinguishes_native_evidence_without_writes(configured, monkeypatch, kind):
    db = FakeDB()
    owner, account = "owner-1", "700000000001"
    day = reporting.date(2026, 12, 1)
    db.rows["mezan_integration_accounts_v2"] = [{
        "user_id": owner, "provider": "tiktok_ads", "ad_account_id": account,
        "external_account_id": account, "currency": "SAR", "timezone": "Asia/Riyadh",
        "connection_status": "connected", "connection_provenance": "api_connection",
    }]
    db.rows[reporting.TIKTOK_REPORTING_COLLECTION] = [{
        "user_id": owner, "provider": "tiktok_ads", "ad_account_id": account,
        "date": day.isoformat(), "spend_native": 0, "spend_sar": 0,
        "empty_provider_row": True, "source_close_proof": {
            "complete": False, "provider_row_count": 0, "explicit_spend_present": False,
            "complete_response": False, "zero_confirmed": False, "spend_native": None,
        },
    }]
    db.rows["mezan_tiktok_oauth_credentials_v2"] = [{
        "user_id": owner, "provider": "tiktok_ads", "access_token_ciphertext": b"secret",
    }]
    payload = {"code": 0, "data": {"list": [], "page_info": {
        "page": 1, "total_page": 0, "total_number": 0},
        "total_metrics": {"spend": "0.00", "impressions": "0", "clicks": "0", "conversion": "0",
                          "secret": "never-return-this"},
    }}
    if kind == "missing_list":
        del payload["data"]["list"]
    elif kind in {"explicit_zero", "wrong_identity"}:
        payload["data"]["list"] = [{
            "dimensions": {"advertiser_id": account if kind == "explicit_zero" else "other"},
            "metrics": {"spend": "0.00"}}]
        payload["data"]["page_info"].update(total_page=1, total_number=1)

    class PreviewResponse:
        status_code = 200
        def json(self):
            return deepcopy(payload)

    calls = []
    async def get(client, url, **kwargs):
        calls.append((url, kwargs))
        return PreviewResponse()

    monkeypatch.setattr(reporting, "decrypt_tiktok_token", lambda value: "token-secret")
    monkeypatch.setattr(FakeHttpClient, "get", get)
    monkeypatch.setattr(reporting.httpx, "AsyncClient", FakeHttpClient)
    before = deepcopy(db.rows)
    result = await reporting.preview_tiktok_daily_evidence(db, owner, account, day,
        now=lambda: datetime(2026, 12, 1, 19, tzinfo=timezone.utc))
    assert len(calls) == 1
    assert calls[0][1]["params"]["enable_total_metrics"] == "true"
    assert calls[0][1]["params"]["start_date"] == calls[0][1]["params"]["end_date"] == day.isoformat()
    assert result["saved"]["empty_provider_row"] is True
    assert result["provider"]["total_metrics"]["spend"] == "0.00"
    assert result["provider"]["list_present"] is (kind != "missing_list")
    assert result["provider"]["row_identity_matches"] is (kind == "explicit_zero")
    assert result["provider"]["explicit_row_spend"] is (kind in {"explicit_zero", "wrong_identity"})
    assert result["posting_permitted"] is False
    assert result["accounting_write_reached"] is False
    assert "never-return-this" not in str(result)
    assert "token-secret" not in str(result)
    assert db.rows == before and db.writes == [] and db.indexes == []


@pytest.mark.asyncio
async def test_daily_proof_preview_rejects_unowned_account_before_provider_call(configured, monkeypatch):
    async def accounts(db, owner):
        return [{"ad_account_id": "111"}]
    async def forbidden(*args, **kwargs):
        raise AssertionError("credential/provider call must not be reached")
    monkeypatch.setattr(reporting, "_accounts", accounts)
    monkeypatch.setattr(reporting, "_credential", forbidden)
    with pytest.raises(reporting.TikTokReportingError) as exc:
        await reporting.preview_tiktok_daily_evidence(FakeDB(), "owner-1", "222",
                                                     reporting.date(2026, 12, 1))
    assert exc.value.status_code == 404


# Aggregate observations must never become ledger day-close evidence.
def aggregate_payload():
    return {"code": 0, "request_id": "native-aggregate-request", "data": {
        "list": [], "page_info": {"page": 1, "page_size": 10,
                                  "total_page": 0, "total_number": 0},
        "total_metrics": {"spend": "0.00", "impressions": "0",
                          "clicks": "0", "conversion": "0"},
    }}


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [None, "missing_list", "missing_total", "positive_spend",
    "positive_activity", "missing_metric", "boolean_metric", "nan", "more_pages",
    "missing_page", "wrong_page", "foreign_aggregate", "missing_code", "bool_code"])
async def test_empty_aggregate_requires_exact_explicit_success_and_totals(damage):
    from datetime import date
    from integrations_control_center.tiktok_reporting_zero_observation import daily_report_params

    payload = aggregate_payload()
    data = payload["data"]
    if damage == "missing_list":
        data.pop("list")
    elif damage == "missing_total":
        data.pop("total_metrics")
    elif damage in {"positive_spend", "positive_activity", "boolean_metric", "nan"}:
        field, value = {
            "positive_spend": ("spend", "1.25"), "positive_activity": ("clicks", "1"),
            "boolean_metric": ("spend", False), "nan": ("spend", "NaN"),
        }[damage]
        data["total_metrics"][field] = value
    elif damage == "missing_metric":
        data["total_metrics"].pop("conversion")
    elif damage == "more_pages":
        data["page_info"]["total_page"] = 2
    elif damage == "missing_page":
        data.pop("page_info")
    elif damage == "wrong_page":
        data["page_info"]["page"] = 2
    elif damage == "foreign_aggregate":
        data["total_metrics"]["advertiser_id"] = "999"
    elif damage == "missing_code":
        payload.pop("code")
    elif damage == "bool_code":
        payload["code"] = False

    class Response:
        status_code = 200
        def json(self):
            return deepcopy(payload)

    class Client:
        async def get(self, url, **kwargs):
            assert kwargs["params"] == daily_report_params("700000000001", date(2026, 12, 2))
            return Response()

    result = await reporting._fetch_day(Client(), "token",
        {"ad_account_id": "700000000001"}, date(2026, 12, 2))
    assert (result["zero_aggregate_evidence"] is not None) is (damage is None)
    assert result["close_evidence"]["provider_row_count"] == 0
    assert result["close_evidence"]["complete_response"] is False


@pytest.mark.asyncio
async def test_native_sync_accepts_only_reporting_zero_and_keeps_financial_proof_incomplete(configured, monkeypatch):
    from dashboard_tiktok_coverage import verified_tiktok_reporting_rows
    db = FakeDB()
    account = "700000000001"
    db.rows["mezan_tiktok_oauth_credentials_v2"] = [{
        "user_id": "owner-1", "provider": "tiktok_ads", "access_token_ciphertext": b"encrypted"}]
    db.rows["mezan_integration_accounts_v2"] = [{
        "user_id": "owner-1", "provider": "tiktok_ads", "external_account_id": account,
        "ad_account_id": account, "currency": "SAR", "timezone": "Asia/Riyadh",
        "connection_status": "connected", "connection_provenance": "api_connection"}]

    class Response:
        status_code = 200
        def json(self):
            return aggregate_payload()

    class Client(FakeHttpClient):
        async def get(self, url, **kwargs):
            assert kwargs["params"]["enable_total_metrics"] == "true"
            return Response()

    monkeypatch.setattr(reporting, "decrypt_tiktok_token", lambda value: "token")
    monkeypatch.setattr(reporting.httpx, "AsyncClient", Client)
    result = await reporting.run_tiktok_reporting_sync(
        db, "owner-1", reporting.TikTokReportingSyncInput(days=1),
        now=lambda: datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc))
    row = db.rows[reporting.TIKTOK_REPORTING_COLLECTION][0]
    assert result["status"] == "complete"
    assert row["empty_provider_row"] is True
    assert row["source_close_proof"]["complete"] is False
    assert row["source_close_proof"]["zero_confirmed"] is False
    assert row["reporting_zero_observation"]["day_close_proven"] is False
    assert row["accounting_eligible"] is False
    coverage, selected = verified_tiktok_reporting_rows(
        [account], "2026-12-02", "2026-12-02", [row])
    assert coverage["coverage_complete"] is True and selected == [row]
    assert not result["accounting_write_reached"] and not result["qoyod_write_reached"]
