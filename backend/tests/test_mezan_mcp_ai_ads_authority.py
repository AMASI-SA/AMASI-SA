"""Global AI admission tests use only a disposable local Mongo database."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace, coroutine
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from mezan_mcp import ai_ads_authority as authority

NOW = datetime(2026, 12, 26, 14, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def db(monkeypatch):
    uri = os.environ.get("GOOGLE_ADS_TEST_MONGO_URI")
    if not uri:
        pytest.skip("disposable local Mongo replica set not configured")
    assert urlsplit(uri).hostname in {"localhost", "127.0.0.1", "::1"}
    client = AsyncIOMotorClient(uri, tz_aware=True, serverSelectionTimeoutMS=3000)
    database = client["mezan_ai_authority_" + uuid4().hex]
    monkeypatch.setenv("MEZAN_MCP_AI_ADS_AUTHORITY_ENABLED", "true")
    monkeypatch.setattr(authority, "installed_platform_fences", lambda: set(authority.PLATFORMS))
    await database.users.insert_one({"id": "owner", "role": "owner", "is_active": True})
    await database.mezan_integration_accounts_v2.insert_many([
        {"user_id": "owner", "provider": platform + "_ads", "external_account_id": "account",
         "connection_provenance": "api_connection", "connection_status": "connected"}
        for platform in ("snapchat", "google")])
    try:
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


def grant(agent="snap_specialist", platform="snapchat"):
    return {"agent_id": agent, "platforms": [platform], "account_ids": ["account"],
        "allowed_actions": ["launch", "increase_budget", "pause", "reduce_budget"],
        "max_action_commitment_sar": "10000", "max_daily_reserved_sar": "15000",
        "max_actions_per_day": 20, "expires_at": (NOW + timedelta(days=1)).isoformat()}


def budget(spend="1000", **changes):
    return authority.BudgetEvidence(day="2026-12-26", observed_at=NOW,
        expected_accounts=(("snapchat", "account"), ("google", "account")),
        observed_accounts=(("snapchat", "account"), ("google", "account")),
        actual_spend_sar=spend, committed_remaining_sar="1000", reporting_lag_buffer_sar="500",
        complete=True, commitments_complete=True, fx_complete=True,
        source_digest="b" * 64, **changes)


def permit(index="one", amount="1000", platform="snapchat", action="increase_budget"):
    return authority.NativePermit(owner_id="owner", platform=platform, account_id="account",
        agent_id="snap_specialist" if platform == "snapchat" else "google_specialist",
        execution_id="execution-" + index, proposal_id="proposal-" + index,
        operation_digest="a" * 64, action=action, native_authorized=True,
        native_policy_revision=2, native_policy_expires_at=NOW + timedelta(hours=2),
        observed_at=NOW, additional_commitment_native=amount, currency="SAR",
        fx_rate_to_sar="1", fx_source="same_currency_sar", fx_observed_at=NOW)


async def configured(db, grants=None):
    draft = await authority.prepare_policy(db, "owner", "agent-subject",
        {"request_id": "draft-key", "expected_revision": 0, "daily_cap_sar": "15000",
         "expires_at": (NOW + timedelta(days=1)).isoformat(), "grants": grants or [grant()]}, now=NOW)
    return await authority.configure_from_draft(db, "owner", "owner", draft["draft_id"], draft["digest"],
                                               expected_revision=0, now=NOW)


async def activated(db, grants=None):
    result = await configured(db, grants)
    return await authority.activate(db, "owner", "owner", expected_revision=result["revision"],
        configuration_digest=result["configuration_digest"], acknowledgement=authority.FENCE_VERSION,
        budget_evidence=budget(), now=NOW)


def error_code(error):
    return error.value.detail["code"]


@pytest.mark.asyncio
async def test_absent_authority_is_default_off_and_draft_never_grants(db):
    result = await authority.read_status(db, "owner", now=NOW)
    assert result["enabled"] is False
    assert result["hard_spend_cap_guaranteed"] is False
    assert result["today"]["actual_high_water_sar"] is None
    assert result["today"]["exposure_sar"] is None
    await authority.prepare_policy(db, "owner", "agent-subject",
        {"request_id": "agent-prepares-only", "expected_revision": 0, "daily_cap_sar": "15000",
         "expires_at": (NOW + timedelta(days=1)).isoformat(), "grants": [grant()]}, now=NOW)
    assert await db[authority.CONTROLS].count_documents({}) == 0
    assert (await authority.read_status(db, "owner", now=NOW))["enabled"] is False


@pytest.mark.asyncio
async def test_agent_cannot_approve_or_activate_its_draft(db):
    result = await configured(db)
    with pytest.raises(HTTPException) as error:
        await authority.activate(db, "owner", "agent-subject", expected_revision=result["revision"],
            configuration_digest=result["configuration_digest"], acknowledgement=authority.FENCE_VERSION,
            budget_evidence=budget(), now=NOW)
    assert error_code(error) == "ai_ads_owner_ui_required"


@pytest.mark.asyncio
async def test_configuration_is_disabled_until_explicit_activation(db):
    result = await configured(db)
    assert result["enabled"] is False
    assert result["revision"] == 1
    assert not (await authority.read_status(db, "owner", now=NOW))["activation_valid"]


@pytest.mark.asyncio
async def test_activation_requires_all_installed_platform_fences_and_budget_coverage(db, monkeypatch):
    result = await configured(db)
    monkeypatch.setattr(authority, "installed_platform_fences", lambda: set())
    with pytest.raises(HTTPException) as error:
        await authority.activate(db, "owner", "owner", expected_revision=result["revision"],
            configuration_digest=result["configuration_digest"], acknowledgement=authority.FENCE_VERSION,
            budget_evidence=budget(), now=NOW)
    assert error_code(error) == "ai_ads_native_fence_missing"


@pytest.mark.asyncio
async def test_concurrent_distinct_platform_increases_share_one_global_cap(db):
    await activated(db, [grant(), grant("google_specialist", "google")])
    results = await asyncio.gather(
        authority.reserve_native_action(db, "owner", permit("snap", "7000"), budget(), now=NOW),
        authority.reserve_native_action(db, "owner", permit("google", "7000", "google"), budget(), now=NOW),
        return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, HTTPException) for result in results) == 1
    status = await authority.read_status(db, "owner", now=NOW)
    assert status["today"]["reserved_sar"] == 7000
    assert status["today"]["exposure_sar"] == 9500


@pytest.mark.asyncio
async def test_same_execution_retry_reserves_once(db):
    await activated(db)
    results = await asyncio.gather(*[
        authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW) for _ in range(8)])
    assert len({result["reservation_id"] for result in results}) == 1
    assert (await authority.read_status(db, "owner", now=NOW))["today"]["reserved_sar"] == 1000


@pytest.mark.asyncio
async def test_same_execution_changed_operation_cannot_reuse_reservation(db):
    await activated(db)
    await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", replace(permit(), operation_digest="c" * 64), budget(), now=NOW)
    assert error_code(error) == "ai_ads_idempotency_conflict"


@pytest.mark.asyncio
async def test_missing_other_platform_blocks_increase_without_zero_substitution(db):
    await activated(db)
    incomplete = replace(budget(), observed_accounts=(("snapchat", "account"),))
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", permit(), incomplete, now=NOW)
    assert error_code(error) == "ai_ads_budget_coverage_incomplete"
    assert (await authority.read_status(db, "owner", now=NOW))["today"]["reserved_sar"] == 0


@pytest.mark.asyncio
async def test_emergency_stop_wins_before_final_native_claim(db):
    await activated(db)
    claim = await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    stopped = await authority.emergency_stop(db, "owner", "owner", now=NOW)
    assert stopped["emergency_stopped"] is True
    with pytest.raises(HTTPException) as error:
        await authority.require_native_write(db, "owner", claim["reservation_id"], permit(), now=NOW)
    assert error_code(error) == "ai_ads_emergency_stopped"


@pytest.mark.asyncio
async def test_final_native_claim_can_be_acknowledged_only_once(db):
    await activated(db)
    claim = await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    await authority.require_native_write(db, "owner", claim["reservation_id"], permit(), now=NOW)
    with pytest.raises(HTTPException) as error:
        await authority.require_native_write(db, "owner", claim["reservation_id"], permit(), now=NOW)
    assert error_code(error) == "ai_ads_dispatch_already_claimed"


@pytest.mark.asyncio
async def test_unknown_outcome_never_expires_or_refunds(db):
    await activated(db)
    claim = await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    await authority.require_native_write(db, "owner", claim["reservation_id"], permit(), now=NOW)
    result = await authority.reconcile_reservation(db, "owner", claim["reservation_id"], permit(),
                                                 outcome="unknown", now=NOW)
    assert result["state"] == "uncertain"
    assert (await authority.read_status(db, "owner", now=NOW + timedelta(hours=1)))["today"]["reserved_sar"] == 1000


@pytest.mark.asyncio
async def test_stale_native_proof_and_revised_owner_policy_are_rejected(db):
    result = await activated(db)
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", replace(permit(), observed_at=NOW - timedelta(minutes=5)),
                                             budget(), now=NOW)
    assert error_code(error) == "ai_ads_native_proof_stale"
    claim = await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    await authority.revoke(db, "owner", "owner", expected_revision=result["revision"], now=NOW)
    with pytest.raises(HTTPException) as error:
        await authority.require_native_write(db, "owner", claim["reservation_id"], permit(), now=NOW)
    assert error_code(error) == "ai_ads_authority_disabled"


@pytest.mark.asyncio
async def test_native_unapproved_proposal_is_not_authorized_by_global_grant(db):
    await activated(db)
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", replace(permit(), native_authorized=False), budget(), now=NOW)
    assert error_code(error) == "ai_ads_native_authorization_required"


@pytest.mark.asyncio
async def test_missing_financial_snapshot_still_allows_authorized_defensive_reduction(db):
    await activated(db)
    defensive = permit("defensive", "0", action="reduce_budget")
    claim = await authority.reserve_native_action(db, "owner", defensive, None, now=NOW)
    assert claim["reserved_sar"] == 0
    assert claim["state"] == "reserved"


@pytest.mark.asyncio
async def test_fx_amount_is_rounded_up_and_bound_to_native_proof(db):
    await activated(db)
    usd = replace(permit(amount="0.01"), currency="USD", fx_rate_to_sar="3.7544",
                  fx_source="mezan_ad_account_cost_settings_v2")
    claim = await authority.reserve_native_action(db, "owner", usd, budget(), now=NOW)
    assert claim["reserved_sar"] == 0.04


@pytest.mark.asyncio
async def test_new_riyadh_day_cannot_reuse_old_reserved_action(db):
    await activated(db)
    claim = await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    later = datetime(2026, 12, 26, 21, 0, 1, tzinfo=timezone.utc)
    refreshed = replace(permit(), observed_at=later, fx_observed_at=later,
                        native_policy_expires_at=later + timedelta(hours=1))
    with pytest.raises(HTTPException) as error:
        await authority.require_native_write(db, "owner", claim["reservation_id"], refreshed, now=later)
    assert error_code(error) in {"ai_ads_reservation_day_changed", "ai_ads_operation_binding_changed"}


@pytest.mark.asyncio
async def test_public_status_contains_no_provider_tokens_or_customer_data(db):
    await activated(db)
    await db["mezan_google_ads_credentials_v2"].insert_one({"user_id": "owner", "access_token": "DO-NOT-READ"})
    result = await authority.read_status(db, "owner", now=NOW)
    assert "DO-NOT-READ" not in str(result)
    assert result["hard_spend_cap_guaranteed"] is False
    assert result["provider_writes_performed"] == 0


def test_mcp_surface_never_accepts_owner_activation_or_native_permits(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_AI_ADS_AUTHORITY_ENABLED", "true")
    assert authority.NAMES == {"mezan_ai_ads_authority_status", "mezan_ai_ads_authority_prepare"}
    assert not authority.OWNER_NAMES
    assert all("native_permit" not in name for name in authority.NAMES)


@pytest.mark.asyncio
async def test_budget_snapshot_cannot_become_fresh_by_refreshing_native_proposal_only(db):
    await activated(db)
    original = permit()
    claim = await authority.reserve_native_action(db, "owner", original, budget(), now=NOW)
    later = NOW + timedelta(minutes=2)
    refreshed = replace(original, observed_at=later, fx_observed_at=later)
    with pytest.raises(HTTPException) as error:
        await authority.require_native_write(db, "owner", claim["reservation_id"], refreshed, now=later)
    assert error_code(error) == "ai_ads_budget_coverage_incomplete"


@pytest.mark.asyncio
async def test_older_complete_snapshot_cannot_overwrite_newer_commitments(db):
    await activated(db)
    await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    later = NOW + timedelta(seconds=30)
    newer = replace(budget(), observed_at=later, committed_remaining_sar="2000", source_digest="c" * 64)
    await authority.reserve_native_action(db, "owner", replace(permit("newer"), observed_at=later,
        fx_observed_at=later), newer, now=later)
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", replace(permit("older"), observed_at=later,
            fx_observed_at=later), budget(), now=later)
    assert error_code(error) == "ai_ads_budget_revision_changed"
    assert (await authority.read_status(db, "owner", now=later))["today"]["committed_remaining_sar"] == 2000


@pytest.mark.asyncio
async def test_once_activated_feature_switch_off_blocks_ai_instead_of_bypassing_cap(db, monkeypatch):
    await activated(db)
    monkeypatch.setenv("MEZAN_MCP_AI_ADS_AUTHORITY_ENABLED", "false")
    assert await authority.guard_required(db, "owner", automated=True) is True
    assert await authority.guard_required(db, "owner", automated=False) is False
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    assert error_code(error) == "ai_ads_runtime_disabled"


@pytest.mark.asyncio
async def test_verified_receipt_without_exact_execution_budget_coverage_does_not_refund(db):
    await activated(db)
    original = permit()
    claim = await authority.reserve_native_action(db, "owner", original, budget(), now=NOW)
    await authority.require_native_write(db, "owner", claim["reservation_id"], original, now=NOW)
    with pytest.raises(HTTPException) as error:
        await authority.reconcile_reservation(db, "owner", claim["reservation_id"], original,
            outcome="verified_visible_in_budget", budget_evidence=budget(),
            provider_receipt_digest="d" * 64, provider_verified_at=NOW, now=NOW)
    assert error_code(error) == "ai_ads_reconciliation_receipt_required"
    assert (await authority.read_status(db, "owner", now=NOW))["today"]["reserved_sar"] == 1000


@pytest.mark.asyncio
async def test_only_exact_visible_reconciled_execution_releases_reservation(db):
    await activated(db)
    original = permit()
    claim = await authority.reserve_native_action(db, "owner", original, budget(), now=NOW)
    await authority.require_native_write(db, "owner", claim["reservation_id"], original, now=NOW)
    later = NOW + timedelta(seconds=30)
    newer = replace(budget(), observed_at=later, committed_remaining_sar="2000", source_digest="e" * 64,
                    covered_execution_ids=(original.execution_id,))
    await authority.reconcile_reservation(db, "owner", claim["reservation_id"], original,
        outcome="verified_visible_in_budget", budget_evidence=newer,
        provider_receipt_digest="d" * 64, provider_verified_at=NOW, now=later)
    result = await authority.read_status(db, "owner", now=later)
    assert result["today"]["reserved_sar"] == 0
    assert result["today"]["committed_remaining_sar"] == 2000


@pytest.mark.asyncio
async def test_expected_coverage_must_match_actual_connected_account_catalogue(db):
    await activated(db)
    await db.mezan_integration_accounts_v2.insert_one({"user_id": "owner", "provider": "meta_ads",
        "external_account_id": "newly-linked", "connection_provenance": "api_connection", "connection_status": "connected"})
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", permit(), budget(), now=NOW)
    assert error_code(error) == "ai_ads_budget_coverage_incomplete"


@pytest.mark.asyncio
async def test_catalogue_change_after_reservation_blocks_final_native_dispatch(db):
    await activated(db)
    original = permit()
    claim = await authority.reserve_native_action(db, "owner", original, budget(), now=NOW)
    await db.mezan_integration_accounts_v2.update_one({"provider": "google_ads"},
                                                   {"$set": {"connection_status": "disconnected"}})
    with pytest.raises(HTTPException) as error:
        await authority.require_native_write(db, "owner", claim["reservation_id"], original, now=NOW)
    assert error_code(error) == "ai_ads_budget_coverage_incomplete"


@pytest.mark.asyncio
async def test_risk_increase_cannot_use_zero_or_missing_commitment(db):
    await activated(db)
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", permit(amount="0"), budget(), now=NOW)
    assert error_code(error) == "ai_ads_incremental_commitment_required"


async def _clock_boundary_claim(db, boundary):
    """Use the original native-Mongo fixture and real owner/claim APIs."""
    start = (datetime(2026, 12, 26, 20, 59, 59, tzinfo=timezone.utc)
             if boundary == "riyadh_day" else NOW)
    policy_expiry = start + timedelta(seconds=1 if boundary == "owner_policy" else 86400)
    agent_expiry = (start + timedelta(seconds=1)
                    if boundary == "agent_grant" else policy_expiry)
    grants = [{**grant(), "expires_at": agent_expiry.isoformat()}]
    draft = await authority.prepare_policy(db, "owner", "agent-subject", {
        "request_id": "clock-boundary-draft", "expected_revision": 0,
        "daily_cap_sar": "15000", "expires_at": policy_expiry.isoformat(),
        "grants": grants}, now=start)
    configured = await authority.configure_from_draft(
        db, "owner", "owner", draft["draft_id"], draft["digest"],
        expected_revision=0, now=start)
    evidence = replace(budget(), day=start.astimezone(authority.RIYADH).date().isoformat(),
                       observed_at=start - timedelta(seconds=80 if boundary == "budget_stale" else 0))
    await authority.activate(db, "owner", "owner", expected_revision=configured["revision"],
        configuration_digest=configured["configuration_digest"],
        acknowledgement=authority.FENCE_VERSION, budget_evidence=evidence, now=start)
    operation = {"kind": "local-clock-boundary", "action": "increase_budget"}
    value = replace(permit("clock-boundary"), observed_at=start, fx_observed_at=start,
        native_policy_expires_at=start + timedelta(seconds=1 if boundary == "native_policy" else 3600),
        operation_digest=authority.native_operation_digest(operation))
    claim = await authority.reserve_native_action(db, "owner", value, evidence, now=start)
    later = start + timedelta(seconds=11 if boundary == "budget_stale" else 2)
    return start, later, operation, value, claim


def _delay_clock_boundary(monkeypatch, db, start, later, seam):
    """Advance time only after real Mongo I/O, including a real CAS miss."""
    original_clock = authority._now
    clock, fired = [start], [False]
    monkeypatch.setattr(authority, "_now", lambda value=None:
                        original_clock(clock[0] if value is None else value))
    if seam == "load":
        native = authority._load
        calls = 0

        async def delayed_load(*args, **kwargs):
            nonlocal calls
            row = await native(*args, **kwargs)
            calls += 1
            # The first read belongs to the public native hook; the second
            # is the final one-shot dispatch fence's real Mongo read.
            if calls == 2:
                fired[0], clock[0] = True, later
            return row

        monkeypatch.setattr(authority, "_load", delayed_load)
    elif seam == "accounts":
        native = authority._current_accounts

        async def delayed_accounts(*args, **kwargs):
            result = await native(*args, **kwargs)
            if not fired[0]:
                fired[0], clock[0] = True, later
            return result

        monkeypatch.setattr(authority, "_current_accounts", delayed_accounts)
    else:
        native = authority._cas

        async def delayed_cas(data, owner, previous, updated):
            if seam == "cas_retry" and not fired[0]:
                # A concurrent sequence change makes the ORIGINAL Mongo CAS
                # miss. No mocked CAS result or grant/permission is supplied.
                changed = await data[authority.CONTROLS].update_one(
                    {"_id": authority._control_id(owner), "sequence": previous["sequence"]},
                    {"$inc": {"sequence": 1}})
                assert changed.modified_count == 1
                fired[0], clock[0] = True, later
            result = await native(data, owner, previous, updated)
            if seam == "cas_committed" and result and not fired[0]:
                fired[0], clock[0] = True, later
            return result

        monkeypatch.setattr(authority, "_cas", delayed_cas)
    return fired


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", [
    "riyadh_day", "budget_stale", "owner_policy", "agent_grant", "native_policy"])
@pytest.mark.parametrize("seam", ["load", "accounts", "cas_retry", "cas_committed"])
async def test_native_hook_clock_boundary_denies_after_await(db, monkeypatch, boundary, seam):
    start, later, operation, value, claim = await _clock_boundary_claim(db, boundary)
    fired = _delay_clock_boundary(monkeypatch, db, start, later, seam)
    expected = {"riyadh_day": "ai_ads_reservation_day_changed",
                "budget_stale": "ai_ads_budget_coverage_incomplete",
                "owner_policy": "ai_ads_authority_disabled",
                "agent_grant": "ai_ads_agent_grant_missing",
                "native_policy": "ai_ads_native_authorization_expired"}
    # Exercise the production hook with now=None. An explicit entry-time
    # datetime forwarded to its inner fence must not freeze this live clock.
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id=value.proposal_id, operation=operation, automated=True)
    assert error_code(error) == expected[boundary]
    assert fired[0]
    row = await db[authority.CONTROLS].find_one({"_id": authority._control_id("owner")})
    stored = row["days"][claim["day"]]["claims"][claim["reservation_id"]]
    assert stored["state"] == ("dispatch_claimed" if seam == "cas_committed" else "reserved")
    assert stored["reserved_halalas"] > 0  # no refund on a rejected late return


@pytest.mark.asyncio
@pytest.mark.parametrize("seam", ["load", "accounts", "cas_retry", "cas_committed"])
async def test_native_hook_clock_boundary_keeps_explicit_test_time(db, monkeypatch, seam):
    start, later, operation, value, claim = await _clock_boundary_claim(db, "riyadh_day")
    fired = _delay_clock_boundary(monkeypatch, db, start, later, seam)
    result = await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
        proposal_id=value.proposal_id, operation=operation, automated=True, now=start)
    assert fired[0] and result["native_dispatch_claimed"] is True
    row = await db[authority.CONTROLS].find_one({"_id": authority._control_id("owner")})
    assert row["days"][claim["day"]]["claims"][claim["reservation_id"]]["state"] == "dispatch_claimed"


async def _stored_budget_proof_dispatch(db, claim, native_permit, operation, through_hook):
    if through_hook:
        return await authority.enforce_native_dispatch(
            db, "owner", platform=native_permit.platform, proposal_id=native_permit.proposal_id,
            operation=operation, automated=True, now=NOW)
    return await authority.require_native_write(
        db, "owner", claim["reservation_id"], native_permit, now=NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize("through_hook", [False, True], ids=["final-fence", "native-hook"])
@pytest.mark.parametrize("missing_field", [
    "actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas", "source_digest",
])
async def test_stored_budget_proof_missing_field_denies_before_dispatch_cas(db, missing_field, through_hook):
    await activated(db)
    operation = {"kind": "synthetic_native_budget_change", "fixture": "stored-budget-proof"}
    native_permit = replace(permit("stored-proof-" + missing_field),
        operation_digest=authority.native_operation_digest(operation))
    claim = await authority.reserve_native_action(db, "owner", native_permit, budget(), now=NOW)
    day = budget().day
    query = {"_id": authority._control_id("owner"), "user_id": "owner"}
    await db[authority.CONTROLS].update_one(query, {"$unset": {"days." + day + "." + missing_field: ""}})
    before = await db[authority.CONTROLS].find_one(query)
    assert missing_field not in before["days"][day]
    denied = None
    try:
        await _stored_budget_proof_dispatch(db, claim, native_permit, operation, through_hook)
    except HTTPException as error:
        denied = error.detail["code"]
    after = await db[authority.CONTROLS].find_one(query)
    state = after["days"][day]["claims"][claim["reservation_id"]]["state"]
    assert (denied, state, after["sequence"]) == (
        "ai_ads_budget_coverage_incomplete", "reserved", before["sequence"]), (
        "Missing stored native budget evidence must deny before CAS, never substitute zero",
        missing_field, denied, state)


@pytest.mark.asyncio
@pytest.mark.parametrize("through_hook", [False, True], ids=["final-fence", "native-hook"])
@pytest.mark.parametrize("bson_int64", [False, True], ids=["native-int", "native-bson-int64"])
async def test_stored_budget_proof_complete_native_integer_witness_keeps_dispatch(db, through_hook, bson_int64):
    from bson import Int64
    await activated(db)
    operation = {"kind": "synthetic_native_budget_change", "fixture": "stored-budget-proof-control"}
    native_permit = replace(permit("stored-proof-valid"),
        operation_digest=authority.native_operation_digest(operation))
    claim = await authority.reserve_native_action(db, "owner", native_permit, budget(), now=NOW)
    query = {"_id": authority._control_id("owner"), "user_id": "owner"}
    day = budget().day
    before = await db[authority.CONTROLS].find_one(query)
    keys = ("actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas")
    if bson_int64:
        await db[authority.CONTROLS].update_one(query, {"$set": {
            "days." + day + "." + key: Int64(before["days"][day][key]) for key in keys}})
        decoded = await db[authority.CONTROLS].find_one(query)
        assert all(isinstance(decoded["days"][day][key], Int64) for key in keys)
    result = await _stored_budget_proof_dispatch(db, claim, native_permit, operation, through_hook)
    after = await db[authority.CONTROLS].find_one(query)
    assert result["native_dispatch_claimed"] is True
    assert after["days"][day]["claims"][claim["reservation_id"]]["state"] == "dispatch_claimed"
    assert all(after["days"][day][key] == before["days"][day][key] for key in keys)


@pytest.mark.asyncio
async def test_stored_budget_proof_absent_current_evidence_still_blocks_reservation(db):
    await activated(db)
    before = await db[authority.CONTROLS].find_one({"_id": authority._control_id("owner"), "user_id": "owner"})
    with pytest.raises(HTTPException) as error:
        await authority.reserve_native_action(db, "owner", permit("stored-proof-none"), None, now=NOW)
    assert error_code(error) == "ai_ads_budget_coverage_incomplete"
    after = await db[authority.CONTROLS].find_one({"_id": authority._control_id("owner"), "user_id": "owner"})
    assert before == after


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_field", [
    "actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas", "source_digest",
])
@pytest.mark.parametrize("seam", ["load", "accounts", "cas_retry", "cas_committed"])
async def test_combined_missing_witness_and_clock_boundary_preserve_reserved_claim(
        db, monkeypatch, missing_field, seam):
    start, later, operation, value, claim = await _clock_boundary_claim(db, "native_policy")
    query = {"_id": authority._control_id("owner"), "user_id": "owner"}
    day = claim["day"]
    changed = await db[authority.CONTROLS].update_one(
        query, {"$unset": {"days." + day + "." + missing_field: ""}})
    assert changed.modified_count == 1
    before = await db[authority.CONTROLS].find_one(query)
    original = before["days"][day]["claims"][claim["reservation_id"]]
    fired = _delay_clock_boundary(monkeypatch, db, start, later, seam)
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id=value.proposal_id, operation=operation, automated=True)
    # Read/account awaits expire first. A malformed witness refuses before
    # either CAS seam is entered, so those seams must not advance time/state.
    expired = seam in {"load", "accounts"}
    assert error_code(error) == ("ai_ads_native_authorization_expired" if expired
                                 else "ai_ads_budget_coverage_incomplete")
    assert fired[0] is expired
    after = await db[authority.CONTROLS].find_one(query)
    stored = after["days"][day]["claims"][claim["reservation_id"]]
    assert after["sequence"] == before["sequence"]
    assert missing_field not in after["days"][day]
    assert stored == original and stored["state"] == "reserved"
    assert stored["reserved_halalas"] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_field", [
    "actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas", "source_digest",
])
async def test_combined_expiry_after_real_cas_and_concurrent_witness_loss_retains_uncertainty(
        db, monkeypatch, missing_field):
    from bson import Int64
    start, later, operation, value, claim = await _clock_boundary_claim(db, "native_policy")
    query = {"_id": authority._control_id("owner"), "user_id": "owner"}
    day = claim["day"]
    keys = ("actual_high_water_halalas", "committed_remaining_halalas", "lag_buffer_halalas")
    initial = await db[authority.CONTROLS].find_one(query)
    await db[authority.CONTROLS].update_one(query, {"$set": {
        "days." + day + "." + key: Int64(initial["days"][day][key]) for key in keys}})
    before = await db[authority.CONTROLS].find_one(query)
    assert all(isinstance(before["days"][day][key], Int64) for key in keys)
    original_clock, native_cas = authority._now, authority._cas
    clock, committed = [start], [False]
    monkeypatch.setattr(authority, "_now", lambda current=None:
                        original_clock(clock[0] if current is None else current))

    async def delayed_cas(data, owner, previous, updated):
        result = await native_cas(data, owner, previous, updated)
        if result and not committed[0]:
            # The genuine CAS accepted a complete Int64 witness. Inject a
            # subsequent concurrent loss, then cross the native expiry.
            changed = await data[authority.CONTROLS].update_one(
                {**query, "sequence": before["sequence"] + 1,
                 "days." + day + ".claims." + claim["reservation_id"] + ".state": "dispatch_claimed"},
                {"$unset": {"days." + day + "." + missing_field: ""}})
            assert changed.modified_count == 1
            committed[0], clock[0] = True, later
        return result

    monkeypatch.setattr(authority, "_cas", delayed_cas)
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id=value.proposal_id, operation=operation, automated=True)
    assert committed[0] and error_code(error) == "ai_ads_native_authorization_expired"
    after = await db[authority.CONTROLS].find_one(query)
    stored = after["days"][day]["claims"][claim["reservation_id"]]
    assert after["sequence"] == before["sequence"] + 1  # the one genuine claim CAS
    assert stored["state"] == "dispatch_claimed"
    assert stored["reserved_halalas"] == before["days"][day]["claims"][claim["reservation_id"]]["reserved_halalas"] > 0
    assert missing_field not in after["days"][day]
    for key in keys:
        if key != missing_field:
            assert after["days"][day][key] == before["days"][day][key]
            assert isinstance(after["days"][day][key], Int64)


@pytest.mark.asyncio
async def test_combined_complete_witness_cas_miss_then_expiry_never_claims_or_refunds(db, monkeypatch):
    start, later, operation, value, claim = await _clock_boundary_claim(db, "native_policy")
    query = {"_id": authority._control_id("owner"), "user_id": "owner"}
    before = await db[authority.CONTROLS].find_one(query)
    fired = _delay_clock_boundary(monkeypatch, db, start, later, "cas_retry")
    with pytest.raises(HTTPException) as error:
        await authority.enforce_native_dispatch(db, "owner", platform="snapchat",
            proposal_id=value.proposal_id, operation=operation, automated=True)
    assert fired[0] and error_code(error) == "ai_ads_native_authorization_expired"
    after = await db[authority.CONTROLS].find_one(query)
    # The sole sequence increment was the injected concurrent writer which
    # caused a genuine CAS miss, rather than a successful native claim.
    assert after["sequence"] == before["sequence"] + 1
    stored = after["days"][claim["day"]]["claims"][claim["reservation_id"]]
    assert stored == before["days"][claim["day"]]["claims"][claim["reservation_id"]]
    assert stored["state"] == "reserved" and stored["reserved_halalas"] > 0


@coroutine
def _reservation_protocol_pause():
    """A deterministic suspension, without an event loop or network client."""
    yield None


def _finish_reservation_protocol(awaitable):
    iterator = awaitable.__await__()
    for _ in range(100):
        try:
            assert iterator.send(None) is None
        except StopIteration as result:
            return result.value
    iterator.close()
    raise AssertionError("reservation protocol coroutine did not finish")


class _ReservationClockProtocol:
    """Storage boundary double, not native Mongo/CAS or owner activation proof.

    Real reserve/_verified_budget/_load/_cas functions run against this tiny
    find/replace protocol. No budget, expiry or reservation logic is duplicated.
    """
    def __init__(self, start, later, seam):
        self.clock, self.later, self.seam = start, later, seam
        self.fired = False
        self.replacements = 0
        self.matched = 0
        self.row = {**authority._base("owner"), "_id": authority._control_id("owner"),
            "revision": 1, "enabled": True, "ever_activated": True,
            "activation_version": authority.FENCE_VERSION, "activation_revision": 1,
            "activated_by": "owner", "activated_at": start.isoformat(),
            "expires_at": (start + timedelta(hours=1)).isoformat(),
            "grants": {"snap_specialist": {**grant(),
                "expires_at": (start + timedelta(hours=1)).isoformat()}}}

    def __getitem__(self, collection):
        assert collection in {authority.CONTROLS, "mezan_integration_accounts_v2"}
        return self

    def _advance(self, seam):
        if self.seam == seam and not self.fired:
            self.fired, self.clock = True, self.later

    async def find_one(self, query, projection):
        assert query == {"_id": authority._control_id("owner"), "user_id": "owner"}
        result = {k: deepcopy(v) for k, v in self.row.items() if projection.get(k) != 0}
        await _reservation_protocol_pause()
        self._advance("load")
        return result

    def find(self, query, projection):
        assert query["user_id"] == "owner" and query["connection_provenance"] == "api_connection"
        return self

    def limit(self, limit):
        assert limit == 201
        return self

    async def to_list(self, length):
        assert length == 201
        await _reservation_protocol_pause()
        self._advance("accounts")
        return [{"provider": p + "_ads", "external_account_id": "account",
                 "connection_status": "connected"} for p in ("snapchat", "google")]

    async def replace_one(self, query, value):
        self.replacements += 1
        await _reservation_protocol_pause()
        if self.seam == "cas_retry" and not self.fired:
            self.row["sequence"] += 1  # simulated concurrent storage writer
            self._advance("cas_retry")
        matched = all(self.row.get(k) == v for k, v in query.items())
        if matched:
            self.row = deepcopy(value)
            self.matched += 1
            self._advance("cas_committed")
        return SimpleNamespace(matched_count=int(matched))

    def claims(self):
        return [c for b in self.row["days"].values() for c in b.get("claims", {}).values()]


def _reservation_clock_protocol(monkeypatch, boundary, seam):
    start = NOW if boundary == "budget_stale" else NOW.replace(hour=20, minute=59, second=59)
    later = start + timedelta(seconds=11 if boundary == "budget_stale" else 2)
    store = _ReservationClockProtocol(start, later, seam)
    native_clock = authority._now
    monkeypatch.setattr(authority, "_now", lambda value=None:
                        native_clock(store.clock if value is None else value))
    monkeypatch.setattr(authority, "enabled", lambda: True)
    monkeypatch.setattr(authority, "installed_platform_fences", lambda: set(authority.PLATFORMS))
    value = replace(permit(), observed_at=start, fx_observed_at=start,
                    native_policy_expires_at=start + timedelta(hours=1))
    evidence = replace(budget(), day=start.astimezone(authority.RIYADH).date().isoformat(),
                       observed_at=start - timedelta(seconds=80) if boundary == "budget_stale" else start)
    return store, start, value, evidence


@pytest.mark.parametrize("boundary", ["budget_stale", "riyadh_day"])
@pytest.mark.parametrize("seam", ["accounts", "load", "cas_retry", "cas_committed"])
def test_reservation_clock_protocol_denies_late_admission(monkeypatch, boundary, seam):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, boundary, seam)
    with pytest.raises(HTTPException) as error:
        _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, evidence))
    assert store.fired
    assert error_code(error) == ("ai_ads_budget_coverage_incomplete" if boundary == "budget_stale"
                                 else "ai_ads_reservation_day_changed")
    claims = store.claims()
    if seam == "cas_committed":
        assert len(claims) == store.matched == 1
        assert claims[0]["state"] == "reserved" and claims[0]["reserved_halalas"] == 100000
        assert claims[0]["day"] == evidence.day  # never refunded or rebased
    else:
        assert claims == [] and store.matched == 0


@pytest.mark.parametrize("seam", ["accounts", "load", "cas_retry", "cas_committed"])
def test_reservation_clock_protocol_preserves_explicit_time(monkeypatch, seam):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, "riyadh_day", seam)
    result = _finish_reservation_protocol(
        authority.reserve_native_action(store, "owner", value, evidence, now=start))
    assert store.fired and result["state"] == "reserved"
    assert len(store.claims()) == store.matched == 1
    assert store.claims()[0]["day"] == evidence.day


@pytest.mark.parametrize("boundary", ["budget_stale", "riyadh_day"])
@pytest.mark.parametrize("seam", ["accounts", "cas_retry", "cas_committed"])
def test_reservation_clock_protocol_denies_late_reserved_refresh(monkeypatch, boundary, seam):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, boundary, None)
    first = _finish_reservation_protocol(
        authority.reserve_native_action(store, "owner", value, evidence, now=start))
    original = deepcopy(store.claims()[0])
    store.seam = seam
    with pytest.raises(HTTPException) as error:
        _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, evidence))
    assert store.fired
    assert error_code(error) == ("ai_ads_budget_coverage_incomplete" if boundary == "budget_stale"
                                 else "ai_ads_reservation_day_changed")
    assert store.claims() == [original]  # no refund, second reservation or dispatch
    assert first["reservation_id"] == original["reservation_id"]


def test_reservation_clock_protocol_same_execution_and_terminal_replay_stay_read_only(monkeypatch):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, "budget_stale", None)
    first = _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, evidence))
    repeated = _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, evidence))
    assert first["reservation_id"] == repeated["reservation_id"] and repeated["idempotent_replay"]
    assert len(store.claims()) == 1
    day = evidence.day
    store.row["days"][day]["claims"][first["reservation_id"]]["state"] = "uncertain"
    before, writes = deepcopy(store.row), store.replacements
    result = _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, evidence))
    assert result["state"] == "uncertain" and result["idempotent_replay"]
    assert store.row == before and store.replacements == writes


def test_reservation_clock_protocol_missing_evidence_still_denies(monkeypatch):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, "budget_stale", None)
    with pytest.raises(HTTPException) as error:
        _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, None))
    assert error_code(error) == "ai_ads_budget_coverage_incomplete"
    assert store.claims() == [] and store.replacements == 0


@pytest.mark.parametrize("action", ["pause", "reduce_budget"])
def test_reservation_clock_protocol_defensive_zero_needs_no_budget(monkeypatch, action):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, "budget_stale", "load")
    value = replace(value, action=action, additional_commitment_native="0")
    result = _finish_reservation_protocol(authority.reserve_native_action(store, "owner", value, None))
    assert store.fired and result["state"] == "reserved"
    assert store.claims()[0]["reserved_halalas"] == 0
    assert "source_as_of" not in store.row["days"][evidence.day]


def test_reservation_clock_protocol_existing_shared_cap_is_not_per_agent(monkeypatch):
    store, start, value, evidence = _reservation_clock_protocol(monkeypatch, "budget_stale", None)
    store.row["grants"]["google_specialist"] = {
        **grant("google_specialist", "google"), "expires_at": (start + timedelta(hours=1)).isoformat()}
    first = replace(value, additional_commitment_native="7000")
    second = replace(permit("second", "7000", "google"), observed_at=start,
                     fx_observed_at=start, native_policy_expires_at=start + timedelta(hours=1))
    _finish_reservation_protocol(authority.reserve_native_action(store, "owner", first, evidence))
    with pytest.raises(HTTPException) as error:
        _finish_reservation_protocol(authority.reserve_native_action(store, "owner", second, evidence))
    assert error_code(error) == "ai_ads_global_cap_exceeded"
    assert len(store.claims()) == store.matched == 1
    assert store.claims()[0]["reserved_halalas"] == 700000
