"""Synthetic-only, no-financial-write tests of one V2 supplier payment readback."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import sys
import types

import pytest

import operational_monitor_one_supplier_payment_gl as probe

OWNER = "synthetic-owner"
OP = "supplier-payment:" + "a" * 64
GID = "mz2j-supplier-payment-group"
SUPPLIER = "supplier-a"
BANK = "account-a"


def operation(**changes):
    out = {
        "user_id": OWNER, "id": OP, "status": "succeeded",
        "supplier_entity_id": SUPPLIER, "txn_group_id": GID,
        "request": {"amount": "123.45", "paid_from_account_id": BANK,
                    "payment_date": "2026-12-14", "notes": "PRIVATE_NOTES"},
        "result": {"txn_group_id": GID, "ledger_backend": "v2",
                   "supplier_entity_id": SUPPLIER,
                   "operation": {"id": OP, "status": "succeeded"}},
        "supplier_name": "PRIVATE_SUPPLIER", "phone": "PRIVATE_PHONE",
    }
    out.update(changes)
    return out


def journal():
    return {
        "group": {
            "user_id": OWNER, "txn_group_id": GID,
            "idempotency_key": OP, "txn_type": "supplier_payment",
            "source": "supplier_payment", "status": "posted",
            "currency": "SAR", "reversal_of_txn_group_id": None,
            "effective_at": "2026-12-13T21:00:00.000000Z",
            "metadata": {
                "payment_operation_id": OP, "supplier_entity_id": SUPPLIER,
                "notes": "PRIVATE_FINANCE_NOTES",
                "accounting_at": "2026-12-13T21:00:00+00:00",
            },
        },
        "entries": [{
            "leg_key": key, "user_id": OWNER, "txn_group_id": GID,
            "entity_type": typ, "entity_id": ent, "sub_account": sub,
            "entry_type": "supplier_payment", "side": side,
            "amount_minor": 12345, "currency": "SAR", "status": "posted",
            "metadata": {"payment_operation_id": OP, "supplier_entity_id": SUPPLIER},
        } for key,typ,ent,sub,side in (
            ("supplier", "supplier", SUPPLIER, "payable", "debit"),
            ("bank", "bank", BANK, "main", "credit"),
        )],
        "audit": [{"digest": "PRIVATE_AUDIT_PROOF"}],
    }


class Collection:
    def __init__(self, row):
        self.row = row
        self.queries = []
        self.changed_second = False

    async def find_one(self, selector, projection, *, max_time_ms):
        self.queries.append((deepcopy(selector), deepcopy(projection), max_time_ms))
        if self.row is None or self.row.get("user_id") != selector.get("user_id"):
            return None
        value = deepcopy(self.row)
        if self.changed_second and len(self.queries) == 2:
            value["status"] = "failed"
        return value


class DB:
    def __init__(self, row=None):
        self.collection = Collection(operation() if row is None else row)
        self.names = []

    def __getitem__(self, key):
        self.names.append(key)
        assert key == probe.OPERATIONS
        return self.collection


def native(monkeypatch, *, group=None, reversed=False, fail=False, change_second=False):
    calls = []
    saved = journal() if group is None else group
    mod = types.ModuleType("accounting_ledger_v2")

    async def read(db, *, user_id, txn_group_id):
        calls.append(("read_sealed", user_id, txn_group_id))
        if fail:
            raise ValueError("PRIVATE_LEDGER_EXCEPTION")
        record = deepcopy(saved)
        if change_second and len([x for x in calls if x[0] == "read_sealed"]) == 2:
            record["entries"][1]["amount_minor"] = 12344
        return record

    async def reversal(db, *, user_id, txn_group_id):
        calls.append(("reversal_link", user_id, txn_group_id))
        return reversed

    mod.read_bounded_verified_journal_v2 = read
    mod.has_bounded_journal_reversal_v2 = reversal
    monkeypatch.setitem(sys.modules, "accounting_ledger_v2", mod)
    return calls


async def invoke(db, *, owner=OWNER, bound=OWNER, op=OP, identity=None):
    auth = []
    values = iter([OWNER, OWNER, OWNER] if identity is None else identity)

    async def authorize():
        auth.append(True)
        return next(values)

    result = await probe.read_one_native_supplier_payment_gl(
        db, owner_id=owner, bound_owner_id=bound,
        authorize_owner=authorize, operation_id=op,
    )
    return result, auth


def test_disabled_has_no_source_or_auth_reads(monkeypatch):
    monkeypatch.delenv(probe.FLAG, raising=False)
    db = DB()
    result, calls = asyncio.run(invoke(db))
    assert result["enabled"] is False
    assert result["source_reads_performed"] is False
    assert db.names == calls == []


def test_one_real_shape_is_matched_but_not_entire_accounts(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")
    events = native(monkeypatch)
    db = DB()
    result, auth = asyncio.run(invoke(db))
    assert result["status"] == "verified"
    assert result["one_sealed_journal_verified"] is True
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["original_source_full_inventory_verified"] is False
    assert result["committed_gl_full_inventory_verified"] is False
    assert result["bank_statement_or_balance_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert auth == [True, True, True]
    assert db.names == [probe.OPERATIONS, probe.OPERATIONS]
    assert db.collection.queries == [
        ({"user_id": OWNER, "id": OP}, probe.SOURCE_FIELDS, 1500)
    ] * 2
    assert events == [("read_sealed", OWNER, GID), ("reversal_link", OWNER, GID)] * 2
    assert "request.notes" not in probe.SOURCE_FIELDS
    assert "supplier_name" not in probe.SOURCE_FIELDS


@pytest.mark.parametrize("key,value", [
    ("status", "pending"), ("status", "failed"),
    ("status", "recovery_required"), ("status", "other"),
])
def test_nonfinal_source_never_loads_journal(monkeypatch,key,value):
    monkeypatch.setenv(probe.FLAG,"1")
    events=native(monkeypatch)
    result,_=asyncio.run(invoke(DB(row=operation(**{key:value}))))
    assert result["status"]=="needs_review"
    assert result["one_sealed_journal_verified"] is False
    assert events == []


@pytest.mark.parametrize("variant", [
    lambda j: j["entries"][0].update(amount_minor=1),
    lambda j: j["entries"][1].update(side="debit"),
    lambda j: j["entries"][1].update(entity_id="different-bank"),
    lambda j: j["entries"][0].update(entity_id="another-supplier"),
    lambda j: j["entries"][0].update(leg_key="bank"),
    lambda j: j["group"].update(idempotency_key="unrelated"),
    lambda j: j["group"].update(txn_type="supplier_invoice"),
    lambda j: j["group"].update(source="wrong-source"),
    lambda j: j["group"]["metadata"].update(payment_operation_id="else"),
    lambda j: j["entries"][1]["metadata"].update(supplier_entity_id="else"),
    lambda j: j["entries"].append(j["entries"][0]),
])
def test_wrong_gl_leg_owner_link_or_amount_is_needs_review(monkeypatch,variant):
    monkeypatch.setenv(probe.FLAG,"1")
    j=journal()
    variant(j)
    native(monkeypatch,group=j)
    result,_=asyncio.run(invoke(DB()))
    assert result["status"]=="needs_review"
    assert result["one_sealed_journal_verified"] is False
    assert "not_posted" not in repr(result)


def test_reversed_journal_is_review_not_automatic_replay(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch,reversed=True)
    result,_=asyncio.run(invoke(DB()))
    assert result["status"] == "needs_review"
    assert result["one_sealed_journal_verified"] is False


def test_native_integrity_failure_is_review_without_leak(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch,fail=True)
    result,_=asyncio.run(invoke(DB()))
    assert result["status"]=="needs_review"
    assert "PRIVATE_LEDGER_EXCEPTION" not in repr(result)


def test_changed_ledger_between_two_sealed_reads_fails_closed(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch,change_second=True)
    with pytest.raises(ValueError,match="journal changed"):
        asyncio.run(invoke(DB()))


def test_changed_original_source_during_sealed_check_fails_closed(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch)
    db=DB()
    db.collection.changed_second=True
    with pytest.raises(ValueError,match="source changed"):
        asyncio.run(invoke(db))


def test_revoked_owner_during_verification_fails_closed(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch)
    with pytest.raises(ValueError,match="revoked"):
        asyncio.run(invoke(DB(),identity=[OWNER,"revoked"]))


@pytest.mark.parametrize("owner,bound,op", [
    ("wrong-owner",OWNER,OP), ("",OWNER,OP),
    (OWNER,OWNER,""), (OWNER,OWNER,"supplier-payment:bad"),
    (OWNER,OWNER,"supplier-payment:"+"A"*64),
])
def test_invalid_tenant_or_op_never_uses_database(monkeypatch,owner,bound,op):
    monkeypatch.setenv(probe.FLAG,"1")
    db=DB()
    with pytest.raises(ValueError,match="binding"):
        asyncio.run(invoke(db,owner=owner,bound=bound,op=op))
    assert db.names==[]


def test_foreign_owner_binding_cannot_resolve_original_payment(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch)
    db=DB()
    foreign="synthetic-foreign"
    result,_=asyncio.run(invoke(db,owner=foreign,bound=foreign,identity=[foreign, foreign]))
    assert result["status"]=="source_unavailable"
    assert result["one_sealed_journal_verified"] is False
    assert db.names==[probe.OPERATIONS]


def test_succeeded_without_group_is_unknown_without_gl_read(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    calls=native(monkeypatch)
    result,_=asyncio.run(invoke(DB(row=operation(txn_group_id=None))))
    assert result["status"]=="needs_review"
    assert calls==[]


def test_verified_reply_cannot_leak_payment_or_bank_private_values(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch)
    result,_=asyncio.run(invoke(DB()))
    serialized=repr(result)
    for secret in (OP,GID,SUPPLIER,BANK,"123.45","PRIVATE_NOTES","PRIVATE_PHONE",
                   "PRIVATE_AUDIT_PROOF"):
        assert secret not in serialized


def test_source_id_must_be_opaque_not_original_op(monkeypatch):
    monkeypatch.setenv(probe.FLAG,"1")
    native(monkeypatch)
    result,_=asyncio.run(invoke(DB()))
    assert result["source_id"].startswith("supplier-payment-proof:")
    assert OP not in result["source_id"]


@pytest.mark.parametrize("invalid_date", [
    "2026-12-13", "2026-12-15", "2026-02-30",
    "2026/12/14", "2026-12-14T00:00:00Z", "",
])
def test_mismatched_or_invalid_original_business_date_fails_closed(
    monkeypatch, invalid_date,
):
    monkeypatch.setenv(probe.FLAG, "1")
    native(monkeypatch)
    source = operation(request={
        "amount": "123.45", "paid_from_account_id": BANK,
        "payment_date": invalid_date,
    })
    out, _ = asyncio.run(invoke(DB(row=source)))
    assert out["status"] == "needs_review"
    assert out["one_sealed_journal_verified"] is False
    assert out["financial_posting_performed"] is False


@pytest.mark.parametrize("change", [
    lambda item: item["group"].update(effective_at="2026-12-14T00:00:00.000000Z"),
    lambda item: item["group"]["metadata"].update(accounting_at="2026-12-14T00:00:00Z"),
    lambda item: item["group"]["metadata"].update(accounting_at="2026-12-13T21:00:00"),
])
def test_sealed_group_date_or_original_metadata_cannot_disagree(
    monkeypatch, change,
):
    monkeypatch.setenv(probe.FLAG, "1")
    j = journal()
    change(j)
    native(monkeypatch, group=j)
    out, _ = asyncio.run(invoke(DB()))
    assert out["status"] == "needs_review"
    assert out["one_sealed_journal_verified"] is False


def test_original_riyadh_midnight_maps_to_utc_previous_day_without_host_timezone():
    assert probe._expected_utc_payment_instant("2026-12-14") == (
        "2026-12-13T21:00:00.000000Z"
    )
    assert probe._utc_text("2026-12-13T21:00:00+00:00") == (
        "2026-12-13T21:00:00.000000Z"
    )
    assert probe._utc_text("2026-12-13T21:00:00") is None


@pytest.mark.parametrize("invalid_metadata", [None, [], "not-a-dict"])
def test_malformed_sealed_group_metadata_is_review_not_uncaught_error(
    monkeypatch, invalid_metadata,
):
    monkeypatch.setenv(probe.FLAG, "1")
    j = journal()
    j["group"]["metadata"] = invalid_metadata
    native(monkeypatch, group=j)
    out, _ = asyncio.run(invoke(DB()))
    assert out["status"] == "needs_review"
    assert out["one_sealed_journal_verified"] is False
    assert "not_posted" not in repr(out)
