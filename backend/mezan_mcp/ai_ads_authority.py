"""Shared AI ad admission overlay; existing native authority remains mandatory.

This module cannot dispatch advertisements, refresh credentials, post financial
entries, or activate its own grants. MCP can read and prepare an intent draft.
Only a native owner web route may configure/activate/revoke that draft.

Internal NativePermit and BudgetEvidence values must be built from server-side
native proposal/preflight and financial readers. Neither is an MCP input. A
reservation is a conservative admission commitment, not provider-reported spend
and not an accounting entry. Unknown outcomes retain their reservation.
"""
from __future__ import annotations

from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import json
import os
import re
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo.errors import DuplicateKeyError
import pymongo

CONTROLS = "mezan_ai_ads_authority_v1"
DRAFTS = "mezan_ai_ads_authority_drafts_v1"
FENCE_VERSION = "amasi-ai-shared-admission-v1"
RIYADH = ZoneInfo("Asia/Riyadh")
PLATFORMS = ("snapchat", "tiktok", "meta", "google")
ACTIONS = ("create_paused", "launch", "pause", "reduce_budget", "increase_budget",
           "reallocate", "edit_creative", "edit_targeting")
DEFENSIVE_ACTIONS = frozenset({"pause", "reduce_budget", "create_paused"})
DAILY_CAP_HALALAS = 1_500_000
MAX_CLAIMS_PER_DAY = 128
MAX_DAY_BUCKETS = 35
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
READ_NAMES = frozenset({"mezan_ai_ads_authority_status"})
DRAFT_NAMES = frozenset({"mezan_ai_ads_authority_prepare"})
OWNER_NAMES = frozenset()
NAMES = READ_NAMES | DRAFT_NAMES
READ_SCOPE = "mezan:finance:read"
DRAFT_SCOPE = "mezan:ai:memory:write"
IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
MONEY_PATTERN = r"^(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,6})?$"
_ID = re.compile(IDENTIFIER_PATTERN)
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_MCP_AI_OWNER = ContextVar("mezan_mcp_ai_ads_owner", default=None)


@contextmanager
def mcp_ai_origin(owner):
    """Set only by authenticated server dispatch, never from tool arguments."""
    token = _MCP_AI_OWNER.set(owner)
    try:
        yield
    finally:
        _MCP_AI_OWNER.reset(token)


def request_is_ai(owner):
    return _MCP_AI_OWNER.get() == owner


def enabled():
    return os.getenv("MEZAN_MCP_AI_ADS_AUTHORITY_ENABLED", "false").lower() == "true"


def _fail(code, status=409):
    raise HTTPException(status, {"code": code})


def _now(value=None):
    value = datetime.now(timezone.utc) if value is None else value
    if not isinstance(value, datetime) or value.tzinfo is None:
        _fail("ai_ads_aware_clock_required", 422)
    return value.astimezone(timezone.utc)


def _instant(value):
    if isinstance(value, datetime):
        # Only persisted BSON dates may be naive; public inputs are strings.
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (TypeError, ValueError, InvalidOperation):
        return None


def _halalas(value):
    amount = _number(value)
    if amount is None:
        _fail("ai_ads_amount_unproved", 422)
    return int((amount * 100).to_integral_value(rounding=ROUND_CEILING))


def _sar(value):
    return float(Decimal(value) / Decimal(100))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str,
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def _control_id(owner):
    return _digest(["ai_ads_authority", owner])


def installed_platform_fences():
    """Inspect installed native callsites, not an environment claim of safety."""
    from integrations_control_center import (
        google_ads_management, meta_campaign_management,
        snapchat_campaign_management, tiktok_campaign_management,
    )
    return {platform for platform, module in (
        ("google", google_ads_management), ("meta", meta_campaign_management),
        ("snapchat", snapchat_campaign_management), ("tiktok", tiktok_campaign_management))
        if getattr(module, "AI_ADS_AUTHORITY_FENCE_VERSION", None) == FENCE_VERSION}


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AgentGrant(StrictInput):
    agent_id: str = Field(pattern=IDENTIFIER_PATTERN, max_length=64)
    platforms: list[Literal["snapchat", "tiktok", "meta", "google"]] = Field(min_length=1, max_length=4)
    account_ids: list[str] = Field(min_length=1, max_length=50)
    allowed_actions: list[Literal["create_paused", "launch", "pause", "reduce_budget",
        "increase_budget", "reallocate", "edit_creative", "edit_targeting"]] = Field(min_length=1, max_length=8)
    max_action_commitment_sar: str = Field(pattern=MONEY_PATTERN)
    max_daily_reserved_sar: str = Field(pattern=MONEY_PATTERN)
    max_actions_per_day: int = Field(ge=1, le=MAX_CLAIMS_PER_DAY)
    expires_at: str = Field(max_length=80)

    @model_validator(mode="after")
    def validate_grant(self):
        for values in (self.platforms, self.account_ids, self.allowed_actions):
            if len(values) != len(set(values)):
                raise ValueError("grant entries must be unique")
        if any(not _ID.fullmatch(value) for value in self.account_ids):
            raise ValueError("account identifiers must be explicit")
        action, daily = _halalas(self.max_action_commitment_sar), _halalas(self.max_daily_reserved_sar)
        if not 0 <= action <= daily <= DAILY_CAP_HALALAS or _instant(self.expires_at) is None:
            raise ValueError("bounded grant amounts and aware expiry required")
        if any(action not in DEFENSIVE_ACTIONS for action in self.allowed_actions) and action <= 0:
            raise ValueError("risk increasing actions require a positive explicit commitment allowance")
        return self


class PolicyDraft(StrictInput):
    request_id: str = Field(pattern=IDENTIFIER_PATTERN, min_length=8, max_length=128)
    expected_revision: int = Field(ge=0, le=2**63 - 2)
    daily_cap_sar: str = Field(default="15000", pattern=MONEY_PATTERN)
    expires_at: str = Field(max_length=80)
    grants: list[AgentGrant] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def validate_draft(self):
        if not 0 < _halalas(self.daily_cap_sar) <= DAILY_CAP_HALALAS:
            raise ValueError("global daily cap must not exceed the approved SAR15000 ceiling")
        if len({row.agent_id for row in self.grants}) != len(self.grants):
            raise ValueError("agent grants must be unique")
        if _instant(self.expires_at) is None:
            raise ValueError("aware policy expiry required")
        return self


@dataclass(frozen=True)
class BudgetEvidence:
    day: str
    observed_at: datetime
    expected_accounts: tuple[tuple[str, str], ...]
    observed_accounts: tuple[tuple[str, str], ...]
    actual_spend_sar: str | None
    committed_remaining_sar: str | None
    reporting_lag_buffer_sar: str | None
    complete: bool
    commitments_complete: bool
    fx_complete: bool
    source_digest: str
    covered_execution_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class NativePermit:
    owner_id: str
    platform: str
    account_id: str
    agent_id: str
    execution_id: str
    proposal_id: str
    operation_digest: str
    action: str
    native_authorized: bool
    native_policy_revision: int
    native_policy_expires_at: datetime
    observed_at: datetime
    additional_commitment_native: str
    currency: str
    fx_rate_to_sar: str
    fx_source: str
    fx_observed_at: datetime
    paused_creation_verified: bool = False


def _validate_budget(value, current):
    if not isinstance(value, BudgetEvidence):
        _fail("ai_ads_budget_coverage_incomplete")
    observed = _now(value.observed_at)
    expected, seen = set(value.expected_accounts), set(value.observed_accounts)
    if (value.complete is not True or value.commitments_complete is not True or value.fx_complete is not True
            or not expected or expected != seen
            or len(expected) != len(value.expected_accounts) or len(seen) != len(value.observed_accounts)
            or any(platform not in PLATFORMS or not _ID.fullmatch(account) for platform, account in expected)
            or value.day != current.astimezone(RIYADH).date().isoformat()
            or not timedelta(0) <= current - observed < timedelta(seconds=90)
            or not _DIGEST.fullmatch(value.source_digest)):
        _fail("ai_ads_budget_coverage_incomplete")
    return {"actual": _halalas(value.actual_spend_sar), "committed": _halalas(value.committed_remaining_sar),
            "lag": _halalas(value.reporting_lag_buffer_sar), "as_of": observed.isoformat(), "digest": value.source_digest,
            "accounts": sorted([list(account) for account in expected])}


async def _current_accounts(db, owner):
    rows = await db["mezan_integration_accounts_v2"].find(
        {"user_id": owner, "provider": {"$in": [platform + "_ads" for platform in PLATFORMS]},
         "connection_provenance": "api_connection"},
        {"_id": 0, "provider": 1, "external_account_id": 1, "ad_account_id": 1,
         "connection_status": 1}).limit(201).to_list(length=201)
    accounts = []
    for row in rows:
        platform = str(row.get("provider") or "").removesuffix("_ads")
        account = str(row.get("external_account_id") or row.get("ad_account_id") or "")
        if platform not in PLATFORMS or not _ID.fullmatch(account) or row.get("connection_status") != "connected":
            _fail("ai_ads_budget_coverage_incomplete")
        accounts.append((platform, account))
    if not accounts or len(accounts) > 200 or len(set(accounts)) != len(accounts):
        _fail("ai_ads_budget_coverage_incomplete")
    return set(accounts)


async def _verified_budget(db, owner, evidence, current):
    observation = _validate_budget(evidence, current)
    if set(evidence.expected_accounts) != await _current_accounts(db, owner):
        _fail("ai_ads_budget_coverage_incomplete")
    return observation


def _permit_identity(permit):
    return {key: value for key, value in asdict(permit).items()
            if key not in {"observed_at", "fx_observed_at", "native_authorized"}}


def _validate_permit(permit, owner, current):
    if (not isinstance(permit, NativePermit) or permit.owner_id != owner or permit.native_authorized is not True
            or permit.platform not in PLATFORMS or permit.action not in ACTIONS
            or type(permit.native_policy_revision) is not int or permit.native_policy_revision < 1):
        _fail("ai_ads_native_authorization_required")
    if any(not isinstance(value, str) or not _ID.fullmatch(value) for value in (
            permit.account_id, permit.agent_id, permit.execution_id, permit.proposal_id)):
        _fail("ai_ads_native_identity_unproved")
    if not _DIGEST.fullmatch(permit.operation_digest):
        _fail("ai_ads_native_identity_unproved")
    if (not timedelta(0) <= current - _now(permit.observed_at) < timedelta(seconds=90)
            or not timedelta(0) <= current - _now(permit.fx_observed_at) < timedelta(seconds=90)):
        _fail("ai_ads_native_proof_stale")
    if _now(permit.native_policy_expires_at) <= current:
        _fail("ai_ads_native_authorization_expired")
    amount, rate = _number(permit.additional_commitment_native), _number(permit.fx_rate_to_sar)
    if amount is None or rate is None or rate <= 0 or not re.fullmatch(r"[A-Z]{3}", permit.currency):
        _fail("ai_ads_native_fx_unproved")
    if permit.currency == "SAR":
        if rate != 1 or permit.fx_source != "same_currency_sar":
            _fail("ai_ads_native_fx_unproved")
    elif permit.fx_source != "mezan_ad_account_cost_settings_v2":
        _fail("ai_ads_native_fx_unproved")
    if permit.action in DEFENSIVE_ACTIONS and amount != 0:
        _fail("ai_ads_defensive_commitment_not_zero")
    if permit.action in {"launch", "increase_budget", "reallocate"} and amount <= 0:
        _fail("ai_ads_incremental_commitment_required")
    if permit.action == "create_paused" and permit.paused_creation_verified is not True:
        _fail("ai_ads_paused_creation_unproved")
    return _halalas(amount * rate), _digest(_permit_identity(permit))


async def _owner_ui(db, owner, actor_id):
    # Only native web routes call owner mutation functions. MCP never dispatches
    # them, even when an OAuth connection is bound to the store owner.
    if actor_id != owner:
        _fail("ai_ads_owner_ui_required", 403)
    user = await db["users"].find_one({"id": owner},
        {"_id": 0, "id": 1, "role": 1, "is_active": 1, "disabled": 1, "deleted_at": 1}, max_time_ms=1500)
    if (not user or user.get("role") != "owner" or user.get("is_active") is False
            or user.get("disabled") or user.get("deleted_at")):
        _fail("ai_ads_owner_ui_required", 403)


async def _load(db, owner):
    with pymongo.timeout(1.5):
        return await db[CONTROLS].find_one({"_id": _control_id(owner), "user_id": owner}, {"_id": 0})


def _base(owner):
    return {"schema_version": 1, "user_id": owner, "revision": 0, "sequence": 0,
            "enabled": False, "emergency_stopped": False, "ever_activated": False,
            "daily_cap_halalas": DAILY_CAP_HALALAS, "grants": {}, "days": {}, "events": []}


async def _cas(db, owner, previous, updated):
    value = {**updated, "_id": _control_id(owner), "user_id": owner,
             "sequence": (previous or {}).get("sequence", 0) + 1}
    if len(json.dumps(value, default=str).encode()) > MAX_DOCUMENT_BYTES:
        _fail("ai_ads_control_capacity")
    if previous is None:
        try:
            await db[CONTROLS].insert_one(value)
            return True
        except DuplicateKeyError:
            return False
    result = await db[CONTROLS].replace_one(
        {"_id": _control_id(owner), "user_id": owner, "sequence": previous["sequence"]}, value)
    return result.matched_count == 1


def _event(row, kind, current):
    row["events"] = [*row.get("events", []), {"kind": kind, "revision": row["revision"], "at": current.isoformat()}][-50:]


def _activation_valid(row, current):
    expiry = _instant((row or {}).get("expires_at"))
    stamp = _instant((row or {}).get("activated_at"))
    return bool(row and row.get("enabled") is True and row.get("activation_version") == FENCE_VERSION
        and row.get("activation_revision") == row.get("revision") and row.get("activated_by") == row.get("user_id")
        and stamp is not None and stamp <= current and expiry is not None and expiry > current)


def _require_active(row, current):
    if not enabled():
        _fail("ai_ads_runtime_disabled")
    if row and row.get("emergency_stopped") is True:
        _fail("ai_ads_emergency_stopped")
    if not _activation_valid(row, current):
        _fail("ai_ads_authority_disabled")


def _grant_for(row, permit, current):
    grant = (row.get("grants") or {}).get(permit.agent_id)
    if (not grant or permit.platform not in grant["platforms"] or permit.account_id not in grant["account_ids"]
            or permit.action not in grant["allowed_actions"]
            or (_instant(grant.get("expires_at")) or current) <= current):
        _fail("ai_ads_agent_grant_missing")
    if permit.platform not in installed_platform_fences():
        _fail("ai_ads_native_fence_missing")
    return grant


def _active_claims(day):
    return [claim for claim in (day.get("claims") or {}).values()
            if claim.get("state") in {"reserved", "dispatch_claimed", "uncertain"}]


def _day_summary(day):
    claims = _active_claims(day)
    reserved = sum(claim["reserved_halalas"] for claim in claims)
    actual, committed, lag = (day.get(key, 0) for key in ("actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas"))
    observed = day.get("source_as_of") is not None and day.get("source_digest") is not None
    return {"reserved_sar": _sar(reserved), "actual_high_water_sar": _sar(actual) if observed else None,
            "committed_remaining_sar": _sar(committed) if observed else None,
            "reporting_lag_buffer_sar": _sar(lag) if observed else None,
            "exposure_sar": _sar(actual + committed + lag + reserved) if observed else None,
            "reservations": len(claims), "dispatch_claimed": sum(c["state"] == "dispatch_claimed" for c in claims),
            "uncertain": sum(c["state"] == "uncertain" for c in claims),
            "source_as_of": day.get("source_as_of"), "source_digest": day.get("source_digest")}


def _apply_observation(bucket, observation):
    previous = _instant(bucket.get("source_as_of"))
    incoming = _instant(observation["as_of"])
    if previous is not None and (incoming < previous or incoming == previous
            and bucket.get("source_digest") not in {None, observation["digest"]}):
        _fail("ai_ads_budget_revision_changed")
    bucket.update(actual_high_water_halalas=max(bucket.get("actual_high_water_halalas", 0), observation["actual"]),
        committed_remaining_halalas=observation["committed"], lag_buffer_halalas=observation["lag"],
        source_as_of=observation["as_of"], source_digest=observation["digest"], source_accounts=observation["accounts"])


async def read_status(db, owner, *, now=None):
    current = _now(now)
    row = await _load(db, owner) or _base(owner)
    platforms = {platform for grant in row["grants"].values() for platform in grant["platforms"]}
    fences = installed_platform_fences()
    return {"read_only": True, "revision": row["revision"], "enabled": row["enabled"],
        "emergency_stopped": row["emergency_stopped"], "ever_activated": row["ever_activated"],
        "activation_valid": _activation_valid(row, current), "runtime_enabled": enabled(),
        "effective_enabled": bool(_activation_valid(row, current) and enabled()
            and not row["emergency_stopped"] and platforms <= fences),
        "configuration_digest": row.get("configuration_digest"), "expires_at": row.get("expires_at"),
        "daily_cap_sar": _sar(row["daily_cap_halalas"]), "timezone": "Asia/Riyadh",
        "grants": list(row["grants"].values()), "installed_platform_fences": sorted(fences),
        "missing_platform_fences": sorted(platforms - fences),
        "today": _day_summary(row.get("days", {}).get(current.astimezone(RIYADH).date().isoformat(), {})),
        "owner_activation_channel": "native_owner_web_session_only",
        "mcp_may_activate_or_grant": False, "native_authorization_replaced": False,
        "provider_writes_performed": 0, "hard_spend_cap_guaranteed": False,
        "status_is_live_spend_observation": False,
        "emergency_stop_scope": "blocks_new_managed_AI_dispatch_claims;existing_provider_delivery_requires_verified_native_pause",
        "control_scope": "shared_conservative_admission_not_accounting_or_provider_spend",
        "as_of": current.isoformat()}


async def prepare_policy(db, owner, actor_id, payload, *, now=None):
    current = _now(now)
    value = PolicyDraft.model_validate(payload)
    expiry = _instant(value.expires_at)
    if not current < expiry <= current + timedelta(days=30):
        _fail("ai_ads_policy_expiry_invalid", 422)
    if any(not current < _instant(grant.expires_at) <= expiry for grant in value.grants):
        _fail("ai_ads_grant_expiry_invalid", 422)
    document = value.model_dump(mode="json")
    request_id = document.pop("request_id")
    digest = _digest(document)
    draft_id = _digest(["draft", owner, request_id])
    row = {"_id": draft_id, "draft_id": draft_id, "user_id": owner, "prepared_by": _digest(actor_id),
        "digest": digest, "payload": document, "created_at": current.isoformat(),
        "expires_at": (current + timedelta(minutes=30)).isoformat(), "grants_authority": False}
    try:
        await db[DRAFTS].insert_one(row)
    except DuplicateKeyError:
        previous = await db[DRAFTS].find_one({"_id": draft_id, "user_id": owner}, {"_id": 0}, max_time_ms=1500)
        if not previous or previous.get("digest") != digest:
            _fail("ai_ads_idempotency_conflict")
        row = previous
    return {"draft_id": draft_id, "digest": digest, "expected_revision": value.expected_revision,
            "configuration": document, "expires_at": row["expires_at"], "grants_authority": False,
            "owner_review_required": True, "activation_channel": "native_owner_web_session_only"}


async def configure_from_draft(db, owner, actor_id, draft_id, digest, *, expected_revision, now=None):
    current = _now(now)
    await _owner_ui(db, owner, actor_id)
    if not _DIGEST.fullmatch(str(draft_id)) or not _DIGEST.fullmatch(str(digest)):
        _fail("ai_ads_draft_not_found", 404)
    draft = await db[DRAFTS].find_one({"_id": draft_id, "user_id": owner}, {"_id": 0}, max_time_ms=1500)
    if (not draft or draft.get("digest") != digest or _digest(draft.get("payload")) != digest
            or (_instant(draft.get("expires_at")) or current) <= current):
        _fail("ai_ads_draft_not_current")
    value = PolicyDraft.model_validate({**draft["payload"], "request_id": "native-owner-review"})
    if value.expected_revision != expected_revision:
        _fail("ai_ads_policy_revision_changed")
    previous = await _load(db, owner)
    if previous and previous.get("last_configuration_draft_id") == draft_id and previous.get("configuration_digest") == digest:
        return await read_status(db, owner, now=current)
    row = deepcopy(previous or _base(owner))
    if row["revision"] != expected_revision:
        _fail("ai_ads_policy_revision_changed")
    expiry = _instant(value.expires_at)
    if not current < expiry <= current + timedelta(days=30) or any(
            not current < _instant(grant.expires_at) <= expiry for grant in value.grants):
        _fail("ai_ads_policy_expiry_invalid")
    row.update(revision=row["revision"] + 1, enabled=False, daily_cap_halalas=_halalas(value.daily_cap_sar),
        grants={grant.agent_id: grant.model_dump(mode="json") for grant in value.grants},
        configuration_digest=digest, expires_at=expiry.isoformat(), last_configuration_draft_id=draft_id,
        updated_at=current.isoformat(), updated_by=owner)
    _event(row, "owner_configured_disabled", current)
    if not await _cas(db, owner, previous, row):
        _fail("ai_ads_policy_revision_changed")
    return await read_status(db, owner, now=current)


async def activate(db, owner, actor_id, *, expected_revision, configuration_digest, acknowledgement,
                   budget_evidence=None, clear_emergency_stop=False, now=None):
    current = _now(now)
    await _owner_ui(db, owner, actor_id)
    previous = await _load(db, owner)
    if (not previous or previous["revision"] != expected_revision
            or previous.get("configuration_digest") != configuration_digest):
        _fail("ai_ads_policy_revision_changed")
    if not enabled() or acknowledgement != FENCE_VERSION:
        _fail("ai_ads_explicit_activation_required")
    platforms = {platform for grant in previous["grants"].values() for platform in grant["platforms"]}
    if not platforms or not platforms <= installed_platform_fences():
        _fail("ai_ads_native_fence_missing")
    if previous["emergency_stopped"] and clear_emergency_stop is not True:
        _fail("ai_ads_emergency_stop_clear_required")
    if (_instant(previous.get("expires_at")) or current) <= current or any(
            (_instant(grant["expires_at"]) or current) <= current for grant in previous["grants"].values()):
        _fail("ai_ads_policy_expired")
    observed = await _verified_budget(db, owner, budget_evidence, current)
    if observed["actual"] + observed["committed"] + observed["lag"] > previous["daily_cap_halalas"]:
        _fail("ai_ads_global_cap_exceeded")
    row = deepcopy(previous)
    row.update(revision=row["revision"] + 1, enabled=True, emergency_stopped=False, ever_activated=True,
        activation_version=FENCE_VERSION, activation_revision=row["revision"] + 1,
        activated_by=owner, activated_at=current.isoformat(), updated_at=current.isoformat())
    _event(row, "owner_activated", current)
    if not await _cas(db, owner, previous, row):
        _fail("ai_ads_policy_revision_changed")
    return await read_status(db, owner, now=current)


async def revoke(db, owner, actor_id, *, expected_revision, now=None):
    current = _now(now)
    await _owner_ui(db, owner, actor_id)
    previous = await _load(db, owner)
    if not previous or previous["revision"] != expected_revision:
        _fail("ai_ads_policy_revision_changed")
    row = deepcopy(previous)
    row.update(revision=row["revision"] + 1, enabled=False, revoked_at=current.isoformat(), updated_at=current.isoformat())
    _event(row, "owner_revoked", current)
    if not await _cas(db, owner, previous, row):
        _fail("ai_ads_policy_revision_changed")
    return await read_status(db, owner, now=current)


async def emergency_stop(db, owner, actor_id, *, now=None):
    current = _now(now)
    await _owner_ui(db, owner, actor_id)
    for _ in range(12):
        previous = await _load(db, owner)
        row = deepcopy(previous or _base(owner))
        row.update(revision=row["revision"] + 1, enabled=False, emergency_stopped=True,
                   stopped_at=current.isoformat(), updated_at=current.isoformat())
        _event(row, "owner_emergency_stop", current)
        if await _cas(db, owner, previous, row):
            return await read_status(db, owner, now=current)
    _fail("ai_ads_control_busy", 503)


async def guard_required(db, owner, *, automated):
    """Native adapters derive automated from saved server bindings, not JSON."""
    if automated is not True:
        return False
    row = await _load(db, owner)
    return bool(row and (row.get("ever_activated") or row.get("emergency_stopped")))


def _find_claim(row, reservation_id):
    for day, bucket in (row.get("days") or {}).items():
        claim = (bucket.get("claims") or {}).get(reservation_id)
        if claim is not None:
            return day, bucket, claim
    return None, None, None


def _public_claim(claim):
    return {"reservation_id": claim["reservation_id"], "day": claim["day"], "state": claim["state"],
            "reserved_sar": _sar(claim["reserved_halalas"]), "platform": claim["platform"],
            "account_id": claim["account_id"], "agent_id": claim["agent_id"],
            "native_dispatch_authorized": False, "native_final_fence_required": True}


def native_operation_digest(operation):
    """Common native-adapter digest; never derive it from a caller's grant."""
    return _digest(operation)


def legacy_campaign_proposal_id(snapshot_id, recommendation_id, snapshot_digest):
    return "campaign-ai-" + _digest({"snapshot_id": snapshot_id, "recommendation_id": recommendation_id,
                                    "snapshot_digest": snapshot_digest})


def _stored_permit(permit):
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in asdict(permit).items()}


def _restore_permit(value):
    if not isinstance(value, dict):
        _fail("ai_ads_server_execution_binding_required")
    data = dict(value)
    for field in ("native_policy_expires_at", "observed_at", "fx_observed_at"):
        data[field] = _instant(data.get(field))
        if data[field] is None:
            _fail("ai_ads_server_execution_binding_required")
    try:
        return NativePermit(**data)
    except TypeError:
        _fail("ai_ads_server_execution_binding_required")


async def reserve_native_action(db, owner, permit, budget_evidence, *, now=None):
    """Refuse late admission; retain any reservation whose CAS already committed."""
    current = _now(now)
    amount, identity = _validate_permit(permit, owner, current)
    day = current.astimezone(RIYADH).date().isoformat()
    reservation_id = _digest(["native-execution", owner, permit.platform, permit.execution_id])
    risk_increasing = permit.action not in DEFENSIVE_ACTIONS
    observation = await _verified_budget(db, owner, budget_evidence, current) if risk_increasing else None
    if risk_increasing and (permit.platform, permit.account_id) not in set(budget_evidence.expected_accounts):
        _fail("ai_ads_budget_coverage_incomplete")
    for _ in range(16):
        previous = await _load(db, owner)
        # Reuse the final fence's time rules for this verified observation.
        # Keep the entry day: delayed evidence cannot become a new day's proof.
        clock_bucket = {"source_as_of": observation["as_of"]} if observation is not None else {}
        current = _recheck_native_dispatch_clock(previous, owner, permit, day, clock_bucket, now)
        grant = _grant_for(previous, permit, current)
        _, _, existing = _find_claim(previous, reservation_id)
        if existing:
            if existing["identity_digest"] != identity:
                _fail("ai_ads_idempotency_conflict")
            if existing["state"] == "reserved":
                refreshed = deepcopy(previous)
                prior_bucket = refreshed["days"][existing["day"]]
                if existing["day"] != day:
                    _fail("ai_ads_reservation_day_changed")
                if observation is not None:
                    _apply_observation(prior_bucket, observation)
                prior_bucket["claims"][reservation_id]["native_permit"] = _stored_permit(permit)
                if not await _cas(db, owner, previous, refreshed):
                    continue
                _recheck_native_dispatch_clock(previous, owner, permit, day, prior_bucket, now)
            return {**_public_claim(existing), "idempotent_replay": True}
        if amount > _halalas(grant["max_action_commitment_sar"]):
            _fail("ai_ads_agent_action_cap_exceeded")
        if risk_increasing and any(claim.get("state") in {"dispatch_claimed", "uncertain"}
                for prior_day, bucket in previous["days"].items() if prior_day != day
                for claim in bucket.get("claims", {}).values()):
            _fail("ai_ads_prior_day_execution_unresolved")
        row = deepcopy(previous)
        if day not in row["days"] and len(row["days"]) >= MAX_DAY_BUCKETS:
            removable = sorted(key for key, bucket in row["days"].items()
                               if not any(claim.get("state") in {"dispatch_claimed", "uncertain"}
                                          for claim in bucket.get("claims", {}).values()))
            if not removable:
                _fail("ai_ads_day_capacity")
            del row["days"][removable[0]]
        bucket = row["days"].setdefault(day, {"claims": {}})
        if len(bucket["claims"]) >= MAX_CLAIMS_PER_DAY:
            _fail("ai_ads_daily_action_capacity")
        agent_claims = [claim for claim in bucket["claims"].values() if claim["agent_id"] == permit.agent_id]
        if len(agent_claims) >= grant["max_actions_per_day"]:
            _fail("ai_ads_agent_action_count_exceeded")
        reserved_agent = sum(claim["reserved_halalas"] for claim in agent_claims if claim["state"] in {"reserved", "dispatch_claimed", "uncertain"})
        if reserved_agent + amount > _halalas(grant["max_daily_reserved_sar"]):
            _fail("ai_ads_agent_daily_cap_exceeded")
        if observation is not None:
            _apply_observation(bucket, observation)
        reserved = sum(claim["reserved_halalas"] for claim in _active_claims(bucket))
        exposure = sum(bucket.get(key, 0) for key in (
            "actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas")) + reserved + amount
        if risk_increasing and exposure > row["daily_cap_halalas"]:
            _fail("ai_ads_global_cap_exceeded")
        claim = {"reservation_id": reservation_id, "day": day, "state": "reserved",
            "reserved_halalas": amount, "identity_digest": identity, "policy_revision": row["revision"],
            "platform": permit.platform, "account_id": permit.account_id, "agent_id": permit.agent_id,
            "proposal_id": permit.proposal_id, "operation_digest": permit.operation_digest,
            "execution_id": permit.execution_id, "action": permit.action, "created_at": current.isoformat(),
            "native_permit": _stored_permit(permit)}
        bucket["claims"][reservation_id] = claim
        if await _cas(db, owner, previous, row):
            _recheck_native_dispatch_clock(previous, owner, permit, day, bucket, now)
            return _public_claim(claim)
    _fail("ai_ads_control_busy", 503)


async def enforce_native_dispatch(db, owner, *, platform, proposal_id, operation,
                                  automated=False, phase="dispatch", now=None):
    """Shared hook for an already authorized native callsite.

    Existing native checks must run before the dispatch phase. Only saved
    server execution bindings classify an automated proposal. Caller JSON is
    never accepted as an agent identity or authority. Manual owner proposals
    with no managed-AI binding keep their original native approval semantics.
    """
    if platform not in PLATFORMS or phase not in {"preflight", "dispatch"}:
        _fail("ai_ads_native_hook_invalid")
    current = _now(now)
    row = await _load(db, owner)
    if not row or not (row.get("ever_activated") or row.get("emergency_stopped")):
        return {"required": False}
    matching = [claim for bucket in row.get("days", {}).values() for claim in bucket.get("claims", {}).values()
                if claim.get("platform") == platform and claim.get("proposal_id") == proposal_id]
    automated = automated is True or request_is_ai(owner)
    if platform == "snapchat" and automated is not True:
        with pymongo.timeout(1.5):
            native_binding = await db["mezan_snapchat_ai_proposal_bindings_v1"].find_one(
                {"user_id": owner, "proposal_id": proposal_id}, {"_id": 0, "execution_id": 1})
            origin = await db["mezan_snapchat_campaign_proposals_v1"].find_one(
                {"user_id": owner, "proposal_id": proposal_id, "$or": [
                    {"ai_execution_origin.kind": "campaign_ai"}, {"server_ai_origin": True}]},
                {"_id": 0, "ai_execution_origin": 1})
        automated = native_binding is not None or origin is not None
    if automated is not True and not matching:
        return {"required": False}
    current = _now(now)
    _require_active(row, current)
    if len(matching) != 1:
        _fail("ai_ads_server_execution_binding_required")
    claim = matching[0]
    if claim.get("operation_digest") != native_operation_digest(operation):
        _fail("ai_ads_operation_binding_changed")
    permit = _restore_permit(claim.get("native_permit"))
    _validate_permit(permit, owner, current)
    _grant_for(row, permit, current)
    if claim.get("policy_revision") != row["revision"]:
        _fail("ai_ads_policy_revision_changed")
    if claim.get("day") != current.astimezone(RIYADH).date().isoformat():
        _fail("ai_ads_reservation_day_changed")
    if phase == "preflight":
        if claim.get("state") != "reserved":
            _fail("ai_ads_dispatch_already_claimed")
        return {"required": True, "dispatch_claimed": False, "reservation_id": claim["reservation_id"]}
    return {"required": True, **await require_native_write(db, owner, claim["reservation_id"], permit, now=now)}


def _recheck_native_dispatch_clock(row, owner, permit, day, bucket, now):
    """Recheck time bounds after I/O without changing the reservation state."""
    current = _now(now)
    _validate_permit(permit, owner, current)
    _require_active(row, current)
    _grant_for(row, permit, current)
    if day != current.astimezone(RIYADH).date().isoformat():
        _fail("ai_ads_reservation_day_changed")
    if permit.action not in DEFENSIVE_ACTIONS:
        stamp = _instant(bucket.get("source_as_of"))
        if stamp is None or not timedelta(0) <= current - stamp < timedelta(seconds=90):
            _fail("ai_ads_budget_coverage_incomplete")
    return current


async def require_native_write(db, owner, reservation_id, permit, *, now=None):
    """One-shot final claim; native permission/proposal/floor checks still apply.

    A stop/revoke committed before this CAS wins. A claim acknowledged first may
    finish while its time bounds remain valid. A late clock boundary refuses
    dispatch but retains the claim; no uncertain reservation is refunded.
    """
    current = _now(now)
    _, identity = _validate_permit(permit, owner, current)
    for _ in range(16):
        previous = await _load(db, owner)
        current = _now(now)
        _require_active(previous, current)
        _grant_for(previous, permit, current)
        day, bucket, claim = _find_claim(previous, reservation_id)
        if claim is None:
            _fail("ai_ads_reservation_required")
        if claim["identity_digest"] != identity:
            _fail("ai_ads_operation_binding_changed")
        if claim["policy_revision"] != previous["revision"]:
            _fail("ai_ads_policy_revision_changed")
        if claim["state"] != "reserved":
            _fail("ai_ads_dispatch_already_claimed")
        current = _recheck_native_dispatch_clock(previous, owner, permit, day, bucket, now)
        if permit.action not in DEFENSIVE_ACTIONS:
            accounts = await _current_accounts(db, owner)
            current = _recheck_native_dispatch_clock(previous, owner, permit, day, bucket, now)
            if {tuple(account) for account in bucket.get("source_accounts", [])} != accounts:
                _fail("ai_ads_budget_coverage_incomplete")
            amount_fields = ("actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas")
            if (not isinstance(bucket.get("source_digest"), str)
                    or not _DIGEST.fullmatch(bucket["source_digest"])
                    or any(not isinstance(bucket.get(key), int) or isinstance(bucket[key], bool)
                           or bucket[key] < 0 for key in amount_fields)):
                _fail("ai_ads_budget_coverage_incomplete")
            exposure = sum(bucket[key] for key in amount_fields)
            exposure += sum(value["reserved_halalas"] for value in _active_claims(bucket))
            if exposure > previous["daily_cap_halalas"]:
                _fail("ai_ads_global_cap_exceeded")
        row = deepcopy(previous)
        row["days"][day]["claims"][reservation_id].update(state="dispatch_claimed", dispatch_claimed_at=current.isoformat())
        if await _cas(db, owner, previous, row):
            _recheck_native_dispatch_clock(previous, owner, permit, day, bucket, now)
            return {"native_dispatch_claimed": True, "reservation_id": reservation_id,
                    "operation_digest": permit.operation_digest, "preserve_native_submission_floor": True}
    _fail("ai_ads_control_busy", 503)


async def reconcile_reservation(db, owner, reservation_id, permit, *, outcome,
                                budget_evidence=None, provider_receipt_digest=None,
                                provider_verified_at=None, now=None):
    """Internal native readback only; MCP cannot refund or release commitments."""
    current = _now(now)
    if not isinstance(permit, NativePermit) or permit.owner_id != owner:
        _fail("ai_ads_native_authorization_required")
    identity = _digest(_permit_identity(permit))
    if outcome not in {"unknown", "not_dispatched", "verified_visible_in_budget"}:
        _fail("ai_ads_reconciliation_outcome_invalid", 422)
    observation = await _verified_budget(db, owner, budget_evidence, current) if outcome == "verified_visible_in_budget" else None
    if outcome == "verified_visible_in_budget":
        if (not _DIGEST.fullmatch(str(provider_receipt_digest)) or provider_verified_at is None
                or not _now(provider_verified_at) <= _now(budget_evidence.observed_at) <= current
                or permit.execution_id not in budget_evidence.covered_execution_ids):
            _fail("ai_ads_reconciliation_receipt_required")
    for _ in range(16):
        previous = await _load(db, owner)
        if previous is None:
            _fail("ai_ads_reservation_required")
        day, _, claim = _find_claim(previous, reservation_id)
        if not claim or claim["identity_digest"] != identity:
            _fail("ai_ads_operation_binding_changed")
        if outcome == "not_dispatched" and claim["state"] != "reserved":
            _fail("ai_ads_unknown_outcome_must_not_refund")
        if claim["state"] in {"cancelled_before_dispatch", "reconciled_visible"}:
            return _public_claim(claim)
        row = deepcopy(previous)
        updated = row["days"][day]["claims"][reservation_id]
        updated.update(state={"unknown": "uncertain", "not_dispatched": "cancelled_before_dispatch",
                              "verified_visible_in_budget": "reconciled_visible"}[outcome],
                       reconciled_at=current.isoformat())
        if observation is not None:
            if day != budget_evidence.day:
                _fail("ai_ads_reconciliation_day_changed")
            bucket = row["days"][day]
            _apply_observation(bucket, observation)
            updated["provider_receipt_digest"] = provider_receipt_digest
        if await _cas(db, owner, previous, row):
            return _public_claim(updated)
    _fail("ai_ads_control_busy", 503)


def descriptors(factory):
    if not enabled():
        return []
    result = [factory("mezan_ai_ads_authority_status", "AI advertising delegation status",
        "Read owner-configured grants, emergency stop, shared Riyadh-day reservations and installed native fences. "
        "Missing platform/commitment coverage never grants an increase. This is not a guaranteed provider spending cap."),
        factory("mezan_ai_ads_authority_prepare", "Prepare owner advertising policy review",
        "Save a bounded intent draft for native owner web review. Never activates AI, grants permissions or changes ads. "
        "The connected agent cannot approve its own draft.",
        {"request_id": {"type": "string", "pattern": IDENTIFIER_PATTERN, "minLength": 8, "maxLength": 128},
         "expected_revision": {"type": "integer", "minimum": 0},
         "daily_cap_sar": {"type": "string", "pattern": MONEY_PATTERN, "default": "15000"},
         "expires_at": {"type": "string", "minLength": 20, "maxLength": 80},
         "grants": PolicyDraft.model_json_schema()["properties"]["grants"]},
         ["request_id", "expected_revision", "expires_at"])]
    # Inline references so the public tool schema does not contain dangling $defs.
    result[1]["inputSchema"]["properties"]["grants"] = {"type": "array", "maxItems": 32,
        "items": AgentGrant.model_json_schema()}
    for tool in result:
        scope = READ_SCOPE if tool["name"] in READ_NAMES else DRAFT_SCOPE
        scopes = [os.getenv("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), READ_SCOPE]
        if scope != READ_SCOPE:
            scopes.append(scope)
        security = [{"type": "oauth2", "scopes": scopes}]
        tool["securitySchemes"] = security
        tool["_meta"]["securitySchemes"] = security
        if tool["name"] in DRAFT_NAMES:
            tool["annotations"].update(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    return result


async def invoke_authorized(db, owner, actor_id, name, arguments):
    """Caller authenticates feature/scope/owner binding; no owner mutations."""
    if name not in NAMES or not enabled():
        _fail("ai_ads_tool_unavailable", 404)
    if name in READ_NAMES:
        return await read_status(db, owner)
    return await prepare_policy(db, owner, actor_id, arguments)
