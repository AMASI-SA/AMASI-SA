"""TikTok's explicit empty-scope aggregate zero is REPORTING ONLY.

Never upgrades source_close_proof, authorizes accounting, or proves day-close.
Requires a successful, single-advertiser, single-day, exhausted native report
with explicit zero for every requested total. Empty lists alone stay unknown.
"""
from datetime import date, datetime
import hashlib
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .ad_daily_close_proof import close_proof, native_number, tiktok_evidence

KIND = "tiktok_scoped_zero_aggregate_observation_v1"
MODE = "tiktok_marketing_reporting_v2"
METRICS = ("spend", "impressions", "clicks", "conversion")
PAGE = {"page": 1, "page_size": 10, "total_page": 0, "total_number": 0}
EVIDENCE = {"page_info": PAGE, "total_metrics": {key: "0" for key in METRICS}}


def daily_report_params(account_id, day):
    return {
        "advertiser_id": account_id, "report_type": "BASIC",
        "data_level": "AUCTION_ADVERTISER",
        "dimensions": json.dumps(["advertiser_id"], separators=(",", ":")),
        "metrics": json.dumps(list(METRICS), separators=(",", ":")),
        "start_date": day.isoformat(), "end_date": day.isoformat(),
        "page": 1, "page_size": 10, "enable_total_metrics": "true",
    }


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _same(left, right):
    try:
        return _json(left) == _json(right)
    except (TypeError, ValueError, OverflowError):
        return False


def _zero(value):
    return (type(value) in (str, int, float)
            and len(str(value)) <= 64 and native_number(value) == 0)


def extract_empty_aggregate(data, *, account_id, day, params, status_code, provider_code):
    if (type(status_code) is not int or status_code != 200
            or type(provider_code) not in (int, str) or provider_code not in (0, "0")
            or not _same(params, daily_report_params(account_id, day))
            or not isinstance(data, dict) or type(data.get("list")) is not list
            or data["list"] != []):
        return None
    page, totals = data.get("page_info"), data.get("total_metrics")
    if not isinstance(page, dict) or not isinstance(totals, dict):
        return None
    if any(type(page.get(key)) is not int or page[key] != value
           for key, value in PAGE.items()):
        return None
    if not all(_zero(totals.get(key)) for key in METRICS):
        return None
    # If the aggregate includes an advertiser identity, it cannot contradict
    # the exact single-advertiser request. No cross-account aggregation.
    if "advertiser_id" in totals and totals["advertiser_id"] not in (account_id, "-"):
        return None
    return {"page_info": dict(PAGE), "total_metrics": {key: "0" for key in METRICS}}


def build_zero_observation(*, owner, account_id, business_date, timezone, currency,
                           observed_at, request_id, evidence):
    if (not _same(evidence, EVIDENCE)
            or not isinstance(owner, str) or not owner
            or not isinstance(account_id, str) or not account_id.isascii()
            or not account_id.isdigit() or not 1 <= len(account_id) <= 32
            or not isinstance(request_id, str) or not request_id.strip()
            or len(request_id) > 256
            or not isinstance(currency, str) or len(currency) != 3
            or not currency.isascii() or not currency.isalpha() or currency != currency.upper()
            or not isinstance(observed_at, str)):
        return None
    try:
        day = date.fromisoformat(business_date)
        observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        zone = ZoneInfo(timezone)
        if (day.isoformat() != business_date or observed.utcoffset() is None
                or day > observed.astimezone(zone).date()):
            return None
    except (TypeError, ValueError, ZoneInfoNotFoundError, OverflowError):
        return None
    result = {
        "version": 1, "kind": KIND, "owner_id": owner,
        "account_id": account_id, "business_date": business_date,
        "timezone": timezone, "currency": currency, "observed_at": observed_at,
        "request_id": request_id, "source_mode": MODE,
        "request": daily_report_params(account_id, day),
        "evidence": {"page_info": dict(PAGE),
                     "total_metrics": {key: "0" for key in METRICS}},
        "reporting_only": True, "accounting_eligible": False,
        "day_close_proven": False,
    }
    result["fingerprint"] = hashlib.sha256(_json(result).encode()).hexdigest()
    return result


def verified_zero_observation(row, account_id, report_day):
    proof = row.get("reporting_zero_observation")
    if (not isinstance(proof, dict) or row.get("provider") != "tiktok_ads"
            or row.get("source_mode") != MODE or row.get("source_only") is not True
            or row.get("accounting_eligible") is not False
            or row.get("empty_provider_row") is not True
            or not all(_zero(row.get(key)) for key in
                       ("spend_native", "spend_sar", "impressions", "clicks", "conversions"))
            or ("effective_spend_sar" in row and not _zero(row["effective_spend_sar"]))):
        return False
    expected = build_zero_observation(
        owner=row.get("user_id"), account_id=account_id, business_date=report_day,
        timezone=row.get("account_timezone"), currency=row.get("currency_native"),
        observed_at=row.get("observed_at"), request_id=row.get("request_id"),
        evidence=proof.get("evidence"),
    )
    if expected is None or not _same(proof, expected):
        return False
    # The canonical row-based close proof must remain exactly incomplete.
    close = close_proof(
        account_id=account_id, business_date=report_day,
        timezone=row["account_timezone"], currency=row["currency_native"],
        source_mode=MODE, observed_at=row["observed_at"],
        **tiktok_evidence({"list": [], "page_info": PAGE}, account_id),
    )
    return close["complete"] is False and _same(row.get("source_close_proof"), close)


def protect_prior_observation(previous, observed_at):
    """Do not erase spend, activity, stronger proof, or newer data with zero."""
    if not previous:
        return True
    close = previous.get("source_close_proof")
    if isinstance(close, dict) and close.get("complete") is True:
        return False
    if not all(_zero(previous.get(key)) for key in
               ("spend_native", "spend_sar", "impressions", "clicks", "conversions")):
        return False
    try:
        old = datetime.fromisoformat(previous["observed_at"].replace("Z", "+00:00"))
        new = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        return old.utcoffset() is not None and new.utcoffset() is not None and old <= new
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
