"""Real isolated MongoDB stage/read acceptance for original Salla source gaps.

Requires ephemeral local CI Mongo replica set only; no live Mezan DB fallback.
"""
from __future__ import annotations

import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from operational_monitor_native_salla_audit_store import (
    COLLECTION, FLAG, SOURCE, stage_native_salla_source_audit,
)

URI="mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"


@pytest.fixture
async def db():
    if os.environ.get("MONITOR_TEST_MONGO_URI") != URI:
        pytest.fail("isolated localhost monitoring MongoDB required")
    client=AsyncIOMotorClient(URI,serverSelectionTimeoutMS=5000)
    await client.admin.command("ping")
    database=client["monitor_salla_"+uuid.uuid4().hex]
    try:
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


def sample(amount_code="salla_order_absent_from_mezan_source"):
    return {
        "enabled":True,"category":"orders","coverage":"partial",
        "count":None,"observed_count":1,
        "source_reads_performed":True,"financial_posting_performed":False,
        "source_full_inventory_verified":False,
        "financial_effects_checked":False,
        "date_windows_checked":1,"pages_checked":1,
        "from_date":"2026-12-12","to_date":"2026-12-12",
        "provenance":SOURCE,
        "findings":[{
            "source_id":"salla-source:123","reference":"451",
            "source_type":"native_salla_order_list","currency":None,
            "status":"needs_review","reason_code":amount_code,
            "reason_label":"DO-NOT-STORE-CUSTOMER-NAME",
        }],
    }


@pytest.mark.asyncio
async def test_real_db_native_salla_stage_writes_only_monitor_source_collection(db,monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    result=await stage_native_salla_source_audit(
        db,owner_id="owner",bound_owner_id="owner",source=sample(),
        observed_at="2026-12-13T16:00:00+03:00")
    assert result["enabled"] is True
    assert result["coverage"]=="partial"
    assert result["certified_count"] is None
    assert result["financial_posting_performed"] is False
    names=set(await db.list_collection_names())
    assert names=={COLLECTION}
    row=await db[COLLECTION].find_one({"owner_id":"owner"})
    assert row and row["_id"]==result["generation"]
    assert row["observed_count"]==1
    assert row["count"] is None
    assert row["source_full_inventory_verified"] is False
    assert row["findings"][0]["reason_code"]=="salla_order_absent_from_mezan_source"
    assert "DO-NOT-STORE-CUSTOMER-NAME" not in repr(row)


@pytest.mark.asyncio
async def test_real_db_duplicate_daily_generation_is_immutable_and_idempotent(db,monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    args={"owner_id":"owner","bound_owner_id":"owner","source":sample(),
          "observed_at":"2026-12-13T16:00:00+03:00"}
    first=await stage_native_salla_source_audit(db,**args)
    second=await stage_native_salla_source_audit(db,**args)
    assert first["generation"]==second["generation"]
    assert await db[COLLECTION].count_documents({})==1
    assert (await db[COLLECTION].find_one({"_id":first["generation"]}))["owner_id"]=="owner"


@pytest.mark.asyncio
async def test_real_db_changed_native_review_keeps_old_immutable_evidence(db,monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    original=sample()
    before=await stage_native_salla_source_audit(
        db,owner_id="owner",bound_owner_id="owner",source=original,
        observed_at="2026-12-13T16:00:00+03:00")
    changed=sample()
    changed["findings"][0]["reference"]="452"
    after=await stage_native_salla_source_audit(
        db,owner_id="owner",bound_owner_id="owner",source=changed,
        observed_at="2026-12-13T16:10:00+03:00")
    assert before["generation"]!=after["generation"]
    assert await db[COLLECTION].count_documents({"owner_id":"owner"})==2
    assert await db[COLLECTION].count_documents({"owner_id":"foreign"})==0
    assert await db[COLLECTION].count_documents({"financial_posting_performed":True})==0


@pytest.mark.asyncio
async def test_real_db_wrong_owner_never_creates_a_monitor_or_financial_document(db,monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    with pytest.raises(ValueError,match="owner binding"):
        await stage_native_salla_source_audit(
            db,owner_id="owner",bound_owner_id="foreign",source=sample(),
            observed_at="2026-12-13T16:00:00+03:00")
    assert not await db.list_collection_names()
