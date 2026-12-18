"""Atomic prospective first full or verified opt-in partial Salla capture.

The independent event route is a separate, default-OFF capability. It does
not mark the global refresh healthy or move historical data. The canonical
first-capture reducer remains the monetary authority. A single transaction
publishes the exact native observation, aggregate revision and inbox receipt.
Immutable archive pages can be staged before publication, never money.
"""
from copy import deepcopy
from datetime import datetime, timezone
import os

from fastapi import HTTPException
from pymongo import ReadPreference
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from operational_balance_archive import ArchiveError, CapacityError, prepare, stage_pages
from operational_balance_store import STATES, MAX_STATE_BYTES, audit, logical_state, fail
from operational_financial_activity_runtime import prepare_in_thread
from operational_payment_direct_provider import InitialCaptureHold, _cash, _instant
from operational_payment_evidence import _instant as source_stamp, normalize_payment
from operational_payment_prospective_capture_plan import require, plan_prospective_full_capture, confirmed_principal
from operational_payment_prospective_capture_source import (
    INBOX, acquire_claimed_capture, read_claim, read_binding, read_source,
    _db_stamp, _stamp_now, _variants,
)
from operational_provider_capture_batches import FIELD, expand_batches
from operational_provider_transaction_evidence import COLLECTION
from operational_supplier_invoice_preview import SnapshotReads

FLAG = "OPERATIONAL_PAYMENT_PROSPECTIVE_DIRECT_ENABLED"
PARTIAL_FLAG = "OPERATIONAL_PAYMENT_NATIVE_PARTIAL_POST_ENABLED"
FORECAST_FLAG = "OPERATIONAL_PAYMENT_ZERO_FORECAST_POST_ENABLED"
CUTOFF = "OPERATIONAL_PAYMENT_PROSPECTIVE_DIRECT_FROM"
MARKER = "operational_prospective_payment"
FENCE = "operational_payment_source_fence_revision"
FEE_COLLECTION = "mz2_provider_fee_policies_v2"


def enabled():
    return (os.environ.get(FLAG) == "1"
            and os.environ.get("OPERATIONAL_PAYMENT_DIRECT_POST_ENABLED") == "1"
            and os.environ.get("OPERATIONAL_PAYMENT_EVIDENCE_CAPTURE_ENABLED") == "1")


def _clock():
    return datetime.now(timezone.utc)


def _full_payment(raw, at, *, allow_native_partial=False):
    """Classify the narrow route, without interpreting status as collection."""
    if not isinstance(raw, dict):
        return False
    try:
        created = source_stamp(raw.get("created_at") or raw.get("date") or raw.get("order_date"))
        total = (raw.get("amounts") or {}).get("total", raw.get("total"))
        if not isinstance(total, dict) or total.get("currency") != "SAR":
            return False
        normalized, issues = normalize_payment(raw, "SAR", total, created.isoformat(), at.isoformat())
        if (not isinstance(normalized, dict)
                or any(x.get("code") != "provider_capture_evidence_incomplete" for x in issues)
                or normalized.get("refunds") or normalized.get("split") or raw.get("is_pending_payment")):
            return False
        confirmed_principal(raw, normalized, allow_native_partial=allow_native_partial)
        return True
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError):
        return False


def eligible_order_update_notice(raw, at):
    """Discovery only. Native dated collection and all ledger gates still run in the worker."""
    if not enabled() or not isinstance(raw, dict):
        return False
    cutoff = _instant(os.environ.get(CUTOFF))
    try:
        created = source_stamp(raw.get("created_at") or raw.get("date") or raw.get("order_date"))
    except (TypeError, ValueError, KeyError):
        return False
    return cutoff <= created <= at and _full_payment(
        raw, at, allow_native_partial=os.environ.get(PARTIAL_FLAG) == "1")


async def _eligible(db, item, cutoff, at, *, allow_native_partial=False):
    # A previously queued job does not acquire a new financial authority merely
    # because a worker retries it after activation. Legacy behavior is unchanged.
    if _db_stamp(item.get("created_at")) < _instant(cutoff):
        return False
    scope = await read_claim(db, item, cutoff=cutoff, at=at)
    source = await read_source(db, scope)
    raw = (source.get("raw_by_source") or {}).get("salla_direct")
    require(isinstance(raw, dict), "prospective_order_scope_invalid")
    created = source_stamp(raw.get("created_at") or raw.get("date") or raw.get("order_date"))
    if created < _instant(cutoff):
        return False
    signed_paid = _full_payment(item["event"]["data"], at, allow_native_partial=allow_native_partial)
    canonical_paid = _full_payment(raw, at, allow_native_partial=allow_native_partial)
    # A signed full payment that is no longer corroborated by the current
    # order cannot fall through to the less specific legacy posting route.
    require(not signed_paid or canonical_paid, "prospective_current_paid_basis_missing")
    return canonical_paid


async def _fence_document(db, name, document, owner, session):
    # A real write to a dedicated technical counter, not a read-only snapshot
    # pretending to lock data. Concurrent changes to the source, integration
    # or existing fee authority conflict with the transaction. No business
    # fields, token values, fee terms or source clocks are modified.
    require(document.get("_id") is not None and document.get("user_id") == owner,
            "prospective_source_fence_scope_invalid")
    changed = await db[name].update_one(
        {"_id": document["_id"], "user_id": owner},
        {"$inc": {FENCE: 1}}, session=session)
    require(changed.matched_count == 1, "prospective_source_fence_lost")


def _reference_values(value):
    return [value, int(value)] if value.isascii() and value.isdecimal() and len(value) <= 18 else [value]


async def _verify_native_history(db, scope, batch, session):
    """Recheck old source evidence and cross-order reference claims, bounded.

    A fresh provider response must not overwrite conflicting stored history.
    Equal observations, including an older missing-date copy of this exact
    transaction, may coexist. Unbound, malformed and unrelated prior source
    rows fail closed. No history is deleted or changed.
    """
    owner, number, oid = scope["owner"], scope["order_number"], scope["order_id"]
    current = expand_batches([batch], max_rows=32)
    require(len(current) == 1, "prospective_native_batch_invalid")
    evidence = current[0].get("native_transaction_evidence")
    require(isinstance(evidence, list) and len(evidence) == 1
            and isinstance(evidence[0], dict), "prospective_native_batch_invalid")
    native = evidence[0]
    prior = await db[COLLECTION].find({
        "user_id": owner, "source": "salla_transactions",
        "$or": [{"order_number": {"$in": _variants(number)}},
                {"provider_order_id": {"$in": _variants(oid)}}],
    }, {"_id": 0, "user_id": 1, "source": 1, "order_number": 1,
        "provider_order_id": 1, "transaction_id": 1, "fingerprint": 1,
        "native_transaction_evidence": 1, FIELD: 1},
        session=session, max_time_ms=1500).limit(33).to_list(33)
    require(len(prior) <= 32, "prospective_native_history_unbounded")
    for row in expand_batches(prior, max_rows=64):
        require(isinstance(row, dict) and row.get("user_id") == owner
                and row.get("order_number") == number and row.get("provider_order_id") == oid
                and row.get("source") == "salla_transactions",
                "prospective_native_history_conflict")
        observations = row.get("native_transaction_evidence")
        require(isinstance(observations, list) and bool(observations)
                and row.get("transaction_id") == native["transaction_id"],
                "prospective_native_history_conflict")
        for old in observations:
            require(isinstance(old, dict)
                    and {**old, "paid_at": None} == {**native, "paid_at": None}
                    and (old.get("paid_at") is None
                         or _instant(old["paid_at"]) == _instant(native["paid_at"])),
                    "prospective_native_history_conflict")

    ref, tid = native["reference"], native["transaction_id"]
    require(type(ref) is str and bool(ref) and type(tid) is str and bool(tid),
            "prospective_native_identity_invalid")
    # Do not accept a transaction already attached to a different canonical
    # order, even if that order has not yet reached the aggregate reducer.
    rv = _reference_values(ref)
    raw = "raw_by_source.salla_direct."
    other = await db["unified_orders"].find_one({
        "user_id": owner, "order_number": {"$nin": _variants(number)},
        "$or": [{raw + path: {"$in": rv}} for path in (
            "payment.reference", "payment.transaction_reference",
            "payment_methods.transaction_reference", "payment_methods.reference")],
    }, {"_id": 1}, session=session, max_time_ms=1500)
    require(other is None, "capture_reference_reused")
    paths = ("native_transaction_evidence.", FIELD + ".rows.native_transaction_evidence.")
    query = [{"transaction_id": tid}]
    query += [{path + "reference": ref} for path in paths]
    query += [{path + "transaction_id": tid} for path in paths]
    other_native = await db[COLLECTION].find_one({
        "user_id": owner, "source": "salla_transactions", "order_number": {"$ne": number},
        "$or": query,
    }, {"_id": 1}, session=session, max_time_ms=1500)
    require(other_native is None, "capture_reference_reused")
    return native


def _record_effect(candidate, before, native, scope, effect, stamp):
    from operational_payment_event_policy import PaymentEvent, Evidence, Kind
    from operational_payment_evidence_inbox import event_record, queue_evidence_in_state, INBOX_KEY
    # The monetary reducer has just proved the same native reference,
    # provider and amount in this private candidate. Record only this event.
    event = PaymentEvent(order_id=scope["order_id"], provider=native["provider"],
                         amount=native["amount"], kind=Kind.PAYMENT,
                         evidence=Evidence.PROVIDER_SUCCESS, transaction_id=native["reference"],
                         currency="SAR", captured_at=_instant(native["paid_at"]).isoformat())
    record = event_record(event, owner=scope["owner"], source="salla_native_transactions",
                          source_ref=scope["event_ref"])
    fact = candidate["engine"]["facts"].get("capture:" + native["reference"])
    require(fact == {"order_id": scope["order_id"], "provider": native["provider"],
                     "amount": format(_cash(native["amount"]), ".2f")},
            "prospective_effect_receipt_mismatch")
    try:
        queue_evidence_in_state(candidate, record, stamp)
    except ValueError as exc:
        raise InitialCaptureHold("prospective_evidence_receipt_conflict") from exc
    evidence = candidate[INBOX_KEY][record["key"]]
    require(evidence["status"] in {"evidence_received", "already_recognized"},
            "prospective_evidence_receipt_conflict")
    evidence["status"] = "already_recognized"
    if effect["status"] == "posted":
        audit(candidate, "operational_salla_payment_worker", "salla_first_capture_posted", None,
              {"provider": native["provider"], "order_number": scope["order_number"],
               "source_ref": scope["event_ref"], "capture_ref": native["reference"],
               "amount": native["amount"], "currency": "SAR"},
              "تسجيل مستحق المنصة من عملية دفع أصلية مؤكدة", "salla_verified_payment", stamp)
    return candidate


async def _save_batch(db, scope, batch, session, stamp):
    key = {"user_id": scope["owner"], "source": "salla_transactions",
           "order_number": scope["order_number"], "provider_order_id": scope["order_id"],
           "fingerprint": batch["fingerprint"]}
    previous = await db[COLLECTION].find_one(key, session=session, max_time_ms=1500)
    fields = {k: v for k, v in batch.items() if k != "last_seen_at"}
    if previous is not None:
        require(all(previous.get(k) == v for k, v in fields.items()),
                "prospective_native_batch_conflict")
        return
    # Complete sealed batch is appended in the SAME transaction as money.
    await db[COLLECTION].insert_one({**fields, "created_at": stamp,
                                      "last_seen_at": batch["last_seen_at"]}, session=session)


async def _commit_acquired_capture(db, item, proof, *, clock, recovery_owner_check=None, pending_owner_check=None):
    """Internal only: called with the actual acquisition result, never HTTP."""
    from inventory_write_gate import fence
    from operational_balance_service import active_gate

    def activation_current():
        return (enabled() and os.environ.get(CUTOFF) == proof["cutoff"]
                and (proof.get("allow_native_partial") is not True or os.environ.get(PARTIAL_FLAG) == "1")
                and (proof.get("allow_zero_forecast") is not True or os.environ.get(FORECAST_FLAG) == "1"))

    async def commit(session):
        at = _stamp_now(clock)
        require(activation_current(),
                "prospective_activation_changed")
        if pending_owner_check is not None:
            await pending_owner_check()
        claim_reader = read_claim
        if recovery_owner_check is not None:
            from operational_completed_payment_recovery import read_completed_claim
            await recovery_owner_check()
            claim_reader = read_completed_claim
        scope = await claim_reader(db, item, cutoff=proof["cutoff"], at=at, session=session)
        binding = await read_binding(db, scope, session=session)
        source = await read_source(db, scope, session=session)
        require(scope == proof["scope"] and binding == proof["binding"]
                and source == proof["source"], "prospective_source_changed_before_commit")
        owner = scope["owner"]
        fee_docs = await db[FEE_COLLECTION].find(
            {"user_id": owner}, {"_id": 1, "user_id": 1, "policies": 1},
            max_time_ms=1500, session=session).limit(17).to_list(17)
        # Only an exact single current document may authorize a fee forecast.
        # Missing/ambiguous fees are a separate review, never a principal hold.
        scoped = SnapshotReads(db, owner, session)
        stored = await scoped[STATES].find_one({"_id": owner, "owner_id": owner})
        require(isinstance(stored, dict) and stored.get("status") == "active",
                "prospective_owner_or_phase_invalid")
        await active_gate(scoped, owner, stored)
        before = await logical_state(scoped, owner, stored)
        # Automatic retries must preserve an existing manual collection hold
        # even when its financial reference differs from the native receipt.
        from operational_completed_payment_recovery import require_no_manual_overlap
        await prepare_in_thread(require_no_manual_overlap, before, scope)
        native = await _verify_native_history(db, scope, proof["transaction_batch"], session)
        stamp = at.isoformat()
        candidate, outcome = await prepare_in_thread(
            plan_prospective_full_capture, before, owner=owner, order_id=scope["order_id"],
            order_number=scope["order_number"], source=source,
            transaction_batch=proof["transaction_batch"], fee_documents=fee_docs,
            cutoff=proof["cutoff"], as_of=stamp, expected_capture=proof["expected_capture"],
            allow_native_partial=proof.get("allow_native_partial") is True,
            allow_zero_forecast=proof.get("allow_zero_forecast") is True)
        effect = outcome["effect"]
        require(effect["status"] in {"posted", "already_posted"},
                "prospective_effect_receipt_mismatch")
        candidate = await prepare_in_thread(_record_effect, candidate, before, native, scope, effect, stamp)
        changed = candidate != before
        if changed:
            candidate["revision"] = before["revision"] + 1
            packed, pages = await prepare_in_thread(prepare, owner, stored, before, candidate, MAX_STATE_BYTES)
            await stage_pages(db, pages)

        # Join the native cutover / owner serialization fence and acquire
        # write-conflict fences on the precise source documents read above.
        await fence(db, owner, session)
        await db["mz2_atomic_owners"].update_one({"_id": owner},
            {"$inc": {"revision": 1}}, upsert=True, session=session)
        await active_gate(scoped, owner, stored)
        await _fence_document(db, "salla_integrations", binding, owner, session)
        await _fence_document(db, "unified_orders", source, owner, session)
        if (effect["status"] == "posted"
                and "provider:" + scope["order_id"] in candidate["engine"]["provider_reports"]):
            require(len(fee_docs) == 1, "prospective_fee_authority_ambiguous")
            await _fence_document(db, FEE_COLLECTION, fee_docs[0], owner, session)
        require(activation_current(),
                "prospective_activation_changed")
        await _save_batch(db, scope, proof["transaction_batch"], session, stamp)
        if changed:
            saved = await db[STATES].replace_one(
                {"_id": owner, "owner_id": owner, "revision": before["revision"]}, packed, session=session)
            if saved.matched_count != 1:
                fail("prospective_aggregate_revision_changed", "تغيرت الأرصدة؛ أعد المحاولة", 503)
        # A lease which expired during CPU preparation cannot authorize the
        # final inbox acknowledgement. Any earlier write rolls back with it.
        finished = _stamp_now(clock)
        deadline = item["recovery_until"] if recovery_owner_check is not None else item["lease_until"]
        require(finished < _db_stamp(deadline)
                and finished >= at, "prospective_claim_lost")
        marker = {"schema": 1, "status": "posted", "effect": effect["status"],
                  "order_id": scope["order_id"], "order_number": scope["order_number"],
                  "provider": native["provider"], "reference": native["reference"],
                  "amount": native["amount"], "currency": "SAR",
                  "captured_at": _instant(native["paid_at"]).isoformat(),
                  "event_ref": scope["event_ref"], "revision": candidate["revision"]}
        if marker["provider"] == "salla":
            from operational_fee_methods import order_fee_rail
            marker["payment_method"] = order_fee_rail(source["raw_by_source"]["salla_direct"]) or "salla_unspecified"
        else:
            marker["payment_method"] = marker["provider"]
        if recovery_owner_check is not None:
            from operational_completed_payment_recovery import acknowledge_completed
            await recovery_owner_check()
            await acknowledge_completed(db, item, marker, source, finished, session)
        else:
            if pending_owner_check is not None:
                await pending_owner_check()
                from operational_pending_payment_recovery import save_pending_receipt
                await save_pending_receipt(db, item, marker, finished, session)
                finished = _stamp_now(clock)
                require(at <= finished < _db_stamp(deadline), "prospective_claim_lost")
            acknowledged = await db[INBOX].update_one({
                "_id": scope["event_ref"], "user_id": owner, "merchant_id": scope["merchant"],
                "state": "pending", "claim": scope["claim"], "lease_until": {"$gt": finished},
                MARKER: {"$exists": False},
            }, {"$set": {MARKER: marker, "state": "done", "completed_at": finished,
                        "last_attempt_at": finished, "lease_until": finished},
                "$unset": {"operational_prospective_hold": ""}}, session=session)
            require(acknowledged.matched_count == 1, "prospective_claim_lost")
        return {**marker, "status": effect["status"]}

    async with await db.client.start_session() as session:
        return await session.with_transaction(commit, read_concern=ReadConcern("snapshot"),
            write_concern=WriteConcern("majority", j=True), read_preference=ReadPreference.PRIMARY)


async def post_claimed_full_capture(db, item, *, clock=None, pending_owner_check=None, expected_cutoff=None):
    """Return not_applicable for legacy paths, held for an unresolved new payment.

    Only the worker's durable claim can enter this route; acquisition is
    always performed here rather than accepting caller-supplied proof.
    The payment inbox calls this only behind the independent default-off
    capability. Transient errors propagate for the existing retry model.
    """
    if not enabled():
        return {"status": "disabled"}
    clock = clock or _clock
    cutoff = os.environ.get(CUTOFF)
    try:
        require(bool(cutoff), "prospective_activation_missing")
        _instant(cutoff)
        if pending_owner_check is not None:
            require(expected_cutoff == cutoff, "prospective_activation_changed")
            await pending_owner_check()
        partial = os.environ.get(PARTIAL_FLAG) == "1"
        forecast = os.environ.get(FORECAST_FLAG) == "1"
        if not await _eligible(db, item, cutoff, _stamp_now(clock), allow_native_partial=partial):
            return {"status": "not_applicable"}
        proof = await acquire_claimed_capture(db, item, cutoff=cutoff, clock=clock,
                                              allow_native_partial=partial)
        proof["allow_zero_forecast"] = forecast
        if pending_owner_check is not None:
            return await _commit_acquired_capture(db, item, proof, clock=clock, pending_owner_check=pending_owner_check)
        return await _commit_acquired_capture(db, item, proof, clock=clock)
    except InitialCaptureHold as exc:
        reason = str(exc)
        if not reason.startswith(("prospective_", "capture_", "provider_", "initial_capture_",
                                  "historical_", "already_scanned_", "preexisting_", "settled_")):
            reason = "prospective_evidence_invalid"
        return {"status": "held", "reason": reason}
    except (ArchiveError, CapacityError):
        fail("prospective_archive_unavailable", "تعذر حفظ كامل الأرصدة", 503)
    except HTTPException as exc:
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        if code in {"operational_not_active", "operational_accounting_active"}:
            return {"status": "held", "reason": code}
        raise
