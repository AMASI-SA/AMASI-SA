"""Original completion stays immutable unless native proof and the ledger agree."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from operational_completed_payment_recovery import INBOX, MARKER, RECOVERIES, PAGE, ensure_indexes, page, verify_one
from operational_balance_store import read
from test_operational_balance_integration import run
from test_operational_balance_prospective_payment_mongo import seed, enable, native


async def authorized():
    return None


async def done_fixture(db, monkeypatch):
    state, args, item, txn, at = await seed(db)
    enable(monkeypatch, args)
    await ensure_indexes(db)
    await db[INBOX].update_one({"_id": item["_id"]}, {"$set": {"state": "done", "completed_at": at - timedelta(seconds=1),
                                "attempts": 1, "lease_until": at - timedelta(seconds=1)}})
    before = await db[INBOX].find_one({"_id": item["_id"]})
    return state, args, before, txn, at


def request(db, args, row, at, *, actor="merchant1", request_id=None, verify=authorized):
    return verify_one(db, actor, row["_id"], request_id or uuid4().hex, expected_cutoff=args["cutoff"], verify=verify, clock=lambda: at)


def test_recovery_validates_native_once_and_preserves_done_job(monkeypatch):
    async def execute(db):
        original, args, row, txn, at = await done_fixture(db, monkeypatch)
        observed = asyncio.Event()
        proceed = asyncio.Event()
        async def provider(*a, **kwargs):
            assert a[1:4] == ("merchant1", "/transactions", {"order_id":"580626783"})
            observed.set()
            await proceed.wait()
            return [deepcopy(txn)]
        monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages", provider)
        req_id = uuid4().hex
        task = asyncio.create_task(request(db, args, row, at, request_id=req_id))
        await asyncio.wait_for(observed.wait(), 3)
        assert await db[INBOX].find_one({"_id":row["_id"]}) == row
        assert await read(db, "merchant1") == original
        assert (await request(db, args, row, at))["status"] == "checking"
        proceed.set()
        result = await task
        assert result["status"] == "posted" and result["amount"] == "173.99", result
        assert result["payment_method"] == "tamara" and len(result["receipt_key"]) == 64
        saved = await db[INBOX].find_one({"_id":row["_id"]})
        assert {k:v for k,v in saved.items() if k != MARKER} == row
        assert saved[MARKER]["effect"] == "posted" and saved[MARKER]["revision"] == result["revision"]
        state = await read(db,"merchant1")
        assert len(state["audit"]) == 1 and len(state["engine"]["facts"]) == 1
        assert state["movements"] == original["movements"] and state["openings"] == original["openings"]
        for _ in range(2):
            assert await request(db, args, row, at, request_id=req_id) == result
        audit = await db[RECOVERIES].find_one({"_id":row["_id"]})
        assert audit["original_completed_at"] == row["completed_at"] and audit["attempts"] == 1
        assert "token" not in audit and "lease_until" not in audit
        assert await read(db,"merchant1") == state
    run(execute)


@pytest.mark.parametrize("case", ["missing_native", "amount_mismatch", "rollback", "before_cutoff", "other_owner", "unsigned_payload", "manual_other_reference"])
def test_mismatch_or_failure_never_reopens_or_posts(monkeypatch,case):
    async def execute(db):
        original, args, row, txn, at = await done_fixture(db, monkeypatch)
        if case == "missing_native":
            async def none(*args, **kwargs): return []
            monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages", none)
        else:
            native(monkeypatch, {**txn, "total": {"amount":"99.00","currency":"SAR"}} if case=="amount_mismatch" else txn)
        if case == "rollback":
            import operational_completed_payment_recovery as recovery
            ack = recovery.acknowledge_completed
            async def abort(*args, **kwargs):
                await ack(*args, **kwargs)
                raise RuntimeError("injected after marker")
            monkeypatch.setattr(recovery,"acknowledge_completed",abort)
        if case == "manual_other_reference":
            from operational_balance_store import STATES
            manual = {"status":"confirmed","order_number":row["order_number"],"destination_type":"provider",
                      "destination_id":"tamara","reference":"independent-manual-reference","amount":"173.99"}
            await db[STATES].update_one({"_id":"merchant1"},{"$set":{"customer_collections":[manual]}})
            original = await read(db,"merchant1")
        if case in ("before_cutoff", "unsigned_payload"):
            change = {"created_at": at-timedelta(days=5)} if case=="before_cutoff" else {"event.data.id":"another"}
            await db[INBOX].update_one({"_id":row["_id"]},{"$set":change})
            row = await db[INBOX].find_one({"_id":row["_id"]})
        result = await request(db,args,row,at,actor="foreign" if case=="other_owner" else "merchant1")
        assert result["status"] in ("not_eligible", "held"), result
        if case == "manual_other_reference": assert result["reason"] == "capture_manual_collection_overlap"
        assert await db[INBOX].find_one({"_id":row["_id"]}) == row
        assert await read(db,"merchant1") == original
        assert await db.general_ledger.count_documents({}) == 0
        if case == "other_owner":
            assert await db[RECOVERIES].count_documents({}) == 0
    run(execute)


def test_page_fences_owner_period_and_fixed_upper_bound(monkeypatch):
    async def execute(db):
        _, args, row, txn, at = await done_fixture(db,monkeypatch)
        t = row["created_at"]
        for n in range(1, PAGE+3):
            await db[INBOX].insert_one({**row,"_id":f"{n:064x}","order_number":str(2000+n)})
        await db[INBOX].insert_one({**row,"_id":"f"*64,"user_id":"neighbor"})
        await db[INBOX].insert_one({**row,"_id":"e"*64,"created_at":t-timedelta(days=10)})
        first = await page(db,"merchant1",clock=lambda:at)
        assert len(first["rows"]) == PAGE and first["next"]
        await db[INBOX].insert_one({**row,"_id":"a"*64,"created_at":at+timedelta(seconds=1)})
        second = await page(db,"merchant1",until=first["until"],**first["next"],clock=lambda:at+timedelta(seconds=2))
        seen = [r["event_id"] for r in first["rows"]+second["rows"]]
        assert len(seen) == len(set(seen)) == PAGE+3 and second["next"] is None
        assert not set(("f"*64,"e"*64,"a"*64)).intersection(seen)
        assert all(r["status"]=="not_checked" for r in first["rows"]+second["rows"])
        assert not await db[RECOVERIES].count_documents({})
    run(execute)

def test_owner_routes_reject_staff_and_substituted_scope_before_write(monkeypatch):
    from fastapi import FastAPI, APIRouter, Header
    from httpx import ASGITransport, AsyncClient
    from operational_completed_payment_recovery_routes import attach_completed_payment_recovery

    async def execute(db):
        original, args, row, _, _ = await done_fixture(db, monkeypatch)
        async def user(x_actor: str = Header(default="merchant1")):
            return {"id": x_actor, "role": "owner" if x_actor == "merchant1" else "employee"}
        async def scope(database, actor, mode):
            assert database is db and mode in ("reports", "move")
            return actor, "merchant1", "mezan2"
        app, router = FastAPI(), APIRouter()
        attach_completed_payment_recovery(router, db, user, scope)
        app.include_router(router)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
            url = "/payment-events/completed-recovery"
            assert (await client.get(url, headers={"x-actor":"foreign"})).status_code == 403
            response = await client.get(url)
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store, private"
            payload = dict(expected_session_scope="0"*64, expected_cutoff=args["cutoff"],
                           event_id=row["_id"], request_id=uuid4().hex)
            assert (await client.post(url,json=payload)).status_code == 403
            assert await db[RECOVERIES].count_documents({}) == 0
            assert (await client.get(url,params={"after_id":row["_id"]})).status_code == 422
            assert await read(db,"merchant1") == original
    run(execute)

def test_already_recognized_capture_has_one_money_effect_across_different_completed_events(monkeypatch):
    from test_operational_balance_prospective_payment_mongo import another_event
    async def execute(db):
        original, args, row, txn, at = await done_fixture(db, monkeypatch)
        native(monkeypatch,txn)
        other = another_event(row)
        await db[INBOX].insert_one(other)
        first, second = await asyncio.gather(request(db,args,row,at),request(db,args,other,at))
        assert {first["status"],second["status"]} == {"posted","already_posted"}, (first,second)
        assert first["receipt_key"] == second["receipt_key"]
        saved = await read(db,"merchant1")
        assert len(saved["audit"]) == len(saved["engine"]["facts"]) == 1
        assert saved["openings"] == original["openings"] and saved["movements"] == original["movements"]
        assert await db[RECOVERIES].count_documents({"status":"posted"}) == 1
    run(execute)
