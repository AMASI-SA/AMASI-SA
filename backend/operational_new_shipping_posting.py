"""Prospective direct courier BASE fee writer; internal transaction capability.

Internal capability used by the separately enabled verified Salla inbox.
Existing refresh remains authoritative for all other shipping, prepaid debits,
COD, returns and historical approvals. The trusted inbox consumer must pass
the original confirmed completion identity/time inside its owner-scoped
transaction. Never use observation time or infer a prepaid wallet debit.
"""
from copy import deepcopy
import os

from fastapi import HTTPException

from operational_balance_archive import ArchiveError, CapacityError, prepare, stage_pages
from operational_balance_sources import instant
from operational_balance_store import STATES, MAX_STATE_BYTES, fail, logical_state, now
from operational_completed_shipping import SCHEMA, apply_deferred_events
from operational_completed_shipping_admission import needs_review
from operational_completed_shipping_sources import _read, _values, review_candidate
from operational_financial_activity_runtime import prepare_in_thread

FLAG = "OPERATIONAL_NEW_SHIPPING_POST_ENABLED"
CUTOFF = "OPERATIONAL_NEW_SHIPPING_POST_FROM"


class DirectShippingHold(ValueError):
    """No money was posted; an upstream inbox must retain the event."""


def _require(condition, code):
    if not condition:
        raise DirectShippingHold(code)


def _identity(value):
    _require(isinstance(value, str) and bool(value) and value.strip() == value,
             "shipping_direct_identity_invalid")
    return value


def apply_new_deferred_shipping(state, event, *, owner, order_id, order_number,
                                completed_at, cutoff, as_of):
    """Return independent successor using only the existing base-fee reducer."""
    at = instant(completed_at)
    _require(state.get("owner_id") == owner and state.get("status") == "active",
             "shipping_direct_state_inactive")
    _require(instant(state["started_at"]) <= instant(cutoff) <= at <= instant(as_of),
             "shipping_direct_outside_prospective_period")
    _require(event.get("schema") == SCHEMA and event.get("owner_id") == owner
             and event.get("order_id") == order_id
             and event.get("order_number") == order_number
             and event.get("payment_mode") == "deferred"
             and event.get("recognition_event") == "order_completed"
             and event.get("completion_admission_required") is True
             and instant(event["completed_at"]) == at,
             "shipping_direct_source_identity_or_date_conflict")
    facts = state.get("engine", {}).get("facts", {})
    obligations = state.get("engine", {}).get("obligations", {})
    key, charge = "completed_shipping:" + order_id, "shipping-completed:" + order_id
    if key in facts:
        saved = obligations.get(charge) or {}
        _require(facts[key] == event and saved.get("id") == charge
                 and saved.get("party_id") == event["party_id"]
                 and saved.get("confirmed") == event["amount"],
                 "shipping_direct_existing_effect_conflict")
        return state, "already_posted"
    # Never grant/reuse a historical approval through this new writer.
    _require(not needs_review(state, event), "shipping_direct_history_review_required")
    after = deepcopy(state)
    issues = []
    apply_deferred_events(after, [event], instant(state["started_at"]),
                          instant(as_of), lambda code, oid: issues.append(code))
    _require(not issues, issues[0] if issues else "shipping_direct_invalid")
    _require(after["engine"]["facts"].get(key) == event
             and after["engine"]["obligations"].get(charge, {}).get("confirmed") == event["amount"],
             "shipping_direct_no_confirmed_effect")
    return after, "posted"


async def post_new_deferred_shipping(db, *, owner, order_id, order_number,
                                     completed_at, session, clock=None):
    """Internal caller owns transaction; no independent money commit or source scan.

    Both a flag and an explicit activation timestamp are required. A hold is a
    non-posting result, never a success acknowledgement for the future inbox.
    Transient Mongo errors propagate so the transaction can retry.
    """
    if os.environ.get(FLAG) != "1":
        return {"status": "disabled"}
    if not getattr(session, "in_transaction", False):
        fail("shipping_direct_transaction_required", "يلزم تسجيل أجرة الشحن في معاملة آمنة", 503)
    from operational_supplier_invoice_preview import SnapshotReads
    from operational_balance_service import active_gate

    stamp = clock or now()
    try:
        _identity(owner)
        _identity(order_id)
        _identity(order_number)
        raw_cutoff = os.environ.get(CUTOFF)
        _require(bool(raw_cutoff), "shipping_direct_activation_missing")
        cutoff, at, end = instant(raw_cutoff), instant(completed_at), instant(stamp)
        _require(cutoff <= at <= end, "shipping_direct_outside_prospective_period")
        scoped = SnapshotReads(db, owner, session)
        stored = await scoped[STATES].find_one({"_id": owner, "owner_id": owner})
        _require(bool(stored) and stored.get("status") == "active",
                 "shipping_direct_state_inactive")
        await active_gate(scoped, owner, stored)
        before = await logical_state(scoped, owner, stored)
        _require(instant(before["started_at"]) <= cutoff,
                 "shipping_direct_activation_before_opening")
        # Exact canonical identity, including the owner's post-opening order
        # creation boundary from #2143. This read shares the review snapshot.
        docs = await _read(scoped, owner, "unified_orders", {
            "raw_by_source.salla_direct.id": {"$in": _values(order_id)}
        }, {"user_id": 1, "order_number": 1, "raw_by_source.salla_direct": 1}, 2)
        _require(len(docs) == 1, "shipping_direct_canonical_order_ambiguous")
        raw = (docs[0].get("raw_by_source") or {}).get("salla_direct") or {}
        _require(str(raw.get("id") or "") == order_id
                 and str(raw.get("reference_id") or raw.get("order_number") or "") == order_number
                 and str(docs[0].get("order_number")) == order_number,
                 "shipping_direct_canonical_order_conflict")
        created = instant(raw.get("date") or raw.get("created_at") or raw.get("order_date"))
        _require(instant(before["started_at"]) <= created <= at,
                 "shipping_direct_order_outside_period")
        event, blocks, _ = await review_candidate(scoped, owner, before, order_number, stamp)
        _require(not blocks and bool(event),
                 "shipping_direct_source_review_required")
        if event.get("schema") == "operational_prepaid_shipping_v1":
            # The existing approved prepaid tariff path is unchanged. A
            # completion proof alone is not an independent wallet debit
            # reference/time. Do not route it to the deferred money writer.
            return {"status": "held", "reason": "shipping_direct_prepaid_debit_proof_required"}
        after, status = await prepare_in_thread(
            lambda: apply_new_deferred_shipping(before, event, owner=owner,
                order_id=order_id, order_number=order_number, completed_at=at,
                cutoff=cutoff, as_of=end))
        if status == "posted":
            # Join the same owner serialization row used by native financial
            # cutover and local driver/receiving transactions. If activation
            # changed after this snapshot's reads, Mongo must conflict/retry
            # rather than commit an operational payable after native cutover.
            # Only revision metadata changes; never change an activation flag.
            from inventory_write_gate import fence
            await fence(db, owner, session)
            await db["mz2_atomic_owners"].update_one(
                {"_id": owner}, {"$inc": {"revision": 1}}, upsert=True, session=session)
            await active_gate(scoped, owner, stored)
            after["revision"] = before["revision"] + 1
            packed, pages = await prepare_in_thread(prepare, owner, stored, before, after,
                                                    MAX_STATE_BYTES)
            # Immutable pages can precede publication; the head CAS stays in
            # the caller's transaction. Aborts never publish new obligations.
            await stage_pages(db, pages)
            changed = await db[STATES].replace_one(
                {"_id": owner, "owner_id": owner, "revision": before["revision"]},
                packed, session=session)
            if changed.matched_count != 1:
                fail("shipping_direct_revision_changed", "تغيرت الأرصدة؛ أعد المحاولة", 503)
        return {"status": status, "obligation_id": "shipping-completed:" + order_id,
                "revision": after["revision"]}
    except (ArchiveError, CapacityError):
        fail("shipping_direct_archive_unavailable", "تعذر حفظ كامل الأرصدة", 503)
    except DirectShippingHold as exc:
        code = str(exc)
        if not code.startswith(("shipping_direct_", "operational_shipping_completion_")):
            code = "shipping_direct_source_review_required"
        return {"status": "held", "reason": code}
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return {"status": "held", "reason": "shipping_direct_evidence_invalid"}
    except HTTPException as exc:
        # A preexisting native cutover is a permanent no-money disposition,
        # not an endless webhook retry. Do not catch failures after the
        # serialization write: those must abort the enclosing transaction.
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        if code in {"operational_accounting_active", "operational_not_active"}:
            # The first active_gate runs before any write. The second runs in
            # the same snapshot; a concurrent cutover conflicts on the owner
            # fence rather than returning a new snapshot value.
            return {"status": "held", "reason": "shipping_direct_accounting_inactive_required"}
        raise
