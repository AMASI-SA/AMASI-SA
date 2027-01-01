"""Read saved marketing evidence; never call providers or mutate accounting.

The caller supplies an owner-bound read-only database and current order cost
facts. The attribution ledger supplies attribution only, never a second P&L.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from snapchat_v2.models import build_attribution_key

RIYADH = ZoneInfo("Asia/Riyadh")
PLATFORMS = ("snapchat", "tiktok", "meta", "google")
DAILY_CAP_SAR = 15000
MAX_ROWS = 5000
MAX_SOURCE_AGE = 900
KNOWN_SUBTOTAL_BASIS = "saved_numeric_amounts_at_original_timestamps_may_include_previous_or_unqualified_observations"
SNAP_ATTRIBUTION_KEY = build_attribution_key("conversion", {"swipe": "28_DAY", "view": "7_DAY"})
ACCOUNTS = "mezan_integration_accounts_v2"
FX = "mezan_ad_account_cost_settings_v2"
HOURS = "mezan_ads_platform_hourly_v2"
SNAP_HOURS = "mezan_snapchat_hourly_facts_v2"
SNAP_ENTITIES = "mezan_snapchat_entity_facts_v2"
META_CAMPAIGNS = "mezan_meta_campaign_performance_daily_v2"
TIKTOK_ENTITIES = "mezan_tiktok_entities_v2"
TIKTOK_DAYS = "mezan_tiktok_entity_daily_v2"
LEDGER = "mezan_attribution_order_ledger_v1"
LINKS = "mezan_campaign_product_links_v2"


def _projection(*fields):
    return {"_id": 0, **{field: 1 for field in fields}}


COLLECTION_PROJECTIONS = {
    ACCOUNTS: _projection("user_id", "provider", "external_account_id", "ad_account_id",
        "mezan_integration_account_id", "connection_provenance", "connection_status",
        "mezan_selected", "currency", "timezone", "last_sync_at"),
    FX: _projection("user_id", "mezan_integration_account_id", "native_currency",
        "exchange_rate_to_sar", "updated_at"),
    HOURS: _projection("user_id", "provider", "ad_account_id", "hour_start_utc",
        "account_timezone", "currency_native", "spend_native", "observed_at", "updated_at",
        "coverage.version", "coverage.status", "coverage.complete_response",
        "coverage.explicit_spend_present", "coverage.provider_row_count", "coverage.provider",
        "coverage.ad_account_id", "coverage.hour_start_utc", "coverage.account_timezone",
        "coverage.currency_native", "coverage.observed_at"),
    SNAP_HOURS: _projection("user_id", "provider", "ad_account_id", "hour_start_utc",
        "hour_end_utc", "entity_type", "external_id", "campaign_id", "ad_squad_id", "ad_id",
        "currency", "account_timezone", "action_report_time", "attribution_key", "spend_native",
        "impressions", "swipes", "purchases", "purchase_value_native", "coverage.status", "coverage.data_state",
        "provisional", "updated_at"),
    SNAP_ENTITIES: _projection("user_id", "ad_account_id", "entity_type", "external_id",
        "campaign_id", "ad_squad_id", "active", "status", "updated_at", "last_seen_at",
        "raw.daily_budget_micro", "raw.lifetime_spend_cap_micro", "raw.lifetime_budget_micro",
        "raw.start_time", "raw.end_time"),
    META_CAMPAIGNS: _projection("user_id", "ad_account_id", "campaign_id", "date",
        "currency_native", "spend_native", "impressions", "clicks", "purchases",
        "purchase_value_native", "daily_budget_native", "lifetime_budget_native", "status",
        "effective_status", "start_time", "stop_time", "observed_at"),
    TIKTOK_ENTITIES: _projection("user_id", "ad_account_id", "entity_type", "complete",
        "observed_at", "entities.entity_id", "entities.campaign_id", "entities.adgroup_id",
        "entities.status", "entities.budget_native", "entities.budget_mode"),
    TIKTOK_DAYS: _projection("user_id", "ad_account_id", "entity_type", "date", "complete",
        "observed_at", "rows.entity_id", "rows.spend_native", "rows.impressions",
        "rows.clicks", "rows.conversions"),
    LEDGER: _projection("user_id", "order_key", "order_created_at", "updated_at",
        "attribution.provider", "attribution.account_id", "attribution.campaign_id",
        "attribution.ad_group_id", "attribution.ad_id", "attribution.quality",
        "attribution.decision_safe"),
    LINKS: _projection("user_id", "association_key", "revision", "event_id", "provider",
        "account_id", "campaign_id", "ad_squad_id", "ad_group_id", "ad_id", "state",
        "product_id", "product_variant_id", "valid_from", "valid_to", "recorded_at",
        "evidence.verification_status", "evidence.observed_at"),
}


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _money(value):
    return float(value.quantize(Decimal("0.01"))) if value is not None else None


def _instant(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _platform(value):
    value = str(value or "").lower()
    return {"snapchat_ads": "snapchat", "tiktok_ads": "tiktok", "meta_ads": "meta",
            "google_ads": "google", "facebook": "meta", "instagram": "meta"}.get(value, value)


def _permitted(platform, scopes):
    provider = "google_ads" if platform == "google" else platform + "_ads"
    return "mezan:finance:read" in scopes or "mezan:" + provider + ":read" in scopes


async def _read(db, collection, owner, query=None, *, limit=MAX_ROWS):
    cursor = db[collection].find({"user_id": owner, **(query or {})}, COLLECTION_PROJECTIONS[collection])
    rows = await cursor.limit(limit + 1).to_list(length=limit + 1)
    if len(rows) > limit:
        raise ValueError("ads_decision_source_scope_too_large")
    return rows


async def _context(db, owner):
    rows = await _read(db, ACCOUNTS, owner, {"provider": {"$in": [p + "_ads" for p in PLATFORMS]},
        "connection_provenance": "api_connection"}, limit=200)
    accounts, duplicates = {}, set()
    for row in rows:
        platform = _platform(row.get("provider"))
        aid = str(row.get("external_account_id") or row.get("ad_account_id") or "")
        if platform not in PLATFORMS or not aid:
            continue
        key = (platform, aid)
        if key in accounts:
            duplicates.add(key)
        accounts[key] = row
    ids = [row.get("mezan_integration_account_id") for row in accounts.values()]
    settings = await _read(db, FX, owner, {"mezan_integration_account_id": {"$in": ids}}, limit=200) if ids else []
    by_id, repeated = {}, set()
    for row in settings:
        key = row.get("mezan_integration_account_id")
        if key in by_id:
            repeated.add(key)
        by_id[key] = row
    for key in repeated:
        by_id[key] = {}
    return accounts, by_id, duplicates


def _rate(account, settings, currency):
    currency = str(currency or "").upper()
    native = str(account.get("currency") or "").upper()
    if not currency or native != currency:
        return None
    if currency == "SAR":
        return Decimal(1)
    setting = settings.get(account.get("mezan_integration_account_id")) or {}
    rate = _number(setting.get("exchange_rate_to_sar"))
    return rate if setting.get("native_currency") == currency and rate is not None and rate > 0 else None


def _source_time(row):
    return _instant(row.get("observed_at") or row.get("updated_at") or row.get("last_seen_at"))


def _provider_hour_complete(platform, row, account):
    if platform == "snapchat":
        return (row.get("coverage") or {}).get("status") == "complete"
    if platform not in {"meta", "tiktok"}:
        return True
    proof = row.get("coverage")
    if not isinstance(proof, dict):
        return False
    observed = _instant(proof.get("observed_at"))
    hour_start = _instant(row.get("hour_start_utc"))
    return (type(proof.get("version")) is int and proof["version"] == 1
        and proof.get("status") == "complete"
        and proof.get("complete_response") is True
        and proof.get("explicit_spend_present") is True
        and type(proof.get("provider_row_count")) is int and proof["provider_row_count"] == 1
        and proof.get("provider") == platform
        and proof.get("ad_account_id") == row.get("ad_account_id")
        and proof.get("hour_start_utc") == row.get("hour_start_utc")
        and proof.get("currency_native") == row.get("currency_native")
        and proof.get("account_timezone") == row.get("account_timezone") == account.get("timezone")
        and observed is not None and hour_start is not None and observed >= hour_start
        and observed == _instant(row.get("observed_at")))


def _serialize_time(value):
    return value.isoformat() if value is not None else None


def _sum_optional(values):
    values = list(values)
    return sum(values, Decimal(0)) if values and all(value is not None for value in values) else None


async def _budget_observations(db, owner, accounts, settings, now, scopes):
    """Return individual observed budgets; nested ceilings are never summed."""
    observations, missing = [], []

    async def catalogue_rows(collection, query, platform, account_id):
        cursor = db[collection].find({"user_id": owner, **(query or {})}, COLLECTION_PROJECTIONS[collection])
        from .ads_decision_sources import DecisionDatabase, MAX_ROWS as READ_MAX_ROWS
        if (platform == "snapchat" and isinstance(db, DecisionDatabase)
                and getattr(db.session, "in_transaction", False) is True):
            # The existing snapshot cursor accounts every batch against the
            # shared byte/row/deadline budget and closes on refusal. A raw or
            # nontransactional caller retains the conservative 500-row path.
            return [row async for row in cursor.limit(READ_MAX_ROWS + 1)]
        rows = await cursor.limit(501).to_list(length=501)
        if len(rows) > 500:
            missing.append({"platform": platform, "account_id": account_id,
                "reason": "saved_budget_catalogue_capacity", "source": collection,
                "source_limit": 500, "observed_rows": len(rows)})
        return rows[:500]

    for (platform, aid), account in accounts.items():
        if not _permitted(platform, scopes):
            missing.append({"platform": platform, "account_id": aid, "reason": "scope_missing"})
            continue
        if platform == "snapchat":
            rows = await catalogue_rows(SNAP_ENTITIES, {"ad_account_id": aid, "active": True,
                "entity_type": {"$in": ["campaign", "ad_squad"]}}, platform, aid)
            candidates = []
            for row in rows:
                raw = row.get("raw") or {}
                level = row.get("entity_type")
                lifetime = "lifetime_spend_cap_micro" if level == "campaign" else "lifetime_budget_micro"
                # These are independent configured limits, never additive
                # commitments. A campaign cap is not an Ad Squad budget.
                limits = [(field, mode, _number(raw[field])) for field, mode in
                    (("daily_budget_micro", "daily"), (lifetime, "lifetime"))
                    if raw.get(field) is not None]
                if not limits:
                    limits = [(None, "unknown", None)]
                for field, mode, value in limits:
                    if value is None or value < 0:
                        value = None
                        missing.append({"platform": platform, "account_id": aid,
                            "reason": "saved_native_budget_value_unproven"})
                    candidates.append((str(row.get("external_id") or ""), level,
                        value / Decimal(1000000) if value is not None else None, mode, row.get("status"),
                        raw.get("start_time"), raw.get("end_time"), _source_time(row)))
        elif platform == "meta":
            rows = await catalogue_rows(META_CAMPAIGNS, {"ad_account_id": aid,
                "date": {"$gte": (now.astimezone(RIYADH).date() - timedelta(days=2)).isoformat(),
                         "$lte": now.astimezone(RIYADH).date().isoformat()}}, platform, aid)
            latest = {}
            for row in rows:
                key = str(row.get("campaign_id") or "")
                if key and str(row.get("date") or "") >= str((latest.get(key) or {}).get("date") or ""):
                    latest[key] = row
            candidates = [(key, "campaign", _number(row.get("daily_budget_native")
                if row.get("daily_budget_native") is not None else row.get("lifetime_budget_native")),
                "daily" if row.get("daily_budget_native") is not None else "lifetime",
                row.get("effective_status") or row.get("status"), row.get("start_time"),
                row.get("stop_time"), _source_time(row)) for key, row in latest.items()]
        elif platform == "tiktok":
            rows = await _read(db, TIKTOK_ENTITIES, owner, {"ad_account_id": aid,
                "entity_type": {"$in": ["campaign", "adgroup"]}, "complete": True}, limit=2)
            candidates = [(str(entity.get("entity_id") or ""), row.get("entity_type"),
                _number(entity.get("budget_native")), str(entity.get("budget_mode") or "unknown"),
                entity.get("status"), None, None, _source_time(row))
                for row in rows for entity in row.get("entities") or []]
        else:
            candidates = []
        if not candidates:
            missing.append({"platform": platform, "account_id": aid, "reason": "saved_budget_catalogue_unavailable"})
        rate = _rate(account, settings, account.get("currency"))
        for entity_id, level, amount, mode, status, start, end, observed in candidates:
            begins, ends = _instant(start), _instant(end)
            state = "scheduled" if begins and begins > now else "ended" if ends and ends <= now else "active" if status in {
                "ACTIVE", "ENABLED", "ENABLE", "STATUS_ENABLE", "CAMPAIGN_STATUS_ENABLE", "ADGROUP_STATUS_ENABLE"} else "other"
            observations.append({"platform": platform, "account_id": aid, "entity_id": entity_id,
                "level": level, "status": status, "schedule_state": state, "budget_mode": mode,
                "amount_native": _money(amount), "currency": account.get("currency"),
                "amount_sar": _money(amount * rate) if amount is not None and rate is not None else None,
                "starts_at": _serialize_time(begins), "ends_at": _serialize_time(ends),
                "observed_at": _serialize_time(observed),
                "current": observed is not None and timedelta(0) <= now - observed <= timedelta(seconds=MAX_SOURCE_AGE)})
            if platform == "snapchat":
                observations[-1].update({"native_limit_field": "daily_budget_micro" if mode == "daily" else
                    ("lifetime_spend_cap_micro" if level == "campaign" else "lifetime_budget_micro")
                    if mode == "lifetime" else None,
                    "configured_limit_only": True, "authority_eligible": False})
    return {"items": observations[:100], "complete": not missing and len(observations) <= 100,
            "gaps": missing, "aggregation": "individual_observations_nested_and_lifetime_limits_not_added"}


async def budget_monitor(db, owner, period, *, scopes=frozenset()):
    now = _instant(period["now"])
    if now is None:
        raise ValueError("ads_decision_aware_time_required")
    day = now.astimezone(RIYADH).date()
    start = datetime.combine(day, time.min, RIYADH).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    required = [start + timedelta(hours=i) for i in range(int((now - start).total_seconds() // 3600) + 1)]
    accounts, settings, duplicates = await _context(db, owner)
    platform_rows, all_accounts = [], []
    # Public account amounts are rounded for display. Never feed them back
    # into combined spend, cap decisions or the closed-hour forecast.
    exact_spend, exact_known, exact_closed = {}, {}, {}
    for platform in PLATFORMS:
        parts = []
        for (selected_platform, aid), account in accounts.items():
            if selected_platform != platform:
                continue
            gaps, known, stamps, indexed = [], [], [], defaultdict(list)
            if not _permitted(platform, scopes):
                gaps.append("scope_missing")
                rows = []
            elif account.get("connection_status") != "connected":
                gaps.append("account_connection_unavailable")
                rows = []
            elif platform == "snapchat":
                rows = await _read(db, SNAP_HOURS, owner, {"ad_account_id": aid, "entity_type": "ad_account",
                    "action_report_time": "conversion", "attribution_key": SNAP_ATTRIBUTION_KEY,
                    "hour_start_utc": {"$gte": start, "$lt": min(now, end)}})
            else:
                rows = await _read(db, HOURS, owner, {"provider": platform, "ad_account_id": aid,
                    "hour_start_utc": {"$gte": start.isoformat(timespec="seconds"), "$lt": min(now, end).isoformat(timespec="seconds")}})
            for row in rows:
                point = _instant(row.get("hour_start_utc"))
                if point is not None and start <= point < min(now, end):
                    indexed[point].append(row)
            if (platform, aid) in duplicates:
                gaps.append("account_identity_ambiguous")
            closed_known = Decimal(0)
            closed_hours = 0
            qualified_hours = 0
            for point in required:
                rows_at_hour = indexed.get(point) or []
                if not rows_at_hour and point == now:
                    continue
                if len(rows_at_hour) != 1:
                    gaps.append("hour_missing" if not rows_at_hour else "hour_identity_ambiguous")
                    continue
                row = rows_at_hour[0]
                amount = _number(row.get("spend_native"))
                rate = _rate(account, settings, row.get("currency") if platform == "snapchat" else row.get("currency_native"))
                if amount is None or amount < 0:
                    gaps.append("spend_missing")
                    continue
                if rate is None:
                    gaps.append("fx_missing_or_currency_mismatch")
                    continue
                qualified = _provider_hour_complete(platform, row, account)
                if not qualified:
                    gaps.append("provider_hour_coverage_incomplete")
                    if platform not in {"meta", "tiktok"}:
                        continue
                # Preserve the existing saved-amount subtotal. Qualification
                # separately controls known hours, complete totals and forecasts.
                known.append(amount * rate)
                stamp = _source_time(row)
                if stamp is not None:
                    stamps.append(stamp)
                qualified_hours += int(qualified)
                if qualified and point + timedelta(hours=1) <= now:
                    closed_known += amount * rate
                    closed_hours += 1
            last = max(stamps) if stamps else None
            if len(stamps) != len(known) or not stamps or any(
                    not timedelta(minutes=-5) <= now - stamp <= timedelta(seconds=MAX_SOURCE_AGE) for stamp in stamps):
                gaps.append("source_stale_or_timestamp_missing")
            complete = bool(required) and not gaps
            amount = sum(known, Decimal(0)) if known else None
            exact_spend[(platform, aid)] = amount if complete else None
            exact_known[(platform, aid)] = amount
            exact_closed[(platform, aid)] = closed_known if closed_hours else None
            part = {"platform": platform, "account_id": aid, "currency": account.get("currency"),
                "timezone": account.get("timezone"), "spend_sar": _money(sum(known)) if complete else None,
                "known_subtotal_sar": _money(sum(known)) if known else None,
                "known_subtotal_basis": KNOWN_SUBTOTAL_BASIS, "complete": complete,
                "hours_expected": len(required), "hours_known": qualified_hours, "closed_hours_known": closed_hours,
                "closed_spend_sar": _money(closed_known) if closed_hours else None,
                "as_of": _serialize_time(last), "gaps": sorted(set(gaps)),
                "source": SNAP_HOURS if platform == "snapchat" else HOURS,
                "fx_source": FX if account.get("currency") != "SAR" else "same_currency_sar"}
            parts.append(part)
            all_accounts.append(part)
        total = _sum_optional(exact_spend[(platform, row["account_id"])] for row in parts)
        known = [exact_known[(platform, row["account_id"])] for row in parts
                 if exact_known[(platform, row["account_id"])] is not None]
        platform_rows.append({"platform": platform, "connected": bool(parts),
            "spend_sar": _money(total), "known_subtotal_sar": _money(sum(known)) if known else None,
            "complete": bool(parts) and all(row["complete"] for row in parts),
            "accounts": parts, "state": "observed" if parts else "not_connected"})
    total = _sum_optional(exact_spend.values())
    known = [value for value in exact_known.values() if value is not None]
    complete = bool(all_accounts) and all(row["complete"] for row in all_accounts)
    closed = min((row["closed_hours_known"] for row in all_accounts), default=0)
    forecast = None
    if complete and closed >= 3 and all(value is not None for value in exact_closed.values()):
        forecast = sum(exact_closed.values(), Decimal(0)) * Decimal(24) / Decimal(closed)
    alerts = []
    if total is not None and total >= DAILY_CAP_SAR:
        alerts.append("daily_cap_reached")
    elif total is not None and total >= DAILY_CAP_SAR * Decimal("0.9"):
        alerts.append("approaching_daily_cap")
    if forecast is not None and forecast > DAILY_CAP_SAR:
        alerts.append("forecast_exceeds_daily_cap")
    if not complete:
        alerts.append("spend_coverage_incomplete")
    budgets = await _budget_observations(db, owner, accounts, settings, now, scopes)
    return {"read_only": True, "currency": "SAR", "timezone": "Asia/Riyadh", "day": day.isoformat(),
        "day_start_utc": start.isoformat(), "day_end_utc": end.isoformat(), "daily_cap_sar": DAILY_CAP_SAR,
        "total_spend_sar": _money(total) if complete else None,
        "known_subtotal_sar": _money(sum(known)) if known else None,
        "known_subtotal_basis": KNOWN_SUBTOTAL_BASIS,
        "remaining_sar": _money(Decimal(DAILY_CAP_SAR) - total) if complete and total is not None else None,
        "forecast_end_of_day_sar": _money(forecast), "forecast_method": "mean_of_observed_closed_hours" if forecast is not None else None,
        "complete": complete, "platforms": platform_rows, "budgets": budgets, "alerts": alerts,
        "as_of": now.isoformat(), "unknown_is_zero": False, "automatic_spend_enforcement": False,
        "source_contract": {"accounts": ACCOUNTS, "hourly": [HOURS, SNAP_HOURS], "fx": FX}}


async def spend_for_period(db, owner, period, *, scopes=frozenset()):
    """Sum saved account-hour evidence over an arbitrary exact Riyadh period.

    Partial-hour boundaries have no exact allocation in these sources. Their
    known full-hour subtotal remains available, while the complete total does
    not become an estimate. Daily tables are intentionally unavailable here.
    """
    start, end, now = (_instant(period[key]) for key in ("start", "end", "now"))
    if start is None or end is None or now is None or end <= start:
        raise ValueError("ads_decision_aware_period_required")
    cutoff = min(end, now)
    accounts, settings, duplicates = await _context(db, owner)
    partial = any(value.minute or value.second or value.microsecond for value in (start, end))
    left = start.replace(minute=0, second=0, microsecond=0)
    required = []
    point = left
    while point < cutoff:
        if point >= start:
            required.append(point)
        point += timedelta(hours=1)
    rows_out = []
    exact_spend, exact_known = {}, {}
    for (platform, aid), account in accounts.items():
        gaps = []
        if not _permitted(platform, scopes):
            source_rows = []
            gaps.append("scope_missing")
        elif account.get("connection_status") != "connected":
            source_rows = []
            gaps.append("account_connection_unavailable")
        elif platform == "snapchat":
            source_rows = await _read(db, SNAP_HOURS, owner, {"ad_account_id": aid, "entity_type": "ad_account",
                "action_report_time": "conversion", "attribution_key": SNAP_ATTRIBUTION_KEY,
                "hour_start_utc": {"$gte": start, "$lt": cutoff}})
        else:
            source_rows = await _read(db, HOURS, owner, {"provider": platform, "ad_account_id": aid,
                "hour_start_utc": {"$gte": start.isoformat(timespec="seconds"), "$lt": cutoff.isoformat(timespec="seconds")}})
        by_hour = defaultdict(list)
        for row in source_rows:
            point = _instant(row.get("hour_start_utc"))
            if point is not None and start <= point < cutoff:
                by_hour[point].append(row)
        known, stamps, qualified_hours = [], [], 0
        for point in required:
            candidates = by_hour.get(point) or []
            if len(candidates) != 1:
                gaps.append("hour_missing" if not candidates else "hour_identity_ambiguous")
                continue
            row = candidates[0]
            amount = _number(row.get("spend_native"))
            rate = _rate(account, settings, row.get("currency") if platform == "snapchat" else row.get("currency_native"))
            if amount is None or amount < 0:
                gaps.append("spend_missing")
            elif rate is None:
                gaps.append("fx_missing_or_currency_mismatch")
            else:
                qualified = _provider_hour_complete(platform, row, account)
                if not qualified:
                    gaps.append("provider_hour_coverage_incomplete")
                if qualified or platform in {"meta", "tiktok"}:
                    if point + timedelta(hours=1) <= end:
                        known.append(amount * rate)
                        qualified_hours += int(qualified)
                    else:
                        gaps.append("partial_hour_boundary")
            stamp = _source_time(row)
            if stamp is not None:
                stamps.append(stamp)
        if partial:
            gaps.append("partial_hour_boundary")
        if end > now:
            gaps.append("period_contains_unobserved_future")
        if (platform, aid) in duplicates:
            gaps.append("account_identity_ambiguous")
        latest = max(stamps) if stamps else None
        if latest is None or len(stamps) != len(required):
            gaps.append("source_timestamp_missing")
        if any(stamp > now + timedelta(minutes=5) for stamp in stamps) or (end >= now and any(
                not timedelta(minutes=-5) <= now - stamp <= timedelta(seconds=MAX_SOURCE_AGE) for stamp in stamps)):
            gaps.append("source_stale_or_timestamp_missing")
        complete = bool(required) and not gaps
        amount = _money(sum(known, Decimal(0))) if known else None
        exact_spend[(platform, aid)] = sum(known, Decimal(0)) if complete else None
        exact_known[(platform, aid)] = sum(known, Decimal(0)) if known else None
        rows_out.append({"platform": platform, "account_id": aid, "complete": complete,
            "spend_sar": amount if complete else None, "known_subtotal_sar": amount,
            "known_subtotal_basis": KNOWN_SUBTOTAL_BASIS,
            "hours_expected": len(required), "hours_known": qualified_hours,
            "as_of": _serialize_time(latest), "gaps": sorted(set(gaps)),
            "source": SNAP_HOURS if platform == "snapchat" else HOURS, "fx_source": FX})
    platform_rows = []
    for platform in PLATFORMS:
        members = [row for row in rows_out if row["platform"] == platform]
        amount = _sum_optional(exact_spend[(platform, row["account_id"])] for row in members)
        known = [exact_known[(platform, row["account_id"])] for row in members
                 if exact_known[(platform, row["account_id"])] is not None]
        platform_rows.append({"platform": platform, "accounts": members, "connected": bool(members),
            "spend_sar": _money(amount), "known_subtotal_sar": _money(sum(known)) if known else None,
            "complete": bool(members) and all(row["complete"] for row in members)})
    total = _sum_optional(exact_spend.values())
    known = [value for value in exact_known.values() if value is not None]
    return {"read_only": True, "currency": "SAR", "timezone": "Asia/Riyadh",
        "period_start": start.isoformat(), "period_end": end.isoformat(),
        "total_spend_sar": _money(total), "known_subtotal_sar": _money(sum(known)) if known else None,
        "known_subtotal_basis": KNOWN_SUBTOTAL_BASIS,
        "complete": bool(rows_out) and all(row["complete"] for row in rows_out),
        "accounts": rows_out, "platforms": platform_rows, "unknown_is_zero": False,
        "source_contract": {"accounts": ACCOUNTS, "hourly": [HOURS, SNAP_HOURS], "fx": FX}}


def _entity_key(platform, aid, attribution, level):
    campaign = str(attribution.get("campaign_id") or "")
    group = str(attribution.get("ad_group_id") or attribution.get("ad_squad_id") or "")
    ad = str(attribution.get("ad_id") or "")
    entity = campaign if level == "campaign" else group if level == "group" else ad
    return (platform, aid, campaign, group if level != "campaign" else "", ad if level == "ad" else "") if entity else None


def _tiktok_performance_identity(entity_id, candidates, level):
    """Keep each native amount once; conflicting parents are never selected."""
    gaps = []
    if len(candidates) != 1:
        gaps.append("entity_catalogue_identity_ambiguous" if candidates else "entity_parent_identity_unproven")
    campaigns = {str(entity.get("campaign_id") or (entity_id if level == "campaign" else ""))
                 for entity in candidates}
    groups = {str(entity.get("adgroup_id") or "") for entity in candidates}
    campaign = entity_id if level == "campaign" else next(iter(campaigns)) if len(campaigns) == 1 else ""
    group = entity_id if level == "group" else next(iter(groups)) if level == "ad" and len(groups) == 1 else ""
    if (not campaign or level == "ad" and not group
            or level == "campaign" and any(value != entity_id for value in campaigns)):
        gaps.append("entity_parent_identity_unproven")
    return {"campaign_id": campaign, "ad_group_id": group,
            "ad_id": entity_id if level == "ad" else None}, gaps


async def _performance(db, owner, period, accounts, settings, level, arguments, scopes):
    """Read exactly one hierarchy level; account totals never become campaign spend."""
    result = {}
    start, end, now = (_instant(period[key]) for key in ("start", "end", "now"))
    first, last = period["from_date"], period["to_date"]
    for (platform, aid), account in accounts.items():
        if (arguments.get("platform") and arguments["platform"] != platform
                or arguments.get("account_id") and arguments["account_id"] != aid
                or not _permitted(platform, scopes)):
            continue
        if platform == "snapchat":
            entity_type = {"campaign": "campaign", "group": "ad_squad", "ad": "ad"}[level]
            query = {"ad_account_id": aid, "entity_type": entity_type, "action_report_time": "conversion",
                     "attribution_key": SNAP_ATTRIBUTION_KEY,
                     "hour_start_utc": {"$gte": start, "$lt": min(end, now)}}
            for arg, field in (("campaign_id", "campaign_id"), ("group_id", "ad_squad_id"), ("ad_id", "ad_id")):
                if arguments.get(arg):
                    query[field] = arguments[arg]
            # A dense week can exceed the per-read cap even when every day
            # fits. Keep the same snapshot, shared budget and row guard for
            # each disjoint window; never page by dropping source facts.
            point, cutoff = start, min(end, now)
            while point < cutoff:
                window_end = min(point + timedelta(days=1), cutoff)
                rows = await _read(db, SNAP_HOURS, owner, {**query,
                    "hour_start_utc": {"$gte": point, "$lt": window_end}})
                for row in rows:
                    identity = {"campaign_id": row.get("campaign_id") or (row.get("external_id") if level == "campaign" else None),
                                "ad_group_id": row.get("ad_squad_id"), "ad_id": row.get("ad_id")}
                    key = _entity_key(platform, aid, identity, level)
                    if not key:
                        continue
                    bucket = result.setdefault(key, [])
                    rate = _rate(account, settings, row.get("currency"))
                    bucket.append({**row, "_rate": rate, "_point": _instant(row.get("hour_start_utc")),
                                   "_coverage": (row.get("coverage") or {}).get("status") == "complete"})
                point = window_end
        elif platform == "meta" and level == "campaign":
            query = {"ad_account_id": aid, "date": {"$gte": first, "$lte": last}}
            if arguments.get("campaign_id"):
                query["campaign_id"] = arguments["campaign_id"]
            rows = await _read(db, META_CAMPAIGNS, owner, query)
            for row in rows:
                key = _entity_key(platform, aid, row, level)
                if key:
                    result.setdefault(key, []).append({**row,
                        "_rate": _rate(account, settings, row.get("currency_native")),
                        "_point": row.get("date"), "_coverage": True})
        elif platform == "tiktok":
            kind = {"campaign": "campaign", "group": "adgroup", "ad": "ad"}[level]
            catalogue = await _read(db, TIKTOK_ENTITIES, owner, {"ad_account_id": aid, "entity_type": kind, "complete": True}, limit=1)
            entities = defaultdict(list)
            for document in catalogue:
                for entity in document.get("entities") or []:
                    entities[str(entity.get("entity_id") or "")].append(entity)
            days = await _read(db, TIKTOK_DAYS, owner, {"ad_account_id": aid, "entity_type": kind,
                "date": {"$gte": first, "$lte": last}, "complete": True}, limit=93)
            for document in days:
                for row in document.get("rows") or []:
                    entity_id = str(row.get("entity_id") or "")
                    if not entity_id:
                        continue
                    identity, identity_gaps = _tiktok_performance_identity(entity_id, entities.get(entity_id) or [], level)
                    key = _entity_key(platform, aid, identity, level)
                    if key and not any(arguments.get(arg) and str(arguments[arg]) != value for arg, value in
                            (("campaign_id", key[2]), ("group_id", key[3]), ("ad_id", key[4]))):
                        result.setdefault(key, []).append({**row, "date": document.get("date"),
                            "observed_at": document.get("observed_at"), "_point": document.get("date"),
                            "_rate": _rate(account, settings, account.get("currency")), "_coverage": True,
                            "_identity_gaps": identity_gaps})
    return result


def _performance_summary(key, rows, account, period):
    platform = key[0]
    gaps = [gap for row in rows for gap in row.get("_identity_gaps") or []]
    points = [row.get("_point") for row in rows]
    if not rows:
        gaps.append("entity_spend_unavailable")
    if len(set(str(point) for point in points)) != len(points):
        gaps.append("entity_fact_identity_ambiguous")
    if platform in {"meta", "tiktok"} and account.get("timezone") != "Asia/Riyadh":
        gaps.append("account_day_does_not_match_riyadh_period")
    if rows and any(not row.get("_coverage") for row in rows):
        gaps.append("entity_coverage_incomplete")
    if rows and any(row.get("_rate") is None for row in rows):
        gaps.append("fx_missing_or_currency_mismatch")
    start, end, now = (_instant(period[field]) for field in ("start", "end", "now"))
    expected = (int((min(end, now) - start).total_seconds() // 3600) + int(min(end, now).minute > 0 or min(end, now).second > 0)
                if platform == "snapchat" else (end.astimezone(RIYADH).date() - start.astimezone(RIYADH).date()).days)
    if len(points) != expected:
        gaps.append("entity_period_coverage_incomplete")
    spend_parts = [(_number(row.get("spend_native")) * row["_rate"]
                   if _number(row.get("spend_native")) is not None and row.get("_rate") is not None else None) for row in rows]
    spend = _sum_optional(spend_parts) if not gaps else None
    stamps = [_source_time(row) for row in rows]
    last = max((stamp for stamp in stamps if stamp is not None), default=None)
    if any(stamp is None or stamp > now + timedelta(minutes=5) or
           (min(end, now) == now and now - stamp > timedelta(seconds=MAX_SOURCE_AGE)) for stamp in stamps) or not stamps:
        gaps.append("source_stale_or_timestamp_missing")
        spend = None
    def metric(field):
        values = [_number(row.get(field)) for row in rows]
        return _money(_sum_optional(values))
    value = _sum_optional(_number(row.get("purchase_value_native")) * row["_rate"]
        if _number(row.get("purchase_value_native")) is not None and row.get("_rate") is not None else None for row in rows)
    return {"spend_sar": _money(spend), "known_spend_subtotal_sar": _money(sum(
        (value for value in spend_parts if value is not None), Decimal(0))) if any(value is not None for value in spend_parts) else None,
        "purchases": metric("purchases"), "purchase_value_sar": _money(value),
        "roas": float(value / spend) if value is not None and spend is not None and spend > 0 else None,
        "conversions": metric("conversions"),
        "clicks": metric("swipes" if platform == "snapchat" else "clicks"),
        "impressions": metric("impressions"), "as_of": _serialize_time(last),
        "complete": spend is not None and not gaps, "gaps": sorted(set(gaps)),
        "basis": "provider_reported_attribution_not_confirmed_mezan_orders"}


async def campaign_profitability(db, owner, period, order_facts, *, arguments=None, scopes=frozenset()):
    from .ads_decision_profit import MARGIN_SCOPE, MARGIN_SOURCE
    arguments = arguments or {}
    level = arguments.get("level", "campaign")
    if level not in {"campaign", "group", "ad"}:
        raise ValueError("ads_decision_invalid_entity_level")
    accounts, settings, duplicates = await _context(db, owner)
    performance = await _performance(db, owner, period, accounts, settings, level, arguments, scopes)
    keys = [str(row.get("order_key") or "") for row in order_facts if row.get("order_key")]
    ledger = await _read(db, LEDGER, owner, {"order_key": {"$in": sorted(set(keys))}}) if keys else []
    claims = defaultdict(list)
    for row in ledger:
        claims[str(row.get("order_key") or "")].append(row.get("attribution") or {})
    counts = Counter(keys)
    buckets = {key: [] for key in performance}
    ambiguous = unattributed = scope_missing = 0
    seen_orders = set()
    for order in order_facts:
        identity = str(order.get("order_key") or "")
        if not identity:
            unattributed += 1
            continue
        if identity in seen_orders:
            continue
        seen_orders.add(identity)
        candidates = claims.get(identity) or []
        if len(candidates) > 1 or counts[identity] > 1:
            ambiguous += 1
            continue
        attribution = candidates[0] if candidates else {}
        if attribution.get("quality") != "confirmed" or attribution.get("decision_safe") is not True:
            if attribution.get("quality") == "ambiguous":
                ambiguous += 1
            else:
                unattributed += 1
            continue
        platform = _platform(attribution.get("provider"))
        aid = str(attribution.get("account_id") or "")
        if (platform, aid) not in accounts or not _permitted(platform, scopes):
            scope_missing += 1
            continue
        key = _entity_key(platform, aid, attribution, level)
        if key is None:
            unattributed += 1
            continue
        if any(arguments.get(arg) and str(arguments[arg]) != value for arg, value in
               (("platform", key[0]), ("account_id", key[1]), ("campaign_id", key[2]), ("group_id", str(attribution.get("ad_group_id") or "")),
                ("ad_id", str(attribution.get("ad_id") or "")))):
            continue
        buckets.setdefault(key, []).append(order)
    # Unresolved orders cannot be distributed to an entity or certify its P&L.
    attribution_complete = not (ambiguous or unattributed or scope_missing)
    empty_total = Decimal(0) if attribution_complete else None
    links = await _read(db, LINKS, owner, {"campaign_id": {"$in": sorted({key[2] for key in buckets})}}) if buckets else []
    # Link rows are append-only events. Resolve the newest event before checking
    # active/verified; an old verified event cannot revive a detached product.
    latest = {}
    for link in links:
        recorded = _instant(link.get("recorded_at"))
        if recorded is not None and recorded >= _instant(period["end"]):
            continue
        identity = str(link.get("association_key") or link.get("event_id") or "")
        revision = _number(link.get("revision"))
        if identity and (identity not in latest or (revision or 0) > (_number(latest[identity].get("revision")) or 0)):
            latest[identity] = link
    items = []
    for key, orders in buckets.items():
        account = accounts.get(key[:2]) or {}
        provider = _performance_summary(key, performance.get(key) or [], account, period)
        confirmed = [order for order in orders if order.get("confirmed") is True]
        costs_complete = all(order.get("complete") is True and _number(order.get("profit_before_ads_sar")) is not None for order in confirmed)
        complete = attribution_complete and costs_complete
        before = sum((_number(order["profit_before_ads_sar"]) for order in confirmed), Decimal(0)) if complete else None
        revenue = _sum_optional(_number(order.get("revenue_sar")) for order in confirmed) if confirmed else empty_total
        ex_vat = _sum_optional(_number(order.get("revenue_ex_vat_sar")) for order in confirmed) if confirmed else empty_total
        spend = _number(provider["spend_sar"])
        margin_values = [_number(order.get("order_margin_before_shared_operating_expenses_sar")) for order in confirmed]
        margin_complete = attribution_complete and bool(confirmed) and all(order.get("native_order_margin_complete") is True for order in confirmed) and all(value is not None for value in margin_values)
        native_margin = sum(margin_values, Decimal(0)) if margin_complete else None
        after = before - spend if before is not None and spend is not None else None
        product_cost = _sum_optional(_number(order.get("product_cost_sar")) for order in confirmed) if confirmed else empty_total
        execution_cost = _sum_optional(_number(order.get("execution_cost_sar")) for order in confirmed) if confirmed else empty_total
        roi_cost = (product_cost + execution_cost + spend if product_cost is not None
                    and execution_cost is not None and spend is not None else None)
        purchased = {}
        for order in confirmed:
            for product in order.get("products") or []:
                pkey = (str(product.get("product_id") or ""), str(product.get("variant_id") or ""), str(product.get("sku") or ""))
                target = purchased.setdefault(pkey, {"product_id": pkey[0] or None, "variant_id": pkey[1] or None,
                    "sku": pkey[2] or None, "quantity": 0.0})
                quantity = _number(product.get("quantity"))
                target["quantity"] = target["quantity"] + float(quantity) if quantity is not None and target["quantity"] is not None else None
        advertised = []
        for link in latest.values():
            if (link.get("state") != "active" or (link.get("evidence") or {}).get("verification_status") != "verified"
                    or _platform(link.get("provider")) != key[0] or str(link.get("account_id") or "") != key[1]
                    or str(link.get("campaign_id") or "") != key[2]):
                continue
            valid_from, valid_to = _instant(link.get("valid_from")), _instant(link.get("valid_to"))
            if valid_from is not None and valid_from >= _instant(period["end"]) or valid_to is not None and valid_to <= _instant(period["start"]):
                continue
            if level != "campaign" and str(link.get("ad_squad_id") or link.get("ad_group_id") or "") not in {"", key[3]}:
                continue
            if level == "ad" and str(link.get("ad_id") or "") not in {"", key[4]}:
                continue
            advertised.append({"product_id": link.get("product_id"), "variant_id": link.get("product_variant_id")})
        statuses = Counter(str(order.get("status_category") or "unknown") for order in orders)
        gaps = list(provider["gaps"])
        if not costs_complete:
            gaps.append("confirmed_order_costs_incomplete")
        if not attribution_complete:
            gaps.append("order_attribution_incomplete")
        if confirmed and ex_vat is None:
            gaps.append("confirmed_order_vat_basis_incomplete")
        if key[:2] in duplicates:
            gaps.append("account_identity_ambiguous")
        proven = not gaps and before is not None and spend is not None
        items.append({"platform": key[0], "account_id": key[1], "campaign_id": key[2],
            "group_id": key[3] or None, "ad_id": key[4] or None, "level": level,
            "spend_sar": provider["spend_sar"], "platform_attribution": provider,
            "salla": {"confirmed_orders": len(confirmed), "pending_orders": statuses["pending"],
                "cancelled_orders": statuses["cancelled"], "refunded_orders": statuses["refunded"],
                "revenue_sar": _money(revenue), "revenue_ex_vat_sar": _money(ex_vat),
                "revenue_basis": "native_order_total_after_discounts_including_vat_and_customer_shipping",
                "product_cost_sar": _money(product_cost), "execution_cost_sar": _money(execution_cost),
                "new_customers": None, "returning_customers": None,
                "source": LEDGER + ":attribution_only;current_mezan_order_cost_authority:financial_facts"},
            "advertised_products": advertised[:25], "purchased_products": list(purchased.values())[:25],
            "profit_before_advertising_sar": _money(before), "profit_after_advertising_sar": _money(after),
            "order_margin_before_shared_operating_expenses_sar": _money(native_margin),
            "known_order_margin_before_shared_operating_expenses_subtotal_sar": _money(sum((value for value in margin_values if value is not None), Decimal(0))) if any(value is not None for value in margin_values) else None,
            "order_margin_after_ads_before_unallocated_expenses_sar": _money(native_margin - spend) if native_margin is not None and spend is not None else None,
            "native_order_margin_complete": margin_complete, "margin_scope": MARGIN_SCOPE, "margin_source_contract": MARGIN_SOURCE,
            "margin_missing_data": sorted({gap for order in confirmed for gap in order.get("margin_missing_data", [])}),
            "expense_coverage_gaps": sorted({gap for order in confirmed for gap in order.get("expense_coverage_gaps", [])}),
            "cost_per_confirmed_order_sar": _money(spend / len(confirmed)) if attribution_complete and spend is not None and confirmed else None,
            "customer_acquisition_cost_sar": None,
            "roas": float(ex_vat / spend) if attribution_complete and ex_vat is not None and spend is not None and spend > 0 else None,
            "roi": float(after / roi_cost) if after is not None and roi_cost is not None and roi_cost > 0 else None,
            "conversion_rate": float(Decimal(len(confirmed)) / _number(provider["clicks"])) if attribution_complete and _number(provider["clicks"]) is not None
                and _number(provider["clicks"]) > 0 else None,
            "conversion_rate_basis": "salla_confirmed_orders_per_provider_click_not_unique_customer_rate",
            "complete": proven, "eligible_to_scale": proven and after is not None and after > 0 and bool(confirmed),
            "scale_eligibility_basis": "financial_only_requires_separate_inventory_and_execution_readiness",
            "profitability_status": "unknown" if not proven else "profitable" if after > 0 else "loss" if after < 0 else "break_even",
            "gaps": sorted(set(gaps)), "as_of": provider["as_of"]})
    items.sort(key=lambda row: (row["profit_after_advertising_sar"] is None,
        -(row["profit_after_advertising_sar"] or 0), row["platform"], row["campaign_id"]))
    limit, offset = max(1, min(25, int(arguments.get("limit", 25)))), max(0, int(arguments.get("offset", 0)))
    page = items[offset:offset + limit]
    return {"read_only": True, "currency": "SAR", "timezone": "Asia/Riyadh", "level": level,
        "period": {"from": period["from_date"], "to": period["to_date"]}, "items": page,
        "total_entities": len(items), "next_offset": offset + limit if offset + limit < len(items) else None,
        "complete": bool(items) and all(row["complete"] for row in items) and not (ambiguous or unattributed or scope_missing),
        "attribution_coverage": {"source_orders": len(order_facts), "ambiguous_orders": ambiguous,
            "unattributed_orders": unattributed, "scope_or_account_unavailable_orders": scope_missing,
            "policy": "one_canonical_order_one_confirmed_owner_across_all_platforms"},
        "platform_vs_salla": "separate_evidence_never_added_or_redistributed",
        "unknown_is_zero": False, "source_contract": {"attribution": LEDGER, "product_links": LINKS,
            "financial_facts": "caller_current_mezan_order_cost_authority"},
        "gaps": ["google_saved_entity_performance_and_budget_catalogue_unavailable"] if any(key[0] == "google" for key in accounts) else []}
