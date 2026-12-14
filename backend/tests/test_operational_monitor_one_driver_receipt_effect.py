"""Isolated synthetic one-operational-driver-approval proof, no actual money."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import sys
import types

import pytest
import operational_monitor_one_driver_receipt_effect as probe

OWNER = "test-owner"
REVIEW = "approved-review-one"
ASSIGN = "assignment-one"
DRIVER = "driver-one"
ORDER = "order-one"
TOKEN = "synthetic-receipt-one"
SHA = "d" * 64


def digest(item):
    return sha256(json.dumps(item, sort_keys=True, ensure_ascii=False,
                            separators=(",", ":"), default=str).encode()).hexdigest()


EV = digest([OWNER, "operational-driver-review", REVIEW, 1])


def fixtures(method="bank_transfer"):
    movement_id = "driver-review:" + EV if method == "bank_transfer" else None
    obligation_id = "pos:driver-review:" + EV if method == "card_terminal" else None
    review = {
        "id": REVIEW, "user_id": OWNER, "assignment_id": ASSIGN,
        "driver_id": DRIVER, "order_id": ORDER, "order_number": "1234",
        "status": "approved", "payment_method": method, "amount": "120.50",
        "currency": "SAR", "receipt_reference": TOKEN, "financial_source": "operational",
        "operational_event_id": EV, "operational_review_revision": 1,
        "operational_approval_status": "approved",
    }
    receipt = {
        "user_id": OWNER, "assignment_id": ASSIGN, "driver_id": DRIVER,
        "order_id": ORDER, "order_number": "1234",
        "token": TOKEN, "sha256": SHA, "status": "bound",
        "review_status": "approved", "operational_event_id": EV,
    }
    fact = {
        "id": EV, "review_id": REVIEW, "review_revision": 1,
        "financial_source": "operational", "assignment_id": ASSIGN,
        "driver_id": DRIVER, "order_id": ORDER, "order_number": "1234",
        "payment_method": method,
        "amount": "120.50", "currency": "SAR", "receipt_reference": TOKEN,
        "receipt_hash": SHA, "movement_id": movement_id, "obligation_id": obligation_id,
    }
    event = {
        "user_id": OWNER, "kind": "decision", "request_hash": "a" * 64,
        "decision": "approved", "actor_id": OWNER, "at": "2026-12-15T01:00:00Z",
        "result": {"event_id": EV, "review_id": REVIEW, "decision": "approved",
                   "financial_source": "operational",
                   "movement_id": movement_id, "obligation_id": obligation_id},
        "fact": deepcopy(fact),
    }
    event["seal"] = digest(event)
    state = {
        "owner_id": OWNER, "status": "active", "revision": 3,
        "started_at": "2026-12-01T00:00:00Z",
        "movements": [{"id": movement_id, "direction": "incoming",
                       "amount": "120.50", "driver_review_event_id": EV}]
                     if movement_id else [],
        "driver_payment_review_facts": {EV: deepcopy(fact)},
        "engine": {"as_of": "2026-12-15T02:00:00Z",
                   "obligations": {
                       obligation_id: {"id": obligation_id, "confirmed": "120.50",
                                       "driver_review_event_id": EV}
                   } if obligation_id else {}},
    }
    return review, receipt, event, state


class Cursor:
    def __init__(self, rows, queries):
        self.rows, self.queries, self.n = rows, queries, None

    def limit(self, n):
        self.n = n
        return self

    async def to_list(self, n):
        assert n == self.n == 2
        return deepcopy(self.rows[:n])


class Collection:
    def __init__(self, name, rows):
        self.name, self.rows, self.queries = name, rows, []
        self.changed_second = False

    def find(self, query, projection, *, max_time_ms):
        self.queries.append((deepcopy(query), deepcopy(projection), max_time_ms))
        rows = deepcopy(self.rows)
        rows = [x for x in rows if x.get("user_id") == query.get("user_id")]
        if self.changed_second and len(self.queries) == 2 and self.name == probe.RECEIPTS:
            rows[0]["sha256"] = "f" * 64
        return Cursor(rows, self.queries)


class DB:
    def __init__(self, method="bank_transfer"):
        self.review, self.receipt, self.event, self.state = fixtures(method)
        self.collections = {
            probe.REVIEWS: Collection(probe.REVIEWS, [self.review]),
            probe.RECEIPTS: Collection(probe.RECEIPTS, [self.receipt]),
            probe.EVENTS: Collection(probe.EVENTS, [self.event]),
        }
        self.read_state_calls = 0
        self.change_state_second = False

    def __getitem__(self, name):
        assert name in self.collections
        return self.collections[name]


def stubs(monkeypatch):
    store = types.ModuleType("operational_balance_store")
    store.digest = digest
    reports = types.ModuleType("operational_driver_review_report")

    def validated_review_facts(state):
        out = []
        for fact in state["driver_payment_review_facts"].values():
            movement = fact.get("movement_id")
            obligation = fact.get("obligation_id")
            if movement:
                records = [m for m in state["movements"] if m["id"] == movement
                           and m["driver_review_event_id"] == fact["id"]]
                if len(records) != 1:
                    continue
            elif obligation:
                row = state["engine"]["obligations"].get(obligation)
                if not row or row.get("driver_review_event_id") != fact["id"]:
                    continue
            else:
                continue
            out.append(deepcopy(fact))
        return out, []

    reports.validated_review_facts = validated_review_facts
    reader = types.ModuleType("operational_financial_position_state")

    async def read_financial_position_state(db, owner):
        assert owner == OWNER
        db.read_state_calls += 1
        row = deepcopy(db.state)
        if db.change_state_second and db.read_state_calls == 2:
            row["revision"] += 1
        return row

    reader.read_financial_position_state = read_financial_position_state
    monkeypatch.setitem(sys.modules, "operational_balance_store", store)
    monkeypatch.setitem(sys.modules, "operational_driver_review_report", reports)
    monkeypatch.setitem(sys.modules, "operational_financial_position_state", reader)


async def verify(db, *, owner=OWNER, bound=OWNER, rev=REVIEW, auth=None):
    if auth is None:
        async def auth():
            return owner
    return await probe.read_one_approved_operational_driver_receipt(
        db, owner_id=owner, bound_owner_id=bound,
        authorize_owner=auth, review_id=rev,
    )


def test_default_off_never_reads_original_sources(monkeypatch):
    monkeypatch.delenv(probe.FLAG, raising=False)
    db = DB()
    out = asyncio.run(verify(db))
    assert out["enabled"] is False
    assert all(not c.queries for c in db.collections.values())
    assert db.read_state_calls == 0


@pytest.mark.parametrize("method,kind", [
    ("bank_transfer", "saved_operational_bank_movement"),
    ("card_terminal", "saved_operational_pos_receivable"),
])
def test_one_original_review_receipt_decision_and_effect_match_with_partial_scope(
    monkeypatch, method, kind,
):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB(method)
    out = asyncio.run(verify(db))
    assert out["status"] == "verified_partial"
    assert out["one_saved_operational_effect_verified"] is True
    assert out["effect_kind"] == kind
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["one_native_v2_journal_verified"] is False
    assert out["original_receipt_bytes_verified"] is False
    assert out["external_bank_or_pos_settlement_verified"] is False
    assert out["financial_posting_performed"] is False
    assert out["writes_performed"] is False
    assert db.read_state_calls == 2
    assert len(db.collections[probe.REVIEWS].queries) == 2
    assert db.collections[probe.REVIEWS].queries[0][0] == {
        "user_id": OWNER, "id": REVIEW,
    }
    for coll in db.collections.values():
        assert all(q[2] == 1500 for q in coll.queries)
    assert "content" not in probe.RECEIPT_FIELDS
    assert "receipt_url" not in probe.RECEIPT_FIELDS


@pytest.mark.parametrize("target,field,value", [
    ("review", "status", "pending"),
    ("review", "financial_source", "native"),
    ("review", "operational_approval_status", "pending"),
    ("review", "payment_method", "cash"),
    ("review", "amount", "120.55"),
    ("review", "order_number", "other-number"),
    ("receipt", "order_id", "another-order"),
    ("receipt", "order_number", "other-number"),
    ("receipt", "review_status", "pending"),
    ("receipt", "sha256", "invalid"),
    ("receipt", "operational_event_id", "wrong"),
    ("event", "seal", "incorrect"),
    ("event", "decision", "rejected"),
    ("event", "actor_id", ""),
])
def test_missing_or_mismatched_original_metadata_is_review_only(
    monkeypatch, target, field, value,
):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    setattr(db, target, {**getattr(db, target), field: value})
    db.collections[{"review": probe.REVIEWS, "receipt": probe.RECEIPTS,
                    "event": probe.EVENTS}[target]].rows = [getattr(db, target)]
    out = asyncio.run(verify(db))
    assert out["one_saved_operational_effect_verified"] is False
    assert out["status"] == "needs_review"
    assert "not_posted" not in repr(out)


def test_duplicate_receipt_rows_rejected_without_any_write(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    db.collections[probe.RECEIPTS].rows.append(deepcopy(db.receipt))
    with pytest.raises(ValueError, match="ambiguous"):
        asyncio.run(verify(db))


def test_cross_owner_original_review_is_not_read(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    foreign = "foreign-owner"
    out = asyncio.run(verify(db,owner=foreign,bound=foreign))
    assert out["status"] == "source_unavailable"
    assert out["one_saved_operational_effect_verified"] is False
    assert db.read_state_calls == 0


def test_revoked_owner_during_check_rejected(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    seen = []

    async def authorize():
        seen.append(1)
        return OWNER if len(seen) == 1 else "revoked"

    with pytest.raises(ValueError, match="revoked"):
        asyncio.run(verify(db, auth=authorize))
    assert len(seen) == 2


def test_changed_state_revision_aborts_verified_read(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    db.change_state_second = True
    with pytest.raises(ValueError, match="effect changed"):
        asyncio.run(verify(db))


def test_changed_receipt_digest_between_reads_aborts(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    db.collections[probe.RECEIPTS].changed_second = True
    with pytest.raises(ValueError, match="source/decision changed"):
        asyncio.run(verify(db))


@pytest.mark.parametrize("owner,bound,rev", [
    ("", OWNER, REVIEW), ("foreign", OWNER, REVIEW),
    (OWNER, OWNER, ""), (OWNER, OWNER, "bad\nreview"),
])
def test_invalid_owner_binding_fails_before_any_read(monkeypatch,owner,bound,rev):
    monkeypatch.setenv(probe.FLAG, "1")
    db = DB()
    with pytest.raises(ValueError, match="binding"):
        asyncio.run(verify(db,owner=owner,bound=bound,rev=rev))
    assert all(not c.queries for c in db.collections.values())


def test_operator_receives_no_original_ids_amounts_bank_receipt_or_note(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    out = asyncio.run(verify(DB()))
    assert out["one_saved_operational_effect_verified"] is True
    for secret in (REVIEW, TOKEN, ASSIGN, DRIVER, ORDER, "120.50", SHA, EV,
                   "PRIVATE_PHONE", "PRIVATE_RECEIPT_BYTES"):
        assert secret not in repr(out)
