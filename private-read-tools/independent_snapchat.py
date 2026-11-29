"""Bounded PRIVATE Snapchat arithmetic; no candidate imports or I/O.

The caller supplies complete, typed, owner-bound query slices via ``read``.
This does not grant release acceptance or assert atomic UI capture. Canonical
Riyadh projection/hour, reconciliation and run proofs are required. Manual
overlays are unsupported unless canonical evidence provably supersedes them.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import hashlib
import json
import math
from zoneinfo import ZoneInfo

ACCOUNTS = "mezan_snapchat_accounts_v2"
LEGACY = "mezan_integration_accounts_v2"
INTEGRATIONS = "mezan_integrations_v2"
SETTINGS = "mezan_ad_account_cost_settings_v2"
PROJECTIONS = "mezan_snapchat_daily_projections_v2"
RECONCILIATIONS = "mezan_snapchat_reconciliation_v2"
RUNS = "mezan_snapchat_sync_runs_v2"
MANUAL_JOBS = "mezan_snapchat_manual_spend_jobs_v2"
PROVIDER = "snapchat_ads"
RIYADH = ZoneInfo("Asia/Riyadh")
ZERO = Decimal(0)


class Unproved(ValueError):
    pass


def fail(code):
    raise Unproved(code)


def number(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        fail("snapchat_amount_type_unproved")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        fail("snapchat_amount_invalid")
    if not result.is_finite() or result < 0:
        fail("snapchat_amount_invalid")
    return result


def rounded(value, places=2):
    """Decimal calculation; ambiguous binary presentation ties fail closed."""
    try:
        result = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
        binary = float(value)
        if not math.isfinite(binary) or Decimal(str(round(binary, places))) != result:
            fail("snapchat_rounding_boundary_requires_review")
        return result
    except (InvalidOperation, ValueError, OverflowError):
        fail("snapchat_rounding_boundary_requires_review")


def business_day(value):
    if isinstance(value, datetime):
        fail("snapchat_day_invalid")
    if isinstance(value, date):
        return value
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            fail("snapchat_day_invalid")
        return parsed
    except (TypeError, ValueError):
        fail("snapchat_day_invalid")


def stored_time(value):
    # These source fields are BSON UTC dates; an untyped UI string is not proof.
    if not isinstance(value, datetime):
        fail("snapchat_stored_timestamp_type_unproved")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def text_id(value):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 128:
        fail("snapchat_identity_unproved")
    return value


def external(row):
    values = {text_id(row[key]) for key in ("ad_account_id", "external_account_id") if row.get(key) not in (None, "")}
    if len(values) != 1:
        fail("snapchat_account_identity_conflict")
    return next(iter(values))


def read_rows(read, name, query, owner):
    try:
        rows = read(name, query)
    except Exception:
        fail("snapchat_capture_scope_unavailable")
    if not isinstance(rows, list) or any(not isinstance(row, dict) or row.get("user_id") != owner for row in rows):
        fail("snapchat_captured_owner_or_shape_invalid")
    if "provider" in query and any(row.get("provider") != query["provider"] for row in rows):
        fail("snapchat_captured_provider_conflict")
    return rows


def selected_accounts(owner, read):
    discovered = read_rows(read, ACCOUNTS, {"user_id": owner, "provider": PROVIDER, "active": True}, owner)
    legacy = read_rows(read, LEGACY, {"user_id": owner, "provider": PROVIDER}, owner)
    if len(discovered) > 200 or len(legacy) > 200:
        fail("snapchat_account_read_bound_exceeded")
    ids = [external(row) for row in discovered]
    if len(set(ids)) != len(ids) or any(row.get("active") is not True for row in discovered):
        fail("snapchat_account_registry_conflict")
    legacy_ids = [external(row) for row in legacy]
    if len(set(legacy_ids)) != len(legacy_ids):
        fail("snapchat_integration_identity_ambiguous")
    if any("mezan_selected" in row and type(row["mezan_selected"]) is not bool for row in legacy):
        fail("snapchat_activation_flag_unproved")
    configured = any("mezan_selected" in row for row in legacy)
    enabled = {external(row) for row in legacy if row.get("mezan_selected") is True and row.get("connection_status") == "connected"}
    selected = [row for row in discovered if row.get("connection_status") == "connected"
                and (external(row) in enabled if configured else row.get("selected") is True)]
    return selected, legacy


def cost_setting(account, legacy, settings):
    key = external(account)
    bindings = [row for row in legacy if external(row) == key]
    identity = (bindings[0] if bindings else {}).get("mezan_integration_account_id")
    if identity is not None:
        text_id(identity)
    matched = [row for row in settings if (identity and row.get("mezan_integration_account_id") == identity)
               or (row.get("provider") == PROVIDER and row.get("external_account_id") == key)]
    if len(matched) > 1:
        fail("snapchat_cost_setting_identity_ambiguous")
    setting = matched[0] if matched else None
    denomination = account.get("currency")
    if denomination not in {"SAR", "USD"}:
        fail("snapchat_currency_unsupported")
    if setting and (setting.get("provider") not in (None, PROVIDER)
            or setting.get("external_account_id") not in (None, "", key)
            or setting.get("native_currency", denomination) != denomination
            or (identity and setting.get("mezan_integration_account_id") not in (None, "", identity))):
        fail("snapchat_cost_setting_binding_conflict")
    rate = Decimal(1) if denomination == "SAR" else number((setting or {}).get("exchange_rate_to_sar", "3.7544"))
    if not ZERO < rate <= 20:
        fail("snapchat_exchange_rate_unproved")
    return setting, rate


def policy_for_day(setting, report_day):
    if setting is None:
        return True, Decimal("2.3"), "provider_default"
    chosen = setting
    if "bank_commission_baseline" in setting or "bank_commission_revisions" in setting:
        baseline, revisions = setting.get("bank_commission_baseline"), setting.get("bank_commission_revisions")
        if not isinstance(baseline, dict) or not isinstance(revisions, list) or not revisions:
            return None
        previous, chosen = None, baseline
        for revision in revisions:
            if not isinstance(revision, dict):
                return None
            try:
                point = business_day(revision.get("effective_date"))
            except Unproved:
                return None
            if previous is not None and point <= previous:
                return None
            previous = point
            if point <= report_day:
                chosen = revision
        if any(revisions[-1].get(k) != setting.get(k) for k in ("bank_commission_pct", "apply_bank_commission")):
            return None
    enabled = chosen.get("apply_bank_commission")
    if enabled is False:
        return False, ZERO, "disabled_policy"
    if enabled is not True:
        return None
    try:
        pct = number(chosen.get("bank_commission_pct"))
        if pct > 20:
            return None
        pct = rounded(pct, 4)
    except Unproved:
        return None
    return True, pct, "dated_policy" if chosen is not setting else "saved_policy"


def projection_evidence(row, account, report_day, as_of):
    key, denomination, zone = external(account), account.get("currency"), account.get("timezone")
    try:
        ZoneInfo(zone)
    except (TypeError, ValueError, KeyError):
        fail("snapchat_account_timezone_unproved")
    if (row.get("ad_account_id") != key or row.get("currency") != denomination
            or row.get("account_timezone") != zone or row.get("report_date") != report_day.isoformat()
            or row.get("projection_timezone") != "Asia/Riyadh" or row.get("action_report_time") != "conversion"):
        fail("snapchat_projection_identity_conflict")
    left = datetime.combine(report_day, time.min, RIYADH).astimezone(timezone.utc)
    right = left + timedelta(days=1)
    if stored_time(row.get("window_start_utc")) != left or stored_time(row.get("window_end_utc")) != right:
        fail("snapchat_projection_window_conflict")
    generated = stored_time(row.get("generated_at"))
    if generated > as_of:
        fail("snapchat_observation_after_cutoff")
    hours = row.get("hours")
    if not isinstance(hours, list) or len(hours) != 24:
        fail("snapchat_hour_coverage_unproved")
    values, refs, updates = [], set(), []
    missing = provisional = future = 0
    for index, hour in enumerate(hours):
        point = left + timedelta(hours=index)
        if (not isinstance(hour, dict) or type(hour.get("sequence")) is not int or hour["sequence"] != index
                or stored_time(hour.get("hour_start_utc")) != point
                or stored_time(hour.get("hour_end_utc")) != point + timedelta(hours=1)
                or hour.get("local_hour") != f"{index:02}:00" or hour.get("local_date") != report_day.isoformat()
                or hour.get("utc_offset") != "+0300"):
            fail("snapchat_hour_identity_conflict")
        status, value = hour.get("status"), hour.get("spend_native")
        if status in {"confirmed_data", "confirmed_zero", "provisional"}:
            value = number(value)
            if (status == "confirmed_data" and value <= 0) or (status == "confirmed_zero" and value != 0):
                fail("snapchat_hour_zero_evidence_conflict")
            if point > generated:
                fail("snapchat_future_hour_claimed_observed")
            if status != "provisional" and point + timedelta(hours=1) > generated:
                fail("snapchat_open_hour_claimed_closed")
            values.append(value)
            refs.add(text_id(hour.get("sync_run_id")))
            updated = stored_time(hour.get("updated_at"))
            if updated > as_of or updated > generated:
                fail("snapchat_observation_after_cutoff")
            updates.append(updated)
            provisional += int(status == "provisional")
        elif status in {"future", "provisional_unavailable", "unknown_incomplete", "confirmed_no_data"}:
            if value is not None:
                fail("snapchat_unobserved_hour_has_amount")
            if ((status == "future" and point < generated)
                    or (status == "provisional_unavailable" and not point <= generated < point + timedelta(hours=1))
                    or (status == "unknown_incomplete" and point + timedelta(hours=1) > generated)):
                fail("snapchat_hour_temporal_status_conflict")
            missing += int(status == "unknown_incomplete")
            provisional += int(status == "provisional_unavailable")
            future += int(status == "future")
        else:
            fail("snapchat_hour_status_unsupported")
    coverage = row.get("coverage")
    if not isinstance(coverage, dict):
        fail("snapchat_projection_coverage_missing")
    if any(hour.get("status") == "confirmed_no_data" for hour in hours) and not (
            coverage.get("status") == "complete" and coverage.get("data_state") == "confirmed_no_data"):
        fail("snapchat_no_data_coverage_unproved")
    counts = {"expected_local_hours": 24, "known_fact_hours": len(values),
              "missing_closed_hours": missing, "provisional_hours": provisional, "future_hours": future}
    if any(type(coverage.get(k)) is not int or coverage[k] != v for k, v in counts.items()):
        fail("snapchat_projection_coverage_conflict")
    complete_amount = missing == 0 and (coverage.get("status") == "complete" or bool(values))
    if row.get("amount_complete") is not complete_amount or coverage.get("amount_complete") is not complete_amount:
        fail("snapchat_projection_amount_flag_conflict")
    if type(row.get("source_fact_count")) is not int or row["source_fact_count"] != len(values):
        fail("snapchat_projection_fact_count_conflict")
    ids = row.get("source_sync_run_ids")
    if not isinstance(ids, list) or any(not isinstance(v, str) or not v for v in ids) or len(ids) != len(set(ids)) or set(ids) != refs:
        fail("snapchat_source_run_binding_conflict")
    total = rounded(sum(values, ZERO), 6)
    if number(row.get("base_spend_native")) != total:
        fail("snapchat_projection_amount_conflict")
    latest = max(updates) if updates else None
    if (stored_time(row.get("source_latest_updated_at")) if row.get("source_latest_updated_at") is not None else None) != latest:
        fail("snapchat_projection_observation_conflict")
    proof = row.get("source_close_proof")
    if not isinstance(proof, dict) or type(proof.get("version")) is not int or proof["version"] != 1:
        fail("snapchat_source_proof_missing_or_unsupported")
    explicit = proof.get("explicit_spend_present")
    if type(explicit) is not bool:
        fail("snapchat_source_explicit_spend_unproved")
    requests = coverage.get("expected_requests")
    response_complete = (coverage.get("status") == "complete" and type(requests) is int and requests > 0
        and type(coverage.get("completed_requests")) is int and coverage["completed_requests"] == requests and len(values) == 24
        and missing == provisional == future == 0 and right <= generated)
    final = bool(response_complete and explicit and values)
    expected = dict(version=1, complete=final, account_id=key, business_date=report_day.isoformat(),
        timezone="Asia/Riyadh", currency=denomination, spend_native=format(total.normalize(), "f"),
        provider_row_count=len(values), explicit_spend_present=explicit, complete_response=response_complete,
        zero_confirmed=final and total == 0, observed_at=latest.isoformat() if latest else None,
        source_mode="snapchat_v2_daily_projection", reason=None if final else "snapchat_explicit_spend_for_every_closed_hour_required")
    expected["fingerprint"] = hashlib.sha256(json.dumps(expected, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    if json.dumps(proof, sort_keys=True, ensure_ascii=False, separators=(",", ":")) != json.dumps(expected, sort_keys=True, ensure_ascii=False, separators=(",", ":")):
        fail("snapchat_source_proof_binding_conflict")
    if not values and explicit:
        fail("snapchat_empty_source_cannot_confirm_spend")
    return {"native": total, "final": final, "amount_complete": complete_amount, "run_ids": refs,
            "observed_at": latest, "has_source": bool(values) and explicit}


def reconciliation_evidence(row, account, report_day, projection, as_of):
    if row is None:
        return False
    if (row.get("ad_account_id") != external(account) or row.get("currency") != account.get("currency")
            or row.get("account_timezone") != account.get("timezone")
            or row.get("dashboard_timezone") != "Asia/Riyadh" or row.get("action_report_time") != "conversion"
            or row.get("report_date") != report_day.isoformat() or type(row.get("reconciled")) is not bool):
        fail("snapchat_reconciliation_identity_conflict")
    if stored_time(row.get("checked_at")) > as_of:
        fail("snapchat_reconciliation_after_cutoff")
    if row["reconciled"] is False:
        return False
    if any(not isinstance(row.get(key), dict) for key in (
            "provider_coverage", "dashboard_provider_coverage", "snap_page_coverage", "dashboard_coverage")):
        fail("snapchat_reconciliation_coverage_shape_unproved")
    if (row.get("projection_source_match") is not True
            or (row.get("provider_coverage") or {}).get("status") != "complete"
            or (row.get("dashboard_provider_coverage") or {}).get("status") != "complete"
            or (row.get("snap_page_coverage") or {}).get("amount_complete") is not True
            or (row.get("dashboard_coverage") or {}).get("amount_complete") is not True
            or row.get("sync_run_id") not in projection["run_ids"]):
        fail("snapchat_reconciliation_proof_conflict")
    native = projection["native"]
    dashboard_provider = number(row.get("provider_riyadh_window_spend_native"))
    page, page_provider = number(row.get("snap_page_spend_native")), number(row.get("provider_spend_native"))
    if number(row.get("dashboard_spend_native")) != native or number(row.get("hourly_facts_spend_native")) != native:
        fail("snapchat_reconciliation_amount_conflict")
    try:
        differences = [Decimal(str(row.get(k))) for k in ("difference_native", "dashboard_difference_native")]
    except (InvalidOperation, ValueError):
        fail("snapchat_reconciliation_difference_invalid")
    if any(not value.is_finite() for value in differences):
        fail("snapchat_reconciliation_difference_invalid")
    expected = [rounded(page - page_provider, 6), rounded(native - dashboard_provider, 6)]
    if differences != expected or number(row.get("native_tolerance")) != Decimal("0.01"):
        fail("snapchat_reconciliation_difference_conflict")
    same = all(datetime.combine(point, time.min, ZoneInfo(account["timezone"])).astimezone(timezone.utc)
               == datetime.combine(point, time.min, RIYADH).astimezone(timezone.utc)
               for point in (report_day, report_day + timedelta(days=1)))
    numeric_match = abs(page-native) < Decimal("0.000001")
    if row.get("same_utc_window") is not same or row.get("projection_numeric_match") is not numeric_match or (same and not numeric_match):
        fail("snapchat_reconciliation_window_conflict")
    if any(abs(value) >= Decimal("0.01") for value in expected):
        if row.get("current_open_hour") is not True or report_day != as_of.astimezone(RIYADH).date():
            fail("snapchat_reconciliation_tolerance_exceeded")
    return True


def published_observations(jobs, account, as_of):
    observations = []
    identity = {"ad_account_id": external(account), "currency": account["currency"], "timezone": account["timezone"]}
    for job in jobs:
        if job.get("active") is not False or job.get("status") not in {"complete", "partial"}:
            continue
        accounts, results = job.get("accounts"), job.get("account_results")
        if not isinstance(accounts, list) or not isinstance(results, list):
            fail("snapchat_manual_job_shape_unproved")
        if not any(isinstance(value, dict) and all(value.get(k) == v for k, v in identity.items()) for value in accounts):
            continue
        for result in results:
            if isinstance(result, dict) and result.get("account_id") == identity["ad_account_id"] and result.get("status") == "complete":
                observed = stored_time(result.get("observed_at"))
                if as_of - timedelta(hours=24) <= observed <= as_of:
                    observations.append(observed)
    return observations


def account_result(owner, account, legacy, settings, jobs, start, end, as_of, read):
    key = external(account)
    dates = [start + timedelta(days=i) for i in range((end-start).days+1)]
    query = {"user_id": owner, "provider": PROVIDER, "ad_account_id": key,
             "report_date": {"$gte": start.isoformat(), "$lte": end.isoformat()}, "action_report_time": "conversion"}
    projections = read_rows(read, PROJECTIONS, {**query, "projection_timezone": "Asia/Riyadh"}, owner)
    reconciliations = read_rows(read, RECONCILIATIONS, query, owner)
    def index(rows):
        out = {}
        for row in rows:
            point = business_day(row.get("report_date"))
            if point not in dates or point in out:
                fail("snapchat_account_day_duplicate_or_outside_scope")
            out[point] = row
        return out
    by_day, rec_by_day = index(projections), index(reconciliations)
    facts = {point: projection_evidence(row, account, point, as_of) for point, row in by_day.items()}
    run_ids = sorted({identity for row in facts.values() for identity in row["run_ids"]})
    runs = read_rows(read, RUNS, {"user_id": owner, "ad_account_id": key, "sync_run_id": {"$in": run_ids}}, owner) if run_ids else []
    run_index = {}
    for row in runs:
        identity = row.get("sync_run_id")
        if row.get("provider") != PROVIDER or row.get("ad_account_id") != key or identity not in run_ids or identity in run_index:
            fail("snapchat_sync_run_identity_conflict")
        if row.get("finished_at") is not None and stored_time(row["finished_at"]) > as_of:
            fail("snapchat_sync_run_after_cutoff")
        run_index[identity] = row
    financial = bool(run_ids) and all(identity in run_index and run_index[identity].get("financial_sync_status") == "complete" for identity in run_ids)
    reconciled = {point: reconciliation_evidence(rec_by_day.get(point), account, point, fact, as_of) for point, fact in facts.items()}
    all_days = len(facts) == len(dates) and all(fact["amount_complete"] for fact in facts.values())
    all_reconciled = all_days and all(reconciled.values())
    today = as_of.astimezone(RIYADH).date()
    is_final = bool(all_reconciled and financial and all(fact["final"] for fact in facts.values()))
    open_fact = facts.get(today)
    is_provisional = bool(not is_final and end == today and all_days and financial and open_fact
        and open_fact["has_source"] and all(reconciled.get(point) and facts[point]["final"] for point in dates if point < today))
    if start == end == today and open_fact and not open_fact["has_source"]:
        fail("snapchat_current_day_operational_overlay_unsupported")
    observations = published_observations(jobs, account, as_of)
    if observations:
        newest = max(observations)
        superseded = bool((is_final or is_provisional) and all(
            fact["observed_at"] is not None and fact["observed_at"] > newest
            and all(run_index[r].get("status") in {"complete", "partial"} for r in fact["run_ids"])
            and any(stored_time(run_index[r].get("finished_at")) > newest for r in fact["run_ids"])
            for fact in facts.values()))
        if not superseded:
            fail("snapchat_manual_overlay_requires_independent_review")
    setting, rate = cost_setting(account, legacy, settings)
    available = is_final or is_provisional
    covered = sum(bool(fact["final"] and reconciled.get(point) and financial) for point, fact in facts.items())
    result = {"available": available, "complete": is_final, "provisional": is_provisional,
        "known": ZERO, "bank_known": ZERO, "bank_complete": False, "covered": covered,
        "zeros": sum(facts[point]["native"] == 0 for point in facts if facts[point]["final"] and reconciled.get(point) and financial),
        "spend_reasons": Counter(), "bank_reasons": Counter(), "bases": Counter(),
        "timezone_mismatches": int(account.get("timezone") != "Asia/Riyadh")}
    if not available:
        if len(facts) != len(dates): result["spend_reasons"]["snapchat_selected_account_day_missing"] += len(dates)-len(facts)
        if not financial: result["spend_reasons"]["snapchat_financial_run_incomplete"] += 1
        if not all_reconciled: result["spend_reasons"]["snapchat_reconciliation_incomplete"] += 1
        if not all(fact["final"] for fact in facts.values()): result["spend_reasons"]["snapchat_explicit_closed_day_proof_incomplete"] += 1
        result["bank_reasons"]["snapchat_spend_basis_incomplete"] += 1
        return result
    amounts = {point: fact["native"] * rate for point, fact in facts.items()}
    result["known"] = rounded(sum(amounts.values(), ZERO))
    buckets = defaultdict(lambda: ZERO)
    bank_complete = True
    for point, amount in amounts.items():
        policy = policy_for_day(setting, point)
        if policy is None:
            if amount != 0:
                bank_complete = False
                result["bank_reasons"]["snapchat_bank_policy_unknown"] += 1
            continue
        enabled, pct, basis = policy
        result["bases"][basis] += 1
        if enabled:
            buckets[pct] += amount
    result["bank_complete"] = bank_complete
    if bank_complete:
        result["bank_known"] = rounded(sum((rounded(rounded(amount) * pct / 100) for pct, amount in buckets.items()), ZERO))
    if is_provisional:
        result["spend_reasons"]["snapchat_open_day_observation_provisional"] += 1
    return result


def compute_snapchat(owner, start, end, read, *, as_of):
    """Return aggregate-only evidence and money; no source identifiers escape.

    ``known`` sums available account amounts. It is never the period total
    unless ``amount_available`` is true. ``complete`` also requires final close
    evidence. Captured missing records prove business unknowns; missing capture
    scope/type or unsupported authority additionally clears evidence_complete.
    """
    result = {"known": ZERO, "total": None, "complete": False, "amount_available": False,
        "provisional": False, "evidence_complete": True, "unsupported_reasons": Counter(),
        "spend_reasons": Counter(), "bank_known": ZERO, "bank_complete": False,
        "bank_reasons": Counter(), "bases": Counter(), "expected_account_days": 0,
        "covered_account_days": 0, "explicit_zero_days": 0, "known_account_count": 0,
        "incomplete_account_count": 0, "account_timezone_mismatch_count": 0}
    try:
        text_id(owner)
        start, end = business_day(start), business_day(end)
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
            fail("snapchat_cutoff_unproved")
        as_of = as_of.astimezone(timezone.utc)
        if end < start or (end-start).days >= 90 or end > as_of.astimezone(RIYADH).date():
            fail("snapchat_period_unsupported")
        accounts, legacy = selected_accounts(owner, read)
        if not accounts:
            parents = read_rows(read, INTEGRATIONS, {"user_id": owner, "provider": PROVIDER}, owner)
            if parents:
                result["spend_reasons"]["snapchat_no_enabled_accounts"] += 1
                result["bank_reasons"]["snapchat_spend_basis_incomplete"] += 1
            else:
                result.update(complete=True, amount_available=True, total=ZERO, bank_complete=True)
                result["bases"]["proved_not_connected"] += 1
            return result
        settings = read_rows(read, SETTINGS, {"user_id": owner}, owner)
        jobs = read_rows(read, MANUAL_JOBS, {"user_id": owner, "scope": "snapchat_spend_only",
            "date_from": start.isoformat(), "date_to": end.isoformat()}, owner)
        result["expected_account_days"] = len(accounts) * ((end-start).days+1)
        final = available = bank_complete = True
        for account in accounts:
            try:
                one = account_result(owner, account, legacy, settings, jobs, start, end, as_of, read)
                final &= one["complete"]; available &= one["available"]; bank_complete &= one["bank_complete"]
                result["known"] += one["known"]; result["bank_known"] += one["bank_known"]
                result["provisional"] |= one["provisional"]
                result["covered_account_days"] += one["covered"]
                result["explicit_zero_days"] += one["zeros"]
                result["known_account_count"] += int(one["available"])
                result["incomplete_account_count"] += int(not one["available"])
                result["account_timezone_mismatch_count"] += one["timezone_mismatches"]
                for key in ("spend_reasons", "bank_reasons", "bases"):
                    result[key].update(one[key])
            except Unproved as error:
                final = available = bank_complete = False
                result["evidence_complete"] = False
                result["unsupported_reasons"][str(error)] += 1
                result["incomplete_account_count"] += 1
            except (TypeError, ValueError, KeyError, OverflowError):
                final = available = bank_complete = False
                result["evidence_complete"] = False
                result["unsupported_reasons"]["snapchat_source_shape_unsupported"] += 1
                result["incomplete_account_count"] += 1
        result.update(complete=bool(final), amount_available=bool(available), bank_complete=bool(bank_complete))
        result["known"] = rounded(result["known"])
        result["bank_known"] = rounded(result["bank_known"])
        result["total"] = result["known"] if available else None
    except Unproved as error:
        result["evidence_complete"] = False
        result["unsupported_reasons"][str(error)] += 1
    except (TypeError, ValueError, KeyError, OverflowError):
        result["evidence_complete"] = False
        result["unsupported_reasons"]["snapchat_source_shape_unsupported"] += 1
    return result
