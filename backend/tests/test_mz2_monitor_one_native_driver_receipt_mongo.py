"""Real DISPOSABLE Mongo original native driver approval → one sealed V2 readback.

The original native accounting writer is invoked ONLY as a synthetic fixture
in test_mz2_shipping_native.db's UUID database on localhost. The monitor
performs only original owner-scoped reads, never posts or retries money.
"""
from __future__ import annotations

from hashlib import sha256
import os

import pytest
from bson import json_util

from test_mz2_shipping_native import db, OWNER
from test_mz2_driver_payment_review import (
    destination, driver_delivery, pos_opening, accept,
)
from accounting_shipping_native import recognize_cod
from accounting_driver_payment_review import review_driver_payment
from operational_monitor_one_native_driver_receipt_v2 import (
    FLAG, read_one_native_approved_courier_receipt_v2,
)

URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"


@pytest.fixture(autouse=True)
def only_disposable_loopback_mongo():
    assert os.environ.get("MZ2_TEST_MONGO_URI") == URI, "requires disposable loopback Mongo"


async def fingerprints(db):
    rows = {}
    for name in sorted(await db.list_collection_names()):
        if name.startswith("system."):
            continue
        saved = await db[name].find().to_list(500)
        canonical = sorted(json_util.dumps(row, sort_keys=True) for row in saved)
        rows[name] = sha256("\n".join(canonical).encode()).hexdigest()
    return rows


async def original_approval(db, method):
    assignment = await driver_delivery(db, method)
    await pos_opening(db)
    await recognize_cod(db, owner=OWNER, actor_id=OWNER, assignment_id=assignment)
    result = await review_driver_payment(
        db, owner=OWNER, actor_id=OWNER,
        assignment_id=assignment, payload=accept(method),
    )
    assert result["state"] == "posted"
    review = await db.store_delivery_payment_reviews.find_one(
        {"user_id": OWNER, "assignment_id": assignment},
    )
    assert review["status"] == "approved"
    assert review["financial_txn_group_id"] == result["txn_group_id"]
    return review, result


async def inspect(db, review, *, owner=OWNER, auth=None):
    async def check():
        return owner if auth is None else next(auth)
    return await read_one_native_approved_courier_receipt_v2(
        db, owner_id=owner, bound_owner_id=owner,
        authorize_owner=check, review_id=review["id"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("method,kind", [
    ("bank_transfer", "native_bank_receivable_debit"),
    ("card_terminal", "native_pos_receivable_debit"),
])
async def test_real_original_native_driver_approval_sealed_two_legs_read_only(
    db, destination, monkeypatch, method, kind,
):
    review, posted = await original_approval(db, method)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    out = await inspect(db, review)
    if out["status"] != "verified_partial":
        # Synthetic-only BOOLEAN diagnostics: never emit raw originals,
        # banking refs, amount, notes, receipt bytes, or account identity.
        from accounting_shipping_native_contract import digest
        from accounting_ledger_v2 import read_bounded_verified_journal_v2
        from operational_monitor_one_native_driver_receipt_v2 import _proof, _utc
        ev = await db.mz2_shipping_native_events_v2.find_one({
            "user_id": OWNER, "_id": review.get("financial_event_id"),
        })
        receipt_row = await db.store_delivery_receipts.find_one({
            "user_id": OWNER, "assignment_id": review["assignment_id"],
        })
        dest = (ev or {}).get("destination") or {}
        bank_row = None
        if method == "bank_transfer":
            bank_row = await db.mz2_daily_movements.find_one({
                "user_id": OWNER, "id": dest.get("bank_movement_id"),
            })
        diag = {"status_reason": out.get("reason_code"),
                "saved_review_status_posted": review.get("financial_handoff_status") == "posted",
                "receipt_approved": (receipt_row or {}).get("review_status") == "approved",
                "receipt_group_same": (receipt_row or {}).get("financial_txn_group_id") == posted["txn_group_id"],
                "event_exists": ev is not None,
                "event_sealed": ev is not None and ev.get("seal") == digest({
                    k:v for k,v in ev.items() if k not in ("_id","seal")
                }),
                "event_origin": (ev or {}).get("settlement_origin") == "driver_payment_review",
                "event_approval_at_present": bool((ev or {}).get("approval_at"))}
        try:
            journal = await read_bounded_verified_journal_v2(
                db, user_id=OWNER, txn_group_id=posted["txn_group_id"],
            )
            group, legs = journal["group"], journal["entries"]
            meta=group.get("metadata") or {}
            diag.update({
                "canonical_journal_verified": True,
                "journal_source_matches": group.get("source") == "mz2_shipping_native_v1",
                "journal_idem_matches": group.get("idempotency_key") == review["financial_event_id"],
                "journal_type_matches": group.get("txn_type") == "driver_payment_review_settlement",
                "journal_time_matches": _utc(group.get("effective_at")) == _utc((ev or {}).get("approval_at")),
                "metadata_dest_matches": meta.get("destination") == dest,
                "metadata_review_rev_matches": meta.get("review_revision") == review.get("revision",1),
                "metadata_receipt_matches": meta.get("receipt_reference") == review.get("receipt_reference"),
                "two_legs": len(legs) == 2,
                "two_leg_keys": {leg.get("leg_key") for leg in legs} == {"destination","driver"},
                "two_leg_statuses": all(leg.get("status") == "posted" for leg in legs),
                "two_leg_types": all(leg.get("entry_type") == "driver_payment_settlement" for leg in legs),
                "two_leg_owner": all(leg.get("user_id") == OWNER for leg in legs),
                "native_source_proof": _proof(OWNER, review, receipt_row, ev, journal, bank_row),
            })
        except Exception as error:
            diag["canonical_journal_verified"] = False
            diag["canonical_reader_exception_type"] = type(error).__name__
        if method == "bank_transfer":
            diag["bank_row_exists"] = bank_row is not None
            diag["bank_action_correct"] = (bank_row or {}).get("accounting_action") == "driver_payment_review"
            diag["bank_group_matches"] = (bank_row or {}).get("accounting_txn_group_id") == posted["txn_group_id"]
        assert out["status"] == "verified_partial", {"false_checks": sorted(k for k,v in diag.items() if v is False), "reader_error_type": diag.get("canonical_reader_exception_type"), "reason": out.get("reason_code")}
    assert out["one_native_v2_journal_verified"] is True
    assert out["one_original_review_and_receipt_linked"] is True
    assert out["effect_kind"] == kind
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["original_receipt_bytes_verified"] is False
    assert out["external_bank_or_pos_settlement_verified"] is False
    assert out["original_source_full_inventory_verified"] is False
    assert out["committed_gl_full_inventory_verified"] is False
    assert out["financial_posting_performed"] is False
    assert out["writes_performed"] is False
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_original_native_receipt_digest_tamper_rejected(
    db, destination, monkeypatch,
):
    review, posted = await original_approval(db, "bank_transfer")
    await db.store_delivery_receipts.update_one(
        {"user_id": OWNER, "assignment_id": review["assignment_id"]},
        {"$set": {"sha256": "a" * 64}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    out = await inspect(db, review)
    assert out["status"] == "needs_review"
    assert out["one_native_v2_journal_verified"] is False
    assert "not_posted" not in repr(out)
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_accounting_bank_movement_link_mismatch_rejected(
    db, destination, monkeypatch,
):
    review, posted = await original_approval(db, "bank_transfer")
    await db.mz2_daily_movements.update_one(
        {"user_id": OWNER, "accounting_txn_group_id": posted["txn_group_id"]},
        {"$set": {"accounting_event_id": "unrelated-review"}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    out = await inspect(db, review)
    assert out["status"] == "needs_review"
    assert out["one_native_v2_journal_verified"] is False
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_original_signed_native_event_mutation_is_not_financial_proof(
    db, destination, monkeypatch,
):
    review, posted = await original_approval(db, "card_terminal")
    await db.mz2_shipping_native_events_v2.update_one(
        {"user_id": OWNER, "_id": review["financial_event_id"]},
        {"$set": {"receipt_reference": "wrong-private-token"}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    out = await inspect(db, review)
    assert out["status"] == "needs_review"
    assert out["one_native_v2_journal_verified"] is False
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_original_other_owner_stays_unavailable(
    db, destination, monkeypatch,
):
    review, _ = await original_approval(db, "card_terminal")
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    out = await inspect(db, review, owner="synthetic-foreign")
    assert out["status"] == "source_unavailable"
    assert out["one_native_v2_journal_verified"] is False
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_native_owner_permission_revoked_mid_read(
    db, destination, monkeypatch,
):
    review, _ = await original_approval(db, "bank_transfer")
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    with pytest.raises(ValueError, match="revoked"):
        await inspect(db, review, auth=iter([OWNER, "revoked"]))
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_real_original_native_probe_switch_off_never_reads_money(
    db, destination, monkeypatch,
):
    review, _ = await original_approval(db, "card_terminal")
    before = await fingerprints(db)
    monkeypatch.delenv(FLAG, raising=False)
    calls = []

    async def check():
        calls.append(True)
        return OWNER

    result = await read_one_native_approved_courier_receipt_v2(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=check, review_id=review["id"],
    )
    assert result["enabled"] is False
    assert result["source_reads_performed"] is False
    assert calls == []
    assert await fingerprints(db) == before
