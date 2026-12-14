"""Disposable loopback Mongo proof with ACTUAL original operational driver reviewer.

Synthetic fixture creates one original approved review/receipt/decision,
bank movement OR POS receivable using the existing writer; the new monitor
reads it without any writes. No production credentials, owner DB or services.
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
from operational_driver_payment_review import review_payment
from operational_monitor_one_driver_receipt_effect import (
    FLAG, read_one_approved_operational_driver_receipt,
)

URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"
OWNER = "owner"


@pytest_asyncio.fixture
async def native_env():
    assert os.environ.get("MZ2_TEST_MONGO_URI") == URI, "only disposable localhost Mongo"
    client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=5000)
    db = client["one_driver_monitor_" + uuid4().hex]
    try:
        assert (await client.admin.command("hello")).get("setName") == "monitoracceptance"
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


async def fingerprints(db):
    """Original source, audit, accounts, native GL and monitoring all unchanged."""
    result = {}
    for collection in sorted(await db.list_collection_names()):
        if collection.startswith("system."):
            continue
        rows = await db[collection].find().to_list(500)
        serial = sorted(json_util.dumps(row, sort_keys=True) for row in rows)
        result[collection] = sha256(("\n".join(serial)).encode()).hexdigest()
    return result


async def approved(db, method):
    assignment, payload = await seed(db, method)
    result = await review_payment(
        db, owner=OWNER, actor=OWNER, assignment_id=assignment,
        payload=payload, clock=NOW,
    )
    assert result["decision"] == "approved"
    assert result["financial_source"] == "operational"
    review = await db.store_delivery_payment_reviews.find_one({
        "user_id": OWNER, "assignment_id": assignment,
    })
    assert review["status"] == "approved"
    assert review["operational_event_id"] == result["event_id"]
    return review, result


@pytest.mark.asyncio
@pytest.mark.parametrize("method,expected", [
    ("bank_transfer", "saved_operational_bank_movement"),
    ("card_terminal", "saved_operational_pos_receivable"),
])
async def test_original_operational_approval_real_mongo_then_monitor_is_read_only(
    native_env, monkeypatch, method, expected,
):
    db = native_env
    review, _ = await approved(db, method)
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER

    out = await read_one_approved_operational_driver_receipt(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["status"] == "verified_partial"
    assert out["effect_kind"] == expected
    assert out["one_saved_operational_effect_verified"] is True
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["one_native_v2_journal_verified"] is False
    assert out["original_receipt_bytes_verified"] is False
    assert out["external_bank_or_pos_settlement_verified"] is False
    assert out["writes_performed"] is False
    assert out["financial_posting_performed"] is False
    assert len(calls) == 2
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_original_approved_bank_source_tamper_is_review_not_double_post(
    native_env, monkeypatch,
):
    db = native_env
    review, result = await approved(db, "bank_transfer")
    await db.operational_balance_states_v1.update_one(
        {"_id": OWNER, "owner_id": OWNER},
        {"$set": {"movements.0.amount": "1.00"}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    out = await read_one_approved_operational_driver_receipt(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["status"] == "needs_review"
    assert out["one_saved_operational_effect_verified"] is False
    assert "not_posted" not in repr(out)
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_original_receipt_sha_reference_tamper_never_certifies_image(
    native_env, monkeypatch,
):
    db = native_env
    review, _ = await approved(db, "card_terminal")
    await db.store_delivery_receipts.update_one(
        {"user_id": OWNER, "assignment_id": review["assignment_id"]},
        {"$set": {"sha256": "f" * 64}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    out = await read_one_approved_operational_driver_receipt(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["status"] == "needs_review"
    assert out["original_receipt_bytes_verified"] is False
    assert out["one_saved_operational_effect_verified"] is False
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_owner_revocation_after_original_review_forbids_readout(
    native_env, monkeypatch,
):
    db = native_env
    review, _ = await approved(db, "bank_transfer")
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER if len(calls) == 1 else "revoked"

    with pytest.raises(ValueError, match="revoked"):
        await read_one_approved_operational_driver_receipt(
            db, owner_id=OWNER, bound_owner_id=OWNER,
            authorize_owner=authorize, review_id=review["id"],
        )
    assert len(calls) == 2
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_foreign_owner_cannot_read_an_existing_operational_approval(
    native_env, monkeypatch,
):
    db = native_env
    review, _ = await approved(db, "card_terminal")
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")
    foreign = "another-synthetic-owner"

    async def authorize():
        return foreign

    out = await read_one_approved_operational_driver_receipt(
        db, owner_id=foreign, bound_owner_id=foreign,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["status"] == "source_unavailable"
    assert out["one_saved_operational_effect_verified"] is False
    assert review["id"] not in repr(out)
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_switch_off_never_reads_original_receipt_or_payment(
    native_env, monkeypatch,
):
    db = native_env
    review, _ = await approved(db, "card_terminal")
    before = await fingerprints(db)
    monkeypatch.delenv(FLAG, raising=False)
    calls = []

    async def authorize():
        calls.append(True)
        return OWNER

    out = await read_one_approved_operational_driver_receipt(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["enabled"] is False
    assert out["source_reads_performed"] is False
    assert calls == []
    assert await fingerprints(db) == before


@pytest.mark.asyncio
async def test_approved_original_receipt_wrong_order_number_cannot_certify_money(
    native_env, monkeypatch,
):
    db = native_env
    review, _ = await approved(db, "bank_transfer")
    await db.store_delivery_receipts.update_one(
        {"user_id": OWNER, "assignment_id": review["assignment_id"]},
        {"$set": {"order_number": "other-order"}},
    )
    before = await fingerprints(db)
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    out = await read_one_approved_operational_driver_receipt(
        db, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=authorize, review_id=review["id"],
    )
    assert out["status"] == "needs_review"
    assert out["one_saved_operational_effect_verified"] is False
    assert out["one_native_v2_journal_verified"] is False
    assert out["financial_posting_performed"] is False
    assert await fingerprints(db) == before
