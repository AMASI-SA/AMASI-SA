"""Unscheduled one-durable-manual-courier-receipt observer, strictly default OFF.

A recorded accountant approval is an immutable ACK, NOT a financial posting.
The existing operational_manual_receipt_worker alone owns later saved money;
this monitor only compares one original owner-bound review, its signed
decision, and (if *posted*) the existing canonical operational bank/POS effect.

NEVER a receipt approver, journal writer, retry queue, HTTP route, startup job,
monitor worker, order reconciler, or proof of external bank statement clearing.
"""
from __future__ import annotations

from hashlib import sha256
from decimal import Decimal, InvalidOperation
import json
import os

FLAG = "MEZAN_MONITOR_ONE_MANUAL_COURIER_RECEIPT_READ_ENABLED"
POLICY = "employee_manual_receipt_approval_v1"
REVIEWS = "store_delivery_payment_reviews"
EVENTS = "operational_driver_review_events_v1"
MAX_DOCUMENT_BYTES = 262144
MAX_FACTS = 1200
MAX_MOVEMENTS = 3000
REVIEW_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "assignment_id": 1,
    "driver_id": 1, "order_id": 1, "order_number": 1,
    "payment_method": 1, "amount": 1, "currency": 1,
    "status": 1, "revision": 1, "financial_source": 1,
    "receipt_reference": 1, "bank_account_id": 1,
    "manual_approval_policy": 1, "manual_approval_event_id": 1,
    "operational_approval_status": 1, "operational_review_revision": 1,
    "operational_event_id": 1,
    "accounting_posting_status": 1,
}


def enabled():
    return os.environ.get(FLAG, "") == "1"


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _exact_amount(value):
    if type(value) not in (str, int, float, Decimal):
        return None
    try:
        number = Decimal(str(value))
        return (format(number, ".2f") if number.is_finite()
                and number > 0 and number == number.quantize(Decimal(".01"))
                else None)
    except (ValueError, InvalidOperation, ArithmeticError):
        return None


def _fingerprint(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"),
                     default=str, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("manual receipt monitor source outside byte bound")
    return sha256(raw).hexdigest()


def _report(owner, review, status, reason, *, acknowledged=False,
            effect_matched=False, effect_kind=None):
    opaque = sha256(("manual-receipt-observation-v1\0" + owner + "\0" + review).encode()).hexdigest()
    return {
        "enabled": True, "scope": "one_durable_manual_courier_receipt",
        "category": "driver_receipts", "coverage": "partial", "count": None,
        "status": status, "reason_code": reason,
        "source_id": "manual-courier-review:" + opaque,
        "one_original_acknowledgement_verified": bool(acknowledged),
        "one_saved_operational_effect_verified": bool(effect_matched),
        "effect_kind": effect_kind if effect_matched else None,
        "one_native_v2_journal_verified": False,
        "external_bank_or_pos_settlement_verified": False,
        "original_receipt_bytes_verified": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "source_reads_performed": True,
        "financial_posting_performed": False, "writes_performed": False,
    }


def _checked_decision(owner, review, event):
    """Pure comparison of the original immutable ACK, not its mutable posting."""
    from operational_balance_store import digest
    from operational_manual_receipt_review import decision_seal
    if any(type(x) is not dict for x in (review, event)):
        return None
    rid, assignment = review.get("id"), review.get("assignment_id")
    revision = review.get("operational_review_revision")
    event_id = review.get("manual_approval_event_id")
    if (not _id(rid) or not _id(assignment)
            or type(revision) is not int or revision < 1
            or not _id(event_id)
            or not _id(review.get("driver_id"))
            or not _id(str(review.get("order_id") or ""))
            or review.get("user_id") != owner
            or review.get("status") != "approved"
            or review.get("operational_approval_status") != "approved"
            or review.get("manual_approval_policy") != POLICY
            or review.get("payment_method") not in ("bank_transfer", "card_terminal")
            or review.get("currency", "SAR") != "SAR"
            or _exact_amount(review.get("amount")) is None
            or event_id != digest([owner, POLICY, rid, revision])):
        return None
    original = event.get("review_snapshot")
    result = event.get("result")
    if (type(original) is not dict or type(result) is not dict
            or event.get("_id") != event_id
            or event.get("user_id") != owner
            or event.get("kind") != "decision"
            or event.get("decision") != "approved"
            or event.get("approval_policy") != POLICY
            or not _id(event.get("actor_id"))
            or event.get("seal") != decision_seal(event)
            or result.get("decision") != "approved"
            or result.get("state") != "manually_approved"
            or result.get("event_id") != event_id
            or result.get("review_id") != rid
            or result.get("financial_source") != "manual"):
        return None
    fields = ("id", "assignment_id", "driver_id", "order_id", "order_number",
              "amount", "currency", "payment_method", "revision",
              "receipt_reference", "bank_account_id")
    if any(original.get(field) != review.get(field)
           for field in fields if field != "revision"):
        return None
    if original.get("revision", 1) != revision:
        return None
    posting, recorded = event.get("posting_status"), review.get("accounting_posting_status")
    if type(posting) is not str or posting != recorded:
        return None
    if posting in ("queued", "pending_accounting"):
        outcome = event.get("posting_result")
        if (type(outcome) not in (type(None), dict)
                or (type(outcome) is dict and (
                    outcome.get("status") != posting
                    or outcome.get("event_id") != event_id
                    or outcome.get("movement_id") is not None
                    or outcome.get("obligation_id") is not None
                ))
                or review.get("financial_source") != "manual"
                or review.get("operational_event_id") is not None
                or event.get("fact") is not None):
            return None
        return posting
    if posting == "posted":
        if (review.get("financial_source") != "operational"
                or review.get("operational_event_id") != event_id
                or type(event.get("fact")) is not dict
                or event.get("fact", {}).get("id") != event_id
                or event["fact"].get("approval_policy") != POLICY
                or event["fact"].get("review_id") != rid
                or event["fact"].get("review_revision") != revision
                or event["fact"].get("assignment_id") != assignment
                or event["fact"].get("driver_id") != review.get("driver_id")
                or str(event["fact"].get("order_id")) != str(review.get("order_id"))
                or event["fact"].get("payment_method") != review.get("payment_method")
                or _exact_amount(event["fact"].get("amount")) != _exact_amount(review.get("amount"))
                or type(event.get("posting_result")) is not dict
                or event["posting_result"].get("status") != "posted"
                or event["posting_result"].get("event_id") != event_id
                or event["posting_result"].get("movement_id")
                    != event["fact"].get("movement_id")
                or event["posting_result"].get("obligation_id")
                    != event["fact"].get("obligation_id")):
            return None
        return posting
    return None


def _saved_effect(state, owner_id, event_id, fact):
    """Use the canonical original driver receipt effect/release verifier."""
    from operational_driver_review_report import validated_review_facts
    try:
        if (type(state) is not dict or type(fact) is not dict
                or state.get("owner_id") != owner_id
                or type(state.get("revision")) is not int
                or state["revision"] < 0
                or type(state.get("driver_payment_review_facts")) is not dict
                or type(state.get("movements")) is not list
                or len(state["driver_payment_review_facts"]) > MAX_FACTS
                or len(state["movements"]) > MAX_MOVEMENTS
                or state["driver_payment_review_facts"].get(event_id) != fact):
            return None
        verified, _ = validated_review_facts(state)
        if len([item for item in verified if item == fact
                and item.get("id") == event_id]) != 1:
            return None
        method = fact.get("payment_method")
        if method == "bank_transfer" and _id(fact.get("movement_id")) and fact.get("obligation_id") is None:
            return "saved_operational_bank_movement_unmatched_statement"
        if method == "card_terminal" and _id(fact.get("obligation_id")) and fact.get("movement_id") is None:
            return "saved_operational_pos_receivable"
    except (ValueError, TypeError, KeyError, OverflowError):
        pass
    return None


async def read_one_durable_manual_courier_receipt(
    db, *, owner_id, bound_owner_id, authorize_owner, review_id,
):
    """Exactly one owner-verified acknowledgement, never writes/starts worker."""
    if not enabled():
        return {
            "enabled": False, "source_reads_performed": False,
            "financial_posting_performed": False, "writes_performed": False,
        }
    if (not _id(owner_id) or bound_owner_id != owner_id
            or not _id(review_id) or not callable(authorize_owner)):
        raise ValueError("manual courier receipt owner binding invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("manual courier receipt authorization denied")

    async def authorized_result(*args, **kwargs):
        # No source-derived result may outlive owner permission, including early exits.
        if await authorize_owner() != owner_id:
            raise ValueError("manual courier receipt authorization revoked")
        return _report(*args, **kwargs)

    async def read_review():
        cursor = db[REVIEWS].find(
            {"user_id": owner_id, "id": review_id},
            REVIEW_FIELDS, max_time_ms=1500,
        ).limit(2)
        rows = await cursor.to_list(2)
        if type(rows) is not list or len(rows) > 1:
            raise ValueError("manual courier review ambiguous")
        return rows[0] if rows else None

    review = await read_review()
    if review is None:
        return await authorized_result(owner_id, review_id, "source_unavailable", "manual_receipt_source_unavailable")
    if review.get("id") != review_id or review.get("user_id") != owner_id:
        raise ValueError("manual courier receipt source identity conflict")
    before_review = _fingerprint(review)
    event_id = review.get("manual_approval_event_id")
    if not _id(event_id):
        return await authorized_result(owner_id, review_id, "needs_review", "manual_receipt_acknowledgement_missing")

    async def read_event():
        cursor = db[EVENTS].find({
            "user_id": owner_id, "_id": event_id,
            "kind": "decision", "approval_policy": POLICY,
        }, max_time_ms=1500).limit(2)
        rows = await cursor.to_list(2)
        if type(rows) is not list or len(rows) > 1:
            raise ValueError("manual courier acknowledgement ambiguous")
        return rows[0] if rows else None

    event = await read_event()
    if event is None:
        return await authorized_result(owner_id, review_id, "needs_review", "manual_receipt_acknowledgement_unavailable")
    before_event = _fingerprint(event)
    posting = _checked_decision(owner_id, review, event)

    async def read_effect():
        from operational_financial_position_state import read_financial_position_state
        state = await read_financial_position_state(db, owner_id)
        fact = event.get("fact")
        kind = _saved_effect(state, owner_id, event_id, fact)
        fingerprint = _fingerprint({
            "owner": state.get("owner_id"),
            "revision": state.get("revision"),
            "fact": (state.get("driver_payment_review_facts") or {}).get(event_id),
            "movement_id": (fact or {}).get("movement_id"),
            "movement": [x for x in state.get("movements", [])
                         if x.get("id") == (fact or {}).get("movement_id")],
            "obligation": ((state.get("engine") or {}).get("obligations") or {}).get(
                (fact or {}).get("obligation_id")),
            "responsibility": ((state.get("engine") or {}).get("obligations") or {}).get(
                (fact or {}).get("responsibility_id")),
        }) if kind else None
        return kind, fingerprint

    kind, initial_effect = await read_effect() if posting == "posted" else (None, None)
    if await authorize_owner() != owner_id:
        raise ValueError("manual courier receipt authorization revoked")
    again_review = await read_review()
    again_event = await read_event()
    if (_fingerprint(again_review) != before_review
            or _fingerprint(again_event) != before_event):
        raise ValueError("manual courier source or acknowledgement changed during read")
    if posting == "posted" and kind is not None:
        second_kind, second_effect = await read_effect()
        if kind != second_kind or initial_effect != second_effect:
            raise ValueError("manual courier posted effect changed during read")

    if posting == "queued":
        return await authorized_result(owner_id, review_id, "awaiting_execution",
                       "manual_receipt_approved_accounting_queued",
                       acknowledged=True)
    if posting == "pending_accounting":
        return await authorized_result(owner_id, review_id, "needs_review",
                       "manual_receipt_approved_accounting_pending",
                       acknowledged=True)
    if posting == "posted" and kind:
        return await authorized_result(owner_id, review_id, "verified_partial",
                       "manual_receipt_one_saved_operational_effect_matched",
                       acknowledged=True, effect_matched=True, effect_kind=kind)
    return await authorized_result(owner_id, review_id, "needs_review",
                   "manual_receipt_saved_effect_unverified",
                   acknowledged=posting is not None)
