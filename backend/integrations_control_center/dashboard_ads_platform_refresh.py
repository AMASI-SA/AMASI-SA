"""Bounded read-only refresh for the four-platform Dashboard spend card."""
from __future__ import annotations

import asyncio
import json
import math
import re
import time as monotonic_time
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .ads_platform_hourly import (
    local_hour_start_utc,
    ensure_platform_hourly_indexes,
    upsert_platform_hour,
)
from .ad_daily_close_proof import native_number
from .meta_campaign_reporting import _paged_get as _meta_pages
from .tiktok_native_hierarchy import _pages as _tiktok_pages
from .google_ads_reporting import (
    GOOGLE_ADS_PROVIDER_ID,
    GoogleAdsReportingError,
    google_ads_reporting_enabled,
    run_google_ads_reporting_sync,
)
from .google_oauth_security import google_oauth_configured
from . import meta_native_reporting as meta
from .meta_oauth_security import META_PROVIDER_ID, meta_oauth_configured
from . import tiktok_native_reporting as tiktok
from .tiktok_oauth_security import TIKTOK_PROVIDER_ID, tiktok_oauth_configured
from .snapchat_native_data_common import SNAPCHAT_PROVIDER_ID

FOUR_PLATFORM_KEYS = ("snapchat", "meta", "tiktok", "google")
MAX_REFRESH_DAYS = 31


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _utcnow()).astimezone(timezone.utc).isoformat()


def _safe_timezone(value: Any) -> str:
    name = str(value or "Asia/Riyadh").strip() or "Asia/Riyadh"
    try:
        ZoneInfo(name)
        return name
    except Exception:  # noqa: BLE001
        return "Asia/Riyadh"


def _meta_hour(value: Any) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        hour = int(text[:2])
    except (TypeError, ValueError):
        return None
    return hour if 0 <= hour <= 23 else None


def _tiktok_hour(value: Any) -> tuple[date, int] | None:
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return parsed.date(), parsed.hour


META_HOURLY_TIMEOUT_SECONDS = 35.0
TIKTOK_HOURLY_TIMEOUT_SECONDS = 30.0
MAX_EXPLICIT_HOUR_ROWS = 24


class _HourlyEvidenceError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _TikTokHourlyClient:
    """Use the existing pager with the smaller account-hour response bound."""
    def __init__(self, client):
        self.client = client

    async def get(self, *args, **kwargs):
        response = await self.client.get(*args, **kwargs)
        if len(response.content) > MAX_EXPLICIT_HOUR_ROWS * 16 * 1024:
            raise _HourlyEvidenceError("tiktok_hourly_response_limit")
        data = tiktok._provider_data(response, "tiktok_hourly_report")
        info = data.get("page_info")
        if not isinstance(info, dict) or any(type(info.get(key)) is not int
                for key in ("page", "total_page", "total_number")):
            raise _HourlyEvidenceError("tiktok_hourly_pagination_unproven")
        return response


def _hourly_buckets(provider, account, day, rows):
    """Only an explicit, unique, scoped native amount proves an account hour."""
    timezone_name = account.get("timezone")
    currency = str(account.get("currency") or "").strip().upper()
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, TypeError, KeyError):
        raise _HourlyEvidenceError("hourly_account_timezone_unproven") from None
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise _HourlyEvidenceError("hourly_account_currency_unproven")
    account_id = str(account["ad_account_id"])
    buckets, counts = {}, {}
    for row in rows:
        if not isinstance(row, dict):
            raise _HourlyEvidenceError("hourly_row_invalid")
        if provider == "meta":
            hour = _meta_hour(row.get("hourly_stats_aggregated_by_advertiser_time_zone"))
            label = str(row.get("hourly_stats_aggregated_by_advertiser_time_zone") or "")
            match = re.fullmatch(r"(\d{2}):00:00\s*-\s*(\d{2}):59:59", label)
            if hour is None or not match or int(match[2]) != hour:
                raise _HourlyEvidenceError("hourly_hour_identity_invalid")
            if (type(row.get("account_id")) not in (str, int)
                    or str(row["account_id"]).removeprefix("act_") != account_id.removeprefix("act_")
                    or row.get("date_start") != day.isoformat()
                    or row.get("date_stop") != day.isoformat()
                    or row.get("account_currency") != currency):
                raise _HourlyEvidenceError("hourly_provider_scope_mismatch")
            metrics = row
            conversions, _ = meta._action_value(row.get("actions"))
        else:
            dimensions = row.get("dimensions")
            if not isinstance(dimensions, dict):
                raise _HourlyEvidenceError("hourly_hour_identity_invalid")
            parsed = _tiktok_hour(dimensions.get("stat_time_hour"))
            try:
                stamp = datetime.fromisoformat(str(dimensions.get("stat_time_hour")).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                raise _HourlyEvidenceError("hourly_hour_identity_invalid") from None
            if not parsed or parsed[0] != day or stamp.minute or stamp.second or stamp.microsecond:
                raise _HourlyEvidenceError("hourly_provider_scope_mismatch")
            hour = parsed[1]
            if (type(dimensions.get("advertiser_id")) not in (str, int)
                    or str(dimensions["advertiser_id"]) != account_id
                    or (stamp.tzinfo is not None and stamp.utcoffset() !=
                        datetime.combine(day, datetime.min.time(), tzinfo=zone).replace(hour=hour).utcoffset())):
                raise _HourlyEvidenceError("hourly_provider_scope_mismatch")
            metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
            conversions = metrics.get("conversion")
        counts[hour] = counts.get(hour, 0) + 1
        amount = native_number(metrics.get("spend"))
        if counts[hour] != 1 or amount is None or not math.isfinite(float(amount)):
            buckets.pop(hour, None)
            continue
        buckets[hour] = {
            "spend": float(amount),
            "impressions": int(native_number(metrics.get("impressions")) or 0),
            "clicks": int(native_number(metrics.get("clicks")) or 0),
            "conversions": float(native_number(conversions) or 0),
        }
    return buckets, counts


async def _refresh_native_hourly(db, user_id, day, *, provider, token, accounts):
    observed_at = _iso()
    reference = datetime.fromisoformat(observed_at)
    timeout = META_HOURLY_TIMEOUT_SECONDS if provider == "meta" else TIKTOK_HOURLY_TIMEOUT_SECONDS
    saved = proven = 0
    errors = []
    async with httpx.AsyncClient(timeout=timeout) as client:
        for account in accounts:
            account_id = str(account.get("ad_account_id") or "").strip()
            timezone_name = _safe_timezone(account.get("timezone"))
            currency = str(account.get("currency") or "").strip().upper() or None
            buckets, counts, failure = {}, {}, None
            try:
                if provider == "meta":
                    rows, _ = await asyncio.wait_for(_meta_pages(
                        client, f"{meta.meta_graph_base()}/{account_id}/insights",
                        {"access_token": token, "appsecret_proof": meta.meta_appsecret_proof(token),
                         "fields": "account_id,spend,impressions,clicks,actions,account_currency,date_start,date_stop",
                         "time_range": json.dumps({"since": day.isoformat(), "until": day.isoformat()}, separators=(",", ":")),
                         "breakdowns": "hourly_stats_aggregated_by_advertiser_time_zone", "level": "account",
                         "use_account_attribution_setting": "true", "use_unified_attribution_setting": "true", "limit": 100},
                        operation="meta_hourly_insights", max_rows=MAX_EXPLICIT_HOUR_ROWS), timeout=timeout)
                else:
                    rows = await asyncio.wait_for(_tiktok_pages(
                        _TikTokHourlyClient(client), token, tiktok.TIKTOK_REPORT_URL,
                        {"advertiser_id": account_id, "report_type": "BASIC", "data_level": "AUCTION_ADVERTISER",
                         "dimensions": json.dumps(["advertiser_id", "stat_time_hour"], separators=(",", ":")),
                         "metrics": json.dumps(["spend", "impressions", "clicks", "conversion"], separators=(",", ":")),
                         "start_date": day.isoformat(), "end_date": day.isoformat()},
                        limit=MAX_EXPLICIT_HOUR_ROWS, deadline=monotonic_time.monotonic() + timeout), timeout=timeout)
                buckets, counts = _hourly_buckets(provider, account, day, rows)
            except Exception as exc:  # noqa: BLE001
                failure = getattr(exc, "code", None) or ("hourly_timeout" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else "hourly_response_incomplete")
            fx_rate, _ = (meta if provider == "meta" else tiktok)._fx_to_sar(currency)
            missing_elapsed = False
            for hour in range(24):
                bucket = buckets.get(hour)
                hour_started = local_hour_start_utc(day, hour, timezone_name) <= reference
                complete = bucket is not None and failure is None and hour_started
                if not complete and hour_started:
                    missing_elapsed = True
                await upsert_platform_hour(
                    db, user_id=user_id, provider=provider, ad_account_id=account_id,
                    display_name=account.get("display_name"), day=day, hour_index=hour,
                    account_timezone=timezone_name, currency_native=currency,
                    spend_native=bucket["spend"] if complete else None,
                    fx_rate_to_sar=fx_rate,
                    spend_sar=round(bucket["spend"] * fx_rate, 2) if complete and fx_rate is not None else None,
                    impressions=bucket["impressions"] if complete else 0,
                    clicks=bucket["clicks"] if complete else 0,
                    conversions=bucket["conversions"] if complete else 0,
                    source_mode=provider + "_marketing_hourly_reporting_v1", observed_at=observed_at,
                    coverage={"version": 1, "status": "complete" if complete else "incomplete",
                              "complete_response": failure is None,
                              "explicit_spend_present": bucket is not None and failure is None,
                              "provider_row_count": counts.get(hour, 0),
                              "reason": None if complete else failure or (
                                  "hour_not_observed_yet" if not hour_started else "hourly_explicit_amount_unproven")},
                )
                saved += 1
                proven += int(complete)
            if failure or missing_elapsed:
                errors.append({"ad_account_id": account_id,
                               "code": failure or "hourly_explicit_hours_missing",
                               "message": "Native account-hour evidence is incomplete."})
    return {"provider": META_PROVIDER_ID if provider == "meta" else TIKTOK_PROVIDER_ID,
            "status": "complete" if not errors else "partial" if proven else "failed",
            "hourly_rows_saved": saved, "errors_count": len(errors), "error_samples": errors[:5]}


async def _refresh_meta_hourly(db: Any, user_id: str, day: date) -> dict[str, Any]:
    if not meta_oauth_configured() or not meta.meta_reporting_enabled():
        return {"provider": META_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    await ensure_platform_hourly_indexes(db)
    access_token = await meta._credential(db, user_id, _utcnow())
    accounts = await meta._accounts(db, user_id)
    return await _refresh_native_hourly(db, user_id, day, provider="meta", token=access_token, accounts=accounts)


async def _refresh_tiktok_hourly(
    db: Any, user_id: str, day: date, *, account_ids: set[str] | None = None,
) -> dict[str, Any]:
    if not tiktok_oauth_configured() or not tiktok.tiktok_reporting_enabled():
        return {"provider": TIKTOK_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    await ensure_platform_hourly_indexes(db)
    access_token = await tiktok._credential(db, user_id)
    accounts = await tiktok._accounts(db, user_id)
    if account_ids is not None:
        requested_ids = {str(value) for value in account_ids}
        accounts = [account for account in accounts if account["ad_account_id"] in requested_ids]
    return await _refresh_native_hourly(db, user_id, day, provider="tiktok", token=access_token, accounts=accounts)


async def _refresh_snapchat(
    db: Any,
    user_id: str,
    start: date,
    end: date,
) -> dict[str, Any]:
    # The canonical Snapchat writer is the durable analytics scheduler.  A
    # second writer without a run record could be mistaken for a scheduler
    # fact when their write windows overlap, so Dashboard refresh is read-only.
    del db, user_id, start, end
    return {
        "provider": SNAPCHAT_PROVIDER_ID,
        "status": "incomplete",
        "reason": "canonical_dashboard_scheduler_required",
        "projection_write_reached": False,
        "rows_saved": 0,
        "errors_count": 0,
    }


async def _refresh_meta(db: Any, user_id: str, start: date, end: date) -> dict[str, Any]:
    if not meta_oauth_configured() or not meta.meta_reporting_enabled():
        return {"provider": META_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    daily = await meta.run_meta_reporting_sync(
        db,
        user_id,
        meta.MetaReportingSyncInput(
            days=(end - start).days + 1,
            from_date=start.isoformat(),
            to_date=end.isoformat(),
        ),
    )
    if start == end:
        hourly = await _refresh_meta_hourly(db, user_id, start)
        return {**daily, "hourly": hourly}
    return daily


async def _refresh_tiktok(db: Any, user_id: str, start: date, end: date) -> dict[str, Any]:
    if not tiktok_oauth_configured() or not tiktok.tiktok_reporting_enabled():
        return {"provider": TIKTOK_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    daily = await tiktok.run_tiktok_reporting_sync(
        db,
        user_id,
        tiktok.TikTokReportingSyncInput(
            days=(end - start).days + 1,
            from_date=start.isoformat(),
            to_date=end.isoformat(),
        ),
    )
    if start == end:
        hourly = await _refresh_tiktok_hourly(db, user_id, start)
        return {**daily, "hourly": hourly}
    return daily


async def _refresh_google(db: Any, user_id: str, start: date, end: date) -> dict[str, Any]:
    if not google_oauth_configured() or not google_ads_reporting_enabled():
        return {"provider": GOOGLE_ADS_PROVIDER_ID, "status": "skipped", "reason": "disabled"}
    return await run_google_ads_reporting_sync(
        db,
        user_id,
        date_from=start.isoformat(),
        date_to=end.isoformat(),
    )


async def refresh_dashboard_platform_spend(
    db: Any,
    user_id: str,
    *,
    date_from: str,
    date_to: str,
) -> dict[str, Any]:
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    days = (end - start).days + 1
    if end < start or days > MAX_REFRESH_DAYS:
        raise ValueError("dashboard_ads_platform_refresh_invalid_range")

    tasks = (
        _refresh_snapchat(db, user_id, start, end),
        _refresh_meta(db, user_id, start, end),
        _refresh_tiktok(db, user_id, start, end),
        _refresh_google(db, user_id, start, end),
    )
    raw = await asyncio.gather(*tasks, return_exceptions=True)
    results: list[dict[str, Any]] = []
    provider_ids = (
        SNAPCHAT_PROVIDER_ID,
        META_PROVIDER_ID,
        TIKTOK_PROVIDER_ID,
        GOOGLE_ADS_PROVIDER_ID,
    )
    for provider_id, item in zip(provider_ids, raw):
        if isinstance(item, Exception):
            results.append(
                {
                    "provider": provider_id,
                    "status": "failed",
                    "code": getattr(item, "code", "dashboard_platform_refresh_failed"),
                    "message": str(getattr(item, "message", item))[:300],
                }
            )
        else:
            results.append(item)
    return {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "results": results,
        "status": (
            "complete"
            if all(item.get("status") in {"complete", "skipped"} for item in results)
            else "partial"
        ),
        "source_only": True,
        "provider_write_reached": False,
        "campaign_write_reached": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }


__all__ = [
    "FOUR_PLATFORM_KEYS",
    "MAX_REFRESH_DAYS",
    "refresh_dashboard_platform_spend",
]
