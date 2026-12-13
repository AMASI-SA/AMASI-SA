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
                           offset=1, limit=1)
    assert len(saved2["items"]) == 1
    assert saved2["next_offset"] is None
    old_items = await db[ITEMS].count_documents({
        "owner_id": "test-owner-one", "generation": old["generation"]})
    assert old_items == 1
    assert await db[ITEMS].count_documents({
        "owner_id": "test-owner-one", "generation": later["generation"]}) == 2


@pytest.mark.asyncio
async def test_real_mongo_write_boundary_contains_only_monitor_collections(db):
    await publish_verified_projection(db, PROOF, [ROW])
    names = set(await db.list_collection_names()) - {"system.profile"}
    assert names == {HEADERS, ITEMS}
