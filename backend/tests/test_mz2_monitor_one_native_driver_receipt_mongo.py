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
from accounting_ledger_v2 import bounded_order_evidence_indexes_v2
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
    # LOCAL TEST DB ONLY: the canonical bounded/reversal read path requires
    # its opt-in index. The original native shipping fixture sets up general
    # accounting indexes but NOT this extra one-source read-only index.
    # Never invoke install=True from the observer or production/stage.
    await bounded_order_evidence_indexes_v2(db, install=True)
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
            trace = {}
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
                "native_source_proof": _proof(OWNER, review, receipt_row, ev, journal, bank_row, _test_trace=trace),
            })
            diag["failed_proof_stage"] = trace.get("failed_stage")
            # Compare the *exact bounded projections* that the observer sees.
            # Only Boolean values and categorical error class leave this test.
            from operational_monitor_one_native_driver_receipt_v2 import (
                REVIEW_FIELDS, RECEIPT_FIELDS, BANK_FIELDS,
            )
            projected_review = await db.store_delivery_payment_reviews.find_one(
                {"user_id": OWNER, "id": review["id"]}, REVIEW_FIELDS,
            )
            projected_receipt = await db.store_delivery_receipts.find_one(
                {"user_id": OWNER, "assignment_id": review["assignment_id"]}, RECEIPT_FIELDS,
            )
            projected_bank = None
            if bank_row is not None:
                projected_bank = await db.mz2_daily_movements.find_one(
                    {"user_id": OWNER, "id": bank_row["id"]}, BANK_FIELDS,
                )
            trace_projected = {}
            diag["projected_source_proof"] = _proof(
                OWNER, projected_review, projected_receipt, ev, journal,
                projected_bank, _test_trace=trace_projected,
            )
            diag["projected_failure_stage"] = trace_projected.get("failed_stage")
            from accounting_ledger_v2 import has_bounded_journal_reversal_v2
            try:
                diag["reversal_not_detected"] = not await has_bounded_journal_reversal_v2(
                    db, user_id=OWNER, txn_group_id=posted["txn_group_id"],
                )
            except Exception as error:
                diag["reversal_reader_exception_type"] = type(error).__name__
            # All diagnostics below are synthetic fixture-only boolean tests.
            # Never print names/IDs/amounts/account numbers or source documents.
            from operational_monitor_one_native_driver_receipt_v2 import _money, _id
            expected_key = digest([OWNER, "driver-review", review["id"], review.get("revision", 1)])
            diag.update({
                "review_owner": review.get("user_id") == OWNER,
                "review_event_id_valid": review.get("financial_event_id") == expected_key,
                "review_manual_ack_absent": review.get("manual_approval_event_id") is None,
                "review_currency_sar": review.get("currency", "SAR") == "SAR",
                "event_owner": (ev or {}).get("user_id") == OWNER,
                "event_kind": (ev or {}).get("kind") == "driver_payment_review",
                "event_decision": (ev or {}).get("decision") == "approved",
                "event_review_id": (ev or {}).get("review_id") == review.get("id"),
                "event_review_revision": (ev or {}).get("review_revision") == review.get("revision",1),
                "event_assignment": (ev or {}).get("assignment_id") == review.get("assignment_id"),
                "event_driver": (ev or {}).get("party_id") == review.get("driver_id"),
                "event_party_type": (ev or {}).get("party_type") == "store_driver",
                "event_order_id": str((ev or {}).get("order_id")) == str(review.get("order_id")),
                "event_order_number": str((ev or {}).get("order_number")) == str(review.get("order_number")),
                "event_method": (ev or {}).get("payment_method") == review.get("payment_method"),
                "event_receipt_ref": (ev or {}).get("receipt_reference") == review.get("receipt_reference"),
                "event_amount": _money((ev or {}).get("amount")) == _money(review.get("amount")),
                "event_review_idempotency": (ev or {}).get("review_idempotency_key") == expected_key,
                "event_group": (ev or {}).get("txn_group_id") == posted["txn_group_id"],
                "receipt_owner": (receipt_row or {}).get("user_id") == OWNER,
                "receipt_assignment": (receipt_row or {}).get("assignment_id") == review.get("assignment_id"),
                "receipt_driver": (receipt_row or {}).get("driver_id") == review.get("driver_id"),
                "receipt_token": (receipt_row or {}).get("token") == review.get("receipt_reference"),
                "receipt_bound": (receipt_row or {}).get("status") == "bound",
                "receipt_digest_hex": isinstance((receipt_row or {}).get("sha256"), str) and
                    len(receipt_row["sha256"]) == 64,
                "dest_owner": dest.get("user_id") == OWNER,
                "dest_status": dest.get("status") == "verified",
                "dest_currency": dest.get("currency") == "SAR",
                "dest_kind": dest.get("destination_kind") == ("bank" if method == "bank_transfer" else "pos_receivable"),
                "dest_amount": _money(dest.get("amount")) == _money(review.get("amount")),
                "dest_receipt_hash": dest.get("receipt_hash") == (receipt_row or {}).get("sha256"),
                "dest_account_id": _id(dest.get("financial_account_id")),
                "dest_entity_id": _id(dest.get("entity_id")),
                "dest_entity_type": _id(dest.get("entity_type")),
                "dest_sub_account": _id(dest.get("sub_account")),
                "journal_group_owner": group.get("user_id") == OWNER,
                "journal_group_id": group.get("txn_group_id") == posted["txn_group_id"],
                "journal_group_status": group.get("status") == "posted",
                "journal_group_currency": group.get("currency") == "SAR",
                "journal_group_not_reversed": not group.get("reversal_of_txn_group_id"),
                "journal_metadata_review_id": meta.get("review_id") == review.get("id"),
                "journal_metadata_assignment": meta.get("assignment_id") == review.get("assignment_id"),
                "journal_metadata_decision": meta.get("decision") == "approved",
                "journal_metadata_method": meta.get("payment_method") == method,
                "journal_metadata_party_type": meta.get("party_type") == "store_driver",
                "journal_metadata_party_id": meta.get("party_id") == review.get("driver_id"),
                "journal_metadata_amount": _money(meta.get("amount")) == _money(review.get("amount")),
                "journal_metadata_idempotency": meta.get("review_idempotency_key") == expected_key,
                "leg_group": all(x.get("txn_group_id") == posted["txn_group_id"] for x in legs),
                "leg_currency": all(x.get("currency") == "SAR" for x in legs),
                "leg_amount_minor": all(_money(x.get("amount")) == _money(review.get("amount")) for x in legs),
                "leg_amount_int": all(type(x.get("amount_minor")) is int or
                    type(x.get("amount_minor")).__name__ == "Int64" for x in legs),
                "leg_destination_entity": any(x.get("leg_key") == "destination" and
                    x.get("entity_id") == dest.get("entity_id") for x in legs),
                "leg_destination_sub": any(x.get("leg_key") == "destination" and
                    x.get("sub_account") == dest.get("sub_account") for x in legs),
                "leg_driver_sub": any(x.get("leg_key") == "driver" and
                    x.get("sub_account") == "cod_receivable" for x in legs),
                "native_minor_is_int_subclass": all(isinstance(x.get("amount_minor"),int) for x in legs),
                "native_minor_equal_review": all(x.get("amount_minor") == _money(review.get("amount")) for x in legs),
                "event_original_id": (ev or {}).get("_id") == expected_key,
                "source_original_ids_valid": all(_id(review.get(k)) for k in (
                    "id","assignment_id","driver_id","financial_event_id","financial_txn_group_id")),
                "receipt_original_sha_hex": type((receipt_row or {}).get("sha256")) is str
                    and all(c in "0123456789abcdef" for c in receipt_row["sha256"]),
                "event_approval_at_valid": _utc((ev or {}).get("approval_at")) is not None,
                "review_idempotency_exact": review.get("financial_event_id") == expected_key,
                "journal_destination_bank_kind": dest.get("entity_type") == "bank"
                    if method == "bank_transfer" else dest.get("entity_type") not in (
                    "bank","cash","store_driver","courier","revenue","expense","tax"),
                "leg_tuples_exact": all(
                    (x.get("entity_type"),x.get("entity_id"),x.get("sub_account"),x.get("side")) ==
                    ((dest.get("entity_type"),dest.get("entity_id"),dest.get("sub_account"),"debit")
                    if x.get("leg_key")=="destination" else
                    ("store_driver",review.get("driver_id"),"cod_receivable","credit"))
                    for x in legs
                ),
                "group_metadata_source_review": meta.get("review_id") == review.get("id"),
                "group_metadata_orig_assignment": meta.get("assignment_id") == review.get("assignment_id"),
            })
            if bank_row is not None:
                diag.update({
                    "bank_owner": bank_row.get("user_id") == OWNER,
                    "bank_id": bank_row.get("id") == dest.get("bank_movement_id"),
                    "bank_status": bank_row.get("status") == "accounting_posted",
                    "bank_event": bank_row.get("accounting_event_id") == expected_key,
                    "bank_source_account": bank_row.get("bank_account_id") == dest.get("financial_account_id"),
                    "bank_direction": bank_row.get("direction") == "in",
                    "bank_amount": _money(bank_row.get("amount")) == _money(review.get("amount")),
                })
        except Exception as error:
            diag["canonical_journal_verified"] = False
            diag["canonical_reader_exception_type"] = type(error).__name__
        if method == "bank_transfer":
            diag["bank_row_exists"] = bank_row is not None
            diag["bank_action_correct"] = (bank_row or {}).get("accounting_action") == "driver_payment_review"
            diag["bank_group_matches"] = (bank_row or {}).get("accounting_txn_group_id") == posted["txn_group_id"]
        assert out["status"] == "verified_partial", {"false_checks": sorted(k for k,v in diag.items() if v is False), "reader_error_type": diag.get("canonical_reader_exception_type"), "reason": out.get("reason_code"), "proof_stage": diag.get("failed_proof_stage"), "projected_stage": diag.get("projected_failure_stage"), "reversal_reader_error": diag.get("reversal_reader_exception_type")}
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
