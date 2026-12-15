"""Synthetic, original durable-ACK state tests; never creates real money."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import sys
import types

import pytest

import operational_monitor_one_manual_driver_receipt as probe

OWNER = "synthetic-owner"
REVIEW = "synthetic-review"
ASSIGN = "synthetic-assignment"
ORDER = "order-a"
DRIVER = "driver-a"
POLICY = probe.POLICY


def digest(item):
    return sha256(json.dumps(item, sort_keys=True, ensure_ascii=False,
                            separators=(",", ":"), default=str).encode()).hexdigest()


EVENT_ID = digest([OWNER, POLICY, REVIEW, 1])


def sample(mode="queued", method="bank_transfer"):
    original = {
        "id": REVIEW, "user_id": OWNER, "assignment_id": ASSIGN,
        "driver_id": DRIVER, "order_id": ORDER, "order_number": "450",
        "status": "pending", "payment_method": method, "amount": "200.00",
        "currency": "SAR", "revision": 1, "receipt_reference": "PRIVATE_TOKEN",
        "bank_account_id": "PRIVATE_BANK", "receipt_url": "PRIVATE_URL",
    }
    source = {
        **{key: original[key] for key in (
            "id", "user_id", "assignment_id", "driver_id", "order_id",
            "order_number", "payment_method", "amount", "currency", "revision",
            "receipt_reference", "bank_account_id",
        )},
        "status": "approved", "operational_review_revision": 1,
        "operational_approval_status": "approved",
        "manual_approval_policy": POLICY,
        "manual_approval_event_id": EVENT_ID,
        "financial_source": "manual" if mode != "posted" else "operational",
        "operational_event_id": EVENT_ID if mode == "posted" else None,
        "accounting_posting_status": mode,
    }
    fact = None
    movements = []
    obligations = {}
    result = {
        "decision": "approved", "state": "manually_approved",
        "event_id": EVENT_ID, "review_id": REVIEW, "financial_source": "manual",
    }
    if mode == "posted":
        bank = method == "bank_transfer"
        fact = {
            "id": EVENT_ID, "approval_policy": POLICY,
            "financial_source": "operational",
            "review_id": REVIEW, "review_revision": 1,
            "assignment_id": ASSIGN, "driver_id": DRIVER,
            "order_id": ORDER, "order_number": "450",
            "payment_method": method, "amount": "200.00", "currency": "SAR",
            "movement_id": ("driver-review:" + EVENT_ID) if bank else None,
            "obligation_id": ("pos:driver-review:" + EVENT_ID) if not bank else None,
            "responsibility_id": None,
        }
        if bank:
            movements = [{"id": fact["movement_id"], "driver_review_event_id": EVENT_ID,
                          "amount": "200.00", "direction": "incoming", "currency": "SAR"}]
        else:
            obligations = {fact["obligation_id"]: {
                "id": fact["obligation_id"], "party_type": "pos_receivable",
                "driver_review_event_id": EVENT_ID, "confirmed": "200.00",
            }}
    record = {
        "_id": EVENT_ID, "user_id": OWNER, "kind": "decision",
        "decision": "approved", "approval_policy": POLICY,
        "actor_id": "synthetic-accountant", "at": "2026-12-15T04:00:00Z",
        "note": "PRIVATE_NOTE", "review_snapshot": original,
        "fact": fact, "posting_status": mode,
        "result": result,
    }
    if mode == "posted":
        record["posting_result"] = {
            "status": "posted", "event_id": EVENT_ID,
            "movement_id": fact["movement_id"],
            "obligation_id": fact["obligation_id"],
        }
    if mode == "pending_accounting":
        record["posting_result"] = {"status": "pending_accounting", "event_id": EVENT_ID}
    record["seal"] = decision_seal(record)
    state = {
        "owner_id": OWNER, "revision": 4, "movements": movements,
        "driver_payment_review_facts": {EVENT_ID: fact} if fact else {},
        "engine": {"obligations": obligations},
    }
    return source, record, state


def decision_seal(row):
    return digest({k: v for k, v in row.items() if k not in {
        "_id", "seal", "fact", "posting_status", "posting_note",
        "posting_result", "posted_at",
    }})


class Cursor:
    def __init__(self, entries):
        self.entries = entries
        self.cap = None

    def limit(self, cap):
        self.cap = cap
        return self

    async def to_list(self, cap):
        assert self.cap == cap == 2
        return deepcopy(self.entries[:cap])


class Collection:
    def __init__(self, items):
        self.items = items
        self.queries = []
        self.tamper_second = False

    def find(self, query, *args, max_time_ms):
        self.queries.append((deepcopy(query), deepcopy(args), max_time_ms))
        out = [row for row in self.items if row.get("user_id") == query.get("user_id")]
        if self.tamper_second and len(self.queries) == 2:
            out = deepcopy(out)
            if out:
                out[0]["status" if "status" in out[0] else "decision"] = "changed"
        return Cursor(out)


class DB:
    def __init__(self, mode="queued", method="bank_transfer"):
        self.review, self.event, self.state = sample(mode, method)
        self.rows = {
            probe.REVIEWS: Collection([self.review]),
            probe.EVENTS: Collection([self.event]),
        }
        self.state_reads = 0
        self.state_tamper_second = False

    def __getitem__(self, name):
        assert name in self.rows
        return self.rows[name]


def mock_originals(monkeypatch):
    bs = types.ModuleType("operational_balance_store")
    bs.digest = digest
    manual = types.ModuleType("operational_manual_receipt_review")
    manual.decision_seal = decision_seal
    financial = types.ModuleType("operational_financial_position_state")

    async def read_financial_position_state(db, owner):
        assert owner == OWNER
        db.state_reads += 1
        out = deepcopy(db.state)
        if db.state_tamper_second and db.state_reads == 2:
            out["revision"] += 1
        return out

    financial.read_financial_position_state = read_financial_position_state
    report = types.ModuleType("operational_driver_review_report")

    def validated_review_facts(state):
        result = []
        for val in state.get("driver_payment_review_facts", {}).values():
            if not val:
                continue
            if val.get("movement_id"):
                matching = [x for x in state["movements"]
                            if x.get("id") == val["movement_id"]
                            and x.get("driver_review_event_id") == val["id"]
                            and x.get("amount") == val.get("amount")]
                if len(matching) != 1:
                    continue
            else:
                effect = state["engine"]["obligations"].get(val.get("obligation_id"))
                if not effect or effect.get("driver_review_event_id") != val["id"]:
                    continue
            result.append(deepcopy(val))
        return result, []

    report.validated_review_facts = validated_review_facts
    monkeypatch.setitem(sys.modules, "operational_balance_store", bs)
    monkeypatch.setitem(sys.modules, "operational_manual_receipt_review", manual)
    monkeypatch.setitem(sys.modules, "operational_financial_position_state", financial)
    monkeypatch.setitem(sys.modules, "operational_driver_review_report", report)


async def inspect(db, *, owner=OWNER, bound=OWNER, review=REVIEW, authorized=None):
    async def can():
        return owner if authorized is None else next(authorized)

    return await probe.read_one_durable_manual_courier_receipt(
        db, owner_id=owner, bound_owner_id=bound,
        authorize_owner=can, review_id=review,
    )


def test_default_off_no_db_or_permission_calls(monkeypatch):
    monkeypatch.delenv(probe.FLAG, raising=False)
    db = DB()
    result = asyncio.run(inspect(db))
    assert result["enabled"] is False
    assert all(not x.queries for x in db.rows.values())
    assert db.state_reads == 0


@pytest.mark.parametrize("mode,expected,status", [
    ("queued", "manual_receipt_approved_accounting_queued", "awaiting_execution"),
    ("pending_accounting", "manual_receipt_approved_accounting_pending", "needs_review"),
])
def test_signed_acknowledgement_does_not_fabricate_posted_financial_effect(
    monkeypatch, mode, expected, status,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB(mode)
    result = asyncio.run(inspect(db))
    assert result["reason_code"] == expected
    assert result["status"] == status
    assert result["one_original_acknowledgement_verified"] is True
    assert result["one_saved_operational_effect_verified"] is False
    assert result["one_native_v2_journal_verified"] is False
    assert result["external_bank_or_pos_settlement_verified"] is False
    assert result["coverage"] == "partial" and result["count"] is None
    assert db.state_reads == 0


@pytest.mark.parametrize("method,kind", [
    ("bank_transfer", "saved_operational_bank_movement_unmatched_statement"),
    ("card_terminal", "saved_operational_pos_receivable"),
])
def test_posted_proves_only_one_saved_operational_bank_or_pos_effect(
    monkeypatch, method, kind,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("posted", method)
    result = asyncio.run(inspect(db))
    assert result["status"] == "verified_partial"
    assert result["one_saved_operational_effect_verified"] is True
    assert result["effect_kind"] == kind
    assert result["one_native_v2_journal_verified"] is False
    assert result["external_bank_or_pos_settlement_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert db.state_reads == 2


@pytest.mark.parametrize("scope,field,value", [
    ("review", "status", "pending"),
    ("review", "financial_source", "operational"),
    ("review", "accounting_posting_status", "posted"),
    ("review", "manual_approval_policy", "other"),
    ("review", "amount", "207.00"),
    ("review", "receipt_reference", "ANOTHER_RECEIPT"),
    ("review", "bank_account_id", "ANOTHER_ACCOUNT"),
    ("review", "manual_approval_event_id", "wrong"),
    ("event", "decision", "rejected"),
    ("event", "seal", "wrong"),
    ("event", "actor_id", ""),
    ("event", "approval_policy", "incorrect"),
    ("event", "posting_status", "posted"),
])
def test_malformed_ack_is_needs_review_and_never_posted(
    monkeypatch, scope, field, value,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("queued")
    if scope == "review":
        db.review[field] = value
    else:
        db.event[field] = value
    out = asyncio.run(inspect(db))
    assert out["one_saved_operational_effect_verified"] is False
    assert out["status"] == "needs_review"
    assert "not_posted" not in repr(out)


@pytest.mark.parametrize("field,value", [
    ("status", "queued"),
    ("accounting_posting_status", "pending_accounting"),
    ("amount", "207.00"),
    ("manual_approval_event_id", "wrong"),
])
def test_posted_original_status_or_identity_conflict_never_certified(
    monkeypatch, field, value,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("posted")
    db.review[field] = value
    out = asyncio.run(inspect(db))
    assert out["status"] == "needs_review"
    assert out["one_saved_operational_effect_verified"] is False


def test_changed_source_during_read_is_rejected(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB()
    db.rows[probe.REVIEWS].tamper_second = True
    with pytest.raises(ValueError, match="source or acknowledgement changed"):
        asyncio.run(inspect(db))


def test_changed_effect_during_second_read_is_rejected(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("posted")
    db.state_tamper_second = True
    with pytest.raises(ValueError, match="posted effect changed"):
        asyncio.run(inspect(db))


def test_revoked_owner_between_before_and_after_fails_closed(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB()
    with pytest.raises(ValueError, match="revoked"):
        asyncio.run(inspect(db, authorized=iter([OWNER, "revoked"])))


def test_foreign_owner_cannot_read_original_manual_review(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB()
    out = asyncio.run(inspect(db, owner="foreign", bound="foreign"))
    assert out["status"] == "source_unavailable"
    assert out["one_original_acknowledgement_verified"] is False
    assert db.state_reads == 0


def test_bounded_ambiguous_manual_event_fails_closed(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB()
    db.rows[probe.EVENTS].items.append(deepcopy(db.event))
    with pytest.raises(ValueError, match="ambiguous"):
        asyncio.run(inspect(db))


@pytest.mark.parametrize("owner,bound,ref", [
    ("", OWNER, REVIEW), ("foreign", OWNER, REVIEW),
    (OWNER, OWNER, ""), (OWNER, OWNER, "bad\nreceipt"),
])
def test_invalid_owner_binding_cannot_read_any_record(monkeypatch, owner, bound, ref):
    monkeypatch.setenv(probe.FLAG, "1")
    db = DB()
    with pytest.raises(ValueError, match="binding"):
        asyncio.run(inspect(db, owner=owner, bound=bound, review=ref))
    assert all(not x.queries for x in db.rows.values())


def test_no_private_ids_amounts_notes_returned(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("posted")
    out = asyncio.run(inspect(db))
    for secret in (REVIEW, ASSIGN, ORDER, DRIVER, EVENT_ID, "200.00",
                   "PRIVATE_NOTE", "PRIVATE_TOKEN", "PRIVATE_URL", "PRIVATE_BANK"):
        assert secret not in repr(out)


@pytest.mark.parametrize("mode", ["queued", "pending_accounting", "posted"])
@pytest.mark.parametrize("field,value", [
    ("receipt_reference", "different-original-token"),
    ("bank_account_id", "another-bank-identity"),
])
def test_original_signed_receipt_and_account_reference_cannot_drift(
    monkeypatch, mode, field, value,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB(mode)
    db.review[field] = value
    out = asyncio.run(inspect(db))
    assert out["status"] == "needs_review"
    assert out["one_original_acknowledgement_verified"] is False
    assert out["one_saved_operational_effect_verified"] is False
    assert out["financial_posting_performed"] is False


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
@pytest.mark.parametrize("field,value", [
    ("event_id", "another-payment-event"),
    ("movement_id", "unrelated-movement"),
    ("obligation_id", "unrelated-obligation"),
    ("status", "pending_accounting"),
])
def test_posted_accounting_result_must_name_exact_saved_effect(
    monkeypatch, method, field, value,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("posted", method)
    db.event["posting_result"][field] = value
    out = asyncio.run(inspect(db))
    assert out["status"] == "needs_review"
    assert out["one_saved_operational_effect_verified"] is False


@pytest.mark.parametrize("field,value", [
    ("event_id", "unrelated-payment"),
    ("movement_id", "not-null"),
    ("obligation_id", "not-null"),
    ("status", "posted"),
])
def test_pending_accounting_must_link_only_its_original_pending_event(
    monkeypatch, field, value,
):
    monkeypatch.setenv(probe.FLAG, "1")
    mock_originals(monkeypatch)
    db = DB("pending_accounting")
    db.event["posting_result"][field] = value
    out = asyncio.run(inspect(db))
    assert out["status"] == "needs_review"
    assert out["one_original_acknowledgement_verified"] is False
    assert out["one_saved_operational_effect_verified"] is False


def test_manual_saved_review_projection_never_reads_sensitive_note_or_url():
    for name in ("receipt_reference", "bank_account_id"):
        assert probe.REVIEW_FIELDS[name] == 1
    for name in ("receipt_url", "review_note", "accounting_posting_note",
                 "customer_phone", "bank_name_snapshot"):
        assert name not in probe.REVIEW_FIELDS
