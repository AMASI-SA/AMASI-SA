"""Real, isolated MongoDB acceptance for monitoring-only immutable snapshots.

Requires explicit MONITOR_TEST_MONGO_URI pointing to the CI-only 127.0.0.1:27306
replica set. Never falls back to production or application Mongo settings.
"""
from __future__ import annotations

import os
from uuid import uuid4
from copy import deepcopy

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from operational_monitor_snapshot_publisher import (
    HEADERS, ITEMS, SCHEMA, ProjectionConflict, fingerprint,
    publish_verified_projection,
)
from operational_monitor_read_model import overview, section

LOCAL_URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"
PROOF = {
    "owner_id": "test-owner-one",
    "category": "refund_sources",
    "source_complete": False,
    "effects_complete": False,
    "source_available": True,
    "source_digest": "a" * 64,
    "effects_digest": "b" * 64,
    "observed_at": "2026-12-13T02:00:00+00:00",
}
ROW = {
    "owner_id": "test-owner-one",
    "source_id": "salla:123", "reference": "123",
    "case_id": "refund-80", "refund_scope": "partial",
    "amount": "80.00", "currency": "SAR",
    "status": "awaiting_account_source",
    "reason_code": "refund_payout_account_missing",
    "reason_label": "مصدر صرف الاسترجاع غير محدد",
    "customer_name": "SECRET-DO-NOT-PUBLISH",
}


@pytest.fixture
async def db():
    uri = os.environ.get("MONITOR_TEST_MONGO_URI", "")
    if uri != LOCAL_URI:
        pytest.fail("isolated 127.0.0.1 monitor MongoDB required; no live DB fallback")
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    await client.admin.command("ping")
    name = "monitor_acceptance_" + uuid4().hex
    database = client[name]
    await database[HEADERS].create_index(
        [("owner_id", 1), ("schema", 1), ("category", 1)], unique=True)
    await database[ITEMS].create_index([
        ("owner_id", 1), ("schema", 1), ("category", 1),
        ("generation", 1), ("sort_key", -1), ("source_id", 1),
    ])
    try:
        yield database
    finally:
        await client.drop_database(name)
        client.close()


@pytest.mark.asyncio
async def test_real_mongo_partial_saved_refund_can_never_certify_zero(db):
    result = await publish_verified_projection(db, PROOF, [ROW])
    assert result["published"] is True
    assert result["count"] is None
    headers = await overview(db, "test-owner-one")
    refund = next(r for r in headers["categories"]
                  if r["category"] == "refund_sources")
    assert refund["coverage"] == "partial"
    assert refund["count"] is None
    assert refund["observed_count"] == 1

    page = await section(db, "test-owner-one", "refund_sources")
    assert len(page["items"]) == 1
    assert page["items"][0]["status"] == "awaiting_account_source"
    assert "SECRET-DO-NOT-PUBLISH" not in repr(page)
    assert page["next_offset"] is None


@pytest.mark.asyncio
async def test_real_mongo_owner_scope_and_generation_cas_preserve_prior_results(db):
    first = await publish_verified_projection(db, PROOF, [ROW])
    other_owner = {**PROOF, "owner_id": "test-owner-two", "source_digest": "c" * 64}
    second = await publish_verified_projection(
        db, other_owner, [{**ROW, "owner_id": "test-owner-two",
                          "reference": "private-owner-two"}])
    assert first["generation"] != second["generation"]
    assert (await section(db, "test-owner-one", "refund_sources"))["items"][0]["reference"] == "123"
    assert (await section(db, "test-owner-two", "refund_sources"))["items"][0]["reference"] == "private-owner-two"

    with pytest.raises(ProjectionConflict):
        await publish_verified_projection(
            db, {**PROOF, "source_digest": "d" * 64}, [],
            expected_generation="f" * 64)
    assert (await section(db, "test-owner-one", "refund_sources"))["items"][0]["reference"] == "123"


@pytest.mark.asyncio
async def test_real_mongo_stale_header_and_missing_item_fail_closed(db):
    saved = await publish_verified_projection(db, PROOF, [ROW])
    doc = await db[ITEMS].find_one({
        "owner_id": "test-owner-one", "generation": saved["generation"]})
    assert doc is not None
    await db[ITEMS].delete_one({"_id": doc["_id"]})
    visible = await section(db, "test-owner-one", "refund_sources")
    assert visible["coverage"] == "invalid_projection"
    assert visible["count"] is None
    assert visible["items"] == []


@pytest.mark.asyncio
async def test_real_mongo_no_false_publication_on_staged_orphan_generation(db):
    generation = "9" * 64
    await db[ITEMS].insert_one({
        "owner_id": "test-owner-one", "schema": SCHEMA,
        "category": "orders", "generation": generation,
        "sort_key": 1, "source_id": "fake", "reference": "fake",
        "status": "not_posted", "reason_code": "staged_only",
    })
    page = await section(db, "test-owner-one", "orders")
    assert page["coverage"] == "not_connected"
    assert page["count"] is None


@pytest.mark.asyncio
async def test_real_mongo_safe_replacement_keeps_immutable_prior_generation(db):
    old = await publish_verified_projection(db, PROOF, [ROW])
    next_proof = {**PROOF, "source_digest": "2" * 64,
                  "observed_at": "2026-12-13T02:01:00+00:00"}
    later = await publish_verified_projection(
        db, next_proof, [ROW, {
            **ROW, "source_id": "salla:124",
            "case_id": "refund-124", "reference": "124",
            "amount": "10.00", "refund_reference": "REF-124",
        }], expected_generation=old["generation"])
    assert later["generation"] != old["generation"]
    saved = await section(db, "test-owner-one", "refund_sources",
                          offset=0, limit=1)
    assert len(saved["items"]) == 1
    assert saved["next_offset"] == 1
    saved2 = await section(db, "test-owner-one", "refund_sources",
                           offset=1, limit=1, expected_generation=saved["generation"])
    assert len(saved2["items"]) == 1
    assert saved2["next_offset"] is None
    old_items = await db[ITEMS].count_documents({
        "owner_id": "test-owner-one", "generation": old["generation"]})
    assert old_items == 1
    assert await db[ITEMS].count_documents({
        "owner_id": "test-owner-one", "generation": later["generation"]}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("amount", "999.00"), ("reason_code", "changed-reason")])
async def test_real_mongo_changed_saved_content_is_never_a_valid_partial_page(db, field, value):
    saved = await publish_verified_projection(db, PROOF, [ROW])
    await db[ITEMS].update_one({"owner_id": PROOF["owner_id"], "generation": saved["generation"]},
                               {"$set": {field: value}})
    page = await section(db, PROOF["owner_id"], PROOF["category"])
    assert page["coverage"] == "invalid_projection" and page["items"] == []
    assert page["count"] is None and page["next_offset"] is None


@pytest.mark.asyncio
async def test_real_mongo_header_replacement_rejects_a_pinned_continuation(db):
    rows = [ROW, {**ROW, "source_id": "salla:124", "case_id": "refund-124", "reference": "124"}]
    old = await publish_verified_projection(db, PROOF, rows)
    first = await section(db, PROOF["owner_id"], PROOF["category"], limit=1)
    await publish_verified_projection(db, {**PROOF, "source_digest": "c" * 64}, rows,
                                      expected_generation=old["generation"])
    page = await section(db, PROOF["owner_id"], PROOF["category"], offset=1, limit=1,
                         expected_generation=first["generation"])
    assert page["coverage"] == "generation_changed" and page["items"] == []
    assert page["count"] is None and page["next_offset"] is None


@pytest.mark.asyncio
async def test_real_mongo_legacy_zero_cannot_certify_complete(db):
    proof = {**PROOF, "source_complete": True, "effects_complete": True}
    await publish_verified_projection(db, proof, [])
    await db[HEADERS].update_one({"owner_id": PROOF["owner_id"]},
                                {"$unset": {"row_integrity_schema": "", "row_digests": ""}})
    page = await section(db, PROOF["owner_id"], PROOF["category"])
    assert page["coverage"] == "invalid_projection" and page["count"] is None
    assert page["items"] == []


@pytest.mark.asyncio
async def test_real_mongo_write_boundary_contains_only_monitor_collections(db):
    await publish_verified_projection(db, PROOF, [ROW])
    names = set(await db.list_collection_names()) - {"system.profile"}
    assert names == {HEADERS, ITEMS}


@pytest.mark.asyncio
async def test_real_mongo_keeps_same_amount_replacement_open_until_original_capture_matches(db):
    from tests.test_operational_monitor_post_repair_readback import (
        OWNER, OID, REF, native, posted, transaction,
    )
    from operational_monitor_post_repair_merge import merge_verified_post_repair_readbacks

    # One committed capture with a missing provider obligation. No ledger
    # collections are created. Only the monitor generations are persisted.
    data = posted()
    del data["engine"]["obligations"]["provider:" + OID]
    first = native(current=data)["open_findings"]
    proof = {**PROOF, "owner_id": OWNER, "category": "order_payments"}
    generation = (await publish_verified_projection(db, proof, first))["generation"]
    original_case = first[0]["case_id"]
    for revision, replacement in ((9, True), (10, False)):
        stored = await db[ITEMS].find_one({"owner_id": OWNER, "generation": generation})
        assert stored["case_id"] == original_case
        assert stored["expected_effect"] == "provider:" + OID
        assert "transaction-1" not in repr(stored)
        assert "capture:" + REF not in repr(stored)
        current, txn = posted(), transaction()
        current["revision"] = revision
        if replacement:
            txn["id"] = "different-payment"
        outcome = native(previous=stored, current=current, native_transactions=[txn],
                         previous_finance_revision=revision - 1)
        task = {key: stored[key] for key in ("source_id", "reference", "expected_effect")}
        merged = merge_verified_post_repair_readbacks(
            [stored], [{**task, "readback": outcome}], owner_id=OWNER,
            category="order_payments", expected_generation=generation,
            read_generation=generation, expected_row_count=1)
        assert merged["resolved_count"] == (0 if replacement else 1)
        proof["effects_digest"] = fingerprint(["revision", revision])
        saved = await publish_verified_projection(
            db, proof, merged["findings"], expected_generation=generation)
        generation = saved["generation"]
        page = await section(db, OWNER, "order_payments")
        assert page["coverage"] == "partial" and page["count"] is None
        if replacement:
            assert page["items"][0]["status"] == "needs_review"
            assert page["items"][0]["case_id"] == original_case
        else:
            assert page["items"] == []
            assert merged["resolved_evidence"][0]["case_id"] == original_case
    assert set(await db.list_collection_names()) == {HEADERS, ITEMS}
