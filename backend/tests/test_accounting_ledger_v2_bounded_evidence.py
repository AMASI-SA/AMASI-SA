"""One-order evidence uses the sealed core API without relaxing its boundary."""
from copy import deepcopy
from pathlib import Path
import runpy

import pytest
from mongomock_motor import AsyncMongoMockClient

from accounting_ledger_v2 import (
    AUDIT_COLLECTION, GENERAL_LEDGER_COLLECTION, GROUPS_COLLECTION, OPERATION_ID,
    bounded_order_evidence_indexes_v2, ensure_accounting_ledger_v2_indexes,
    get_journal_v2, has_bounded_journal_reversal_v2,
    read_bounded_supplier_invoice_journal_evidence_v2,
    read_bounded_verified_journal_v2,
)
from tests.test_accounting_ledger_v2 import _DB, _post


def test_single_order_evidence_consumers_use_only_public_ledger_api():
    root = Path(__file__).resolve().parents[2]
    guard = runpy.run_path(str(root / "scripts/check_accounting_ledger_v2_access.py"))
    paths = [root / "backend/order_cost_bounded_reads.py",
             root / "backend/order_engine/whatsapp_financial_outcome_sources.py"]
    errors = [error for path in paths for error in guard["_violations"](path)]
    assert errors == []


async def _fixture():
    native = _DB()
    posted = await _post(native)
    db = AsyncMongoMockClient(tz_aware=True)["bounded_ledger"]
    await ensure_accounting_ledger_v2_indexes(db)
    await bounded_order_evidence_indexes_v2(db, install=True)
    for name, rows in native.rows.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    return db, posted["group"]["txn_group_id"]


@pytest.mark.asyncio
async def test_bounded_index_verification_does_not_install_and_reuses_native_indexes():
    db = AsyncMongoMockClient()["bounded_ledger"]
    with pytest.raises(ValueError, match="single_order_evidence_indexes_missing"):
        await bounded_order_evidence_indexes_v2(db)
    assert all(not name.startswith("wa_one_order_")
               for name in await db[GROUPS_COLLECTION].index_information())
    await ensure_accounting_ledger_v2_indexes(db)
    result = await bounded_order_evidence_indexes_v2(db, install=True)
    assert result[GENERAL_LEDGER_COLLECTION] == ["uq_accounting_v2_leg_number"]
    assert result[AUDIT_COLLECTION] == ["ix_accounting_v2_audit_group"]
    assert await bounded_order_evidence_indexes_v2(db) == result
    missing = result[GROUPS_COLLECTION][1]
    await db[GROUPS_COLLECTION].drop_index(missing)
    with pytest.raises(ValueError, match="single_order_evidence_indexes_missing"):
        await bounded_order_evidence_indexes_v2(db)
    assert missing not in await db[GROUPS_COLLECTION].index_information()


@pytest.mark.asyncio
async def test_public_bounded_read_preserves_native_seal_shape_and_owner_scope():
    db, group_id = await _fixture()
    bounded = await read_bounded_verified_journal_v2(db, user_id="owner-1", txn_group_id=group_id)
    assert bounded == await get_journal_v2(db, user_id="owner-1", txn_group_id=group_id)
    with pytest.raises(ValueError, match="single_order_journal_integrity_failure"):
        await read_bounded_verified_journal_v2(db, user_id="foreign-owner", txn_group_id=group_id)
    await db[GENERAL_LEDGER_COLLECTION].update_one(
        {"user_id": "owner-1", "txn_group_id": group_id}, {"$set": {"amount": "0.01"}})
    with pytest.raises(ValueError, match="single_order_journal_integrity_failure"):
        await read_bounded_verified_journal_v2(db, user_id="owner-1", txn_group_id=group_id)


@pytest.mark.asyncio
async def test_public_supplier_proof_preserves_reversal_and_rejects_damaged_seal():
    db, group_id = await _fixture()
    scope = {"user_id": "owner-1", "txn_group_id": group_id}
    assert not await has_bounded_journal_reversal_v2(db, **scope)
    await db[GROUPS_COLLECTION].insert_one({"_id": "foreign-reversal", "user_id": "foreign-owner",
        "operation_id": OPERATION_ID, "reversal_of_txn_group_id": group_id})
    assert not await has_bounded_journal_reversal_v2(db, **scope)
    await db[GROUPS_COLLECTION].insert_one({"_id": "owner-reversal", "user_id": "owner-1",
        "operation_id": OPERATION_ID, "reversal_of_txn_group_id": group_id})
    assert await has_bounded_journal_reversal_v2(db, **scope)
    rows = await read_bounded_supplier_invoice_journal_evidence_v2(
        db, user_id="owner-1", txn_group_ids=[group_id])
    assert len(rows) == 2 and any(row.get("reversal_of_txn_group_id") == group_id for row in rows)
    await db[AUDIT_COLLECTION].delete_many(scope)
    with pytest.raises(ValueError, match="single_order_journal_integrity_failure"):
        await read_bounded_supplier_invoice_journal_evidence_v2(
            db, user_id="owner-1", txn_group_ids=[group_id])


@pytest.mark.asyncio
async def test_public_core_read_keeps_fixed_index_hint_budget_projection_and_cursor_close():
    db, group_id = await _fixture()
    calls = []

    class Cursor:
        def __init__(self, cursor, call):
            self.cursor, self.call = cursor, call
        def hint(self, value):
            self.call["hint"] = value
            self.cursor = self.cursor.hint(value)
            return self
        def max_time_ms(self, value):
            self.call["max_time_ms"] = value
            self.cursor = self.cursor.max_time_ms(value)
            return self
        def limit(self, value):
            self.call["limit"] = value
            self.cursor = self.cursor.limit(value)
            return self
        def sort(self, value):
            self.call["sort"] = value
            self.cursor = self.cursor.sort(value)
            return self
        async def to_list(self, length):
            self.call["length"] = length
            return await self.cursor.to_list(length=length)
        async def close(self):
            self.call["closed"] = True
            await self.cursor.close()

    class Collection:
        def __init__(self, name): self.name = name
        async def index_information(self): return await db[self.name].index_information()
        def find(self, query, projection):
            call = {"name": self.name, "query": query, "projection": projection}
            calls.append(call)
            return Cursor(db[self.name].find(query, projection), call)

    class Database:
        def __getitem__(self, name): return Collection(name)

    traced = Database()
    await read_bounded_verified_journal_v2(traced, user_id="owner-1", txn_group_id=group_id)
    await has_bounded_journal_reversal_v2(traced, user_id="owner-1", txn_group_id=group_id)
    assert [call["limit"] for call in calls] == [2, 201, 3, 2]
    assert [call["length"] for call in calls] == [2, 201, 3, 2]
    assert all(call["max_time_ms"] == 1000 and call["closed"] for call in calls)
    assert all(call["query"]["user_id"] == "owner-1" for call in calls)
    assert all(call["query"]["operation_id"] == OPERATION_ID for call in calls)
    assert calls[0]["hint"] == "_id_" and calls[0]["query"]["_id"] == group_id
    assert calls[1]["hint"] == "uq_accounting_v2_leg_number" and calls[1]["sort"] == [("leg_no", 1)]
    assert calls[2]["hint"] == "ix_accounting_v2_audit_group"
    assert calls[3]["query"]["reversal_of_txn_group_id"] == group_id
    assert calls[3]["projection"] == {"_id": 1}


@pytest.mark.asyncio
async def test_bounded_core_rejects_overflow_without_fallback_or_write():
    db, group_id = await _fixture()
    original = await db[GENERAL_LEDGER_COLLECTION].find_one({"txn_group_id": group_id})
    await db[GENERAL_LEDGER_COLLECTION].drop_indexes()
    await bounded_order_evidence_indexes_v2(db, install=True)
    await db[GENERAL_LEDGER_COLLECTION].insert_many([
        {**original, "_id": "extra-" + str(i)} for i in range(200)])
    with pytest.raises(ValueError, match="order_cost_authority_read_limit"):
        await read_bounded_verified_journal_v2(db, user_id="owner-1", txn_group_id=group_id)
    assert await db[GENERAL_LEDGER_COLLECTION].count_documents({"txn_group_id": group_id}) == 202
