"""Synthetic owner-bound native V2 courier receipt proof, never real money."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import sys
import types

import pytest
import operational_monitor_one_native_driver_receipt_v2 as probe

OWNER = "synthetic-owner"
REVIEW = "native-driver-review-one"
ASSIGN = "assignment-one"
DRIVER = "driver-one"
ORDER = "salla-one"
RECEIPT = "private-receipt-token"
AMOUNT = "120.50"
VALUE = 12050
GID = "mz2-driver-settlement-one"


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode()).hexdigest()


KEY = digest([OWNER, "driver-review", REVIEW, 1])


def fixture(method="bank_transfer"):
    bank = method == "bank_transfer"
    src = {
        "user_id": OWNER, "id": REVIEW, "assignment_id": ASSIGN,
        "driver_id": DRIVER, "order_id": ORDER, "order_number": "1234",
        "status": "approved", "revision": 1, "payment_method": method,
        "amount": AMOUNT, "currency": "SAR", "receipt_reference": RECEIPT,
        "financial_event_id": KEY, "financial_txn_group_id": GID,
        "financial_handoff_status": "posted",
        "manual_approval_event_id": None,
        "phone": "PRIVATE_CUSTOMER_PHONE",
    }
    receipt = {
        "user_id": OWNER, "assignment_id": ASSIGN, "driver_id": DRIVER,
        "token": RECEIPT, "status": "bound", "review_status": "approved",
        "financial_txn_group_id": GID, "sha256": "e" * 64,
        "content": b"PRIVATE_RECEIPT_BYTES", "receipt_url": "PRIVATE_RECEIPT_URL",
    }
    dest = {
        "user_id": OWNER,
        "financial_account_id": "bank-f" if bank else "pos-f",
        "destination_kind": "bank" if bank else "pos_receivable",
        "entity_type": "bank" if bank else "payment_provider",
        "entity_id": "bank-f" if bank else "pos-f",
        "sub_account": "main" if bank else "receivable",
        "currency": "SAR", "amount": AMOUNT,
        "status": "verified", "receipt_hash": receipt["sha256"],
        "source_revision": "original-verified", "source_namespace": "original-source",
        "source_record_id": "PRIVATE_BANK_OR_POS_REF",
        "bank_movement_id": "bank-event-one" if bank else None,
        "verification": "bank_arrival_confirmed" if bank else "accountant_pos_review_approved",
    }
    metadata = {
        "review_id": REVIEW, "review_revision": 1, "assignment_id": ASSIGN,
        "order_id": ORDER, "order_number": "1234", "party_type": "store_driver",
        "party_id": DRIVER, "amount": AMOUNT, "payment_method": method,
        "receipt_reference": RECEIPT, "approval_actor": OWNER,
        "approval_at": "2026-12-14T19:00:00+00:00",
        "decision": "approved", "note": "PRIVATE_ACCOUNTANT_NOTE",
        "review_idempotency_key": KEY, "action": "receive_cod",
        "settlement_origin": "driver_payment_review", "evidence_id": "original-cod",
        "destination": deepcopy(dest),
    }
    event = {
        "_id": KEY, "user_id": OWNER, "kind": "driver_payment_review",
        **deepcopy(metadata),
        "request_hash": "f" * 64,
        "txn_group_id": GID, "destination": deepcopy(dest),
    }
    event["seal"] = digest({k: v for k, v in event.items() if k not in ("_id", "seal")})
    group = {
        "user_id": OWNER, "txn_group_id": GID, "idempotency_key": KEY,
        "txn_type": "driver_payment_review_settlement",
        "source": "mz2_shipping_native_v1", "status": "posted",
        "currency": "SAR", "reversal_of_txn_group_id": None,
        "effective_at": "2026-12-14T19:00:00.000000Z",
        "metadata": metadata,
    }
    legs = [{
        "user_id": OWNER, "txn_group_id": GID, "status": "posted",
        "currency": "SAR", "leg_key": key, "entry_type": "driver_payment_settlement",
        "entity_type": kind, "entity_id": ident, "sub_account": sub,
        "side": side, "amount_minor": VALUE,
    } for key,kind,ident,sub,side in (
        ("destination", dest["entity_type"], dest["entity_id"], dest["sub_account"], "debit"),
        ("driver", "store_driver", DRIVER, "cod_receivable", "credit"),
    )]
    journal = {"group": group, "entries": legs, "audit": [{"proof": "private-hash"}]}
    movement = ({
        "user_id": OWNER, "id": "bank-event-one", "status": "accounting_posted",
        "bank_account_id": "bank-f", "currency": "SAR",
        "amount": AMOUNT, "direction": "in", "accounting_event_id": KEY,
        "accounting_txn_group_id": GID, "accounting_action": "driver_payment_review",
        "account_id": "PRIVATE_BANK",
    } if bank else None)
    return src, receipt, event, journal, movement


class Cursor:
    def __init__(self, values):
        self.values = values
        self.cap = None

    def limit(self, n):
        self.cap = n
        return self

    async def to_list(self, n):
        assert n == self.cap == 2
        return deepcopy(self.values[:n])


class Collection:
    def __init__(self, rows):
        self.rows, self.queries = rows, []
        self.tamper_second = False

    def find(self, query, fields, *, max_time_ms):
        self.queries.append((deepcopy(query), deepcopy(fields), max_time_ms))
        items = deepcopy([row for row in self.rows if row.get("user_id") == query.get("user_id")])
        if self.tamper_second and len(self.queries) == 2 and items:
            items[0]["amount" if "amount" in items[0] else "status"] = "1.00"
        if fields is not None:
            allow = {k for k,v in fields.items() if v == 1}
            for i,row in enumerate(items):
                items[i] = {k: v for k,v in row.items() if k in allow}
        return Cursor(items)


class DB:
    def __init__(self, method="bank_transfer"):
        self.review, self.receipt, self.event, self.journal, self.movement = fixture(method)
        self.originals = {
            probe.REVIEWS: Collection([self.review]),
            probe.RECEIPTS: Collection([self.receipt]),
            probe.EVENTS: Collection([self.event]),
            probe.BANK: Collection([self.movement] if self.movement is not None else []),
        }

    def __getitem__(self, key):
        assert key in self.originals
        return self.originals[key]


def stubs(monkeypatch, *, reversed=False, corrupted=False):
    mod = types.ModuleType("accounting_shipping_native_contract")
    mod.digest = digest
    ledger = types.ModuleType("accounting_ledger_v2")

    async def read(db, *, user_id, txn_group_id):
        assert user_id == OWNER and txn_group_id == GID
        if corrupted:
            raise ValueError("PRIVATE_LEDGER_PROOF")
        return deepcopy(db.journal)

    async def reversal(db, *, user_id, txn_group_id):
        return reversed

    ledger.read_bounded_verified_journal_v2 = read
    ledger.has_bounded_journal_reversal_v2 = reversal
    monkeypatch.setitem(sys.modules, "accounting_shipping_native_contract", mod)
    monkeypatch.setitem(sys.modules, "accounting_ledger_v2", ledger)


async def verify(db, *, owner=OWNER, bound=OWNER, review=REVIEW, auth=None):
    async def authorize():
        return owner if auth is None else next(auth)
    return await probe.read_one_native_approved_courier_receipt_v2(
        db, owner_id=owner, bound_owner_id=bound,
        authorize_owner=authorize, review_id=review,
    )


def test_disabled_no_original_reads_or_auth(monkeypatch):
    monkeypatch.delenv(probe.FLAG, raising=False)
    db=DB()
    result=asyncio.run(verify(db))
    assert result["enabled"] is False
    assert all(not col.queries for col in db.originals.values())


@pytest.mark.parametrize("method,kind", [
    ("bank_transfer", "native_bank_receivable_debit"),
    ("card_terminal", "native_pos_receivable_debit"),
])
def test_original_approved_review_matches_exact_two_legs_of_sealed_v2(monkeypatch,method,kind):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    db=DB(method)
    result=asyncio.run(verify(db))
    assert result["status"]=="verified_partial"
    assert result["one_native_v2_journal_verified"] is True
    assert result["one_original_review_and_receipt_linked"] is True
    assert result["effect_kind"]==kind
    assert result["coverage"]=="partial" and result["count"] is None
    assert result["external_bank_or_pos_settlement_verified"] is False
    assert result["original_receipt_bytes_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    for col in db.originals.values():
        assert all(q[2] == 1500 for q in col.queries)
    assert "content" not in probe.RECEIPT_FIELDS
    assert "receipt_url" not in probe.RECEIPT_FIELDS


@pytest.mark.parametrize("target,field,value", [
    ("review","financial_handoff_status","queued"),
    ("review","status","pending"),
    ("review","manual_approval_event_id","manual-ack"),
    ("review","financial_txn_group_id","wrong-group"),
    ("review","amount","120.51"),
    ("receipt","financial_txn_group_id","other-group"),
    ("receipt","sha256","invalid"),
    ("event","decision","rejected"),
    ("event","receipt_reference","different-source"),
    ("event","seal","corrupted"),
    ("event","txn_group_id","different-group"),
    ("movement","accounting_action","other-action"),
])
def test_source_or_seal_mismatch_does_not_certify_posting(monkeypatch,target,field,value):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    db=DB()
    getattr(db,target)[field]=value
    db.originals[{"review":probe.REVIEWS,"receipt":probe.RECEIPTS,
                  "event":probe.EVENTS,"movement":probe.BANK}[target]].rows=[getattr(db,target)]
    out=asyncio.run(verify(db))
    assert out["one_native_v2_journal_verified"] is False
    assert out["status"]=="needs_review"
    assert "not_posted" not in repr(out)


@pytest.mark.parametrize("change", [
    lambda j: j["group"].update(source="wrong-source"),
    lambda j: j["group"].update(idempotency_key="wrong"),
    lambda j: j["group"].update(txn_type="driver_pos_bank_settlement"),
    lambda j: j["group"].update(effective_at="2026-12-14T00:00:00Z"),
    lambda j: j["entries"][0].update(amount_minor=12049),
    lambda j: j["entries"][1].update(side="debit"),
    lambda j: j["entries"][0].update(entity_type="bank", entity_id="different-bank"),
    lambda j: j["entries"].append(j["entries"][0]),
])
def test_journal_group_or_exact_bank_driver_legs_cannot_mismatch(monkeypatch,change):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    db=DB()
    change(db.journal)
    out=asyncio.run(verify(db))
    assert out["one_native_v2_journal_verified"] is False
    assert out["status"]=="needs_review"


def test_reversed_or_unverified_original_journal_cannot_be_certified(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    for options in ({"reversed":True},{"corrupted":True}):
        stubs(monkeypatch,**options)
        out=asyncio.run(verify(DB()))
        assert out["status"]=="needs_review"
        assert out["one_native_v2_journal_verified"] is False


def test_original_receipt_cannot_be_duplicated(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    db=DB()
    db.originals[probe.RECEIPTS].rows.append(deepcopy(db.receipt))
    with pytest.raises(ValueError,match="ambiguous"):
        asyncio.run(verify(db))


def test_revocation_during_original_sealed_read_rejects(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    with pytest.raises(ValueError,match="revoked"):
        asyncio.run(verify(DB(),auth=iter([OWNER,"revoked"])))


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
@pytest.mark.parametrize("boundary", [
    "read_bounded_verified_journal_v2", "has_bounded_journal_reversal_v2",
])
def test_permission_revoked_during_final_journal_read_rejects(monkeypatch, method, boundary):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB(method)
    before = {name: deepcopy(col.rows) for name, col in db.originals.items()}
    authorization = {"allowed": True}
    ledger = sys.modules["accounting_ledger_v2"]
    original_read = getattr(ledger, boundary)
    reads = 0

    async def revoke_during_final_read(*args, **kwargs):
        nonlocal reads
        result = await original_read(*args, **kwargs)
        reads += 1
        if reads == 2:
            authorization["allowed"] = False
        return result

    async def authorize():
        return OWNER if authorization["allowed"] else "revoked"

    async def inspect():
        return await probe.read_one_native_approved_courier_receipt_v2(
            db, owner_id=OWNER, bound_owner_id=OWNER,
            authorize_owner=authorize, review_id=REVIEW,
        )

    monkeypatch.setattr(ledger, boundary, revoke_during_final_read)
    with pytest.raises(ValueError, match="authorization revoked"):
        asyncio.run(inspect())
    assert {name: col.rows for name, col in db.originals.items()} == before


def test_source_changed_between_two_readbacks_fails_closed(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    db=DB()
    db.originals[probe.REVIEWS].tamper_second=True
    with pytest.raises(ValueError,match="changed during read"):
        asyncio.run(verify(db))


def test_other_owner_cannot_read_original_review(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    db=DB()
    out=asyncio.run(verify(db,owner="foreign",bound="foreign"))
    assert out["status"]=="source_unavailable"
    assert out["one_native_v2_journal_verified"] is False


@pytest.mark.parametrize("owner,bound,rid",[
    ("",OWNER,REVIEW),("other",OWNER,REVIEW),
    (OWNER,OWNER,""),(OWNER,OWNER,"bad\nref"),
])
def test_invalid_identity_refuses_before_source_reads(monkeypatch,owner,bound,rid):
    monkeypatch.setenv(probe.FLAG,"1")
    db=DB()
    with pytest.raises(ValueError,match="binding"):
        asyncio.run(verify(db,owner=owner,bound=bound,review=rid))
    assert all(not col.queries for col in db.originals.values())


def test_private_receipt_bank_and_order_source_details_not_exposed(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    stubs(monkeypatch)
    out=asyncio.run(verify(DB()))
    for v in (REVIEW,ASSIGN,DRIVER,ORDER,RECEIPT,GID,KEY,AMOUNT,
              "PRIVATE_RECEIPT_BYTES","PRIVATE_RECEIPT_URL","PRIVATE_CUSTOMER_PHONE",
              "PRIVATE_ACCOUNTANT_NOTE","PRIVATE_BANK_OR_POS_REF"):
        assert v not in repr(out)


class NativeBsonInt64Like(int):
    """Mimic bson.Int64's int subclass in the dependency-free focused suite."""


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_native_bson_int64_like_halalas_subclass_is_accepted(monkeypatch, method):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB(method)
    for leg in db.journal["entries"]:
        leg["amount_minor"] = NativeBsonInt64Like(VALUE)
    out = asyncio.run(verify(db))
    assert out["status"] == "verified_partial"
    assert out["one_native_v2_journal_verified"] is True


@pytest.mark.parametrize("invalid", [True, False, 12050.0, "12050", None])
def test_noninteger_halalas_never_valid_even_if_equal_to_numeric_amount(monkeypatch, invalid):
    monkeypatch.setenv(probe.FLAG, "1")
    stubs(monkeypatch)
    db = DB()
    db.journal["entries"][0]["amount_minor"] = invalid
    out = asyncio.run(verify(db))
    assert out["status"] == "needs_review"
    assert out["one_native_v2_journal_verified"] is False
