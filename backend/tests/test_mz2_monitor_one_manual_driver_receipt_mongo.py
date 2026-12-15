"""Disposable loopback real-Mongo manual receipt ACK vs posted-effect tests.

The original approved accountant workflow writes only fixture rows in one
UUID localhost database. The monitoring diagnostic NEVER writes or invokes
approve/process_one. Production original-owner data is not contacted.
"""
from __future__ import annotations

from hashlib import sha256
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from bson import json_util
from motor.motor_asyncio import AsyncIOMotorClient

from test_store_delivery_noncash_review import seed, NOW
from operational_manual_receipt_review import approve, process_one
from operational_monitor_one_manual_driver_receipt import (
    FLAG, read_one_durable_manual_courier_receipt,
)

URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"
OWNER = "owner"


@pytest_asyncio.fixture
async def isolated_db():
    assert os.environ.get("MZ2_TEST_MONGO_URI") == URI, "only disposable loopback Mongo"
    client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=5000)
    db = client["manual_courier_monitor_" + uuid4().hex]
    try:
        assert (await client.admin.command("hello")).get("setName") == "monitoracceptance"
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


async def snapshots(db):
    state = {}
    for collection in sorted(await db.list_collection_names()):
        if collection.startswith("system."):
            continue
        rows = await db[collection].find().to_list(500)
        strings = sorted(json_util.dumps(row, sort_keys=True) for row in rows)
        state[collection] = sha256("\n".join(strings).encode()).hexdigest()
    return state


async def original_ack(db, method):
    assignment, _ = await seed(db, method)
    ack = await approve(db, principal={"id": OWNER},
                        assignment_id=assignment, clock=NOW)
    assert ack["decision"] == "approved"
    assert ack["state"] == "manually_approved"
    review = await db.store_delivery_payment_reviews.find_one(
        {"user_id": OWNER, "assignment_id": assignment})
    assert review["status"] == "approved"
    assert review["financial_source"] == "manual"
    assert review["accounting_posting_status"] == "queued"
    assert review["manual_approval_event_id"] == ack["event_id"]
    return review, ack


async def run_read(db, review, *, owner=OWNER, authorization=None):
    async def fresh():
        return owner if authorization is None else next(authorization)
    return await read_one_durable_manual_courier_receipt(
        db, owner_id=owner, bound_owner_id=owner,
        authorize_owner=fresh, review_id=review["id"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
async def test_original_durable_ack_waits_for_accounting_not_certified_as_posted(
    isolated_db, monkeypatch, method,
):
    db = isolated_db
    review, _ = await original_ack(db, method)
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    result = await run_read(db, review)
    assert result["status"] == "awaiting_execution"
    assert result["reason_code"] == "manual_receipt_approved_accounting_queued"
    assert result["one_original_acknowledgement_verified"] is True
    assert result["one_saved_operational_effect_verified"] is False
    assert result["one_native_v2_journal_verified"] is False
    assert result["external_bank_or_pos_settlement_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert await snapshots(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("method,kind", [
    ("bank_transfer", "saved_operational_bank_movement_unmatched_statement"),
    ("card_terminal", "saved_operational_pos_receivable"),
])
async def test_original_writer_posted_then_monitor_checks_one_saved_effect_no_writes(
    isolated_db, monkeypatch, method, kind,
):
    db = isolated_db
    review, ack = await original_ack(db, method)
    posted = await process_one(db, owner=OWNER, event_id=ack["event_id"])
    assert posted["status"] == "posted"
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    out = await run_read(db, review)
    assert out["status"] == "verified_partial"
    assert out["one_original_acknowledgement_verified"] is True
    assert out["one_saved_operational_effect_verified"] is True
    assert out["effect_kind"] == kind
    assert out["one_native_v2_journal_verified"] is False
    assert out["external_bank_or_pos_settlement_verified"] is False
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["financial_posting_performed"] is False
    assert out["writes_performed"] is False
    assert await snapshots(db) == before


@pytest.mark.asyncio
async def test_manual_ack_pending_accounting_does_not_fabricate_a_journal(
    isolated_db, monkeypatch,
):
    db = isolated_db
    review, ack = await original_ack(db, "bank_transfer")
    # An owner cutover can legitimately hold the existing original worker.
    await db.mz2_atomic_owners.update_one(
        {"_id": OWNER}, {"$set": {"ledger_backend_state": "v2_active"}},
        upsert=True,
    )
    result = await process_one(db, owner=OWNER, event_id=ack["event_id"])
    assert result["status"] == "pending_accounting"
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    out = await run_read(db, review)
    assert out["status"] == "needs_review"
    assert out["reason_code"] == "manual_receipt_approved_accounting_pending"
    assert out["one_saved_operational_effect_verified"] is False
    assert "not_posted" not in repr(out)
    assert await snapshots(db) == before


@pytest.mark.asyncio
async def test_original_posted_review_with_tampered_bank_movement_is_review_only(
    isolated_db, monkeypatch,
):
    db = isolated_db
    review, ack = await original_ack(db, "bank_transfer")
    assert (await process_one(db, owner=OWNER, event_id=ack["event_id"]))["status"] == "posted"
    await db.operational_balance_states_v1.update_one(
        {"_id": OWNER, "owner_id": OWNER},
        {"$set": {"movements.0.amount": "1.00"}},
    )
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    out = await run_read(db, review)
    assert out["status"] == "needs_review"
    assert out["one_saved_operational_effect_verified"] is False
    assert out["one_native_v2_journal_verified"] is False
    assert await snapshots(db) == before


@pytest.mark.asyncio
async def test_manual_receipt_other_owner_or_revoked_access_never_reveals_data(
    isolated_db, monkeypatch,
):
    db = isolated_db
    review, ack = await original_ack(db, "card_terminal")
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    foreign = "different-synthetic-owner"
    no_access = await run_read(db, review, owner=foreign)
    assert no_access["status"] == "source_unavailable"
    assert no_access["one_original_acknowledgement_verified"] is False
    with pytest.raises(ValueError, match="revoked"):
        await run_read(db, review, authorization=iter([OWNER, "revoked"]))
    assert await snapshots(db) == before


@pytest.mark.asyncio
async def test_manual_receipt_switch_off_does_not_touch_saved_originals(
    isolated_db, monkeypatch,
):
    db = isolated_db
    review, _ = await original_ack(db, "card_terminal")
    before = await snapshots(db)
    monkeypatch.delenv(FLAG, raising=False)
    called = []

    async def authorize():
        called.append(True)
        return OWNER

    out = await read_one_durable_manual_courier_receipt(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["enabled"] is False
    assert out["source_reads_performed"] is False
    assert called == []
    assert await snapshots(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,method,field,value", [
    ("queued", "bank_transfer", "receipt_reference", "different-private-token"),
    ("queued", "card_terminal", "bank_account_id", "unrelated-account"),
    ("posted", "bank_transfer", "receipt_reference", "different-private-token"),
    ("posted", "card_terminal", "bank_account_id", "unrelated-account"),
])
async def test_real_manual_ack_source_reference_drift_is_not_verified(
    isolated_db, monkeypatch, stage, method, field, value,
):
    db = isolated_db
    review, ack = await original_ack(db, method)
    if stage == "posted":
        result = await process_one(db, owner=OWNER, event_id=ack["event_id"])
        assert result["status"] == "posted"
    await db.store_delivery_payment_reviews.update_one(
        {"user_id": OWNER, "id": review["id"]},
        {"$set": {field: value}},
    )
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    out = await run_read(db, review)
    assert out["status"] == "needs_review"
    assert out["one_original_acknowledgement_verified"] is False
    assert out["one_saved_operational_effect_verified"] is False
    assert out["financial_posting_performed"] is False
    assert await snapshots(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("posting_result.event_id", "unrelated-original-event"),
    ("posting_result.movement_id", "unrelated-bank-movement"),
    ("posting_result.obligation_id", "unrelated-pos-obligation"),
])
async def test_original_posted_decision_result_cannot_link_different_effect(
    isolated_db, monkeypatch, field, value,
):
    db = isolated_db
    review, ack = await original_ack(db, "bank_transfer")
    assert (await process_one(db, owner=OWNER, event_id=ack["event_id"]))["status"] == "posted"
    await db.operational_driver_review_events_v1.update_one(
        {"user_id": OWNER, "_id": ack["event_id"]},
        {"$set": {field: value}},
    )
    before = await snapshots(db)
    monkeypatch.setenv(FLAG, "1")
    out = await run_read(db, review)
    assert out["status"] == "needs_review"
    assert out["one_saved_operational_effect_verified"] is False
    assert out["financial_posting_performed"] is False
    assert await snapshots(db) == before
