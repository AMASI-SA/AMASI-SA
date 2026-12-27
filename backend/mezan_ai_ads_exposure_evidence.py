"""Diagnostic Google lifetime billable-media ceilings, never admission evidence.

The existing native client supplies account identity and a single bounded,
unsegmented settings result. CUSTOM_PERIOD total budgets have a documented
billable lifetime ceiling; DAILY budgets do not have that meaning.

Official contracts:
https://support.google.com/google-ads/answer/10486938/about-campaign-total-budgets
https://developers.google.com/google-ads/api/docs/campaigns/budgets/create-budgets

An original sync-cycle receipt detects a changed local observation. It does
not make provider reads atomic or fence external campaign/budget changes.
Nothing here creates BudgetEvidence, persists state, refreshes a queue, grants
authority, converts currency or performs a provider mutation.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from integrations_control_center import google_ads_client as native
from integrations_control_center.google_ads_workspace import compatible_read


# No larger than the original automation inventory or transport. A sentinel
# observes overflow; it never becomes a 501-row proof or another fetched page.
MAX_CAMPAIGNS = min(500, native.MAX_ROWS)
MAX_PACKET_BYTES = min(2 * 1024 * 1024, native.MAX_RESPONSE_BYTES)
MAX_SECONDS = 15
MAX_OBSERVATION_AGE = timedelta(seconds=90)
FIELDS = (
    "customer.id", "customer.currency_code", "customer.time_zone",
    "campaign.resource_name", "campaign.id", "campaign.status", "campaign.campaign_budget",
    "campaign.start_date_time", "campaign.end_date_time",
    "campaign_budget.resource_name", "campaign_budget.period", "campaign_budget.amount_micros",
    "campaign_budget.total_amount_micros", "campaign_budget.explicitly_shared",
    "campaign_budget.reference_count",
)
ALL_STATUSES = "campaign.status IN ('ENABLED','PAUSED','REMOVED')"


def _fail(code, status=409):
    raise HTTPException(status, {"code": "ai_ads_exposure_" + code})


def _aware(value, code):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        _fail(code)
    return value.astimezone(timezone.utc)


def _clock(value):
    return _aware(datetime.now(timezone.utc) if value is None else value, "invalid_clock")


def _observation(reader, account_id, current):
    if not callable(reader):
        _fail("observation_required")
    value = reader()
    if not isinstance(value, Mapping):
        _fail("observation_required")
    generation = value.get("generation")
    if (value.get("provider") != "google_ads" or value.get("account_id") != account_id
            or not isinstance(generation, str) or not 1 <= len(generation) <= 128
            or not generation.isascii() or generation.strip() != generation
            or any(ord(char) < 32 for char in generation)):
        _fail("observation_scope_invalid")
    observed = value.get("observed_at")
    if isinstance(observed, str):
        try:
            observed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        except ValueError:
            _fail("observation_time_invalid")
    observed = _aware(observed, "observation_time_invalid")
    if not timedelta(0) <= current - observed < MAX_OBSERVATION_AGE:
        _fail("observation_stale")
    return {"generation": generation, "observed_at": observed.isoformat(),
            "account_id": account_id, "provider": "google_ads"}


def _integer(value, *, positive=False):
    # Google int64 JSON values are normally decimal strings; native fixtures
    # and decoded SDK rows may already contain ints. bool/float never qualify.
    if type(value) is int:
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        number = int(value)
    else:
        _fail("native_integer_invalid")
    if not (1 if positive else 0) <= number <= 2**63 - 1:
        _fail("native_integer_invalid")
    return number


def _identity(value):
    return str(_integer(value, positive=True))


def _metadata(value, account_id):
    if (not isinstance(value, dict) or value.get("identity_verified") is not True
            or value.get("account_id") != account_id or value.get("customer_id") != account_id
            or not isinstance(value.get("currency_code"), str)
            or not re.fullmatch(r"[A-Z]{3}", value["currency_code"])
            or not isinstance(value.get("time_zone"), str)):
        _fail("account_metadata_unproven")
    try:
        ZoneInfo(value["time_zone"])
    except (ValueError, ZoneInfoNotFoundError):
        _fail("account_timezone_unproven")
    return {"account_id": account_id, "currency_code": value["currency_code"],
            "time_zone": value["time_zone"]}


def _local_schedule(campaign):
    try:
        start, end = (datetime.strptime(campaign[key], "%Y-%m-%d %H:%M:%S")
                      for key in ("startDateTime", "endDateTime"))
    except (ValueError, TypeError, KeyError):
        _fail("native_lifetime_schedule_unproven")
    if start >= end:
        _fail("native_lifetime_schedule_unproven")


def _project(rows, metadata):
    account = metadata["account_id"]
    seen_campaigns, seen_budgets, items, total = set(), set(), [], 0
    for row in rows:
        if not isinstance(row, dict) or any(not isinstance(row.get(key), dict)
                                          for key in ("customer", "campaign", "campaignBudget")):
            _fail("native_row_incomplete")
        customer, campaign, budget = (row[key] for key in ("customer", "campaign", "campaignBudget"))
        if (_identity(customer.get("id")) != account
                or customer.get("currencyCode") != metadata["currency_code"]
                or customer.get("timeZone") != metadata["time_zone"]):
            _fail("native_row_account_or_currency_mismatch")
        campaign_id = _identity(campaign.get("id"))
        campaign_ref = native.owned_resource(campaign.get("resourceName"), account, "campaigns")
        if campaign_ref != f"customers/{account}/campaigns/{campaign_id}":
            _fail("native_campaign_identity_mismatch")
        if campaign_id in seen_campaigns:
            _fail("native_duplicate_campaign")
        seen_campaigns.add(campaign_id)
        if (not isinstance(campaign.get("status"), str)
                or campaign["status"] not in {"ENABLED", "PAUSED", "REMOVED"}):
            _fail("native_status_unproven")
        budget_ref = native.owned_resource(budget.get("resourceName"), account, "campaignBudgets")
        _identity(budget_ref.rsplit("/", 1)[-1])
        if campaign.get("campaignBudget") != budget_ref:
            _fail("native_budget_owner_mismatch")
        if budget_ref in seen_budgets:
            _fail("native_duplicate_budget")
        seen_budgets.add(budget_ref)
        if (budget.get("period") != "CUSTOM_PERIOD" or budget.get("explicitlyShared") is not False
                or _integer(budget.get("referenceCount"), positive=True) != 1):
            _fail("native_exclusive_total_budget_required")
        amount = _integer(budget.get("totalAmountMicros"), positive=True)
        # Unset proto defaults are permitted for the mutually exclusive daily
        # amount; they never supply a monetary zero for a missing lifetime cap.
        if budget.get("amountMicros") is not None and _integer(budget["amountMicros"]) != 0:
            _fail("native_budget_period_conflict")
        _local_schedule(campaign)
        total += amount
        items.append({"campaign_id": campaign_id, "campaign_status": campaign["status"],
                      "budget_resource": budget_ref, "total_amount_micros": str(amount),
                      "billable_media_lifetime_upper_bound_native": _native_money(amount)})
    return sorted(items, key=lambda item: item["campaign_id"]), total


def _native_money(micros):
    whole, fraction = divmod(micros, 1_000_000)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


async def read_google_billable_media_lifetime_upper_bound(client, *, account_id, observation, clock=None):
    """Read bounded native settings; return a non-authorizing diagnostic only.

    The caller must already have obtained this account's native client through
    its existing owner/account authorization and supply the same original
    observation callback throughout. A receipt is local cycle identity, not
    provider atomicity or proof that no campaign was concurrently created.
    A missing/invalid bound aborts the whole result rather than assuming zero.
    """
    current = _clock(clock)
    if (not isinstance(client, native.GoogleAdsClient) or not isinstance(account_id, str)
            or native.identifier(account_id) != account_id or client.customer_id != account_id):
        _fail("native_client_account_mismatch")
    receipt = _observation(observation, account_id, current)
    try:
        async with asyncio.timeout(MAX_SECONDS):
            before = _metadata(await client.account_metadata(), account_id)
            rows, complete, gaps = await compatible_read(client, FIELDS, "campaign", ALL_STATUSES,
                required=FIELDS, limit=MAX_CAMPAIGNS + 1)
            if complete is not True or gaps or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CAMPAIGNS:
                _fail("native_result_incomplete")
            try:
                size = len(json.dumps(rows, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
            except (ValueError, TypeError, OverflowError):
                _fail("native_payload_invalid")
            if size > MAX_PACKET_BYTES:
                _fail("payload_capacity", 503)
            items, total = _project(rows, before)
            after = _metadata(await client.account_metadata(), account_id)
            if after != before or _observation(observation, account_id, _clock(clock)) != receipt:
                _fail("source_observation_changed")
    except TimeoutError:
        _fail("read_timeout", 503)
    amount = _native_money(total)
    safe_receipt = {"provider": "google_ads", "observed_at": receipt["observed_at"],
                    "generation_digest": hashlib.sha256(receipt["generation"].encode()).hexdigest()}
    source_digest = hashlib.sha256(json.dumps({"receipt": receipt, "account": before, "items": items},
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return {"read_only": True, "scope": "billable_media_lifetime_upper_bound", "account_id": account_id,
        "currency_native": before["currency_code"], "account_timezone": before["time_zone"],
        "billable_media_lifetime_upper_bound_native": amount,
        "conservative_remaining_upper_bound_native": amount,
        "conservative_reporting_lag_upper_bound_native": amount,
        "bounds_are_independent": False, "bounds_may_be_added_as_accounting_facts": False,
        "bound_basis": "full_native_total_caps;no_saved_spend_subtraction;not_actual_or_remaining_balance",
        "excluded_costs": ["taxes", "provider_or_payment_fees"],
        "coverage": "all_status_rows_returned_by_one_bounded_native_read;including_REMOVED",
        "native_returned_campaigns": len(items), "budget_partition": items,
        "source_observation": safe_receipt, "source_digest": source_digest,
        "non_atomic": True, "externally_mutable": True, "all_account_completeness_proven": False,
        "authority_eligible": False, "global_budget_evidence_complete": False,
        "limitations": ["same_cycle_receipt_is_not_a_provider_snapshot",
            "concurrent_provider_creation_or_mutation_is_not_fenced",
            "other_accounts_platforms_fx_and_financial_costs_are_not_qualified"]}
