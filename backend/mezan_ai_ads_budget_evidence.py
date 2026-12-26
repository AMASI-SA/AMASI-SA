"""Bounded native budget collection, presently blocked for ad admission.

Existing saved producers provide hourly spend and individual budget settings.
They do not publish a proved remaining commitment or monetary reporting-lag
bound. Reading those real observations is useful, but must never manufacture
the complete BudgetEvidence required by the native authority.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import time

from fastapi import HTTPException
from pymongo.read_concern import ReadConcern

from mezan_mcp import ai_ads_authority as authority, finance_read
from mezan_mcp import ads_decision_marketing as marketing
from mezan_mcp.ads_decision_read import period_for
from mezan_mcp.ads_decision_sources import DecisionDatabase


@dataclass(frozen=True)
class BudgetCollection:
    evidence: authority.BudgetEvidence | None
    diagnostics: dict


class _BudgetSnapshot(DecisionDatabase):
    """Keep tiny witnesses from the exact hour rows the native monitor reads."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hour_timestamps = []
        self.hour_fingerprints = []

    def consume(self, collection, rows):
        super().consume(collection, rows)
        if collection in {marketing.HOURS, marketing.SNAP_HOURS}:
            for row in rows:
                self.hour_timestamps.append(marketing._source_time(row))
                self.hour_fingerprints.append(_digest({"source": collection, **{field: row.get(field) for field in
                    ("provider", "ad_account_id", "hour_start_utc", "currency", "currency_native", "spend_native", "observed_at", "updated_at", "entity_type", "coverage", "action_report_time", "attribution_key")}}))


PRODUCER_GAPS = {
    "snapchat": {"catalogue": marketing.SNAP_ENTITIES,
        "existing_producers": ["integrations_control_center.snapchat_campaign_catalog_refresh.refresh_snapchat_campaign_catalog",
            "integrations_control_center.snapchat_account_hourly_refresh.refresh_snapchat_account_hours"],
        "missing_native_proofs": ["account_wide_catalogue_generation_and_delivery_scope", "nonoverlapping_remaining_daily_and_lifetime_commitments", "monetary_reporting_lag_bound"]},
    "tiktok": {"catalogue": marketing.TIKTOK_ENTITIES,
        "existing_producers": ["integrations_control_center.tiktok_native_hierarchy.sync_tiktok_hierarchy", "integrations_control_center.ads_platform_hourly.upsert_platform_hour"],
        "missing_native_proofs": ["campaign_and_adgroup_budget_ownership_and_remaining_commitment", "monetary_reporting_lag_bound"]},
    "meta": {"catalogue": marketing.META_CAMPAIGNS,
        "existing_producers": ["integrations_control_center.meta_campaign_reporting.sync_meta_campaign_day", "integrations_control_center.ads_platform_hourly.upsert_platform_hour"],
        "missing_native_proofs": ["complete_campaign_and_adset_delivery_budget_scope", "nonoverlapping_remaining_daily_and_lifetime_commitments", "monetary_reporting_lag_bound"]},
    "google": {"catalogue": None,
        "existing_producers": ["integrations_control_center.google_ads_workspace.read_google_workspace", "integrations_control_center.ads_platform_hourly.upsert_platform_hour"],
        "missing_native_proofs": ["saved_account_wide_budget_catalogue_in_current_combined_budget_contract", "shared_budget_ownership_and_remaining_commitment", "monetary_reporting_lag_bound"]},
}


def fail(code, status=409):
    raise HTTPException(status, {"code": "ai_ads_budget_collector_" + code})


def _instant(value, *, bson_utc=False):
    try:
        if bson_utc and isinstance(value, datetime) and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _policy(row):
    if row is None:
        return {"present": False, "revision": 0, "configuration_digest": None, "enabled": False,
            "emergency_stopped": False, "expires_at": None, "daily_cap_halalas": None}
    if type(row.get("revision")) is not int or row["revision"] < 0:
        fail("policy_schema_invalid", 503)
    return {"present": True, **{key: row.get(key) for key in
        ("revision", "configuration_digest", "enabled", "emergency_stopped", "expires_at", "daily_cap_halalas")}}


def _fingerprint(accounts, settings, duplicates):
    """Compare the exact saved account and Mezan FX policy after the snapshot."""
    return _digest({"accounts": [{"identity": list(identity), **{field: row.get(field) for field in
        ("currency", "timezone", "connection_status", "mezan_integration_account_id", "connection_provenance")}}
        for identity, row in sorted(accounts.items())], "duplicates": sorted(duplicates),
        "fx": [{"identity": str(identity), **{field: row.get(field) for field in
            ("native_currency", "exchange_rate_to_sar", "updated_at")}} for identity, row in sorted(settings.items(), key=lambda item: str(item[0]))]})


async def _accounts(db, owner):
    try:
        return await authority._current_accounts(db, owner)
    except HTTPException as error:
        if isinstance(error.detail, dict) and error.detail.get("code") == "ai_ads_budget_coverage_incomplete":
            return None
        raise


async def _context(db, owner):
    try:
        return await marketing._context(db, owner)
    except (TypeError, ValueError, KeyError) as error:
        fail("source_capacity" if str(error) == "ads_decision_source_scope_too_large" else "native_source_schema_invalid", 503)


def _fx(accounts, settings, clock):
    result = []
    for (platform, account_id), row in sorted(accounts.items()):
        currency = row.get("currency")
        rate = marketing._rate(row, settings, currency)
        saved = settings.get(row.get("mezan_integration_account_id")) or {}
        observed = _instant(saved.get("updated_at"), bson_utc=True)
        same_currency = currency == "SAR" and rate == Decimal(1)
        fresh = same_currency or bool(observed and timedelta(0) <= clock - observed < timedelta(seconds=90))
        result.append({"platform": platform, "account_id": account_id if authority._ID.fullmatch(str(account_id)) else None,
            "currency": currency if isinstance(currency, str) and len(currency) == 3 and currency.isupper() else None,
            "rate_to_sar": str(rate) if rate is not None else None,
            "source": "same_currency_sar" if same_currency else marketing.FX,
            "source_observed_at": observed.isoformat() if observed and not same_currency else None,
            "documented": rate is not None, "fresh_for_admission": rate is not None and fresh})
    return result


def _digest(value):
    try:
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
            default=str, allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError, OverflowError):
        fail("native_source_schema_invalid", 503)


def _sanitize_diagnostic(value):
    """Redact leaves without silently dropping accounts or numeric evidence."""
    from mezan_mcp.security import sanitize_output
    if isinstance(value, dict):
        return {key: _sanitize_diagnostic(item) for key, item in value.items() if key in sanitize_output({key: None})}
    if isinstance(value, (list, tuple)):
        return [_sanitize_diagnostic(item) for item in value]
    return sanitize_output(value)


async def collect_budget_evidence(raw_db, principal, *, expected_policy_revision, clock=None):
    """Collect saved evidence only; never activate/dispatch or queue a refresh.

``clock`` is an internal deterministic test seam, never a tool argument. The
returned evidence remains None until an actual native producer can justify
both commitment and lag bounds; caller claims or catalogue flags cannot do so.
"""
    if type(expected_policy_revision) is not int or not 0 <= expected_policy_revision < 2**63 - 1:
        raise ValueError("expected_policy_revision_invalid")
    reference = _instant(clock or datetime.now(timezone.utc))
    if reference is None:
        raise ValueError("budget_collector_clock_must_be_aware")
    deadline = time.monotonic() + 15
    async with asyncio.timeout(15):
        owner = await finance_read.authorize(raw_db, principal, deadline=deadline)
        release = finance_read.release_identity()
        policy_query = {"_id": authority._control_id(owner), "user_id": owner}
        async with await raw_db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern("snapshot")):
                scoped = _BudgetSnapshot(raw_db, owner, session=session, deadline=deadline)
                policy = _policy(await scoped[authority.CONTROLS].find_one(policy_query))
                if policy["revision"] != expected_policy_revision:
                    fail("policy_revision_changed")
                accounts, settings, duplicates = await _context(scoped, owner)
                expected = await _accounts(scoped, owner)
                context_fingerprint = _fingerprint(accounts, settings, duplicates)
                try:
                    report = await marketing.budget_monitor(scoped, owner, period_for({"period": "daily"}, now=reference), scopes=principal.scopes)
                except (TypeError, ValueError, KeyError, ArithmeticError) as error:
                    fail("source_capacity" if str(error) == "ads_decision_source_scope_too_large" else "native_source_schema_invalid", 503)
                fx = _fx(accounts, settings, reference)

        # A fresh, scoped live guard shares the same total row/byte/time budget.
        # The earlier snapshot's observations remain explicitly point-in-time.
        guard = DecisionDatabase(raw_db, owner, deadline=deadline)
        guard.rows, guard.bytes, guard.evidence = scoped.rows, scoped.bytes, scoped.evidence
        current_policy = _policy(await guard[authority.CONTROLS].find_one(policy_query))
        if current_policy != policy:
            fail("policy_revision_changed")
        current_accounts, current_settings, current_duplicates = await _context(guard, owner)
        current_expected = await _accounts(guard, owner)
        if (_fingerprint(current_accounts, current_settings, current_duplicates) != context_fingerprint
                or current_expected != expected):
            fail("account_or_fx_source_changed")
        if await finance_read.authorize(raw_db, principal, deadline=deadline) != owner:
            fail("owner_changed", 403)
        if finance_read.release_identity() != release:
            fail("release_changed")

        parts = [part for platform in report.get("platforms") or [] for part in platform.get("accounts") or []]
        observed = {(part["platform"], part["account_id"]) for part in parts if part.get("complete") is True}
        stamps = scoped.hour_timestamps
        fresh = bool(stamps) and all(stamp and timedelta(0) <= reference - stamp < timedelta(seconds=90) for stamp in stamps)
        spend_complete = expected is not None and observed == expected and report.get("complete") is True
        fx_complete = bool(fx) and all(item["documented"] and item["fresh_for_admission"] for item in fx)
        reasons = {"native_remaining_commitment_proof_absent", "native_monetary_reporting_lag_bound_absent"}
        if not expected:
            reasons.add("native_account_set_unproven")
        if not spend_complete:
            reasons.add("combined_spend_coverage_incomplete")
        if not fresh:
            reasons.add("native_spend_observation_not_fresh_for_admission")
        if not fx_complete:
            reasons.add("native_fx_proof_not_current_or_complete")
        if not policy["present"]:
            reasons.add("native_policy_not_configured")
        if policy.get("emergency_stopped") is True:
            reasons.add("native_emergency_stop")
        expiry = _instant(policy.get("expires_at"))
        if policy["present"] and (expiry is None or expiry <= reference):
            reasons.add("native_policy_expired_or_expiry_unproven")

        diagnostics = {"status": "blocked_native_commitment_and_lag_proof", "activation_goal_complete": False,
            "read_only": True, "day": report["day"], "timezone": "Asia/Riyadh", "collector_observed_at": reference.isoformat(),
            "native_spend_as_of": min(stamps).isoformat() if stamps and all(stamps) else None,
            "policy_revision": policy["revision"] if policy["present"] else None, "policy_present": policy["present"],
            "policy_daily_cap_sar": policy["daily_cap_halalas"] / 100 if type(policy.get("daily_cap_halalas")) is int and 0 < policy["daily_cap_halalas"] <= authority.DAILY_CAP_HALALAS else None,
            "expected_policy_revision": expected_policy_revision, "release": release,
            "expected_accounts": [list(identity) for identity in sorted(expected or ())],
            "observed_complete_accounts": [list(identity) for identity in sorted(observed) if authority._ID.fullmatch(identity[1])],
            "spend_coverage_complete": spend_complete, "spend_observation_fresh_for_admission": fresh,
            "actual_spend_sar": report.get("total_spend_sar") if spend_complete and fresh and fx_complete else None,
            "known_spend_subtotal_sar": report.get("known_subtotal_sar"),
            "known_spend_basis": "saved_hourly_spend_converted_only_with_explicit_mezan_fx;not_live_or_committed_exposure",
            "committed_remaining_sar": None, "reporting_lag_buffer_sar": None, "commitments_complete": False,
            "reporting_lag_complete": False, "fx_complete": fx_complete, "fx": fx,
            "individual_budget_observations": report.get("budgets"),
            "budget_observation_scope": "individual_saved_limits;not_aggregated_into_remaining_commitment",
            "platform_source_gaps": [{"platform": platform, **PRODUCER_GAPS[platform]} for platform in sorted({key[0] for key in accounts})],
            "blocked_reasons": sorted(reasons), "source_read_budget": {"bytes": guard.bytes, "rows": guard.rows,
                "maximum_bytes": 16 * 1024 * 1024, "maximum_rows": 20000, "maximum_seconds": 15},
            "source_consistency": "one_read_only_snapshot;live_owner_policy_accounts_fx_release_revalidated_after_read",
            "sources": list(guard.evidence.values()), "provider_writes": False, "financial_writes": False,
            "paid_model_calls": False, "refresh_queued": False, "hard_spend_cap_guaranteed": False,
            "execution_authority_granted": False}
        diagnostics = _sanitize_diagnostic(diagnostics)
        diagnostics["source_digest"] = _digest({"owner": owner, "policy": policy,
            "release": {key: release.get(key) for key in ("release_id", "source_git_sha", "protocol_version")},
            "account_fx_fingerprint": context_fingerprint, "day": report["day"],
            "native_hour_fingerprints": sorted(scoped.hour_fingerprints),
            "spend": [{key: part.get(key) for key in ("platform", "account_id", "spend_sar", "known_subtotal_sar", "complete", "as_of", "hours_expected", "hours_known", "gaps")} for part in parts],
            "budget_observations": [{key: item.get(key) for key in ("platform", "account_id", "entity_id", "level", "status", "budget_mode", "amount_native", "currency", "amount_sar", "starts_at", "ends_at", "observed_at")} for item in (report.get("budgets") or {}).get("items") or []]})
        if len(json.dumps(diagnostics, ensure_ascii=False, allow_nan=False).encode()) > 512 * 1024:
            fail("response_capacity", 503)
        # No existing source publishes either missing proof. In particular,
        # complete catalogue flags and zero-valued budgets do not fill the gap.
        return BudgetCollection(evidence=None, diagnostics=diagnostics)
