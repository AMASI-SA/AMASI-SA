"""Server-side five-minute advertising refresh for Mezan V2.

This task runs in the backend process and therefore continues when every browser
window is closed.  A Mongo lease makes it safe with multiple workers/restarts.
Only provider analytical facts are refreshed; campaigns, accounting and Qoyod
are never mutated.
"""
from __future__ import annotations

import asyncio
import latency_evidence
import logging
import os
import re
import socket
import uuid
from contextlib import AsyncExitStack, suppress
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from time import monotonic
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Depends
from pymongo import ReturnDocument
from pymongo.errors import ConnectionFailure, DuplicateKeyError
from resource_governor import ResourcePressure, StageMetric, governor

from .meta_native_reporting import (
    META_REPORTING_SOURCE_MODE,
    MetaReportingError,
    MetaReportingSyncInput,
    meta_reporting_enabled,
    run_meta_reporting_sync,
)
from .meta_oauth_security import META_PROVIDER_ID, meta_oauth_configured
from .dashboard_ads_platform_refresh import (
    _refresh_meta_hourly,
    _refresh_tiktok_hourly,
    _safe_timezone as _hourly_timezone_name,
)
from .google_ads_reporting import (
    GOOGLE_ADS_PROVIDER_ID,
    GOOGLE_ADS_REPORTING_SOURCE_MODE,
    GoogleAdsReportingError,
    google_ads_reporting_enabled,
    run_google_ads_reporting_sync,
)
from .google_oauth_security import google_oauth_configured
from .tiktok_native_reporting import (
    TIKTOK_REPORTING_SOURCE_MODE,
    TikTokReportingError,
    TikTokReportingSyncInput,
    run_tiktok_reporting_sync,
    tiktok_reporting_enabled,
)
from .tiktok_oauth_security import TIKTOK_PROVIDER_ID, tiktok_oauth_configured
from . import snapchat_account_hourly_refresh as snapchat_hourly
from .snapchat_account_hourly_refresh import ACCOUNT_REFRESH_SOURCE_MODE
from .snapchat_account_selection import (
    _load_canonical_scheduler_accounts,
)
from .snapchat_native_data_common import (
    BUSINESS_TIMEZONE,
    SNAPCHAT_PROVIDER_ID,
    SnapchatNativeSyncError,
    SnapchatSyncContext,
    _collection,
    _timezone,
    ensure_snapchat_native_sync_indexes,
    snapchat_native_sync_enabled,
)
from .snapchat_oauth_security import snapchat_oauth_configured
from .snapchat_distributed_lease import (
    DEFAULT_LEASE_TTL as SNAPCHAT_LEASE_TTL,
    SnapchatLeaseHandle,
    acquire_snapchat_lease,
    bind_run_to_lease,
    release_snapchat_lease,
    renew_snapchat_lease,
)

logger = logging.getLogger(__name__)

ENABLED_ENV = "MEZAN_ADS_AUTO_SYNC_ENABLED"
INTERVAL_ENV = "MEZAN_ADS_AUTO_SYNC_INTERVAL_SECONDS"
ROLLING_DAYS_ENV = "MEZAN_ADS_AUTO_SYNC_DAYS"
STARTUP_DELAY_ENV = "MEZAN_ADS_AUTO_SYNC_STARTUP_DELAY_SECONDS"

DEFAULT_INTERVAL_SECONDS = 300
MIN_INTERVAL_SECONDS = 300
MAX_INTERVAL_SECONDS = 3600
# Snapchat's Ads API is more rate-limited than Meta/Google, and its
# analytics_refresh does per-hour fetches per selected account.  Enforce a
# provider-scoped two-hour cadence even when the global
# scheduler tick is faster – the distributed lease is the real guarantee
# against concurrent runs across replicas, but the cadence gate prevents
# needless attempts.
SNAPCHAT_MIN_INTERVAL_SECONDS_ENV = "MEZAN_ADS_AUTO_SYNC_SNAPCHAT_INTERVAL_SECONDS"
# The owner selected two hours. Normalize surviving ten-minute environment
# values too, so a stale deployment setting cannot retain continuous polling.
SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT = 7200
SNAPCHAT_MIN_INTERVAL_SECONDS_FLOOR = 7200
SNAPCHAT_MIN_INTERVAL_SECONDS_CEILING = 7200
SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_ENV = (
    "MEZAN_ADS_AUTO_SYNC_SNAPCHAT_ACCOUNT_TIMEOUT_SECONDS"
)
# Keep the per-account watchdog below the 25-minute distributed lease.  Two
# selected accounts normally finish in a few minutes; ten minutes gives one
# account ample provider/pagination headroom while ensuring a cancelled or
# wedged provider coroutine cannot leave the canonical run permanently active.
SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_DEFAULT = 600
SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_FLOOR = 60
SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_CEILING = 1200
DEFAULT_ROLLING_DAYS = 2
MAX_ROLLING_DAYS = 7
CAMPAIGN_AI_EXECUTION_PROOF_DAYS = 3
DEFAULT_STARTUP_DELAY_SECONDS = 45
HEARTBEAT_SECONDS = 15
LEASE_TTL = timedelta(minutes=25)
ACTIVE_JOB_TTL = timedelta(minutes=25)
# Tolerate small replica/provider clock differences without allowing a
# malformed future timestamp to keep a tenant's scheduler gate closed forever.
RUN_CLOCK_SKEW_TOLERANCE = timedelta(minutes=5)

SCHEDULER_COLLECTION = "mezan_ads_auto_sync_scheduler_v2"
SCHEDULER_ID = "ads-v2-server-scheduler"
RUNS_COLLECTION = "mezan_integration_sync_runs_v2"
ERRORS_COLLECTION = "mezan_integration_errors_v2"
TRIGGER = "server_scheduler_5m"
META_RUN_TYPE = "meta_reporting_async"
SNAP_RUN_TYPE = "analytics_refresh"
TIKTOK_RUN_TYPE = "tiktok_reporting_async"
GOOGLE_RUN_TYPE = "google_ads_reporting_async"
GOOGLE_CONFIGURATION_KEY = "google_billable_media_configuration_observation"
ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("complete", "partial", "failed", "skipped")
SCHEDULER_OUTCOME_REASONS = frozenset({
    "disabled",
    "cadence_gate_10m",
    "cadence_gate_2h",
    "running_elsewhere",
    "sync_in_progress",
})
SNAPCHAT_PERFORMANCE_RESULT_KEYS = (
    "ad_squad_performance",
    "ad_performance",
)
SNAPCHAT_FAILURE_STAGES = frozenset({
    "integration_account_credential_proof",
    "selected_accounts_load",
    "fact_storage_prepare",
    "credential_decrypt_or_refresh",
    "provider_refresh",
    "fact_write",
    "account_state_persist",
    "coverage_aggregation",
    "integration_state_persist",
    "run_finalize",
    "decision_outcomes_evaluation",
})
SNAPCHAT_DEFAULT_FAILURE_STAGE = "integration_account_credential_proof"
SNAPCHAT_FAILURE_MODULE_PREFIX = "integrations_control_center"
SNAPCHAT_FAILURE_MODULE_LIMIT = 160
SNAPCHAT_FAILURE_FUNCTION_LIMIT = 80
SNAPCHAT_FAILURE_LINE_LIMIT = 1_000_000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _safe_ascii_identifier(value: Any, *, limit: int) -> str | None:
    if (
        isinstance(value, str)
        and value == value.strip()
        and 1 <= len(value) <= limit
        and value.isascii()
        and (value[0].isalpha() or value[0] == "_")
        and all(character.isalnum() or character == "_" for character in value)
    ):
        return value
    return None


def _safe_exception_type(exc: BaseException) -> str:
    try:
        name = type(exc).__name__
    except Exception:  # noqa: BLE001
        return "Exception"
    safe_name = _safe_ascii_identifier(name, limit=80)
    if safe_name:
        return safe_name
    return "Exception"


def _safe_failure_location_values(
    module: Any,
    function: Any,
    line: Any,
) -> dict[str, Any]:
    if (
        not isinstance(module, str)
        or module != module.strip()
        or not module
        or len(module) > SNAPCHAT_FAILURE_MODULE_LIMIT
        or not module.isascii()
    ):
        return {}
    module_parts = module.split(".")
    if (
        module_parts[0] != SNAPCHAT_FAILURE_MODULE_PREFIX
        or any(
            not part
            or not (part[0].isalpha() or part[0] == "_")
            or any(not (character.isalnum() or character == "_") for character in part)
            for part in module_parts
        )
    ):
        return {}
    if (
        _safe_ascii_identifier(
            function,
            limit=SNAPCHAT_FAILURE_FUNCTION_LIMIT,
        )
        is None
    ):
        return {}
    if (
        isinstance(line, bool)
        or not isinstance(line, int)
        or not (1 <= line <= SNAPCHAT_FAILURE_LINE_LIMIT)
    ):
        return {}
    return {
        "failure_module": module,
        "failure_function": function,
        "failure_line": int(line),
    }


def _safe_failure_location(exc: BaseException) -> dict[str, Any]:
    """Return the deepest scheduler-package frame without source, path or locals."""
    try:
        current = exc.__traceback__
    except Exception:  # noqa: BLE001
        return {}
    candidate: dict[str, Any] = {}
    traversed = 0
    while current is not None and traversed < 64:
        traversed += 1
        try:
            frame = current.tb_frame
            location = _safe_failure_location_values(
                frame.f_globals.get("__name__"),
                frame.f_code.co_name,
                current.tb_lineno,
            )
            next_traceback = current.tb_next
        except Exception:  # noqa: BLE001
            break
        if location:
            candidate = location
        current = next_traceback
    return candidate


def _iso(value: datetime | None = None) -> str:
    return (value or _utcnow()).astimezone(timezone.utc).isoformat()


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        parsed = default
    return min(max(parsed, minimum), maximum)


def auto_sync_enabled() -> bool:
    raw = str(os.environ.get(ENABLED_ENV, "true")).strip().lower()
    return raw not in {"0", "false", "off", "no", "disabled"}


def interval_seconds() -> int:
    return _bounded_int(
        os.environ.get(INTERVAL_ENV),
        default=DEFAULT_INTERVAL_SECONDS,
        minimum=MIN_INTERVAL_SECONDS,
        maximum=MAX_INTERVAL_SECONDS,
    )


def rolling_days() -> int:
    return _bounded_int(
        os.environ.get(ROLLING_DAYS_ENV),
        default=DEFAULT_ROLLING_DAYS,
        minimum=1,
        maximum=MAX_ROLLING_DAYS,
    )


def snapchat_account_refresh_timeout_seconds() -> int:
    return _bounded_int(
        os.environ.get(SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_ENV),
        default=SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_DEFAULT,
        minimum=SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_FLOOR,
        maximum=SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_CEILING,
    )


async def _await_snapchat_account_refresh(
    awaitable: Any,
    *,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Bound one account refresh and fail closed when provider work wedges."""

    timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(snapchat_account_refresh_timeout_seconds())
    )
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout)
    except TimeoutError as exc:
        raise SnapchatNativeSyncError(
            "snapchat_provider_refresh_timeout",
            "Snapchat account refresh exceeded the bounded execution window.",
            status_code=504,
            retryable=True,
            result={
                "coverage": {
                    "status": "incomplete",
                    "data_state": "unknown_incomplete",
                    "expected_requests": 1,
                    "completed_requests": 0,
                }
            },
        ) from exc


def startup_delay_seconds() -> int:
    return _bounded_int(
        os.environ.get(STARTUP_DELAY_ENV),
        default=DEFAULT_STARTUP_DELAY_SECONDS,
        minimum=5,
        maximum=600,
    )


def riyadh_date_range(now: datetime, days: int) -> tuple[date, date]:
    current = now.astimezone(_timezone(BUSINESS_TIMEZONE)).date()
    return current - timedelta(days=days - 1), current


def _tiktok_scheduler_state() -> dict[str, Any]:
    configured = tiktok_oauth_configured()
    enabled = configured and tiktok_reporting_enabled()
    if enabled:
        return {
            "mode": "native_polling",
            "status": "native_polling",
            "native_polling": True,
            "reason": None,
        }
    return {
        "mode": "automatic_webhook_feed",
        "status": "automatic_webhook_feed",
        "native_polling": False,
        "reason": (
            "native_reporting_disabled"
            if configured
            else "awaiting_tiktok_oauth_approval"
        ),
    }


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:10]}"


@latency_evidence.timed("mongo_cursor_await")
async def _to_list(cursor: Any, length: int) -> list[dict[str, Any]]:
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(length=length)
    return [row async for row in cursor]


async def _targets(db: Any) -> list[tuple[str, str]]:
    cursor = _collection(db, "mezan_integrations_v2").find(
        {
            "provider": {"$in": [
                META_PROVIDER_ID,
                TIKTOK_PROVIDER_ID,
                GOOGLE_ADS_PROVIDER_ID,
            ]},
            "connection_status": "connected",
            "connection_provenance": "api_connection",
        },
        {"_id": 0, "user_id": 1, "provider": 1},
    )
    pairs: set[tuple[str, str]] = set()
    for row in await _to_list(cursor, 2000):
        user_id = str(row.get("user_id") or "").strip()
        provider = str(row.get("provider") or "").strip()
        if user_id and provider in {
            META_PROVIDER_ID,
            TIKTOK_PROVIDER_ID,
            GOOGLE_ADS_PROVIDER_ID,
        }:
            pairs.add((user_id, provider))

    # Migrated Snapchat integrations can predate connection_provenance.  Keep
    # discovery read-only and broad across connected tenants; the exact
    # selected-account and credential proof is repeated after the durable run
    # starts and immediately before any provider or fact writer is reached.
    snapchat_cursor = _collection(db, "mezan_integrations_v2").find(
        {
            "provider": SNAPCHAT_PROVIDER_ID,
            "connection_status": "connected",
        },
        {"_id": 0, "user_id": 1},
    )
    snapchat_user_ids = {
        value
        for row in await _to_list(snapchat_cursor, 2000)
        if isinstance((value := row.get("user_id")), str)
        and value
        and value == value.strip()
    }
    for user_id in snapchat_user_ids:
        pairs.add((user_id, SNAPCHAT_PROVIDER_ID))
    return sorted(pairs)


async def _active_run(
    db: Any,
    *,
    user_id: str,
    provider: str,
    now: datetime,
) -> dict[str, Any] | None:
    runs = _collection(db, RUNS_COLLECTION)
    active = await runs.find_one(
        {
            "user_id": user_id,
            "provider": provider,
            "status": {"$in": list(ACTIVE_STATUSES)},
        },
        {"_id": 0, "run_id": 1, "started_at": 1, "created_at": 1},
        sort=[("started_at", -1), ("created_at", -1)],
    )
    if not active:
        return None
    current = now.astimezone(timezone.utc)
    marker = _parse_datetime(active.get("started_at") or active.get("created_at"))
    if (
        marker
        and current - ACTIVE_JOB_TTL <= marker
        and marker <= current + RUN_CLOCK_SKEW_TOLERANCE
    ):
        return active
    await runs.update_one(
        {
            "user_id": user_id,
            "provider": provider,
            "run_id": active.get("run_id"),
            "status": {"$in": list(ACTIVE_STATUSES)},
        },
        {
            "$set": {
                "status": "failed",
                "finished_at": _iso(now),
                "error": {
                    "code": "scheduled_sync_stale_job_recovered",
                    "message": "A stale advertising refresh was released.",
                    "retryable": True,
                },
            }
        },
    )
    return None


async def _start_run(
    db: Any,
    *,
    user_id: str,
    provider: str,
    run_type: str,
    source_mode: str,
    start_date: date,
    end_date: date,
    now: datetime,
) -> str:
    run_id = str(uuid.uuid4())
    await _collection(db, RUNS_COLLECTION).insert_one(
        {
            "run_id": run_id,
            "user_id": user_id,
            "provider": provider,
            "run_type": run_type,
            "status": "running",
            "trigger": TRIGGER,
            "created_at": _iso(now),
            "started_at": _iso(now),
            "finished_at": None,
            "lock_expires_at": _iso(now + ACTIVE_JOB_TTL),
            "source_mode": source_mode,
            "summary": {
                "date_from": start_date.isoformat(),
                "date_to": end_date.isoformat(),
                "source_only": True,
                "provider_write_reached": False,
                "campaign_write_reached": False,
                "accounting_write_reached": False,
                "qoyod_write_reached": False,
            },
            "error": None,
        }
    )
    return run_id


def _meta_hourly_observation(value: Any) -> dict[str, Any]:
    """Keep the existing Meta producer's diagnostics, never provider payloads."""
    row = value if isinstance(value, dict) else {}
    status = row.get("status")
    saved = _strict_nonnegative_int(row.get("hourly_rows_saved"))
    count = _strict_nonnegative_int(row.get("errors_count"))
    raw_samples = row.get("error_samples", [])
    skipped = status == "skipped" and row.get("reason") == "disabled"
    valid = (isinstance(value, dict) and row.get("provider") == META_PROVIDER_ID
             and isinstance(raw_samples, list) and (
                 (isinstance(status, str) and status in {"complete", "partial", "failed"}
                  and saved is not None and count is not None)
                 or (skipped and (row.get("hourly_rows_saved") is None or saved is not None)
                     and ("errors_count" not in row or count is not None))))
    samples = []
    for item in raw_samples[:10] if isinstance(raw_samples, list) else []:
        if not isinstance(item, dict):
            valid = False
            continue
        code = _safe_status_identifier(item.get("code"))
        if code is None:
            valid = False
            continue
        sample = {"kind": "hourly", "code": code}
        if "ad_account_id" in item:
            account = _safe_status_identifier(item["ad_account_id"])
            if account is None:
                valid = False
            else:
                sample["ad_account_id"] = account
        samples.append(sample)
    count = max(count or 0, len(raw_samples) if isinstance(raw_samples, list) else 0)
    zone = row.get("timezone")
    zone_valid = (isinstance(zone, str) and len(zone) <= 100
                  and getattr(_timezone(zone), "key", None) == zone) if zone is not None else True
    valid = valid and zone_valid
    if not valid:
        status, count = "invalid", max(count, 1)
        if not any(item["code"] == "meta_hourly_result_invalid" for item in samples):
            samples = samples[:9]
            samples.append({"kind": "hourly", "code": "meta_hourly_result_invalid"})
    elif status != "complete" and count == 0:
        count = 1
        samples.append({"kind": "hourly", "code": "meta_hourly_incomplete"})
    elif count and status == "complete":
        status = "partial"
    observation = {"provider": META_PROVIDER_ID, "status": status,
                   "hourly_rows_saved": saved, "errors_count": count,
                   "error_samples": samples[:10]}
    if zone is not None and zone_valid:
        observation["timezone"] = zone
    if skipped and valid:
        observation["reason"] = "disabled"
    return observation


def _safe_summary(result: dict[str, Any]) -> dict[str, Any]:
    error_samples = []
    for item in list(result.get("error_samples") or result.get("errors") or [])[:10]:
        if not isinstance(item, dict):
            continue
        error_samples.append({
            key: item.get(key)
            for key in ("error_id", "ad_account_id", "code", "message", "retryable", "kind", "error")
            if item.get(key) is not None
        })
    account_provider_calls = []
    for item in list(result.get("account_provider_calls") or [])[:20]:
        if not isinstance(item, dict):
            continue
        account_provider_calls.append({
            "ad_account_id": item.get("ad_account_id"),
            "provider_calls": int(item.get("provider_calls") or 0),
        })
    coverage = result.get("coverage")
    safe_coverage = (
        {
            key: coverage.get(key)
            for key in (
                "status",
                "data_state",
                "expected_requests",
                "completed_requests",
            )
            if coverage.get(key) is not None
        }
        if isinstance(coverage, dict)
        else None
    )
    financial_proof = result.get("financial_proof")
    safe_financial_proof = None
    if isinstance(financial_proof, dict):
        financial_coverage = financial_proof.get("coverage")
        safe_financial_coverage = (
            {
                key: financial_coverage.get(key)
                for key in (
                    "status",
                    "data_state",
                    "expected_requests",
                    "completed_requests",
                )
                if financial_coverage.get(key) is not None
            }
            if isinstance(financial_coverage, dict)
            else None
        )
        safe_financial_proof = {
            key: financial_proof.get(key)
            for key in (
                "version",
                "status",
                "accounts_complete",
                "errors_count",
            )
            if financial_proof.get(key) is not None
        }
        safe_financial_proof["coverage"] = safe_financial_coverage
    hourly = result.get("hourly")
    meta_hourly = (_meta_hourly_observation(hourly)
                   if isinstance(hourly, dict) and hourly.get("provider") == META_PROVIDER_ID else None)
    return {
        "date_from": result.get("date_from"),
        "date_to": result.get("date_to"),
        "accounts_attempted": int(
            result.get("accounts_attempted")
            or result.get("accounts_synced")
            or 0
        ),
        "accounts_complete": int(result.get("accounts_complete") or 0),
        "rows_saved": int(result.get("rows_saved") or 0),
        "errors_count": int(result.get("errors_count") or 0),
        "provider_calls": int(result.get("provider_calls") or 0),
        "provider_call_budget_scope": result.get("provider_call_budget_scope"),
        "account_provider_calls": account_provider_calls,
        "campaign_rows_saved": int(result.get("campaign_rows_saved") or 0),
        "campaign_facts_source_mode": result.get("campaign_facts_source_mode"),
        "campaign_facts_schema_version": (
            int(result.get("campaign_facts_schema_version"))
            if result.get("campaign_facts_schema_version") is not None
            else None
        ),
        "coverage": safe_coverage,
        "financial_proof": safe_financial_proof,
        "error_samples": error_samples,
        **({"hourly": {key: meta_hourly[key] for key in
            ("status", "hourly_rows_saved", "errors_count", "timezone", "reason") if key in meta_hourly}}
           if meta_hourly is not None else {"hourly": {
            key: hourly.get(key)
            for key in ("status", "report_date", "timezone", "source_dates",
                        "hourly_rows_saved", "errors_count")
        }} if isinstance(hourly, dict) and hourly.get("timezone") == BUSINESS_TIMEZONE else {}),
        **({GOOGLE_CONFIGURATION_KEY: _safe_google_configuration_observation(result[GOOGLE_CONFIGURATION_KEY])}
           if isinstance(result.get(GOOGLE_CONFIGURATION_KEY), dict) else {}),
        "source_only": True,
        "provider_write_reached": False,
        "campaign_write_reached": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }


def _strict_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def _snapchat_coverage_complete(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("status") != "complete":
        return False
    if value.get("data_state") not in {
        "confirmed_data",
        "confirmed_zero",
        "confirmed_no_data",
    }:
        return False
    expected = _strict_nonnegative_int(value.get("expected_requests"))
    completed = _strict_nonnegative_int(value.get("completed_requests"))
    if expected is None or completed is None:
        return False
    return expected > 0 and completed == expected


def _snapchat_item_errors(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten P0 performance failures without treating HTTP 200 as success."""
    errors = _snapchat_financial_item_errors(item)

    for key in SNAPCHAT_PERFORMANCE_RESULT_KEYS:
        nested = item.get(key)
        if not isinstance(nested, dict):
            errors.append({
                "kind": key,
                "code": f"snapchat_{key}_result_missing",
                "message": f"Snapchat {key} result is missing.",
                "retryable": True,
            })
            continue
        raw_nested_errors = nested.get("errors", [])
        nested_errors = [
            dict(error)
            for error in raw_nested_errors
            if isinstance(error, dict)
        ] if isinstance(raw_nested_errors, list) else []
        if not isinstance(raw_nested_errors, list) or any(
            not isinstance(error, dict) for error in raw_nested_errors
        ):
            errors.append({
                "kind": key,
                "code": f"snapchat_{key}_error_envelope_invalid",
                "message": f"Snapchat {key} error metadata is malformed.",
                "retryable": True,
            })
        for error in nested_errors:
            error.setdefault("kind", key)
            errors.append(error)
        nested_error_count = _strict_nonnegative_int(
            nested.get("errors_count", 0)
        )
        if nested_error_count is None:
            errors.append({
                "kind": key,
                "code": f"snapchat_{key}_error_count_invalid",
                "message": f"Snapchat {key} error metadata is malformed.",
                "retryable": True,
            })
        elif nested_error_count > 0 and not nested_errors:
            errors.append({
                "kind": key,
                "code": f"snapchat_{key}_partial",
                "message": f"Snapchat {key} response was partial.",
                "retryable": True,
            })
        if not _snapchat_coverage_complete(nested.get("coverage")):
            errors.append({
                "kind": key,
                "code": f"snapchat_{key}_coverage_incomplete",
                "message": f"Snapchat {key} coverage was not proven complete.",
                "retryable": True,
            })
    return errors


def _snapchat_financial_item_errors(
    item: dict[str, Any],
) -> list[dict[str, Any]]:
    """Validate only the canonical account-hour facts used by finance."""
    raw_errors = item.get("errors", [])
    errors = [
        dict(error)
        for error in raw_errors
        if isinstance(error, dict)
    ] if isinstance(raw_errors, list) else []
    if not isinstance(raw_errors, list) or any(
        not isinstance(error, dict) for error in raw_errors
    ):
        errors.append({
            "kind": "account_hour_performance",
            "code": "snapchat_account_error_envelope_invalid",
            "message": "Snapchat account error metadata is malformed.",
            "retryable": True,
        })
    item_error_count = _strict_nonnegative_int(item.get("errors_count", 0))
    if item_error_count is None:
        errors.append({
            "kind": "account_hour_performance",
            "code": "snapchat_account_error_count_invalid",
            "message": "Snapchat account error metadata is malformed.",
            "retryable": True,
        })
    elif item_error_count > 0 and not errors:
        errors.append({
            "kind": "account_hour_performance",
            "code": "snapchat_account_stats_partial",
            "message": "Snapchat account stats response was partial.",
            "retryable": True,
        })
    if not _snapchat_coverage_complete(item.get("coverage")):
        errors.append({
            "kind": "account_hour_performance",
            "code": "snapchat_account_coverage_incomplete",
            "message": "Snapchat account stats coverage was not proven complete.",
            "retryable": True,
        })
    return errors


def _snapchat_item_complete(item: dict[str, Any]) -> bool:
    return not _snapchat_item_errors(item)


def _snapchat_financial_item_complete(item: dict[str, Any]) -> bool:
    return not _snapchat_financial_item_errors(item)


def _snapchat_financial_run_coverage(
    items: list[dict[str, Any]],
    *,
    accounts_expected: int,
) -> dict[str, Any]:
    coverages = [
        item["coverage"]
        for item in items
        if isinstance(item.get("coverage"), dict)
    ]
    expected_requests = sum(
        _strict_nonnegative_int(value.get("expected_requests")) or 0
        for value in coverages
    )
    completed_requests = sum(
        _strict_nonnegative_int(value.get("completed_requests")) or 0
        for value in coverages
    )
    complete = (
        accounts_expected > 0
        and len(items) == accounts_expected
        and all(_snapchat_financial_item_complete(item) for item in items)
    )
    states = {str(value.get("data_state") or "") for value in coverages}
    if not complete:
        data_state = "unknown_incomplete"
    elif "confirmed_data" in states:
        data_state = "confirmed_data"
    elif "confirmed_zero" in states:
        data_state = "confirmed_zero"
    else:
        data_state = "confirmed_no_data"
    return {
        "status": "complete" if complete else "incomplete",
        "data_state": data_state,
        "expected_requests": expected_requests,
        "completed_requests": completed_requests,
    }


def _snapchat_run_coverage(
    items: list[dict[str, Any]],
    *,
    accounts_expected: int,
) -> dict[str, Any]:
    coverages: list[dict[str, Any]] = []
    current_request_coverages: list[dict[str, Any]] = []
    for item in items:
        top = item.get("coverage")
        if isinstance(top, dict):
            coverages.append(top)
            current_request_coverages.append(top)
        for key in SNAPCHAT_PERFORMANCE_RESULT_KEYS:
            nested = item.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("coverage"), dict):
                coverages.append(nested["coverage"])
                if not (
                    nested.get("skipped") is True
                    and nested.get("skip_reason") == "fresh_within_15_minutes"
                ):
                    current_request_coverages.append(nested["coverage"])
    expected_requests = sum(
        _strict_nonnegative_int(value.get("expected_requests")) or 0
        for value in current_request_coverages
    )
    completed_requests = sum(
        _strict_nonnegative_int(value.get("completed_requests")) or 0
        for value in current_request_coverages
    )
    complete = (
        accounts_expected > 0
        and len(items) == accounts_expected
        and all(_snapchat_item_complete(item) for item in items)
    )
    states = {str(value.get("data_state") or "") for value in coverages}
    if not complete:
        data_state = "unknown_incomplete"
    elif "confirmed_data" in states:
        data_state = "confirmed_data"
    elif "confirmed_zero" in states:
        data_state = "confirmed_zero"
    else:
        data_state = "confirmed_no_data"
    return {
        "status": "complete" if complete else "incomplete",
        "data_state": data_state,
        "expected_requests": expected_requests,
        "completed_requests": completed_requests,
    }


async def _finish_run(
    db: Any,
    *,
    user_id: str,
    run_id: str,
    status: str,
    result: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> None:
    result = result or {}
    await _collection(db, RUNS_COLLECTION).update_one(
        {"user_id": user_id, "run_id": run_id},
        {
            "$set": {
                "status": status if status in TERMINAL_STATUSES else "failed",
                "finished_at": _iso(),
                "summary": _safe_summary(result),
                "error": error,
            }
        },
    )


async def _evaluate_snapchat_outcomes_after_sync(
    db: Any,
    user_id: str,
    *,
    now: datetime,
    limit: int = 5,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Run a bounded learning batch only after the provider sync lock is released."""
    try:
        from .snapchat_decision_outcomes import evaluate_due_ad_decisions

        result = await asyncio.wait_for(
            evaluate_due_ad_decisions(db, user_id, now=now, limit=limit),
            timeout=timeout_seconds,
        )
        return {
            "status": "complete",
            "scanned": int(result.get("scanned") or 0),
            "eligible_due": int(result.get("eligible_due") or 0),
            "deferred_due": int(result.get("deferred_due") or 0),
            "evaluated": int(result.get("evaluated") or 0),
            "already_recorded": int(result.get("already_recorded") or 0),
            "pending": int(result.get("pending") or 0),
        }
    except asyncio.TimeoutError:
        return {"status": "deferred_timeout", "retryable": True}
    except Exception as exc:
        exception_type = _safe_exception_type(exc)
        logger.exception(
            "Snapchat decision outcome evaluation failed "
            "failure_stage=decision_outcomes_evaluation exception_type=%s",
            exception_type,
            exc_info=False,
        )
        return {
            "status": "deferred",
            "retryable": True,
            "error_type": exception_type,
        }


async def _record_error(
    db: Any,
    *,
    user_id: str,
    provider: str,
    run_id: str,
    source_mode: str,
    code: str,
    message: str,
    retryable: bool,
) -> str:
    error_id = str(uuid.uuid4())
    await _collection(db, ERRORS_COLLECTION).insert_one(
        {
            "error_id": error_id,
            "user_id": user_id,
            "provider": provider,
            "run_id": run_id,
            "trigger": TRIGGER,
            "source_mode": source_mode,
            "code": code,
            "message": message[:300],
            "retryable": bool(retryable),
            "occurred_at": _iso(),
        }
    )
    return error_id


async def _mark_needs_reauth(db: Any, user_id: str, provider: str) -> None:
    await _collection(db, "mezan_integrations_v2").update_one(
        {"user_id": user_id, "provider": provider},
        {
            "$set": {
                "connection_status": "needs_reauth",
                "data_quality": "unavailable",
                "data_delay_minutes": None,
                "health_score": 0,
                "checked_at": _iso(),
                "updated_at": _iso(),
            }
        },
        upsert=True,
    )


async def _mark_snapchat_sync_unhealthy(
    db: Any,
    user_id: str,
) -> None:
    """Invalidate stale green health without advancing successful freshness."""
    observed_at = _iso()
    integration_update: dict[str, Any] = {
        "$set": {
            "data_quality": "incomplete",
            "data_delay_minutes": None,
            "health_score": 70,
            "checked_at": observed_at,
            "updated_at": observed_at,
        }
    }
    account_update: dict[str, Any] = {
        "$set": {
            "data_quality": "incomplete",
            "data_delay_minutes": None,
            "health_score": 70,
            "updated_at": observed_at,
        }
    }
    await _collection(db, "mezan_integrations_v2").update_one(
        {"user_id": user_id, "provider": SNAPCHAT_PROVIDER_ID},
        integration_update,
        upsert=False,
    )
    await _collection(db, "mezan_integration_accounts_v2").update_many(
        {
            "user_id": user_id,
            "provider": SNAPCHAT_PROVIDER_ID,
            "mezan_selected": True,
        },
        account_update,
    )


async def _refresh_meta(
    db: Any,
    *,
    user_id: str,
    start_date: date,
    end_date: date,
    now: datetime,
) -> dict[str, Any]:
    if not meta_oauth_configured() or not meta_reporting_enabled():
        return {"provider": META_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    active = await _active_run(
        db, user_id=user_id, provider=META_PROVIDER_ID, now=now
    )
    if active:
        return {
            "provider": META_PROVIDER_ID,
            "status": "skipped",
            "reason": "sync_in_progress",
            "run_id": active.get("run_id"),
        }
    run_id = await _start_run(
        db,
        user_id=user_id,
        provider=META_PROVIDER_ID,
        run_type=META_RUN_TYPE,
        source_mode=META_REPORTING_SOURCE_MODE,
        start_date=start_date,
        end_date=end_date,
        now=now,
    )
    try:
        result = await run_meta_reporting_sync(
            db,
            user_id,
            MetaReportingSyncInput(
                days=(end_date - start_date).days + 1,
                from_date=start_date.isoformat(),
                to_date=end_date.isoformat(),
            ),
        )
        # Reuse the exact Meta hourly projection already used by the Dashboard
        # refresh path. This is part of the same canonical Meta scheduler run:
        # no second scheduler, OAuth flow, or parallel Meta sync pipeline.
        hourly = await _refresh_meta_hourly(db, user_id, end_date)
        hourly = _meta_hourly_observation(hourly)
        result = {**result, "hourly": hourly}
        result = {**result,
                  "errors_count": int(result.get("errors_count") or 0) + hourly["errors_count"],
                  "error_samples": list(result.get("error_samples") or result.get("errors") or []) + hourly["error_samples"]}
        daily_status = result.get("status")
        status = daily_status if isinstance(daily_status, str) and daily_status in TERMINAL_STATUSES else "failed"
        if status == "complete" and (hourly["status"] != "complete" or hourly["errors_count"]):
            status = "partial"
        await _finish_run(
            db, user_id=user_id, run_id=run_id, status=status, result=result
        )
        return {"provider": META_PROVIDER_ID, "run_id": run_id, "status": status, **_safe_summary(result)}
    except MetaReportingError as exc:
        error_id = await _record_error(
            db,
            user_id=user_id,
            provider=META_PROVIDER_ID,
            run_id=run_id,
            source_mode=META_REPORTING_SOURCE_MODE,
            code=exc.code,
            message=exc.message,
            retryable=exc.retryable,
        )
        await _finish_run(
            db,
            user_id=user_id,
            run_id=run_id,
            status="failed",
            result=exc.result,
            error={
                "error_id": error_id,
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            },
        )
        if exc.code == "meta_needs_reauth":
            await _mark_needs_reauth(db, user_id, META_PROVIDER_ID)
        return {"provider": META_PROVIDER_ID, "run_id": run_id, "status": "failed", "code": exc.code}


def _tiktok_hourly_account_days(
    daily_result: dict[str, Any], report_date: date, now: datetime,
) -> dict[date, list[str]]:
    """Account-local dates covering elapsed time in the latest Riyadh day.

    The hourly writer accepts an account-local calendar day.  Reuse account
    timezones already returned by the daily refresh so a non-Riyadh account
    also supplies the hours on the other side of its local midnight.
    """
    zone = _timezone(BUSINESS_TIMEZONE)
    start = datetime.combine(report_date, datetime.min.time(), tzinfo=zone)
    cutoff = min(start + timedelta(days=1), now.astimezone(zone))
    if cutoff <= start:
        return {}
    last = cutoff - timedelta(microseconds=1)
    by_day: dict[date, set[str]] = {}
    for item in daily_result.get("items") or []:
        if not isinstance(item, dict):
            continue
        identity = item.get("ad_account_id")
        if not isinstance(identity, str) or not identity.strip():
            continue
        account_zone = _timezone(_hourly_timezone_name(item.get("timezone")))
        first_day, last_day = start.astimezone(account_zone).date(), last.astimezone(account_zone).date()
        for offset in range((last_day - first_day).days + 1):
            by_day.setdefault(first_day + timedelta(days=offset), set()).add(identity.strip())
    return {day: sorted(by_day[day]) for day in sorted(by_day)}


async def _refresh_tiktok_dashboard_hours(
    db: Any, user_id: str, daily_result: dict[str, Any], report_date: date, now: datetime,
) -> dict[str, Any]:
    """Keep hourly failures separate from already-saved daily reporting."""
    account_days = _tiktok_hourly_account_days(daily_result, report_date, now)
    saved, error_count = 0, 0
    errors: list[dict[str, Any]] = []
    if not account_days and now.astimezone(_timezone(BUSINESS_TIMEZONE)) > datetime.combine(
        report_date, datetime.min.time(), tzinfo=_timezone(BUSINESS_TIMEZONE),
    ):
        error_count = 1
        errors.append({"kind": "hourly", "code": "tiktok_hourly_accounts_unproven", "retryable": True})
    for day, account_ids in account_days.items():
        try:
            result = await _refresh_tiktok_hourly(db, user_id, day, account_ids=account_ids)
            saved += _strict_nonnegative_int(result.get("hourly_rows_saved")) or 0
            samples = result.get("error_samples") or []
            current_errors = [
                {"kind": "hourly", **{key: item[key] for key in ("ad_account_id", "code") if key in item}}
                for item in samples if isinstance(item, dict)
            ]
            count = max(_strict_nonnegative_int(result.get("errors_count")) or 0, len(current_errors))
            if result.get("status") != "complete" and not count:
                count = 1
                current_errors.append({"kind": "hourly", "code": "tiktok_hourly_incomplete", "retryable": True})
            error_count += count
            errors.extend(current_errors)
        except Exception as exc:  # Daily facts remain valid when this optional detail fails.
            error_count += 1
            errors.append({
                "kind": "hourly",
                "code": exc.code if isinstance(exc, TikTokReportingError) else "tiktok_hourly_failed",
                "message": "TikTok hourly refresh failed; saved daily rows were retained.",
                "retryable": exc.retryable if isinstance(exc, TikTokReportingError) else True,
            })
    if any(item.get("code") == "tiktok_needs_reauth" for item in errors):
        await _mark_needs_reauth(db, user_id, TIKTOK_PROVIDER_ID)
    return {
        "status": "partial" if error_count else "complete" if account_days else "not_started",
        "report_date": report_date.isoformat(),
        "timezone": BUSINESS_TIMEZONE,
        "source_dates": [day.isoformat() for day in account_days],
        "hourly_rows_saved": saved,
        "errors_count": error_count,
        "error_samples": errors[:10],
    }


async def _refresh_tiktok(
    db: Any,
    *,
    user_id: str,
    start_date: date,
    end_date: date,
    now: datetime,
) -> dict[str, Any]:
    if not tiktok_oauth_configured() or not tiktok_reporting_enabled():
        return {
            "provider": TIKTOK_PROVIDER_ID,
            "status": "skipped",
            "reason": "disabled",
        }
    active = await _active_run(
        db, user_id=user_id, provider=TIKTOK_PROVIDER_ID, now=now
    )
    if active:
        return {
            "provider": TIKTOK_PROVIDER_ID,
            "status": "skipped",
            "reason": "sync_in_progress",
            "run_id": active.get("run_id"),
        }
    run_id = await _start_run(
        db,
        user_id=user_id,
        provider=TIKTOK_PROVIDER_ID,
        run_type=TIKTOK_RUN_TYPE,
        source_mode=TIKTOK_REPORTING_SOURCE_MODE,
        start_date=start_date,
        end_date=end_date,
        now=now,
    )
    try:
        from .tiktok_native_hierarchy import hierarchy_refresh_due
        include_hierarchy = await hierarchy_refresh_due(db, user_id, now)
        result = await run_tiktok_reporting_sync(
            db,
            user_id,
            TikTokReportingSyncInput(
                days=(end_date - start_date).days + 1,
                from_date=start_date.isoformat(),
                to_date=end_date.isoformat(),
                include_hierarchy=include_hierarchy,
            ),
        )
        # Refresh the same saved hourly source used by the Dashboard within
        # this existing provider run and lock; there is no second scheduler.
        hourly = await _refresh_tiktok_dashboard_hours(db, user_id, result, end_date, now)
        result = {**result, "hourly": hourly,
                  "errors_count": int(result.get("errors_count") or 0) + hourly["errors_count"],
                  "error_samples": list(result.get("error_samples") or result.get("errors") or []) + hourly["error_samples"]}
        status = str(result.get("status") or "complete")
        if status not in {"complete", "partial"}:
            status = "complete"
        if hourly["errors_count"]:
            status = "partial"
        await _finish_run(
            db, user_id=user_id, run_id=run_id, status=status, result=result
        )
        return {
            "provider": TIKTOK_PROVIDER_ID,
            "run_id": run_id,
            "status": status,
            **_safe_summary(result),
        }
    except TikTokReportingError as exc:
        error_id = await _record_error(
            db,
            user_id=user_id,
            provider=TIKTOK_PROVIDER_ID,
            run_id=run_id,
            source_mode=TIKTOK_REPORTING_SOURCE_MODE,
            code=exc.code,
            message=exc.message,
            retryable=exc.retryable,
        )
        await _finish_run(
            db,
            user_id=user_id,
            run_id=run_id,
            status="failed",
            result=exc.result,
            error={
                "error_id": error_id,
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            },
        )
        if exc.code == "tiktok_needs_reauth":
            await _mark_needs_reauth(db, user_id, TIKTOK_PROVIDER_ID)
        return {
            "provider": TIKTOK_PROVIDER_ID,
            "run_id": run_id,
            "status": "failed",
            "code": exc.code,
        }


def _google_configuration_capsule(accounts=(), *, reason=None):
    return {
        "version": 1, "status": "available" if accounts else "unavailable",
        "observation_kind": "new_native_account_configuration_read",
        "scope": "billable_media_lifetime_upper_bound", "accounts": list(accounts),
        **({"reason": reason} if reason else {}),
        "read_only": True, "authority_eligible": False,
        "global_budget_evidence_complete": False, "all_account_completeness_proven": False,
        "non_atomic": True, "externally_mutable": True,
        "bounds_are_independent": False, "bounds_may_be_added_as_accounting_facts": False,
        "bound_basis": "full_native_total_caps;no_saved_spend_subtraction;not_actual_or_remaining_balance",
        "excluded_costs": ["taxes", "provider_or_payment_fees"],
        "limitations": ["new_configuration_observation_not_spend_sync_receipt",
            "cached_observation_is_not_requalified_on_status_read",
            "concurrent_provider_creation_or_mutation_is_not_fenced",
            "other_accounts_platforms_fx_and_financial_costs_are_not_qualified"],
    }


def _google_configuration_time(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            value = None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("configuration_binding_unproved")
    return value.astimezone(timezone.utc)


def _safe_google_configuration_observation(value):
    """Small diagnostic allowlist; credentials and raw R2 partitions never pass."""
    from .google_account_selection import MAX_ACCOUNTS
    from mezan_ai_ads_exposure_evidence import MAX_CAMPAIGNS

    reasons = {"primary_reporting_incomplete", "configuration_binding_unproved",
        "configuration_source_changed", "configuration_window_expired", "native_configuration_unavailable"}
    unavailable = lambda reason: _google_configuration_capsule(reason=reason)
    if not isinstance(value, dict) or value.get("status") != "available":
        reason = value.get("reason") if isinstance(value, dict) else None
        return unavailable(reason if isinstance(reason, str) and reason in reasons else "native_configuration_unavailable")
    template = _google_configuration_capsule()
    for key in ("version", "observation_kind", "scope", "read_only", "authority_eligible",
                "global_budget_evidence_complete", "all_account_completeness_proven", "non_atomic",
                "externally_mutable", "bounds_are_independent", "bounds_may_be_added_as_accounting_facts"):
        if type(value.get(key)) is not type(template[key]) or value[key] != template[key]:
            return unavailable("configuration_binding_unproved")
    accounts = value.get("accounts")
    if not isinstance(accounts, list) or not 1 <= len(accounts) <= MAX_ACCOUNTS:
        return unavailable("configuration_binding_unproved")
    safe, identities = [], set()
    for account in accounts:
        if not isinstance(account, dict):
            return unavailable("configuration_binding_unproved")
        identity, currency, zone = (account.get(key) for key in ("account_id", "currency_native", "account_timezone"))
        count = account.get("native_returned_campaigns")
        if (not isinstance(identity, str) or not re.fullmatch(r"[0-9]{10}", identity)
                or identity in identities or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
                or not isinstance(zone, str) or not re.fullmatch(r"[A-Za-z0-9_+/-]{1,100}", zone)
                or type(count) is not int or not 1 <= count <= MAX_CAMPAIGNS):
            return unavailable("configuration_binding_unproved")
        identities.add(identity)
        amounts = [account.get(key) for key in ("billable_media_lifetime_upper_bound_native",
            "conservative_remaining_upper_bound_native", "conservative_reporting_lag_upper_bound_native")]
        if (any(not isinstance(amount, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,18})(?:\.[0-9]{1,6})?", amount)
                or Decimal(amount) <= 0 for amount in amounts) or len(set(amounts)) != 1
                or any(not isinstance(account.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", account[key])
                       for key in ("source_digest", "generation_digest"))):
            return unavailable("configuration_binding_unproved")
        try:
            observed = _google_configuration_time(account.get("observed_at")).isoformat()
        except ValueError:
            return unavailable("configuration_binding_unproved")
        safe.append({key: account[key] for key in ("account_id", "currency_native", "account_timezone",
            "billable_media_lifetime_upper_bound_native", "conservative_remaining_upper_bound_native",
            "conservative_reporting_lag_upper_bound_native", "native_returned_campaigns", "source_digest",
            "generation_digest")} | {"observed_at": observed})
    return _google_configuration_capsule(safe)


async def _google_configuration_binding(db, user_id, run_id):
    from .google_account_selection import _read_scope, google_reporting_scope
    from .google_ads_management import digest
    from .google_oauth_security import GOOGLE_CREDENTIALS_COLLECTION

    # Reuse the native unique active-owner/account/policy reader, without its
    # selection writer, and retain the original row identities in the digest.
    owner, integration, accounts = await _read_scope(db, user_id)
    if (integration.get("connection_status") != "connected"
            or integration.get("connection_provenance") != "api_connection"):
        raise ValueError("configuration_binding_unproved")
    scope = google_reporting_scope(list(accounts.values()), integration)
    if not scope["complete"] or not scope["accounts"]:
        raise ValueError("configuration_binding_unproved")
    run = await _collection(db, RUNS_COLLECTION).find_one({
        "user_id": user_id, "run_id": run_id, "provider": GOOGLE_ADS_PROVIDER_ID,
        "run_type": GOOGLE_RUN_TYPE, "trigger": TRIGGER, "status": "running",
        "source_mode": GOOGLE_ADS_REPORTING_SOURCE_MODE,
    }, {key: 1 for key in ("_id", "user_id", "run_id", "provider", "run_type", "trigger", "status",
        "source_mode", "started_at", "created_at", "finished_at", "lock_expires_at", "summary.date_from", "summary.date_to")})
    if not run or run.get("finished_at") is not None:
        raise ValueError("configuration_source_changed")
    current = _google_configuration_time(_utcnow())
    started = _google_configuration_time(run.get("started_at"))
    expires = _google_configuration_time(run.get("lock_expires_at"))
    if not started <= current < expires or expires != started + ACTIVE_JOB_TTL:
        raise ValueError("configuration_window_expired")
    credentials = await db[GOOGLE_CREDENTIALS_COLLECTION].find({"user_id": user_id}, {
        "_id": 0, "refresh_token_ciphertext": 1, "scope": 1, "google_subject": 1,
    }).max_time_ms(2000).limit(2).to_list(length=2)
    if len(credentials) != 1:
        raise ValueError("configuration_binding_unproved")
    epoch = digest(credentials[0])  # Exactly the native account_client epoch.
    managers = await db.mezan_integration_accounts_v2.find({
        "user_id": user_id, "provider": GOOGLE_ADS_PROVIDER_ID, "connection_status": "connected",
        "connection_provenance": "api_connection", "_id": {"$in": [row["_id"] for row in scope["accounts"]]},
    }, {"_id": 1, "login_customer_id": 1}).max_time_ms(2000).limit(len(scope["accounts"]) + 1).to_list(
        length=len(scope["accounts"]) + 1)
    if len(managers) != len(scope["accounts"]):
        raise ValueError("configuration_source_changed")
    fingerprint = digest({"owner": owner, "integration": integration, "accounts": accounts,
        "managers": sorted(managers, key=lambda row: str(row["_id"])), "epoch": epoch, "run": run})
    run_filter = {key: value for key, value in run.items() if key != "summary"}
    run_filter.update({"summary." + key: value for key, value in (run.get("summary") or {}).items()})
    return {"fingerprint": fingerprint, "run": run_filter, "epoch": epoch, "expires": expires,
            "account_ids": sorted(str(row.get("ad_account_id") or row.get("external_account_id")).replace("-", "").strip()
                                  for row in scope["accounts"])}


async def _finish_google_configuration_observation(db, *, user_id, run_id, status, result):
    """Optional settings reads share one <=15s window; normal spend stays primary."""
    from .google_ads_management import account_client, digest
    from mezan_ai_ads_exposure_evidence import MAX_SECONDS, read_google_billable_media_lifetime_upper_bound

    # Never allow the general finalizer to reinsert an earlier positive capsule
    # after a failed CAS. Other providers and its default behavior are unchanged.
    primary = {key: value for key, value in result.items() if key != GOOGLE_CONFIGURATION_KEY}
    reason = "primary_reporting_incomplete"
    if status == "complete":
        try:
            async with asyncio.timeout(MAX_SECONDS) as window:
                original = await _google_configuration_binding(db, user_id, run_id)
                loop = asyncio.get_running_loop()
                remaining = (original["expires"] - _google_configuration_time(_utcnow())).total_seconds()
                window.reschedule(min(window.when(), loop.time() + remaining))

                async def recheck():
                    latest = await _google_configuration_binding(db, user_id, run_id)
                    if latest["fingerprint"] != original["fingerprint"]:
                        raise ValueError("configuration_source_changed")

                observed_accounts = []
                for account_id in original["account_ids"]:
                    client, epoch = await account_client(db, user_id, account_id)
                    try:
                        if epoch != original["epoch"]:
                            raise ValueError("configuration_source_changed")
                        # This time belongs to the actual new provider read. It
                        # never refreshes stored spend observation timestamps.
                        observed_at = _google_configuration_time(_utcnow())
                        identity = await client.account_metadata()
                        if (identity.get("identity_verified") is not True
                                or identity.get("account_id") != account_id or identity.get("customer_id") != account_id):
                            raise ValueError("configuration_binding_unproved")
                        await recheck()
                        receipt = {"provider": GOOGLE_ADS_PROVIDER_ID, "account_id": account_id,
                            "observed_at": observed_at,
                            "generation": digest({"source": original["fingerprint"], "account": identity,
                                "observed_at": observed_at})}
                        envelope = await read_google_billable_media_lifetime_upper_bound(
                            client, account_id=account_id, observation=lambda: dict(receipt))
                        if (envelope["currency_native"] != identity.get("currency_code")
                                or envelope["account_timezone"] != identity.get("time_zone")):
                            raise ValueError("configuration_source_changed")
                        await recheck()
                        observed_accounts.append({key: envelope[key] for key in ("account_id", "currency_native",
                            "account_timezone", "billable_media_lifetime_upper_bound_native",
                            "conservative_remaining_upper_bound_native", "conservative_reporting_lag_upper_bound_native",
                            "native_returned_campaigns", "source_digest")} | {
                            "observed_at": envelope["source_observation"]["observed_at"],
                            "generation_digest": envelope["source_observation"]["generation_digest"]})
                    finally:
                        await client.close()
                await recheck()
                capsule = _safe_google_configuration_observation(_google_configuration_capsule(observed_accounts))
                if capsule["status"] != "available":
                    raise ValueError("configuration_binding_unproved")
                finished = await _collection(db, RUNS_COLLECTION).update_one(original["run"], {"$set": {
                    "status": status, "finished_at": _iso(), "error": None,
                    "summary": _safe_summary({**primary, GOOGLE_CONFIGURATION_KEY: capsule}),
                }})
                if finished.matched_count != 1:
                    raise ValueError("configuration_source_changed")
                return {**primary, GOOGLE_CONFIGURATION_KEY: capsule}
        except TimeoutError:
            reason = "configuration_window_expired"
        except Exception as exc:  # Optional diagnostic only; CancelledError is not caught.
            reason = str(exc) if isinstance(exc, ValueError) and str(exc) in {
                "configuration_binding_unproved", "configuration_source_changed", "configuration_window_expired",
            } else "native_configuration_unavailable"
    unavailable = _google_configuration_capsule(reason=reason)
    final = {**primary, GOOGLE_CONFIGURATION_KEY: unavailable}
    await _finish_run(db, user_id=user_id, run_id=run_id, status=status, result=final)
    return final


async def _refresh_google(
    db: Any,
    *,
    user_id: str,
    start_date: date,
    end_date: date,
    now: datetime,
) -> dict[str, Any]:
    if not google_oauth_configured() or not google_ads_reporting_enabled():
        return {
            "provider": GOOGLE_ADS_PROVIDER_ID,
            "status": "skipped",
            "reason": "disabled",
        }
    active = await _active_run(
        db, user_id=user_id, provider=GOOGLE_ADS_PROVIDER_ID, now=now
    )
    if active:
        return {
            "provider": GOOGLE_ADS_PROVIDER_ID,
            "status": "skipped",
            "reason": "sync_in_progress",
            "run_id": active.get("run_id"),
        }
    run_id = await _start_run(
        db,
        user_id=user_id,
        provider=GOOGLE_ADS_PROVIDER_ID,
        run_type=GOOGLE_RUN_TYPE,
        source_mode=GOOGLE_ADS_REPORTING_SOURCE_MODE,
        start_date=start_date,
        end_date=end_date,
        now=now,
    )
    try:
        result = await run_google_ads_reporting_sync(
            db,
            user_id,
            date_from=start_date.isoformat(),
            date_to=end_date.isoformat(),
        )
        status = str(result.get("status") or "complete")
        if status not in {"complete", "partial", "failed"}:
            status = "complete"
        result = await _finish_google_configuration_observation(
            db, user_id=user_id, run_id=run_id, status=status, result=result
        )
        return {
            "provider": GOOGLE_ADS_PROVIDER_ID,
            "run_id": run_id,
            "status": status,
            **_safe_summary(result),
        }
    except GoogleAdsReportingError as exc:
        error_id = await _record_error(
            db,
            user_id=user_id,
            provider=GOOGLE_ADS_PROVIDER_ID,
            run_id=run_id,
            source_mode=GOOGLE_ADS_REPORTING_SOURCE_MODE,
            code=exc.code,
            message=exc.message,
            retryable=exc.retryable,
        )
        await _finish_run(
            db,
            user_id=user_id,
            run_id=run_id,
            status="failed",
            result=exc.result,
            error={
                "error_id": error_id,
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            },
        )
        # A refresh failure belongs to the credential snapshot used by that
        # request. It cannot invalidate a newer OAuth relink by tenant alone.
        # Keep the run/error diagnostic; connection authority is not written here.
        return {
            "provider": GOOGLE_ADS_PROVIDER_ID,
            "run_id": run_id,
            "status": "failed",
            "code": exc.code,
        }


async def _refresh_snapchat(
    db: Any,
    *,
    user_id: str,
    start_date: date,
    end_date: date,
    now: datetime,
    on_progress: Callable[[], None] | None = None,
    manual: bool = False,
    on_started: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    if not snapchat_oauth_configured() or not snapchat_native_sync_enabled():
        return {"provider": SNAPCHAT_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    if not manual and not await _snapchat_cadence_ready(db, user_id=user_id, now=now):
        return {
            "provider": SNAPCHAT_PROVIDER_ID,
            "status": "skipped",
            "reason": "cadence_gate_2h",
        }

    # Distributed atomic lease – prevents more than one Snapchat refresh
    # from running per (tenant, provider) across replicas.  Only the owner
    # of the freshly-issued token proceeds; other callers observe
    # ``running_elsewhere`` and short-circuit without creating a spurious
    # failed run row that would otherwise poison the fail-closed reader.
    lease = await acquire_snapchat_lease(db, user_id=user_id, now=now, ttl=SNAPCHAT_LEASE_TTL)
    if lease is None:
        return {
            "provider": SNAPCHAT_PROVIDER_ID,
            "status": "skipped",
            "reason": "running_elsewhere",
        }
    active = await _active_run(
        db, user_id=user_id, provider=SNAPCHAT_PROVIDER_ID, now=now
    )
    if active:
        await release_snapchat_lease(db, lease, final_status="skipped_active_run", now=now)
        return {
            "provider": SNAPCHAT_PROVIDER_ID,
            "status": "skipped",
            "reason": "sync_in_progress",
            "run_id": active.get("run_id"),
        }
    run_id = await _start_run(
        db,
        user_id=user_id,
        provider=SNAPCHAT_PROVIDER_ID,
        run_type=SNAP_RUN_TYPE,
        source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
        start_date=start_date,
        end_date=end_date,
        now=now,
    )
    await bind_run_to_lease(db, lease, run_id=run_id)
    failure_stage = SNAPCHAT_DEFAULT_FAILURE_STAGE
    finalized_status: str | None = None
    manual_stack = AsyncExitStack()

    async def release_manual_owner() -> None:
        await release_snapchat_lease(db, lease,
            final_status=finalized_status or "failed", now=_utcnow())

    if manual:
        manual_stack.push_async_callback(release_manual_owner)

    def observe_failure_stage(stage: str) -> None:
        nonlocal failure_stage
        if stage in SNAPCHAT_FAILURE_STAGES:
            failure_stage = stage

    try:
        if manual:
            await _collection(db, RUNS_COLLECTION).update_one(
                {"user_id": user_id, "run_id": run_id},
                {"$set": {"requested_by": "owner_manual"}},
            )
        if on_started is not None:
            on_started(run_id)
        if manual:
            # Register the durable run before waiting for heavy-work capacity,
            # so HTTP can acknowledge it promptly while the API remains free.
            await manual_stack.enter_async_context(
                governor.heavy("snapchat", task_name="manual_snapchat_spend")
            )
        accounts = await _load_canonical_scheduler_accounts(
            db,
            user_id,
            failure_stage_observer=observe_failure_stage,
        )
        observe_failure_stage("fact_storage_prepare")
        await ensure_snapchat_native_sync_indexes(db)
        token_context = SnapchatSyncContext(db, user_id, now=_utcnow)
        token_context.failure_stage_observer = observe_failure_stage
        token_context.run_id = run_id
        observe_failure_stage("credential_decrypt_or_refresh")
        access_token = await token_context.access_token()
        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        financial_errors_count = 0
        failed_coverages: list[dict[str, Any]] = []
        provider_calls_total = 0
        account_provider_calls: list[dict[str, Any]] = []
        deferred_financial_contexts: list[SnapchatSyncContext] = []
        observe_failure_stage("provider_refresh")
        async with httpx.AsyncClient(timeout=35.0) as client:
            for account in accounts:
                account_context = SnapchatSyncContext(db, user_id, now=_utcnow)
                account_context.failure_stage_observer = observe_failure_stage
                account_context.defer_financial_fact_writes = True
                account_context.deferred_financial_fact_writes = []
                account_context.run_id = run_id
                deferred_financial_contexts.append(account_context)
                account_id = str(account.get("ad_account_id") or "").strip()
                try:
                    observe_failure_stage("provider_refresh")
                    item = await _await_snapchat_account_refresh(
                        snapchat_hourly.refresh_snapchat_account_hours(
                            account_context,
                            client,
                            access_token,
                            account,
                            start_date=start_date,
                            end_date=end_date,
                            now=now,
                        )
                    )
                    observe_failure_stage("account_state_persist")
                    items.append(item)
                    financial_item_errors = _snapchat_financial_item_errors(item)
                    financial_errors_count += len(financial_item_errors)
                    item_errors = _snapchat_item_errors(item)
                    for item_error in item_errors:
                        code = str(item_error.get("code") or "snapchat_account_stats_partial")
                        message = str(
                            item_error.get("message")
                            or item_error.get("error")
                            or "Snapchat returned a partial account stats response."
                        )
                        error_id = await _record_error(
                            db,
                            user_id=user_id,
                            provider=SNAPCHAT_PROVIDER_ID,
                            run_id=run_id,
                            source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
                            code=code,
                            message=f"account={account_id}: {message}",
                            retryable=bool(item_error.get("retryable")),
                        )
                        errors.append({
                            "error_id": error_id,
                            "ad_account_id": account_id,
                            "code": code,
                            "message": message[:300],
                            "retryable": bool(item_error.get("retryable")),
                        })
                    observed_at = _iso()
                    financial_item_complete = not financial_item_errors
                    item_complete = not item_errors
                    account_patch: dict[str, Any] = {
                        "data_delay_minutes": 0 if item_complete else None,
                        "data_quality": "complete" if item_complete else "incomplete",
                        "health_score": 100 if item_complete else 70,
                        "performance_rows_saved": int(item.get("rows_saved") or 0),
                        "source_mode": ACCOUNT_REFRESH_SOURCE_MODE,
                        "coverage": item.get("coverage"),
                        "financial_data_delay_minutes": (
                            0 if financial_item_complete else None
                        ),
                        "financial_data_quality": (
                            "complete" if financial_item_complete else "incomplete"
                        ),
                        "financial_source_mode": ACCOUNT_REFRESH_SOURCE_MODE,
                        "financial_coverage": item.get("coverage"),
                    }
                    if item_complete:
                        account_patch.update({
                            "last_sync_at": observed_at,
                            "last_observed_at": observed_at,
                        })
                    if financial_item_complete:
                        account_patch.update({
                            "financial_last_sync_at": observed_at,
                            "financial_last_observed_at": observed_at,
                        })
                    account_update = await _collection(
                        db, "mezan_integration_accounts_v2"
                    ).update_one(
                        {
                            "user_id": user_id,
                            "provider": SNAPCHAT_PROVIDER_ID,
                            "connection_status": "connected",
                            "mezan_selected": True,
                            "$or": [
                                {"external_account_id": account_id},
                                {"ad_account_id": account_id},
                            ],
                        },
                        {"$set": account_patch},
                    )
                    if getattr(account_update, "matched_count", 0) != 1:
                        state_error = {
                            "code": "snapchat_account_state_changed",
                            "message": (
                                "Selected Snapchat account state changed during "
                                "the refresh."
                            ),
                            "retryable": True,
                        }
                        existing_errors = [
                            dict(error)
                            for error in item.get("errors", [])
                            if isinstance(error, dict)
                        ] if isinstance(item.get("errors", []), list) else []
                        item["errors"] = [*existing_errors, state_error]
                        item["errors_count"] = len(item["errors"])
                        item["coverage"] = {
                            **(
                                item.get("coverage")
                                if isinstance(item.get("coverage"), dict)
                                else {}
                            ),
                            "status": "incomplete",
                            "data_state": "unknown_incomplete",
                        }
                        error_id = await _record_error(
                            db,
                            user_id=user_id,
                            provider=SNAPCHAT_PROVIDER_ID,
                            run_id=run_id,
                            source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
                            code=state_error["code"],
                            message=f"account={account_id}: {state_error['message']}",
                            retryable=True,
                        )
                        errors.append({
                            "error_id": error_id,
                            "ad_account_id": account_id,
                            **state_error,
                        })
                        financial_errors_count += 1
                except SnapchatNativeSyncError as exc:
                    if exc.code == "snapchat_needs_reauth":
                        raise
                    failed_coverage = (
                        exc.result.get("coverage")
                        if isinstance(exc.result, dict)
                        and isinstance(exc.result.get("coverage"), dict)
                        else {
                            "status": "incomplete",
                            "data_state": "unknown_incomplete",
                            "expected_requests": 1,
                            "completed_requests": 0,
                        }
                    )
                    failed_coverages.append(failed_coverage)
                    error_id = await _record_error(
                        db,
                        user_id=user_id,
                        provider=SNAPCHAT_PROVIDER_ID,
                        run_id=run_id,
                        source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
                        code=exc.code,
                        message=f"account={account_id}: {exc.message}",
                        retryable=exc.retryable,
                    )
                    errors.append({
                        "error_id": error_id,
                        "ad_account_id": account_id,
                        "code": exc.code,
                        "message": exc.message[:300],
                        "retryable": exc.retryable,
                    })
                    financial_errors_count += 1
                    await _collection(db, "mezan_integration_accounts_v2").update_one(
                        {
                            "user_id": user_id,
                            "provider": SNAPCHAT_PROVIDER_ID,
                            "$or": [
                                {"external_account_id": account_id},
                                {"ad_account_id": account_id},
                            ],
                        },
                        {
                            "$set": {
                                "data_delay_minutes": None,
                                "data_quality": "incomplete",
                                "health_score": 70,
                                "source_mode": ACCOUNT_REFRESH_SOURCE_MODE,
                                "coverage": failed_coverage,
                                "financial_data_delay_minutes": None,
                                "financial_data_quality": "incomplete",
                                "financial_source_mode": ACCOUNT_REFRESH_SOURCE_MODE,
                                "financial_coverage": failed_coverage,
                            }
                        },
                    )
                finally:
                    provider_calls_total += int(account_context.provider_calls)
                    account_provider_calls.append({
                        "ad_account_id": account_id,
                        "provider_calls": int(account_context.provider_calls),
                    })
                if on_progress is not None:
                    on_progress()
        financial_batch_complete = (
            financial_errors_count == 0
            and len(items) == len(accounts)
            and all(_snapchat_financial_item_complete(item) for item in items)
        )
        if financial_batch_complete:
            observe_failure_stage("fact_write")
            for deferred_context in deferred_financial_contexts:
                await snapchat_hourly.flush_deferred_financial_fact_writes(
                    deferred_context
                )
        else:
            for deferred_context in deferred_financial_contexts:
                snapchat_hourly.discard_deferred_financial_fact_writes(
                    deferred_context
                )
        observe_failure_stage("coverage_aggregation")
        rows_saved = sum(int(item.get("rows_saved") or 0) for item in items)
        campaign_rows_saved = sum(
            int(item.get("campaign_rows_saved") or 0) for item in items
        )
        complete = sum(_snapchat_item_complete(item) for item in items)
        financial_complete = sum(
            _snapchat_financial_item_complete(item) for item in items
        )
        coverage = _snapchat_run_coverage(
            items,
            accounts_expected=len(accounts),
        )
        coverage["expected_requests"] += sum(
            _strict_nonnegative_int(item.get("expected_requests")) or 0
            for item in failed_coverages
        )
        coverage["completed_requests"] += sum(
            _strict_nonnegative_int(item.get("completed_requests")) or 0
            for item in failed_coverages
        )
        financial_coverage = _snapchat_financial_run_coverage(
            items,
            accounts_expected=len(accounts),
        )
        financial_coverage["expected_requests"] += sum(
            _strict_nonnegative_int(item.get("expected_requests")) or 0
            for item in failed_coverages
        )
        financial_coverage["completed_requests"] += sum(
            _strict_nonnegative_int(item.get("completed_requests")) or 0
            for item in failed_coverages
        )
        financial_status = (
            "complete"
            if financial_errors_count == 0
            and financial_complete == len(accounts)
            and financial_coverage["status"] == "complete"
            else "partial"
        )
        status = (
            "complete"
            if not errors
            and complete == len(accounts)
            and coverage["status"] == "complete"
            else "partial"
        )
        campaign_facts_complete = bool(accounts) and len(items) == len(accounts) and all(
            _snapchat_item_complete(item)
            and item.get("campaign_facts_source_mode")
            == snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE
            and int(item.get("campaign_facts_schema_version") or 0)
            == snapchat_hourly.CAMPAIGN_FACTS_SCHEMA_VERSION
            for item in items
        )
        decision_outcomes = {
            "status": (
                "queued_outside_sync"
                if status == "complete"
                else "deferred_partial_refresh"
            ),
            "scanned": 0,
            "evaluated": 0,
            "already_recorded": 0,
            "pending": 0,
        }
        result = {
            "provider": SNAPCHAT_PROVIDER_ID,
            "status": status,
            "date_from": start_date.isoformat(),
            "date_to": end_date.isoformat(),
            "accounts_attempted": len(accounts),
            "accounts_complete": complete,
            "rows_saved": rows_saved,
            "campaign_rows_saved": campaign_rows_saved,
            "campaign_facts_source_mode": (
                snapchat_hourly.CAMPAIGN_FACTS_SOURCE_MODE
                if campaign_facts_complete
                else None
            ),
            "campaign_facts_schema_version": (
                snapchat_hourly.CAMPAIGN_FACTS_SCHEMA_VERSION
                if campaign_facts_complete
                else None
            ),
            "errors_count": len(errors),
            "provider_calls": provider_calls_total,
            "provider_call_budget_scope": "per_selected_account",
            "account_provider_calls": account_provider_calls,
            "error_samples": errors[:10],
            "coverage": coverage,
            "financial_proof": {
                "version": 1,
                "status": financial_status,
                "accounts_complete": financial_complete,
                "errors_count": financial_errors_count,
                "coverage": financial_coverage,
            },
            "decision_outcomes": decision_outcomes,
        }
        observe_failure_stage("integration_state_persist")
        integration_observed_at = _iso()
        integration_patch: dict[str, Any] = {
            "checked_at": integration_observed_at,
            "updated_at": integration_observed_at,
            "data_delay_minutes": 0 if status == "complete" else None,
            "data_quality": "complete" if status == "complete" else "incomplete",
            "health_score": 100 if status == "complete" else 70,
            "source_mode": ACCOUNT_REFRESH_SOURCE_MODE,
            "coverage": coverage,
            "financial_data_delay_minutes": (
                0 if financial_status == "complete" else None
            ),
            "financial_data_quality": (
                "complete" if financial_status == "complete" else "incomplete"
            ),
            "financial_source_mode": ACCOUNT_REFRESH_SOURCE_MODE,
            "financial_coverage": financial_coverage,
            "projection_data_quality": (
                "complete" if status == "complete" else "incomplete"
            ),
            "projection_coverage": coverage,
        }
        if status == "complete":
            integration_patch["last_sync_at"] = integration_observed_at
        if financial_status == "complete":
            integration_patch["financial_last_sync_at"] = integration_observed_at
        integration_update = await _collection(db, "mezan_integrations_v2").update_one(
            {
                "user_id": user_id,
                "provider": SNAPCHAT_PROVIDER_ID,
                "connection_status": "connected",
            },
            {"$set": integration_patch},
            upsert=False,
        )
        if getattr(integration_update, "matched_count", 0) != 1:
            state_error = {
                "code": "snapchat_integration_state_changed",
                "message": "Snapchat integration state changed during the refresh.",
                "retryable": True,
            }
            try:
                error_id = await _record_error(
                    db,
                    user_id=user_id,
                    provider=SNAPCHAT_PROVIDER_ID,
                    run_id=run_id,
                    source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
                    code=state_error["code"],
                    message=state_error["message"],
                    retryable=True,
                )
            except Exception as persist_exc:  # noqa: BLE001
                logger.exception(
                    "Failed to persist Snapchat state race error "
                    "failure_stage=%s exception_type=%s",
                    failure_stage,
                    _safe_exception_type(persist_exc),
                    exc_info=False,
                )
                error_id = None
            errors.append({"error_id": error_id, **state_error})
            financial_errors_count += 1
            financial_status = "partial"
            status = "partial"
            coverage = {
                **coverage,
                "status": "incomplete",
                "data_state": "unknown_incomplete",
            }
            financial_coverage = {
                **financial_coverage,
                "status": "incomplete",
                "data_state": "unknown_incomplete",
            }
            result.update({
                "status": status,
                "errors_count": len(errors),
                "error_samples": errors[:10],
                "coverage": coverage,
                "financial_proof": {
                    "version": 1,
                    "status": financial_status,
                    "accounts_complete": financial_complete,
                    "errors_count": financial_errors_count,
                    "coverage": financial_coverage,
                },
            })
            await _mark_snapchat_sync_unhealthy(db, user_id)
        observe_failure_stage("run_finalize")
        await _finish_run(
            db, user_id=user_id, run_id=run_id, status=status, result=result
        )
        finalized_status = status
        await release_snapchat_lease(db, lease, final_status=status, now=now)
        if status == "complete":
            observe_failure_stage("decision_outcomes_evaluation")
            decision_outcomes = await _evaluate_snapchat_outcomes_after_sync(
                db,
                user_id,
                now=now,
            )
            result["decision_outcomes"] = decision_outcomes
        return {"run_id": run_id, **result}
    except ResourcePressure:
        if finalized_status is None:
            await _finish_run(db, user_id=user_id, run_id=run_id, status="failed",
                error={"code": "resource_pressure", "retryable": True})
        await release_snapchat_lease(db, lease,
            final_status=finalized_status or "failed", now=_utcnow())
        return {"provider": SNAPCHAT_PROVIDER_ID, "run_id": run_id,
            "status": finalized_status or "failed", "code": "resource_pressure"}
    except asyncio.CancelledError:
        # A supervised manual task can stop at a cooperative checkpoint. Keep
        # already-finalized facts intact; otherwise terminalize its own run.
        try:
            if finalized_status is None:
                await _finish_run(db, user_id=user_id, run_id=run_id, status="failed",
                    error={"code": "snapchat_sync_cancelled", "retryable": True})
        finally:
            await release_snapchat_lease(db, lease,
                final_status=finalized_status or "failed", now=_utcnow())
        raise
    except SnapchatNativeSyncError as exc:
        failure_result = {
            **(exc.result if isinstance(exc.result, dict) else {}),
            "provider": SNAPCHAT_PROVIDER_ID,
            "status": "failed",
            "date_from": start_date.isoformat(),
            "date_to": end_date.isoformat(),
        }
        error_id: str | None = None
        try:
            error_id = await _record_error(
                db,
                user_id=user_id,
                provider=SNAPCHAT_PROVIDER_ID,
                run_id=run_id,
                source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
                code=exc.code,
                message=exc.message,
                retryable=exc.retryable,
            )
        except Exception as persist_exc:  # noqa: BLE001
            logger.exception(
                "Failed to persist controlled Snapchat sync error "
                "failure_stage=%s exception_type=%s",
                failure_stage,
                _safe_exception_type(persist_exc),
                exc_info=False,
            )
        await _finish_run(
            db,
            user_id=user_id,
            run_id=run_id,
            status="failed",
            result=failure_result,
            error={
                "error_id": error_id,
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            },
        )
        await _mark_snapchat_sync_unhealthy(db, user_id)
        needs_reauth = bool(
            exc.code == "snapchat_needs_reauth"
            or (
                isinstance(exc.result, dict)
                and exc.result.get("needs_reauth") is True
            )
        )
        if needs_reauth:
            await _mark_needs_reauth(db, user_id, SNAPCHAT_PROVIDER_ID)
        await release_snapchat_lease(db, lease, final_status="failed", now=now)
        return {"provider": SNAPCHAT_PROVIDER_ID, "run_id": run_id, "status": "failed", "code": exc.code}
    except Exception as exc:  # noqa: BLE001
        code = "snapchat_scheduler_runtime_error"
        message = "Snapchat scheduler refresh failed unexpectedly."
        failed_stage = failure_stage
        exception_type = _safe_exception_type(exc)
        failure_location = _safe_failure_location(exc)
        logger.exception(
            "Canonical Snapchat scheduler failure "
            "failure_stage=%s exception_type=%s",
            failed_stage,
            exception_type,
            exc_info=False,
        )
        error_id: str | None = None
        try:
            error_id = await _record_error(
                db,
                user_id=user_id,
                provider=SNAPCHAT_PROVIDER_ID,
                run_id=run_id,
                source_mode=ACCOUNT_REFRESH_SOURCE_MODE,
                code=code,
                message=message,
                retryable=True,
            )
        except Exception as persist_exc:  # noqa: BLE001
            logger.exception(
                "Failed to persist canonical Snapchat scheduler error "
                "failure_stage=%s exception_type=%s",
                failed_stage,
                _safe_exception_type(persist_exc),
                exc_info=False,
            )
        failure_result = {
            "provider": SNAPCHAT_PROVIDER_ID,
            "status": "failed",
            "date_from": start_date.isoformat(),
            "date_to": end_date.isoformat(),
            "accounts_attempted": 0,
            "accounts_complete": 0,
            "rows_saved": 0,
            "errors_count": 1,
            "provider_calls": 0,
            "account_provider_calls": [],
            "error_samples": [{"code": code, "message": message}],
            "coverage": {
                "status": "incomplete",
                "data_state": "unknown_incomplete",
                "expected_requests": 1,
                "completed_requests": 0,
            },
        }
        await _finish_run(
            db,
            user_id=user_id,
            run_id=run_id,
            status="failed",
            result=failure_result,
            error={
                "error_id": error_id,
                "code": code,
                "message": message,
                "retryable": True,
                "failure_stage": failed_stage,
                "exception_type": exception_type,
                "run_id": run_id,
                **failure_location,
            },
        )
        await _mark_snapchat_sync_unhealthy(db, user_id)
        await release_snapchat_lease(db, lease, final_status="failed", now=now)
        return {
            "provider": SNAPCHAT_PROVIDER_ID,
            "run_id": run_id,
            "status": "failed",
            "code": code,
        }
    finally:
        await manual_stack.aclose()


async def _snapchat_cadence_ready(
    db: Any,
    *,
    user_id: str,
    now: datetime,
) -> bool:
    """Return True two hours after the previous Snapchat attempt completed.

    The gate looks at the last non-skipped Snapchat analytics_refresh run
    for this tenant. If it finished within the selected interval, defer
    without allocating a lease. Legacy rows without a finish timestamp use
    their start time; completed, partial and failed attempts all cool down.
    Skipped runs (running_elsewhere or sync_in_progress) are ignored so
    a briefly-noisy replica loop cannot lock a tenant out of retries.
    """

    try:
        interval = int(
            os.environ.get(
                SNAPCHAT_MIN_INTERVAL_SECONDS_ENV,
                SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT,
            )
        )
    except (TypeError, ValueError):
        interval = SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT
    interval = max(
        SNAPCHAT_MIN_INTERVAL_SECONDS_FLOOR,
        min(interval, SNAPCHAT_MIN_INTERVAL_SECONDS_CEILING),
    )
    current = now.astimezone(timezone.utc)
    threshold = current - timedelta(seconds=interval)
    future_limit = current + RUN_CLOCK_SKEW_TOLERANCE
    runs_collection = _collection(db, RUNS_COLLECTION)
    query = {
        "user_id": user_id,
        "provider": SNAPCHAT_PROVIDER_ID,
        "run_type": SNAP_RUN_TYPE,
        "status": {"$in": ["complete", "partial", "failed"]},
    }
    projection = {"_id": 0, "started_at": 1, "finished_at": 1, "created_at": 1, "status": 1}
    find = getattr(runs_collection, "find", None)
    if callable(find):
        cursor = find(query, projection)
        if hasattr(cursor, "sort"):
            cursor = cursor.sort(
                [("started_at", -1), ("created_at", -1)]
            )
        if hasattr(cursor, "limit"):
            cursor = cursor.limit(50)
        candidates = await _to_list(cursor, 50)
    else:
        find_one = getattr(runs_collection, "find_one", None)
        if not callable(find_one):
            return True
        latest = await find_one(
            query,
            projection,
            sort=[("started_at", -1), ("created_at", -1)],
        )
        candidates = [latest] if latest else []

    for candidate in candidates:
        marker = _parse_datetime(candidate.get("finished_at")) or _parse_datetime(candidate.get("started_at"))
        if marker is None or marker > future_limit:
            continue
        return marker <= threshold
    return True


async def run_auto_sync_cycle(
    db: Any,
    *,
    now: Callable[[], datetime] = _utcnow,
    on_progress: Callable[[], None] | None = None,
) -> dict[str, Any]:
    started = now().astimezone(timezone.utc)
    start_date, end_date = riyadh_date_range(started, rolling_days())
    targets = await _targets(db)
    try:
        configured_concurrency = max(
            1, min(4, int(os.environ.get("HEAVY_ADS_CONCURRENCY", "2")))
        )
    except (TypeError, ValueError):
        configured_concurrency = 2
    semaphore = asyncio.Semaphore(configured_concurrency)

    async def execute(user_id: str, provider: str) -> dict[str, Any]:
        async with semaphore:
            try:
                admission = governor.heavy(
                    "snapchat" if provider == SNAPCHAT_PROVIDER_ID else "ads",
                    task_name=f"ads_auto_sync:{provider}",
                )
                with latency_evidence.capture("snapchat" if provider == SNAPCHAT_PROVIDER_ID else ""):
                    async with latency_evidence.admission(admission):
                        return await _execute_admitted(user_id, provider)
            except ResourcePressure:
                return {
                    "provider": provider,
                    "status": "partial",
                    "reason": "resource_pressure",
                    "retryable": True,
                }

    async def _execute_admitted(user_id: str, provider: str) -> dict[str, Any]:
        metric = StageMetric(
            "ads_auto_sync_provider", provider=provider,
            concurrency=configured_concurrency,
        )
        try:
            result = await _execute_provider(user_id, provider)
        except BaseException as exc:
            metric.finish(status="failed", reason=type(exc).__name__)
            raise
        metric.finish(status=str(result.get("status") or "complete"))
        return result

    async def _execute_provider(user_id: str, provider: str) -> dict[str, Any]:
        # Meta/Snap Campaign AI uses an inclusive three-day decision
        # window. Extend only those two analytical refreshes so every
        # decision day has current provider proof.
        provider_start_date = (
            min(
                start_date,
                end_date - timedelta(days=CAMPAIGN_AI_EXECUTION_PROOF_DAYS - 1),
            )
            if provider in {META_PROVIDER_ID, SNAPCHAT_PROVIDER_ID}
            else start_date
        )
        if provider == META_PROVIDER_ID:
            return await _refresh_meta(
                db,
                user_id=user_id,
                start_date=provider_start_date,
                end_date=end_date,
                now=started,
            )
        if provider == TIKTOK_PROVIDER_ID:
            return await _refresh_tiktok(
                db, user_id=user_id, start_date=start_date,
                end_date=end_date, now=started,
            )
        if provider == GOOGLE_ADS_PROVIDER_ID:
            return await _refresh_google(
                db, user_id=user_id, start_date=start_date,
                end_date=end_date, now=started,
            )
        progress_options = {"on_progress": on_progress} if on_progress is not None else {}
        return await _refresh_snapchat(
            db, user_id=user_id, start_date=provider_start_date,
            end_date=end_date, now=started, **progress_options,
        )

    # Fixed worker count and bounded queue: no coroutine is allocated per target.
    queue: asyncio.Queue[tuple[int, str, str] | None] = asyncio.Queue(
        maxsize=max(1, configured_concurrency * 2)
    )
    raw: list[Any] = [None] * len(targets)

    async def worker() -> None:
        while True:
            item = await queue.get()
            try:
                if item is None:
                    return
                index, user_id, provider = item
                try:
                    raw[index] = await execute(user_id, provider)
                except Exception as exc:  # retain target/result alignment
                    raw[index] = exc
                if on_progress is not None:
                    on_progress()
            finally:
                queue.task_done()

    workers = [
        asyncio.create_task(worker(), name=f"ads-auto-sync-worker-{index}")
        for index in range(configured_concurrency)
    ]
    try:
        for index, (user_id, provider) in enumerate(targets):
            await queue.put((index, user_id, provider))
        for _ in workers:
            await queue.put(None)
        await asyncio.gather(*workers)
    finally:
        for task in workers:
            if not task.done():
                task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
    results: list[dict[str, Any]] = []
    for (user_id, provider), item in zip(targets, raw):
        if isinstance(item, Exception):
            logger.error(
                "ads auto-sync provider task failed user=%s provider=%s: %s",
                user_id,
                provider,
                item,
            )
            outcome = {
                "provider": provider,
                "status": "failed",
                "code": "scheduler_provider_task_failed",
            }
        else:
            outcome = dict(item)
            # The scheduler row is global across tenants. Persist the tenant
            # identity with each provider outcome so the owner-only status
            # route can expose a minimal, sanitized outcome for the requesting
            # tenant without leaking another tenant's run metadata.
            outcome["provider"] = provider
        outcome["user_id"] = user_id
        results.append(outcome)
    failed = sum(item.get("status") == "failed" for item in results)
    succeeded = sum(item.get("status") in {"complete", "partial"} for item in results)
    skipped = sum(item.get("status") == "skipped" for item in results)
    return {
        "status": "failed" if failed and not succeeded else ("partial" if failed else "complete"),
        "started_at": _iso(started),
        "finished_at": _iso(now()),
        "date_from": start_date.isoformat(),
        "date_to": end_date.isoformat(),
        "targets": len(targets),
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "results": results,
        "runs_without_browser": True,
        "snapchat": {
            "automatic_interval_seconds": SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT,
            "automatic_interval_minutes": SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT // 60,
            "cadence_basis": "last_finished_at",
        },
        "tiktok": _tiktok_scheduler_state(),
    }


def _lease_expiry() -> dict[str, Any]:
    return {"$add": ["$$NOW", int(LEASE_TTL.total_seconds() * 1000)]}


async def _acquire_lease(db: Any, *, worker_id: str) -> bool:
    """Claim with a fresh acquisition token using Mongo time, including first insert."""
    interval = interval_seconds()
    due = {"$and": [
        # Aggregation comparisons otherwise sort malformed BSON types before dates.
        {"$in": [{"$type": "$lease_expires_at"}, ["missing", "null", "date"]]},
        {"$in": [{"$type": "$next_due_at"}, ["missing", "date"]]},
        {"$lte": [{"$ifNull": ["$lease_expires_at", "$$NOW"]}, "$$NOW"]},
        {"$lte": [{"$ifNull": ["$next_due_at", "$$NOW"]}, "$$NOW"]},
    ]}
    claim = {
        "status": "running",
        "lease_owner": {"$literal": worker_id},
        "lease_expires_at": _lease_expiry(),
        "last_started_at": "$$NOW",
        "next_due_at": {"$add": ["$$NOW", interval * 1000]},
        "interval_seconds": interval,
        "rolling_days": rolling_days(),
        "enabled": True,
        "updated_at": "$$NOW",
        "created_at": {"$ifNull": ["$created_at", "$$NOW"]},
    }
    try:
        document = await _collection(db, SCHEDULER_COLLECTION).find_one_and_update(
            {"_id": SCHEDULER_ID},
            [{"$replaceWith": {"$cond": [due, {"$mergeObjects": ["$$ROOT", claim]}, "$$ROOT"]}}],
            upsert=True,
            return_document=ReturnDocument.AFTER,
            projection={"lease_owner": 1},
        )
    except DuplicateKeyError:
        return False
    return bool(document and document.get("lease_owner") == worker_id)


class _SchedulerLeaseUnconfirmed(RuntimeError):
    pass


class _SchedulerCycleStalled(RuntimeError):
    pass


def _live_lease(worker_id: str) -> dict[str, Any]:
    return {
        "_id": SCHEDULER_ID,
        "lease_owner": worker_id,
        "status": "running",
        "lease_expires_at": {"$type": "date"},
        # Reject a write that reached Mongo after expiry, even if queued earlier.
        "$expr": {"$gt": ["$lease_expires_at", "$$NOW"]},
    }


async def _renew_lease(db: Any, worker_id: str, valid_until: float | None = None) -> float:
    for attempt in range(2):
        expires = monotonic() + LEASE_TTL.total_seconds()
        try:
            update = await asyncio.wait_for(
                _collection(db, SCHEDULER_COLLECTION).update_one(
                    _live_lease(worker_id),
                    [{"$set": {"lease_expires_at": _lease_expiry(), "updated_at": "$$NOW"}}],
                ),
                timeout=HEARTBEAT_SECONDS,
            )
            break
        except (ConnectionFailure, TimeoutError) as exc:
            # Retry only the lease CAS, with time for its full timeout plus margin.
            if (attempt or valid_until is None
                    or monotonic() + 2 * HEARTBEAT_SECONDS >= valid_until):
                raise _SchedulerLeaseUnconfirmed("ads scheduler lease renewal unconfirmed") from exc
            logger.warning("Transient ads scheduler heartbeat error (%s); retrying lease renewal", type(exc).__name__)
        except Exception as exc:
            raise _SchedulerLeaseUnconfirmed("ads scheduler lease renewal failed") from exc
    if update.matched_count != 1:
        raise _SchedulerLeaseUnconfirmed("ads scheduler lease expired or ownership changed")
    return expires


async def _run_leased_cycle(db: Any, worker_id: str) -> dict[str, Any]:
    valid_until = await _renew_lease(db, worker_id)
    last_progress = monotonic()

    def progressed() -> None:
        nonlocal last_progress
        last_progress = monotonic()

    cycle = asyncio.create_task(run_auto_sync_cycle(db, on_progress=progressed), name="ads-auto-sync-cycle")
    try:
        while True:
            done, _ = await asyncio.wait((cycle,), timeout=HEARTBEAT_SECONDS)
            if done:
                return cycle.result()
            if monotonic() - last_progress >= ACTIVE_JOB_TTL.total_seconds():
                raise _SchedulerCycleStalled(
                    "no advertising target or Snapchat account completed before the stale-job limit"
                )
            valid_until = await _renew_lease(db, worker_id, valid_until)
    finally:
        if not cycle.done():
            cycle.cancel()
        await asyncio.gather(cycle, return_exceptions=True)


async def _release_lease(
    db: Any,
    *,
    worker_id: str,
    result: dict[str, Any] | None = None,
    error: Exception | None = None,
) -> None:
    patch: dict[str, Any] = {}
    if error is None:
        patch.update(
            {
                "status": (result or {}).get("status") or "complete",
                "last_result": result,
                "last_error": None,
            }
        )
    else:
        patch.update(
            {
                "status": "failed",
                "last_error": {
                    "code": "ads_auto_sync_cycle_failed",
                    "message": str(error)[:300],
                    "retryable": True,
                },
            }
        )
    # An overrun must not turn the five-minute schedule into continuous work.
    # Release and the next due time share one server-clock update so a second
    # replica cannot claim between completion and the cooldown being recorded.
    completed = {key: {"$literal": value} for key, value in patch.items()}
    completed.update({
        "lease_expires_at": "$$NOW",
        "last_finished_at": "$$NOW",
        "updated_at": "$$NOW",
        "next_due_at": {"$add": ["$$NOW", interval_seconds() * 1000]},
    })
    update = await _collection(db, SCHEDULER_COLLECTION).update_one(
        _live_lease(worker_id), [{"$set": completed}],
    )
    if update.matched_count != 1:
        raise _SchedulerLeaseUnconfirmed("ads scheduler lease expired or lost before final status")


async def auto_sync_loop(db: Any) -> None:
    if not auto_sync_enabled():
        logger.info("Mezan V2 ads auto-sync disabled")
        return
    worker_id = _worker_id()
    await asyncio.sleep(startup_delay_seconds())
    logger.info(
        "Mezan V2 ads auto-sync started interval=%ss worker=%s",
        interval_seconds(),
        worker_id,
    )
    while True:
        try:
            lease_owner = f"{worker_id}:{uuid.uuid4().hex}"
            acquired = await _acquire_lease(db, worker_id=lease_owner)
            if acquired:
                try:
                    result = await _run_leased_cycle(db, lease_owner)
                except (_SchedulerLeaseUnconfirmed, _SchedulerCycleStalled):
                    # Let the lease expire naturally after cancelling and joining the cycle.
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Mezan V2 ads auto-sync cycle failed")
                    await _release_lease(
                        db, worker_id=lease_owner, error=exc
                    )
                else:
                    await _release_lease(
                        db, worker_id=lease_owner, result=result
                    )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Mezan V2 ads auto-sync heartbeat failed")
        await asyncio.sleep(HEARTBEAT_SECONDS)


def _safe_status_identifier(value: Any, *, limit: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized or len(normalized) > limit or not normalized.isascii():
        return None
    if not all(
        character.isalnum() or character in {"_", "-", ".", ":"}
        for character in normalized
    ):
        return None
    return normalized


def _safe_status_timestamp(value: Any) -> str | None:
    parsed = _parse_datetime(value)
    return _iso(parsed) if parsed is not None else None


def _safe_provider_run_status(run: dict[str, Any]) -> dict[str, Any]:
    provider = str(run.get("provider") or "")
    if provider not in {
        META_PROVIDER_ID,
        SNAPCHAT_PROVIDER_ID,
        TIKTOK_PROVIDER_ID,
        GOOGLE_ADS_PROVIDER_ID,
    }:
        return {}
    run_id = _safe_status_identifier(run.get("run_id"))
    status = str(run.get("status") or "")
    if status not in {*ACTIVE_STATUSES, *TERMINAL_STATUSES}:
        status = "unknown"
    safe_run: dict[str, Any] = {
        "provider": provider,
        "run_id": run_id,
        "status": status,
        "started_at": _safe_status_timestamp(run.get("started_at")),
        "finished_at": _safe_status_timestamp(run.get("finished_at")),
    }
    run_type = _safe_status_identifier(run.get("run_type"))
    if run_type:
        safe_run["run_type"] = run_type
    source_mode = run.get("source_mode")
    if source_mode in {
        META_REPORTING_SOURCE_MODE,
        ACCOUNT_REFRESH_SOURCE_MODE,
        TIKTOK_REPORTING_SOURCE_MODE,
        GOOGLE_ADS_REPORTING_SOURCE_MODE,
    }:
        safe_run["source_mode"] = source_mode

    summary = run.get("summary")
    coverage = summary.get("coverage") if isinstance(summary, dict) else None
    if isinstance(coverage, dict):
        coverage_status = str(coverage.get("status") or "")
        data_state = str(coverage.get("data_state") or "")
        expected_requests = _strict_nonnegative_int(
            coverage.get("expected_requests")
        )
        completed_requests = _strict_nonnegative_int(
            coverage.get("completed_requests")
        )
        if (
            coverage_status in {"complete", "incomplete"}
            and data_state in {
                "confirmed_data",
                "confirmed_zero",
                "confirmed_no_data",
                "unknown_incomplete",
            }
            and expected_requests is not None
            and completed_requests is not None
        ):
            safe_run["summary"] = {
                "coverage": {
                    "status": coverage_status,
                    "data_state": data_state,
                    "expected_requests": expected_requests,
                    "completed_requests": completed_requests,
                }
            }

    if provider == GOOGLE_ADS_PROVIDER_ID and isinstance(summary, dict) and isinstance(summary.get(GOOGLE_CONFIGURATION_KEY), dict):
        safe_run.setdefault("summary", {})[GOOGLE_CONFIGURATION_KEY] = _safe_google_configuration_observation(
            summary[GOOGLE_CONFIGURATION_KEY])

    error = run.get("error")
    if isinstance(error, dict):
        safe_error: dict[str, Any] = {}
        code = _safe_status_identifier(error.get("code"))
        if code:
            safe_error["code"] = code
        if isinstance(error.get("retryable"), bool):
            safe_error["retryable"] = error["retryable"]
        failure_stage = str(error.get("failure_stage") or "")
        if failure_stage in SNAPCHAT_FAILURE_STAGES:
            safe_error["failure_stage"] = failure_stage
        exception_type = _safe_ascii_identifier(
            error.get("exception_type"),
            limit=80,
        )
        if exception_type:
            safe_error["exception_type"] = exception_type
        if run_id and error.get("run_id") == run_id:
            safe_error["run_id"] = run_id
            safe_error.update(_safe_failure_location_values(
                error.get("failure_module"),
                error.get("failure_function"),
                error.get("failure_line"),
            ))
        if safe_error:
            safe_run["error"] = safe_error
    return safe_run


def _safe_scheduler_provider_outcome(
    outcome: Any,
    *,
    user_id: str,
) -> dict[str, Any]:
    """Return tenant-bound scheduler telemetry safe for the status route."""

    if not isinstance(outcome, dict):
        return {}
    if str(outcome.get("user_id") or "") != user_id:
        return {}
    provider = str(outcome.get("provider") or "")
    if provider not in {
        META_PROVIDER_ID,
        SNAPCHAT_PROVIDER_ID,
        TIKTOK_PROVIDER_ID,
        GOOGLE_ADS_PROVIDER_ID,
    }:
        return {}
    status = str(outcome.get("status") or "")
    if status not in TERMINAL_STATUSES:
        return {}

    safe: dict[str, Any] = {
        "provider": provider,
        "status": status,
    }
    reason = str(outcome.get("reason") or "")
    if reason in SCHEDULER_OUTCOME_REASONS:
        safe["reason"] = reason
    code = _safe_status_identifier(outcome.get("code"))
    if code:
        safe["code"] = code
    run_id = _safe_status_identifier(outcome.get("run_id"))
    if run_id:
        safe["run_id"] = run_id
    return safe


async def auto_sync_status(db: Any, user_id: str) -> dict[str, Any]:
    scheduler = await _collection(db, SCHEDULER_COLLECTION).find_one(
        {"_id": SCHEDULER_ID},
        {"_id": 0, "lease_owner": 0, "lease_expires_at": 0},
    ) or {}
    cursor = _collection(db, RUNS_COLLECTION).find(
        {
            "user_id": user_id,
            "trigger": TRIGGER,
            "provider": {"$in": [
                META_PROVIDER_ID,
                SNAPCHAT_PROVIDER_ID,
                TIKTOK_PROVIDER_ID,
                GOOGLE_ADS_PROVIDER_ID,
            ]},
        },
        {
            "_id": 0,
            "provider": 1,
            "run_id": 1,
            "run_type": 1,
            "status": 1,
            "started_at": 1,
            "finished_at": 1,
            "source_mode": 1,
            "summary.coverage": 1,
            "summary.google_billable_media_configuration_observation": 1,
            "error.code": 1,
            "error.retryable": 1,
            "error.failure_stage": 1,
            "error.exception_type": 1,
            "error.run_id": 1,
            "error.failure_module": 1,
            "error.failure_function": 1,
            "error.failure_line": 1,
        },
    )
    if hasattr(cursor, "sort"):
        cursor = cursor.sort("started_at", -1)
    if hasattr(cursor, "limit"):
        cursor = cursor.limit(20)
    latest: dict[str, dict[str, Any]] = {}
    for run in await _to_list(cursor, 20):
        provider = str(run.get("provider") or "")
        if provider and provider not in latest:
            safe_run = _safe_provider_run_status(run)
            if safe_run:
                latest[provider] = safe_run
    global_last_result = scheduler.get("last_result")
    global_last_result = (
        global_last_result if isinstance(global_last_result, dict) else {}
    )
    global_last_error = scheduler.get("last_error")
    global_last_error = (
        global_last_error if isinstance(global_last_error, dict) else None
    )
    last_provider_outcomes: list[dict[str, Any]] = []
    raw_provider_outcomes = global_last_result.get("results")
    if isinstance(raw_provider_outcomes, list):
        for outcome in raw_provider_outcomes:
            safe_outcome = _safe_scheduler_provider_outcome(
                outcome,
                user_id=user_id,
            )
            if safe_outcome:
                last_provider_outcomes.append(safe_outcome)
    return {
        "enabled": auto_sync_enabled(),
        "interval_seconds": interval_seconds(),
        "interval_minutes": interval_seconds() // 60,
        "rolling_days": rolling_days(),
        "runs_without_browser": True,
        "scheduler": {
            "status": scheduler.get("status") or "pending",
            "last_started_at": scheduler.get("last_started_at"),
            "last_finished_at": scheduler.get("last_finished_at"),
            "next_due_at": scheduler.get("next_due_at"),
            "last_result": (
                {
                    "status": global_last_result.get("status"),
                    "started_at": global_last_result.get("started_at"),
                    "finished_at": global_last_result.get("finished_at"),
                }
                if global_last_result
                else None
            ),
            "last_provider_outcomes": last_provider_outcomes,
            "last_error": (
                {
                    "code": "ads_auto_sync_cycle_failed",
                    "retryable": bool(global_last_error.get("retryable", True)),
                }
                if global_last_error
                else None
            ),
        },
        "providers": latest,
        "snapchat": {
            "automatic_interval_seconds": SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT,
            "automatic_interval_minutes": SNAPCHAT_MIN_INTERVAL_SECONDS_DEFAULT // 60,
            "cadence_basis": "last_finished_at",
        },
        "tiktok": _tiktok_scheduler_state(),
        "source_only": True,
        "provider_write_reached": False,
        "campaign_write_reached": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }


def attach_ads_auto_sync_scheduler(
    router: APIRouter,
    db: Any,
    current_user: Callable,
    require_owner: Callable[[Any], dict],
) -> None:
    from boot_runtime import wait_for_local_readiness
    from .snapchat_manual_spend_refresh import attach_manual_spend_routes

    attach_manual_spend_routes(router, db, current_user, require_owner)

    task: asyncio.Task | None = None

    async def ready_loop() -> None:
        await wait_for_local_readiness()
        await auto_sync_loop(db)

    @router.get("/ads-auto-sync/status")
    async def read_status(
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = require_owner(user)
        return await auto_sync_status(db, str(owner["id"]))

    async def start() -> None:
        nonlocal task
        from background_worker_process import is_worker_process
        if not is_worker_process():
            return
        if auto_sync_enabled() and (task is None or task.done()):
            task = asyncio.create_task(
                ready_loop(),
                name="mezan-v2-ads-auto-sync-5min",
            )

    async def stop() -> None:
        nonlocal task
        if task is None:
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        task = None

    router.on_startup.append(start)
    router.on_shutdown.append(stop)


__all__ = [
    "ENABLED_ENV",
    "INTERVAL_ENV",
    "ROLLING_DAYS_ENV",
    "SNAPCHAT_ACCOUNT_REFRESH_TIMEOUT_SECONDS_ENV",
    "attach_ads_auto_sync_scheduler",
    "auto_sync_enabled",
    "auto_sync_status",
    "interval_seconds",
    "riyadh_date_range",
    "rolling_days",
    "run_auto_sync_cycle",
    "snapchat_account_refresh_timeout_seconds",
]
