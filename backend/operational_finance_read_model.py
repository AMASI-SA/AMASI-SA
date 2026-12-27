"""Disposable ready balances derived AFTER committed operational revisions.

Only existing disposable read collections may be written. Polling observes
committed state without delaying a financial writer. MCP never queues/builds.
The runner lives in the existing background process, not the web request loop.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time
import uuid

from fastapi import HTTPException

COLLECTION = "operational_finance_read_models_v1"
SCHEMA = "operational-ready-balances-v1"
POLL_SECONDS = 15
MIN_BUILD_INTERVAL_SECONDS = 60
LEASE_SECONDS = 45
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
MAX_PARTIES = 20000
MIN_FREE_MEMORY_BYTES = 256 * 1024 * 1024
MAX_RSS_GROWTH_BYTES = 128 * 1024 * 1024
MAX_BUILD_CPU_SECONDS = 3
PARTY_NUMBERS = frozenset("opening expected_receivable expected_payable confirmed_receivable confirmed_payable settled actual outstanding_receivable outstanding_payable custody_funded custody_spent custody_returned custody_remaining custody_adjustments expense_paid owner_withdrawals ad_wallet_spent ad_wallet_balance ad_payable customer_refunds_manual_debited known_outstanding_receivable known_outstanding_payable confirmed_orders delivered_orders paid_orders pending_orders".split())
SUMMARY_NUMBERS = frozenset("actual_liquidity receivable payable expected_receivable expected_payable confirmed settled outstanding custody_remaining operating_expenses_paid owner_withdrawals".split())
CHARGE_OUTCOME_SCHEMA = "native-charge-outcome-v1"
CHARGE_RECOVERY_SCHEMA = "native-charge-recovery-v1"
CHARGE_RECOVERY_MAX_ADMISSIONS = 3
CHARGE_OUTCOMES = frozenset({"running", "updated", "current", "newer_generation", "not_captured",
    "native_charge_export_not_captured", "native_charge_export_disabled", "native_charge_export_release_changed",
    "native_charge_export_owner_changed", "native_charge_export_source_changed",
    "native_charge_export_native_report_not_current", "native_charge_export_ordinary_job_not_ready",
    "native_charge_export_source_capacity", "native_charge_export_order_capacity",
    "native_charge_export_fee_work_capacity", "native_charge_export_cpu_capacity",
    "native_charge_export_page_capacity", "native_charge_export_value_invalid",
    "native_charge_export_generation_conflict", "native_charge_export_unavailable", "native_charge_export_timeout"})
CHARGE_PERMANENT = frozenset({"not_captured", "native_charge_export_not_captured", "newer_generation",
    "native_charge_export_source_capacity", "native_charge_export_order_capacity",
    "native_charge_export_fee_work_capacity", "native_charge_export_cpu_capacity",
    "native_charge_export_page_capacity", "native_charge_export_value_invalid",
    "native_charge_export_generation_conflict"})


def enabled():
    return os.environ.get("MEZAN_FINANCE_READ_MODEL_ENABLED", "").lower() == "true"


def configured_identity():
    """Internal service identity from the approved deployment mapping only.

    This is not JWT authentication or a caller-supplied owner. The ordinary
    finance authorization revalidates the complete mapping and live owner.
    """
    from mezan_mcp.security import Principal
    from mezan_mcp import finance_read as reads
    raw = os.environ.get("MEZAN_MCP_FINANCE_OWNER_BINDING", "")
    try:
        if not raw or len(raw) > 4096:
            raise ValueError()
        binding = json.loads(raw)
        return Principal(binding["subject"], binding["tenant_id"], frozenset({
            os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), reads.SCOPE}))
    except (TypeError, ValueError, KeyError):
        reads.fail("owner_binding_required", 403)


def build_snapshot(state, owner):
    """Reuse the native pure report; never reconcile/refresh its source state."""
    from mezan_mcp.finance_read import fail
    from operational_balance_completeness import annotate_report_coverage
    from operational_balance_service import report
    from operational_financial_position_state import _report_state

    if state.get("status") != "active":
        fail("source_not_active")
    # logical_state already verified the complete history. Reuse the native
    # report-only view so report() does not duplicate audit/idempotency history.
    result = annotate_report_coverage(report(_report_state(state, owner), provider_balances_sar=True,
                                            provider_balances_net=True, ad_balances_sar=True))
    return build_snapshot_from_report(result,owner)


def build_snapshot_from_report(result,owner):
    """Project an already completed canonical report; no ledger interpretation.

    Both the ordinary bounded producer and the native demand-report child
    use this exact export, keeping every balance/coverage/rounding rule in
    the existing canonical report and avoiding a second aggregate read.
    """
    from bson import BSON
    from mezan_mcp.finance_projection import alias,numeric,ENUM_VALUES
    from mezan_mcp.finance_read import fail
    from operational_financial_activity_runtime import preparation_checkpoint
    if result.get('status')!='active':
        fail('source_not_active')
    parties = result.get("parties", [])
    if len(parties) > MAX_PARTIES:
        fail("snapshot_capacity", 503)
    exported = []
    for party in parties:
        preparation_checkpoint()
        kind, currency = party.get("party_type"), party.get("currency")
        if kind not in ENUM_VALUES or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            fail("snapshot_schema_incomplete", 503)
        row = {"party_type": kind, "party_id_ref": alias(owner, party["party_id"]), "currency": currency}
        for field in PARTY_NUMBERS & party.keys():
            value = party[field]
            if value is not None and numeric(value) is None:
                fail("snapshot_schema_incomplete", 503)
            row[field] = numeric(value) if value is not None else None
        row["data_complete"] = party.get("complete") if type(party.get("complete")) is bool else None
        exported.append(row)
    summaries = []
    for currency, values in sorted(result.get("known_summaries", result["summaries"]).items()):
        if not re.fullmatch(r"[A-Z]{3}", currency):
            fail("snapshot_schema_incomplete", 503)
        row = {"currency": currency}
        for field in SUMMARY_NUMBERS & values.keys():
            value = values[field]
            if value is not None and numeric(value) is None:
                fail("snapshot_schema_incomplete", 503)
            row[field] = numeric(value) if value is not None else None
        summaries.append(row)
    stamp = result.get("as_of")
    if stamp is not None:
        try:
            stamp = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).isoformat()
        except ValueError:
            fail("snapshot_schema_incomplete", 503)
    # Complete means complete as of SAVED evidence, never a provider-live claim.
    issues = result.get("issues", [])
    payload = {"source_as_of": stamp, "data_complete": bool(stamp) and not issues
               and all(p.get("complete") is not False for p in parties),
               "source_issue_count": len(issues), "parties": exported, "summaries": summaries,
               "counts": {"parties": len(exported), "summaries": len(summaries)},
               "basis": "native_report_of_committed_saved_state",
               "inventory_included": False}
    if len(BSON.encode(payload)) > MAX_DOCUMENT_BYTES:
        fail("snapshot_capacity", 503)
    payload["content_sha256"] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
                                                         allow_nan=False).encode()).hexdigest()
    return payload


def live_claim(owner, token):
    return {"_id": owner, "owner_id": owner, "build_token": token,
            "$expr": {"$gt": ["$lease_until", "$$NOW"]}}


async def claim(db, owner, revision, token, *, collection=COLLECTION, interval=MIN_BUILD_INTERVAL_SECONDS):
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    query = {"_id": owner, "owner_id": owner}
    eligible = {"$and": [
        {"$lte": [{"$ifNull": ["$lease_until", "$$NOW"]}, "$$NOW"]},
        {"$lte": [{"$ifNull": ["$retry_after", "$$NOW"]}, "$$NOW"]}]}
    try:
        row = await db[collection].find_one_and_update(query, [{"$replaceWith": {"$cond": [eligible, {"$mergeObjects": ["$$ROOT", {
            "owner_id": {"$literal": owner}, "build_token": {"$literal": token},
            "lease_until": {"$add": ["$$NOW", LEASE_SECONDS * 1000]},
            "attempted_revision": revision, "update_state": "building",
            "attempted_at": "$$NOW", "last_error_code": None,
            "retry_after": {"$add": ["$$NOW", interval * 1000]},
        }]}, "$$ROOT"]}}], upsert=True, return_document=ReturnDocument.AFTER, projection={"_id": 1, "build_token": 1})
        return row is not None and row.get("build_token") == token
    except DuplicateKeyError:
        return False


def resource_sample():
    """Optional copy work defers at WARNING, before normal heavy-work refusal."""
    from mezan_mcp.finance_read import fail
    from resource_governor import governor
    decision, sample = governor.peek()
    if sample.max_bytes is None or sample.current_bytes is None:
        fail("resource_budget_unavailable", 503)
    if decision != "normal" or sample.max_bytes - sample.current_bytes < MIN_FREE_MEMORY_BYTES:
        fail("resource_pressure", 503)
    return sample.process_rss_bytes or 0


async def limited_build(operation):
    """Cooperative budget, with joined cancellation of decoder/report threads."""
    from mezan_mcp.finance_read import fail
    from operational_financial_activity_runtime import (join_task,preparation_cpu_scope,account_preparation_cpu)
    baseline = resource_sample()
    started = time.monotonic()
    peak = baseline
    with preparation_cpu_scope() as cpu:
        task = asyncio.create_task(account_preparation_cpu(operation(),cpu))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=.25)
                peak = max(peak, resource_sample())
                if peak - baseline > MAX_RSS_GROWTH_BYTES:
                    fail("resource_pressure", 503)
                if cpu.seconds > MAX_BUILD_CPU_SECONDS:
                    fail("cpu_budget_exceeded", 503)
            result = task.result()
            if cpu.seconds > MAX_BUILD_CPU_SECONDS:
                fail("cpu_budget_exceeded",503)
            return result, {"build_duration_ms": round((time.monotonic() - started) * 1000),
                            "build_cpu_ms": round(cpu.seconds * 1000),
                            "sampled_peak_rss_growth_bytes": max(0, peak - baseline)}
        finally:
            if not task.done():
                task.cancel()
                try:
                    await join_task(task)
                except (asyncio.CancelledError, Exception):
                    pass


async def build_once(db):
    """One background attempt. Original financial failures are never affected."""
    from mezan_mcp import finance_read as reads
    from operational_financial_activity_runtime import prepare_in_thread
    import pymongo
    if not enabled():
        return "disabled"
    identity = configured_identity()
    deadline = time.monotonic() + reads.MAX_SECONDS
    owner = await reads.authorize(db, identity, deadline=deadline)
    release = reads.release_identity()
    source = await reads.bounded_read(db[reads.STATES], {"_id": owner, "owner_id": owner},
                                     {"revision": 1}, deadline=deadline)
    if source is None:
        return "source_missing"
    revision = source.get("revision")
    if type(revision) is not int or revision < 0:
        reads.fail("state_invalid", 503)
    previous = await reads.bounded_read(db[COLLECTION], {"_id": owner, "owner_id": owner},
        {"ready_revision": 1, "producer_release_id": 1, "schema": 1,
         "attempted_revision":1,"capacity_diagnosis_release_id":1,"last_capacity":1}, deadline=deadline)
    if previous and previous.get("ready_revision") == revision and previous.get("schema") == SCHEMA and previous.get("producer_release_id") == release["release_id"]:
        return "current"
    capacity=reads.safe_capacity({'capacity':previous.get('last_capacity')}) if previous else None
    if (capacity and capacity['reason'] in {'paged_root_bytes','paged_leaf_count'}
            and previous.get('attempted_revision')==revision
            and previous.get('capacity_diagnosis_release_id')==release['release_id']):
        # The same immutable revision cannot shrink between attempts. The
        # existing isolated native report worker can export its completed
        # result without another full-state decode or accounting calculation.
        return 'awaiting_native_report'
    token = uuid.uuid4().hex
    with pymongo.timeout(5):
        if not await claim(db, owner, revision, token):
            return "busy"
    try:
        async def prepare():
            async with reads.consistent_state(db, identity, revision) as (state, checked_owner, checked_release):
                snapshot = await prepare_in_thread(build_snapshot, state, checked_owner)
            return snapshot, checked_release
        (snapshot, checked_release), metrics = await limited_build(prepare)
        # The final source/identity fence completed. A later source revision is
        # allowed to commit; MCP will mark this tagged copy stale immediately.
        if not enabled():
            reads.fail("snapshot_disabled", 403)
        await reads.authorize(db, identity, deadline=time.monotonic() + 5)
        with pymongo.timeout(5):
            changed = await db[COLLECTION].update_one(live_claim(owner, token), [{"$set": {
                "schema": SCHEMA, "snapshot": {"$literal": snapshot},
                "ready_revision": revision, "producer_release_id": checked_release["release_id"],
                "producer_source_sha": checked_release["source_git_sha"],
                "updated_at": "$$NOW", "update_state": "ready", "last_error_code": None,
                "last_capacity": None, "last_capacity_report_roots": None, "last_report_groups": None,
                "capacity_diagnosis_release_id": None,
                "lease_until": "$$NOW", "build_metrics": {"$literal": metrics},
            }}, {"$unset": ["build_token", "native_report_generation", "native_export_basis"]}])
        return "updated" if changed.matched_count == 1 else "claim_lost"
    except Exception as exc:
        code = exc.detail.get("code") if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else None
        if not isinstance(code, str) or not re.fullmatch(r"finance_mcp_[a-z_]+|operational_audit_archive_invalid", code):
            code = "finance_mcp_snapshot_build_failed"
        deferred = code in {"finance_mcp_resource_pressure", "finance_mcp_resource_budget_unavailable", "finance_mcp_cpu_budget_exceeded"}
        with pymongo.timeout(5):
            await db[COLLECTION].update_one(live_claim(owner, token), [{"$set": {
                "update_state": "deferred" if deferred else "failed", "last_error_code": {"$literal": code},
                "failed_at": "$$NOW", "lease_until": "$$NOW",
                "last_capacity": {"$literal": reads.safe_capacity(exc.detail) if isinstance(exc, HTTPException) else None},
                "last_capacity_report_roots": {"$literal": reads.safe_report_roots(exc.detail) if isinstance(exc, HTTPException) else None},
                "last_report_groups": {"$literal": reads.safe_grouped_sizes(exc.detail.get("report_groups"), reads.safe_report_roots(exc.detail)) if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else None},
                "capacity_diagnosis_release_id": {"$literal": release["release_id"]},
            }}, {"$unset": "build_token"}])
        return "deferred" if deferred else "failed"


def _charge_when(value):
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _charge_scope(revision, release):
    return {"revision": revision, "source_git_sha": release["source_git_sha"], "release_id": release["release_id"]}


def _charge_finance_query(owner, source, release, generation):
    return {"_id": owner, "owner_id": owner, "schema": SCHEMA, "ready_revision": source["revision"],
        "producer_source_sha": release["source_git_sha"], "producer_release_id": release["release_id"],
        "native_report_generation": generation, "native_export_basis": "completed_canonical_native_report"}


def charge_publication_status(row, revision, release, generation):
    """Saved outcome metadata only; no cache query, queue or fee certification."""
    result = {"status": "unknown", "outcome": None, "generation": generation, "job_id": None,
        "source_revision": revision, "producer_source_sha": None, "producer_release_id": None,
        "attempted_at": None, "completed_at": None, "recovery_attempts": None,
        "recovery_max_admissions": CHARGE_RECOVERY_MAX_ADMISSIONS, "recovery_retry_after": None,
        "recovery_exhausted": None, "proof_scope": "saved_publication_only_not_payment_shipping_completeness"}
    if not generation:
        return result
    value = row.get("native_charge_export")
    if (isinstance(value, dict) and value.get("schema") == CHARGE_OUTCOME_SCHEMA
            and value.get("source_revision") == revision and type(value.get("source_revision")) is int
            and value.get("generation") == generation
            and value.get("producer_source_sha") == release["source_git_sha"]
            and value.get("producer_release_id") == release["release_id"]
            and isinstance(value.get("job_id"), str) and re.fullmatch(r"[a-f0-9]{64}", value["job_id"])
            and isinstance(value.get("outcome"), str) and value["outcome"] in CHARGE_OUTCOMES):
        outcome = value["outcome"]
        until = _charge_when(value.get("until"))
        if outcome == "running":
            # A malformed phase cannot suspend recovery indefinitely or be
            # presented as a trusted in-flight publication.
            outcome = (None if until is None else "native_charge_export_timeout"
                if until <= datetime.now(timezone.utc) else "running")
        if outcome is None:
            value = {}
        else:
            result.update(outcome=outcome, job_id=value["job_id"], producer_source_sha=release["source_git_sha"],
                producer_release_id=release["release_id"],
                status="ready" if outcome in {"updated", "current"} else "running" if outcome == "running"
                    else "blocked" if outcome in CHARGE_PERMANENT else "failed")
        for key in ("attempted_at", "completed_at"):
            stamp = _charge_when(value.get(key))
            result[key] = stamp.isoformat() if stamp else None
    control = row.get("native_charge_recovery")
    if control is None and "native_charge_recovery" not in row:
        result.update(recovery_attempts=0, recovery_exhausted=False)
    elif (isinstance(control, dict) and control.get("schema") == CHARGE_RECOVERY_SCHEMA
            and isinstance(control.get("scope"), dict) and type(control["scope"].get("revision")) is int
            and control.get("scope") == _charge_scope(revision, release)
            and type(control.get("attempts")) is int and 0 <= control["attempts"] <= CHARGE_RECOVERY_MAX_ADMISSIONS):
        result.update(recovery_attempts=control["attempts"],
                      recovery_exhausted=control["attempts"] >= CHARGE_RECOVERY_MAX_ADMISSIONS)
        stamp = _charge_when(control.get("next_attempt_at"))
        result["recovery_retry_after"] = stamp.isoformat() if stamp else None
    return result


async def _record_charge_outcome(db, capture, outcome, *, deadline):
    """CAS metadata against the actual completed native source/G/job context."""
    from operational_order_charge_export import guard_completed_native_report
    from mezan_ai_team_runtime import transaction
    if outcome not in CHARGE_OUTCOMES or capture is None or capture.job_id is None:
        return False
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    query = _charge_finance_query(capture.owner, capture.source, capture.release, capture.generation)
    if outcome == "running":
        query["$or"] = [{"native_charge_export.generation": {"$ne": capture.generation}},
                         {"native_charge_export.job_id": {"$ne": capture.job_id}}]
        value = {"schema": CHARGE_OUTCOME_SCHEMA, "source_revision": capture.source["revision"],
            "producer_source_sha": capture.release["source_git_sha"], "producer_release_id": capture.release["release_id"],
            "generation": capture.generation, "job_id": capture.job_id, "job_started_at": capture.started_at,
            "outcome": "running", "attempted_at": "$$NOW", "completed_at": None,
            "until": {"$add": ["$$NOW", max(1, int(remaining * 1000))]}}
        update = [{"$set": {"native_charge_export": value}}]
    else:
        query.update({"native_charge_export.generation": capture.generation,
                      "native_charge_export.job_id": capture.job_id, "native_charge_export.outcome": "running"})
        update = [{"$set": {"native_charge_export.outcome": {"$literal": outcome},
                             "native_charge_export.completed_at": "$$NOW"}}]

    async def record(session):
        await guard_completed_native_report(db, capture, capture.principal, session=session)
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            return False
        if outcome == "running":
            value["until"] = {"$add": ["$$NOW", remaining_ms]}
        changed = await db[COLLECTION].update_one(query, update, session=session)
        await guard_completed_native_report(db, capture, capture.principal)
        return changed.matched_count == 1
    return await transaction(db, record)


async def publish_native_charge_outcome(db, capture, *, deadline):
    """Reuse only the original post-ready time. Failures never downgrade balances."""
    from contextlib import suppress
    from operational_order_charge_export import publish_capture
    if capture is None:
        return
    with suppress(Exception):
        await _record_charge_outcome(db, capture, "running", deadline=deadline)
    try:
        outcome = await publish_capture(db, capture.order_charges, principal=capture.principal)
        if not isinstance(outcome, str) or outcome not in CHARGE_OUTCOMES - {"running"}:
            outcome = "native_charge_export_unavailable"
    except Exception:
        outcome = "native_charge_export_unavailable"
    # Cancellation propagates, leaving a bounded running phase whose expiry is
    # interpreted by the read-only status/worker. No post-budget write is added.
    with suppress(Exception):
        await _record_charge_outcome(db, capture, outcome, deadline=deadline)


async def _maintain_current_charge_demand(db, identity, owner, source, release, previous, *, deadline):
    """Bounded native admissions, not another queue or a cost completeness test."""
    from mezan_mcp import finance_read as reads
    import operational_order_charge_export as charges
    import demand_read_store as demand
    from operational_workspace_read_builders import make_native_summary_spec
    from operational_balance_service import accounting_inactive
    from pymongo import ReturnDocument

    generation = previous.get("native_report_generation")
    if (previous.get("producer_source_sha") != release["source_git_sha"]
            or previous.get("native_export_basis") != "completed_canonical_native_report"
            or not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation)
            or type(previous.get("build_metrics")) is not dict or previous["build_metrics"]):
        return None
    query = {"_id": owner, "owner_id": owner}
    manifest = await reads.bounded_read(db[charges.MODELS], query, charges.MODEL_FIELDS, deadline=deadline)
    if (manifest and manifest.get("schema") == charges.SCHEMA
            and charges._same(manifest.get("source"), source, owner)
            and manifest.get("generation") == generation
            and manifest.get("producer_source_sha") == release["source_git_sha"]
            and manifest.get("producer_release_id") == release["release_id"]
            and isinstance(manifest.get("root_sha256"), str) and re.fullmatch(r"[a-f0-9]{64}", manifest["root_sha256"])
            and isinstance(manifest.get("job_id"), str) and re.fullmatch(r"[a-f0-9]{64}", manifest["job_id"])
            and charges._when(manifest.get("started_at")) is not None
            and type(manifest.get("page_count")) is int and 0 <= manifest["page_count"] <= charges.MAX_ORDERS
            and type(manifest.get("total_bytes")) is int and 0 <= manifest["total_bytes"] <= charges.MAX_TOTAL_BYTES):
        return None  # A published unknown row remains unknown, not a retry reason.
    public = charge_publication_status(previous, source["revision"], release, generation)
    if public["status"] in {"running", "blocked"}:
        return None
    scope = _charge_scope(source["revision"], release)
    prior = previous.get("native_charge_recovery")
    attempts = 0
    if "native_charge_recovery" in previous:
        if (not isinstance(prior, dict) or prior.get("schema") != CHARGE_RECOVERY_SCHEMA
                or not isinstance(prior.get("scope"), dict)
                or set(prior["scope"]) != {"revision", "source_git_sha", "release_id"}
                or type(prior["scope"]["revision"]) is not int or prior["scope"]["revision"] < 0
                or not isinstance(prior["scope"]["source_git_sha"], str)
                or not re.fullmatch(r"[a-f0-9]{40}", prior["scope"]["source_git_sha"])
                or not isinstance(prior["scope"]["release_id"], str)
                or not re.fullmatch(r"rg5-[a-f0-9]{64}", prior["scope"]["release_id"])
                or type(prior.get("attempts")) is not int or not 1 <= prior["attempts"] <= CHARGE_RECOVERY_MAX_ADMISSIONS
                or _charge_when(prior.get("claim_until")) is None
                or _charge_when(prior.get("next_attempt_at")) is None):
            return None  # Corrupt/null control must not silently replenish a budget.
        if prior["scope"] == scope:
            attempts = prior["attempts"]
            if _charge_when(prior["claim_until"]) > datetime.now(timezone.utc):
                return None
    await accounting_inactive(db, owner)
    resource_sample()
    spec = await make_native_summary_spec(db, identity, deadline=deadline)
    expected = {"revision": source["revision"], "status": source.get("status"),
                "started_at": source.get("started_at"), "as_of": source.get("engine", {}).get("as_of")}
    if spec["source_revision"] != expected:
        reads.fail("revision_changed")
    key = demand.projection_key(spec)
    consumer = "finance_charge_" + hashlib.sha256(json.dumps([key, scope],
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    job_query = {"_id": key, "owner_id": owner, "actor_id": owner}
    job = await reads.bounded_read(db[demand.JOBS], job_query,
        {"status": 1, "spec": 1, "generation": 1, "ready_until": 1}, deadline=deadline)
    if job:
        if not isinstance(job.get("spec"), dict) or demand.projection_key(job["spec"]) != key:
            return None
        if job.get("status") == "failed":
            return None  # Original terminal retry policy is never force-reset.
        if job.get("status") in {"queued", "running"}:
            return await demand.demand(db, spec, consumer, refresh=False, retry=False)
        if job.get("status") == "ready":
            if _charge_when(job.get("ready_until")) is None:
                return None
            fresh = await reads.bounded_read(db[demand.JOBS], {**job_query, "status": "ready",
                "$expr": {"$gt": ["$ready_until", "$$NOW"]}}, {"_id": 1}, deadline=deadline)
            if fresh:
                return None
    if attempts >= CHARGE_RECOVERY_MAX_ADMISSIONS:
        return None  # Renewal above is still allowed for the last admitted job.
    from mezan_ai_team_runtime import transaction
    token = uuid.uuid4().hex
    frame = _charge_finance_query(owner, expected, release, generation)
    frame["native_charge_recovery"] = prior if "native_charge_recovery" in previous else {"$exists": False}
    if prior and prior["scope"] == scope:
        frame["$expr"] = {"$and": [
            {"$lte": ["$native_charge_recovery.next_attempt_at", "$$NOW"]},
            {"$lte": ["$native_charge_recovery.claim_until", "$$NOW"]}]}
    cooldown = max(spec["cache_seconds"], min(30, 2 ** (attempts + 1)))

    async def reserve(session):
        row = await db[COLLECTION].find_one_and_update(frame, [{"$set": {"native_charge_recovery": {
            "schema": CHARGE_RECOVERY_SCHEMA, "scope": {"$literal": scope}, "attempts": attempts + 1,
            "status": "claiming", "job_id": {"$literal": key}, "claim_token": {"$literal": token},
            "claim_until": {"$add": ["$$NOW", 5000]}, "requested_at": "$$NOW",
            "next_attempt_at": {"$add": ["$$NOW", cooldown * 1000]},
        }}}], projection={"_id": 1}, return_document=ReturnDocument.AFTER, session=session)
        return row is not None
    if not await transaction(db, reserve):
        return None
    # Admission is still subject to the native queue's own backoff/attempt cap.
    await reads.authorize(db, identity, deadline=deadline)
    if configured_identity() != identity or reads.release_identity() != release or not enabled():
        reads.fail("revision_changed")
    status = await demand.demand(db, spec, consumer, refresh=False, retry=False)
    await reads.authorize(db, identity, deadline=deadline)
    checked_source = await reads.bounded_read(db[reads.STATES], query,
        {"revision": 1, "status": 1, "started_at": 1, "engine.as_of": 1}, deadline=deadline)
    checked_job = await reads.bounded_read(db[demand.JOBS], job_query, {"spec": 1}, deadline=deadline)
    if (checked_source != source or configured_identity() != identity or reads.release_identity() != release
            or not enabled() or not checked_job or not isinstance(checked_job.get("spec"), dict)
            or demand.projection_key(checked_job["spec"]) != key):
        reads.fail("revision_changed")
    state = status.get("status") if isinstance(status, dict) else None
    state = state if state in {"preparing", "ready", "failed"} else "failed"
    await db[COLLECTION].update_one({**_charge_finance_query(owner, expected, release, generation),
        "native_charge_recovery.claim_token": token}, [{"$set": {
            "native_charge_recovery.status": {"$literal": state}, "native_charge_recovery.claim_until": "$$NOW"}}])
    return status


async def maintain_native_report_demand(db):
    """Control-only admission/renewal after an exact saved capacity diagnosis.

    The original child owns calculation and export. A deterministic consumer
    is shared across replicas; stopping one producer never withdraws another
    producer's demand. Failed checks stop renewal through the original TTL.
    """
    from mezan_mcp import finance_read as reads
    import demand_read_store as demand
    from operational_workspace_read_builders import make_native_summary_spec

    if not enabled() or not reads.enabled():
        return None
    async with asyncio.timeout(5):
        deadline = time.monotonic() + 5
        identity = configured_identity()
        owner = await reads.authorize(db, identity, deadline=deadline)
        release = reads.release_identity()
        query = {"_id": owner, "owner_id": owner}
        columns = {"revision": 1, "status": 1, "started_at": 1, "engine.as_of": 1}
        source = await reads.bounded_read(db[reads.STATES], query, columns, deadline=deadline)
        if source is None or source.get("status") != "active":
            return None
        revision = source.get("revision")
        if type(revision) is not int or revision < 0:
            reads.fail("state_invalid", 503)
        previous = await reads.bounded_read(db[COLLECTION], query,
            {"schema": 1, "ready_revision": 1, "producer_release_id": 1,
             "producer_source_sha": 1, "native_report_generation": 1, "native_export_basis": 1,
             "build_metrics": 1, "native_charge_export": 1, "native_charge_recovery": 1,
             "attempted_revision": 1, "last_capacity": 1, "capacity_diagnosis_release_id": 1}, deadline=deadline)
        if (previous and previous.get("schema") == SCHEMA and previous.get("ready_revision") == revision
                and previous.get("producer_release_id") == release["release_id"]):
            status = await _maintain_current_charge_demand(db, identity, owner, source, release, previous,
                                                           deadline=deadline)
            await reads.authorize(db, identity, deadline=deadline)
            current = await reads.bounded_read(db[reads.STATES], query, columns, deadline=deadline)
            if (current != source or configured_identity() != identity
                    or reads.release_identity() != release or not enabled()):
                reads.fail("revision_changed")
            return status
        capacity = reads.safe_capacity({"capacity": previous.get("last_capacity")}) if previous else None
        if (not capacity or capacity["reason"] not in {"paged_root_bytes", "paged_leaf_count"}
                or previous.get("attempted_revision") != revision
                or previous.get("capacity_diagnosis_release_id") != release["release_id"]):
            return None
        from operational_balance_service import accounting_inactive
        await accounting_inactive(db, owner)  # Existing read-only cutover gate.
        resource_sample()
        spec = await make_native_summary_spec(db, identity, deadline=deadline)
        expected = {"revision": revision, "status": source.get("status"),
                    "started_at": source.get("started_at"), "as_of": source.get("engine", {}).get("as_of")}
        if (spec["source_revision"] != expected or configured_identity() != identity
                or reads.release_identity() != release or not enabled()):
            reads.fail("revision_changed")
        # Boot clocks differ between healthy replicas and never enter this id.
        consumer = "finance_native_" + hashlib.sha256(json.dumps([
            demand.projection_key(spec), release["release_id"], release["source_git_sha"]],
            separators=(",", ":")).encode()).hexdigest()
        status = await demand.demand(db, spec, consumer, refresh=False, retry=False)
        # Admission is not an atomic revocation proof or a ready balance. The
        # original child/export independently fence source, access and release.
        await reads.authorize(db, identity, deadline=deadline)
        current = await reads.bounded_read(db[reads.STATES], query, columns, deadline=deadline)
        if (current != source or configured_identity() != identity
                or reads.release_identity() != release or not enabled()):
            reads.fail("revision_changed")
        return status


async def run(db):
    """Polling repairs missed notifications/restarts and cannot observe drafts.

    No hook is added to financial commit paths: a source write never waits for,
    or fails because of, this derived copy. All replicas share only a copy-build
    claim; they never acquire the operational financial refresh lease.
    """
    from operational_financial_activity_runtime import join_task
    next_control = time.monotonic()

    async def control():
        nonlocal next_control
        try:
            await maintain_native_report_demand(db)
        except (Exception, TimeoutError):
            pass  # Stop renewal; never reset a failed job or affect a writer.
        finally:
            # Preserve the existing monotonic15s cadence without catch-up bursts.
            next_control += POLL_SECONDS
            now = time.monotonic()
            if next_control <= now:
                next_control += (int((now - next_control) // POLL_SECONDS) + 1) * POLL_SECONDS

    async def wait_operation(operation, *, seconds=None):
        async def bounded():
            if seconds is None:
                return await operation()
            async with asyncio.timeout(seconds):
                return await operation()
        task = asyncio.create_task(bounded())
        try:
            while not task.done():
                if time.monotonic() >= next_control:
                    await control()
                if not task.done():
                    await asyncio.wait((task,), timeout=max(0, next_control - time.monotonic()))
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            try:
                await join_task(task)
            except (asyncio.CancelledError, Exception):
                pass

    while True:
        if enabled():
            try:
                await wait_operation(lambda: build_once(db), seconds=30)
            except (Exception, TimeoutError):
                pass  # Failure detail, if admitted, belongs only to the copy.
        from mezan_mcp import inventory_read
        if inventory_read.enabled():
            try:
                await wait_operation(lambda: inventory_read.build_once(db), seconds=30)
            except (Exception, TimeoutError):
                pass
        await wait_operation(lambda: asyncio.sleep(POLL_SECONDS))


def start(db):
    from background_worker_process import is_worker_process
    from mezan_mcp import inventory_read
    if (enabled() or inventory_read.enabled()) and is_worker_process():
        return asyncio.create_task(run(db), name="operational-ready-balances")
    return None


def validate_page(rows, section):
    from mezan_mcp.finance_projection import ENUM_VALUES, numeric
    from mezan_mcp.finance_read import fail
    for row in rows:
        fields = (PARTY_NUMBERS | {"party_type", "party_id_ref", "currency", "data_complete"}
                  if section == "parties" else SUMMARY_NUMBERS | {"currency"})
        if not isinstance(row, dict) or set(row) - fields or not re.fullmatch(r"[A-Z]{3}", str(row.get("currency"))):
            fail("snapshot_invalid", 503)
        if section == "parties":
            if (row.get("party_type") not in ENUM_VALUES
                    or not re.fullmatch(r"ref_[a-f0-9]{64}", str(row.get("party_id_ref")))
                    or row.get("data_complete") is not None and type(row["data_complete"]) is not bool):
                fail("snapshot_invalid", 503)
        for field in (PARTY_NUMBERS if section == "parties" else SUMMARY_NUMBERS) & row.keys():
            if row[field] is not None and (not isinstance(row[field], str) or numeric(row[field]) is None):
                fail("snapshot_invalid", 503)


async def read_ready(db, principal, arguments):
    """MCP-only consumer: strictly find_one, never build, enqueue or renew."""
    from mezan_mcp import finance_read as reads
    section = arguments.get("section", "status")
    expected = arguments.get("expected_revision")
    if section != "status" and expected is None:
        reads.fail("expected_revision_required", 422)
    offset, limit = arguments.get("offset", 0), arguments.get("limit", 25)
    async with asyncio.timeout(reads.MAX_SECONDS):
        deadline = time.monotonic() + reads.MAX_SECONDS
        owner = await reads.authorize(db, principal, deadline=deadline)
        release = reads.release_identity()
        query = {"_id": owner, "owner_id": owner}
        before = await reads.bounded_read(db[reads.STATES], query, {"revision": 1}, deadline=deadline)
        if not before:
            reads.fail("state_missing", 404)
        revision = before.get("revision")
        if type(revision) is not int or revision < 0:
            reads.fail("state_invalid", 503)
        if expected is not None and expected != revision:
            reads.fail("revision_changed")
        projection = {"schema": 1, "ready_revision": 1, "producer_release_id": 1,
                      "producer_source_sha": 1, "update_state": 1, "attempted_revision": 1,
                      "native_report_generation": 1, "native_export_basis": 1,
                      "native_charge_export": 1, "native_charge_recovery": 1,
                      "updated_at": 1, "attempted_at": 1, "failed_at": 1, "last_error_code": 1,
                      "last_capacity": 1, "last_capacity_report_roots": 1, "last_report_groups": 1, "capacity_diagnosis_release_id": 1,
                      "lease_until": 1, "retry_after": 1,
                      "build_metrics": 1,
                      "snapshot.source_as_of": 1, "snapshot.data_complete": 1,
                      "snapshot.source_issue_count": 1, "snapshot.counts": 1,
                      "snapshot.content_sha256": 1}
        if section != "status":
            projection["snapshot." + section] = {"$slice": [offset, limit]}
        row = await reads.bounded_read(db[COLLECTION], query, projection, deadline=deadline) or {}
        saved = row.get("snapshot") or {}
        as_of = saved.get("source_as_of")
        if as_of is not None:
            try:
                as_of = datetime.fromisoformat(str(as_of).replace("Z", "+00:00")).isoformat()
            except ValueError:
                reads.fail("snapshot_invalid", 503)
        current = (row.get("schema") == SCHEMA and type(row.get("ready_revision")) is int
                   and row["ready_revision"] == revision
                   and row.get("producer_release_id") == release["release_id"])
        state = row.get("update_state")
        state = state if state in {"building", "failed", "deferred"} else "pending"
        lease = row.get("lease_until")
        if state == "building" and isinstance(lease, datetime) and lease.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
            state = "delayed"
        if current:
            if (type(saved.get("data_complete")) is not bool
                    or type(saved.get("source_issue_count")) is not int or saved["source_issue_count"] < 0):
                reads.fail("snapshot_invalid", 503)
            state = "ready"
        error = row.get("last_error_code")
        if not isinstance(error, str) or not re.fullmatch(r"finance_mcp_[a-z_]+|operational_audit_archive_invalid", error):
            error = None
        if state == "delayed" and error is None:
            error = "finance_mcp_update_lease_expired"
        def timestamp(key):
            value = row.get(key)
            if not isinstance(value, datetime):
                return None
            return value.replace(tzinfo=timezone.utc).isoformat() if value.tzinfo is None else value.isoformat()
        result = {"read_only": True, "source_revision": revision,
                  "snapshot_revision": row.get("ready_revision") if type(row.get("ready_revision")) is int else None,
                  "current_for_revision": current, "update_state": state,
                  "automatic_updates_enabled": enabled(), "poll_interval_seconds": POLL_SECONDS,
                  "minimum_build_interval_seconds": MIN_BUILD_INTERVAL_SECONDS,
                  "retry_after": timestamp("retry_after"),
                  "updated_at": timestamp("updated_at"), "attempted_at": timestamp("attempted_at"),
                  "failed_at": timestamp("failed_at"), "last_error_code": error,
                  "source_as_of": as_of,
                  "data_complete": saved.get("data_complete") is True if current else None,
                  "source_issue_count": saved.get("source_issue_count") if current else None,
                  "release": release, "consistency": "committed_revision_checked_before_and_after",
                  "financial_coverage_complete": False,
                  "coverage_gaps": ["inventory_requires_its_separate_native_read_boundary"],
                  "freshness_basis": "saved_mezan_evidence_not_live_provider_data"}
        diagnostic_current = (state == "failed" and error == "finance_mcp_capacity_exceeded"
                              and row.get("attempted_revision") == revision
                              and row.get("capacity_diagnosis_release_id") == release["release_id"])
        result["capacity_failure"] = (reads.safe_capacity({"capacity": row.get("last_capacity")})
                                      if diagnostic_current else None)
        result["capacity_report_roots"] = (reads.safe_report_roots({"report_roots": row.get("last_capacity_report_roots")})
                                           if diagnostic_current and result["capacity_failure"] is not None else None)
        result["report_paged_bytes_by_group"] = reads.safe_grouped_sizes(row.get("last_report_groups"), result["capacity_report_roots"])
        metrics = row.get("build_metrics")
        result["build_metrics"] = {key: value for key, value in (metrics.items() if type(metrics) is dict else ())
            if key in {"build_duration_ms", "build_cpu_ms", "sampled_peak_rss_growth_bytes"}
            and type(value) is int and value >= 0}
        result["snapshot_release_id"] = row.get("producer_release_id") if re.fullmatch(r"rg5-[0-9a-f]{64}", str(row.get("producer_release_id"))) else None
        producer_sha = row.get("producer_source_sha")
        result["producer_source_sha"] = (producer_sha if type(producer_sha) is str
            and re.fullmatch(r"[0-9a-f]{40}", producer_sha) else None)
        generation, basis = row.get("native_report_generation"), row.get("native_export_basis")
        # Saved producer metadata only: never a job/charge or completeness
        # proof. Exact native metrics distinguish a legacy retained G from an
        # ordinary replacement; sanitized/missing metrics cannot qualify it.
        native_metadata = (current and result["producer_source_sha"] is not None
            and result["producer_source_sha"] == release["source_git_sha"]
            and type(generation) is str and re.fullmatch(r"[0-9a-f]{32}", generation)
            and type(basis) is str and basis == "completed_canonical_native_report"
            and type(metrics) is dict and not metrics)
        result["native_report_generation"] = generation if native_metadata else None
        result["native_export_basis"] = basis if native_metadata else None
        result["native_charge_export"] = charge_publication_status(row, revision, release,
            result["native_report_generation"])
        if section != "status":
            if not current:
                reads.fail("snapshot_not_current")
            total = saved.get("counts", {}).get(section)
            rows = saved.get(section)
            if type(total) is not int or total < 0 or not isinstance(rows, list):
                reads.fail("snapshot_invalid", 503)
            if offset > total or len(rows) != min(limit, total - offset):
                reads.fail("snapshot_page_invalid", 503)
            validate_page(rows, section)
            if not re.fullmatch(r"[a-f0-9]{64}", str(saved.get("content_sha256"))):
                reads.fail("snapshot_invalid", 503)
            end = offset + len(rows)
            result.update(section=section, records=rows, total_records=total, offset=offset,
                          next_offset=end if end < total else None,
                          snapshot_content_sha256=saved.get("content_sha256"))
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 1024 * 1024:
            reads.fail("response_capacity", 503)
        await reads.authorize(db, principal, deadline=deadline)
        after = await reads.bounded_read(db[reads.STATES], query, {"revision": 1}, deadline=deadline)
        if not after or type(after.get("revision")) is not int or after["revision"] != revision:
            reads.fail("revision_changed")
        return result
