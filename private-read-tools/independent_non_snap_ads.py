"""PRIVATE independent Meta/TikTok/Google observations and bank arithmetic.

Only the caller's complete, typed, owner-scoped ``read`` callback supplies data.
No candidate imports, network, database driver, filesystem or stdout access.
Source proof, scope completeness, reporting availability and day finality are
separate. This module cannot grant release acceptance or snapshot consistency.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import hashlib
import json
import math
import re
from zoneinfo import ZoneInfo

ACCOUNTS = "mezan_integration_accounts_v2"
INTEGRATIONS = "mezan_integrations_v2"
SETTINGS = "mezan_ad_account_cost_settings_v2"
DAILY = "daily_costs"
FACTS = {"meta_ads": "mezan_meta_performance_daily_v2", "tiktok_ads": "mezan_tiktok_performance_daily_v2",
         "google_ads": "mezan_google_ads_performance_daily_v2"}
MODES = {"meta_ads": "meta_marketing_reporting_v2", "tiktok_ads": "tiktok_marketing_reporting_v2",
         "google_ads": "google_ads_reporting_v1"}
PROOF_REASONS = {"meta_ads": "meta_explicit_single_account_day_and_complete_response_required",
    "tiktok_ads": "tiktok_explicit_advertiser_spend_and_exhausted_page_required",
    "google_ads": "google_explicit_cost_rows_and_provider_timezone_complete_stream_required"}
ZERO = Decimal(0)
RIYADH = ZoneInfo("Asia/Riyadh")


class Unproved(ValueError):
    pass


def fail(code):
    raise Unproved(code)


def number(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        fail("ad_amount_type_unproved")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        fail("ad_amount_invalid")
    if not result.is_finite() or result < 0:
        fail("ad_amount_invalid")
    return result


def rounded(value, places=2):
    try:
        result = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
        binary = float(value)
        if not math.isfinite(binary) or Decimal(str(round(binary, places))) != result:
            fail("ad_rounding_boundary_requires_review")
        return result
    except (InvalidOperation, ValueError, OverflowError):
        fail("ad_rounding_boundary_requires_review")


def day(value):
    if isinstance(value, datetime): fail("ad_business_day_invalid")
    if isinstance(value, date): return value
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value: fail("ad_business_day_invalid")
        return parsed
    except (TypeError, ValueError): fail("ad_business_day_invalid")


def instant(value):
    # These reporting writers save ISO strings, not implicit local timestamps.
    if not isinstance(value, str): fail("ad_observation_timestamp_unproved")
    try:
        point = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if point.tzinfo is None or point.utcoffset() is None: fail("ad_observation_timestamp_unproved")
        return point.astimezone(timezone.utc)
    except (TypeError, ValueError): fail("ad_observation_timestamp_unproved")


def identity(value, party):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        fail("ad_account_identity_unproved")
    result = str(value).strip()
    if party == "google_ads":
        result = result.replace("-", "")
        if not re.fullmatch(r"[0-9]{10}", result): fail("google_account_identity_unproved")
    elif not result or result != str(value) or len(result) > 128:
        fail("ad_account_identity_unproved")
    return result


def account_id(row, party):
    values = {identity(row[key], party) for key in ("ad_account_id", "external_account_id") if row.get(key) not in (None, "")}
    if len(values) != 1: fail("ad_account_identity_conflict")
    return next(iter(values))


def reads(read, collection, query, owner):
    try:
        rows = read(collection, query)
    except Exception:
        fail("ad_capture_scope_unavailable")
    if not isinstance(rows, list) or any(not isinstance(row, dict) or row.get("user_id") != owner for row in rows):
        fail("ad_captured_owner_or_shape_invalid")
    if "provider" in query and any(row.get("provider") != query["provider"] for row in rows):
        fail("ad_captured_provider_conflict")
    return rows


def result_empty():
    return {"known": ZERO, "source_known_spend": ZERO, "total": None, "amount_available": False,
        "complete": False, "coverage_complete": False, "provisional": False, "evidence_complete": True,
        "unsupported_reasons": Counter(), "spend_reasons": Counter(), "bank_known": ZERO,
        "bank_complete": False, "bank_reasons": Counter(), "bases": Counter(),
        "expected_account_days": 0, "covered_account_days": 0, "explicit_zero_days": 0,
        "account_timezone_mismatch_count": 0, "manual_days": 0}


def unsupported(result, error):
    result["evidence_complete"] = False
    result["unsupported_reasons"][str(error) if isinstance(error, Unproved) else "ad_source_shape_unsupported"] += 1
    result.update(total=None, amount_available=False, complete=False, coverage_complete=False, bank_complete=False)


def selected_simple(accounts, party):
    selected = [row for row in accounts if row.get("provider") == party
        and row.get("connection_status") == "connected" and row.get("connection_provenance") == "api_connection"
        and (party == "tiktok_ads" or row.get("mezan_selected") is True)]
    if len(selected) > 200: fail("ad_selected_account_bound_exceeded")
    ids = [account_id(row, party) for row in selected]
    if len(ids) != len(set(ids)): fail("ad_selected_account_identity_ambiguous")
    return selected


def setting_for(account, party, all_accounts, settings):
    key = account_id(account, party)
    raw_key = str(account.get("external_account_id") or account.get("ad_account_id"))
    # Cost metadata includes disconnected API records; a fresh selected row
    # must not hide a reconnect collision in either stable lookup path.
    api = [row for row in all_accounts if row.get("connection_provenance") == "api_connection"]
    external_rows = [row for row in api if row.get("provider") == party
        and str(row.get("external_account_id") or row.get("ad_account_id") or "") == raw_key]
    if len(external_rows) != 1: fail("ad_cost_account_binding_ambiguous")
    binding = external_rows[0]
    if account_id(binding, party) != key: fail("ad_cost_account_binding_conflict")
    stable = binding.get("mezan_integration_account_id")
    if stable is not None and (not isinstance(stable, str) or not stable.strip()): fail("ad_cost_identity_unproved")
    identities = [row for row in api if stable and row.get("mezan_integration_account_id") == stable]
    if len(identities) > 1 or (identities and identities[0] is not binding): fail("ad_cost_account_binding_ambiguous")
    choices = [row for row in settings if (stable and row.get("mezan_integration_account_id") == stable)
        or (row.get("provider") == party and row.get("external_account_id") == raw_key)]
    if len(choices) > 1: fail("ad_cost_setting_binding_ambiguous")
    setting = choices[0] if choices else None
    if setting and (setting.get("provider") not in (None, party)
        or setting.get("external_account_id") not in (None, "", raw_key)
        or (stable and setting.get("mezan_integration_account_id") not in (None, "", stable))):
        fail("ad_cost_setting_binding_conflict")
    return setting


def fx_rate(account, setting, party):
    denomination = account.get("currency")
    if denomination not in {"SAR", "USD"}: fail("ad_currency_unproved")
    if setting and setting.get("native_currency", denomination) != denomination:
        fail("ad_cost_currency_conflict")
    default = Decimal(1) if denomination == "SAR" else Decimal("3.7544")
    if party == "tiktok_ads" and setting is not None:
        if setting.get("native_currency") != denomination: fail("ad_cost_currency_conflict")
        rate = number(setting.get("exchange_rate_to_sar"))
        if not ZERO < rate <= 20 or (denomination == "SAR" and abs(rate-1) > Decimal("0.000001")):
            fail("ad_configured_fx_unproved")
    else:
        raw = (setting or {}).get("exchange_rate_to_sar")
        rate = default if raw is None else number(raw)
        if not ZERO < rate <= 20: fail("ad_configured_fx_unproved")
    return Decimal(1) if denomination == "SAR" else rate


def policy(setting, report_day):
    if setting is None: return False, ZERO, "provider_default"
    chosen = setting
    if "bank_commission_baseline" in setting or "bank_commission_revisions" in setting:
        baseline, revisions = setting.get("bank_commission_baseline"), setting.get("bank_commission_revisions")
        if not isinstance(baseline, dict) or not isinstance(revisions, list) or not revisions: return None
        previous, chosen = None, baseline
        for revision in revisions:
            if not isinstance(revision, dict): return None
            try: point = day(revision.get("effective_date"))
            except Unproved: return None
            if previous is not None and point <= previous: return None
            previous = point
            if point <= report_day: chosen = revision
        if any(revisions[-1].get(k) != setting.get(k) for k in ("bank_commission_pct", "apply_bank_commission")): return None
    if chosen.get("apply_bank_commission") is False: return False, ZERO, "disabled_policy"
    if chosen.get("apply_bank_commission") is not True: return None
    try: pct = number(chosen.get("bank_commission_pct"))
    except Unproved: return None
    if pct > 20: return None
    return True, rounded(pct, 4), "dated_policy" if chosen is not setting else "saved_policy"


def commission(setting, amounts):
    buckets, bases = defaultdict(lambda: ZERO), Counter()
    complete = True
    for report_day, amount in amounts:
        selected = policy(setting, report_day)
        if selected is None:
            if amount != 0: complete = False
            continue
        enabled, pct, basis = selected
        bases[basis] += 1
        if enabled: buckets[pct] += amount
    value = rounded(sum((rounded(rounded(amount) * pct / 100) for pct, amount in buckets.items()), ZERO))
    return value, complete, bases


def saved_google_amount(row, native):
    sar, rate = number(row.get("spend_sar")), number(row.get("fx_rate_to_sar"))
    if not ZERO < rate <= 20 or (row.get("currency_native") == "SAR" and rate != 1):
        fail("google_saved_fx_unproved")
    if sar != rounded(sar) or native != native.quantize(Decimal("0.000001")):
        fail("google_saved_precision_unproved")
    # The aggregate proof cannot reconstruct every historical binary summation
    # tie in the producer. Such a boundary remains unsupported, never repriced
    # with today's exchange-rate setting or accepted via an arbitrary epsilon.
    if sar != rounded(native * rate):
        fail("google_saved_sar_quantization_requires_review")
    return sar


def source_evidence(row, account, party, report_day, as_of):
    key = account_id(account, party)
    if (row.get("provider") != party or identity(row.get("ad_account_id"), party) != key
            or row.get("date") != report_day.isoformat() or row.get("source_mode") != MODES[party]):
        fail("ad_native_identity_conflict")
    denomination, zone = row.get("currency_native"), row.get("account_timezone")
    if denomination not in {"SAR", "USD"} or account.get("currency") != denomination:
        fail("ad_native_currency_conflict")
    if zone != "Asia/Riyadh" or account.get("timezone") != zone:
        fail("ad_account_day_not_riyadh_unproved")
    if row.get("currency") not in (None, "", denomination): fail("ad_native_currency_conflict")
    for field in ("date_start", "date_stop"):
        if field in row and row[field] != report_day.isoformat(): fail("ad_native_day_conflict")
    observed_text = row.get("observed_at")
    observed = instant(observed_text)
    midnight = datetime.combine(report_day, time.min, RIYADH).astimezone(timezone.utc)
    if not midnight <= observed <= as_of: fail("ad_observation_outside_cutoff")
    native = number(row.get("spend_native"))
    closed = report_day < as_of.astimezone(RIYADH).date() and observed >= midnight + timedelta(days=1)
    if "source_close_proof" not in row and party == "google_ads":
        if native == 0:
            return {"available": False, "certified": False, "closed": False, "reason": "google_legacy_zero_unproved"}
        return {"available": True, "native": native, "sar": saved_google_amount(row, native),
            "certified": False, "closed": False, "reason": "google_legacy_positive_observation"}
    proof = row.get("source_close_proof")
    if not isinstance(proof, dict): fail("ad_native_proof_missing_or_unsupported")
    if type(proof.get("version")) is not int or proof["version"] != 1: fail("ad_native_proof_version_unproved")
    flags = ("complete", "complete_response", "explicit_spend_present", "zero_confirmed")
    if any(type(proof.get(field)) is not bool for field in flags): fail("ad_native_proof_flag_type_unproved")
    count = proof.get("provider_row_count")
    if type(count) is not int or count < 0: fail("ad_native_proof_count_unproved")
    proof_native = number(proof["spend_native"]) if proof.get("spend_native") is not None else None
    certified = proof["complete"]
    if certified and (not proof["complete_response"] or not proof["explicit_spend_present"] or proof_native is None
        or (party != "google_ads" and count != 1) or (party == "google_ads" and not 1 <= count <= 24)):
        fail("ad_native_proof_completeness_conflict")
    expected = dict(version=1, complete=certified, account_id=key, business_date=report_day.isoformat(),
        timezone=zone, currency=denomination, spend_native=format(proof_native.normalize(), "f") if proof_native is not None else None,
        provider_row_count=count, explicit_spend_present=proof["explicit_spend_present"],
        complete_response=proof["complete_response"], zero_confirmed=certified and proof_native == 0,
        observed_at=observed_text, source_mode=MODES[party], reason=None if certified else PROOF_REASONS[party])
    expected["fingerprint"] = hashlib.sha256(json.dumps(expected, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    if json.dumps(proof, sort_keys=True, ensure_ascii=False, separators=(",", ":")) != json.dumps(expected, sort_keys=True, ensure_ascii=False, separators=(",", ":")):
        fail("ad_native_proof_binding_conflict")
    if not certified:
        return {"available": False, "certified": False, "closed": False, "reason": "ad_native_proof_incomplete"}
    if party == "google_ads":
        if proof_native != proof_native.quantize(Decimal("0.000001")) or native != proof_native:
            fail("google_native_quantization_requires_review")
    elif isinstance(row.get("spend_native"), float):
        projected = float(proof_native)
        if not math.isfinite(projected) or projected != row["spend_native"] or (proof_native > 0 and projected == 0):
            fail("ad_native_float_storage_conflict")
    elif native != proof_native:
        fail("ad_native_amount_conflict")
    return {"available": True, "native": native, "sar": saved_google_amount(row, native) if party == "google_ads" else None,
        "certified": True, "closed": closed, "reason": None if closed else "ad_observation_not_day_final"}


def simple_provider(owner, party, accounts, settings, start, end, read, as_of):
    result = result_empty()
    selected = selected_simple(accounts, party)
    dates = [start + timedelta(days=i) for i in range((end-start).days+1)]
    result["expected_account_days"] = len(selected) * len(dates)
    if not selected:
        result.update(total=ZERO, amount_available=True, complete=True, coverage_complete=True, bank_complete=True)
        result["bases"]["proved_empty_selected_scope"] += 1
        return result
    ids = [account_id(account, party) for account in selected]
    rows = reads(read, FACTS[party], {"user_id": owner, "provider": party,
        "ad_account_id": {"$in": ids}, "date": {"$gte": start.isoformat(), "$lte": end.isoformat()}}, owner)
    if len(rows) > 100000: fail("ad_native_read_bound_exceeded")
    indexed = defaultdict(list)
    for row in rows:
        key, report_day = identity(row.get("ad_account_id"), party), day(row.get("date"))
        if key not in ids or report_day not in dates: fail("ad_native_row_outside_scope")
        indexed[(key, report_day)].append(row)
    available = final = coverage = bank_complete = True
    for account in selected:
        key = account_id(account, party)
        result["account_timezone_mismatch_count"] += int(account.get("timezone") != "Asia/Riyadh")
        try:
            setting = setting_for(account, party, accounts, settings)
            rate = fx_rate(account, setting, party)
            amounts = []
            for report_day in dates:
                matches = indexed[(key, report_day)]
                if len(matches) != 1:
                    available = final = coverage = bank_complete = False
                    result["spend_reasons"]["ad_account_day_missing" if not matches else "ad_account_day_duplicate"] += 1
                    continue
                try:
                    evidence = source_evidence(matches[0], account, party, report_day, as_of)
                    if not evidence["available"]:
                        available = final = coverage = bank_complete = False
                        result["spend_reasons"][evidence["reason"]] += 1
                        continue
                    amount = evidence["native"] * rate
                    # Dashboard presentation retains each row to six decimals;
                    # commission uses unrounded converted source amounts.
                    result["known"] += rounded(amount, 6)
                    result["source_known_spend"] += rounded(amount, 6)
                    amounts.append((report_day, amount))
                    result["covered_account_days"] += 1
                    result["explicit_zero_days"] += int(evidence["native"] == 0)
                    final &= evidence["closed"]
                    if evidence["reason"]: result["spend_reasons"][evidence["reason"]] += 1
                except (Unproved, TypeError, ValueError, KeyError, OverflowError, AttributeError, ArithmeticError) as error:
                    unsupported(result, error)
                    available = final = coverage = bank_complete = False
            fee, fee_complete, bases = commission(setting, amounts)
            result["bank_known"] += fee
            result["bases"].update(bases)
            bank_complete &= fee_complete
            if not fee_complete: result["bank_reasons"]["ad_bank_policy_unknown"] += 1
        except (Unproved, TypeError, ValueError, KeyError, OverflowError, AttributeError, ArithmeticError) as error:
            unsupported(result, error)
            available = final = coverage = bank_complete = False
    result["known"] = rounded(result["known"])
    result["source_known_spend"] = rounded(result["source_known_spend"])
    result["bank_known"] = rounded(result["bank_known"])
    result.update(amount_available=bool(available), complete=bool(available and final), coverage_complete=bool(available and coverage),
        provisional=bool(available and not final), bank_complete=bool(bank_complete), total=result["known"] if available else None)
    if not available: result["bank_reasons"]["ad_spend_scope_incomplete"] += 1
    return result


def google_selection(accounts, parents):
    connected = [row for row in accounts if row.get("provider") == "google_ads"
        and row.get("connection_status") == "connected" and row.get("connection_provenance") == "api_connection"]
    if len(connected) > 50 or len(parents) > 1: fail("google_selection_read_bound_or_parent_ambiguity")
    keys = [account_id(row, "google_ads") for row in connected]
    if len(set(keys)) != len(keys): fail("google_connected_account_identity_ambiguous")
    parent = parents[0] if parents else {}
    explicit = "account_selection_configured" in parent or "selected_account_ids" in parent
    invalid = False
    if explicit:
        raw = parent.get("selected_account_ids")
        expected = set()
        if not isinstance(raw, (list, tuple)) or not 1 <= len(raw) <= 50 or parent.get("account_selection_configured") is not True:
            invalid = True
        else:
            try:
                ids = [identity(value, "google_ads") for value in raw]
                invalid = len(set(ids)) != len(ids)
                expected = set(ids) if not invalid else set()
            except Unproved:
                invalid = True
        selected = [row for row in connected if account_id(row, "google_ads") in expected]
    else:
        flags = any("mezan_selected" in row for row in connected)
        selected = [row for row in connected if row.get("mezan_selected") is True] if flags else list(connected)
        expected = {account_id(row, "google_ads") for row in selected}
        invalid = any(row.get("mezan_selected") is not None and type(row["mezan_selected"]) is not bool for row in connected)
    configured = explicit or any("mezan_selected" in row for row in connected)
    found = {account_id(row, "google_ads") for row in selected}
    missing = expected - found
    complete = not invalid and not missing and (bool(selected) or not configured)
    reason = "google_selection_invalid" if invalid else "google_selected_account_missing" if missing else "google_selection_required" if configured and not selected else None
    return selected, connected, configured, complete, reason


def google_provider(owner, accounts, settings, start, end, read, as_of):
    result = result_empty()
    parents = reads(read, INTEGRATIONS, {"user_id": owner, "provider": "google_ads"}, owner)
    selected, connected, configured, selection_complete, reason = google_selection(accounts, parents)
    if reason: result["spend_reasons"][reason] += 1
    by_account = {account_id(row, "google_ads"): row for row in selected}
    dates = [start + timedelta(days=i) for i in range((end-start).days+1)]
    period = {"$gte": start.isoformat(), "$lte": end.isoformat()}
    native_rows = reads(read, FACTS["google_ads"], {"user_id": owner, "provider": "google_ads", "date": period}, owner)
    manual_rows = reads(read, DAILY, {"user_id": owner, "date": period}, owner)
    if len(native_rows) > 20000 or len(manual_rows) > 20000: fail("google_observation_read_bound_exceeded")
    native_by_day, manual_by_day = defaultdict(list), defaultdict(list)
    for row in native_rows:
        raw_key = str(row.get("ad_account_id") or "").replace("-", "").strip()
        if configured and raw_key not in by_account: continue
        if by_account and raw_key and raw_key not in by_account: continue
        report_day = day(row.get("date"))
        if report_day not in dates: fail("google_native_row_outside_scope")
        native_by_day[report_day].append(row)
    for row in manual_rows:
        report_day = day(row.get("date"))
        if report_day not in dates: fail("google_manual_row_outside_scope")
        if "google_ads" in row: manual_by_day[report_day].append(row)
    expected = bool(configured or connected or native_by_day or any(row.get("connection_status") in {
        "connected", "active", "healthy", "data_available", "needs_reauth", "expired", "error"} for row in parents))
    result["expected_account_days"] = len(selected) * len(dates)
    result["account_timezone_mismatch_count"] = sum(row.get("timezone") != "Asia/Riyadh" for row in selected)
    available = final = coverage = True
    allocated = defaultdict(list)
    cost_external_ids = set()
    manual_used = False
    for report_day in dates:
        rows = native_by_day[report_day]
        if configured and not selected:
            available = final = coverage = False
            continue
        if rows:
            grouped = defaultdict(list)
            for row in rows: grouped[str(row.get("ad_account_id") or "").replace("-", "").strip()].append(row)
            day_available = selection_complete and bool(by_account) and set(grouped) == set(by_account)
            if not day_available: result["spend_reasons"]["google_native_account_day_missing"] += 1
            for key, records in grouped.items():
                if len(records) != 1:
                    day_available = False
                    result["spend_reasons"]["google_native_account_day_duplicate"] += 1
                    continue
                if key not in by_account:
                    day_available = False
                    result["spend_reasons"]["google_native_account_scope_missing"] += 1
                    continue
                try:
                    evidence = source_evidence(records[0], by_account[key], "google_ads", report_day, as_of)
                    if not evidence["available"]:
                        day_available = False
                        result["spend_reasons"][evidence["reason"]] += 1
                        continue
                    result["known"] += evidence["sar"]
                    result["source_known_spend"] += evidence["sar"]
                    allocated[key].append((report_day, evidence["sar"]))
                    result["covered_account_days"] += int(evidence["certified"])
                    result["explicit_zero_days"] += int(evidence["certified"] and evidence["native"] == 0)
                    coverage &= evidence["certified"]
                    final &= evidence["closed"] and evidence["certified"]
                    if evidence["reason"]: result["spend_reasons"][evidence["reason"]] += 1
                except (Unproved, TypeError, ValueError, KeyError, OverflowError, AttributeError, ArithmeticError) as error:
                    unsupported(result, error)
                    day_available = False
            available &= day_available
            if not day_available: final = coverage = False
            else:
                cost_external_ids.update(str(by_account[key].get("external_account_id") or by_account[key].get("ad_account_id"))
                                         for key in grouped)
            # Native presence is authoritative even when invalid or partial.
            continue
        if not selection_complete:
            available = final = coverage = False
            continue
        manual = manual_by_day[report_day]
        if len(manual) > 1:
            available = final = coverage = False
            result["spend_reasons"]["google_manual_day_ambiguous"] += 1
            continue
        try:
            value = number(manual[0]["google_ads"]) if manual and manual[0]["google_ads"] is not None else None
        except Unproved:
            available = final = coverage = False
            result["spend_reasons"]["google_manual_amount_invalid"] += 1
            continue
        if value is not None and value > 0:
            result["known"] += value
            result["source_known_spend"] += value
            result["manual_days"] += 1
            manual_used = True
            final = coverage = False
            result["spend_reasons"]["google_manual_observation_provisional"] += 1
        elif expected:
            available = final = coverage = False
            result["spend_reasons"]["google_spend_missing"] += 1
        else:
            result["bases"]["google_not_required"] += 1
    bank_complete = available and not manual_used
    for key, amounts in allocated.items():
        try:
            setting = setting_for(by_account[key], "google_ads", accounts, settings)
            fee, complete, bases = commission(setting, amounts)
            result["bank_known"] += fee
            result["bases"].update(bases)
            bank_complete &= complete
            if not complete: result["bank_reasons"]["ad_bank_policy_unknown"] += 1
        except (Unproved, TypeError, ValueError, KeyError, OverflowError, AttributeError, ArithmeticError) as error:
            result["evidence_complete"] = False
            result["unsupported_reasons"][str(error) if isinstance(error, Unproved) else "ad_bank_shape_unsupported"] += 1
            bank_complete = False
    if manual_used: result["bank_reasons"]["google_manual_spend_account_allocation_unproved"] += 1
    if not available: result["bank_reasons"]["ad_spend_scope_incomplete"] += 1
    result["known"] = rounded(result["known"])
    result["source_known_spend"] = rounded(result["source_known_spend"])
    result["bank_known"] = rounded(result["bank_known"])
    result.update(amount_available=bool(available), complete=bool(available and final), coverage_complete=bool(available and coverage),
        provisional=bool(available and not final), bank_complete=bool(bank_complete), total=result["known"] if available else None)
    # Private coordination value removed by the public aggregate entry point.
    result["_cost_external_ids"] = cost_external_ids
    return result


def compute_non_snap_ads(owner, start, end, read, *, as_of):
    """Aggregate source observations; only amount_available permits a total.

    ``known``/``source_known_spend`` include unambiguous supported observations
    even when another account/day is missing. Bank fees are rounded by account
    and effective rate bucket; another unknown account never erases them.
    Current or frozen intraday observations may be available but provisional.
    Missing captured scopes/types differ from captured business incompleteness.
    """
    result = result_empty()
    result["providers"] = {party: result_empty() for party in FACTS}
    try:
        if not isinstance(owner, str) or not owner or owner != owner.strip(): fail("ad_owner_unproved")
        start, end = day(start), day(end)
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None: fail("ad_cutoff_unproved")
        as_of = as_of.astimezone(timezone.utc)
        if end < start or (end-start).days >= 90 or end > as_of.astimezone(RIYADH).date(): fail("ad_period_unsupported")
        accounts = reads(read, ACCOUNTS, {"user_id": owner}, owner)
        settings = reads(read, SETTINGS, {"user_id": owner}, owner)
        if any(not row.get("provider") and (row.get("ad_account_id") or row.get("external_account_id")) for row in accounts):
            fail("ad_account_provider_scope_unproved")
        # Reject configuration sets beyond the candidate's actual reader bound.
        # Local malformed account policy is handled separately and does not
        # suppress another account's independently confirmed amount or fee.
        base_providers = {"meta_ads", "tiktok_ads", "snapchat_ads"}
        relevant_accounts = [row for row in accounts if row.get("provider") in base_providers
                             and row.get("connection_provenance") == "api_connection"]
        relevant_settings = [row for row in settings if row.get("provider") in base_providers]
        if len(relevant_accounts) > 500 or len(relevant_settings) > 500: fail("ad_configuration_read_bound_exceeded")
        for party in FACTS:
            try:
                result["providers"][party] = (google_provider(owner, accounts, settings, start, end, read, as_of)
                    if party == "google_ads" else simple_provider(owner, party, accounts, settings, start, end, read, as_of))
            except (Unproved, TypeError, ValueError, KeyError, OverflowError, AttributeError, ArithmeticError) as error:
                unsupported(result["providers"][party], error)
        google_cost_ids = result["providers"]["google_ads"].pop("_cost_external_ids", set())
        relevant_accounts += [row for row in accounts if row.get("provider") == "google_ads"
            and row.get("connection_provenance") == "api_connection"
            and (row.get("external_account_id") in google_cost_ids or row.get("ad_account_id") in google_cost_ids)]
        relevant_settings += [row for row in settings if row.get("provider") == "google_ads"
            and (row.get("external_account_id") in google_cost_ids or row.get("ad_account_id") in google_cost_ids)]
        if len(relevant_accounts) > 500 or len(relevant_settings) > 500: fail("ad_configuration_read_bound_exceeded")
        providers = list(result["providers"].values())
        for field in ("known", "source_known_spend", "bank_known"):
            result[field] = rounded(sum((part[field] for part in providers), ZERO))
        for field in ("expected_account_days", "covered_account_days", "explicit_zero_days", "account_timezone_mismatch_count", "manual_days"):
            result[field] = sum(part[field] for part in providers)
        for field in ("unsupported_reasons", "spend_reasons", "bank_reasons", "bases"):
            for part in providers: result[field].update(part[field])
        for field in ("amount_available", "complete", "coverage_complete", "bank_complete", "evidence_complete"):
            result[field] = all(part[field] for part in providers)
        result["provisional"] = any(part["provisional"] for part in providers)
        result["total"] = result["known"] if result["amount_available"] else None
    except (Unproved, TypeError, ValueError, KeyError, OverflowError, AttributeError, ArithmeticError) as error:
        unsupported(result, error)
        for part in result["providers"].values(): unsupported(part, error)
    return result
