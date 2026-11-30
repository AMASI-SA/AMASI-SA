#!/usr/bin/env python3
"""PRIVATE independent weekly comparison over one verified typed snapshot.

The coordinator owns the already running, empty, Unix-socket-only scratch
MongoDB instance. This program never starts a server, accepts a source URI,
connects to production, or changes the candidate. All independent arithmetic
runs from captured source inputs before candidate values are inspected.

This entry point implements only the reviewed typed snapshot protocol. Other
read-only evidence may support a separately reviewed comparison, but manual
pages cannot be relabelled atomic or production-equivalent by this program.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import importlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import sys
from types import SimpleNamespace
from urllib.parse import quote


ZERO = Decimal(0)
CENT = Decimal(".01")
PERIOD = ("2026-11-23", "2026-11-29")
SNAPSHOT_KIND = "mongodb_readonly_snapshot"
ROOT = Path(__file__).resolve().parent
HELPER_HASHES = {
    "run_readonly.py": "1c94bb0c67a0489f8f9f2a8eaf7fd27ad89c7bc40f6d133cd32ebb0130e071f6",
    "independent_manual_cohort.py": "bbdb56f3dd7004c90a7dcfd4c0bbba1c4697aa4111eaeb538de879f274f94897",
    "independent_manual_fees.py": "7fd02b7bce33713c8618ea2e3af530f1a8ba4ac5adf0fb27487564a2788bf955",
    "independent_week_oracle.py": "b1889131358a85cca7ed160cd35c05d9bd81f6a032be21d6d9255dfffea0cd14",
    "independent_final_net.py": "b1471e60d07ccb705621e696c98726edc413c018d60486574fef59c670abd231",
    "independent_non_snap_ads.py": "f7e2945a93906ad8d959477d9415b49be44d5839e6381e27550d9269a2afdd22",
    "independent_snapchat.py": "1cec154e04be1a949ee3f3b9503559f206b6a0ef9d8b914dbfede13dcd7c0ac9",
}
COHORT_FIELDS = (
    "selected_order_count", "financial_eligible_orders", "excluded_unpaid_orders", "review_orders",
    "cohort_complete", "sales", "known_sales", "sales_complete", "evidence_complete",
    "reason_counts", "warning_counts", "cohort_basis",
)
FEE_FIELDS = (
    "known", "total", "complete", "evidence_complete", "reasons", "unknown_reasons", "bases",
    "wallet", "external", "priced_orders", "principal_priced_orders", "principal_unpriced_orders",
    "principal_complete",
)
AD_FIELDS = (
    "known", "source_known_spend", "total", "amount_available", "complete", "coverage_complete",
    "provisional", "evidence_complete", "unsupported_reasons", "spend_reasons", "bank_known",
    "bank_complete", "bank_reasons", "bases", "expected_account_days", "covered_account_days",
    "explicit_zero_days", "known_account_count", "incomplete_account_count",
    "account_timezone_mismatch_count", "manual_days",
)


class ReconciliationFailure(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise ReconciliationFailure(code)


def instant(value):
    try:
        point = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(point.tzinfo is not None and point.utcoffset() is not None, "time_binding_invalid")
        return point.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        raise ReconciliationFailure("time_binding_invalid") from None


def money(value):
    if value is None or isinstance(value, bool):
        raise ReconciliationFailure("comparison_amount_invalid")
    try:
        result = Decimal(str(value))
        require(result.is_finite(), "comparison_amount_invalid")
        return result
    except (ValueError, TypeError, InvalidOperation):
        raise ReconciliationFailure("comparison_amount_invalid") from None


def cents(value):
    return money(value).quantize(CENT, rounding=ROUND_HALF_UP)


def reasons(value):
    """Fixed diagnostic codes only; never echo an arbitrary source value."""
    result = {}
    for key, count in (value or {}).items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,100}", key):
            key = "unclassified_calculation_reason"
        if type(count) is not int or count < 0:
            key, count = "invalid_reason_count", 1
        result[key] = result.get(key, 0) + count
    return result


def select(value, fields):
    return {key: deepcopy(value[key]) for key in fields if key in value}


def unsupported(code, known=None):
    return {"state": "unsupported", "amount": None, "known_subtotal": known, "reason_counts": {code: 1}}


def amount_state(value, known, *, evidence, available, codes=None):
    if evidence is not True:
        return {"state": "unsupported", "amount": None, "known_subtotal": known,
                "reason_counts": reasons(codes) or {"calculation_evidence_incomplete": 1}}
    if available is not True:
        return {"state": "business_unknown", "amount": None, "known_subtotal": known,
                "reason_counts": reasons(codes) or {"source_amount_unknown": 1}}
    try:
        return {"state": "known", "amount": cents(value), "known_subtotal": known, "reason_counts": {}}
    except ReconciliationFailure:
        return unsupported("calculation_amount_contract_invalid", known)


def load_tools(expected_replay_sha256):
    require(isinstance(expected_replay_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", expected_replay_sha256),
            "reviewed_replay_hash_required")
    wanted = {**HELPER_HASHES, "manual_ui_replay.py": expected_replay_sha256}
    actual = {}
    for name, digest in wanted.items():
        path = ROOT / name
        require(not path.is_symlink(), "calculator_file_identity_changed")
        actual[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        require(actual[name] == digest, "calculator_file_identity_changed")
    modules = {}
    for alias, name in (("runtime", "manual_ui_replay"), ("cohort", "independent_manual_cohort"),
            ("fees", "independent_manual_fees"), ("costs", "independent_final_net"),
            ("non_snap", "independent_non_snap_ads"), ("snap", "independent_snapchat")):
        module = importlib.import_module(name)
        require(Path(module.__file__).resolve() == ROOT / (name + ".py"), "calculator_import_identity_changed")
        modules[alias] = module
    return SimpleNamespace(**modules, hashes=actual)


def derive_independent(bundle, as_of, tools):
    """No candidate output is an argument or an arithmetic input."""
    as_of = instant(as_of)
    owner, metadata = bundle.owner, bundle.metadata
    start, end = metadata["from_date"], metadata["to_date"]
    read = bundle.independent_read
    source_gaps = Counter()
    cohort = fees = costs = None
    try:
        settings_rows = read("settings", {"user_id": owner})
        require(len(settings_rows) == 1 and settings_rows[0].get("user_id") == owner,
                "settings_document_missing_or_ambiguous")
        settings = settings_rows[0]
        orders = read("unified_orders", {"user_id": owner, "order_date": {"$gte": start, "$lte": end}})
        cohort = tools.cohort.compute_cohort(owner, start, end, settings, orders, read=read,
                                             filters=metadata.get("filters") or {})
        eligible = cohort["eligible_orders"]
        fees = tools.fees.compute_fees(owner, eligible, settings, read, as_of=as_of, period_end=end)
        costs = tools.costs.compute_cost_components(owner, start, end, eligible, settings, read)
    except Exception as error:
        code = error.code if isinstance(error, ReconciliationFailure) else "cohort_or_cost_inputs_unsupported"
        source_gaps[code] += 1
    # Advertising scope is independent of the order cohort, so a missing order
    # input cannot erase separately provable advertising observations.
    non_snap = tools.non_snap.compute_non_snap_ads(owner, start, end, read, as_of=as_of)
    snap = tools.snap.compute_snapchat(owner, start, end, read, as_of=as_of)
    providers = {key: select(value, AD_FIELDS) for key, value in non_snap["providers"].items()}
    providers["snapchat_ads"] = select(snap, AD_FIELDS)
    ad_evidence = non_snap["evidence_complete"] is True and snap["evidence_complete"] is True
    ad_available = non_snap["amount_available"] is True and snap["amount_available"] is True
    bank_complete = non_snap["bank_complete"] is True and snap["bank_complete"] is True
    ad_known = cents(money(non_snap["known"]) + money(snap["known"]))
    bank_known = cents(money(non_snap["bank_known"]) + money(snap["bank_known"]))
    ad_codes = Counter(non_snap["unsupported_reasons"]) + Counter(snap["unsupported_reasons"])
    if ad_evidence:
        ad_codes = Counter(non_snap["spend_reasons"]) + Counter(snap["spend_reasons"])
    bank_codes = Counter(non_snap["bank_reasons"]) + Counter(snap["bank_reasons"])
    amounts = {
        # The dashboard's known_subtotal_sar excludes Snapchat. Keep this
        # exact scope separate from the all-provider diagnostic subtotal.
        "known_non_snap_spend": amount_state(non_snap["known"], non_snap["known"],
            evidence=non_snap["evidence_complete"], available=True, codes=non_snap["unsupported_reasons"]),
        "advertising_spend": amount_state(ad_known if ad_available else None, ad_known,
            evidence=ad_evidence, available=ad_available, codes=ad_codes),
        "known_ad_bank_fees": amount_state(bank_known, bank_known, evidence=ad_evidence,
            available=True, codes=ad_codes),
        "full_ad_bank_fees": amount_state(bank_known if bank_complete else None, bank_known,
            evidence=ad_evidence, available=bank_complete, codes=bank_codes),
    }
    for name, value in providers.items():
        amounts["spend_" + name] = amount_state(value.get("total"), value.get("known"),
            evidence=value.get("evidence_complete"), available=value.get("amount_available"),
            codes=value.get("unsupported_reasons") or value.get("spend_reasons"))
    tiktok = providers["tiktok_ads"]
    if tiktok["expected_account_days"]:
        # An empty verified subset has no proved zero. The candidate's
        # conditional provider subtotal is null until at least one day is
        # independently covered; the separate non-Snap sum remains numeric.
        amounts["known_tiktok_spend"] = amount_state(tiktok["known"], tiktok["known"],
            evidence=tiktok["evidence_complete"], available=tiktok["covered_account_days"] > 0,
            codes=tiktok["unsupported_reasons"] or tiktok["spend_reasons"])
    if cohort is None:
        amounts["sales"] = unsupported("cohort_inputs_unsupported")
    else:
        amounts["sales"] = amount_state(cohort["sales"], cohort["known_sales"],
            evidence=cohort["evidence_complete"], available=cohort["sales_complete"], codes=cohort["reason_counts"])
    if fees is None:
        amounts["order_payment_fees"] = amounts["known_order_payment_fees"] = unsupported("fee_inputs_unsupported")
    else:
        amounts["order_payment_fees"] = amount_state(fees["total"], fees["known"],
            evidence=fees["evidence_complete"], available=fees["complete"], codes=fees["reasons"] or fees["unknown_reasons"])
        amounts["known_order_payment_fees"] = amount_state(fees["known"], fees["known"],
            evidence=fees["evidence_complete"], available=True, codes=fees["reasons"])
    for name in ("product_cost", "shipping_cost", "salary_cost", "recurring_cost", "operating_cost"):
        if costs is None:
            amounts[name] = unsupported("cost_inputs_unsupported")
        else:
            part = costs[name]
            # This bounded cost helper has no distinct certified-business-null
            # contract. Its unsupported branches cannot be relabelled unknown.
            amounts[name] = amount_state(part["amount"], part["known_subtotal"],
                evidence=part["complete"], available=part["complete"], codes=part["reason_counts"])
    fee_state, bank_state = amounts["order_payment_fees"], amounts["known_ad_bank_fees"]
    if fee_state["state"] == "business_unknown":
        amounts["total_payment_fees"] = amount_state(None, None, evidence=True, available=False,
            codes={"order_payment_fee_unknown": 1})
    elif fee_state["state"] == bank_state["state"] == "known":
        total = cents(fee_state["amount"] + bank_state["amount"])
        amounts["total_payment_fees"] = amount_state(total, total, evidence=True, available=True)
    else:
        amounts["total_payment_fees"] = unsupported("payment_fee_component_unsupported")
    withheld = {}
    for name in ("order_payment_fees", "advertising_spend", "sales"):
        if amounts[name]["state"] == "business_unknown":
            withheld[name + "_unknown"] = 1
    if cohort is not None and cohort["evidence_complete"] is True and cohort["cohort_complete"] is False:
        withheld["financial_cohort_review_required"] = 1
    net_inputs = ("sales", "order_payment_fees", "product_cost", "shipping_cost", "advertising_spend",
                  "salary_cost", "recurring_cost", "known_ad_bank_fees")
    if withheld:
        amounts["net_profit"] = amount_state(None, None, evidence=True, available=False, codes=withheld)
    elif all(amounts[name]["state"] == "known" for name in net_inputs):
        profit = cents(amounts["sales"]["amount"] - sum((amounts[name]["amount"] for name in net_inputs[1:]), ZERO))
        amounts["net_profit"] = amount_state(profit, profit, evidence=True, available=True)
    else:
        amounts["net_profit"] = unsupported("net_component_unsupported")
    return {"cohort": select(cohort, COHORT_FIELDS) if cohort is not None else None,
        "fees": select(fees, FEE_FIELDS) if fees is not None else None, "costs": deepcopy(costs),
        "advertising": {"providers": providers, "known_spend_sar": ad_known,
            "known_bank_fees_sar": bank_known, "amount_available": ad_available, "bank_complete": bank_complete,
            "complete": non_snap["complete"] is True and snap["complete"] is True,
            "evidence_complete": ad_evidence, "provisional": bool(non_snap["provisional"] or snap["provisional"])},
        "amounts": amounts, "source_gap_counts": dict(source_gaps), "candidate_used_as_oracle": False}


def compare_amount(expected, actual, *, present=True):
    result = {"expected_state": expected["state"], "expected": expected["amount"],
              "independently_known_subtotal": expected.get("known_subtotal"),
              "reason_counts": expected.get("reason_counts", {})}
    try:
        observed = None if actual is None else money(actual)
    except ReconciliationFailure:
        return {**result, "candidate": None, "status": "mismatch", "difference": None,
                "comparison_reason": "candidate_amount_invalid"}
    result["candidate"] = observed
    if expected["state"] == "unsupported":
        return {**result, "status": "unsupported", "difference": None}
    if not present:
        return {**result, "status": "mismatch", "difference": None, "comparison_reason": "candidate_field_missing"}
    if expected["state"] == "business_unknown":
        return {**result, "status": "matched_business_unknown" if observed is None else "mismatch", "difference": None}
    delta = observed - expected["amount"] if observed is not None else None
    return {**result, "status": "matched_numeric" if delta == 0 else "mismatch", "difference": delta}


def compare_independent(independent, execution):
    candidate = execution.get("candidate") or {}
    totals, authority = candidate.get("totals") or {}, candidate.get("payment_fee_authority") or {}
    aggregates = execution.get("comparison_aggregates") or {}
    mapping = {
        "sales": (totals, "total_sales"), "order_payment_fees": (authority, "known_payment_fees_sar"),
        "known_order_payment_fees": (authority, "known_payment_fees_sar"),
        "total_payment_fees": (totals, "total_payment_fees"), "advertising_spend": (totals, "total_ads_cost"),
        "known_non_snap_spend": (aggregates, "known_non_snap_spend_sar"),
        "known_ad_bank_fees": (aggregates, "known_bank_fee_sar"), "full_ad_bank_fees": (aggregates, "full_bank_fee_sar"),
        "product_cost": (totals, "total_product_cost"), "shipping_cost": (totals, "total_shipping_cost"),
        "salary_cost": (aggregates, "operating_salaries_total"), "recurring_cost": (aggregates, "operating_recurring_total"),
        "operating_cost": (totals, "operating_expenses_total"), "net_profit": (totals, "net_profit"),
    }
    output = {}
    for name, (row, key) in mapping.items():
        # The authority's known subtotal deliberately stays numeric when full
        # merchant fees are unknown; the complete flag tests that distinction.
        if name == "order_payment_fees" and independent["amounts"][name]["state"] == "business_unknown":
            continue
        output[name] = compare_amount(independent["amounts"][name], row.get(key), present=key in row)
    providers = (candidate.get("advertising") or {}).get("providers") or {}
    for party, key in (("meta_ads", "meta"), ("tiktok_ads", "tiktok"), ("google_ads", "google"), ("snapchat_ads", "snapchat")):
        row = providers.get(key) or {}
        output["spend_" + party] = compare_amount(independent["amounts"]["spend_" + party], row.get("spend"), present="spend" in row)
    if "known_tiktok_spend" in independent["amounts"]:
        output["known_tiktok_spend"] = compare_amount(independent["amounts"]["known_tiktok_spend"],
            aggregates.get("known_tiktok_spend_sar"),
            present=aggregates.get("known_tiktok_spend_field_present") is True)
    flags = {}
    cohort, fees, advertising, costs = (independent.get(key) for key in ("cohort", "fees", "advertising", "costs"))
    if cohort is not None and cohort["evidence_complete"] is True:
        for key, source in (("total_orders", "selected_order_count"), ("financial_eligible_orders", "financial_eligible_orders"),
                            ("excluded_unpaid_orders", "excluded_unpaid_orders"), ("review_orders", "review_orders"),
                            ("financial_cohort_complete", "cohort_complete")):
            flags[key] = (cohort[source], totals.get(key))
        flags["sales_currency_conversion_complete"] = (cohort["sales_complete"], totals.get("sales_currency_conversion_complete"))
    if fees is not None and fees["evidence_complete"] is True:
        flags["payment_fees_complete"] = (fees["complete"], totals.get("payment_fees_complete"))
    if advertising["evidence_complete"] is True:
        flags["ads_spend_amount_available"] = (advertising["amount_available"], totals.get("ads_spend_amount_available"))
        flags["ads_spend_data_complete"] = (advertising["complete"], totals.get("ads_spend_data_complete"))
        flags["ads_spend_provisional"] = (advertising["provisional"], totals.get("ads_spend_provisional"))
        flags["bank_coverage_complete"] = (advertising["bank_complete"], aggregates.get("bank_coverage_complete"))
    if advertising["providers"]["tiktok_ads"]["evidence_complete"] is True:
        flags["known_tiktok_spend_field_present"] = (
            bool(advertising["providers"]["tiktok_ads"]["expected_account_days"]),
            aggregates.get("known_tiktok_spend_field_present"))
    if costs is not None and costs["product_cost"]["complete"] is True:
        flags["product_cost_complete"] = (True, totals.get("product_cost_complete"))
    for name, (wanted, observed) in flags.items():
        output[name] = {"expected": wanted, "candidate": observed,
            "status": "matched_flag" if type(wanted) is type(observed) and wanted == observed else "mismatch"}
    bank = independent["amounts"]["known_ad_bank_fees"]
    if bank["state"] == "known":
        for key in ("bank_fee_groups_sar", "bank_fee_details_sar"):
            output[key] = compare_amount(bank, aggregates.get(key), present=key in aggregates)
        count = aggregates.get("bank_fee_group_count")
        output["bank_fee_group_uniqueness"] = {"expected": "zero_or_one", "candidate": count,
            "status": "matched_flag" if type(count) is int and 0 <= count <= 1 else "mismatch"}
    return output


def json_ready(value):
    if isinstance(value, Decimal):
        require(value.is_finite(), "output_amount_invalid")
        return format(value, "f")
    if isinstance(value, datetime):
        return instant(value).isoformat()
    if isinstance(value, dict):
        return {str(key): json_ready(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(child) for child in value]
    if value is None or type(value) in (str, int, bool, float):
        return value
    raise ReconciliationFailure("output_type_unsupported")


async def reconcile(bundle, tools, *, expected_source, expected_file_sha256, expected_worker_sha256,
                    expected_mongo_version):
    require(bundle.capture_kind == SNAPSHOT_KIND and bundle.metadata.get("atomic_snapshot") is True,
            "typed_snapshot_required")
    require((bundle.metadata.get("from_date"), bundle.metadata.get("to_date")) == PERIOD,
            "weekly_period_mismatch")
    require(bundle.metadata.get("source_sha") == expected_source and bundle.input_file_sha256 == expected_file_sha256
            and bundle.capture_receipt_bound is True
            and (bundle.metadata.get("snapshot_evidence") or {}).get("worker_sha256") == expected_worker_sha256,
            "source_or_snapshot_receipt_mismatch")
    before = datetime.now(timezone.utc)
    with tools.runtime.no_network(bundle):
        first = derive_independent(bundle, before, tools)
    execution = await tools.runtime.replay(bundle)
    after = datetime.now(timezone.utc)
    started, ended = instant(execution["execution_started_at"]), instant(execution["execution_completed_at"])
    require(before <= started <= ended <= after, "candidate_execution_interval_invalid")
    with tools.runtime.no_network(bundle):
        at_start = derive_independent(bundle, started, tools)
        at_end = derive_independent(bundle, ended, tools)
    time_stable = first == at_start == at_end
    comparisons = compare_independent(at_start, execution)
    statuses = Counter(item["status"] for item in comparisons.values())
    blockers = Counter()
    if not time_stable:
        blockers["independent_cutoff_decision_changed"] += 1
    if execution.get("candidate_execution_complete") is not True or execution.get("calculator_kind") != "candidate":
        blockers["candidate_execution_not_verified"] += 1
    for key in ("gap_counts", "read_error_types", "blocked_operations"):
        if not isinstance(execution.get(key), dict) or execution[key]:
            blockers["candidate_read_or_write_boundary_failed"] += 1
    if type(execution.get("writes_blocked")) is not int or execution["writes_blocked"] != 0:
        blockers["candidate_read_or_write_boundary_failed"] += 1
    if bundle.gaps:
        blockers["source_scope_or_type_gap"] += 1
    if execution.get("query_limit_review_required") is not False:
        blockers["candidate_query_limit_requires_review"] += 1
    if (execution.get("comparison_aggregates") or {}).get("reason_counts"):
        blockers["candidate_aggregate_evidence_invalid"] += 1
    if (execution.get("source_sha") != expected_source or execution.get("input_file_sha256") != expected_file_sha256
            or execution.get("bundle_content_sha256") != bundle.bundle_content_sha256
            or execution.get("capture_receipt_bound") is not True
            or execution.get("capture_kind") != SNAPSHOT_KIND or execution.get("atomic_snapshot") is not True):
        blockers["candidate_snapshot_binding_mismatch"] += 1
    engine = execution.get("engine_provenance") or {}
    if (execution.get("engine") != "mongodb" or engine.get("engine") != "mongodb"
            or engine.get("transport") != "unix_socket" or engine.get("fresh_database") is not True
            or engine.get("seed_bson_verified") is not True or engine.get("server_version") != expected_mongo_version
            or engine.get("bundle_content_sha256") != bundle.bundle_content_sha256):
        blockers["actual_mongo_evaluator_not_verified"] += 1
    if statuses["mismatch"]: blockers["financial_comparison_mismatch"] += statuses["mismatch"]
    if statuses["unsupported"]: blockers["independent_calculation_unsupported"] += statuses["unsupported"]
    if at_start["source_gap_counts"]: blockers["independent_input_gap"] += 1
    return {"schema_version": 1, "report_kind": "private_typed_week_reconciliation",
        "source_sha": expected_source, "input_file_sha256": expected_file_sha256,
        "bundle_content_sha256": bundle.bundle_content_sha256, "worker_sha256": expected_worker_sha256,
        "calculator_files_sha256": tools.hashes, "capture_kind": bundle.capture_kind,
        "atomic_snapshot": True, "capture_receipt_bound": True,
        "period": {"from_date": PERIOD[0], "to_date": PERIOD[1], "timezone": "Asia/Riyadh"},
        "engine": execution.get("engine"), "engine_provenance": engine,
        "independent_calculated_before_candidate": True, "candidate_used_as_oracle": False,
        "independent_initial_as_of": before.isoformat(), "execution_started_at": started.isoformat(),
        "execution_completed_at": ended.isoformat(), "cutoff_decisions_stable": time_stable,
        "candidate_execution_complete": execution.get("candidate_execution_complete"),
        "independent": at_start, "comparisons": comparisons, "comparison_counts": dict(statuses),
        "blocker_counts": dict(blockers), "source_gap_counts": reasons(bundle.gaps),
        "candidate_read_error_types": reasons(execution.get("read_error_types")),
        "candidate_blocked_operations": reasons(execution.get("blocked_operations")),
        "candidate_writes_blocked": execution.get("writes_blocked"),
        "candidate_query_limit_review_required": execution.get("query_limit_review_required"),
        "independent_acceptance": not bool(blockers),
        "acceptance_scope": "captured_week_financial_values_and_unknown_states",
        "production_equivalence_verified": False,
        "fidelity_limits": ["production_storage_indexes_and_query_plans_not_reproduced",
                            "live_ui_and_post_deployment_runtime_not_verified_by_this_report"]}


def private_digest(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == os.getuid() and info.st_size <= 256 * 1024 * 1024, "input_file_not_private")
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_report(directory, report, checkout):
    directory, checkout = Path(directory), Path(checkout).resolve()
    require(directory.is_absolute() and not directory.is_symlink() and directory.resolve() == directory,
            "output_directory_invalid")
    info = directory.stat()
    require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid()
            and not directory.is_relative_to(checkout) and not directory.is_relative_to(Path("/app")),
            "output_directory_not_private")
    raw = json.dumps(json_ready(report), ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    require(len(raw) <= 16 * 1024 * 1024, "report_size_limit")
    folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        descriptor = os.open("weekly_reconciliation.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=folder)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(folder)
    return hashlib.sha256(raw).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--expected-source", required=True)
    parser.add_argument("--expected-file-sha256", required=True)
    parser.add_argument("--expected-worker-sha256", required=True)
    parser.add_argument("--expected-replay-sha256", required=True)
    parser.add_argument("--mongo-socket", required=True, type=Path)
    parser.add_argument("--mongo-database", required=True)
    parser.add_argument("--expected-mongo-version", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    client = bundle = None
    previous_logging = logging.root.manager.disable
    try:
        sys.dont_write_bytecode = True
        for digest in (args.expected_file_sha256, args.expected_worker_sha256, args.expected_replay_sha256):
            require(re.fullmatch(r"[0-9a-f]{64}", digest), "expected_hash_invalid")
        require(re.fullmatch(r"[0-9a-f]{40}", args.expected_source), "expected_source_invalid")
        require(re.fullmatch(r"private_replay_[0-9a-f]{32}", args.mongo_database), "private_database_name_invalid")
        require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.expected_mongo_version), "mongo_version_invalid")
        tools = load_tools(args.expected_replay_sha256)
        guard = tools.runtime.guard
        guard.clean_source(args.checkout.resolve(strict=True), args.expected_source)
        require(private_digest(args.snapshot) == args.expected_file_sha256, "snapshot_receipt_hash_mismatch")
        socket = args.mongo_socket
        require(socket.is_absolute() and socket.parent.resolve() == socket.parent and not socket.is_symlink()
                and stat.S_ISSOCK(socket.stat().st_mode) and socket.stat().st_uid == os.getuid()
                and stat.S_IMODE(socket.parent.stat().st_mode) == 0o700, "private_socket_invalid")
        from pymongo import MongoClient
        client = MongoClient("mongodb://" + quote(str(socket), safe=""), directConnection=True,
            connect=False, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, socketTimeoutMS=30000)
        logging.disable(logging.CRITICAL)
        with redirect_stdout(guard.SilentOutput()), redirect_stderr(guard.SilentOutput()):
            bundle = tools.runtime.load_private_bundle(args.snapshot, args.expected_source,
                expected_worker_sha256=args.expected_worker_sha256, expected_file_sha256=args.expected_file_sha256,
                evaluation_database=client[args.mongo_database], evaluation_socket_path=socket)
            sys.path.insert(0, str(args.checkout.resolve() / "backend"))
            guard.block_environment_loading()
            report = asyncio.run(reconcile(bundle, tools, expected_source=args.expected_source,
                expected_file_sha256=args.expected_file_sha256, expected_worker_sha256=args.expected_worker_sha256,
                expected_mongo_version=args.expected_mongo_version))
            guard.clean_source(args.checkout.resolve(), args.expected_source)
            require(private_digest(args.snapshot) == args.expected_file_sha256, "snapshot_changed_during_comparison")
            require(load_tools(args.expected_replay_sha256).hashes == tools.hashes, "calculator_changed_during_comparison")
            digest = write_report(args.output_dir, report, args.checkout)
            # The caller owns the daemon and database lifecycle. Close only
            # our facade/client, before announcing any successful comparison.
            bundle.close()
            bundle = None
            client.close()
            client = None
        print(json.dumps(json_ready({key: report[key] for key in (
            "source_sha", "input_file_sha256", "atomic_snapshot", "capture_receipt_bound", "engine",
            "candidate_execution_complete", "cutoff_decisions_stable", "comparison_counts", "blocker_counts",
            "independent_acceptance", "production_equivalence_verified")}
            | {"private_report_sha256": digest}), ensure_ascii=False, allow_nan=False))
        return 0 if report["independent_acceptance"] else 2
    except Exception as error:
        print(json.dumps({"independent_acceptance": False, "production_equivalence_verified": False,
            "failure_code": error.code if isinstance(error, ReconciliationFailure) else "private_reconciliation_failed",
            "error_type": type(error).__name__}))
        return 2
    finally:
        # A failing calculation has already emitted a fixed, non-private
        # error. Cleanup exceptions must not print driver representations.
        for resource in (bundle, client):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass
        logging.disable(previous_logging)


if __name__ == "__main__":
    raise SystemExit(main())
