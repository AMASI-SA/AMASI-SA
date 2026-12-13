"""Disposable real Mongo acceptance for sealed courier statement monitoring.

The only real writes here create synthetic fixtures in a new CI-only database.
The monitoring collector under test remains read-only, with no production or
financial connection configured. Requires exact localhost replica set URI.
"""
import sys
import types
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from operational_monitor_saved_bank_receipts import (
    COLLECTION, SOURCE, EXCLUDE_SEAL, _digest, collect_saved_bank_receipt_reviews,
)

URI="mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"


@pytest.fixture
async def db():
    if __import__("os").environ.get("MONITOR_TEST_MONGO_URI") != URI:
        pytest.fail("real isolated Mongo localhost required, no live DB fallback")
    client=AsyncIOMotorClient(URI, serverSelectionTimeoutMS=5000)
    await client.admin.command("ping")
    database=client["monitor_bank_receipt_"+uuid.uuid4().hex]
    try:
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


def row(owner="owner", identity="a"*64, amount="100.00"):
    movement={
        "_id":"operational-bank-movement:"+identity,
        "id":"operational-bank-movement:"+identity,
        "user_id":owner,"source":SOURCE,"financial_source":"operational",
        "bank_account_id":"bank-1","bank_identity_source":"mz2_financial_accounts",
        "bank_identity_version":2,
        "started_at":"2026-12-01T00:00:00+03:00",
        "file_id":"operational-bank-file:"+"b"*64,
        "file_hash":"c"*64,"row_no":1,"row_hash":"d"*64,
        "movement_date":"2026-12-12","amount":amount,
        "currency":"SAR","direction":"in",
        "reference":"HIDDEN BANK REFERENCE",
        "description":"HIDDEN CUSTOMER DETAIL",
        "explicit_provider":None,"suggested_provider":None,
        "status":"unclassified",
    }
    movement["seal"]=_digest({
        key:value for key,value in movement.items() if key not in EXCLUDE_SEAL,
    })
    return movement


def inject(monkeypatch):
    async def read_view(db,scope,projection):
        assert scope=={"_id":"owner","owner_id":"owner"}
        assert set(projection)=={"_id","owner_id","status","started_at"}
        return {
            "_id":"owner","owner_id":"owner","status":"active",
            "started_at":"2026-12-01T00:00:00+03:00",
        }
    monkeypatch.setitem(sys.modules,"operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))


@pytest.mark.asyncio
async def test_actual_mongo_owner_index_does_not_include_other_shop_bank_receipts(db,monkeypatch):
    inject(monkeypatch)
    await db[COLLECTION].insert_many([
        row(),row(owner="foreign",identity="e"*64,amount="999.00"),
    ])
    before=await db[COLLECTION].count_documents({})
    result=await collect_saved_bank_receipt_reviews(db,"owner")
    assert result["category"]=="bank_transfers"
    assert result["coverage"]=="partial" and result["count"] is None
    assert result["observed_count"]==1
    assert result["findings"][0]["amount"]=="100.00"
    assert result["financial_posting_performed"] is False
    assert "HIDDEN BANK REFERENCE" not in repr(result)
    assert "HIDDEN CUSTOMER DETAIL" not in repr(result)
    assert "999.00" not in repr(result)
    assert await db[COLLECTION].count_documents({})==before
    assert set(await db.list_collection_names())=={COLLECTION}


@pytest.mark.asyncio
async def test_real_mongo_stored_bank_seal_corruption_fails_instead_of_healthy_zero(db,monkeypatch):
    inject(monkeypatch)
    entry=row()
    entry["amount"]="900.00"
    await db[COLLECTION].insert_one(entry)
    with pytest.raises(ValueError,match="seal"):
        await collect_saved_bank_receipt_reviews(db,"owner")
    assert await db[COLLECTION].count_documents({"user_id":"owner"})==1


@pytest.mark.asyncio
async def test_real_mongo_already_consumed_bank_row_does_not_reappear_as_unclassified(db,monkeypatch):
    inject(monkeypatch)
    entry=row()
    entry["status"]="classified"
    await db[COLLECTION].insert_one(entry)
    result=await collect_saved_bank_receipt_reviews(db,"owner")
    assert result["observed_count"]==0
    assert result["count"] is None
    assert set(await db.list_collection_names())=={COLLECTION}
