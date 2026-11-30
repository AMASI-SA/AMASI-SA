#!/usr/bin/env python3
"""PRIVATE observed-record arithmetic only; never a weekly release gate.

Reads explicitly listed private UI copies. Does not connect to a database,
execute the candidate, restore BSON types, or price order fees/net profit.
Physical _id is deliberately unused. Values remain UI representations.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import stat

HASHES = {
    "independent_non_snap_ads": "f7e2945a93906ad8d959477d9415b49be44d5839e6381e27550d9269a2afdd22",
    "independent_manual_cohort": "bbdb56f3dd7004c90a7dcfd4c0bbba1c4697aa4111eaeb538de879f274f94897",
}
FIELDS = {
    "settings": "user_id report_included_statuses hide_inferred_date_orders",
    "mezan_integration_accounts_v2": "user_id provider ad_account_id external_account_id mezan_integration_account_id connection_status connection_provenance mezan_selected currency timezone",
    "mezan_integrations_v2": "user_id provider account_selection_configured selected_account_ids connection_status",
    "mezan_ad_account_cost_settings_v2": "user_id provider ad_account_id external_account_id mezan_integration_account_id native_currency exchange_rate_to_sar bank_commission_pct apply_bank_commission bank_commission_baseline bank_commission_revisions",
    "unified_orders": "user_id order_number order_date order_date_inferred order_status order_status_slug payment_method actual_payment_method shipping_company currency original_total_amount total_amount total amounts original_currency total_amount_sar accounting_currency currency_conversion_status raw_by_source exchange_rate",
}
FACT_FIELDS = "user_id provider ad_account_id date source_mode account_timezone currency_native currency spend_native spend_sar fx_rate_to_sar date_start date_stop observed_at source_close_proof"
for _provider in ("meta", "tiktok", "google_ads"):
    FIELDS[f"mezan_{_provider}_performance_daily_v2"] = FACT_FIELDS


class PartialGap(ValueError):
    pass


def fail(code):
    raise PartialGap(code)


def strict_json(text):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out: fail("duplicate_json_key")
            out[key] = value
        return out
    def bad(_): fail("nonfinite_json_number")
    try:
        value = json.loads(text, object_pairs_hook=pairs, parse_constant=bad)
        def finite(item):
            if isinstance(item, float) and not math.isfinite(item): fail("nonfinite_json_number")
            if isinstance(item, dict):
                for child in item.values(): finite(child)
            elif isinstance(item, list):
                for child in item: finite(child)
        finite(value)
        return value
    except PartialGap:
        raise
    except (TypeError, ValueError): fail("json_invalid")


def point(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None: fail("capture_time_unproved")
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError, AttributeError): fail("capture_time_unproved")


def private_bytes(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
        fail("input_not_private_regular_file")
    if info.st_size > 64 * 1024 * 1024: fail("input_size_bound")
    return path.read_bytes()


def modules(directory):
    result = {}
    for name, expected in HASHES.items():
        path = Path(directory) / (name + ".py")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            fail("reviewed_helper_digest_mismatch")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result[name] = module
    return result


def collect(config, supplied=None):
    """No complete-query callback is manufactured from these observations."""
    owner, as_of = config.get("owner_id"), point(config.get("as_of"))
    if not isinstance(owner, str) or not owner or owner != owner.strip(): fail("owner_unproved")
    captures = supplied if supplied is not None else []
    if supplied is None:
        for item in config.get("captures", []):
            data = private_bytes(item["path"])
            if hashlib.sha256(data).hexdigest() != item.get("sha256"): fail("capture_digest_mismatch")
            captures.append(strict_json(data))
    rows, groups, seen, times = defaultdict(list), defaultdict(list), set(), []
    for capture in captures:
        name = capture.get("collection")
        if name not in FIELDS: fail("capture_collection_out_of_scope")
        when = point(capture.get("captured_at"))
        if when > as_of: fail("capture_after_cutoff")
        times.append(when)
        docs = capture.get("documents")
        if not isinstance(docs, list): fail("capture_documents_missing")
        groups[name].append(capture)
        table = {r.get("ui_doc_id"): r for r in capture.get("page_rows", []) if isinstance(r, dict)}
        for doc in docs:
            key = doc.get("ui_doc_id")
            if not isinstance(key, str) or not key or (name, key) in seen: fail("capture_identity_duplicate_or_missing")
            seen.add((name, key))
            value = strict_json(doc.get("raw_json"))
            if not isinstance(value, dict) or value.get("user_id") != owner: fail("document_owner_or_shape_invalid")
            old_id = value.get("_id")
            represented_id = old_id if isinstance(old_id, str) else (
                old_id.get("$oid") if isinstance(old_id, dict) and set(old_id) == {"$oid"} else None)
            if represented_id is not None and represented_id != key: fail("document_header_disagrees")
            if name == "unified_orders" and key in table:
                for field in ("order_date", "order_number"):
                    if field in table[key] and table[key][field] != value.get(field): fail("order_table_disagrees")
            needed = set(FIELDS[name].split())
            omitted = doc.get("omitted_secret_paths") or []
            if not isinstance(omitted, list) or any(not isinstance(p, str) for p in omitted): fail("omission_metadata_invalid")
            if any(p.split(".")[0] in needed for p in omitted): fail("used_financial_field_omitted")
            reduced = {k: deepcopy(v) for k, v in value.items() if k in needed}
            if name == "unified_orders" and isinstance(reduced.get("raw_by_source"), dict):
                native = reduced["raw_by_source"].get("salla_direct")
                if isinstance(native, dict):
                    native = {k: deepcopy(v) for k, v in native.items() if k in {
                        "amounts", "total_amount", "total", "currency", "exchange_rate", "payment_method", "payment"}}
                    if isinstance(native.get("payment"), dict):
                        native["payment"] = {k: v for k, v in native["payment"].items() if k == "method"}
                reduced["raw_by_source"] = {"salla_direct": native}
            rows[name].append((reduced, when))
    complete_metadata = {}
    for name, group in groups.items():
        item = group[0]
        complete_metadata[name] = bool(len(group) == 1 and item.get("capture_kind") == "manual_ui"
            and item.get("ui_page_complete") is True and type(item.get("expected_count")) is int
            and 0 <= item["expected_count"] <= 50 and item["expected_count"] == len(item["documents"])
            and item.get("scope") == {"user_id": owner})
    return rows, complete_metadata, times


def compute(config, loaded, helpers):
    rows, complete, times = loaded
    a, c = helpers["independent_non_snap_ads"], helpers["independent_manual_cohort"]
    owner, start, end, as_of = config["owner_id"], a.day(config["from_date"]), a.day(config["to_date"]), point(config["as_of"])
    if end < start or (end-start).days > 31 or end > as_of.astimezone(a.RIYADH).date(): fail("period_unsupported")
    result = {"source_sha": config["source_sha"], "period": [start.isoformat(), end.isoformat()],
        "partial": True, "atomic_snapshot": False, "bson_type_fidelity_verified": False,
        "candidate_executed": False, "independent_acceptance": False, "whole_week_complete": False,
        "capture_started_at": min(times).isoformat() if times else None,
        "capture_finished_at": max(times).isoformat() if times else None,
        "amount_basis": "copied_UI_values_and_verified_native_proofs_for_observed_rows_only",
        "cohort": None, "ads": {}, "snapchat": "unpriced_missing_typed_run_authority",
        "order_payment_fees": None, "net_profit": None,
        "unresolved": ["operational_fee_authority_unavailable", "whole_week_capture_not_proved", "candidate_comparison_not_run"]}
    settings = [v for v, _ in rows.get("settings", [])]
    orders = [v for v, _ in rows.get("unified_orders", [])]
    if complete.get("settings") and len(settings) == 1 and orders:
        cohort = c.compute_cohort(owner, start.isoformat(), end.isoformat(), settings[0], orders)
        result["cohort"] = {"copied_orders": len(orders), "selected_observed_orders": cohort["selected_order_count"],
            "known_sales_on_observed_orders_sar": cohort["known_sales"],
            "observed_sales_supported": cohort["sales_complete"], "review_orders": cohort["review_orders"],
            "reasons": cohort["reason_counts"], "warnings": cohort["warning_counts"]}
    else:
        result["cohort"] = {"copied_orders": len(orders), "known_sales_on_observed_orders_sar": None,
            "reasons": {"observed_orders_or_complete_settings_unavailable": 1}}
    accounts = [v for v, _ in rows.get(a.ACCOUNTS, [])]
    costs = [v for v, _ in rows.get(a.SETTINGS, [])]
    for party, collection in a.FACTS.items():
        reasons, known, bank, valid, zero, bank_priced = Counter(), Decimal(0), Decimal(0), 0, 0, 0
        part = {"native_spend_on_observed_rows_sar": None, "bank_fee_on_observed_rows_sar": None,
            "certified_account_days": 0, "explicit_zero_days": 0, "selected_account_count": None,
            "observed_policy_days_priced": 0, "reasons": reasons}
        result["ads"][party] = part
        try:
            if not complete.get(a.ACCOUNTS) or not complete.get(a.SETTINGS): fail("complete_account_or_policy_metadata_unavailable")
            if len(accounts) > 500 or len(costs) > 500: fail("account_or_policy_metadata_bound")
            if party == "google_ads":
                if not complete.get(a.INTEGRATIONS): fail("complete_google_selection_metadata_unavailable")
                parents = [v for v, _ in rows.get(a.INTEGRATIONS, []) if v.get("provider") == party]
                selected, _, _, selection_ok, why = a.google_selection(accounts, parents)
                if not selection_ok: fail(why or "google_selection_unproved")
            else:
                selected = a.selected_simple(accounts, party)
            part["selected_account_count"] = len(selected)
            lookup = {a.account_id(v, party): v for v in selected}
            indexed = defaultdict(list)
            for row, captured_at in rows.get(collection, []):
                try:
                    if row.get("provider") != party: fail("fact_provider_conflict")
                    key, report_day = a.identity(row.get("ad_account_id"), party), a.day(row.get("date"))
                    if start <= report_day <= end and key in lookup:
                        indexed[(key, report_day)].append((row, captured_at))
                except (PartialGap, a.Unproved, TypeError, ValueError): reasons["observed_fact_identity_or_day_unproved"] += 1
            for key, account in lookup.items():
                try:
                    setting = a.setting_for(account, party, accounts, costs)
                    rate = a.fx_rate(account, setting, party) if party != "google_ads" else None
                    amounts = []
                    for (row_key, report_day), records in indexed.items():
                        if row_key != key: continue
                        if len(records) != 1:
                            reasons["duplicate_observed_account_day"] += 1
                            continue
                        row, captured_at = records[0]
                        try:
                            if a.instant(row.get("observed_at")) > captured_at: fail("observation_after_capture")
                            evidence = a.source_evidence(row, account, party, report_day, as_of)
                            if not evidence.get("available") or not evidence.get("certified"):
                                reasons["native_observation_not_certified"] += 1
                                continue
                            amount = evidence["sar"] if party == "google_ads" else evidence["native"] * rate
                            known += amount if party == "google_ads" else a.rounded(amount, 6)
                            amounts.append((report_day, amount))
                            valid += 1
                            zero += int(evidence["native"] == 0)
                            if not evidence["closed"]: reasons["observed_day_not_final"] += 1
                        except (PartialGap, a.Unproved) as error: reasons[str(error)] += 1
                        except (TypeError, ValueError, KeyError, ArithmeticError, OverflowError): reasons["observed_fact_shape_unsupported"] += 1
                    fee, bank_complete, _ = a.commission(setting, amounts)
                    bank += fee
                    bank_priced += sum(amount == 0 or a.policy(setting, d) is not None for d, amount in amounts)
                    if not bank_complete: reasons["observed_positive_spend_policy_unknown"] += 1
                except (PartialGap, a.Unproved) as error: reasons[str(error)] += 1
                except (TypeError, ValueError, KeyError, ArithmeticError, OverflowError): reasons["observed_account_shape_unsupported"] += 1
            part.update(native_spend_on_observed_rows_sar=a.rounded(known) if valid else None,
                bank_fee_on_observed_rows_sar=a.rounded(bank) if bank_priced else None,
                certified_account_days=valid, explicit_zero_days=zero, observed_policy_days_priced=bank_priced)
            if not valid: reasons["no_certified_selected_observation"] += 1
        except (PartialGap, a.Unproved) as error: reasons[str(error)] += 1
        except (TypeError, ValueError, KeyError, ArithmeticError, OverflowError): reasons["observed_provider_shape_unsupported"] += 1
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--helpers", required=True)
    args = parser.parse_args()
    try:
        config = strict_json(private_bytes(args.config))
        if not re.fullmatch(r"[0-9a-f]{40}", args.source) or config.get("source_sha") != args.source: fail("source_binding_mismatch")
        result = compute(config, collect(config), modules(args.helpers))
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":"),
            default=lambda v: format(v, ".2f") if isinstance(v, Decimal) else str(v), allow_nan=False))
    except Exception as error:
        code = str(error) if isinstance(error, PartialGap) else "partial_input_or_arithmetic_failed"
        print(json.dumps({"partial": True, "independent_acceptance": False, "error": code}))
        raise SystemExit(2)


if __name__ == "__main__":
    main()
