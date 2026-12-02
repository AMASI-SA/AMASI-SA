"""Pure TikTok advertiser/day coverage; missing accounts are not zero spend."""
from __future__ import annotations
from collections import Counter
from datetime import date, datetime
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def valid_spend(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        number = float(value)
        return isfinite(number) and number >= 0
    except (ValueError, TypeError, OverflowError):
        return False


def _source_proof_matches_row(row: dict[str, Any], account: str, report_day: str) -> bool:
    """Validate the canonical observation proof against this exact saved fact.

    A self-consistent hash alone cannot bind a proof to a different row. Bind
    the saved amount to the producer's exact storage conversion, then rebuild
    the v1 schema from the original decimal proof and saved identity. This
    proves a source observation, including one from today; it does not grant
    ledger day-close/finality.
    """
    # The integration package exports the reporting routes, which themselves
    # import this coverage reader. Resolve its pure proof builder only after
    # this module has initialized.
    from integrations_control_center.ad_daily_close_proof import close_proof, native_number

    proof = row.get("source_close_proof")
    if not isinstance(proof, dict):
        return False
    saved_amount = row.get("spend_native")
    amount = native_number(saved_amount)
    proof_amount = native_number(proof.get("spend_native"))
    count = proof.get("provider_row_count")
    if (
        type(proof.get("version")) is not int or proof["version"] != 1
        # tiktok_evidence proves an exhausted single advertiser/day response
        # only when total_number == len(rows) == 1.
        or type(count) is not int or count != 1
        or proof.get("complete") is not True
        or proof.get("complete_response") is not True
        or proof.get("explicit_spend_present") is not True
        or amount is None or proof_amount is None
        or proof.get("zero_confirmed") is not (proof_amount == 0)
    ):
        return False
    if isinstance(saved_amount, float):
        # _fetch_day stores float(provider_spend), while close_proof retains
        # the provider decimal text. Require that exact conversion, not an
        # epsilon comparison or a new fingerprint over the rounded float.
        try:
            projected = float(proof_amount)
        except (ValueError, OverflowError):
            return False
        if (not isfinite(projected) or projected != saved_amount
                or (proof_amount > 0 and projected == 0)):
            return False
    elif amount != proof_amount:
        # A string/decimal/integer representation has not lost float precision.
        return False
    observed_at = row.get("observed_at")
    account_timezone = row.get("account_timezone")
    currency = row.get("currency_native")
    source_mode = row.get("source_mode")
    if source_mode != "tiktok_marketing_reporting_v2":
        return False
    if not all(isinstance(value, str) and value for value in (
        observed_at, account_timezone, currency, source_mode,
    )):
        return False
    try:
        ZoneInfo(account_timezone)
        observed = datetime.fromisoformat(observed_at)
        if observed.tzinfo is None or observed.utcoffset() is None:
            return False
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return False
    expected = close_proof(
        account_id=account, business_date=report_day,
        timezone=account_timezone, currency=currency, spend=proof_amount,
        provider_row_count=count, complete_response=True,
        explicit_spend_present=True, identity_proven=True,
        source_mode=source_mode, observed_at=observed_at,
    )
    return expected["complete"] is True and proof == expected


def _reporting_proof_matches_row(row: dict[str, Any], account: str, report_day: str) -> bool:
    """Dashboard-only evidence; financial consumers retain the strict v1 validator."""
    if row.get("reporting_zero_observation") is not None:
        from integrations_control_center.tiktok_reporting_zero_observation import verified_zero_observation
        return verified_zero_observation(row, account, report_day)
    return _source_proof_matches_row(row, account, report_day)


def verified_tiktok_reporting_rows(
    account_ids: list[str], start: str, end: str, rows: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return coverage and only unambiguous, verified account-day facts."""
    unique_ids = set(account_ids)
    num_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    observed_pairs: set[tuple[str, str]] = set()
    verified: dict[tuple[str, str], dict[str, Any]] = {}
    invalid_pairs: set[tuple[str, str]] = set()
    duplicate_pairs: set[tuple[str, str]] = set()
    for row in rows:
        account = str(row.get("ad_account_id") or "")
        report_day = str(row.get("date") or "")
        if account not in unique_ids:
            continue
        pair = (account, report_day)
        try:
            canonical_day = date.fromisoformat(report_day).isoformat()
        except ValueError:
            invalid_pairs.add(pair)
            continue
        if canonical_day != report_day:
            invalid_pairs.add(pair)
            continue
        if not start <= report_day <= end:
            continue
        if pair in observed_pairs or pair in invalid_pairs:
            duplicate_pairs.add(pair)
        has_source = (
            row.get("effective_cost_unresolved") is not True
            and valid_spend(row.get("spend_native"))
            and valid_spend(row.get("spend_sar"))
            and _reporting_proof_matches_row(row, account, report_day)
        )
        if has_source:
            observed_pairs.add(pair)
            verified[pair] = row
        else:
            invalid_pairs.add(pair)
    expected = len(unique_ids) * num_days
    valid_pairs = observed_pairs - invalid_pairs - duplicate_pairs
    covered_accounts = {key[0] for key in valid_pairs}
    covered_day_counts = Counter(account_id for account_id, _ in valid_pairs)
    complete_accounts = {
        account_id for account_id in unique_ids
        if covered_day_counts[account_id] == num_days
    }
    missing_accounts = sorted(unique_ids - complete_accounts)
    covered = len(valid_pairs)
    complete = (
        len(unique_ids) == len(account_ids)
        and covered == expected
        and not invalid_pairs
        and not duplicate_pairs
    )
    return {
        "accounts_expected": len(unique_ids),
        "accounts_with_facts": len(covered_accounts),
        "expected_account_days": expected,
        "covered_account_days": covered,
        "missing_account_days": max(0, expected - covered),
        "missing_account_ids": missing_accounts[:20],
        "duplicate_account_days": len(duplicate_pairs),
        "coverage_complete": complete,
        "data_state": "complete" if complete else "incomplete",
    }, [row for pair, row in verified.items() if pair in valid_pairs]


def tiktok_reporting_coverage(
    account_ids: list[str], start: str, end: str, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    return verified_tiktok_reporting_rows(account_ids, start, end, rows)[0]




def costed_tiktok_reporting_rows(
    account_ids: list[str], start: str, end: str,
    raw_coverage: dict[str, Any], costed_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Combine source and valuation proof; never erase a raw-source exception."""
    coverage, rows = verified_tiktok_reporting_rows(account_ids, start, end, costed_rows)
    coverage["source_coverage_complete"] = raw_coverage["coverage_complete"]
    coverage["cost_unresolved_account_days"] = max(
        0, raw_coverage["covered_account_days"] - coverage["covered_account_days"]
    )
    coverage["duplicate_account_days"] = max(
        coverage["duplicate_account_days"], raw_coverage["duplicate_account_days"]
    )
    coverage["coverage_complete"] = (
        coverage["coverage_complete"] and raw_coverage["coverage_complete"]
    )
    coverage["data_state"] = "complete" if coverage["coverage_complete"] else "incomplete"
    return coverage, rows
