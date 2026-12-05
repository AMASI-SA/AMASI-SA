"""An explicit owner request uses one due real worker claim and requires original payment proof."""
import asyncio
from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import HTTPException
import pytest

from operational_balance_store import STATES, read
from operational_completed_payment_recovery import INBOX, MARKER, RECOVERIES, ensure_indexes, page, verify_one
from operational_pending_payment_recovery import verify_pending
from salla_integration import payment_update_inbox as worker
from test_operational_balance_integration import run
from test_operational_balance_prospective_payment_mongo import another_event, enable, native, ready_job, seed


async def authorized():
    pass


def check(db, args, row, now, *, owner="merchant1", attempt=None, verify=authorized):
    return verify_pending(db, owner, row["_id"], attempt or uuid4().hex,
                          expected_cutoff=args["cutoff"], verify=verify, clock=lambda:now)


async def fixture(db, monkeypatch, kind="order.created"):
    original, args, item, txn, now = await seed(db)
    enable(monkeypatch, args)
    await ensure_indexes(db)
    await db[INBOX].delete_one({"_id":item["_id"]})
    item = another_event(item,kind)
    await db[INBOX].insert_one(item)
    await ready_job(db,item,now)
    return original,args,item,txn,now


@pytest.mark.parametrize("kind", ["order.created", "order.payment.updated", "order.updated"])
def test_pending_and_completed_share_one_native_receipt_across_event_types(monkeypatch, kind):
    async def scenario(db):
        original,args,item,txn,now = await fixture(db,monkeypatch,kind)
        native(monkeypatch,txn)
        legacy, sync = AsyncMock(side_effect=AssertionError()), AsyncMock(side_effect=AssertionError())
        monkeypatch.setattr("operational_payment_salla_event_capture.stage_verified_payment_update",legacy)
        monkeypatch.setattr(worker,"sync_order_from_verified_webhook",sync)
        response = await check(db,args,item,now)
        assert response["status"] == "posted" and response["receipt_origin"] == "owner_pending", response
        assert response["amount"] == "173.99" and response["payment_method"] == "tamara"
        assert await check(db,args,item,now) == response
        row = await db[INBOX].find_one({"_id":item["_id"]})
        assert row["state"] == "done" and row["attempts"] == 1 and row[MARKER]["effect"] == "posted"
        second = another_event(item, "order.updated" if kind != "order.updated" else "order.created")
        await db[INBOX].insert_one({**second, "state":"done", "completed_at":now})
        prior = await verify_one(db,"merchant1",second["_id"],uuid4().hex,expected_cutoff=args["cutoff"],
                                 verify=authorized,clock=lambda:now)
        assert prior["status"] == "already_posted" and prior["receipt_key"] == response["receipt_key"]
        observed = await read(db,"merchant1")
        assert len(observed["audit"]) == len(observed["engine"]["facts"]) == 1
        assert observed["openings"] == original["openings"] and observed["movements"] == original["movements"]
        found = await page(db,"merchant1",clock=lambda:now)
        assert {r["receipt_origin"] for r in found["rows"]} == {"owner_pending","owner_completed"}
        assert await db[RECOVERIES].count_documents({"status":"posted"}) == 1
        sync.assert_not_awaited(); legacy.assert_not_awaited()
    run(scenario)


@pytest.mark.parametrize("winner", ["owner","worker"])
def test_real_background_lease_and_manual_request_race_share_one_result(monkeypatch,winner):
    async def scenario(db):
        original,args,item,txn,now = await fixture(db,monkeypatch)
        monkeypatch.setattr("operational_payment_prospective_capture_writer._clock",lambda:now)
        entered,resume=asyncio.Event(),asyncio.Event()
        async def provider(*a,**kw):
            entered.set()
            await resume.wait()
            return [deepcopy(txn)]
        monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages",provider)
        first = asyncio.create_task(check(db,args,item,now) if winner=="owner" else worker.run_once(db,now=now,limit=1))
        try:
            await asyncio.wait_for(entered.wait(),3)
            leased = await db[INBOX].find_one({"_id":item["_id"]})
            assert leased["state"] == "pending" and leased["attempts"] == 1
            if winner=="owner":
                await worker.run_once(db,now=now,limit=1)
            manual = await check(db,args,item,now)
            assert manual["status"] == "checking"
            assert await read(db,"merchant1") == original
        finally:
            resume.set()
            await first
        saved = await check(db,args,item,now)
        assert saved["status"] == "posted" and saved["receipt_origin"] == ("worker" if winner=="worker" else "owner_pending")
        assert saved["payment_method"] == "tamara" and len(saved["receipt_key"]) == 64
        assert (await db[INBOX].find_one({"_id":item["_id"]}))["attempts"] == 1
        assert len((await read(db,"merchant1"))["engine"]["facts"]) == 1
    run(scenario)


@pytest.mark.parametrize("block", ["proof","abort","scope","clock","wrong_owner","scope_revoked","old",
                                    "changed_activation","done_race","manual_overlap"])
def test_holds_are_precise_and_preserve_normal_retry_and_money(monkeypatch,block):
    async def scenario(db):
        original,args,item,txn,now = await fixture(db,monkeypatch)
        native(monkeypatch,txn)
        if block == "proof":
            from salla_integration.service import SallaError
            async def forbidden(*a,**kw): raise SallaError("sensitive text",status_code=403)
            monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages",forbidden)
        if block == "abort":
            import operational_pending_payment_recovery as module
            save = module.save_pending_receipt
            async def abort(*args,**kwargs):
                await save(*args,**kwargs)
                raise RuntimeError("simulate post-audit abort")
            monkeypatch.setattr(module, "save_pending_receipt",abort)
        if block == "manual_overlap":
            await db[STATES].update_one({"_id":"merchant1"},{"$set":{"customer_collections":[
                {"order_number":item["order_number"],"reference":"other","status":"confirmed","amount":"173.99"}]}})
            original = await read(db,"merchant1")
        if block == "scope":
            await db[INBOX].update_one({"_id":item["_id"]},{"$set":{"event.data.id":"999"}})
        if block == "clock":
            await db[INBOX].update_one({"_id":item["_id"]},{"$set":{"next_attempt_at":now+timedelta(minutes=2)}})
        if block == "old":
            await db[INBOX].update_one({"_id":item["_id"]},{"$set":{"created_at":now-timedelta(days=9)}})
        if block == "done_race":
            await db[INBOX].update_one({"_id":item["_id"]},{"$set":{"state":"done","completed_at":now}})
        async def verify():
            if block == "scope_revoked" and verify.calls == 2: raise HTTPException(403,"denied")
            if block == "changed_activation" and verify.calls == 2:
                monkeypatch.setenv("OPERATIONAL_PAYMENT_PROSPECTIVE_DIRECT_FROM",(now+timedelta(seconds=30)).isoformat())
            verify.calls += 1
        verify.calls = 0
        req = uuid4().hex
        coro = check(db,args,item,now,attempt=req,verify=verify,owner="foreign" if block=="wrong_owner" else "merchant1")
        if block == "scope_revoked":
            with pytest.raises(HTTPException): await coro
            result = {"reason":"prospective_owner_scope_changed"}
        else:
            result = await coro
        saved = await db[INBOX].find_one({"_id":item["_id"]})
        if block in ("old","clock","wrong_owner","done_race"):
            assert saved["attempts"] == 0 and result["status"] in ("not_eligible","retry_scheduled"), result
        else:
            assert saved["attempts"] == 1 and saved["state"] == "pending"
            reasons = {"proof":"prospective_native_read_forbidden","abort":"prospective_verification_unavailable",
                       "scope":"prospective_event_digest_invalid","scope_revoked":"prospective_owner_scope_changed",
                       "changed_activation":"prospective_activation_changed","manual_overlap":"capture_manual_collection_overlap"}
            assert saved[worker.PROSPECTIVE_HOLD] == {"reason": reasons[block]}, (block,result,saved)
            assert result["reason"] == reasons[block]
            assert (saved["next_attempt_at"]-saved["last_attempt_at"]).total_seconds() == 10
            if block == "proof":
                repeat = await check(db,args,item,now+timedelta(seconds=11),attempt=req)
                assert repeat["status"] == "held" and repeat["reason"] == result["reason"]
                await check(db,args,item,now+timedelta(seconds=1))
                assert (await db[INBOX].find_one({"_id":item["_id"]}))["attempts"] == 1
            if block == "manual_overlap":
                monkeypatch.setattr("operational_payment_prospective_capture_writer._clock",lambda:now+timedelta(seconds=12))
                await worker.run_once(db,now=now+timedelta(seconds=12),limit=1)
                assert (await db[INBOX].find_one({"_id":item["_id"]}))[worker.PROSPECTIVE_HOLD]["reason"] == reasons[block]
        assert await read(db,"merchant1") == original
        assert MARKER not in saved and not await db[RECOVERIES].count_documents({})
    run(scenario)


@pytest.mark.parametrize("job_state", ["pending", "done"])
def test_updated_notice_with_valid_digest_still_needs_signed_payment_discovery(monkeypatch,job_state):
    async def scenario(db):
        original,args,item,txn,now = await fixture(db,monkeypatch)
        event = deepcopy(item["event"])
        event["data"] = {key:event["data"][key] for key in ("id","reference_id") if key in event["data"]}
        changed = another_event({**item,"event":event}, "order.updated")
        await db[INBOX].delete_one({"_id":item["_id"]})
        await db[INBOX].insert_one({**changed,"state":job_state,"completed_at":now,
                                    "next_attempt_at":now,"lease_until":now,"attempts":0})
        lookup = AsyncMock(side_effect=AssertionError("must hold before native read"))
        monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages",lookup)
        result = await (check(db,args,changed,now) if job_state=="pending" else verify_one(
            db,"merchant1",changed["_id"],uuid4().hex,expected_cutoff=args["cutoff"],verify=authorized,clock=lambda:now))
        assert result["reason"] == "prospective_signed_update_ineligible", result
        lookup.assert_not_awaited()
        assert await read(db,"merchant1") == original
        assert (await db[INBOX].find_one({"_id":changed["_id"]}))["state"] == job_state
    run(scenario)


def test_page_keeps_events_completing_during_anchored_scan(monkeypatch):
    async def scenario(db):
        original,args,item,txn,now = await fixture(db,monkeypatch)
        await db[INBOX].delete_one({"_id":item["_id"]})
        for n in range(7):
            await db[INBOX].insert_one({**item,"_id":f"{n:064x}","created_at":now,
                "state":"pending" if n%2==0 else "done","completed_at":now,"next_attempt_at":now,"lease_until":now})
        first = await page(db,"merchant1",clock=lambda:now)
        assert len(first["rows"]) == 5 and {r["state"] for r in first["rows"]} == {"pending","done"}
        later=now+timedelta(seconds=2)
        await db[INBOX].update_one({"_id":f"{6:064x}"},{"$set":{"state":"done","completed_at":later}})
        await db[INBOX].insert_one({**item,"_id":"f"*64,"created_at":later,"state":"pending"})
        second = await page(db,"merchant1",until=first["until"],**first["next"],clock=lambda:later)
        assert [r["event_id"] for r in first["rows"]+second["rows"]] == [f"{n:064x}" for n in range(7)]
        assert second["rows"][-1]["state"] == "done" and second["next"] is None
        assert await read(db,"merchant1") == original
    run(scenario)
