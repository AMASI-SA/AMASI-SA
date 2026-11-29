"""Pure TikTok advertiser/day coverage; missing accounts are not zero spend."""
from __future__ import annotations
from collections import Counter
from datetime import date
from math import isfinite
from typing import Any


def valid_spend(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        number = float(value)
        return isfinite(number) and number >= 0
    except (ValueError, TypeError, OverflowError):
        return False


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
        proof = row.get("source_close_proof")
        if not isinstance(proof, dict):
            proof = {}
        has_source = (
            row.get("effective_cost_unresolved") is not True
            and valid_spend(row.get("spend_native"))
            and valid_spend(row.get("spend_sar"))
            and bool(row.get("currency_native"))
            and bool(row.get("account_timezone"))
            and proof.get("complete") is True
            and proof.get("complete_response") is True
            and proof.get("explicit_spend_present") is True
            and proof.get("account_id") == account
            and proof.get("business_date") == report_day
            and (
                float(row["spend_native"]) != 0
                or proof.get("zero_confirmed") is True
            )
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
