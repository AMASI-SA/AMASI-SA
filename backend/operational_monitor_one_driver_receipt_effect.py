"""One approved operational store-driver receipt -> saved bank/POS effect proof.

Explicit stage-only default OFF. No financial writers, auto-approval, replay,
bank settlement, general-ledger journal, scanner, HTTP route or scheduler.
This narrowly verifies a historical OPERATIONAL approval; native V2 approvals
have a different accounting writer and must not be inferred from this proof.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
import re

FLAG = "MEZAN_MONITOR_ONE_DRIVER_RECEIPT_EFFECT_READ_ENABLED"
REVIEWS = "store_delivery_payment_reviews"
RECEIPTS = "store_delivery_receipts"
EVENTS = "operational_driver_review_events_v1"
MAX_BYTES = 262144
MAX_MOVEMENTS = 3000
MAX_FACTS = 1200
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
REVIEW_FIELDS = {
    "_id": 0, "id": 1, "user_id": 1, "assignment_id": 1,
    "driver_id": 1, "order_id": 1, "order_number": 1, "status": 1,
    "payment_method": 1, "amount": 1, "currency": 1,
    "receipt_reference": 1, "financial_source": 1,
    "operational_event_id": 1, "operational_review_revision": 1,
    "operational_approval_status": 1,
}
RECEIPT_FIELDS = {
    "_id": 0, "user_id": 1, "assignment_id": 1, "driver_id": 1,
    "order_id": 1, "order_number": 1,
    "token": 1, "status": 1, "review_status": 1,
    "sha256": 1, "operational_event_id": 1,
    # No content bytes, receipt URL, address, bank reference or customer info.
}
# Exactly the fields saved by the canonical operational review decision.
# A full metadata-only decision is needed to verify its original seal.
EVENT_FIELDS = {
    "_id": 0, "user_id": 1, "kind": 1, "request_hash": 1,
    "result": 1, "fact": 1, "decision": 1, "actor_id": 1,
    "at": 1, "seal": 1,
}


def enabled():
    return os.environ.get(FLAG) == "1"


def _id(s):
    return type(s) is str and 0 < len(s) <= 256 and s == s.strip() and all(
        ord(c) >= 32 and ord(c) != 127 for c in s
    )


def _amount(s):
    try:
        if type(s) not in (str, int, float, Decimal):
            return None
        number = Decimal(str(s))
        if number.is_finite() and number > 0 and number == number.quantize(Decimal(".01")):
            return format(number, ".2f")
    except (ValueError, InvalidOperation, ArithmeticError):
        pass
    return None


def _digest(value):
    raw = json.dumps(value, sort_keys=True, default=str,
                     ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("approved driver proof metadata outside read bound")
    return sha256(raw).hexdigest()


def _report(owner, review, state, reason, *, matched=False, kind=None):
    opaque = sha256(("approved-driver-effect-v1\0" + owner + "\0" + review).encode()).hexdigest()
    return {
        "enabled": True, "category": "driver_receipts",
        "scope": "one_approved_operational_driver_receipt",
        "source_id": "approved-driver-effect:" + opaque,
        "status": state, "reason_code": reason,
        "coverage": "partial", "count": None,
        "one_saved_operational_effect_verified": bool(matched),
        "effect_kind": kind if matched else None,
        "one_native_v2_journal_verified": False,
        "original_receipt_bytes_verified": False,
        "external_bank_or_pos_settlement_verified": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "source_reads_performed": True,
        "financial_posting_performed": False,
        "writes_performed": False,
    }


def _source_matches(owner, review, receipt, event, state):
    """Use the canonical *existing* review-fact verifier for monetary effect."""
    from operational_balance_store import digest
    from operational_driver_review_report import validated_review_facts
    try:
        if not all(type(x) is dict for x in (review, receipt, event, state)):
            return False, None
        rid = review.get("id")
        ev = review.get("operational_event_id")
        revision = review.get("operational_review_revision")
        method = review.get("payment_method")
        amount = _amount(review.get("amount"))
        if (not _id(rid) or not _id(ev)
                or type(revision) is not int or revision < 1
                or not _id(review.get("assignment_id"))
                or not _id(review.get("driver_id"))
                or not _id(str(review.get("order_id") or ""))
                or not _id(review.get("receipt_reference"))
                or amount is None
                or review.get("user_id") != owner
                or review.get("status") != "approved"
                or review.get("operational_approval_status") != "approved"
                or review.get("financial_source") != "operational"
                or review.get("currency", "SAR") != "SAR"
                or method not in ("bank_transfer", "card_terminal")
                or ev != digest([owner, "operational-driver-review", rid, revision])):
            return False, None
        if (receipt.get("user_id") != owner
                or receipt.get("assignment_id") != review["assignment_id"]
                or receipt.get("driver_id") != review["driver_id"]
                or str(receipt.get("order_id")) != str(review["order_id"])
                or str(receipt.get("order_number")) != str(review.get("order_number"))
                or receipt.get("token") != review["receipt_reference"]
                or receipt.get("status") != "bound"
                or receipt.get("review_status") != "approved"
                or receipt.get("operational_event_id") != ev
                or type(receipt.get("sha256")) is not str
                or not HEX64.fullmatch(receipt["sha256"])):
            return False, None
        if (event.get("user_id") != owner
                or event.get("kind") != "decision"
                or event.get("decision") != "approved"
                or type(event.get("fact")) is not dict
                or type(event.get("result")) is not dict
                or event["result"].get("event_id") != ev
                or event["result"].get("review_id") != rid
                or event["result"].get("financial_source") != "operational"
                or event.get("seal") != digest({k: v for k, v in event.items() if k != "seal"})
                or not _id(event.get("actor_id"))):
            return False, None
        fact = event["fact"]
        if (fact.get("id") != ev
                or fact.get("review_id") != rid
                or fact.get("review_revision") != revision
                or fact.get("financial_source") != "operational"
                or fact.get("assignment_id") != review["assignment_id"]
                or fact.get("driver_id") != review["driver_id"]
                or str(fact.get("order_id")) != str(review["order_id"])
                or str(fact.get("order_number")) != str(review.get("order_number"))
                or fact.get("payment_method") != method
                or _amount(fact.get("amount")) != amount
                or fact.get("currency") != "SAR"
                or fact.get("receipt_reference") != review["receipt_reference"]
                or fact.get("receipt_hash") != receipt["sha256"]):
            return False, None
        if (state.get("owner_id") != owner
                or state.get("status") not in ("active", "frozen")
                or type(state.get("revision")) is not int
                or type(state.get("driver_payment_review_facts")) is not dict
                or len(state["driver_payment_review_facts"]) > MAX_FACTS
                or type(state.get("movements")) is not list
                or len(state["movements"]) > MAX_MOVEMENTS
                or state["driver_payment_review_facts"].get(ev) != fact):
            return False, None
        verified, _issues = validated_review_facts(state)
        if len([row for row in verified if row.get("id") == ev and row == fact]) != 1:
            return False, None
        if method == "bank_transfer":
            if (not _id(fact.get("movement_id"))
                    or fact.get("obligation_id") is not None
                    or event["result"].get("movement_id") != fact["movement_id"]):
                return False, None
            kind = "saved_operational_bank_movement"
        else:
            if (not _id(fact.get("obligation_id"))
                    or fact.get("movement_id") is not None
                    or event["result"].get("obligation_id") != fact["obligation_id"]):
                return False, None
            kind = "saved_operational_pos_receivable"
        return True, kind
    except (ValueError, KeyError, TypeError, OverflowError):
        return False, None


def _selected_state_fingerprint(state, event_id):
    if type(state) is not dict:
        raise ValueError("driver review state unavailable")
    facts = state.get("driver_payment_review_facts") or {}
    fact = facts.get(event_id)
    movements = state.get("movements") or []
    if (type(facts) is not dict or type(movements) is not list
            or len(facts) > MAX_FACTS or len(movements) > MAX_MOVEMENTS
            or type(fact) is not dict):
        raise ValueError("driver review bounded snapshot unavailable")
    movement = [m for m in movements if type(m) is dict
                and m.get("id") == fact.get("movement_id")]
    obligation = ((state.get("engine") or {}).get("obligations") or {}).get(
        fact.get("obligation_id")
    )
    responsibility_id = "driver-review-responsibility:" + fact.get("assignment_id", "")
    responsibility = ((state.get("engine") or {}).get("obligations") or {}).get(
        responsibility_id
    )
    return _digest({
        "owner": state.get("owner_id"),
        "status": state.get("status"),
        "revision": state.get("revision"),
        "started_at": state.get("started_at"),
        "as_of": (state.get("engine") or {}).get("as_of"),
        "fact": fact, "movement": movement, "obligation": obligation,
        "responsibility": responsibility,
    })


async def read_one_approved_operational_driver_receipt(
    db, *, owner_id, bound_owner_id, authorize_owner, review_id,
):
    """Owner-authenticated opt-in read; no receipt approval or ledger access."""
    if not enabled():
        return {
            "enabled": False, "source_reads_performed": False,
            "writes_performed": False, "financial_posting_performed": False,
        }
    if (not _id(owner_id) or bound_owner_id != owner_id
            or not _id(review_id) or not callable(authorize_owner)):
        raise ValueError("driver receipt monitor owner binding invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("driver receipt monitor authorization denied")

    async def authorized_result(*args, **kwargs):
        # No source-derived result may outlive owner permission, including early exits.
        if await authorize_owner() != owner_id:
            raise ValueError("driver receipt monitor owner authorization revoked")
        return _report(*args, **kwargs)

    async def one(collection, query, projection):
        rows = await db[collection].find(
            query, projection, max_time_ms=1500,
        ).limit(2).to_list(2)
        if type(rows) is not list or len(rows) > 1:
            raise ValueError("driver receipt source identity ambiguous")
        return rows[0] if rows else None

    async def source():
        return await one(REVIEWS, {"user_id": owner_id, "id": review_id}, REVIEW_FIELDS)

    review = await source()
    if review is None:
        return await authorized_result(owner_id, review_id, "source_unavailable", "driver_review_source_unavailable")
    if review.get("user_id") != owner_id or review.get("id") != review_id:
        raise ValueError("driver receipt owner identity conflict")
    if review.get("status") != "approved" or review.get("financial_source") != "operational":
        return await authorized_result(owner_id, review_id, "needs_review", "approved_operational_driver_review_unverified")
    receipt_token = review.get("receipt_reference")
    event_id = review.get("operational_event_id")
    if not _id(receipt_token) or not _id(event_id):
        return await authorized_result(owner_id, review_id, "needs_review", "driver_review_source_link_unverified")

    async def evidence():
        receipt = await one(
            RECEIPTS,
            {"user_id": owner_id, "assignment_id": review.get("assignment_id"),
             "driver_id": review.get("driver_id"), "token": receipt_token,
             "status": "bound"},
            RECEIPT_FIELDS,
        )
        decision = await one(
            EVENTS,
            {"user_id": owner_id, "_id": event_id, "kind": "decision"},
            EVENT_FIELDS,
        )
        from operational_financial_position_state import read_financial_position_state
        state = await read_financial_position_state(db, owner_id)
        return receipt, decision, state

    receipt, decision, state = await evidence()
    matched, kind = _source_matches(owner_id, review, receipt, decision, state)
    before_source = _digest(review)
    before_receipt = _digest(receipt) if receipt else None
    before_event = _digest(decision) if decision else None
    before_state = (_selected_state_fingerprint(state, event_id)
                    if matched else None)

    if await authorize_owner() != owner_id:
        raise ValueError("driver receipt monitor owner authorization revoked")
    after_review = await source()
    after_receipt, after_decision, after_state = await evidence()
    if (_digest(after_review) != before_source
            or (_digest(after_receipt) if after_receipt else None) != before_receipt
            or (_digest(after_decision) if after_decision else None) != before_event):
        raise ValueError("driver receipt source/decision changed during read")
    if matched:
        again, again_kind = _source_matches(
            owner_id, after_review, after_receipt, after_decision, after_state,
        )
        if (not again or again_kind != kind
                or _selected_state_fingerprint(after_state, event_id) != before_state):
            raise ValueError("driver receipt effect changed during read")
    return await authorized_result(
        owner_id, review_id,
        "verified_partial" if matched else "needs_review",
        "driver_review_one_saved_operational_effect_matched" if matched
        else "driver_review_saved_effect_unverified",
        matched=matched, kind=kind,
    )
