from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import inspect
import logging

from fastapi import APIRouter
import pytest

from integrations_control_center import snapchat_ad_performance as ad_performance
from integrations_control_center import ads_auto_sync_scheduler as scheduler
from integrations_control_center import snapchat_account_selection as selection
from integrations_control_center import snapchat_adsquad_performance as adsquad_performance
from integrations_control_center import snapchat_native_performance_sync as performance


def _matches(row, query):
    for key, expected in query.items():
        if key == "$or":
            if not any(_matches(row, branch) for branch in expected):
                return False
            continue
        if key == "$and":
            if not all(_matches(row, branch) for branch in expected):
                return False
            continue
        actual = row
        exists = True
        for part in key.split("."):
            if not isinstance(actual, dict) or part not in actual:
                exists = False
                actual = None
                break
            actual = actual[part]
        if not isinstance(expected, dict):
            if actual != expected:
                return False
            continue
        for operator, operand in expected.items():
            if operator == "$in" and (not exists or actual not in operand):
                return False
            if operator == "$exists" and exists is not bool(operand):
                return False
            if operator == "$ne" and exists and actual == operand:
                return False
            if operator == "$gte" and (not exists or actual < operand):
                return False
            if operator == "$lte" and (not exists or actual > operand):
                return False
            if operator == "$gt" and (not exists or actual <= operand):
                return False
            if operator == "$lt" and (not exists or actual >= operand):
                return False
        if not expected:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    def sort(self, key, direction=None):
        fields = key if isinstance(key, list) else [(key, direction)]
        for field, order in reversed(fields):
            self.rows.sort(
                key=lambda row: row.get(field) or "",
                reverse=order < 0,
            )
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    async def to_list(self, length):
        return deepcopy(self.rows[:length])

    def __aiter__(self):
        async def iterate():
            for row in self.rows:
                yield deepcopy(row)

        return iterate()


class _Collection:
    def __init__(self, rows, *, name=None, calls=None, projections=None):
        self.rows = rows
        self.name = name
        self.calls = calls
        self.projections = projections

    async def find_one(self, query, projection=None, sort=None):
        if self.calls is not None:
            self.calls.append((self.name, "find_one", deepcopy(query)))
        if self.projections is not None:
            self.projections.append((self.name, "find_one", deepcopy(projection)))
        rows = [row for row in self.rows if _matches(row, query)]
        if sort:
            for key, direction in reversed(sort):
                rows.sort(
                    key=lambda row: row.get(key) or "",
                    reverse=direction < 0,
                )
        return deepcopy(rows[0]) if rows else None

    def find(self, query, projection=None):
        if self.calls is not None:
            self.calls.append((self.name, "find", deepcopy(query)))
        if self.projections is not None:
            self.projections.append((self.name, "find", deepcopy(projection)))
        return _Cursor([row for row in self.rows if _matches(row, query)])

    async def insert_one(self, document):
        self.rows.append(deepcopy(document))

    async def create_index(self, *_args, **kwargs):
        return kwargs.get("name") or "test_index"

    async def find_one_and_update(self, query, update, **kwargs):
        await self.update_one(query, update, upsert=bool(kwargs.get("upsert")))
        identity = update.get("$set") or {}
        row = next(
            (item for item in self.rows if all(item.get(key) == identity.get(key) for key in ("user_id", "provider", "owner_token"))),
            None,
        )
        return deepcopy(row) if row is not None else None
    async def update_one(self, query, update, upsert=False):
        row = next((item for item in self.rows if _matches(item, query)), None)
        inserted = row is None and upsert
        if row is None:
            if not upsert:
                return type("UpdateResult", (), {"matched_count": 0})()
            row = {
                key: deepcopy(value)
                for key, value in query.items()
                if not key.startswith("$") and not isinstance(value, dict)
            }
            self.rows.append(row)
        if inserted:
            row.update(deepcopy(update.get("$setOnInsert") or {}))
        row.update(deepcopy(update.get("$set") or {}))
        for key in (update.get("$unset") or {}):
            row.pop(key, None)
        return type("UpdateResult", (), {"matched_count": 0 if inserted else 1})()

    async def update_many(self, query, update):
        matched = 0
        for row in self.rows:
            if _matches(row, query):
                row.update(deepcopy(update.get("$set") or {}))
                for key in (update.get("$unset") or {}):
                    row.pop(key, None)
                matched += 1
        return type("UpdateResult", (), {"matched_count": matched})()

    async def count_documents(self, query):
        return sum(_matches(row, query) for row in self.rows)

    async def create_index(self, *args, **kwargs):
        return "test-index"


class _DB:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.projections = []

    def __getitem__(self, name):
        return _Collection(
            self.rows.setdefault(name, []),
            name=name,
            calls=self.calls,
            projections=self.projections,
        )

    def __getattr__(self, name):
        return self[name]


def test_defaults_to_enabled_five_minutes_and_two_days(monkeypatch):
    monkeypatch.delenv(scheduler.ENABLED_ENV, raising=False)
    monkeypatch.delenv(scheduler.INTERVAL_ENV, raising=False)
    monkeypatch.delenv(scheduler.ROLLING_DAYS_ENV, raising=False)

    assert scheduler.auto_sync_enabled() is True
    assert scheduler.interval_seconds() == 300
    assert scheduler.rolling_days() == 2


def test_interval_cannot_be_faster_than_five_minutes(monkeypatch):
    monkeypatch.setenv(scheduler.INTERVAL_ENV, "30")
    assert scheduler.interval_seconds() == 300

    monkeypatch.setenv(scheduler.INTERVAL_ENV, "900")
    assert scheduler.interval_seconds() == 900


def test_snapchat_account_refresh_timeout_is_bounded(monkeypatch):
    monkeypatch.delenv(
        scheduler.SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    assert scheduler.snapchat_account_refresh_timeout_seconds() == 600

    monkeypatch.setenv(
        scheduler.SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_ENV,
        "1",
    )
    assert scheduler.snapchat_account_refresh_timeout_seconds() == 60

    monkeypatch.setenv(
        scheduler.SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_ENV,
        "9999",
    )
    assert scheduler.snapchat_account_refresh_timeout_seconds() == 1200


@pytest.mark.asyncio
async def test_snapchat_account_refresh_timeout_fails_closed():
    async def wedged_refresh():
        await asyncio.Event().wait()

    with pytest.raises(scheduler.SnapchatNativeSyncError) as raised:
        await scheduler._await_snapchat_account_refresh(
            wedged_refresh(),
            timeout_seconds=0.01,
        )

    error = raised.value
    assert error.code == "snapchat_provider_refresh_timeout"
    assert error.status_code == 504
    assert error.retryable is True
    assert error.result == {
        "coverage": {
            "status": "incomplete",
            "data_state": "unknown_incomplete",
            "expected_requests": 1,
            "completed_requests": 0,
        }
    }


@pytest.mark.asyncio
async def test_stale_snapchat_run_is_failed_before_replacement():
    now = datetime(2026, 8, 23, 1, 30, tzinfo=timezone.utc)
    stale_started = now - scheduler.ACTIVE_JOB_TTL - timedelta(seconds=1)
    db = _DB({
        scheduler.RUNS_COLLECTION: [{
            "run_id": "stale-snap-run",
            "user_id": "owner-1",
            "provider": scheduler.SNAPCHAT_PROVIDER_ID,
            "run_type": scheduler.SNAP_RUN_TYPE,
            "status": "running",
            "started_at": stale_started.isoformat(),
            "finished_at": None,
        }]
    })

    active = await scheduler._active_run(
        db,
        user_id="owner-1",
        provider=scheduler.SNAPCHAT_PROVIDER_ID,
        now=now,
    )

    assert active is None
    recovered = db.rows[scheduler.RUNS_COLLECTION][0]
    assert recovered["status"] == "failed"
    assert recovered["finished_at"] == now.isoformat()
    assert recovered["error"] == {
        "code": "scheduled_sync_stale_job_recovered",
        "message": "A stale advertising refresh was released.",
        "retryable": True,
    }


@pytest.mark.asyncio
async def test_future_snapchat_run_is_failed_before_replacement():
    now = datetime(2026, 8, 23, 1, 30, tzinfo=timezone.utc)
    future_started = (
        now + scheduler.RUN_CLOCK_SKEW_TOLERANCE + timedelta(seconds=1)
    )
    db = _DB({
        scheduler.RUNS_COLLECTION: [{
            "run_id": "future-snap-run",
            "user_id": "owner-1",
            "provider": scheduler.SNAPCHAT_PROVIDER_ID,
            "run_type": scheduler.SNAP_RUN_TYPE,
            "status": "running",
            "started_at": future_started.isoformat(),
            "finished_at": None,
        }]
    })

    active = await scheduler._active_run(
        db,
        user_id="owner-1",
        provider=scheduler.SNAPCHAT_PROVIDER_ID,
        now=now,
    )

    assert active is None
    recovered = db.rows[scheduler.RUNS_COLLECTION][0]
    assert recovered["status"] == "failed"
    assert recovered["finished_at"] == now.isoformat()
    assert recovered["error"]["code"] == "scheduled_sync_stale_job_recovered"


def test_scheduler_can_be_disabled_explicitly(monkeypatch):
    monkeypatch.setenv(scheduler.ENABLED_ENV, "false")
    assert scheduler.auto_sync_enabled() is False


def test_exception_type_diagnostic_is_a_bounded_ascii_identifier():
    unsafe_error = type(
        "Unsafe-Type\nBearerSecretCanary",
        (RuntimeError,),
        {},
    )

    assert scheduler._safe_exception_type(RuntimeError()) == "RuntimeError"
    assert scheduler._safe_exception_type(unsafe_error()) == "Exception"


def test_failure_location_uses_only_the_deepest_scheduler_package_frame():
    secret = "Authorization: Bearer traceback-local-secret"

    class ExplodingRun(dict):
        def get(self, *_args, **_kwargs):
            local_payload_canary = secret
            raise RuntimeError(local_payload_canary)

    try:
        scheduler._safe_provider_run_status(ExplodingRun())
    except RuntimeError as exc:
        location = scheduler._safe_failure_location(exc)
        current = exc.__traceback__
        expected_line = None
        while current is not None:
            if current.tb_frame.f_code.co_name == "_safe_provider_run_status":
                expected_line = current.tb_lineno
            current = current.tb_next
    else:  # pragma: no cover - the test fixture always raises
        raise AssertionError("expected the synthetic scheduler failure")

    assert location.keys() == {
        "failure_module",
        "failure_function",
        "failure_line",
    }
    assert location["failure_module"] == (
        "integrations_control_center.ads_auto_sync_scheduler"
    )
    assert location["failure_function"] == "_safe_provider_run_status"
    assert expected_line is not None
    assert location["failure_line"] == expected_line
    assert secret not in repr(location)
    assert str(scheduler.__file__) not in repr(location)


@pytest.mark.parametrize(
    ("module", "function", "line"),
    [
        ("C:/private/integrations_control_center/scheduler.py", "refresh", 10),
        ("other_package.scheduler", "refresh", 10),
        ("integrations_control_center.scheduler", "refresh\nsecret", 10),
        ("integrations_control_center.scheduler", "refresh", True),
        ("integrations_control_center.scheduler", "refresh", 0),
        (
            "integrations_control_center.scheduler",
            "refresh",
            scheduler.SNAPCHAT_FAILURE_LINE_LIMIT + 1,
        ),
    ],
)
def test_failure_location_is_atomic_and_rejects_untrusted_values(
    module,
    function,
    line,
):
    assert scheduler._safe_failure_location_values(module, function, line) == {}


@pytest.mark.asyncio
async def test_decision_outcome_deferred_error_never_logs_exception_text(
    monkeypatch,
    caplog,
):
    from integrations_control_center import snapchat_decision_outcomes

    canaries = (
        "Authorization: Bearer outcome-evaluator-secret",
        "outcome-evaluator-local-payload",
        str(scheduler.__file__),
    )
    secret = " ".join(canaries)

    async def explode(*_args, **_kwargs):
        local_payload_canary = secret
        raise RuntimeError(local_payload_canary)

    monkeypatch.setattr(
        snapchat_decision_outcomes,
        "evaluate_due_ad_decisions",
        explode,
    )
    caplog.set_level(logging.ERROR, logger=scheduler.__name__)

    result = await scheduler._evaluate_snapchat_outcomes_after_sync(
        object(),
        "owner-outcome-evaluator",
        now=datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc),
    )

    assert result == {
        "status": "deferred",
        "retryable": True,
        "error_type": "RuntimeError",
    }
    assert "failure_stage=decision_outcomes_evaluation" in caplog.text
    assert "exception_type=RuntimeError" in caplog.text
    for canary in canaries:
        assert canary not in caplog.text


@pytest.mark.asyncio
async def test_provider_read_and_fact_write_report_distinct_failure_stages():
    stages = []
    db = _DB({})
    context = scheduler.SnapchatSyncContext(
        db,
        "owner-stage-hooks",
        failure_stage_observer=stages.append,
    )

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {}

    class Client:
        @staticmethod
        async def get(*_args, **_kwargs):
            return Response()

    await context.get_json(
        Client(),
        "https://adsapi.snapchat.com/v1/test",
        headers={"Authorization": "redacted"},
    )
    await performance._upsert_performance(
        context,
        account={
            "ad_account_id": "snap-stage-hooks",
            "currency": "SAR",
            "timezone": "Asia/Riyadh",
        },
        entity_type="ad_account",
        external_id="snap-stage-hooks",
        date_string="2026-08-21",
        metrics={"spend": 0, "conversion_purchases": 0},
    )
    await ad_performance._upsert_projection(
        context,
        collection_name="test_ad_facts",
        account={
            "ad_account_id": "snap-stage-hooks",
            "currency": "SAR",
            "timezone": "Asia/Riyadh",
        },
        timezone_name="Asia/Riyadh",
        stored_granularity="RIYADH_DAY",
        campaign_id="campaign-stage-hooks",
        ad_id="ad-stage-hooks",
        date_string="2026-08-21",
        bucket=performance._new_bucket(ad_performance.TOTAL_STAT_FIELDS),
        action_report_time=ad_performance.ADS_MANAGER_DEFAULT_ACTION_REPORT_TIME,
    )
    await adsquad_performance._upsert_projection(
        context,
        collection_name="test_adsquad_facts",
        account={
            "ad_account_id": "snap-stage-hooks",
            "currency": "SAR",
            "timezone": "Asia/Riyadh",
        },
        timezone_name="Asia/Riyadh",
        stored_granularity="RIYADH_DAY",
        campaign_id="campaign-stage-hooks",
        adsquad_id="adsquad-stage-hooks",
        date_string="2026-08-21",
        bucket=performance._new_bucket(adsquad_performance.TOTAL_STAT_FIELDS),
        action_report_time=(
            adsquad_performance.ADS_MANAGER_DEFAULT_ACTION_REPORT_TIME
        ),
    )

    assert stages == [
        "provider_refresh",
        "fact_write",
        "fact_write",
        "fact_write",
    ]


def test_rolling_window_uses_riyadh_calendar_day():
    # 21:30 UTC is 00:30 in Riyadh on Aug 1.
    start, end = scheduler.riyadh_date_range(
        datetime(2026, 7, 31, 21, 30, tzinfo=timezone.utc),
        2,
    )
    assert start.isoformat() == "2026-07-31"
    assert end.isoformat() == "2026-08-01"


@pytest.mark.asyncio
async def test_connected_snapchat_targets_are_reproved_before_the_writer(
    monkeypatch,
):
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-api",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "api_connection",
                },
                {
                    "user_id": "owner-migrated",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "legacy_integration",
                },
                {
                    "user_id": "owner-unproven",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                },
                {
                    "user_id": "owner-disconnected",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "needs_reauth",
                },
                {
                    "user_id": "owner-malformed",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                },
                {
                    "user_id": 7,
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                },
                {
                    "user_id": " owner-spaced ",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                },
                {
                    "user_id": "meta-owner",
                    "provider": scheduler.META_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "api_connection",
                },
            ],
            "mezan_integration_accounts_v2": [
                {
                    "user_id": "owner-api",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-api",
                    "external_account_id": "snap-api",
                },
                {
                    "user_id": "owner-migrated",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-migrated",
                    "external_account_id": "snap-migrated",
                    "organization_id": "org-owner",
                },
                {
                    "user_id": "owner-unproven",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-unproven",
                    "external_account_id": "snap-unproven",
                },
                {
                    "user_id": "foreign-owner",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "foreign-account",
                    "external_account_id": "foreign-account",
                },
                {
                    "user_id": "owner-malformed",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-malformed",
                    "external_account_id": "snap-malformed",
                },
                {
                    "user_id": "7",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-numeric-tenant",
                    "external_account_id": "snap-numeric-tenant",
                },
                {
                    "user_id": "owner-spaced",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-spaced-tenant",
                    "external_account_id": "snap-spaced-tenant",
                },
            ],
            selection.SNAPCHAT_CREDENTIALS_COLLECTION: [
                {
                    "user_id": "owner-api",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"api-refresh",
                },
                {
                    "user_id": "owner-migrated",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"tenant-refresh",
                    "organization_ids": ["org-owner"],
                },
                {
                    "user_id": "foreign-owner",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"foreign-refresh",
                },
                {
                    "user_id": "owner-malformed",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"tenant-refresh",
                    "organization_ids": 123,
                },
                {
                    "user_id": "7",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"tenant-refresh",
                },
                {
                    "user_id": "owner-spaced",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"tenant-refresh",
                },
            ],
        }
    )
    assert await scheduler._targets(db) == [
        ("meta-owner", scheduler.META_PROVIDER_ID),
        ("owner-api", scheduler.SNAPCHAT_PROVIDER_ID),
        ("owner-malformed", scheduler.SNAPCHAT_PROVIDER_ID),
        ("owner-migrated", scheduler.SNAPCHAT_PROVIDER_ID),
        ("owner-unproven", scheduler.SNAPCHAT_PROVIDER_ID),
    ]
    reads = [(name, operation) for name, operation, _query in db.calls]
    assert reads.count(("mezan_integrations_v2", "find")) == 2
    assert reads.count(("mezan_integration_accounts_v2", "find")) == 0
    assert reads.count((selection.SNAPCHAT_CREDENTIALS_COLLECTION, "find")) == 0
    assert not any(operation == "find_one" for _name, operation in reads)
    integration_queries = [
        query
        for name, operation, query in db.calls
        if name == "mezan_integrations_v2" and operation == "find"
    ]
    assert scheduler.SNAPCHAT_PROVIDER_ID not in (
        integration_queries[0]["provider"]["$in"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("spend_micro", "expected_state", "expected_spend"),
    [
        (5_000_000, "confirmed_data", 5.0),
        (0, "confirmed_zero", 0.0),
    ],
)
async def test_migrated_account_emits_canonical_fact_and_terminal_run_proof(
    monkeypatch,
    spend_micro,
    expected_state,
    expected_spend,
):
    from cryptography.fernet import Fernet

    from integrations_control_center import snapchat_oauth_security
    import dashboard_snapchat_spend

    run_started = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    write_time = run_started + timedelta(minutes=2)
    report_date = date(2026, 8, 20)
    monkeypatch.setenv(
        "SNAPCHAT_TOKEN_ENC_KEY",
        Fernet.generate_key().decode("ascii"),
    )
    credential = {
        "user_id": "owner-migrated",
        "provider": scheduler.SNAPCHAT_PROVIDER_ID,
        "access_token_ciphertext": snapchat_oauth_security.encrypt_snapchat_token(
            "access-token"
        ),
        "refresh_token_ciphertext": snapchat_oauth_security.encrypt_snapchat_token(
            "refresh-token"
        ),
        "access_token_expires_at": write_time + timedelta(hours=2),
        "organization_ids": ["org-owner"],
    }
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-migrated",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "legacy_integration",
                }
            ],
            "mezan_integration_accounts_v2": [
                {
                    "user_id": "owner-migrated",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "legacy_integration",
                    "mezan_selected": True,
                    "mezan_integration_account_id": "integration-account-1",
                    "ad_account_id": "snap-migrated",
                    "external_account_id": "snap-migrated",
                    "organization_id": "org-owner",
                    "timezone": "Asia/Riyadh",
                    "currency": "SAR",
                }
            ],
            selection.SNAPCHAT_CREDENTIALS_COLLECTION: [credential],
        }
    )
    metrics = {
        key: (spend_micro if key == "spend" else 0)
        for key in scheduler.snapchat_hourly.STAT_FIELDS
    }
    provider_payload = {
        "request_status": "SUCCESS",
        "timeseries_stats": [
            {
                "sub_request_status": "SUCCESS",
                "timeseries_stat": {
                    "granularity": "HOUR",
                    "breakdown_stats": {
                        "campaign": [
                            {
                                "id": "campaign-1",
                                "timeseries": [
                                    {
                                        "start_time": "2026-08-20T00:00:00+03:00",
                                        "end_time": "2026-08-20T01:00:00+03:00",
                                        "stats": metrics,
                                    }
                                ],
                            }
                        ]
                    },
                },
            }
        ],
    }

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return deepcopy(provider_payload)

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, *args, **kwargs):
            return Response()

    real_refresh = scheduler.snapchat_hourly.refresh_snapchat_account_hours

    async def refresh_with_production_children(*args, **kwargs):
        item = await real_refresh(*args, **kwargs)
        args[0].provider_calls += 2
        child = {
            "errors_count": 0,
            "errors": [],
            "provider_calls": 1,
            "coverage": _complete_coverage("confirmed_no_data"),
        }
        return {
            **item,
            "ad_squad_performance": deepcopy(child),
            "ad_performance": deepcopy(child),
        }

    async def noop(*args, **kwargs):
        return None

    async def outcomes(*args, **kwargs):
        return {"status": "complete", "evaluated": 0}

    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: write_time)
    monkeypatch.setattr(scheduler, "ensure_snapchat_native_sync_indexes", noop)
    monkeypatch.setattr(
        scheduler,
        "_evaluate_snapchat_outcomes_after_sync",
        outcomes,
    )
    monkeypatch.setattr(scheduler.httpx, "AsyncClient", Client)
    monkeypatch.setattr(
        scheduler.snapchat_hourly,
        "refresh_snapchat_account_hours",
        refresh_with_production_children,
    )

    assert await scheduler._targets(db) == [
        ("owner-migrated", scheduler.SNAPCHAT_PROVIDER_ID)
    ]
    result = await scheduler._refresh_snapchat(
        db,
        user_id="owner-migrated",
        start_date=report_date,
        end_date=report_date,
        now=run_started,
    )

    assert result["status"] == "complete"
    assert result["accounts_attempted"] == result["accounts_complete"] == 1
    assert result["rows_saved"] == 2
    assert result["campaign_rows_saved"] == 1
    assert result["errors_count"] == 0
    assert result["provider_calls"] == 3
    assert result["account_provider_calls"] == [
        {"ad_account_id": "snap-migrated", "provider_calls": 3}
    ]
    assert result["coverage"] == {
        "status": "complete",
        "data_state": expected_state,
        "expected_requests": 3,
        "completed_requests": 3,
    }
    assert result["financial_proof"] == {
        "version": 1,
        "status": "complete",
        "accounts_complete": 1,
        "errors_count": 0,
        "coverage": _complete_coverage(expected_state),
    }

    facts = db.rows["mezan_snapchat_performance_daily_v2"]
    assert len(facts) == 2
    account_fact = next(row for row in facts if row["entity_type"] == "ad_account")
    assert account_fact["user_id"] == "owner-migrated"
    assert account_fact["ad_account_id"] == "snap-migrated"
    assert account_fact["mezan_integration_account_id"] == "integration-account-1"
    assert account_fact["date"] == report_date.isoformat()
    assert account_fact["date_timezone"] == "Asia/Riyadh"
    assert account_fact["source_mode"] == scheduler.ACCOUNT_REFRESH_SOURCE_MODE
    assert account_fact["spend_native"] == expected_spend
    assert account_fact["updated_at"] == write_time.isoformat()
    campaign_fact = next(row for row in facts if row["entity_type"] == "campaign")
    assert campaign_fact["source_mode"] == (
        scheduler.snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE
    )

    runs = db.rows[scheduler.RUNS_COLLECTION]
    assert len(runs) == 1
    run = runs[0]
    assert run["run_id"] == result["run_id"]
    assert run["status"] == "complete"
    assert run["source_mode"] == scheduler.ACCOUNT_REFRESH_SOURCE_MODE
    assert run["started_at"] == run_started.isoformat()
    assert run["finished_at"] == write_time.isoformat()
    assert run["summary"]["date_from"] == report_date.isoformat()
    assert run["summary"]["date_to"] == report_date.isoformat()
    assert run["summary"]["accounts_attempted"] == 1
    assert run["summary"]["accounts_complete"] == 1
    assert run["summary"]["coverage"] == result["coverage"]
    assert run["summary"]["financial_proof"] == result["financial_proof"]
    assert run["summary"]["account_provider_calls"] == (
        result["account_provider_calls"]
    )

    account = db.rows["mezan_integration_accounts_v2"][0]
    assert account["connection_provenance"] == "legacy_integration"
    assert account["source_mode"] == scheduler.ACCOUNT_REFRESH_SOURCE_MODE
    assert account["coverage"] == _complete_coverage(expected_state)
    assert account["last_sync_at"] == write_time.isoformat()
    integration = db.rows["mezan_integrations_v2"][0]
    assert integration["connection_provenance"] == "legacy_integration"
    assert integration["source_mode"] == scheduler.ACCOUNT_REFRESH_SOURCE_MODE
    assert integration["coverage"] == result["coverage"]
    assert integration["financial_coverage"] == (
        result["financial_proof"]["coverage"]
    )
    assert integration["projection_coverage"] == result["coverage"]
    assert integration["last_sync_at"] == write_time.isoformat()
    assert db.rows[selection.SNAPCHAT_CREDENTIALS_COLLECTION] == [credential]

    dashboard = await dashboard_snapchat_spend.load_snapchat_dashboard_spend(
        db,
        "owner-migrated",
        start=report_date,
        end=report_date,
        now=write_time + timedelta(minutes=5),
    )
    assert dashboard["total_sar"] == expected_spend
    assert dashboard["daily_sar"][report_date.isoformat()] == expected_spend
    assert dashboard["quality"]["data_state"] == expected_state
    assert dashboard["quality"]["coverage_complete"] is True
    assert dashboard["quality"]["amount_complete"] is True
    assert dashboard["quality"]["reason_codes"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("credential_mode", "expected_code"),
    [
        ("missing", "snapchat_needs_reauth"),
        ("malformed_org", "snapchat_credential_metadata_invalid"),
    ],
)
@pytest.mark.parametrize("error_record_fails", [False, True])
async def test_invalid_snapchat_credential_terminalizes_and_invalidates_health(
    monkeypatch,
    credential_mode,
    expected_code,
    error_record_fails,
):
    current = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    old_sync = "2026-08-21T11:30:00+00:00"
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-revoked",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "data_quality": "complete",
                    "data_delay_minutes": 0,
                    "health_score": 100,
                    "last_sync_at": old_sync,
                }
            ],
            "mezan_integration_accounts_v2": [
                {
                    "user_id": "owner-revoked",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-revoked",
                    "external_account_id": "snap-revoked",
                    "organization_id": "org-owner",
                    "data_quality": "complete",
                    "data_delay_minutes": 0,
                    "health_score": 100,
                    "last_sync_at": old_sync,
                }
            ],
            selection.SNAPCHAT_CREDENTIALS_COLLECTION: (
                [
                    {
                        "user_id": "owner-revoked",
                        "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                        "refresh_token_ciphertext": b"refresh-token",
                        "organization_ids": 123,
                    }
                ]
                if credential_mode == "malformed_org"
                else []
            ),
        }
    )
    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: current)
    monkeypatch.setattr(
        selection,
        "decrypt_snapchat_token",
        lambda _value: "refresh-token",
    )
    if error_record_fails:
        async def fail_error_record(*_args, **_kwargs):
            raise RuntimeError("error collection unavailable")

        monkeypatch.setattr(scheduler, "_record_error", fail_error_record)

    assert await scheduler._targets(db) == [
        ("owner-revoked", scheduler.SNAPCHAT_PROVIDER_ID)
    ]
    result = await scheduler._refresh_snapchat(
        db,
        user_id="owner-revoked",
        start_date=date(2026, 8, 20),
        end_date=date(2026, 8, 21),
        now=current,
    )

    assert result["status"] == "failed"
    assert result["code"] == expected_code
    run = db.rows[scheduler.RUNS_COLLECTION][0]
    assert run["status"] == "failed"
    assert run["summary"]["date_from"] == "2026-08-20"
    assert run["summary"]["date_to"] == "2026-08-21"
    integration = db.rows["mezan_integrations_v2"][0]
    assert integration["connection_status"] == "needs_reauth"
    assert integration["data_quality"] == "unavailable"
    assert integration["data_delay_minutes"] is None
    assert integration["health_score"] == 0
    assert integration["last_sync_at"] == old_sync
    account = db.rows["mezan_integration_accounts_v2"][0]
    assert account["data_quality"] == "incomplete"
    assert account["data_delay_minutes"] is None
    assert account["health_score"] == 70
    assert account["last_sync_at"] == old_sync
    assert db.rows.get("mezan_snapchat_performance_daily_v2", []) == []


@pytest.mark.asyncio
async def test_snapchat_disconnect_after_discovery_blocks_provider_and_fact(
    monkeypatch,
):
    current = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-race",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "data_quality": "complete",
                    "data_delay_minutes": 0,
                    "health_score": 100,
                }
            ],
            "mezan_integration_accounts_v2": [
                {
                    "user_id": "owner-race",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-race",
                    "external_account_id": "snap-race",
                }
            ],
            selection.SNAPCHAT_CREDENTIALS_COLLECTION: [
                {
                    "user_id": "owner-race",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "refresh_token_ciphertext": b"refresh-token",
                }
            ],
        }
    )
    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: current)
    monkeypatch.setattr(
        selection,
        "decrypt_snapchat_token",
        lambda _value: "refresh-token",
    )

    assert await scheduler._targets(db) == [
        ("owner-race", scheduler.SNAPCHAT_PROVIDER_ID)
    ]
    db.rows["mezan_integrations_v2"][0]["connection_status"] = "needs_reauth"
    result = await scheduler._refresh_snapchat(
        db,
        user_id="owner-race",
        start_date=date(2026, 8, 20),
        end_date=date(2026, 8, 21),
        now=current,
    )

    assert result["status"] == "failed"
    assert result["code"] == "snapchat_integration_not_connected"
    assert db.rows[scheduler.RUNS_COLLECTION][0]["status"] == "failed"
    integration = db.rows["mezan_integrations_v2"][0]
    assert integration["connection_status"] == "needs_reauth"
    assert integration["data_quality"] == "incomplete"
    assert integration["health_score"] == 70
    assert db.rows.get("mezan_snapchat_performance_daily_v2", []) == []


@pytest.mark.asyncio
async def test_snapchat_disconnect_during_provider_call_cannot_restore_freshness(
    monkeypatch,
):
    current = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-midflight",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "connection_provenance": "legacy_integration",
                    "data_quality": "complete",
                    "data_delay_minutes": 0,
                    "health_score": 100,
                }
            ],
            "mezan_integration_accounts_v2": [
                {
                    "user_id": "owner-midflight",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-midflight",
                    "external_account_id": "snap-midflight",
                }
            ],
        }
    )
    account = deepcopy(db.rows["mezan_integration_accounts_v2"][0])

    async def load_accounts(*_args, **_kwargs):
        return [account]

    async def noop(*_args, **_kwargs):
        return None

    async def refresh(context, *_args, **_kwargs):
        context.provider_calls = 3
        db.rows["mezan_integrations_v2"][0]["connection_status"] = (
            "needs_reauth"
        )
        return {
            "ad_account_id": "snap-midflight",
            "rows_saved": 1,
            "campaign_rows_saved": 1,
            "campaign_facts_source_mode": (
                scheduler.snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE
            ),
            "campaign_facts_schema_version": (
                scheduler.snapchat_hourly.CAMPAIGN_FACTS_SCHEMA_VERSION
            ),
            "errors_count": 0,
            "errors": [],
            "coverage": _complete_coverage(),
            "ad_squad_performance": {
                "errors_count": 0,
                "errors": [],
                "coverage": _complete_coverage("confirmed_no_data"),
            },
            "ad_performance": {
                "errors_count": 0,
                "errors": [],
                "coverage": _complete_coverage("confirmed_no_data"),
            },
        }

    class Context:
        def __init__(self, *_args, **_kwargs):
            self.provider_calls = 0

        async def access_token(self):
            return "access-token"

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: current)
    monkeypatch.setattr(
        scheduler,
        "_load_canonical_scheduler_accounts",
        load_accounts,
    )
    monkeypatch.setattr(scheduler, "ensure_snapchat_native_sync_indexes", noop)
    monkeypatch.setattr(scheduler, "SnapchatSyncContext", Context)
    monkeypatch.setattr(scheduler.httpx, "AsyncClient", Client)
    monkeypatch.setattr(
        scheduler.snapchat_hourly,
        "refresh_snapchat_account_hours",
        refresh,
    )

    result = await scheduler._refresh_snapchat(
        db,
        user_id="owner-midflight",
        start_date=date(2026, 8, 20),
        end_date=date(2026, 8, 21),
        now=current,
    )

    assert result["status"] == "partial"
    assert result["coverage"]["status"] == "incomplete"
    run = db.rows[scheduler.RUNS_COLLECTION][0]
    assert run["status"] == "partial"
    integration = db.rows["mezan_integrations_v2"][0]
    assert integration["connection_status"] == "needs_reauth"
    assert integration["connection_provenance"] == "legacy_integration"
    assert integration["data_quality"] == "incomplete"
    assert integration["health_score"] == 70
    assert "last_sync_at" not in integration
    account_row = db.rows["mezan_integration_accounts_v2"][0]
    assert account_row["data_quality"] == "incomplete"
    assert account_row["health_score"] == 70
    assert account_row["data_delay_minutes"] is None


@pytest.mark.asyncio
async def test_unexpected_snapchat_runtime_error_terminalizes_failed_run(
    monkeypatch,
    caplog,
):
    current = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-runtime",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "data_quality": "complete",
                    "data_delay_minutes": 0,
                    "health_score": 100,
                }
            ],
            "mezan_integration_accounts_v2": [],
        }
    )

    canaries = (
        "Authorization: Bearer access-token-canary",
        "decrypted-refresh-token-canary",
        "response-payload-canary",
        "traceback-local-canary",
        str(scheduler.__file__),
    )
    secret = " ".join(canaries)

    async def explode(*_args, **_kwargs):
        local_payload_canary = secret
        raise RuntimeError(local_payload_canary)

    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: current)
    monkeypatch.setattr(
        scheduler,
        "_load_canonical_scheduler_accounts",
        explode,
    )
    caplog.set_level(logging.ERROR, logger=scheduler.__name__)

    result = await scheduler._refresh_snapchat(
        db,
        user_id="owner-runtime",
        start_date=date(2026, 8, 20),
        end_date=date(2026, 8, 21),
        now=current,
    )

    assert result == {
        "provider": scheduler.SNAPCHAT_PROVIDER_ID,
        "run_id": db.rows[scheduler.RUNS_COLLECTION][0]["run_id"],
        "status": "failed",
        "code": "snapchat_scheduler_runtime_error",
    }
    run = db.rows[scheduler.RUNS_COLLECTION][0]
    assert run["status"] == "failed"
    assert run["summary"]["date_from"] == "2026-08-20"
    assert run["summary"]["date_to"] == "2026-08-21"
    assert run["summary"]["coverage"] == {
        "status": "incomplete",
        "data_state": "unknown_incomplete",
        "expected_requests": 1,
        "completed_requests": 0,
    }
    failure_line = run["error"]["failure_line"]
    assert run["error"] == {
        "error_id": db.rows[scheduler.ERRORS_COLLECTION][0]["error_id"],
        "code": "snapchat_scheduler_runtime_error",
        "message": "Snapchat scheduler refresh failed unexpectedly.",
        "retryable": True,
        "failure_stage": "integration_account_credential_proof",
        "exception_type": "RuntimeError",
        "run_id": run["run_id"],
        "failure_module": "integrations_control_center.ads_auto_sync_scheduler",
        "failure_function": "_refresh_snapchat",
        "failure_line": failure_line,
    }
    source_lines, source_start = inspect.getsourcelines(scheduler._refresh_snapchat)
    assert source_start <= failure_line < source_start + len(source_lines)
    assert "failure_stage=integration_account_credential_proof" in caplog.text
    assert "exception_type=RuntimeError" in caplog.text
    for canary in canaries:
        assert canary not in repr(result)
        assert canary not in repr(db.rows)
        assert canary not in caplog.text
    integration = db.rows["mezan_integrations_v2"][0]
    assert integration["data_quality"] == "incomplete"
    assert integration["data_delay_minutes"] is None
    assert integration["health_score"] == 70


@pytest.mark.asyncio
async def test_fact_write_runtime_error_persists_only_safe_diagnostics(
    monkeypatch,
    caplog,
):
    current = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    db = _DB(
        {
            "mezan_integrations_v2": [
                {
                    "user_id": "owner-fact-runtime",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                }
            ],
            "mezan_integration_accounts_v2": [
                {
                    "user_id": "owner-fact-runtime",
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "connection_status": "connected",
                    "mezan_selected": True,
                    "ad_account_id": "snap-fact-runtime",
                    "external_account_id": "snap-fact-runtime",
                }
            ],
        }
    )
    account = deepcopy(db.rows["mezan_integration_accounts_v2"][0])
    secret = (
        "Bearer fact-write-secret raw-response-secret "
        f"full-path-canary={scheduler.__file__}"
    )

    async def load_accounts(*_args, **_kwargs):
        return [account]

    async def noop(*_args, **_kwargs):
        return None

    async def refresh(context, *_args, **_kwargs):
        await ad_performance._upsert_projection(
            context,
            collection_name="test_ad_facts",
            account={
                "ad_account_id": "snap-fact-runtime",
                "currency": "SAR",
                "timezone": "Asia/Riyadh",
            },
            timezone_name="Asia/Riyadh",
            stored_granularity="RIYADH_DAY",
            campaign_id="campaign-fact-runtime",
            ad_id="ad-fact-runtime",
            date_string="2026-08-21",
            bucket=performance._new_bucket(ad_performance.TOTAL_STAT_FIELDS),
            action_report_time=(
                ad_performance.ADS_MANAGER_DEFAULT_ACTION_REPORT_TIME
            ),
        )

    class FailingFactCollection:
        @staticmethod
        async def update_one(*_args, **_kwargs):
            raise ValueError(secret)

    class Context:
        def __init__(self, db_value, user_id, **_kwargs):
            self.db = db_value
            self.user_id = user_id
            self.provider_calls = 0

        async def access_token(self):
            return "test-token"

        def now_iso(self):
            return current.isoformat()

        async def to_sar(self, value, _currency):
            return value

        def observe_failure_stage(self, stage):
            self.failure_stage_observer(stage)

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_utcnow", lambda: current)
    monkeypatch.setattr(
        scheduler,
        "_load_canonical_scheduler_accounts",
        load_accounts,
    )
    monkeypatch.setattr(scheduler, "ensure_snapchat_native_sync_indexes", noop)
    monkeypatch.setattr(scheduler, "SnapchatSyncContext", Context)
    monkeypatch.setattr(scheduler.httpx, "AsyncClient", Client)
    monkeypatch.setattr(
        ad_performance,
        "_collection",
        lambda *_args, **_kwargs: FailingFactCollection(),
    )
    monkeypatch.setattr(
        scheduler.snapchat_hourly,
        "refresh_snapchat_account_hours",
        refresh,
    )
    caplog.set_level(logging.ERROR, logger=scheduler.__name__)

    result = await scheduler._refresh_snapchat(
        db,
        user_id="owner-fact-runtime",
        start_date=date(2026, 8, 20),
        end_date=date(2026, 8, 21),
        now=current,
    )

    run = db.rows[scheduler.RUNS_COLLECTION][0]
    assert result["status"] == "failed"
    assert run["status"] == "failed"
    assert run["summary"]["coverage"]["data_state"] == "unknown_incomplete"
    assert run["error"]["failure_stage"] == "fact_write"
    assert run["error"]["exception_type"] == "ValueError"
    assert run["error"]["run_id"] == run["run_id"]
    assert run["error"]["failure_module"] == (
        "integrations_control_center.snapchat_ad_performance"
    )
    assert run["error"]["failure_function"] == "_upsert_projection"
    assert 1 <= run["error"]["failure_line"] <= scheduler.SNAPCHAT_FAILURE_LINE_LIMIT
    assert secret not in repr(db.rows)
    assert secret not in repr(result)
    assert secret not in caplog.text


def test_campaign_ai_proof_window_is_three_days_only_for_meta_and_snapchat(
    monkeypatch,
):
    observed = {}

    async def targets(_db):
        return [
            ("owner", scheduler.META_PROVIDER_ID),
            ("owner", scheduler.SNAPCHAT_PROVIDER_ID),
            ("owner", scheduler.TIKTOK_PROVIDER_ID),
            ("owner", scheduler.GOOGLE_ADS_PROVIDER_ID),
        ]

    def refresh(provider):
        async def run(_db, **kwargs):
            observed[provider] = (
                kwargs["start_date"], kwargs["end_date"]
            )
            return {"provider": provider, "status": "complete"}

        return run

    monkeypatch.setattr(scheduler, "_targets", targets)
    monkeypatch.setattr(
        scheduler, "_refresh_meta", refresh(scheduler.META_PROVIDER_ID)
    )
    monkeypatch.setattr(
        scheduler,
        "_refresh_snapchat",
        refresh(scheduler.SNAPCHAT_PROVIDER_ID),
    )
    monkeypatch.setattr(
        scheduler, "_refresh_tiktok", refresh(scheduler.TIKTOK_PROVIDER_ID)
    )
    monkeypatch.setattr(
        scheduler, "_refresh_google", refresh(scheduler.GOOGLE_ADS_PROVIDER_ID)
    )

    current = datetime(2026, 8, 21, 12, tzinfo=timezone.utc)
    asyncio.run(scheduler.run_auto_sync_cycle(object(), now=lambda: current))

    assert observed[scheduler.META_PROVIDER_ID][0].isoformat() == "2026-08-19"
    assert observed[scheduler.SNAPCHAT_PROVIDER_ID][0].isoformat() == "2026-08-19"
    assert observed[scheduler.TIKTOK_PROVIDER_ID][0].isoformat() == "2026-08-20"
    assert observed[scheduler.GOOGLE_ADS_PROVIDER_ID][0].isoformat() == "2026-08-20"
    assert {window[1].isoformat() for window in observed.values()} == {
        "2026-08-21"
    }


def test_router_registers_status_and_backend_lifecycle(monkeypatch):
    monkeypatch.setenv(scheduler.ENABLED_ENV, "true")
    router = APIRouter(prefix="/integrations-v2")

    async def current_user():
        return {"id": "owner-1", "role": "owner"}

    def require_owner(user):
        return user

    before_startup = len(router.on_startup)
    before_shutdown = len(router.on_shutdown)
    scheduler.attach_ads_auto_sync_scheduler(
        router,
        object(),
        current_user,
        require_owner,
    )

    assert any(
        route.path == "/integrations-v2/ads-auto-sync/status"
        for route in router.routes
    )
    assert len(router.on_startup) == before_startup + 1
    assert len(router.on_shutdown) == before_shutdown + 2
    assert any(route.path == "/integrations-v2/ads-auto-sync/snapchat/refresh" and "POST" in route.methods
               for route in router.routes)
    assert any(route.path == "/integrations-v2/ads-auto-sync/snapchat/refresh/{run_id}" and "GET" in route.methods
               for route in router.routes)


def test_safe_summary_preserves_account_error_samples():
    summary = scheduler._safe_summary({
        "errors_count": 1,
        "error_samples": [{
            "error_id": "err-1",
            "ad_account_id": "account-1",
            "code": "snapchat_request_failed",
            "message": "provider rejected the range",
            "retryable": True,
            "secret": "must-not-leak",
        }],
    })

    assert summary["error_samples"] == [{
        "error_id": "err-1",
        "ad_account_id": "account-1",
        "code": "snapchat_request_failed",
        "message": "provider rejected the range",
        "retryable": True,
    }]


def test_snapchat_call_budget_is_isolated_per_selected_account():
    source = inspect.getsource(scheduler._refresh_snapchat)

    assert "token_context = SnapchatSyncContext" in source
    assert "account_context = SnapchatSyncContext" in source
    assert "provider_calls_total += int(account_context.provider_calls)" in source
    assert '"provider_call_budget_scope": "per_selected_account"' in source
    assert '"provider_calls": provider_calls_total' in source


def test_safe_summary_preserves_per_account_provider_calls():
    summary = scheduler._safe_summary({
        "provider_calls": 263,
        "provider_call_budget_scope": "per_selected_account",
        "campaign_rows_saved": 48,
        "campaign_facts_source_mode": (
            scheduler.snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE
        ),
        "campaign_facts_schema_version": 4,
        "account_provider_calls": [
            {"ad_account_id": "account-usd", "provider_calls": 132},
            {"ad_account_id": "account-sar", "provider_calls": 131},
        ],
    })

    assert summary["provider_calls"] == 263
    assert summary["provider_call_budget_scope"] == "per_selected_account"
    assert summary["account_provider_calls"] == [
        {"ad_account_id": "account-usd", "provider_calls": 132},
        {"ad_account_id": "account-sar", "provider_calls": 131},
    ]
    assert summary["campaign_rows_saved"] == 48
    assert summary["campaign_facts_source_mode"] == (
        scheduler.snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE
    )
    assert summary["campaign_facts_schema_version"] == 4


def test_safe_summary_preserves_only_bounded_financial_proof_fields():
    summary = scheduler._safe_summary({
        "financial_proof": {
            "version": 1,
            "status": "complete",
            "accounts_complete": 2,
            "errors_count": 0,
            "coverage": {
                "status": "complete",
                "data_state": "confirmed_data",
                "expected_requests": 6,
                "completed_requests": 6,
                "provider_payload": "Bearer must-not-leak",
            },
            "token": "must-not-leak",
        },
    })

    assert summary["financial_proof"] == {
        "version": 1,
        "status": "complete",
        "accounts_complete": 2,
        "errors_count": 0,
        "coverage": {
            "status": "complete",
            "data_state": "confirmed_data",
            "expected_requests": 6,
            "completed_requests": 6,
        },
    }
    assert "must-not-leak" not in repr(summary)


def _complete_coverage(data_state="confirmed_data"):
    return {
        "status": "complete",
        "data_state": data_state,
        "expected_requests": 1,
        "completed_requests": 1,
    }


@pytest.mark.parametrize("nested_key", scheduler.SNAPCHAT_PERFORMANCE_RESULT_KEYS)
def test_nested_snapchat_performance_error_fails_account_coverage(nested_key):
    item = {
        "coverage": _complete_coverage(),
        "errors_count": 0,
        "errors": [],
        "ad_squad_performance": {
            "coverage": _complete_coverage(),
            "errors_count": 0,
            "errors": [],
        },
        "ad_performance": {
            "coverage": _complete_coverage(),
            "errors_count": 0,
            "errors": [],
        },
    }
    item[nested_key] = {
        "coverage": {
            "status": "incomplete",
            "data_state": "unknown_incomplete",
            "expected_requests": 2,
            "completed_requests": 1,
        },
        "errors_count": 1,
        "errors": [{"code": "nested_provider_error"}],
    }

    assert scheduler._snapchat_item_complete(item) is False
    assert scheduler._snapchat_financial_item_complete(item) is True
    errors = scheduler._snapchat_item_errors(item)
    assert any(error.get("code") == "nested_provider_error" for error in errors)
    assert any(error.get("kind") == nested_key for error in errors)
    assert scheduler._snapchat_financial_run_coverage(
        [item], accounts_expected=1
    ) == _complete_coverage()


def test_cached_child_coverage_does_not_inflate_current_run_request_counts():
    item = {
        "coverage": _complete_coverage(),
        "errors_count": 0,
        "errors": [],
        "ad_squad_performance": {
            "skipped": True,
            "skip_reason": "fresh_within_15_minutes",
            "coverage": {
                **_complete_coverage("confirmed_data"),
                "expected_requests": 5,
                "completed_requests": 5,
            },
            "errors_count": 0,
            "errors": [],
        },
        "ad_performance": {
            "skipped": True,
            "skip_reason": "fresh_within_15_minutes",
            "coverage": {
                **_complete_coverage("confirmed_zero"),
                "expected_requests": 7,
                "completed_requests": 7,
            },
            "errors_count": 0,
            "errors": [],
        },
    }

    assert scheduler._snapchat_item_complete(item) is True
    assert scheduler._snapchat_run_coverage(item and [item], accounts_expected=1) == {
        "status": "complete",
        "data_state": "confirmed_data",
        "expected_requests": 1,
        "completed_requests": 1,
    }


def test_cached_child_incomplete_coverage_still_blocks_run():
    item = {
        "coverage": _complete_coverage(),
        "errors_count": 0,
        "errors": [],
        "ad_squad_performance": {
            "skipped": True,
            "skip_reason": "fresh_within_15_minutes",
            "coverage": _complete_coverage("confirmed_no_data"),
            "errors_count": 0,
            "errors": [],
        },
        "ad_performance": {
            "skipped": True,
            "skip_reason": "fresh_within_15_minutes",
            "coverage": {
                "status": "incomplete",
                "data_state": "unknown_incomplete",
                "expected_requests": 7,
                "completed_requests": 6,
            },
            "errors_count": 0,
            "errors": [],
        },
    }

    coverage = scheduler._snapchat_run_coverage([item], accounts_expected=1)
    assert coverage["status"] == "incomplete"
    assert coverage["data_state"] == "unknown_incomplete"


@pytest.mark.parametrize(
    "coverage",
    [
        {
            "status": "complete",
            "data_state": "confirmed_zero",
            "expected_requests": 0,
            "completed_requests": 0,
        },
        {
            "status": "complete",
            "data_state": "confirmed_data",
            "expected_requests": "1",
            "completed_requests": "1",
        },
        {
            "status": "complete",
            "data_state": "confirmed_data",
            "expected_requests": True,
            "completed_requests": True,
        },
    ],
)
def test_snapchat_coverage_rejects_zero_or_malformed_request_counts(coverage):
    item = {
        "coverage": coverage,
        "errors_count": 0,
        "errors": [],
        "ad_squad_performance": {
            "coverage": _complete_coverage(),
            "errors_count": 0,
            "errors": [],
        },
        "ad_performance": {
            "coverage": _complete_coverage(),
            "errors_count": 0,
            "errors": [],
        },
    }

    assert scheduler._snapchat_coverage_complete(coverage) is False
    assert scheduler._snapchat_item_complete(item) is False
    aggregate = scheduler._snapchat_run_coverage([item], accounts_expected=1)
    assert aggregate["status"] == "incomplete"
    assert aggregate["data_state"] == "unknown_incomplete"


@pytest.mark.parametrize("target", ["top", "nested"])
def test_snapchat_malformed_error_envelope_blocks_complete_proof(target):
    item = {
        "coverage": _complete_coverage(),
        "errors_count": 0,
        "errors": [],
        "ad_squad_performance": {
            "coverage": _complete_coverage(),
            "errors_count": 0,
            "errors": [],
        },
        "ad_performance": {
            "coverage": _complete_coverage(),
            "errors_count": 0,
            "errors": [],
        },
    }
    if target == "top":
        item["errors"] = {"code": "malformed"}
    else:
        item["ad_performance"]["errors"] = ["malformed"]

    errors = scheduler._snapchat_item_errors(item)
    assert scheduler._snapchat_item_complete(item) is False
    assert any("error_envelope_invalid" in error["code"] for error in errors)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "raise_error",
        "complete_item",
        "outcome_failure",
        "projection_failure",
    ),
    [
        (False, False, False, False),
        (True, False, False, False),
        (False, True, False, False),
        (False, True, True, False),
        (False, True, False, True),
    ],
)
async def test_snapchat_refresh_advances_proof_only_for_complete_account(
    monkeypatch,
    caplog,
    raise_error,
    complete_item,
    outcome_failure,
    projection_failure,
):
    account = {
        "ad_account_id": "account-1",
        "timezone": "Asia/Riyadh",
        "currency": "SAR",
        "connection_provenance": "legacy_integration",
    }
    item = {
        "ad_account_id": "account-1",
        "rows_saved": 0,
        "campaign_rows_saved": 0,
        "campaign_facts_source_mode": scheduler.snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE,
        "campaign_facts_schema_version": scheduler.snapchat_hourly.CAMPAIGN_FACTS_SCHEMA_VERSION,
        "errors_count": 0,
        "errors": [],
        "coverage": {
            "status": "incomplete",
            "data_state": "unknown_incomplete",
            "expected_requests": 2,
            "completed_requests": 1,
        },
        "ad_squad_performance": {
            "coverage": _complete_coverage("confirmed_no_data"),
            "errors_count": 0,
            "errors": [],
        },
        "ad_performance": {
            "coverage": _complete_coverage("confirmed_no_data"),
            "errors_count": 0,
            "errors": [],
        },
    }
    if complete_item:
        item["rows_saved"] = 1
        item["campaign_rows_saved"] = 1
        item["coverage"] = _complete_coverage()
    if projection_failure:
        item["ad_performance"] = {
            "coverage": {
                "status": "incomplete",
                "data_state": "unknown_incomplete",
                "expected_requests": 2,
                "completed_requests": 1,
            },
            "errors_count": 1,
            "errors": [{
                "code": "snapchat_provider_http_429",
                "message": "Provider rate limited a projection request.",
                "retryable": True,
            }],
        }

    async def no_active(*args, **kwargs):
        return None

    async def start_run(*args, **kwargs):
        return "run-1"

    async def load_accounts(*args, **kwargs):
        return [account]

    async def noop(*args, **kwargs):
        return None

    finished = []

    async def finish_run(*args, **kwargs):
        finished.append(deepcopy(kwargs))

    async def record_error(*args, **kwargs):
        return "error-1"

    async def refresh(*args, **kwargs):
        args[0].provider_calls = 3
        args[0].deferred_financial_fact_writes.append({"account": "account-1"})
        if raise_error:
            raise scheduler.SnapchatNativeSyncError(
                "snapchat_account_hour_timeseries_stat_missing",
                "Malformed successful response.",
                status_code=502,
                retryable=True,
                result={"coverage": deepcopy(item["coverage"])},
            )
        return deepcopy(item)

    published_financial_facts = []
    discarded_financial_facts = []

    async def flush_financial_facts(context):
        published_financial_facts.extend(context.deferred_financial_fact_writes)
        context.deferred_financial_fact_writes.clear()

    def discard_financial_facts(context):
        discarded_financial_facts.extend(context.deferred_financial_fact_writes)
        context.deferred_financial_fact_writes.clear()

    outcome_secret = "Bearer decision-outcomes-secret raw-outcome-payload"

    async def evaluate_outcomes(*args, **kwargs):
        if outcome_failure:
            raise RuntimeError(outcome_secret)
        return {"status": "complete", "evaluated": 0}

    class Context:
        def __init__(self, db, user_id, now=None):
            self.provider_calls = 0

        async def access_token(self):
            return "access-token"

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    updates = {}

    class Collection:
        def __init__(self, name):
            self.name = name

        async def update_one(self, query, update, upsert=False):
            updates.setdefault(self.name, []).append({
                "query": deepcopy(query),
                "update": deepcopy(update),
                "upsert": upsert,
            })
            return type("UpdateResult", (), {"matched_count": 1})()

        async def update_many(self, query, update):
            updates.setdefault(self.name, []).append({
                "query": deepcopy(query),
                "update": deepcopy(update),
                "upsert": False,
            })
            return type("UpdateResult", (), {"matched_count": 1})()

    monkeypatch.setattr(scheduler, "snapchat_oauth_configured", lambda: True)
    monkeypatch.setattr(scheduler, "snapchat_native_sync_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_active_run", no_active)
    monkeypatch.setattr(scheduler, "_start_run", start_run)
    monkeypatch.setattr(
        scheduler,
        "_load_canonical_scheduler_accounts",
        load_accounts,
    )
    monkeypatch.setattr(scheduler, "ensure_snapchat_native_sync_indexes", noop)
    monkeypatch.setattr(scheduler, "_finish_run", finish_run)
    monkeypatch.setattr(scheduler, "_record_error", record_error)
    monkeypatch.setattr(
        scheduler,
        "_evaluate_snapchat_outcomes_after_sync",
        evaluate_outcomes,
    )
    monkeypatch.setattr(scheduler, "SnapchatSyncContext", Context)
    monkeypatch.setattr(scheduler.httpx, "AsyncClient", Client)
    monkeypatch.setattr(scheduler.snapchat_hourly, "refresh_snapchat_account_hours", refresh)
    monkeypatch.setattr(
        scheduler.snapchat_hourly,
        "flush_deferred_financial_fact_writes",
        flush_financial_facts,
    )
    monkeypatch.setattr(
        scheduler.snapchat_hourly,
        "discard_deferred_financial_fact_writes",
        discard_financial_facts,
    )
    monkeypatch.setattr(
        scheduler,
        "_collection",
        lambda db, name: Collection(name),
    )
    caplog.set_level(logging.ERROR, logger=scheduler.__name__)

    async def acquire_lease(*_args, **_kwargs):
        return object()

    async def release_lease(*_args, **_kwargs):
        return True

    monkeypatch.setattr(scheduler, "acquire_snapchat_lease", acquire_lease)
    monkeypatch.setattr(scheduler, "release_snapchat_lease", release_lease)
    async def bind_lease(*_args, **_kwargs):
        return True

    monkeypatch.setattr(scheduler, "bind_run_to_lease", bind_lease)
    result = await scheduler._refresh_snapchat(
        object(),
        user_id="tenant-1",
        start_date=datetime(2026, 8, 1, tzinfo=timezone.utc).date(),
        end_date=datetime(2026, 8, 2, tzinfo=timezone.utc).date(),
        now=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )

    account_patch = updates["mezan_integration_accounts_v2"][0]["update"]["$set"]
    integration_patch = updates["mezan_integrations_v2"][0]["update"]["$set"]
    if outcome_failure:
        assert published_financial_facts == [{"account": "account-1"}]
        assert discarded_financial_facts == []
        assert result["status"] == "failed"
        assert result["code"] == "snapchat_scheduler_runtime_error"
        assert finished[0]["status"] == "complete"
        terminal_failure = finished[-1]
        assert terminal_failure["status"] == "failed"
        assert terminal_failure["result"]["coverage"] == {
            "status": "incomplete",
            "data_state": "unknown_incomplete",
            "expected_requests": 1,
            "completed_requests": 0,
        }
        assert terminal_failure["error"]["failure_stage"] == (
            "decision_outcomes_evaluation"
        )
        assert terminal_failure["error"]["exception_type"] == "RuntimeError"
        assert terminal_failure["error"]["failure_module"] == (
            "integrations_control_center.ads_auto_sync_scheduler"
        )
        assert terminal_failure["error"]["failure_function"] == (
            "_refresh_snapchat"
        )
        assert terminal_failure["error"]["failure_line"] > 0
        assert outcome_secret not in repr(finished)
        assert outcome_secret not in repr(result)
        assert outcome_secret not in caplog.text
        return
    if complete_item and projection_failure:
        assert published_financial_facts == [{"account": "account-1"}]
        assert discarded_financial_facts == []
        assert result["status"] == "partial"
        assert result["coverage"]["status"] == "incomplete"
        assert result["financial_proof"] == {
            "version": 1,
            "status": "complete",
            "accounts_complete": 1,
            "errors_count": 0,
            "coverage": _complete_coverage(),
        }
        assert finished[0]["status"] == "partial"
        assert "last_sync_at" not in account_patch
        assert "last_observed_at" not in account_patch
        assert "last_sync_at" not in integration_patch
        assert account_patch["data_quality"] == "incomplete"
        assert integration_patch["data_quality"] == "incomplete"
        assert account_patch["financial_last_sync_at"]
        assert account_patch["financial_last_observed_at"]
        assert integration_patch["financial_last_sync_at"]
        assert account_patch["financial_data_quality"] == "complete"
        assert integration_patch["financial_data_quality"] == "complete"
        assert integration_patch["coverage"] == result["coverage"]
        assert integration_patch["financial_coverage"] == _complete_coverage()
        assert integration_patch["projection_data_quality"] == "incomplete"
        return
    if complete_item:
        assert published_financial_facts == [{"account": "account-1"}]
        assert discarded_financial_facts == []
        assert result["status"] == "complete"
        assert result["coverage"] == {
            "status": "complete",
            "data_state": "confirmed_data",
            "expected_requests": 3,
            "completed_requests": 3,
        }
        assert result["accounts_attempted"] == 1
        assert result["accounts_complete"] == 1
        assert result["account_provider_calls"] == [
            {"ad_account_id": "account-1", "provider_calls": 3}
        ]
        assert result["financial_proof"] == {
            "version": 1,
            "status": "complete",
            "accounts_complete": 1,
            "errors_count": 0,
            "coverage": _complete_coverage(),
        }
        assert finished[0]["status"] == "complete"
        assert finished[0]["result"]["coverage"] == result["coverage"]
        assert account_patch["last_sync_at"]
        assert account_patch["last_observed_at"]
        assert integration_patch["last_sync_at"]
        assert account_patch["financial_last_sync_at"]
        assert integration_patch["financial_last_sync_at"]
        assert account_patch["health_score"] == 100
        assert integration_patch["health_score"] == 100
    else:
        assert published_financial_facts == []
        assert discarded_financial_facts == [{"account": "account-1"}]
        assert result["status"] == "partial"
        assert result["coverage"]["status"] == "incomplete"
        for patch in (account_patch, integration_patch):
            assert "last_sync_at" not in patch
            assert "last_observed_at" not in patch
            assert patch["health_score"] != 100
            assert patch["data_delay_minutes"] is None


def test_status_never_exposes_global_results_from_another_tenant():
    owner_secret = "Authorization: Bearer owner-status-secret"
    db = _DB(
        {
            scheduler.SCHEDULER_COLLECTION: [
                {
                    "_id": scheduler.SCHEDULER_ID,
                    "status": "complete",
                    "last_started_at": "2026-08-12T12:00:00+00:00",
                    "last_finished_at": "2026-08-12T12:01:00+00:00",
                    "next_due_at": "2026-08-12T12:05:00+00:00",
                    "last_result": {
                        "status": "complete",
                        "started_at": "2026-08-12T12:00:00+00:00",
                        "finished_at": "2026-08-12T12:01:00+00:00",
                        "results": [
                            {
                                "user_id": "tenant-a",
                                "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                                "status": "skipped",
                                "reason": "running_elsewhere",
                                "run_id": "tenant-a-run",
                                "access_token": owner_secret,
                            },
                            {
                                "user_id": "tenant-b",
                                "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                                "status": "skipped",
                                "reason": "sync_in_progress",
                                "run_id": "foreign-run-b",
                                "account_provider_calls": [
                                    {
                                        "ad_account_id": "foreign-account-b",
                                        "provider_calls": 7,
                                    }
                                ],
                                "error_samples": [
                                    {"error_id": "foreign-error-b"}
                                ],
                            }
                        ],
                    },
                    "last_error": {
                        "code": "ads_auto_sync_cycle_failed",
                        "message": "foreign-account-b failed",
                        "retryable": True,
                    },
                }
            ],
            scheduler.RUNS_COLLECTION: [
                {
                    "user_id": "tenant-a",
                    "trigger": scheduler.TRIGGER,
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "run_id": "tenant-a-run",
                    "status": "failed",
                    "started_at": "2026-08-12T12:00:00+00:00",
                    "access_token": owner_secret,
                    "summary": {
                        "raw_response_payload": owner_secret,
                        "coverage": {
                            "status": "incomplete",
                            "data_state": "unknown_incomplete",
                            "expected_requests": 1,
                            "completed_requests": 0,
                        }
                    },
                    "error": {
                        "code": "snapchat_scheduler_runtime_error",
                        "message": (
                            "Snapchat scheduler refresh failed unexpectedly."
                        ),
                        "exception_message": owner_secret,
                        "retryable": True,
                        "failure_stage": "provider_refresh",
                        "exception_type": "RuntimeError",
                        "run_id": "tenant-a-run",
                        "failure_module": (
                            "integrations_control_center.ads_auto_sync_scheduler"
                        ),
                        "failure_function": "_refresh_snapchat",
                        "failure_line": 1422,
                        "failure_path": owner_secret,
                        "traceback": owner_secret,
                        "locals": {"authorization": owner_secret},
                    },
                },
                {
                    "user_id": "tenant-b",
                    "trigger": scheduler.TRIGGER,
                    "provider": scheduler.SNAPCHAT_PROVIDER_ID,
                    "run_id": "foreign-run-b",
                    "started_at": "2026-08-12T12:00:00+00:00",
                    "summary": {
                        "account_provider_calls": [
                            {"ad_account_id": "foreign-account-b"}
                        ]
                    },
                    "error": {"error_id": "foreign-error-b"},
                },
            ],
        }
    )

    result = asyncio.run(scheduler.auto_sync_status(db, "tenant-a"))

    assert result["snapchat"] == {
        "automatic_interval_seconds": 7200,
        "automatic_interval_minutes": 120,
        "cadence_basis": "last_finished_at",
    }

    runs_projection = next(
        projection
        for name, operation, projection in db.projections
        if name == scheduler.RUNS_COLLECTION and operation == "find"
    )
    assert runs_projection["error.failure_module"] == 1
    assert runs_projection["error.failure_function"] == 1
    assert runs_projection["error.failure_line"] == 1

    assert result["providers"][scheduler.SNAPCHAT_PROVIDER_ID]["run_id"] == (
        "tenant-a-run"
    )
    owner_run = result["providers"][scheduler.SNAPCHAT_PROVIDER_ID]
    assert owner_run["status"] == "failed"
    assert owner_run["summary"]["coverage"]["data_state"] == (
        "unknown_incomplete"
    )
    assert owner_run["error"]["failure_stage"] == "provider_refresh"
    assert owner_run["error"]["exception_type"] == "RuntimeError"
    assert owner_run["error"]["run_id"] == "tenant-a-run"
    assert owner_run["error"]["failure_module"] == (
        "integrations_control_center.ads_auto_sync_scheduler"
    )
    assert owner_run["error"]["failure_function"] == "_refresh_snapchat"
    assert owner_run["error"]["failure_line"] == 1422
    assert "failure_path" not in owner_run["error"]
    assert "traceback" not in owner_run["error"]
    assert "locals" not in owner_run["error"]
    assert "message" not in owner_run["error"]
    assert "access_token" not in owner_run
    assert "raw_response_payload" not in owner_run["summary"]
    assert result["scheduler"]["last_result"] == {
        "status": "complete",
        "started_at": "2026-08-12T12:00:00+00:00",
        "finished_at": "2026-08-12T12:01:00+00:00",
    }
    assert result["scheduler"]["last_provider_outcomes"] == [
        {
            "provider": scheduler.SNAPCHAT_PROVIDER_ID,
            "status": "skipped",
            "reason": "running_elsewhere",
            "run_id": "tenant-a-run",
        }
    ]
    assert result["scheduler"]["last_error"] == {
        "code": "ads_auto_sync_cycle_failed",
        "retryable": True,
    }
    serialized = repr(result)
    assert "foreign-run-b" not in serialized
    assert "foreign-account-b" not in serialized
    assert "foreign-error-b" not in serialized
    assert owner_secret not in serialized

    malicious_location_run = deepcopy(
        db.rows[scheduler.RUNS_COLLECTION][0]
    )
    token_shaped_exception_type = "eyJhbGciOiJIUzI1NiJ9.secret.signature"
    malicious_location_run["error"].update({
        "failure_module": f"C:/private/{owner_secret}/scheduler.py",
        "failure_function": f"refresh\n{owner_secret}",
        "failure_line": True,
        "exception_type": token_shaped_exception_type,
    })
    sanitized = scheduler._safe_provider_run_status(malicious_location_run)
    assert "exception_type" not in sanitized["error"]
    assert "failure_module" not in sanitized["error"]
    assert "failure_function" not in sanitized["error"]
    assert "failure_line" not in sanitized["error"]
    assert owner_secret not in repr(sanitized)
    assert token_shaped_exception_type not in repr(sanitized)


@pytest.mark.asyncio
@pytest.mark.parametrize("target_count", [1, 8], ids=["draining", "enqueue-blocked"])
@pytest.mark.parametrize("stop", ["ownership_lost", "shutdown"])
async def test_interrupted_leased_cycle_joins_all_native_reporting_workers(monkeypatch, target_count, stop):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    db = _DB({})
    owner = "test-acquisition"
    entered, stopped, renewed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    observed = []

    async def refresh(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    @asynccontextmanager
    async def admit(*args, **kwargs):
        yield

    async def renew(_db, token, valid_until=None):
        assert token == owner
        observed.append(valid_until)
        if valid_until is not None and entered.is_set():
            renewed.set()
            if stop == "ownership_lost":
                raise scheduler._SchedulerLeaseUnconfirmed("competitor took over")
        return asyncio.get_running_loop().time() + 60

    monkeypatch.setenv("HEAVY_ADS_CONCURRENCY", "1")
    monkeypatch.setattr(scheduler, "HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(scheduler, "_targets", AsyncMock(return_value=[
        (f"user-{i}", scheduler.META_PROVIDER_ID) for i in range(target_count)
    ]))
    monkeypatch.setattr(scheduler.governor, "heavy", admit)
    monkeypatch.setattr(scheduler, "_refresh_meta", refresh)
    monkeypatch.setattr(scheduler, "_renew_lease", renew)
    task = asyncio.create_task(scheduler._run_leased_cycle(db, owner))
    try:
        await asyncio.wait_for(renewed.wait(), 3)
        if stop == "shutdown":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(scheduler._SchedulerLeaseUnconfirmed):
                await task
        assert observed[0] is None
        assert stopped.is_set()
        assert not any(t.get_name().startswith("ads-auto-sync-") for t in asyncio.all_tasks())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,seconds_remaining,expected_attempts,should_succeed", [
    ("transient", 120, 2, True), ("transient", 1, 1, False),
    ("repeated", 120, 2, False), ("lost", 120, 1, False),
])
async def test_heartbeat_retries_only_transient_failure_with_time_in_confirmed_lease(
    failure, seconds_remaining, expected_attempts, should_succeed,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from pymongo.errors import ConnectionFailure

    result = SimpleNamespace(matched_count=0 if failure == "lost" else 1)
    network_failure = ConnectionFailure("synthetic")
    responses = [result] if failure == "lost" else [network_failure, network_failure if failure == "repeated" else result]
    update = AsyncMock(side_effect=responses)
    db = {scheduler.SCHEDULER_COLLECTION: SimpleNamespace(update_one=update)}
    now = asyncio.get_running_loop().time()
    if should_succeed:
        assert await scheduler._renew_lease(db, "owner", now + seconds_remaining) > now
    else:
        with pytest.raises(scheduler._SchedulerLeaseUnconfirmed):
            await scheduler._renew_lease(db, "owner", now + seconds_remaining)
    assert update.await_count == expected_attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck", [False, True])
async def test_cycle_renews_on_target_progress_but_not_indefinitely_on_a_wedged_target(monkeypatch, stuck):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    db = _DB({})
    clock = 0.0
    ticks = asyncio.Queue()
    targets = [(f"t-{i}", scheduler.META_PROVIDER_ID) for i in range(4)]

    async def renew(_db, _owner, valid_until=None):
        nonlocal clock
        if valid_until is not None:
            clock += scheduler.ACTIVE_JOB_TTL.total_seconds() / 2
            ticks.put_nowait(clock)
        return clock + scheduler.LEASE_TTL.total_seconds()

    @asynccontextmanager
    async def admit(*args, **kwargs):
        yield

    async def work(*args, **kwargs):
        if stuck:
            await asyncio.Event().wait()
        await ticks.get()
        return {"status": "complete"}

    monkeypatch.setattr(scheduler, "monotonic", lambda: clock)
    monkeypatch.setattr(scheduler, "HEARTBEAT_SECONDS", 0.005)
    monkeypatch.setenv("HEAVY_ADS_CONCURRENCY", "1")
    monkeypatch.setattr(scheduler, "_targets", AsyncMock(return_value=targets))
    monkeypatch.setattr(scheduler.governor, "heavy", admit)
    monkeypatch.setattr(scheduler, "_refresh_meta", work)
    monkeypatch.setattr(scheduler, "_renew_lease", renew)
    cycle = scheduler._run_leased_cycle(db, "owner")
    if stuck:
        with pytest.raises(scheduler._SchedulerCycleStalled):
            await asyncio.wait_for(cycle, 3)
        assert clock == scheduler.ACTIVE_JOB_TTL.total_seconds()
    else:
        result = await asyncio.wait_for(cycle, 3)
        assert result["succeeded"] == 4
        assert clock > scheduler.ACTIVE_JOB_TTL.total_seconds()
    assert not any(t.get_name().startswith("ads-auto-sync-") for t in asyncio.all_tasks())


# These contracts replace HTTP transport only. Reporting, native account
# authorization, the typed Google client, R2 and Mongo writes all remain real.
GOOGLE_CONFIGURATION_KEY = "google_billable_media_configuration_observation"


class _GoogleConfigurationWire:
    account = "1234567890"
    owner = "configuration-owner"

    def __init__(self, db):
        self.db = db
        self.day = datetime.now(timezone.utc).date() - timedelta(days=1)
        self.requests = []
        self.clients = []
        self.native_metadata_reads = 0
        self.first_configuration_read = None
        self.spend_observed_at = None
        self.native_action = None
        self.native_entered = asyncio.Event()
        self.native_release = asyncio.Event()
        self.block_native = False
        self.spend_failure = False
        self.next_page = None
        self.unavailable_fields = set()
        self.rows = [{
            "customer": {"id": self.account, "currencyCode": "SAR", "timeZone": "Asia/Riyadh"},
            "campaign": {"id": "101", "resourceName": f"customers/{self.account}/campaigns/101",
                "status": "ENABLED", "campaignBudget": f"customers/{self.account}/campaignBudgets/201",
                "startDateTime": "2026-12-01 00:00:00", "endDateTime": "2026-12-31 23:59:59"},
            "campaignBudget": {"resourceName": f"customers/{self.account}/campaignBudgets/201",
                "period": "CUSTOM_PERIOD", "totalAmountMicros": "133456789",
                "explicitlyShared": False, "referenceCount": "1"},
        }]

    async def respond(self, request):
        import json
        import httpx

        assert request.url.host == "googleads.googleapis.com"
        assert request.method == "POST" and "mutate" not in request.url.path
        body = json.loads(request.content)
        query = body["query"]
        self.requests.append((request.url.path, deepcopy(body)))
        customer = {"id": self.account, "descriptiveName": "Synthetic native account",
            "currencyCode": "SAR", "timeZone": "Asia/Riyadh", "manager": False}
        if request.url.path.endswith("/googleAds:searchStream"):
            if "metrics.cost_micros" in query:
                if self.spend_failure:
                    return httpx.Response(503, json={"error": {"message": "synthetic reporting unavailable"}})
                return httpx.Response(200, json=[{"results": [{"customer": customer,
                    "segments": {"date": self.day.isoformat(), "hour": 2},
                    "metrics": {"costMicros": "10000000", "impressions": "100", "clicks": "4",
                        "conversions": "1", "conversionsValue": "20"}}]}])
            return httpx.Response(200, json=[{"results": [{"customer": customer}]}])
        assert request.url.path.endswith(("/googleAds:search", "/googleAdsFields:search"))
        if request.url.path.endswith("/googleAdsFields:search"):
            names = query.split("WHERE name IN (", 1)[1].rstrip(")").split(",")
            return httpx.Response(200, json={"results": [
                {"name": name.strip().strip("'"), "selectable": name.strip().strip("'") not in self.unavailable_fields}
                for name in names]})
        if " FROM customer " in query:
            self.native_metadata_reads += 1
            if self.first_configuration_read is None:
                self.first_configuration_read = datetime.now(timezone.utc)
                account = await self.db.mezan_integration_accounts_v2.find_one({"user_id": self.owner})
                self.spend_observed_at = account["last_observed_at"]
            self.native_entered.set()
            if self.block_native:
                await self.native_release.wait()
            if self.native_action:
                await self.native_action("metadata", self.native_metadata_reads, customer)
            return httpx.Response(200, json={"results": [{"customer": customer}], "totalResultsCount": "1"})
        assert " FROM campaign " in query and "REMOVED" in query and "LIMIT 501" in query
        assert "metrics." not in query
        if self.native_action:
            await self.native_action("campaign", 0, customer)
        response = {"results": deepcopy(self.rows), "totalResultsCount": str(len(self.rows))}
        if self.next_page is not None:
            response["nextPageToken"] = self.next_page
        return httpx.Response(200, json=response)

    async def refresh(self, *, cycle_start=None):
        return await scheduler._refresh_google(self.db, user_id=self.owner,
            start_date=self.day, end_date=self.day,
            now=cycle_start or datetime.now(timezone.utc))


@pytest.fixture
def google_configuration_mongo_uri():
    import os

    uri = os.environ.get("GOOGLE_ADS_TEST_MONGO_URI")
    if not uri and os.environ.get("ADS_LEASE_TEST_MONGO_PORT"):
        uri = f"mongodb://127.0.0.1:{int(os.environ['ADS_LEASE_TEST_MONGO_PORT'])}/?directConnection=true"
    if not uri:
        pytest.skip("set the existing loopback Google/ads-lease Mongo test setting")
    if not uri.startswith(("mongodb://127.0.0.1:", "mongodb://localhost:")):
        raise ValueError("Google configuration contracts require disposable loopback Mongo")
    return uri


@pytest.fixture
def google_configuration_wire(monkeypatch, google_configuration_mongo_uri):
    from contextlib import asynccontextmanager
    from cryptography.fernet import Fernet
    import httpx
    from motor.motor_asyncio import AsyncIOMotorClient
    from uuid import uuid4
    from integrations_control_center import google_oauth_security as oauth

    monkeypatch.setenv("GOOGLE_TOKEN_ENC_KEY", Fernet.generate_key().decode("ascii"))
    for name, value in {
        "GOOGLE_OAUTH_CLIENT_ID": "synthetic-client", "GOOGLE_OAUTH_CLIENT_SECRET": "synthetic-secret",
        "GOOGLE_OAUTH_REDIRECT_URI": "https://example.invalid/callback", "JWT_SECRET": "synthetic-jwt-secret",
        "GOOGLE_ADS_DEVELOPER_TOKEN": "synthetic-developer", "GOOGLE_ADS_API_VERSION": "v25",
        "GOOGLE_ADS_REPORTING_SYNC_ENABLED": "true",
    }.items():
        monkeypatch.setenv(name, value)
    real_client = httpx.AsyncClient

    @asynccontextmanager
    async def opened():
        mongo = AsyncIOMotorClient(google_configuration_mongo_uri, tz_aware=True, serverSelectionTimeoutMS=2000)
        name = "synthetic_google_configuration_" + uuid4().hex
        db = mongo[name]
        wire = _GoogleConfigurationWire(db)
        wire.http_client = real_client

        def client(*args, **kwargs):
            assert kwargs.get("transport") is None
            kwargs["transport"] = httpx.MockTransport(wire.respond)
            value = real_client(*args, **kwargs)
            wire.clients.append(value)
            return value

        monkeypatch.setattr(httpx, "AsyncClient", client)
        try:
            await db.users.insert_one({"id": wire.owner, "role": "owner", "is_active": True})
            await db.mezan_integrations_v2.insert_one({"user_id": wire.owner, "provider": "google_ads",
                "connection_status": "connected", "connection_provenance": "api_connection",
                "account_selection_configured": True, "selected_account_ids": [wire.account]})
            await db.mezan_integration_accounts_v2.insert_many([
                {"user_id": wire.owner, "provider": "google_ads", "ad_account_id": wire.account,
                 "external_account_id": wire.account, "currency": "SAR", "timezone": "Asia/Riyadh",
                 "connection_status": "connected", "connection_provenance": "api_connection", "mezan_selected": True},
                {"user_id": "foreign-owner", "provider": "google_ads", "ad_account_id": wire.account,
                 "external_account_id": wire.account, "currency": "USD", "timezone": "America/New_York",
                 "connection_status": "connected", "connection_provenance": "api_connection", "mezan_selected": True},
            ])
            await db[oauth.GOOGLE_CREDENTIALS_COLLECTION].insert_one({"user_id": wire.owner,
                "scope": ["https://www.googleapis.com/auth/adwords"], "google_subject": "synthetic-subject",
                "access_token_ciphertext": oauth.encrypt_google_token("synthetic-access"),
                "refresh_token_ciphertext": oauth.encrypt_google_token("synthetic-refresh"),
                "expires_at": datetime.now(timezone.utc) + timedelta(hours=2)})
            await db.synthetic_financial_guard.insert_one({"value": "unchanged"})
            yield wire
        finally:
            for value in wire.clients:
                await value.aclose()
            await mongo.drop_database(name)
            mongo.close()

    return opened


@pytest.mark.asyncio
async def test_google_sync_observes_new_native_configuration_without_relabelling_spend(google_configuration_wire):
    import json

    async with google_configuration_wire() as wire:
        cycle_start = datetime.now(timezone.utc) - timedelta(minutes=3)
        result = await wire.refresh(cycle_start=cycle_start)
        assert result["status"] == "complete" and result["provider_calls"] == 2
        capsule = result[GOOGLE_CONFIGURATION_KEY]
        assert capsule["status"] == "available"
        assert capsule["observation_kind"] == "new_native_account_configuration_read"
        assert capsule["scope"] == "billable_media_lifetime_upper_bound"
        assert capsule["authority_eligible"] is False and capsule["global_budget_evidence_complete"] is False
        assert capsule["all_account_completeness_proven"] is False
        assert capsule["non_atomic"] is True and capsule["externally_mutable"] is True
        assert capsule["bounds_are_independent"] is False and capsule["bounds_may_be_added_as_accounting_facts"] is False
        assert capsule["excluded_costs"] == ["taxes", "provider_or_payment_fees"]
        account, = capsule["accounts"]
        assert account["account_id"] == wire.account and account["currency_native"] == "SAR"
        assert account["billable_media_lifetime_upper_bound_native"] == "133.456789"
        assert account["conservative_remaining_upper_bound_native"] == "133.456789"
        assert account["conservative_reporting_lag_upper_bound_native"] == "133.456789"
        observed = datetime.fromisoformat(account["observed_at"])
        assert cycle_start < observed <= wire.first_configuration_read
        saved_account = await wire.db.mezan_integration_accounts_v2.find_one({"user_id": wire.owner})
        assert saved_account["last_observed_at"] == wire.spend_observed_at
        assert wire.native_metadata_reads == 3 and len(wire.requests) == 7
        run = await wire.db[scheduler.RUNS_COLLECTION].find_one({"run_id": result["run_id"]})
        assert run["summary"][GOOGLE_CONFIGURATION_KEY] == capsule
        status = await scheduler.auto_sync_status(wire.db, wire.owner)
        assert status["providers"]["google_ads"]["summary"][GOOGLE_CONFIGURATION_KEY] == capsule
        assert (await wire.db.synthetic_financial_guard.find_one({}))["value"] == "unchanged"
        foreign = await wire.db.mezan_integration_accounts_v2.find_one({"user_id": "foreign-owner"})
        assert "last_observed_at" not in foreign
        assert all(value.is_closed for value in wire.clients)
        encoded = json.dumps(result, allow_nan=False)
        assert not any(value in encoded for value in ["synthetic-access", "synthetic-refresh", "synthetic-subject",
            "refresh_token_ciphertext", "auth_epoch", "budget_partition"])


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["daily", "missing_total"])
async def test_google_optional_configuration_failure_preserves_native_spend(google_configuration_wire, invalid):
    async with google_configuration_wire() as wire:
        if invalid == "daily":
            wire.rows[0]["campaignBudget"].update(period="DAILY", amountMicros="30000000")
            wire.rows[0]["campaignBudget"].pop("totalAmountMicros")
        else:
            wire.rows[0]["campaignBudget"].pop("totalAmountMicros")
        result = await wire.refresh()
        assert result["status"] == "complete" and result["errors_count"] == 0
        capsule = result[GOOGLE_CONFIGURATION_KEY]
        assert capsule["status"] == "unavailable" and capsule["accounts"] == []
        assert capsule["authority_eligible"] is False
        daily = await wire.db.mezan_google_ads_performance_daily_v2.find_one({"user_id": wire.owner})
        assert daily["spend_native"] == 10 and daily["spend_sar"] == 10
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
async def test_google_original_reporting_failure_does_not_read_configuration(google_configuration_wire):
    async with google_configuration_wire() as wire:
        wire.spend_failure = True
        result = await wire.refresh()
        assert result["status"] == "failed" and result["errors_count"] == 1
        assert wire.native_metadata_reads == 0 and len(wire.requests) == 2
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    "credential", "credential_before_receipt", "owner", "connection", "account", "replacement",
    "manager", "selection", "run_status", "run_date", "currency_before_r2", "timezone_after_r2",
])
async def test_google_configuration_rechecks_native_owner_account_epoch_and_run(google_configuration_wire, changed):
    async with google_configuration_wire() as wire:
        mutated = False

        async def change(stage, number, customer):
            nonlocal mutated
            if changed == "currency_before_r2" and stage == "metadata" and number >= 2:
                customer["currencyCode"] = "USD"
                return
            if changed == "timezone_after_r2" and stage == "metadata" and number == 3:
                customer["timeZone"] = "UTC"
                return
            when = (stage == "metadata" and number == 1) if changed == "credential_before_receipt" else stage == "campaign"
            if not when or mutated:
                return
            mutated = True
            owner = {"user_id": wire.owner}
            if changed in {"credential", "credential_before_receipt"}:
                await wire.db.mezan_google_oauth_credentials_v2.update_one(owner, {"$set": {"google_subject": "relinked-subject"}})
            elif changed == "owner":
                await wire.db.users.update_one({"id": wire.owner}, {"$set": {"disabled": True}})
            elif changed == "connection":
                await wire.db.mezan_integrations_v2.update_one(owner, {"$set": {"connection_status": "disconnected"}})
            elif changed == "account":
                await wire.db.mezan_integration_accounts_v2.update_one(owner, {"$set": {"connection_status": "disconnected"}})
            elif changed == "replacement":
                row = await wire.db.mezan_integration_accounts_v2.find_one(owner)
                await wire.db.mezan_integration_accounts_v2.delete_one({"_id": row.pop("_id")})
                await wire.db.mezan_integration_accounts_v2.insert_one(row)
            elif changed == "manager":
                await wire.db.mezan_integration_accounts_v2.update_one(owner, {"$set": {"login_customer_id": "0987654321"}})
            elif changed == "selection":
                await wire.db.mezan_integrations_v2.update_one(owner, {"$set": {"selected_account_ids": []}})
            elif changed == "run_status":
                await wire.db[scheduler.RUNS_COLLECTION].update_one(owner, {"$set": {"status": "failed"}})
            elif changed == "run_date":
                await wire.db[scheduler.RUNS_COLLECTION].update_one(owner, {"$set": {"summary.date_to": "2020-01-01"}})

        wire.native_action = change
        result = await wire.refresh()
        assert result["status"] == "complete" and result["errors_count"] == 0
        assert result[GOOGLE_CONFIGURATION_KEY]["status"] == "unavailable"
        assert result[GOOGLE_CONFIGURATION_KEY]["accounts"] == []
        saved = await wire.db[scheduler.RUNS_COLLECTION].find_one({"run_id": result["run_id"]})
        assert saved["summary"][GOOGLE_CONFIGURATION_KEY]["status"] == "unavailable"
        daily = await wire.db.mezan_google_ads_performance_daily_v2.find_one({"user_id": wire.owner})
        assert daily["spend_native"] == 10 and daily["spend_sar"] == 10
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
async def test_google_configuration_final_running_cas_cannot_reinsert_positive_capsule(google_configuration_wire):
    async with google_configuration_wire() as wire:
        raw = wire.db
        attempted = []

        class RunCollection:
            def __getattr__(self, key):
                return getattr(raw[scheduler.RUNS_COLLECTION], key)

            async def update_one(self, query, update, *args, **kwargs):
                capsule = update.get("$set", {}).get("summary", {}).get(GOOGLE_CONFIGURATION_KEY)
                if capsule and capsule["status"] == "available":
                    attempted.append(deepcopy(query))
                    # A real Mongo write wins immediately before the native CAS.
                    await raw[scheduler.RUNS_COLLECTION].update_one({"run_id": query["run_id"]},
                        {"$set": {"status": "failed"}})
                return await raw[scheduler.RUNS_COLLECTION].update_one(query, update, *args, **kwargs)

        class Database:
            def __getitem__(self, name):
                return RunCollection() if name == scheduler.RUNS_COLLECTION else raw[name]

            def __getattr__(self, name):
                return getattr(raw, name)

        wire.db = Database()
        result = await wire.refresh()
        assert len(attempted) == 1 and attempted[0]["status"] == "running"
        assert attempted[0]["user_id"] == wire.owner and "_id" in attempted[0]
        assert attempted[0]["summary.date_from"] == wire.day.isoformat()
        assert result["status"] == "complete"
        assert result[GOOGLE_CONFIGURATION_KEY]["status"] == "unavailable"
        assert result[GOOGLE_CONFIGURATION_KEY]["reason"] == "configuration_source_changed"
        saved = await raw[scheduler.RUNS_COLLECTION].find_one({"run_id": result["run_id"]})
        assert saved["summary"][GOOGLE_CONFIGURATION_KEY]["status"] == "unavailable"
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["501", "pagination", "missing_required_field", "packet_size", "native_http"])
async def test_google_configuration_keeps_existing_native_read_bounds(google_configuration_wire, invalid):
    import httpx

    async with google_configuration_wire() as wire:
        if invalid == "501":
            wire.rows = [deepcopy(wire.rows[0]) for _ in range(501)]
        elif invalid == "pagination":
            wire.next_page = "synthetic-next-page"
        elif invalid == "missing_required_field":
            wire.unavailable_fields = {"campaign_budget.period"}
        elif invalid == "packet_size":
            wire.rows[0]["campaign"]["name"] = "x" * (2 * 1024 * 1024)
        else:
            async def fail(stage, *_args):
                if stage == "metadata":
                    raise httpx.ReadTimeout("synthetic-private-provider-payload")
            wire.native_action = fail
        result = await wire.refresh()
        assert result["status"] == "complete" and result["provider_calls"] == 2
        assert result[GOOGLE_CONFIGURATION_KEY]["status"] == "unavailable"
        assert result[GOOGLE_CONFIGURATION_KEY]["accounts"] == []
        campaigns = [body for _path, body in wire.requests if " FROM campaign " in body["query"]]
        assert len(campaigns) == (0 if invalid in {"missing_required_field", "native_http"} else 1)
        assert all("LIMIT 501" in body["query"] for body in campaigns)
        assert all("pageToken" not in body for _path, body in wire.requests)
        assert all(value.is_closed for value in wire.clients)
        assert "synthetic-private-provider-payload" not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("outer_deadline", [False, True])
async def test_google_configuration_cancellation_propagates_and_closes_native_clients(google_configuration_wire, outer_deadline):
    async with google_configuration_wire() as wire:
        wire.block_native = True
        task = asyncio.create_task(wire.refresh())
        try:
            await asyncio.wait_for(wire.native_entered.wait(), 5)
            if outer_deadline:
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(task, .02)
            else:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert all(value.is_closed for value in wire.clients)
            run = await wire.db[scheduler.RUNS_COLLECTION].find_one({"user_id": wire.owner})
            assert run["status"] == "running" and GOOGLE_CONFIGURATION_KEY not in run["summary"]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_google_configuration_optional_window_uses_original_run_expiry(google_configuration_wire):
    async with google_configuration_wire() as wire:
        wire.block_native = True
        started = datetime.now(timezone.utc) - scheduler.ACTIVE_JOB_TTL + timedelta(seconds=3)
        # If setup consumes the remaining lease, refusing before HTTP is also
        # valid. Ignoring expiry would instead block for the full 15s window.
        result = await asyncio.wait_for(wire.refresh(cycle_start=started), 10)
        assert result["status"] == "complete"
        assert result[GOOGLE_CONFIGURATION_KEY]["reason"] == "configuration_window_expired"
        run = await wire.db[scheduler.RUNS_COLLECTION].find_one({"run_id": result["run_id"]})
        assert datetime.fromisoformat(run["lock_expires_at"]) == started + scheduler.ACTIVE_JOB_TTL
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", ["naive", "future"])
async def test_google_configuration_does_not_requalify_invalid_observation_clock(google_configuration_wire, monkeypatch, clock):
    async with google_configuration_wire() as wire:
        actual = datetime.now(timezone.utc)
        monkeypatch.setattr(scheduler, "_utcnow", lambda: actual.replace(tzinfo=None) if clock == "naive" else actual + timedelta(seconds=10))
        result = await wire.refresh(cycle_start=actual)
        assert result["status"] == "complete" and result[GOOGLE_CONFIGURATION_KEY]["status"] == "unavailable"
        assert result[GOOGLE_CONFIGURATION_KEY]["accounts"] == []
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
async def test_google_configuration_safe_summary_and_status_never_echo_private_packet(google_configuration_wire):
    async with google_configuration_wire() as wire:
        result = await wire.refresh()
        capsule = result[GOOGLE_CONFIGURATION_KEY]
        assert capsule["status"] == "available"
        capsule["credential"] = "private-secret"
        capsule["accounts"][0]["refresh_token_ciphertext"] = "private-secret"
        safe = scheduler._safe_summary(result)[GOOGLE_CONFIGURATION_KEY]
        assert "private-secret" not in repr(safe)
        malicious = deepcopy(result)
        malicious[GOOGLE_CONFIGURATION_KEY]["authority_eligible"] = True
        refused = scheduler._safe_summary(malicious)[GOOGLE_CONFIGURATION_KEY]
        assert refused["status"] == "unavailable" and refused["authority_eligible"] is False
        assert refused["accounts"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed_reason", [[], {}], ids=["list", "object"])
async def test_google_native_status_keeps_malformed_cached_reason_unavailable(google_configuration_wire, malformed_reason):
    import httpx
    from fastapi import FastAPI

    async with google_configuration_wire() as wire:
        result = await wire.refresh()
        await wire.db[scheduler.RUNS_COLLECTION].update_one({"run_id": result["run_id"]}, {"$set": {
            "summary." + GOOGLE_CONFIGURATION_KEY: {"status": "unavailable", "reason": malformed_reason,
                "private_payload": "synthetic-private-cache"},
        }})
        saved = await wire.db[scheduler.RUNS_COLLECTION].find_one({"run_id": result["run_id"]})
        owner_checks = []

        async def current_user():
            return {"id": wire.owner, "role": "owner"}

        def require_owner(user):
            assert user["role"] == "owner"
            owner_checks.append(user["id"])
            return user

        app, router = FastAPI(), APIRouter(prefix="/v2")
        scheduler.attach_ads_auto_sync_scheduler(router, wire.db, current_user, require_owner)
        app.include_router(router)
        # No lifespan/startup worker runs. This is the existing owner-only GET.
        async with wire.http_client(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                    base_url="http://test") as client:
            response = await client.get("/v2/ads-auto-sync/status")
        assert response.status_code == 200
        assert owner_checks == [wire.owner]
        capsule = response.json()["providers"]["google_ads"]["summary"][GOOGLE_CONFIGURATION_KEY]
        assert capsule["status"] == "unavailable" and capsule["reason"] == "native_configuration_unavailable"
        assert capsule["accounts"] == [] and capsule["authority_eligible"] is False
        assert "synthetic-private-cache" not in response.text
        assert await wire.db[scheduler.RUNS_COLLECTION].find_one({"run_id": result["run_id"]}) == saved
        assert len(wire.requests) == 7
