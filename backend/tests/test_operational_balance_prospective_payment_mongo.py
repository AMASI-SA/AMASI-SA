"""Prospective first-capture commit against isolated real Mongo only.

The source API is replaced by a single synthetic authenticated response;
the real planner, reducer, evidence, archive, transaction and owner fences
are used. No production service is imported or contacted.
"""
import asyncio
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import json

import pytest
from fastapi import HTTPException

from operational_balance_store import STATES, initial, read
from operational_payment_prospective_capture_writer import (
    FLAG, CUTOFF, MARKER, FEE_COLLECTION, INBOX, FENCE, post_claimed_full_capture,
)
from operational_provider_transaction_evidence import COLLECTION
from test_operational_balance_integration import run
from test_operational_payment_prospective_capture_source import sources


async def seed(db):
    state, args, memory, item, row, now = sources()
    state = {**initial("merchant1"), **state, "revision": 1, "openings": {}, "movements": []}
    await db[STATES].insert_one(deepcopy(state))
    for name, collection in memory.items():
        await db[name].insert_many(deepcopy(collection.rows))
    return state, args, item, row, now


def enable(monkeypatch, args):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(CUTOFF, args["cutoff"])
    monkeypatch.setenv("OPERATIONAL_PAYMENT_DIRECT_POST_ENABLED", "1")
    monkeypatch.setenv("OPERATIONAL_PAYMENT_EVIDENCE_CAPTURE_ENABLED", "1")


def native(monkeypatch, row):
    async def complete(db, owner, path, params, *, max_pages):
        assert owner == "merchant1" and path == "/transactions"
        assert params == {"order_id":"580626783"} and max_pages == 3
        return [deepcopy(row)]
    monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages", complete)


def another_event(item, kind="order.payment.updated"):
    event = deepcopy(item["event"])
    event["event"] = kind
    return {**deepcopy(item), "event": event, "claim": "claim2",
            "_id": sha256(json.dumps(event, sort_keys=True, default=str).encode()).hexdigest()}


def test_post_commits_native_batch_money_and_inbox_receipt_despite_stale_global_state(monkeypatch):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        result = await post_claimed_full_capture(db, item, clock=lambda:now)
        assert result["status"] == "posted", result
        saved = await read(db, "merchant1")
        assert saved["revision"] == 2
        assert saved["engine"]["as_of"] == original["engine"]["as_of"]
        assert saved["engine"]["obligations"]["provider:580626783"]["confirmed"] == "173.99"
        assert saved["engine"]["facts"]["capture:t-transaction-01"]["amount"] == "173.99"
        assert saved["openings"] == original["openings"] and saved["movements"] == original["movements"]
        assert len(saved["audit"]) == 1
        record, = saved["payment_event_evidence_inbox"].values()
        assert record["status"] == "already_recognized"
        assert await db[COLLECTION].count_documents({"user_id":"merchant1"}) == 1
        receipt = await db[INBOX].find_one({"_id":item["_id"]})
        assert receipt["state"] == "done" and receipt[MARKER]["revision"] == 2
        assert (await db["unified_orders"].find_one({"_id":"canonical"}))[FENCE] == 1
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("second_kind", ["order.payment.updated", "order.updated"])
def test_two_different_signed_events_for_same_capture_never_double_credit(monkeypatch, second_kind):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        second = another_event(item, second_kind)
        await db[INBOX].insert_one(deepcopy(second))
        results = await asyncio.gather(
            post_claimed_full_capture(db, item, clock=lambda:now),
            post_claimed_full_capture(db, second, clock=lambda:now))
        assert sorted(r["status"] for r in results) == ["already_posted", "posted"], results
        saved = await read(db, "merchant1")
        assert len(saved["audit"]) == 1
        assert len(saved["engine"]["facts"]) == len(saved["engine"]["obligations"]) == 1
        assert saved["engine"]["obligations"]["provider:580626783"]["confirmed"] == "173.99"
        assert await db[COLLECTION].count_documents({"user_id":"merchant1"}) == 1
        assert await db[INBOX].count_documents({"state":"done"}) == 2
    run(scenario)


@pytest.mark.parametrize("block", ["disabled", "before_cutoff", "native_phase",
                                   "other_order_ref", "expired_lease", "abort_after_batch"])
def test_refusal_or_transaction_abort_never_changes_money_or_acknowledges(monkeypatch, block):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        if block == "disabled":
            monkeypatch.delenv(FLAG)
        elif block == "before_cutoff":
            monkeypatch.setenv(CUTOFF, (now - timedelta(minutes=1)).isoformat())
        elif block == "native_phase":
            await db["mz2_atomic_owners"].insert_one({"_id":"merchant1","ledger_backend_state":"v2_active"})
        elif block == "other_order_ref":
            await db["unified_orders"].insert_one({"user_id":"merchant1","order_number":"999",
                "raw_by_source":{"salla_direct":{"id":999,"payment":{"reference":"t-transaction-01"}}}})
        elif block == "expired_lease":
            await db[INBOX].update_one({"_id":item["_id"]},{"$set":{"lease_until":now}})
        elif block == "abort_after_batch":
            import operational_payment_prospective_capture_writer as writer
            real = writer._save_batch
            async def fail_after_batch(*a, **kw):
                await real(*a, **kw)
                raise HTTPException(503, "test_abort_after_native_batch")
            monkeypatch.setattr(writer,"_save_batch",fail_after_batch)
        if block == "abort_after_batch":
            with pytest.raises(HTTPException):
                await post_claimed_full_capture(db, item, clock=lambda:now)
        else:
            result = await post_claimed_full_capture(db, item, clock=lambda:now)
            assert result["status"] in {"disabled","not_applicable","held"}, result
        assert await read(db,"merchant1") == original
        assert await db[COLLECTION].count_documents({}) == 0
        saved = await db[INBOX].find_one({"_id":item["_id"]})
        assert saved["state"] == "pending" and MARKER not in saved
        assert FENCE not in await db["unified_orders"].find_one({"_id":"canonical"})
    run(scenario)


@pytest.mark.parametrize("gap", ["missing", "empty", "changed", "duplicate", "malformed"])
def test_fee_review_commits_proved_principal_and_receipt_once_without_fee_or_bank_write(monkeypatch, gap):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        if gap == "missing":
            await db[FEE_COLLECTION].delete_many({"user_id": "merchant1"})
        elif gap == "empty":
            await db[FEE_COLLECTION].update_one({"user_id": "merchant1"}, {"$set": {"policies": []}})
        elif gap == "changed":
            await db[FEE_COLLECTION].update_one({"user_id": "merchant1"}, {"$set": {"policies.0.percentage": "20.00"}})
        elif gap == "malformed":
            await db[FEE_COLLECTION].update_one({"user_id": "merchant1"}, {"$set": {"policies": None}})
        else:
            copy = await db[FEE_COLLECTION].find_one({"user_id": "merchant1"})
            copy.pop("_id")
            await db[FEE_COLLECTION].insert_one(copy)
        fees_before = await db[FEE_COLLECTION].find({}).sort("_id", 1).to_list(None)
        result = await post_claimed_full_capture(db, item, clock=lambda: now)
        assert result["status"] == "posted", result
        saved = await read(db, "merchant1")
        key = "provider:580626783"
        assert saved["engine"]["obligations"][key]["confirmed"] == "173.99"
        assert saved["engine"]["obligations"][key]["fee_estimate_complete"] is False
        assert key not in saved["engine"]["provider_reports"]
        assert saved["engine"]["as_of"] == original["engine"]["as_of"]
        assert saved["engine"]["provider_fee_inputs"] == original["engine"]["provider_fee_inputs"]
        assert saved["movements"] == original["movements"] and saved["openings"] == original["openings"]
        assert await db[FEE_COLLECTION].find({}).sort("_id", 1).to_list(None) == fees_before
        receipt = await db[INBOX].find_one({"_id": item["_id"]})
        assert receipt["state"] == "done" and receipt[MARKER]["revision"] == 2
        second = another_event(item)
        await db[INBOX].insert_one(deepcopy(second))
        again = await post_claimed_full_capture(db, second, clock=lambda: now)
        assert again["status"] == "already_posted", again
        repeated = await read(db, "merchant1")
        # A second signed event adds its legitimate evidence provenance and
        # may advance the aggregate revision; no monetary component changes.
        for component in ("engine", "openings", "movements", "audit"):
            assert repeated[component] == saved[component]
        assert len(repeated["payment_event_evidence_inbox"]) == 1
        assert await db[FEE_COLLECTION].find({}).sort("_id", 1).to_list(None) == fees_before
        assert await db[INBOX].count_documents({"state": "done"}) == 2
        assert await db[COLLECTION].count_documents({"user_id": "merchant1"}) == 1
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


async def ready_job(db, item, now):
    await db[INBOX].update_one({"_id":item["_id"]},
        {"$set":{"next_attempt_at":now, "lease_until":now, "attempts":0}})


@pytest.mark.parametrize("kind", ["order.created", "order.payment.updated", "order.updated"])
def test_worker_posts_new_paid_event_without_running_legacy_financial_path(monkeypatch, kind):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        from salla_integration import payment_update_inbox as worker
        import operational_payment_prospective_capture_writer as writer
        import operational_payment_salla_event_capture as legacy
        from unittest.mock import AsyncMock
        monkeypatch.setattr(writer, "_clock", lambda:now)
        old = AsyncMock(side_effect=AssertionError("legacy financial path must not run"))
        monkeypatch.setattr(legacy, "stage_verified_payment_update", old)
        sync = AsyncMock(return_value={"synced":True})
        monkeypatch.setattr(worker, "sync_order_from_verified_webhook", sync)
        if kind != "order.created":
            second = another_event(item, kind)
            await db[INBOX].delete_one({"_id":item["_id"]})
            await db[INBOX].insert_one(second)
            item = second
        await ready_job(db, item, now)
        await worker.run_once(db, now=now, limit=1)
        receipt = await db[INBOX].find_one({"_id":item["_id"]})
        assert receipt["state"] == "done" and receipt[MARKER]["status"] == "posted"
        assert receipt["attempts"] == 1
        assert receipt[MARKER]["revision"] == 2
        assert (await read(db,"merchant1"))["engine"]["obligations"]["provider:580626783"]["confirmed"] == "173.99"
        old.assert_not_awaited()
        assert sync.await_count == int(kind == "order.payment.updated")
    run(scenario)


def test_worker_held_payment_retries_when_evidence_arrives_without_legacy_fallback(monkeypatch):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        from salla_integration import payment_update_inbox as worker
        import operational_payment_prospective_capture_writer as writer
        import operational_payment_salla_event_capture as legacy
        from unittest.mock import AsyncMock
        current = [now]
        monkeypatch.setattr(writer, "_clock", lambda:current[0])
        old = AsyncMock(side_effect=AssertionError("held payment cannot fall through"))
        monkeypatch.setattr(legacy, "stage_verified_payment_update", old)
        native(monkeypatch, {**row, "paid_at":None})
        await ready_job(db, item, now)
        await worker.run_once(db, now=now, limit=1)
        waiting = await db[INBOX].find_one({"_id":item["_id"]})
        assert waiting["state"] == "pending"
        assert waiting[worker.PROSPECTIVE_HOLD]["reason"] == "prospective_native_capture_unverified"
        assert MARKER not in waiting
        assert await read(db,"merchant1") == original
        current[0] = now + timedelta(seconds=20)
        native(monkeypatch, row)
        await worker.run_once(db, now=current[0], limit=1)
        final = await db[INBOX].find_one({"_id":item["_id"]})
        assert final["state"] == "done" and final["attempts"] == 2
        assert MARKER in final and worker.PROSPECTIVE_HOLD not in final
        old.assert_not_awaited()
        assert len((await read(db,"merchant1"))["engine"]["facts"]) == 1
    run(scenario)


def test_worker_lost_ack_after_atomic_commit_cannot_reopen_paid_event(monkeypatch):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        from salla_integration import payment_update_inbox as worker
        import operational_payment_prospective_capture_writer as writer
        monkeypatch.setattr(writer, "_clock", lambda:now)
        real_apply = worker._apply
        async def lost_ack(db, claimed):
            result = await real_apply(db, claimed)
            assert result == "done"
            raise TimeoutError("synthetic acknowledgement lost after commit")
        monkeypatch.setattr(worker, "_apply", lost_ack)
        await ready_job(db, item, now)
        await worker.run_once(db, now=now, limit=1)
        saved = await read(db,"merchant1")
        final = await db[INBOX].find_one({"_id":item["_id"]})
        assert final["state"] == "done" and MARKER in final
        assert saved["revision"] == 2
        assert final["attempts"] == 1
        await worker.run_once(db, now=now + timedelta(minutes=5), limit=1)
        assert await read(db,"merchant1") == saved
        assert await db[INBOX].find_one({"_id":item["_id"]}) == final
    run(scenario)


def test_worker_default_off_keeps_original_staging_and_no_prospective_write(monkeypatch):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        monkeypatch.delenv(FLAG)
        from salla_integration import payment_update_inbox as worker
        import operational_payment_salla_event_capture as legacy
        from unittest.mock import AsyncMock
        old = AsyncMock(return_value=True)
        monkeypatch.setattr(legacy, "stage_verified_payment_update", old)
        await ready_job(db, item, now)
        await worker.run_once(db, now=now, limit=1)
        final = await db[INBOX].find_one({"_id":item["_id"]})
        assert final["state"] == "done" and MARKER not in final
        assert await read(db,"merchant1") == original
        old.assert_awaited_once()
    run(scenario)


@pytest.mark.parametrize("use_partial", [False, True])
def test_new_order_first_payment_can_confirm_exact_zero_forecast(monkeypatch, use_partial):
    from test_operational_payment_prospective_capture_plan import partial_fixture, add_zero_forecast
    from operational_payment_prospective_capture_writer import PARTIAL_FLAG, FORECAST_FLAG
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        monkeypatch.setenv(FORECAST_FLAG,"1")
        monkeypatch.setenv(PARTIAL_FLAG,"1" if use_partial else "0")
        add_zero_forecast(original)
        await db[STATES].replace_one({"_id":"merchant1"},deepcopy(original))
        if use_partial:
            _, part = partial_fixture()
            raw = part["source"]["raw_by_source"]["salla_direct"]
            await db["unified_orders"].update_one({"_id":"canonical"},
                {"$set":{"raw_by_source.salla_direct":raw}})
            event = {**item["event"], "data":deepcopy(raw)}
            replacement = {**item,"event":event,
                "_id":sha256(json.dumps(event,sort_keys=True,default=str).encode()).hexdigest()}
            await db[INBOX].delete_one({"_id":item["_id"]})
            await db[INBOX].insert_one(deepcopy(replacement))
            item = replacement
            row["total"]["amount"] = "100.00"
        native(monkeypatch,row)
        result = await post_claimed_full_capture(db,item,clock=lambda:now)
        assert result["status"] == "posted",result
        saved = await read(db,"merchant1")
        assert len(saved["engine"]["obligations"]) == 1
        assert saved["engine"]["obligations"]["provider:580626783"]["confirmed"] == ("100.00" if use_partial else "173.99")
        assert saved["engine"]["as_of"] == original["engine"]["as_of"]
        assert await db[INBOX].count_documents({"state":"done"}) == 1
    run(scenario)

def test_changed_order_discovers_payment_once_and_never_posts_from_notice_alone(monkeypatch):
    async def scenario(db):
        from salla_integration import payment_update_inbox as worker
        from operational_payment_prospective_capture_writer import eligible_order_update_notice
        from unittest.mock import AsyncMock
        original, args, item, native_row, now = await seed(db)
        enable(monkeypatch, args)
        raw = deepcopy(item["event"]["data"])
        notice = {"event": "order.updated", "merchant": "100", "data": raw}
        assert eligible_order_update_notice(raw, now)
        assert not eligible_order_update_notice({**raw, "is_pending_payment": True}, now)
        assert not eligible_order_update_notice({**raw, "created_at": "2020-01-01T00:00:00Z"}, now)
        raw["payment_method"] = {"slug": raw["payment_method"], "unrelated": "private-method"}
        raw["amounts"]["total"]["unrelated"] = "private-amount"
        raw["customer"] = {"email": "private@example.invalid"}
        raw["items"] = [{"engraving": "private"}]
        raw.setdefault("payment", {})["receipt_url"] = "private-receipt"
        first = await worker.enqueue_verified_payment(db, notice)
        assert first
        raw["updated_at"] = "2030-01-01T00:00:00Z"
        raw["customer"]["email"] = "different@example.invalid"
        assert await worker.enqueue_verified_payment(db, notice) == first
        pending = await db[INBOX].find_one({"_id": first})
        assert "private" not in repr(pending) and pending["state"] == "pending"
        assert await read(db, "merchant1") == original
        # Native permission loss or a disabled path must never enter legacy.
        old = AsyncMock(side_effect=AssertionError("legacy path called"))
        monkeypatch.setattr("operational_payment_salla_event_capture.stage_verified_payment_update", old)
        monkeypatch.delenv(FLAG)
        assert await worker._stage_or_post(db, pending) == "pending"
        assert await read(db, "merchant1") == original
        old.assert_not_awaited()
    run(scenario)

@pytest.mark.parametrize(("status", "reason"), [
    (403, "prospective_native_read_forbidden"), (401, "prospective_native_authentication_required"),
    (429, "prospective_native_rate_limited"), (503, "prospective_native_read_unavailable")])
def test_native_read_denial_replaces_stale_hold_without_money_or_sensitive_body(monkeypatch, status, reason):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        from salla_integration import payment_update_inbox as worker
        from salla_integration.service import SallaError
        import operational_payment_prospective_capture_writer as writer
        from unittest.mock import AsyncMock
        monkeypatch.setattr(writer, "_clock", lambda: now)
        monkeypatch.setattr("salla_integration.courier_delivery_sync._complete_pages",
                            AsyncMock(side_effect=SallaError("private-response", status_code=status)))
        await ready_job(db, item, now)
        await db[INBOX].update_one({"_id": item["_id"]},
            {"$set": {worker.PROSPECTIVE_HOLD: {"reason": "prospective_source_identity_ambiguous"}}})
        await worker.run_once(db, now=now, limit=1)
        saved = await db[INBOX].find_one({"_id": item["_id"]})
        assert saved["state"] == "pending" and saved[worker.PROSPECTIVE_HOLD] == {"reason": reason}
        assert MARKER not in saved and "private-response" not in repr(saved)
        assert await read(db, "merchant1") == original
    run(scenario)

@pytest.mark.parametrize("collision", [False, True])
def test_numeric_order_number_is_verified_across_bson_types(monkeypatch, collision):
    async def scenario(db):
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        await db.unified_orders.update_one({"_id": "canonical"},
            {"$set": {"order_number": int(item["order_number"])}})
        if collision:
            await db.unified_orders.insert_one({"user_id": "merchant1", "order_number": item["order_number"],
                "raw_by_source": {"salla_direct": {"id": "999"}}})
        native(monkeypatch, row)
        result = await post_claimed_full_capture(db, item, clock=lambda: now)
        if collision:
            assert result == {"status": "held", "reason": "prospective_order_number_missing_or_ambiguous"}
            assert await read(db, "merchant1") == original
            assert await db[COLLECTION].count_documents({}) == 0
        else:
            assert result["status"] == "posted", result
            assert result["amount"] == "173.99"
    run(scenario)


def test_updated_order_number_alias_admission(monkeypatch):
    async def scenario(db):
        from salla_integration import payment_update_inbox as worker
        _, args, item, _, now = await seed(db)
        enable(monkeypatch, args)
        raw = deepcopy(item["event"]["data"])
        raw["order_number"] = raw.pop("reference_id")
        update = {"event": "order.updated", "merchant": "100", "data": raw}
        key = await worker.enqueue_verified_payment(db, update)
        assert key and (await db[INBOX].find_one({"_id": key}))["order_number"] == item["order_number"]
        raw["reference_id"] = "999"
        assert await worker.enqueue_verified_payment(db, update) is None
        assert await db[INBOX].count_documents({}) == 2
    run(scenario)

@pytest.mark.parametrize("change", [{"status": "not_connected"}, {"token_revision": "next-revision"}])
def test_changed_grant_before_commit_leaves_all_money_and_receipts_untouched(monkeypatch, change):
    async def scenario(db):
        from operational_payment_direct_provider import InitialCaptureHold
        from operational_payment_prospective_capture_source import acquire_claimed_capture
        from operational_payment_prospective_capture_writer import _commit_acquired_capture
        original, args, item, row, now = await seed(db)
        enable(monkeypatch, args)
        native(monkeypatch, row)
        proof = await acquire_claimed_capture(db, item, cutoff=args["cutoff"], clock=lambda: now)
        await db.salla_integrations.update_one({"_id": "binding"}, {"$set": change})
        with pytest.raises(InitialCaptureHold):
            await _commit_acquired_capture(db, item, proof, clock=lambda: now)
        assert await read(db, "merchant1") == original
        assert await db[COLLECTION].count_documents({}) == 0
        assert MARKER not in await db[INBOX].find_one({"_id": item["_id"]})
    run(scenario)
