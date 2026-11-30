"""Independent #2206 extension of the immutable 05b159dc response contract.

The reference checkout, its responses, and all existing numerical fee/cost
oracles stay unchanged. This module reads only those historical responses and
the named frozen fixture. It never imports a production calculator or consumes
a candidate response. The seed has two connected TikTok accounts, sparse rows
without native-currency/close proof, fixed Meta terms, no Google account, and
no accepted statement state. Those facts determine the narrow changes below.
"""
from copy import deepcopy
from collections import Counter
from datetime import date, timedelta
import json
import re

from dashboard_runtime_fee_contract import (
    INDEX_CASES, MIXED_CASES, MUTATION_CASES, _fixture_contract,
)


STATEMENT_STATES = "operational_balance_states_v1"
STATEMENT_HEADER_PROJECTION = {
    "_id": 1, "owner_id": 1, "revision": 1, "status": 1,
    "started_at": 1, "engine.as_of": 1,
}
MIXED = "test_dashboard_mixed_permissions_and_tenants"
MUTATIONS = "test_existing_independent_read_mutations"
INDEX = "test_mutations_during_index_preserve_captured_catalog_and_later_reads"
TIKTOK_IDS = ["tiktok-selected", "tiktok-unselected"]
SEED_DAYS = {"2026-09-30", "2026-10-01", "2026-10-08"}


def frozen_case(fixture_case):
    match = re.fullmatch(
        r"tests/test_dashboard_b_index_cooperative_correctness\.py::"
        r"([^:]+)\[([^]]+)\]::request-(\d+)", fixture_case or "")
    assert match, "Combined contract requires the immutable named fixture"
    family, case, request = match.groups()
    allowed = {MIXED: MIXED_CASES, MUTATIONS: MUTATION_CASES, INDEX: INDEX_CASES}
    assert family in allowed and case in allowed[family], "Unreviewed combined fixture"
    # Four budgets, with one extra fresh request after each catalog mutation.
    assert int(request) < (8 if family == INDEX and case == "catalog" else 4)
    return family, case


def _insert_after(mapping, boundary, fields):
    assert boundary in mapping and not (set(mapping) & set(fields))
    expanded = {}
    for key, value in mapping.items():
        expanded[key] = value
        if key == boundary:
            expanded.update(fields)
    mapping.clear()
    mapping.update(expanded)


def expected_statement_header_commands(audit, historical_response, fixture_case):
    """Only the empty, exact-owner header existence read may be added.

    Production e144d6d extends actual statement-fee precedence to every
    selected platform, not only unresolved BNPL tariffs. In immutable 05b159dc,
    every allowed case has a captured, non-actual pricing order except the
    empty-period and permission-denied cases. The no-matching-filter case
    retains its blank-method order; mutation schedules retain their first
    pricing order even when a later financial cohort becomes empty. The six
    index schedules retain two orders (including each fresh catalog request).

    These fixture facts require exactly 156 headers across 164 requests:
    152 for fixture-owner and four for fixture-other. The seed creates no
    operational state, so no event/full-snapshot/approval read may follow.
    Partial focused read-guard unit fixtures do not contain this source.
    """
    if "product_cost_v2" not in historical_response or "payment_breakdown" not in historical_response:
        return []
    family, case = frozen_case(fixture_case)
    owner = "fixture-other" if family == MIXED and case == "other_owner" else "fixture-owner"
    assert audit["owner_id"] == owner, "Statement header owner differs from frozen cohort"
    if family == MIXED and case in {"empty_period", "permission_denied"}:
        return []
    return [{
        "operation": "find", "collection": STATEMENT_STATES,
        "database": audit["database"], "command_database": audit["database"],
        "filter": {"_id": owner, "owner_id": owner},
        "projection": deepcopy(STATEMENT_HEADER_PROJECTION),
        "limit": 1, "single_batch": True, "unreviewed_fields": [],
    }]


def assert_statement_header_read_contract(audit, baseline, runtime, historical_response, fixture_case):
    """Prove the exact empty header read before permitting its normalization."""
    expected = expected_statement_header_commands(audit, historical_response, fixture_case)
    if "product_cost_v2" in historical_response and "payment_breakdown" in historical_response:
        assert "statement_fee_commands" in audit, "Complete frozen response requires statement read evidence"
    canonical = lambda rows: Counter(json.dumps(row, sort_keys=True) for row in rows)
    assert canonical(audit.get("statement_fee_commands", [])) == canonical(expected), \
        "Unexpected statement fee header query, owner, projection, operation or count"
    assert STATEMENT_STATES not in baseline["collections"]
    if expected:
        assert runtime["collections"].get(STATEMENT_STATES) == 0, \
            "Immutable fixture unexpectedly read an operational statement state"
    else:
        assert STATEMENT_STATES not in runtime["collections"], \
            "Unrequested operational statement source read"
    return expected


def _extend_fee_metadata(response, fixture_case):
    blank, unknown_fx, _ = _fixture_contract(fixture_case)
    authority = response["payment_fee_authority"]
    reviews = []
    if unknown_fx:
        reviews.append({"order_number": "1000010", "payment_method": "tamara",
                        "reason_code": "payment_sales_currency_unverified",
                        "evidence_state": "review_required"})
    if blank:
        reviews.append({"order_number": "1000014", "payment_method": "غير محدد",
                        "reason_code": "payment_method_unconfigured",
                        "evidence_state": "review_required"})
    _insert_after(authority, "reason_codes", {
        "review_orders": reviews, "review_order_count": len(reviews),
        "review_rows_truncated": 0,
    })
    _insert_after(authority, "electronic_cash_basis_complete", {
        "bnpl_cash_basis_complete": True, "bnpl_fees_complete": not unknown_fx,
        "bank_fees_complete": True,
    })


def _retained_meta_accounts(old_bank, dates, tiktok_expected):
    """Validate frozen fixed terms; retain their original monetary bytes."""
    source_days = len(set(dates) & SEED_DAYS) if tiktok_expected else 0
    accounts = old_bank["accounts"]
    expected_ids = (["meta-selected", *TIKTOK_IDS] if source_days else [])
    assert [row["external_account_id"] for row in accounts] == expected_ids
    for row in accounts:
        assert row["source_rows"] == source_days
        assert row["native_currency"] == "USD" and row["exchange_rate_to_sar"] == 3.7544
        assert row["bank_commission_pct"] == 2.3 and row["apply_bank_commission"] is True
        assert row["configured"] is True and row["native_spend_complete"] is True
        assert row["spend_native"] == round(10.015 * source_days, 6)
        assert row["spend_sar"] == round(10.015 * 3.7544 * source_days, 2)
        assert row["bank_commission_fee_sar"] == round(row["spend_sar"] * .023, 2)
    assert old_bank["total_fee_sar"] == round(sum(row["bank_commission_fee_sar"] for row in accounts), 2)
    retained = [deepcopy(row) for row in accounts if row["provider"] == "meta_ads"]
    for row in retained:
        _insert_after(row, "apply_bank_commission", {"bank_commission_policy_complete": True})
        _insert_after(row, "source_rows", {"fee_subject_spend_sar": row["spend_sar"]})
        _insert_after(row, "bank_commission_fee_sar", {"bank_commission_complete": True})
    return retained


def _extend_bank_contract(response, dates, tiktok_expected):
    ads, totals = response["ads_v2"], response["totals"]
    bank = ads["bank_commissions"]
    old_fee = bank["total_fee_sar"]
    accounts = _retained_meta_accounts(bank, dates, tiktok_expected)
    rows = sum(row["source_rows"] for row in accounts)
    known_fee = round(sum(row["bank_commission_fee_sar"] for row in accounts), 2)
    subject = round(sum(row["spend_sar"] for row in accounts) + 0.0, 2)
    old_coverage = bank["coverage"]
    assert old_coverage["snapchat"] == {"complete": True} and old_coverage["complete"] is True
    base = deepcopy(old_coverage["meta_tiktok"])
    assert base == {
        "source_rows": rows * 3, "native_spend_rows": rows * 3,
        "stored_sar_fallback_rows": 0, "unresolved_rows": 0,
        "configured_accounts": len(accounts) * 3, "defaulted_accounts": 0,
        "complete": True, "legacy_ads_currency_settings_read": False,
        "accounting_write_reached": False, "qoyod_write_reached": False,
    }, "Unreviewed frozen advertising valuation evidence"
    base.update(source_rows=rows, native_spend_rows=rows, configured_accounts=len(accounts))
    _insert_after(base, "unresolved_rows", {
        "tiktok_fx_unresolved_rows": 0, "tiktok_binding_unresolved_rows": 0,
        "meta_numeric_unresolved_rows": 0,
    })
    base.update(unresolved_bank_commission_accounts=0, bank_commission_complete=True)
    # No Google accounts are seeded. A positive manual observation proves
    # its spend, but it cannot prove the bank terms of an unidentified account.
    google_covered = ads["breakdown"]["google_transitional"] == 0
    complete = not tiktok_expected and google_covered
    bank.update(accounts=accounts, total_fee_sar=round(float(known_fee), 2) if complete else None,
                fee_subject_spend_sar=subject, total_effective_spend_sar=subject,
                coverage={"meta_tiktok": base, "snapchat": {"complete": True},
                          "complete": complete, "tiktok_reporting_complete": not tiktok_expected,
                          "meta_tiktok_fee_available": True, "snapchat_fee_available": True,
                          "google_fee_covered": google_covered, "provisional": False})
    _insert_after(bank, "total_fee_sar", {"known_fee_sar": known_fee})
    if not complete:
        bank["recognized_commissions"] = {
            "accounts": deepcopy(accounts), "total_fee_sar": round(float(known_fee), 2),
            "fee_subject_spend_sar": subject,
        }
    ads["spend_quality"]["meta_tiktok_cost_coverage"] = deepcopy(base)
    totals["ad_bank_commission_fees"] = round(float(known_fee), 2) if complete else None
    # The order authority was already independently derived. Remove only
    # obsolete TikTok bank amounts, never merchant fees or any known Meta fee.
    if totals["total_payment_fees"] is not None:
        assert totals["total_payment_fees"] == round(
            response["payment_fee_authority"]["known_payment_fees_sar"] + old_fee, 2)
        totals["total_payment_fees"] = round(totals["total_payment_fees"] - old_fee + known_fee, 2)
    for group in response["payment_breakdown"]:
        if group["key"] != "ad_bank_commissions":
            continue
        group["sub_methods"] = [row for row in group["sub_methods"] if row["provider"] == "meta_ads"]
        assert len(group["sub_methods"]) == len(accounts)
        group.update(total_sales=subject, fee_amount=round(float(known_fee), 2),
                     commission_percent=round(known_fee / subject * 100, 4) if subject else 0.0)
    return base


def extend_combined_fee_tiktok_contract(response, *, fixture_case):
    """Add only the owner-approved missing-evidence and fee visibility contract."""
    if not {"payment_fee_authority", "financial_cohort", "ads_v2"}.issubset(response):
        return response
    family, case = frozen_case(fixture_case)
    assert case != "permission_denied", "Permission failure gained financial data"
    _extend_fee_metadata(response, fixture_case)
    ads, totals = response["ads_v2"], response["totals"]
    dates = [row["date"] for row in ads["history"]]
    assert dates
    start, end = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
    assert dates == [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    tiktok_expected = family == MIXED and case != "other_owner"
    _extend_bank_contract(response, dates, tiktok_expected)
    known_days = {}
    if tiktok_expected:
        # Pinned seed: native amount is present but currency_native and close
        # proof are absent for BOTH connected accounts. None of their days
        # proves a full amount, including dates with no provider observation.
        coverage = {
            "accounts_expected": 2, "accounts_with_facts": 0,
            "expected_account_days": 2 * len(dates), "covered_account_days": 0,
            "missing_account_days": 2 * len(dates), "missing_account_ids": list(TIKTOK_IDS),
            "duplicate_account_days": 0, "coverage_complete": False, "data_state": "incomplete",
            "source_coverage_complete": False, "cost_unresolved_account_days": 0,
        }
        old_tiktok = ads["breakdown"]["tiktok"]
        known = round(ads["known_subtotal_sar"] - old_tiktok, 2)
        ads["breakdown"]["tiktok"] = 0  # compatibility known subtotal, not a complete amount
        ads["known_subtotal_sar"], ads["total"] = known, None
        for row in ads["history"]:
            row["tiktok"] = None
        known_days = dict.fromkeys(dates)
        provider = ads["providers"]["tiktok"]
        assert set(provider) == {"spend", "orders", "revenue", "impressions", "clicks",
                                 "roas", "cpa", "cost_per_order", "cpc", "cpm", "ctr"}
        provider.update(dict.fromkeys(provider))
        provider.update(coverage, known_subtotal_sar=None, amount_complete=False, amount_available=False)
        ads["spend_quality"].update(status="incomplete", amount_complete=False, amount_available=False,
                                    provisional=False, known_subtotal_sar=known, tiktok=coverage)
        executive = ads["executive_breakdown"]
        executive["providers"]["tiktok"].update(
            spend_sar=None, data_state="incomplete", coverage_complete=False, amount_complete=False,
            platform_reported_orders=None, platform_cost_per_order_sar=None, actual_roas=None)
        executive["total"].update(spend_sar=None, platform_reported_orders=None,
                                  platform_cost_per_order_sar=None, actual_roas=None)
        executive["coverage"].update(platform_cpa_denominator_complete=False, spend_amount_complete=False)
        for field in ("total_ads_cost", "daily_ads_total", "daily_costs_total", "overall_roas",
                      "avg_cost_per_order", "tiktok_spend", "tiktok_purchases", "tiktok_revenue",
                      "tiktok_roas", "net_profit"):
            totals[field] = None
        totals.update(ads_spend_data_complete=False, ads_spend_amount_available=False,
                      ads_spend_provisional=False)
        if response["net_sales_config"].get("deduct_ads", True):
            totals["net_sales"] = None
    _insert_after(ads, "providers", {"tiktok_daily_known_subtotals_sar": known_days})
    totals["total_payment_fees_complete"] = (
        totals["payment_fees_complete"] and totals["total_payment_fees"] is not None
        and totals["ad_bank_commission_fees"] is not None)
    return response
