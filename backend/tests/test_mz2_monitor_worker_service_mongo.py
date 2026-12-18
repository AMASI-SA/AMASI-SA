"""Real local MongoDB service checks; fixtures are synthetic, never owner acceptance."""
import asyncio
import os
from uuid import uuid4

import pytest

from motor.motor_asyncio import AsyncIOMotorClient
import operational_monitor_worker_service as service
import operational_monitor_saved_worker as worker
from operational_monitor_read_model import section
from operational_monitor_snapshot_publisher import HEADERS, ITEMS


@pytest.fixture
async def db():
    uri = os.environ.get("MONITOR_TEST_MONGO_URI", "")
    if uri != "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance":
        pytest.fail("explicit isolated monitor replica set required; no app DB fallback")
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    await client.admin.command("ping")
    name = "monitor_service_acceptance_" + uuid4().hex
    try:
        yield client[name]
    finally:
        await client.drop_database(name)
        client.close()


@pytest.fixture(autouse=True)
def configuration(monkeypatch):
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_OWNER_ID", "owner-one")


async def owner(db):
    await db.users.insert_one({"id": "owner-one", "role": "owner", "is_active": True})


@pytest.mark.asyncio
async def test_actual_read_snapshot_session_preserves_financial_source(db):
    from pymongo.read_concern import ReadConcern
    await owner(db)
    original = {"_id": "saved-expense", "user_id": "owner-one", "amount": "12.34"}
    await db.financial_movements.insert_one(dict(original))
    async def authorize():
        await service.authorize_owner(db, "owner-one")
    async def no_write():
        raise PermissionError("read snapshot cannot publish observations")
    boundary = service.ScopedDatabase(db, "owner-one", authorize, no_write)
    async with await boundary.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            assert await boundary["financial_movements"].find_one(
                {"user_id": "owner-one"}, session=session) == original
            assert await boundary["financial_movements"].find(
                {"user_id": "owner-one"}, session=session).to_list(1) == [original]
            with pytest.raises(PermissionError):
                await boundary["financial_movements"].update_one(
                    {"user_id": "owner-one"}, {"$set": {"amount": "0.00"}}, session=session)
    assert await db.financial_movements.find_one({"_id": original["_id"]}) == original


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_index", [False, True])
async def test_monitor_index_is_idempotent_and_preserves_its_existing_name(db, existing_index):
    await owner(db)
    keys = [("owner_id", 1), ("schema", 1), ("category", 1),
            ("generation", 1), ("sort_key", -1), ("source_id", 1)]
    if existing_index:
        await db[ITEMS].create_index(keys, name="existing_reviewed_index")
    await service.ensure_monitor_index(db)
    before = await db[ITEMS].index_information()
    await service.ensure_monitor_index(db)
    assert await db[ITEMS].index_information() == before
    assert len(before) == 2
    if existing_index:
        assert "existing_reviewed_index" in before
    assert set(await db.list_collection_names()) == {"users", ITEMS}


@pytest.mark.asyncio
async def test_actual_saved_cycle_only_changes_monitor_collections(db):
    await owner(db)
    expense = {"_id": "expense-one", "id": "expense-one", "user_id": "owner-one",
               "movement_type": "general_expense", "status": "ledger_failed",
               "created_at": "2026-12-15T00:00:00+00:00", "private_note": "PRIVATE"}
    await db.financial_movements.insert_many([
        expense, {**expense, "_id": "foreign", "id": "foreign", "user_id": "other-owner"}])
    await db.general_ledger.insert_one({"_id": "saved-journal", "amount": "7.00"})
    await db.operational_balance_states_v1.insert_one({
        "_id":"owner-one","owner_id":"owner-one","status":"active","revision":1,
        "started_at":"2026-12-01T00:00:00+00:00",
        "engine":{"as_of":"2026-12-18T00:00:00+00:00","issues":[]}})
    before = {name: await db[name].find({}).sort("_id", 1).to_list(None)
              for name in ("financial_movements", "general_ledger", "users", "operational_balance_states_v1")}
    await service.ensure_monitor_index(db)
    first = await service.run_cycle(db)
    assert first["status"] == "cycle_completed"
    assert first["financial_posting_performed"] is False
    assert len(first["categories"]) == 25
    page = await section(db, "owner-one", "expenses")
    assert page["coverage"] == "partial" and page["count"] is None
    assert len(page["items"]) == 1
    assert page["items"][0]["source_id"] == "expense-one"
    assert "PRIVATE" not in repr(page) and "foreign" not in repr(page)
    await db[service.STATE].update_one(
        {"_id": service._identity("owner-one")},
        [{"$set": {"next_run_at": {"$subtract": ["$$NOW", 1]}}}])
    second = await service.run_cycle(db)
    assert second["status"] == "cycle_completed"
    assert next(c for c in second["categories"] if c["category"] == "expenses")[
        "status"] == "unchanged_partial"
    for name, rows in before.items():
        assert await db[name].find({}).sort("_id", 1).to_list(None) == rows


@pytest.mark.asyncio
async def test_real_payroll_cycle_respects_riyadh_cutoff_and_preserves_source_bson(db):
    from bson import BSON
    await owner(db)
    await db.operational_balance_states_v1.insert_one({
        "_id": "owner-one", "owner_id": "owner-one", "status": "active",
        "started_at": "2026-10-31T21:30:01+00:00",
        "engine": {"as_of": "2026-12-18T00:00:00+00:00", "issues": []},
    })
    base = {"user_id": "owner-one", "kind": "salary", "employee_salary_id": "employee-one",
            "expected_amount": 3000, "paid_amount": 0, "advance_deducted": 0,
            "status": "unpaid", "private_note": "PRIVATE", "original_bytes": b"PRIVATE"}
    await db.liabilities.insert_many([
        {**base, "_id": "june", "id": "june", "due_date": "2026-06-30"},
        {**base, "_id": "old-conflict", "id": "old-conflict", "due_date": "2026-06-13",
         "status": "paid", "paid_amount": 100},
        {**base, "_id": "future", "id": "future", "due_date": "2099-06-30",
         "status": "paid", "paid_amount": 100},
        {**base, "_id": "prior-day", "id": "prior-day", "due_date": "2026-10-31"},
        {**base, "_id": "start-day", "id": "start-day", "due_date": "2026-11-01"},
        {**base, "_id": "november", "id": "november", "due_date": "2026-11-30"},
        {**base, "_id": "foreign", "id": "foreign", "due_date": "2026-11-30",
         "user_id": "other-owner"},
    ])
    protected = ("users", "liabilities", "operational_balance_states_v1")
    before = {name: [BSON.encode(r) for r in await db[name].find({}).sort("_id", 1).to_list(None)]
              for name in protected}
    indexes = {name: await db[name].index_information() for name in protected}
    await service.ensure_monitor_index(db)
    for number in range(2):
        if number:
            await db[service.STATE].update_one(
                {"_id": service._identity("owner-one")},
                [{"$set": {"next_run_at": {"$subtract": ["$$NOW", 1]}}}])
        result = await service.run_cycle(db)
        assert result["status"] == "cycle_completed"
        payroll = next(x for x in result["categories"] if x["category"] == "payroll")
        assert payroll["status"] == ("unchanged_partial" if number else "published_partial")
        page = await section(db, "owner-one", "payroll")
        assert page["coverage"] == "partial" and page["count"] is None
        assert len(page["items"]) == 2
        assert {x["reference"].split(" / ")[0] for x in page["items"]} == {
            "راتب 2026-11-01", "راتب 2026-11-30"}
        assert "PRIVATE" not in repr(page) and "foreign" not in repr(page)
        assert result["financial_posting_performed"] is False
    for name in protected:
        assert [BSON.encode(r) for r in await db[name].find({}).sort("_id", 1).to_list(None)] == before[name]
        assert await db[name].index_information() == indexes[name]


@pytest.mark.asyncio
@pytest.mark.parametrize("period", [None,
    {"owner_id": "other-owner", "status": "active", "started_at": "2026-11-01T00:00:00+03:00"},
    {"owner_id": "owner-one", "status": "closed", "started_at": "2026-11-01T00:00:00+03:00"},
    {"owner_id": "owner-one", "status": "active", "started_at": "2026-11-01T00:00:00"},
])
async def test_real_payroll_unknown_period_never_certifies_no_pending_salaries(db, period):
    await owner(db)
    if period is not None:
        await db.operational_balance_states_v1.insert_one({"_id": "owner-one", **period})
    await db.liabilities.insert_one({
        "id": "saved-salary", "user_id": "owner-one", "kind": "salary",
        "employee_salary_id": "employee-one", "due_date": "2026-11-30",
        "expected_amount": 3000, "paid_amount": 0, "advance_deducted": 0, "status": "unpaid",
    })
    result = await service.run_cycle(db)
    assert next(x for x in result["categories"] if x["category"] == "payroll")["status"] == "source_unavailable"
    page = await section(db, "owner-one", "payroll")
    assert page["coverage"] != "complete" and page["count"] is None and page["items"] == []
    assert result["financial_posting_performed"] is False


@pytest.mark.asyncio
async def test_real_receipt_periods_preserve_current_approval_of_old_submission(db):
    from bson import BSON
    await owner(db)
    await db.operational_balance_states_v1.insert_one({
        "_id":"owner-one", "owner_id":"owner-one", "status":"active", "revision":1,
        "started_at":"2026-10-31T21:30:01+00:00",
        "engine":{"as_of":"2026-12-18T00:00:00+00:00", "issues":[]},
    })
    base = {"user_id":"owner-one", "driver_id":"driver-one", "order_id":"native-order",
            "payment_method":"card_terminal", "amount":"200.00", "currency":"SAR", "status":"pending"}
    rows = []
    for name, submitted, extra in [
        ("current", "2026-11-01T00:30:01+03:00", {}),
        ("June", "2026-06-30T12:00:00+03:00", {}),
        ("future", "2099-01-01T00:00:00Z", {}),
        ("old-approved-now", "2026-06-30T12:00:00+03:00", {
            "status":"approved", "reviewed_at":"2026-12-01T00:00:00Z",
            "manual_approval_policy":"employee_manual_receipt_approval_v1",
            "manual_approval_event_id":"a"*64, "financial_source":"manual",
            "accounting_posting_status":"queued"}),
        ("unknown", None, {}),
    ]:
        rows.append({"_id":name, "id":name, "assignment_id":name, "order_number":name,
                     "receipt_reference":name, "submitted_at":submitted, **base, **extra})
    await db.store_delivery_payment_reviews.insert_many(rows)
    await db.store_delivery_receipts.insert_many([
        {"_id":r["id"], "user_id":"owner-one", "assignment_id":r["id"],
         "driver_id":"driver-one", "token":r["id"], "status":"bound", "sha256":"b"*64,
         "content":b"PRIVATE-IMAGE"} for r in rows
    ])
    protected = ("users", "operational_balance_states_v1", "store_delivery_payment_reviews", "store_delivery_receipts")
    before = {n:[BSON.encode(r) for r in await db[n].find({}).sort("_id",1).to_list(None)] for n in protected}
    indexes = {n:await db[n].index_information() for n in protected}
    await service.ensure_monitor_index(db)
    for number in range(2):
        if number:
            await db[service.STATE].update_one({"_id":service._identity("owner-one")},
                [{"$set":{"next_run_at":{"$subtract":["$$NOW",1]}}}])
        result = await service.run_cycle(db)
        assert result["status"] == "cycle_completed" and not result["financial_posting_performed"]
        for category in ("driver_receipts", "pos_receipts"):
            state = next(r for r in result["categories"] if r["category"] == category)
            assert state["status"] == ("unchanged_partial" if number else "published_partial")
            page = await section(db, "owner-one", category)
            assert page["coverage"] == "partial" and page["count"] is None
            items = {r["source_id"]:r for r in page["items"]}
            assert set(items) == {"current", "old-approved-now", "unknown"}
            assert items["current"]["status"] == "awaiting_approval"
            assert items["old-approved-now"]["status"] == "awaiting_execution"
            assert items["unknown"]["status"] == "source_unavailable"
            assert "amount" not in items["unknown"]
            assert "PRIVATE" not in repr(page)
    for name in protected:
        assert [BSON.encode(r) for r in await db[name].find({}).sort("_id",1).to_list(None)] == before[name]
        assert await db[name].index_information() == indexes[name]


@pytest.mark.asyncio
async def test_real_empty_native_queues_cannot_accept_a_future_operational_period(db):
    await owner(db)
    await db.operational_balance_states_v1.insert_one({
        "_id":"owner-one", "owner_id":"owner-one", "status":"active", "revision":1,
        "started_at":"2099-11-01T00:00:00+03:00",
        "engine":{"as_of":"2026-12-18T00:00:00+00:00", "issues":[]},
    })
    result = await service.run_cycle(db)
    assert result["status"] == "cycle_completed"
    assert not result["financial_posting_performed"]
    for category in ("orders", "cash_receipts", "drivers"):
        assert next(r for r in result["categories"] if r["category"] == category)["status"] == "source_unavailable"
        page = await section(db, "owner-one", category)
        assert page["coverage"] != "complete" and page["count"] is None and page["items"] == []


@pytest.mark.asyncio
async def test_failure_diagnosis_survives_actual_mongo_control_pipeline_only(db):
    from operational_monitor_failure_diagnostics import DIAGNOSTIC_SCHEMA, failure_diagnostic
    await owner(db)
    original = {"_id": "saved-journal", "amount": "17.00", "private_note": "PRIVATE"}
    await db.general_ledger.insert_one(dict(original))
    assert await service._claim(db, "owner-one", "diagnostic-holder")
    diagnostic = failure_diagnostic(AttributeError("PRIVATE SECRET"), "read_source")
    result = service._result("cycle_completed", source_reads_performed=True, categories=[
        {"category": "advertising", "status": "source_unavailable",
         "diagnostic": diagnostic, "private_source": "SECRET"},
        {"category": "shipping", "status": "published_partial"},
    ])
    assert await service._finish(db, "owner-one", "diagnostic-holder", result)
    control = await db[service.STATE].find_one({"owner_id": "owner-one"})
    assert control["diagnostic_schema"] == DIAGNOSTIC_SCHEMA
    assert control["categories"] == [
        {"category": "advertising", "status": "source_unavailable", "diagnostic": diagnostic},
        {"category": "shipping", "status": "published_partial"},
    ]
    assert "PRIVATE" not in repr(control) and "SECRET" not in repr(control)
    assert "lease_token" not in control
    assert await db.general_ledger.find_one({"_id": original["_id"]}) == original
    assert set(await db.list_collection_names()) == {"users", "general_ledger", service.STATE}


@pytest.mark.asyncio
async def test_real_server_lease_excludes_another_replica(db, monkeypatch):
    await owner(db)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def bounded_cycle(*args, **kwargs):
        calls.append(1)
        entered.set()
        await release.wait()
        return {"enabled": True, "source_reads_performed": True,
                "financial_posting_performed": False, "categories": []}

    monkeypatch.setattr(worker, "run_saved_monitor_cycle", bounded_cycle)
    first = asyncio.create_task(service.run_cycle(db))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = await service.run_cycle(db)
        assert second["status"] == "another_replica_running"
        assert second["source_reads_performed"] is False
        assert calls == [1]
    finally:
        release.set()
        outcome = await first
    assert outcome["status"] == "cycle_completed"


@pytest.mark.asyncio
async def test_staggered_replicas_cannot_repeat_a_finished_scan_before_its_due_time(db, monkeypatch):
    await owner(db)
    calls = []
    async def observed_cycle(*args, **kwargs):
        calls.append(1)
        return {"enabled": True, "source_reads_performed": True,
                "financial_posting_performed": False, "categories": []}
    monkeypatch.setattr(worker, "run_saved_monitor_cycle", observed_cycle)
    assert (await service.run_cycle(db))["status"] == "cycle_completed"
    second = await service.run_cycle(db)
    assert second["status"] == "not_due"
    assert second["source_reads_performed"] is False
    assert calls == [1]


@pytest.mark.asyncio
async def test_revoked_actual_owner_cannot_publish_prepared_source(db, monkeypatch):
    await owner(db)

    async def revoke_then_publish(guarded, **kwargs):
        await db.users.update_one({"id": "owner-one"}, {"$set": {"disabled": True}})
        await guarded[HEADERS].insert_one({
            "owner_id": "owner-one", "schema": "operational-accounting-monitor-v1",
            "category": "expenses",
        })
        pytest.fail("revoked owner published monitoring evidence")

    monkeypatch.setattr(worker, "run_saved_monitor_cycle", revoke_then_publish)
    result = await service.run_cycle(db)
    assert result["status"] == "cycle_unavailable"
    assert await db[HEADERS].count_documents({}) == 0
    assert await db[ITEMS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_expired_holder_cannot_release_a_new_holder(db):
    await owner(db)
    assert await service._claim(db, "owner-one", "old-token")
    await db[service.STATE].update_one(
        {"_id": service._identity("owner-one")},
        [{"$set": {"lease_expires_at": {"$subtract": ["$$NOW", 1]},
                   "next_run_at": {"$subtract": ["$$NOW", 1]}}}])
    assert await service._claim(db, "owner-one", "new-token")
    assert not await service._finish(db, "owner-one", "old-token",
                                     service._result("cycle_completed"))
    assert await service._active_lease(db, "owner-one", "new-token")


@pytest.mark.asyncio
async def test_timeout_cleans_its_own_lease_without_exposing_source_error(db, monkeypatch):
    await owner(db)
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(worker, "run_saved_monitor_cycle", blocked)
    monkeypatch.setattr(service, "CYCLE_TIMEOUT_SECONDS", .02)
    result = await service.run_cycle(db)
    assert result["status"] == "cycle_unavailable"
    assert result["source_reads_performed"] is None
    assert not await service._claim(db, "owner-one", "too-soon-holder")
    await db[service.STATE].update_one(
        {"_id": service._identity("owner-one")},
        [{"$set": {"next_run_at": {"$subtract": ["$$NOW", 1]}}}])
    assert await service._claim(db, "owner-one", "next-holder")
    assert await db.general_ledger.count_documents({}) == 0
