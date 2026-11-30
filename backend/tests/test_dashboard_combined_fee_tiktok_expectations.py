"""Independent missing-evidence states and the exact additional statement read.

These small historical inputs use the fixed 05b159dc seed terms, never a
candidate response. The immutable Mongo replay still supplies the complete
164-request, byte-for-byte and mutation-schedule acceptance test.
"""
from copy import deepcopy
from datetime import date, timedelta
import json

import pytest

from dashboard_combined_fee_tiktok_expectations import (
    INDEX, MIXED, MUTATIONS, STATEMENT_STATES,
    assert_statement_header_read_contract, expected_statement_header_commands,
    extend_combined_fee_tiktok_contract, frozen_case,
)
from dashboard_runtime_gate_plugin import _payment_fee_command, assert_runtime_read_contract
from test_dashboard_runtime_authority_read_contract import evidence_pair


def fixture_key(case, family=MIXED, request=0):
    return ("tests/test_dashboard_b_index_cooperative_correctness.py::"
            f"{family}[{case}]::request-{request}")


def historical_fee_response(*, tiktok=True, start="2026-09-01", end="2026-09-30",
                            google=11.115, order_fee=2.3, payment_complete=True):
    """A small pre-extension response calculated from the immutable seed terms."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    days = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
    observed_days = set(days) & {"2026-09-30", "2026-10-01", "2026-10-08"} if tiktok else set()
    source_rows = len(observed_days)
    native = round(10.015 * source_rows, 6)
    sar = round(native * 3.7544, 2)
    commission = round(sar * 2.3 / 100, 2)
    accounts = []
    if source_rows:
        for provider, account in (("meta_ads", "meta-selected"),
                                  ("tiktok_ads", "tiktok-selected"),
                                  ("tiktok_ads", "tiktok-unselected")):
            accounts.append({
                "provider": provider, "external_account_id": account,
                "source_rows": source_rows, "native_currency": "USD",
                "exchange_rate_to_sar": 3.7544, "bank_commission_pct": 2.3,
                "apply_bank_commission": True, "configured": True,
                "native_spend_complete": True, "spend_native": native,
                "spend_sar": sar, "bank_commission_fee_sar": commission,
            })
    old_bank_fee = round(3 * commission, 2)
    ad_spend = round(3 * sar + google, 2)
    payment_total = round(order_fee + old_bank_fee, 2) if payment_complete else None
    payment_rows = [{"key": "salla", "fee_amount": order_fee, "total_sales": 100.0}]
    if accounts:
        payment_rows.append({
            "key": "ad_bank_commissions", "total_sales": round(3 * sar, 2),
            "fee_amount": old_bank_fee, "commission_percent": 2.3,
            "sub_methods": [{"provider": row["provider"],
                             "external_account_id": row["external_account_id"],
                             "fee_amount": row["bank_commission_fee_sar"]} for row in accounts],
        })
    return {
        "payment_fee_authority": {
            "known_payment_fees_sar": order_fee, "reason_codes": [],
            "complete": payment_complete, "incomplete_buckets": [],
            "electronic_cash_basis_complete": True,
        },
        "financial_cohort": {"complete": True, "financial_eligible_orders": 1},
        "product_cost_v2": {"total": 40.0},
        "payment_breakdown": payment_rows,
        "net_sales_config": {"deduct_ads": True},
        "totals": {
            "total_payment_fees": payment_total, "payment_fees_complete": payment_complete,
            "ad_bank_commission_fees": old_bank_fee,
            "total_ads_cost": ad_spend, "net_profit": 20.0 if payment_complete else None,
            "net_sales": 60.0, "total_sales": 100.0, "other_payment_fees": order_fee,
            "unrelated_known_cost": 7.25,
        },
        "ads_v2": {
            "total": ad_spend, "known_subtotal_sar": ad_spend,
            "breakdown": {"meta": sar, "tiktok": round(2 * sar, 2), "google_transitional": google},
            "history": [{"date": day, "tiktok": round(2 * 10.015 * 3.7544, 2)
                          if day in observed_days else 0} for day in days],
            "providers": {"tiktok": dict.fromkeys((
                "spend", "orders", "revenue", "impressions", "clicks", "roas", "cpa",
                "cost_per_order", "cpc", "cpm", "ctr"), 0)},
            "bank_commissions": {
                "accounts": accounts, "total_fee_sar": old_bank_fee,
                "fee_subject_spend_sar": round(3 * sar, 2),
                "total_effective_spend_sar": round(3 * sar, 2),
                "coverage": {
                    "meta_tiktok": {
                        "source_rows": source_rows * 3, "native_spend_rows": source_rows * 3,
                        "stored_sar_fallback_rows": 0, "unresolved_rows": 0,
                        "configured_accounts": len(accounts), "defaulted_accounts": 0,
                        "complete": True, "legacy_ads_currency_settings_read": False,
                        "accounting_write_reached": False, "qoyod_write_reached": False,
                    },
                    "snapchat": {"complete": True}, "complete": True,
                },
            },
            "spend_quality": {},
            "executive_breakdown": {"providers": {"tiktok": {}}, "total": {}, "coverage": {}},
        },
    }


@pytest.mark.parametrize("case,start,end,fee", [
    ("prior_month", "2026-09-01", "2026-09-30", 2.3),
    ("first_day_inclusive", "2026-10-01", "2026-10-01", 3.68),
    ("last_day_inclusive", "2026-10-08", "2026-10-08", 0),
])
def test_unproved_tiktok_amount_never_hides_known_order_and_meta_fees(case, start, end, fee):
    historical = historical_fee_response(start=start, end=end, order_fee=fee)
    original_order = deepcopy(historical["payment_breakdown"][0])
    result = extend_combined_fee_tiktok_contract(historical, fixture_case=fixture_key(case))
    assert result["payment_fee_authority"]["known_payment_fees_sar"] == fee
    assert result["payment_breakdown"][0] == original_order
    # Each fixed Meta row: 10.015 USD * 3.7544 SAR/USD -> 37.60 SAR;
    # 37.60 * 2.3% -> 0.86 SAR. Neither unproved TikTok fee survives.
    assert result["totals"]["total_payment_fees"] == round(fee + .86, 2)
    assert result["totals"]["total_payment_fees_complete"] is False
    assert result["totals"]["ad_bank_commission_fees"] is None
    assert result["ads_v2"]["bank_commissions"]["known_fee_sar"] == .86
    assert result["payment_breakdown"][1]["fee_amount"] == .86
    assert len(result["payment_breakdown"][1]["sub_methods"]) == 1
    assert result["ads_v2"]["total"] is None
    assert result["totals"]["net_profit"] is None
    assert result["totals"]["other_payment_fees"] == fee
    assert result["totals"]["unrelated_known_cost"] == 7.25


def test_missing_account_days_and_zero_compatibility_subtotal_do_not_prove_zero_spend():
    result = historical_fee_response(start="2026-08-01", end="2026-08-02", google=0, order_fee=0)
    extend_combined_fee_tiktok_contract(result, fixture_case=fixture_key("empty_period"))
    ads = result["ads_v2"]
    assert ads["breakdown"]["tiktok"] == 0
    assert ads["providers"]["tiktok"]["spend"] is None
    assert ads["providers"]["tiktok"]["known_subtotal_sar"] is None
    assert ads["providers"]["tiktok"]["missing_account_ids"] == ["tiktok-selected", "tiktok-unselected"]
    assert ads["providers"]["tiktok"]["expected_account_days"] == 4
    assert ads["providers"]["tiktok"]["covered_account_days"] == 0
    assert ads["providers"]["tiktok"]["missing_account_days"] == 4
    assert ads["providers"]["tiktok"]["coverage_complete"] is False
    assert all(row["tiktok"] is None for row in ads["history"])
    assert ads["tiktok_daily_known_subtotals_sar"] == {"2026-08-01": None, "2026-08-02": None}
    assert ads["executive_breakdown"]["total"]["spend_sar"] is None
    assert ads["executive_breakdown"]["providers"]["tiktok"]["platform_reported_orders"] is None
    assert result["totals"]["total_payment_fees"] == 0
    assert result["totals"]["net_profit"] is None


@pytest.mark.parametrize("google", [10, 40])
def test_known_manual_google_spend_with_unknown_bank_terms_preserves_exact_profit(google):
    historical = historical_fee_response(tiktok=False, google=google)
    before = deepcopy(historical)
    extend_combined_fee_tiktok_contract(historical,
        fixture_case=fixture_key("advertising_google", MUTATIONS))
    assert historical["ads_v2"]["total"] == before["ads_v2"]["total"] == google
    assert historical["totals"]["net_profit"] == before["totals"]["net_profit"] == 20.0
    assert historical["totals"]["total_payment_fees"] == 2.3
    assert historical["totals"]["ad_bank_commission_fees"] is None
    assert historical["ads_v2"]["bank_commissions"]["known_fee_sar"] == 0
    assert historical["ads_v2"]["bank_commissions"]["coverage"]["google_fee_covered"] is False
    assert historical["totals"]["total_sales"] == 100.0


def test_no_ad_accounts_and_no_activity_preserves_proved_zero_and_profit():
    historical = historical_fee_response(tiktok=False, google=0)
    extend_combined_fee_tiktok_contract(historical, fixture_case=fixture_key("other_owner"))
    assert historical["ads_v2"]["total"] == 0
    assert historical["ads_v2"]["bank_commissions"]["total_fee_sar"] == 0
    assert historical["ads_v2"]["bank_commissions"]["coverage"]["complete"] is True
    assert "recognized_commissions" not in historical["ads_v2"]["bank_commissions"]
    assert historical["totals"]["net_profit"] == 20.0
    assert historical["totals"]["total_payment_fees"] == 2.3


def test_unknown_order_fee_stays_pending_while_known_fee_subtotal_survives():
    result = historical_fee_response(start="2026-10-01", end="2026-10-08", payment_complete=False)
    extend_combined_fee_tiktok_contract(result, fixture_case=fixture_key("current_month_mixed"))
    assert result["totals"]["total_payment_fees"] is None
    assert result["totals"]["total_payment_fees_complete"] is False
    assert result["totals"]["net_profit"] is None
    authority = result["payment_fee_authority"]
    assert authority["known_payment_fees_sar"] == 2.3
    assert authority["bnpl_cash_basis_complete"] is True
    assert authority["bnpl_fees_complete"] is False
    assert authority["bank_fees_complete"] is True
    assert authority["review_order_count"] == 2 and authority["review_rows_truncated"] == 0
    assert authority["review_orders"] == [
        {"order_number": "1000010", "payment_method": "tamara",
         "reason_code": "payment_sales_currency_unverified", "evidence_state": "review_required"},
        {"order_number": "1000014", "payment_method": "غير محدد",
         "reason_code": "payment_method_unconfigured", "evidence_state": "review_required"},
    ]


def test_unknown_ads_only_masks_net_sales_when_its_deduction_is_enabled():
    result = historical_fee_response()
    result["net_sales_config"]["deduct_ads"] = False
    extend_combined_fee_tiktok_contract(result, fixture_case=fixture_key("prior_month"))
    assert result["totals"]["net_sales"] == 60.0
    assert result["totals"]["net_profit"] is None


@pytest.mark.parametrize("field,value", [
    ("external_account_id", "foreign"), ("source_rows", 4), ("native_currency", "EUR"),
    ("exchange_rate_to_sar", 4), ("bank_commission_pct", 3), ("configured", False),
    ("spend_native", 10), ("spend_sar", 38), ("bank_commission_fee_sar", .87),
])
def test_unreviewed_historical_money_or_account_terms_cannot_be_normalized(field, value):
    historical = historical_fee_response()
    historical["ads_v2"]["bank_commissions"]["accounts"][0][field] = value
    with pytest.raises(AssertionError):
        extend_combined_fee_tiktok_contract(historical, fixture_case=fixture_key("prior_month"))


def test_insertion_order_and_nonrepeatability_preserve_byte_contract():
    historical = historical_fee_response()
    extend_combined_fee_tiktok_contract(historical, fixture_case=fixture_key("prior_month"))
    keys = list(historical["ads_v2"])
    assert keys[keys.index("providers") + 1] == "tiktok_daily_known_subtotals_sar"
    keys = list(historical["payment_fee_authority"])
    offset = keys.index("reason_codes")
    assert keys[offset:offset + 4] == ["reason_codes", "review_orders", "review_order_count", "review_rows_truncated"]
    with pytest.raises(AssertionError):
        extend_combined_fee_tiktok_contract(historical, fixture_case=fixture_key("prior_month"))


@pytest.mark.parametrize("key", [
    fixture_key("unreviewed"), fixture_key("prior_month", request=4),
    fixture_key("profile", INDEX, request=4), fixture_key("catalog", INDEX, request=8),
    fixture_key("status", "unreviewed"), "other_path.py::case[prior_month]::request-0",
])
def test_extension_rejects_unreviewed_fixture_identity(key):
    with pytest.raises(AssertionError):
        frozen_case(key)


def test_permission_response_is_unchanged_and_cannot_gain_financial_data():
    denied = {"http_error": 403, "detail": "permission"}
    before = json.dumps(denied)
    extend_combined_fee_tiktok_contract(denied, fixture_case=fixture_key("permission_denied"))
    assert json.dumps(denied) == before
    with pytest.raises(AssertionError):
        extend_combined_fee_tiktok_contract(historical_fee_response(), fixture_case=fixture_key("permission_denied"))


def statement_pair(case="current_month_mixed", family=MIXED, request=0, owner="fixture-owner"):
    # Explicit expectations are independent of the expected-command builder.
    audit = {
        "owner_id": owner, "database": "dashboard_b_statement_contract",
        "statement_fee_commands": [{
            "operation": "find", "collection": "operational_balance_states_v1",
            "database": "dashboard_b_statement_contract", "command_database": "dashboard_b_statement_contract",
            "filter": {"_id": owner, "owner_id": owner},
            "projection": {"_id": 1, "owner_id": 1, "revision": 1, "status": 1,
                           "started_at": 1, "engine.as_of": 1},
            "limit": 1, "single_batch": True, "unreviewed_fields": [],
        }],
    }
    baseline = {"collections": {"unified_orders": 1}}
    runtime = {"collections": {"unified_orders": 1, STATEMENT_STATES: 0}}
    historical = {"product_cost_v2": {}, "payment_breakdown": []}
    return audit, baseline, runtime, historical, fixture_key(case, family, request)


@pytest.mark.parametrize("case,family,owner", [
    ("current_month_mixed", MIXED, "fixture-owner"),
    ("overlapping_period", MIXED, "fixture-owner"),
    ("prior_month", MIXED, "fixture-owner"),
    ("first_day_inclusive", MIXED, "fixture-owner"),
    ("last_day_inclusive", MIXED, "fixture-owner"),
    ("no_dates", MIXED, "fixture-owner"),
    ("from_only", MIXED, "fixture-owner"),
    ("to_only", MIXED, "fixture-owner"),
    ("hide_inferred", MIXED, "fixture-owner"),
    ("include_inferred", MIXED, "fixture-owner"),
    ("payment_substring_case", MIXED, "fixture-owner"),
    ("bnpl_and_cod", MIXED, "fixture-owner"),
    ("shipping_substring", MIXED, "fixture-owner"),
    ("combined_filters", MIXED, "fixture-owner"),
    ("no_matching_filter", MIXED, "fixture-owner"),
    ("all_statuses", MIXED, "fixture-owner"),
    ("completed_status", MIXED, "fixture-owner"),
    ("arabic_status_normalization", MIXED, "fixture-owner"),
    ("returns_only", MIXED, "fixture-owner"),
    ("electronic_no_exclusions", MIXED, "fixture-owner"),
    ("rounding_and_known_fx", MIXED, "fixture-owner"),
    ("other_owner", MIXED, "fixture-other"),
    ("status", MUTATIONS, "fixture-owner"),
    ("payment_status", MUTATIONS, "fixture-owner"),
    ("shipping_status", MUTATIONS, "fixture-owner"),
    ("payment_only", MUTATIONS, "fixture-owner"),
    ("shipping_only", MUTATIONS, "fixture-owner"),
    ("product_profile_cost", MUTATIONS, "fixture-owner"),
    ("embedded_order_cost", MUTATIONS, "fixture-owner"),
    ("advertising_google", MUTATIONS, "fixture-owner"),
    ("date_universe", MUTATIONS, "fixture-owner"),
    ("irrelevant_note", MUTATIONS, "fixture-owner"),
    ("catalog", INDEX, "fixture-owner"),
    ("profile", INDEX, "fixture-owner"),
    ("product_binding", INDEX, "fixture-owner"),
    ("option_binding", INDEX, "fixture-owner"),
    ("resource", INDEX, "fixture-owner"),
    ("policy", INDEX, "fixture-owner"),
])
@pytest.mark.parametrize("request_index", range(4))
def test_every_captured_pricing_cohort_allows_exactly_one_empty_owner_header(case, family, owner, request_index):
    # The immutable first pricing read survives the later mutation schedules;
    # do not use the runtime financial cohort or totals to decide this scope.
    args = statement_pair(case, family, request_index, owner)
    before = deepcopy(args)
    assert assert_statement_header_read_contract(*args) == args[0]["statement_fee_commands"]
    assert args == before


@pytest.mark.parametrize("request_index", range(4, 8))
def test_fresh_catalog_requests_retain_the_same_exact_header_contract(request_index):
    args = statement_pair("catalog", INDEX, request_index)
    assert assert_statement_header_read_contract(*args) == args[0]["statement_fee_commands"]


@pytest.mark.parametrize("case", ["empty_period", "permission_denied"])
@pytest.mark.parametrize("request_index", range(4))
def test_empty_and_permission_denied_fixtures_allow_no_operational_state_read(case, request_index):
    audit, baseline, runtime, historical, key = statement_pair(case, request=request_index)
    if case == "permission_denied":
        historical = {"http_error": 403, "detail": "permission"}
    forbidden = deepcopy(audit["statement_fee_commands"])
    audit["statement_fee_commands"] = []
    del runtime["collections"][STATEMENT_STATES]
    assert assert_statement_header_read_contract(audit, baseline, runtime, historical, key) == []
    audit["statement_fee_commands"] = forbidden
    runtime["collections"][STATEMENT_STATES] = 0
    with pytest.raises(AssertionError, match="Unexpected statement fee header"):
        assert_statement_header_read_contract(audit, baseline, runtime, historical, key)


@pytest.mark.parametrize("case,foreign", [
    ("current_month_mixed", "fixture-other"),
    ("other_owner", "fixture-owner"),
    ("other_owner", "foreign"),
])
def test_matching_audit_and_command_cannot_swap_the_frozen_owner(case, foreign):
    args = statement_pair(case, owner=foreign)
    with pytest.raises(AssertionError, match="Statement header owner differs from frozen cohort"):
        assert_statement_header_read_contract(*args)


@pytest.mark.parametrize("defect", [
    "owner", "cohort_owner", "id", "projection", "limit", "single_batch", "extra_field",
    "missing_projection_field", "owner_operator", "provider_filter", "uploader_filter",
    "approval_filter", "revision_filter",
    "collection", "operation", "database", "command_database", "extra_read", "missing_read",
    "missing_instrumentation", "nonempty_state", "missing_empty_collection", "historical_state_read",
])
def test_header_contract_rejects_every_unreviewed_read_dimension(defect):
    args = statement_pair()
    audit, baseline, runtime, _, _ = args
    command = audit["statement_fee_commands"][0]
    if defect == "owner":
        command["filter"]["owner_id"] = "foreign"
    elif defect == "cohort_owner":
        audit["owner_id"] = "foreign"
    elif defect == "id":
        del command["filter"]["_id"]
    elif defect == "projection":
        command["projection"]["provider_statement_reconciliation"] = 1
    elif defect == "missing_projection_field":
        del command["projection"]["owner_id"]
    elif defect == "owner_operator":
        command["filter"]["owner_id"] = {"$in": ["fixture-owner", "fixture-other"]}
    elif defect == "provider_filter":
        command["filter"]["provider"] = "salla"
    elif defect == "uploader_filter":
        command["filter"]["uploaded_by"] = "fixture-owner"
    elif defect == "approval_filter":
        command["filter"]["approved_statement_ids"] = {"$in": ["unreviewed"]}
    elif defect == "revision_filter":
        command["filter"]["revision"] = 1
    elif defect == "limit":
        command["limit"] = 2
    elif defect == "single_batch":
        command["single_batch"] = False
    elif defect == "extra_field":
        command["unreviewed_fields"] = ["sort"]
    elif defect == "collection":
        command["collection"] = "private_state"
    elif defect == "operation":
        command["operation"] = "update"
    elif defect in ("database", "command_database"):
        command[defect] = "foreign_db"
    elif defect == "extra_read":
        audit["statement_fee_commands"].append(deepcopy(command))
    elif defect == "missing_read":
        audit["statement_fee_commands"] = []
    elif defect == "missing_instrumentation":
        del audit["statement_fee_commands"]
    elif defect == "nonempty_state":
        runtime["collections"][STATEMENT_STATES] = 1
    elif defect == "missing_empty_collection":
        del runtime["collections"][STATEMENT_STATES]
    elif defect == "historical_state_read":
        baseline["collections"][STATEMENT_STATES] = 0
    with pytest.raises(AssertionError):
        assert_statement_header_read_contract(*args)


@pytest.mark.asyncio
async def test_actual_statement_loader_reads_only_the_exact_empty_owner_header():
    from provider_fee_statement_actual_sources import load_operational_statement_fee_index

    audit, baseline, runtime, historical, key = statement_pair()
    observed = []

    class EmptyCollection:
        async def find_one(self, query, projection):
            observed.append(_payment_fee_command("find", {
                "find": "operational_balance_states_v1", "filter": deepcopy(query),
                "projection": deepcopy(projection), "limit": 1, "singleBatch": True,
                "$db": "dashboard_b_statement_contract",
            }, database_name="dashboard_b_statement_contract"))
            return None

    class EmptyDB:
        def __getitem__(self, collection):
            assert collection == "operational_balance_states_v1"
            return EmptyCollection()

    assert await load_operational_statement_fee_index(EmptyDB(), "fixture-owner", ["1000010"]) == {}
    assert observed == expected_statement_header_commands(audit, historical, key)
    audit["statement_fee_commands"] = observed
    assert len(assert_statement_header_read_contract(audit, baseline, runtime, historical, key)) == 1


def test_unrequested_statement_read_cannot_escape_existing_full_command_guard():
    runtime, baseline = evidence_pair()
    runtime["commands"]["find"] += 1
    runtime["collections"][STATEMENT_STATES] = 0
    with pytest.raises(AssertionError, match="Unrequested operational statement source read"):
        assert_runtime_read_contract(runtime, baseline)


def test_numerical_candidate_difference_is_never_normalized_from_observed_output():
    runtime, baseline = evidence_pair()
    actual = json.loads(runtime["json"])
    actual["profit"] -= .01
    runtime["json"] = json.dumps(actual)
    with pytest.raises(AssertionError, match="Unapproved JSON response change"):
        assert_runtime_read_contract(runtime, baseline)
