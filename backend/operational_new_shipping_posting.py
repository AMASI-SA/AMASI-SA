"""Prospective direct courier BASE fee writer; internal transaction capability.

Internal capability used by the separately enabled verified Salla inbox.
The owner's prepaid rule books the canonical approved expense and its exact
cash-box payment at the verified completion transition (the shipment has
already been charged before handoff). This is bookkeeping only, never a new
carrier purchase or wallet API call. COD, returns and historical approvals
retain their existing paths. Never use an undated status observation.
"""
from copy import deepcopy
import os

from fastapi import HTTPException

from operational_balance_archive import ArchiveError, CapacityError, prepare, stage_pages
from operational_balance_sources import instant
from operational_balance_store import STATES, MAX_STATE_BYTES, fail, logical_state, now
from operational_completed_shipping import SCHEMA, apply_deferred_events
from operational_completed_shipping_admission import needs_review
from operational_prepaid_shipping import SCHEMA as PREPAID_SCHEMA, apply_events as apply_prepaid_events
from operational_completed_shipping_sources import _read, _values, review_candidate
from operational_financial_activity_runtime import prepare_in_thread

FLAG = "OPERATIONAL_NEW_SHIPPING_POST_ENABLED"
CUTOFF = "OPERATIONAL_NEW_SHIPPING_POST_FROM"
PREPAID_FLAG = "OPERATIONAL_NEW_PREPAID_SHIPPING_POST_ENABLED"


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


def _verify_prepaid_effect(state, event, charge_id, movement_id):
    charge = state.get("engine", {}).get("obligations", {}).get(charge_id) or {}
    moves = [m for m in state.get("movements", []) if m.get("id") == movement_id]
    account = event["cash_account"]
    _require(len(moves) == 1, "shipping_direct_prepaid_effect_conflict")
    move = moves[0]
    _require(charge.get("id") == charge_id and charge.get("kind") == "shipping"
             and charge.get("party_type") == "courier"
             and charge.get("party_id") == event["party_id"]
             and charge.get("currency") == "SAR"
             and charge.get("direction") == "payable"
             and charge.get("confirmed") == event["amount"]
             and charge.get("expected") == "0.00"
             and charge.get("cash_account_id") == account["id"]
             and charge.get("tariff_version_id") == event["tariff_version_id"]
             and charge.get("order_id") == event["order_id"]
             and charge.get("order_number") == event["order_number"]
             and charge.get("completed_at") == event["completed_at"]
             and move.get("automatic_prepaid_shipping") is True
             and move.get("kind") == "payment" and move.get("direction") == "outgoing"
             and move.get("bank_kind") == "cash" and move.get("bank_id") == account["id"]
             and move.get("party_id") == event["party_id"] and move.get("currency") == "SAR"
             and move.get("amount") == event["amount"]
             and move.get("order_id") == event["order_id"]
             and move.get("order_number") == event["order_number"]
             and move.get("completed_at") == event["completed_at"]
             and instant(move["occurred_at"]) == instant(event["completed_at"])
             and move.get("allocations") == [{"obligation_id": charge_id, "amount": event["amount"]}],
             "shipping_direct_prepaid_effect_conflict")


def apply_new_prepaid_shipping(state, event, *, owner, order_id, order_number,
                               completed_at, cutoff, as_of):
    """Book the OWNER-approved completion-based expense/payment pair once.

    This is the very same cash/charge identity as the normal canonical reducer;
    no second source ledger or external debit request exists.
    """
    at = instant(completed_at)
    _require(state.get("owner_id") == owner and state.get("status") == "active",
             "shipping_direct_state_inactive")
    _require(instant(state["started_at"]) <= instant(cutoff) <= at <= instant(as_of),
             "shipping_direct_outside_prospective_period")
    _require(event.get("schema") == PREPAID_SCHEMA and event.get("owner_id") == owner
             and event.get("order_id") == order_id and event.get("order_number") == order_number
             and event.get("party_type") == "courier" and event.get("currency") == "SAR"
             and not event.get("recognition_basis") and event.get("completed_at")
             and instant(event["completed_at"]) == at,
             "shipping_direct_prepaid_completion_proof_required")
    key, charge, movement = ("prepaid_shipping:" + order_id, "shipping-prepaid:" + order_id,
                             "shipping-prepaid-payment:" + order_id)
    facts = state.get("engine", {}).get("facts", {})
    if key in facts:
        _require(facts[key] == event, "shipping_direct_prepaid_effect_conflict")
        _verify_prepaid_effect(state, event, charge, movement)
        return state, "already_posted"
    # Direct writer always requires a prospective activation boundary even
    # when a complete waybill made the legacy source review optional.
    _require(not needs_review(state, {**event, "completion_admission_required": True}),
             "shipping_direct_history_review_required")
    account = event["cash_account"]
    # An already linked outgoing cash-box payment may be the same purchase.
    # Do not silently create another debit on a differently keyed movement.
    for old in state.get("movements", []):
        if (old.get("direction") == "outgoing" and old.get("bank_id") == account["id"]
                and (str(old.get("order_id")) == order_id
                     or str(old.get("order_number")) == order_number)):
            raise DirectShippingHold("shipping_direct_prepaid_existing_payment_review_required")
    after = deepcopy(state)
    after.setdefault("engine", {}).setdefault("facts", {})
    after["engine"].setdefault("obligations", {})
    issues = []
    apply_prepaid_events(after, [event], instant(state["started_at"]), instant(as_of),
                         lambda code, oid, **details: issues.append(code))
    _require(not issues, issues[0] if issues else "shipping_direct_prepaid_invalid")
    _require(after["engine"]["facts"].get(key) == event
             and after.get("openings") == state.get("openings")
             and after["movements"][:-1] == state.get("movements", [])
             and len(after["movements"]) == len(state.get("movements", [])) + 1,
             "shipping_direct_prepaid_effect_conflict")
    _verify_prepaid_effect(after, event, charge, movement)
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
        prepaid = event.get("schema") == PREPAID_SCHEMA
        if prepaid and os.environ.get(PREPAID_FLAG) != "1":
            return {"status": "held", "reason": "shipping_direct_prepaid_debit_proof_required"}
        project = apply_new_prepaid_shipping if prepaid else apply_new_deferred_shipping
        after, status = await prepare_in_thread(
            lambda: project(before, event, owner=owner, order_id=order_id,
                order_number=order_number, completed_at=at, cutoff=cutoff, as_of=end))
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
        return {"status": status,
                "obligation_id": ("shipping-prepaid:" if prepaid else "shipping-completed:") + order_id,
                "revision": after["revision"],
                **({"movement_id": "shipping-prepaid-payment:" + order_id} if prepaid else {})}
    except (ArchiveError, CapacityError):
        fail("shipping_direct_archive_unavailable", "تعذر حفظ كامل الأرصدة", 503)
    except DirectShippingHold as exc:
        code = str(exc)
        if not code.startswith(("shipping_direct_", "operational_shipping_completion_", "operational_prepaid_shipping_")):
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
