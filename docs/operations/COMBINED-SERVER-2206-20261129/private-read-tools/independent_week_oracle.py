#!/usr/bin/env python3
"""Independent arithmetic over a PRIVATE read-only financial capture.

No database, network, application imports, candidate calculators, identifiers in
stdout, or writes. Candidate values are consulted only after expected values
have been derived. Unsupported source contracts block acceptance explicitly.
This is a bounded evidence calculator, not an alternate accounting engine.
"""
from __future__ import annotations

import argparse
import calendar
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import unicodedata
from zoneinfo import ZoneInfo

ZERO = Decimal(0)
CENT = Decimal(".01")
RIYADH = ZoneInfo("Asia/Riyadh")
MAX_MONEY = Decimal("999999999999.99")
PROVIDER_ALIASES = {
    "salla": {"applepay", "apple pay", "apple_pay", "googlepay", "google pay", "google_pay",
              "checkout", "stcpay", "stc pay", "stc_pay", "mada", "مدى", "visa", "mastercard",
              "credit_card", "credit card", "debit_card", "debit card", "salla", "سلة",
              "salla_pay", "salla_payments", "salla payments"},
    "tabby": {"tabby", "tabby_installment", "تابي"},
    "tamara": {"tamara", "tamara_installment", "تمارا"},
    "paypal": {"paypal", "باي بال", "بايبال"},
    "emkan": {"emkan_installment", "emkaninstallment", "emkan", "imkan", "إمكان", "امكان"},
}
AD_COLLECTIONS = {
    "tiktok_ads": "mezan_tiktok_performance_daily_v2",
    "meta_ads": "mezan_meta_performance_daily_v2",
    "google_ads": "mezan_google_ads_performance_daily_v2",
    "snapchat_ads": "mezan_snapchat_performance_daily_v2",
}
PLACEHOLDERS = {"", "غير محدد", "لم يتم اختيار طريقة الدفع", "not selected", "unselected",
                "غير معروف", "unknown", "awaiting_payment", "pending_payment"}


class Unproved(ValueError):
    """The code is always a constant chosen here, never a source value."""


def number(value, *, nonnegative=False):
    if isinstance(value, dict):
        if "amount" in value:
            value = value["amount"]
        elif "value" in value:
            value = value["value"]
        else:
            raise Unproved("money_shape_unsupported")
    if value is None or isinstance(value, bool):
        raise Unproved("money_missing_or_invalid")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise Unproved("money_missing_or_invalid") from None
    if not result.is_finite() or abs(result) > MAX_MONEY or nonnegative and result < 0:
        raise Unproved("money_missing_or_invalid")
    return result


def cash(value):
    return number(value).quantize(CENT, rounding=ROUND_HALF_UP)


def money_text(value):
    return None if value is None else format(cash(value), ".2f")


def instant(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed
    except (ValueError, TypeError):
        raise Unproved("aware_timestamp_required") from None


def day(value):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError()
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise Unproved("canonical_business_day_required") from None


def days(start, end):
    for ordinal in range(start.toordinal(), end.toordinal() + 1):
        yield date.fromordinal(ordinal)


def normalized(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("ـ", "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"}))
    return " ".join(value.split())


def matches(value, options):
    if not options:
        return True
    value = normalized(value)
    return any(target and (value == target or target in value or value in target)
               for target in map(normalized, options))


def provider(method):
    if isinstance(method, dict):
        possibilities = {provider(method[k]) for k in ("code", "slug") if method.get(k)}
        return possibilities.pop() if len(possibilities) == 1 else None
    return next((name for name, aliases in PROVIDER_ALIASES.items()
                 if str(method or "").strip().lower() in aliases), None)


def rail(method):
    key = normalized(method).replace("_", " ")
    if key in {"mada", "مدى"}:
        return "mada"
    if key in {"visa", "mastercard", "credit card", "debit card"}:
        return "credit_card"
    if key in {"stc pay", "stcpay"}:
        return "stc_pay"
    if key in {"applepay", "apple pay"}:
        return "apple_pay"
    if key in {"googlepay", "google pay"}:
        return "google_pay"
    return None


def native(order):
    value = order.get("_dashboard_fee_source")
    if value is None:
        value = (order.get("raw_by_source") or {}).get("salla_direct")
    return value if isinstance(value, dict) else {}


def currency(order):
    return str(order.get("original_currency") or order.get("currency") or
               native(order).get("currency") or "SAR").upper()


def original_total(order):
    for name in ("original_total_amount", "total_amount", "total"):
        if order.get(name) is not None:
            return number(order[name])
    return number((native(order).get("amounts") or {}).get("total"))


def sales_sar(order):
    if currency(order) == "SAR":
        return cash(original_total(order))
    if order.get("currency_conversion_status") == "verified" and order.get("accounting_currency") == "SAR":
        if order.get("total_amount_sar") is not None:
            return cash(order["total_amount_sar"])
        rate = number(order.get("exchange_rate_to_sar"), nonnegative=True)
        if rate > 0:
            return cash(original_total(order) * rate)
    raise Unproved("foreign_sales_fx_proof_unsupported")


def _merge(left, right):
    """Join projections of one source document; conflicting values are fatal."""
    out = deepcopy(left)
    for key, value in right.items():
        if key not in out:
            out[key] = deepcopy(value)
        elif isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = _merge(out[key], value)
        elif out[key] != value:
            raise Unproved("source_snapshot_projection_conflict")
    return out


class Sources:
    def __init__(self, capture):
        self.reads = capture.get("source_reads") or []
        self.reasons = Counter()
        self._cache = {}
        self.observed = {r.get("collection") for r in self.reads}
        for read in self.reads:
            if read.get("outcome") == "failed":
                self.reasons["source_read_failed"] += 1
            elif read.get("outcome") != "succeeded":
                self.reasons["source_read_outcome_unproved"] += 1
            if read.get("returned_rows") != len(read.get("rows") or []):
                # Non-exported collections are not financial input. Required
                # collections are checked independently by rows().
                continue
            if read.get("cursor_skips") and any(read["cursor_skips"]):
                self.reasons["source_cursor_skip_requires_scope_review"] += 1

    def rows(self, collection, *, required=True):
        if collection in self._cache:
            return self._cache[collection]
        matching = [r for r in self.reads if r.get("collection") == collection
                    and r.get("operation") in {"find", "find_one"}]
        if not matching:
            if required:
                raise Unproved("required_source_read_missing")
            return []
        by_key = {}
        for read in matching:
            if read.get("outcome") == "failed":
                raise Unproved("source_document_read_failed")
            if read.get("outcome") != "succeeded":
                raise Unproved("source_document_read_outcome_unproved")
            rows = read.get("rows")
            if not isinstance(rows, list) or len(rows) != read.get("returned_rows"):
                raise Unproved("required_source_export_incomplete")
            if read.get("operation") == "find":
                requests = read.get("requested_lengths") or []
                if not any(v is None or type(v) is int and v > 0 for v in requests) and read.get("cursor_exhausted") is not True:
                    raise Unproved("source_cursor_completion_unproved")
            if any(read.get("cursor_skips") or []):
                raise Unproved("source_cursor_skip_requires_scope_review")
            # Field names alone do not prove the query operator, cardinality,
            # or uniqueness. A cap is unknown even on an identity-named field.
            capped = read.get("length_cap_hits") or []
            if any(capped) or any(type(v) is int and v > 0 and len(rows) >= v for v in read.get("cursor_limits") or []):
                raise Unproved("source_read_cap_reached")
            seen_in_read = set()
            for row in rows:
                if not isinstance(row, dict):
                    raise Unproved("source_row_shape_unsupported")
                row = deepcopy(row)
                scope = read.get("provider_scope")
                if scope in AD_COLLECTIONS:
                    if row.get("provider") not in (None, scope):
                        raise Unproved("source_recorded_provider_scope_conflict")
                    # The capturer records only an exact allowlisted provider
                    # literal from the query; no provider is guessed from IDs.
                    row["provider"] = scope
                key = self.identity(collection, row)
                if key in seen_in_read:
                    raise Unproved("source_duplicate_identity_within_one_read")
                seen_in_read.add(key)
                by_key[key] = _merge(by_key[key], row) if key in by_key else deepcopy(row)
        result = list(by_key.values())
        self._cache[collection] = result
        return result

    def scoped_reads(self, collection, provider_name, required_fields):
        """Exact, completed selector queries; conditional ID queries excluded."""
        self.rows(collection)
        return [r for r in self.reads if r.get("collection") == collection
                and r.get("operation") == "find" and r.get("provider_scope") == provider_name
                and set(r.get("filter_fields") or []) == set(required_fields)]

    @staticmethod
    def identity(collection, row):
        if collection == "settings":
            return ("owner_settings",)
        if collection == "unified_orders":
            if row.get("order_number") is None:
                raise Unproved("source_order_identity_missing")
            return (str(row["order_number"]),)
        if collection in AD_COLLECTIONS.values():
            account_id, business_date = row.get("ad_account_id") or row.get("account_id"), row.get("date")
            if not account_id or not business_date:
                raise Unproved("ad_source_account_day_identity_missing")
            return (str(account_id), str(business_date))
        if collection == "mezan_ad_account_cost_settings_v2":
            if not row.get("mezan_integration_account_id"):
                raise Unproved("ad_cost_setting_identity_missing")
            return (str(row["mezan_integration_account_id"]),)
        if collection == "mezan_integration_accounts_v2" and row.get("provider") in AD_COLLECTIONS:
            identity = ad_account_id(row, row["provider"])
            if identity:
                return (row["provider"], identity)
        for field in ("_id", "id", "mezan_integration_account_id"):
            if row.get(field) is not None:
                return (field, str(row[field]))
        # Repeated identical projection batches are not new transactions.
        return ("exact_document", json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def ad_account_id(row, provider_name):
    values = [str(row[field]).strip() for field in ("ad_account_id", "external_account_id")
              if row.get(field) not in (None, "")]
    if provider_name == "google_ads":
        values = [value.replace("-", "") for value in values]
    if len(set(values)) > 1:
        raise Unproved("ad_account_external_identity_conflict")
    return values[0] if values else ""


def settings_and_orders(sources, metadata):
    settings_rows = sources.rows("settings")
    if len(settings_rows) != 1:
        raise Unproved("saved_settings_missing_or_ambiguous")
    settings = settings_rows[0]
    start, end = day(metadata["from_date"]), day(metadata["to_date"])
    filters = metadata.get("filters") or {}
    if filters.get("report_statuses") is not None:
        raise Unproved("explicit_status_slug_filter_requires_review")
    pms = [v.strip() for v in str(filters.get("payment_methods") or "").split(",") if v.strip()]
    shippers = [v.strip() for v in str(filters.get("shipping_companies") or "").split(",") if v.strip()]
    owners = set()
    selected = []
    for order in sources.rows("unified_orders"):
        if not order.get("order_date"):
            raise Unproved("source_order_date_missing")
        if not start <= day(order["order_date"]) <= end:
            continue
        if settings.get("hide_inferred_date_orders") and order.get("order_date_inferred") is True:
            continue
        if not matches(order.get("order_status"), settings.get("report_included_statuses") or []):
            continue
        if not matches(order.get("payment_method"), pms) or not matches(order.get("shipping_company"), shippers):
            continue
        owner = order.get("user_id")
        if not owner:
            raise Unproved("order_owner_binding_missing")
        owners.add(owner)
        selected.append(order)
    if len(owners) > 1 or owners and settings.get("user_id") not in owners:
        raise Unproved("order_owner_binding_conflict")
    return settings, selected


def bank_policy(setting, ad_provider, report_day):
    """Inclusive effective day; prior days keep the frozen baseline."""
    if setting is None:
        percent = Decimal("2.30") if ad_provider == "snapchat_ads" else ZERO
        return percent, percent > 0, "documented_default"
    current = {key: setting.get(key) for key in ("bank_commission_pct", "apply_bank_commission")}
    chosen = current
    if "bank_commission_baseline" in setting or "bank_commission_revisions" in setting:
        baseline, revisions = setting.get("bank_commission_baseline"), setting.get("bank_commission_revisions")
        if not isinstance(baseline, dict) or not isinstance(revisions, list) or not revisions:
            raise Unproved("bank_commission_history_invalid")
        last = None
        for revision in revisions:
            if not isinstance(revision, dict):
                raise Unproved("bank_commission_history_invalid")
            effective = day(revision.get("effective_date"))
            if last is not None and effective <= last:
                raise Unproved("bank_commission_history_invalid")
            last = effective
        if {k: revisions[-1].get(k) for k in current} != current:
            raise Unproved("bank_commission_history_current_conflict")
        chosen = baseline
        for revision in revisions:
            if day(revision["effective_date"]) <= report_day:
                chosen = revision
    rate = number(chosen.get("bank_commission_pct"), nonnegative=True)
    enabled = chosen.get("apply_bank_commission")
    if rate > 20 or type(enabled) is not bool:
        raise Unproved("bank_commission_terms_unknown")
    return rate, enabled, "dated_history" if chosen is not current else "saved_setting"


def legacy_terms(settings, method):
    entries = settings.get("payment_methods")
    if not isinstance(entries, list):
        raise Unproved("legacy_payment_settings_missing")
    exact = [row for row in entries if normalized(row.get("name")) == normalized(method)]
    if not exact and rail(method):
        exact = [row for row in entries if rail(row.get("name")) == rail(method)]
    if not exact and provider(method) in {"tabby", "tamara", "emkan", "paypal"}:
        exact = [row for row in entries if provider(row.get("name")) == provider(method)]
    if len(exact) != 1:
        raise Unproved("order_payment_terms_missing_or_ambiguous")
    row = exact[0]
    rate = number(row.get("commission_percent"), nonnegative=True)
    fixed = number(row.get("fixed_fee"), nonnegative=True)
    vat = number(row.get("vat_percent"), nonnegative=True)
    if rate > 100 or vat > 100:
        raise Unproved("order_payment_terms_invalid")
    return rate, fixed, vat


def legacy_fee(principal, terms, *, card):
    rate, fixed, vat = terms
    if card and principal <= 0:
        return ZERO
    raw = principal * rate / 100 + fixed
    if card:
        return cash(raw) + cash(raw * vat / 100)
    # Existing non-card contract rounds aggregate net, then aggregate VAT.
    net = Decimal(str(round(float(raw), 2)))
    tax = Decimal(str(round(float(net * vat / 100), 2)))
    return net + tax


def applicable_policy(policies, party, denomination, method, plan, report_day):
    eligible = []
    for p in policies:
        if p.get("provider") != party or p.get("currency") != denomination or p.get("status") != "active" or p.get("event_type", "capture") != "capture":
            continue
        if not day(p.get("effective_from")) <= report_day:
            continue
        if p.get("effective_to") and report_day > day(p["effective_to"]):
            continue
        if p.get("payment_method") and not method:
            raise Unproved("dated_payment_rail_unknown")
        if p.get("plan_id") and not plan:
            raise Unproved("dated_payment_plan_unknown")
        if p.get("payment_method") and p["payment_method"] != method:
            continue
        if p.get("plan_id") and p["plan_id"] != plan:
            continue
        eligible.append(p)
    if not eligible:
        raise Unproved("dated_payment_policy_missing")
    specificity = max(bool(p.get("payment_method")) + bool(p.get("plan_id")) for p in eligible)
    selected = [p for p in eligible if bool(p.get("payment_method")) + bool(p.get("plan_id")) == specificity]
    if len(selected) != 1:
        raise Unproved("dated_payment_policy_ambiguous")
    return selected[0]


def policy_fee(principal, policy):
    if policy.get("fee_model_version", 1) != 1:
        raise Unproved("component_payment_policy_requires_independent_review")
    rate = number(policy.get("percentage"), nonnegative=True)
    fixed = number(policy.get("fixed_amount"), nonnegative=True)
    if rate > 100:
        raise Unproved("dated_payment_policy_invalid")
    fee = principal * rate / 100 + fixed if principal > 0 else ZERO
    if principal > 0:
        if policy.get("minimum") is not None:
            fee = max(fee, number(policy["minimum"], nonnegative=True))
        if policy.get("maximum") is not None:
            fee = min(fee, number(policy["maximum"], nonnegative=True))
    treatment = policy.get("vat_treatment")
    if treatment in {"exempt", "not_applicable"}:
        return cash(fee)
    vat = number(policy.get("vat_rate"), nonnegative=True)
    if vat > 100:
        raise Unproved("dated_payment_vat_invalid")
    if treatment == "exclusive":
        return cash(fee * (1 + vat / 100))
    if treatment == "inclusive":
        return cash(fee)
    raise Unproved("dated_payment_vat_unknown")


def no_return_signals(order):
    raw = native(order)
    payment = raw.get("payment") or {}
    for container, keys in ((order, ("actual_refund_amount", "actual_partial_refund_amount", "actual_canceled_amount", "refunded_amount")),
                            (raw, ("refunded", "refunds", "cancellations", "cancelled", "refunded_amount")),
                            (payment, ("refunded", "refunds", "cancellations", "cancelled"))):
        for key in keys:
            if container.get(key) not in (None, False, 0, "0", "0.00", [], {}):
                raise Unproved("refund_or_cancellation_basis_requires_independent_review")


def native_sar_amount(value):
    if isinstance(value, dict) and value.get("currency") != "SAR":
        raise Unproved("mixed_tender_currency_conflict")
    amount = number(value, nonnegative=True)
    if amount != cash(amount):
        raise Unproved("mixed_tender_principal_precision_invalid")
    return amount


def tenders(order, as_of):
    raw = native(order)
    rows = raw.get("payment_methods") or []
    if not isinstance(rows, list):
        raise Unproved("mixed_tender_shape_invalid")
    wallet = [r for r in rows if isinstance(r, dict) and r.get("payment_method") == "customer_wallet"]
    if not wallet:
        if len(rows) > 1 and len({str(r.get("transaction_reference")) for r in rows if isinstance(r, dict)}) > 1:
            raise Unproved("multiple_external_tenders_require_independent_review")
        return None, ZERO
    if currency(order) != "SAR" or not 2 <= len(rows) <= 100 or not raw.get("id") or not (raw.get("reference_id") or raw.get("order_number")):
        raise Unproved("mixed_tender_identity_or_currency_invalid")
    if str(raw.get("id")) != str(order.get("order_id") or order.get("salla_order_id")) or str(raw.get("reference_id") or raw.get("order_number")) != str(order.get("order_number")):
        raise Unproved("mixed_tender_order_binding_conflict")
    if any(str(order[field]) != str(raw["id"]) for field in ("order_id", "salla_order_id") if order.get(field) is not None):
        raise Unproved("mixed_tender_order_binding_conflict")
    no_return_signals(order)
    start = instant(raw.get("created_at") or raw.get("date"))
    stop = instant(raw.get("updated_at") or raw.get("date_updated"))
    if not start <= stop <= as_of:
        raise Unproved("mixed_tender_source_time_invalid")
    payment = raw.get("payment") or {}
    if not isinstance(payment, dict) or payment.get("captures") or payment.get("split"):
        raise Unproved("mixed_tender_payment_contract_unsupported")
    primary_methods = [value for value in (raw.get("payment_method"), payment.get("method")) if value is not None]
    primary = provider(order.get("payment_method"))
    if not primary_methods or any(provider(value) != primary for value in primary_methods):
        raise Unproved("mixed_tender_primary_method_unproved")
    if raw.get("currency") != "SAR" or payment.get("currency", "SAR") != "SAR":
        raise Unproved("mixed_tender_currency_conflict")
    actions = raw.get("payment_actions") or {}
    if not isinstance(actions, dict) or not isinstance(actions.get("remaining_action") or {}, dict):
        raise Unproved("mixed_tender_payment_contract_unsupported")
    remaining_action = actions.get("remaining_action") or {}
    containers = (raw, payment, remaining_action)
    paid_values = {native_sar_amount(row["paid_amount"]) for row in containers if row.get("paid_amount") is not None}
    due_values = {native_sar_amount(row["remaining_amount"]) for row in containers if row.get("remaining_amount") is not None}
    if paid_values != {original_total(order)} or due_values != {ZERO}:
        # Native clear/superseded-root variants require separate independent
        # source validation. Do not silently manufacture a fully paid balance.
        raise Unproved("mixed_tender_fully_paid_native_balance_unproved")
    if any(row.get("has_remaining_amount") is not None and row.get("has_remaining_amount") is not False for row in containers):
        raise Unproved("mixed_tender_remaining_flag_conflict")
    states = [payment.get("status"), payment.get("collection_status"), raw.get("payment_status"), raw.get("payment_collection_status")]
    if any(normalized(value) not in {"paid", "captured", "مدفوع", "تم الدفع"} for value in states if value is not None):
        raise Unproved("mixed_tender_payment_state_unproved")
    if raw.get("is_pending_payment") is True:
        raise Unproved("mixed_tender_payment_state_unproved")
    order_state = raw.get("status")
    state_values = list(order_state.values()) if isinstance(order_state, dict) else [order_state]
    state_values.append(order.get("order_status_slug"))
    forbidden_states = {"awaiting_payment", "pending_payment", "waiting_payment", "بانتظار الدفع", "بإنتظار الدفع",
                        "refunded", "restored", "مسترجع", "cancelled", "canceled", "ملغي", "ملغى"}
    if any(normalized(value) in {normalized(v) for v in forbidden_states} for value in state_values if value is not None):
        raise Unproved("mixed_tender_payment_state_unproved")
    refund_action = actions.get("refund_action") or {}
    if not isinstance(refund_action, dict) or refund_action.get("refunded_transactions") or any(
            native_sar_amount(row[key]) > 0 for row in (raw, payment, refund_action)
            for key in ("pending_refund_amount", "refund_amount", "refunded_amount", "cancelled") if row.get(key) is not None):
        raise Unproved("refund_or_cancellation_basis_requires_independent_review")
    amounts = raw.get("amounts") or {}
    if not isinstance(amounts, dict) or amounts.get("currency", "SAR") != "SAR":
        raise Unproved("mixed_tender_currency_conflict")
    if any(native_sar_amount(value) != original_total(order) for value in (
            amounts.get("total"), raw.get("total"), raw.get("total_amount")) if value is not None):
        raise Unproved("mixed_tender_principal_conflict")
    watermark = order.get("g47_salla_snapshot") or {}
    if not isinstance(watermark, dict) or any(watermark.get(flag) for flag in (
            "cancelled", "requires_authoritative_refresh", "component_pending")):
        raise Unproved("mixed_tender_current_page_unproved")
    if watermark.get("source_updated_at") is not None and instant(watermark["source_updated_at"]) != stop:
        raise Unproved("mixed_tender_current_page_unproved")
    if order.get("last_salla_direct_status_source_updated_at") is not None and instant(order["last_salla_direct_status_source_updated_at"]) > stop:
        raise Unproved("mixed_tender_current_page_unproved")
    refs, external, wallet_total = set(), [], ZERO
    expected_provider = provider(order.get("payment_method"))
    for r in rows:
        if not isinstance(r, dict):
            raise Unproved("mixed_tender_shape_invalid")
        reference = r.get("transaction_reference")
        if (isinstance(reference, bool) or not isinstance(reference, (str, int)) or not str(reference).strip()
                or str(reference) != str(reference).strip() or len(str(reference)) > 256
                or any(ord(c) < 32 or ord(c) == 127 for c in str(reference)) or str(reference) in refs):
            raise Unproved("mixed_tender_reference_invalid")
        refs.add(str(reference))
        amount = native_sar_amount(r.get("amount"))
        if amount <= 0:
            raise Unproved("mixed_tender_principal_invalid")
        if r.get("currency", "SAR") != "SAR":
            raise Unproved("mixed_tender_currency_conflict")
        if r.get("payment_method") == "customer_wallet":
            wallet_total += amount
        else:
            if provider(r.get("payment_method")) != expected_provider or expected_provider not in {"salla", "tabby", "tamara", "emkan"}:
                raise Unproved("mixed_tender_provider_conflict")
            external.append((r, amount, start.astimezone(RIYADH).date(), stop.astimezone(RIYADH).date()))
    if not external or wallet_total + sum((r[1] for r in external), ZERO) != original_total(order):
        raise Unproved("mixed_tender_principal_conflict")
    return external, wallet_total


def payment_totals(sources, settings, orders, as_of):
    reasons, bases = Counter(), Counter()
    policies, modes = [], set()
    try:
        for row in sources.rows("mz2_provider_fee_policies_v2"):
            policies.extend(row.get("policies") or [])
            if row.get("fee_source_mode") is not None:
                modes.add(row["fee_source_mode"])
        if len(modes) > 1 or modes - {"legacy_settings", "mz2_policies"}:
            raise Unproved("payment_source_mode_invalid")
        mode = next(iter(modes), "legacy_settings")
    except Unproved as e:
        return {"known": ZERO, "complete": False, "reasons": Counter({str(e): len(orders) or 1}), "bases": bases, "wallet": ZERO, "external": ZERO, "priced_orders": 0}
    operational_numbers = set()
    for state in sources.rows("operational_balance_states_v1", required=False):
        inputs = (state.get("engine") or {}).get("provider_fee_inputs") or {}
        orders_by_id = inputs.get("orders") or {}
        accepted_events = ((state.get("provider_statement_reconciliation") or {}).get("events") or {})
        statement_events = inputs.get("statement_payment_events") or {}
        if not isinstance(accepted_events, dict) or not isinstance(statement_events, dict):
            raise Unproved("accepted_statement_source_shape_unproved")
        # New production principal proofs have their own frozen fee-event
        # authority. Their absence from the legacy acceptance map must never
        # permit an unrelated tariff estimate to look independently proved.
        for event in [*accepted_events.values(), *statement_events.values()]:
            if isinstance(event, dict):
                saved = orders_by_id.get(str(event.get("order_id"))) or {}
                if saved.get("order_number") is not None:
                    operational_numbers.add(str(saved["order_number"]))
    total = wallet_total = external_total = ZERO
    priced = 0
    legacy_groups = defaultdict(list)
    references = defaultdict(set)
    for order in orders:
        for row in native(order).get("payment_methods") or []:
            if isinstance(row, dict) and row.get("transaction_reference") is not None:
                references[str(row["transaction_reference"])].add(str(order.get("order_number")))
    for order in orders:
        try:
            amount = sales_sar(order)
            method = (order.get("actual_payment_method") if order.get("payment_fee_status") == "actual" else None) or order.get("payment_method")
            # Imported actual amounts are SAR net + VAT, including accepted zero
            # and signed rebates. No policy or wallet allocation may price twice.
            if order.get("payment_fee_status") == "actual":
                net = number(order.get("actual_payment_fee"))
                tax = number(order.get("actual_payment_vat"))
                total += net + tax
                priced += 1
                bases["imported_actual_statement"] += 1
                continue
            if str(order.get("order_number")) in operational_numbers:
                raise Unproved("accepted_operational_statement_requires_independent_coverage_review")
            if normalized(method) in {normalized(v) for v in PLACEHOLDERS}:
                raise Unproved("payment_method_unselected_or_unknown")
            legs, wallet = tenders(order, as_of)
            if legs and any(len(references[str(r["transaction_reference"])]) != 1
                            for r in native(order).get("payment_methods") or []):
                raise Unproved("mixed_tender_cross_order_reference_conflict")
            party = provider(method)
            governed = party and (mode == "mz2_policies" and party != "paypal" or any(p.get("provider") == party and p.get("status") == "active" and p.get("event_type", "capture") == "capture" for p in policies))
            if governed:
                no_return_signals(order)
                if currency(order) != "SAR":
                    raise Unproved("foreign_dated_payment_policy_requires_review")
                raw = native(order)
                payment = raw.get("payment") or {}
                if payment.get("captures") or payment.get("split"):
                    raise Unproved("dated_capture_or_split_contract_requires_review")
                if legs is None:
                    start = instant(raw.get("created_at") or raw.get("date")).astimezone(RIYADH).date()
                    stop = instant(raw.get("updated_at") or raw.get("date_updated")).astimezone(RIYADH).date()
                    legs = [({"payment_method": method, "plan_id": payment.get("plan_id")}, amount, start, stop)]
                fee = ZERO
                for leg, principal, first, last in legs:
                    if last < first or last > as_of.astimezone(RIYADH).date() or (last-first).days > 366:
                        raise Unproved("payment_date_interval_invalid")
                    chosen = [applicable_policy(policies, party, "SAR", rail(leg.get("payment_method")), leg.get("plan_id"), d) for d in days(first, last)]
                    if any(p != chosen[0] for p in chosen[1:]):
                        raise Unproved("payment_policy_changed_capture_date_unproved")
                    fee += policy_fee(principal, chosen[0])
                total += fee
                bases["dated_provider_policy"] += 1
            elif legs:
                total += sum((legacy_fee(principal, legacy_terms(settings, leg.get("payment_method")), card=provider(leg.get("payment_method")) == "salla") for leg, principal, _, _ in legs), ZERO)
                bases["legacy_mixed_wallet_external_only"] += 1
            else:
                terms = legacy_terms(settings, method)
                if provider(method) == "salla":
                    total += legacy_fee(amount, terms, card=True)
                    bases["legacy_card_per_order"] += 1
                else:
                    legacy_groups[(normalized(method), terms)].append(amount)
                    bases["legacy_provider_aggregate"] += 1
            wallet_total += wallet
            external_total += amount - wallet
            priced += 1
        except Unproved as e:
            reasons[str(e)] += 1
    for (_, (rate, fixed, vat)), values in legacy_groups.items():
        total += legacy_fee(sum(values, ZERO), (rate, fixed * len(values), vat), card=False)
    return {"known": cash(total), "complete": not reasons, "reasons": reasons, "bases": bases,
            "wallet": cash(wallet_total), "external": cash(external_total), "priced_orders": priced}


def source_spend(row, account, setting, provider_name, as_of):
    """Verify source proof independently; Google keeps its saved SAR valuation."""
    proof = row.get("source_close_proof")
    if not isinstance(proof, dict):
        raise Unproved("ad_source_proof_missing")
    if type(proof.get("version")) is not int or proof.get("version") != 1 or any(
            proof.get(key) is not True for key in ("complete", "complete_response", "explicit_spend_present")):
        raise Unproved("ad_source_proof_flags_invalid")
    amount = number(proof.get("spend_native"), nonnegative=True)
    saved = row.get("spend_native")
    if provider_name == "google_ads":
        # Google sums provider micros, then stores native to six decimals.
        # Ambiguous writer float accumulation/tie cases are unsupported here;
        # TikTok's exact float-storage contract must not be reused for Google.
        if amount != amount.quantize(Decimal(".000001")) or number(saved, nonnegative=True) != amount:
            raise Unproved("google_native_quantization_requires_independent_review")
    elif isinstance(saved, float):
        projected = float(amount)
        if not math.isfinite(projected) or projected != saved or amount > 0 and projected == 0:
            raise Unproved("ad_native_storage_projection_conflict")
    elif number(saved, nonnegative=True) != amount:
        raise Unproved("ad_native_amount_conflict")
    observed = instant(row.get("observed_at"))
    if observed > as_of:
        raise Unproved("ad_observation_in_future")
    zone = row.get("account_timezone")
    try:
        ZoneInfo(zone)
    except (KeyError, ValueError, TypeError):
        raise Unproved("ad_timezone_unknown") from None
    if zone != "Asia/Riyadh":
        raise Unproved("ad_account_day_not_riyadh_exact_boundaries_unproved")
    if account.get("timezone") not in (None, zone):
        raise Unproved("ad_account_timezone_conflict")
    count = proof.get("provider_row_count")
    if type(count) is not int or count <= 0:
        raise Unproved("ad_source_row_count_invalid")
    denomination = row.get("currency_native")
    if denomination not in {"SAR", "USD"} or account.get("currency") not in (None, denomination):
        raise Unproved("ad_source_currency_conflict")
    account_id = str(account.get("external_account_id") or account.get("ad_account_id") or "")
    if str(row.get("ad_account_id") or "") != account_id:
        raise Unproved("ad_source_account_conflict")
    report_day = day(row.get("date"))
    expected = dict(version=1, complete=True, account_id=account_id,
        business_date=report_day.isoformat(), timezone=zone, currency=denomination,
        spend_native=format(amount.normalize(), "f"), provider_row_count=count,
        explicit_spend_present=True, complete_response=True, zero_confirmed=amount == 0,
        observed_at=row.get("observed_at"), source_mode=row.get("source_mode"), reason=None)
    if not isinstance(expected["source_mode"], str) or not expected["source_mode"]:
        raise Unproved("ad_source_mode_missing")
    if proof.get("zero_confirmed") is not (amount == 0):
        raise Unproved("ad_source_zero_flag_invalid")
    expected["fingerprint"] = hashlib.sha256(json.dumps(expected, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if proof != expected:
        raise Unproved("ad_source_canonical_proof_conflict")
    if provider_name == "google_ads":
        if row.get("source_mode") != "google_ads_reporting_v1":
            raise Unproved("google_native_source_mode_unproved")
        saved_sar = number(row.get("spend_sar"), nonnegative=True)
        saved_fx = number(row.get("fx_rate_to_sar"), nonnegative=True)
        if not 0 < saved_fx <= 20 or denomination == "SAR" and saved_fx != 1:
            raise Unproved("google_saved_fx_unproved")
        if saved_sar != cash(saved_sar):
            raise Unproved("google_saved_sar_precision_invalid")
        projected_sar = Decimal(str(round(float(amount) * float(saved_fx), 2)))
        if saved_sar != projected_sar:
            raise Unproved("google_saved_sar_consistency_requires_independent_review")
        return saved_sar
    effective_currency = (setting or {}).get("native_currency", denomination)
    if effective_currency != denomination:
        raise Unproved("ad_cost_setting_currency_conflict")
    rate = number((setting or {}).get("exchange_rate_to_sar", 1 if denomination == "SAR" else "3.7544"), nonnegative=True)
    if not 0 < rate <= 20 or denomination == "SAR" and rate != 1:
        raise Unproved("ad_fx_setting_invalid")
    return number(saved, nonnegative=True) * rate


def advertising_totals(sources, start, end, as_of):
    spend_reasons, bank_reasons, bases = Counter(), Counter(), Counter()
    known = bank = ZERO
    expected_days = covered_days = explicit_zero_days = 0
    try:
        accounts = sources.rows("mezan_integration_accounts_v2")
        settings = sources.rows("mezan_ad_account_cost_settings_v2")
    except Unproved as e:
        return {"known": ZERO, "complete": False, "bank_known": ZERO, "bank_complete": False,
                "spend_reasons": Counter({str(e): 1}), "bank_reasons": Counter({str(e): 1}), "bases": bases,
                "expected_account_days": 0, "covered_account_days": 0, "explicit_zero_days": 0}
    settings_index = {r.get("mezan_integration_account_id"): r for r in settings}
    selector_fields = {"user_id", "provider", "connection_status", "connection_provenance"}
    scoped_ids = {}
    for party in AD_COLLECTIONS:
        fields = selector_fields | ({"mezan_selected"} if party in {"snapchat_ads", "meta_ads"} else set())
        selectors = sources.scoped_reads("mezan_integration_accounts_v2", party, fields)
        if not selectors:
            spend_reasons["ad_provider_selection_scope_unproved"] += 1
            bank_reasons["ad_provider_selection_scope_unproved"] += 1
        scoped_ids[party] = {ad_account_id(row, party) for read in selectors for row in read.get("rows") or []}
    if any(a.get("provider") not in AD_COLLECTIONS and (a.get("ad_account_id") or a.get("external_account_id")) for a in accounts):
        spend_reasons["ad_account_provider_scope_unproved"] += 1
        bank_reasons["ad_account_provider_scope_unproved"] += 1
    google_policy_unproved = False
    try:
        integrations = sources.rows("mezan_integrations_v2")
        if not sources.scoped_reads("mezan_integrations_v2", "google_ads", {"user_id", "provider"}):
            raise Unproved("google_integration_scope_read_missing")
        if any(row.get("provider") in (None, "google_ads") for row in integrations):
            # The explicit parent selection is authoritative over account
            # flags. Until independently evaluated, it blocks using the flags
            # to manufacture an empty scope or a subtotal for the wrong set.
            raise Unproved("google_integration_selection_requires_independent_review")
        native_google = sources.rows(AD_COLLECTIONS["google_ads"])
        manual_google = sources.rows("daily_costs")
        if not scoped_ids["google_ads"] and native_google:
            raise Unproved("google_observations_without_account_scope")
        if any(row.get("google_ads") is not None and number(row["google_ads"]) != 0 for row in manual_google):
            raise Unproved("google_manual_spend_requires_independent_review")
    except Unproved as e:
        google_policy_unproved = True
        spend_reasons[str(e)] += 1
        bank_reasons[str(e)] += 1
    selected = []
    for a in accounts:
        party = a.get("provider")
        if party not in AD_COLLECTIONS:
            continue
        identity = ad_account_id(a, party)
        if party == "google_ads" and google_policy_unproved:
            continue
        if identity not in scoped_ids[party]:
            # A full cost-metadata read is conditional on observed fee rows;
            # it cannot prove absence of a reporting-selected account.
            continue
        if party == "tiktok_ads":
            # The audited native selector includes every connected API account
            # and deliberately has no mezan_selected predicate.
            selected.append(a)
        elif party in {"snapchat_ads", "meta_ads"}:
            if a.get("mezan_selected") is False:
                spend_reasons["ad_account_selection_binding_conflict"] += 1
                bank_reasons["ad_account_selection_binding_conflict"] += 1
            else:
                selected.append(a)
        elif a.get("mezan_selected") is True:
            selected.append(a)
        elif "mezan_selected" not in a:
            # Legacy unconfigured Google uses all connected accounts only
            # when none of those account records has a selection flag.
            google_accounts = [r for r in accounts if r.get("provider") == "google_ads" and ad_account_id(r, "google_ads") in scoped_ids["google_ads"]]
            if not any("mezan_selected" in r for r in google_accounts):
                selected.append(a)
        elif type(a.get("mezan_selected")) is not bool:
            spend_reasons["ad_account_selection_unproved"] += 1
            bank_reasons["ad_account_selection_unproved"] += 1
    if scoped_ids["google_ads"] and not any(a.get("provider") == "google_ads" for a in selected) and not google_policy_unproved:
        spend_reasons["google_connected_accounts_without_selected_scope"] += 1
        bank_reasons["google_connected_accounts_without_selected_scope"] += 1
    ids = [a.get("mezan_integration_account_id") for a in selected]
    if len(set(ids)) != len(ids) or None in ids:
        spend_reasons["ad_selected_account_identity_conflict"] += 1
        bank_reasons["ad_selected_account_identity_conflict"] += 1
    by_provider = {}
    for party in AD_COLLECTIONS:
        try:
            rows = sources.rows(AD_COLLECTIONS[party], required=any(a.get("provider") == party for a in selected))
            by_provider[party] = {(str(r.get("ad_account_id") or r.get("account_id") or ""), str(r.get("date") or "")): r for r in rows}
        except Unproved as e:
            by_provider[party] = {}
            spend_reasons[str(e)] += 1
    for account in selected:
        party = account["provider"]
        account_id = str(account.get("external_account_id") or account.get("ad_account_id") or "")
        setting = settings_index.get(account.get("mezan_integration_account_id"))
        if setting is not None and (setting.get("provider") not in (None, party) or
                str(setting.get("external_account_id") or account_id) != account_id):
            spend_reasons["ad_cost_setting_account_binding_conflict"] += 1
            bank_reasons["ad_cost_setting_account_binding_conflict"] += 1
            continue
        account_bank_unrounded = ZERO
        for d in days(start, end):
            expected_days += 1
            row = by_provider[party].get((account_id, d.isoformat()))
            if row is None:
                spend_reasons["ad_selected_account_day_missing"] += 1
                bank_reasons["ad_spend_basis_missing"] += 1
                continue
            try:
                amount = source_spend(row, account, setting, party, as_of)
                known += amount
                covered_days += 1
                explicit_zero_days += int(amount == 0)
            except Unproved as e:
                spend_reasons[str(e)] += 1
                bank_reasons["ad_spend_basis_unproved"] += 1
                continue
            try:
                if setting is None and not sources.scoped_reads("mezan_ad_account_cost_settings_v2", party, {"user_id", "provider"}):
                    raise Unproved("ad_bank_default_source_scope_unproved")
                rate, enabled, basis = bank_policy(setting, party, d)
                account_bank_unrounded += amount * rate / 100 if enabled else ZERO
                bases[basis] += 1
            except Unproved as e:
                bank_reasons[str(e)] += 1
        # Published bank contract rounds each account after summing its day
        # policies. It does not independently round each daily commission.
        bank += Decimal(str(round(float(account_bank_unrounded), 2)))
    return {"known": cash(known), "complete": not spend_reasons, "bank_known": cash(bank),
            "bank_complete": not bank_reasons, "spend_reasons": spend_reasons, "bank_reasons": bank_reasons,
            "bases": bases, "expected_account_days": expected_days, "covered_account_days": covered_days,
            "explicit_zero_days": explicit_zero_days}


def compare(expected, actual, *, complete=True):
    if not complete:
        return {"status": "unsupported_or_unknown", "expected": money_text(expected), "actual": money_text(actual) if actual is not None else None, "difference": None}
    if expected is None:
        return {"status": "match" if actual is None else "mismatch", "expected": None, "actual": money_text(actual) if actual is not None else None, "difference": None}
    if actual is None:
        return {"status": "mismatch", "expected": money_text(expected), "actual": None, "difference": None}
    difference = cash(number(actual) - expected)
    return {"status": "match" if difference == 0 else "mismatch", "expected": money_text(expected), "actual": money_text(actual), "difference": money_text(difference)}


def profit_arithmetic(*, sales, order_fees, ad_spend, known_ad_bank_fees,
                      product_cost, shipping_cost, operating_cost,
                      sales_complete, order_fees_complete, ad_amount_known,
                      product_cost_complete, cohort_complete):
    """Owner-approved arithmetic, usable only with independently priced inputs.

    Unknown ad bank fees do not suppress profit. Unknown order fees, the ad
    spend amount, sales, cohort or product costs do. Known fees occur once.
    """
    known_fees = number(order_fees) + number(known_ad_bank_fees)
    complete = all(value is True for value in (
        sales_complete, order_fees_complete, ad_amount_known,
        product_cost_complete, cohort_complete))
    profit = None
    if complete:
        profit = cash(number(sales) - known_fees - number(ad_spend) - number(product_cost)
                      - number(shipping_cost) - number(operating_cost))
    return {"known_combined_fees": cash(known_fees), "net_profit": profit}


def public_result(value):
    if isinstance(value, Decimal):
        return money_text(value)
    if isinstance(value, dict):
        return {k: public_result(v) for k, v in value.items()}
    if isinstance(value, list):
        return [public_result(v) for v in value]
    return value


def reconcile(capture, expected_source):
    metadata = capture.get("metadata") or {}
    if not re.fullmatch(r"[a-f0-9]{40}", expected_source) or metadata.get("source_sha") != expected_source:
        raise Unproved("source_identity_mismatch")
    if metadata.get("timezone") != "Asia/Riyadh" or metadata.get("snapshot_read_concern") is not True:
        raise Unproved("snapshot_or_timezone_contract_missing")
    audit = capture.get("audit") or {}
    if audit.get("blocked_operations"):
        raise Unproved("capturer_blocked_operation_occurred")
    start, end = day(metadata["from_date"]), day(metadata["to_date"])
    as_of = instant(metadata.get("completed_at"))
    if end < start or (end - start).days > 31:
        raise Unproved("week_interval_invalid")
    sources = Sources(capture)
    settings, orders = settings_and_orders(sources, metadata)
    cohort_reasons = Counter()
    for o in orders:
        candidates = [o.get("payment_method"), o.get("actual_payment_method"), native(o).get("payment_method"), (native(o).get("payment") or {}).get("method")]
        if any(normalized(v) in {normalized(x) for x in PLACEHOLDERS - {""}} for v in candidates if v is not None):
            cohort_reasons["unpaid_placeholder_history_requires_independent_review"] += 1
    fees = payment_totals(sources, settings, orders, as_of)
    ads = advertising_totals(sources, start, end, as_of)
    sales, sales_reasons = ZERO, Counter()
    for order in orders:
        try:
            sales += sales_sar(order)
        except Unproved as e:
            sales_reasons[str(e)] += 1
    # Historical/supplier/product resource and payroll authority must not be
    # replaced with candidate totals. A second independent cost module can
    # extend these bounds once actual source shapes are reviewed privately.
    other_reasons = Counter()
    if orders:
        other_reasons["product_shipping_payroll_recurring_authority_requires_independent_review"] = 1
    candidate = capture.get("candidate") or {}
    totals = candidate.get("totals") or {}
    combined_known = fees["known"] + ads["bank_known"]
    comparisons = {
        "sales": compare(sales, totals.get("total_sales"), complete=not sales_reasons and not cohort_reasons),
        "order_payment_known_fees": compare(fees["known"], (candidate.get("payment_fee_authority") or {}).get("known_payment_fees_sar"), complete=fees["complete"] and not cohort_reasons),
        "ad_bank_known_commission": compare(ads["bank_known"], totals.get("ad_bank_commission_fees"), complete=ads["bank_complete"]),
        "combined_known_fees": compare(combined_known, totals.get("total_payment_fees"), complete=fees["complete"] and ads["bank_complete"] and not cohort_reasons),
        "ad_spend": compare(ads["known"], totals.get("total_ads_cost"), complete=ads["complete"]),
    }
    unknown_payment = not fees["complete"] or bool(cohort_reasons)
    unknown_spend = not ads["complete"]
    expected_profit = None
    # Unknown source evidence and unsupported independent evidence are
    # distinct. Neither licenses calling a candidate null profit correct.
    comparisons["net_profit"] = compare(expected_profit, totals.get("net_profit"), complete=False)
    all_reasons = sources.reasons + cohort_reasons + sales_reasons + fees["reasons"] + ads["spend_reasons"] + ads["bank_reasons"] + other_reasons
    return public_result({
        "source_sha": expected_source, "from_date": start.isoformat(), "to_date": end.isoformat(),
        "timezone": "Asia/Riyadh", "as_of": as_of.isoformat(),
        "period_closed_at_snapshot": as_of >= datetime.combine(end + timedelta(days=1), time.min, RIYADH),
        "daily_values_allocated_to_hours": False, "candidate_used_as_oracle": False,
        "selected_order_count": len(orders), "priced_order_count": fees["priced_orders"],
        "payment_fee_sources": dict(fees["bases"]), "payment_fee_reason_counts": dict(fees["reasons"]),
        "proved_wallet_exemption_sar": fees["wallet"], "proved_external_principal_sar": fees["external"],
        "ad_expected_account_days": ads["expected_account_days"], "ad_covered_account_days": ads["covered_account_days"],
        "ad_explicit_zero_days": ads["explicit_zero_days"], "ad_spend_reason_counts": dict(ads["spend_reasons"]),
        "ad_bank_reason_counts": dict(ads["bank_reasons"]), "ad_bank_policy_bases": dict(ads["bases"]),
        "unknown_order_fee_evidence": unknown_payment, "unknown_ad_spend_evidence": unknown_spend,
        "comparisons": comparisons, "reason_counts": dict(sorted(all_reasons.items())),
        "independent_acceptance": not all_reasons and all(v["status"] == "match" for v in comparisons.values()),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--expected-source", required=True)
    args = parser.parse_args()
    try:
        capture = json.loads(args.capture.read_text())
        result = reconcile(capture, args.expected_source)
        print(json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        return 0 if result["independent_acceptance"] else 2
    except Unproved as error:
        print(json.dumps({"independent_acceptance": False, "reason_counts": {str(error): 1}}))
        return 2
    except Exception:
        # Do not print exceptions, paths, source data, traceback, IDs, or values.
        print(json.dumps({"independent_acceptance": False, "reason_counts": {"input_contract_unhandled": 1}}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
