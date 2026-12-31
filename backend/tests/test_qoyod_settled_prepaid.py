"""Real settlement/accounting validators and Mongo CAS; provider I/O is synthetic.

These orchestration tests do not assert a real provider receipt or distributed
lease. The original sender and runner-lease suites cover those boundaries.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from mongomock_motor import AsyncMongoMockClient

from integrations.qoyod_manual import auto_send, diagnose, payment_recheck, runner_lease, send
from integrations.qoyod_manual import prepaid_send as prepaid, send_jobs as jobs
from integrations.qoyod_manual.send import ManualSendRefused

OWNER = {"id": "owner", "role": "owner"}


def preview_app(db, user=OWNER):
    from fastapi import FastAPI
    from integrations.qoyod_manual.routes import make_qoyod_manual_router
    async def current_user():
        return user
    app = FastAPI()
    app.include_router(make_qoyod_manual_router(db, current_user), prefix="/api")
    return app


@pytest_asyncio.fixture
async def case(monkeypatch):
    db = AsyncMongoMockClient().db
    await db.users.insert_one(OWNER)
    await db.qoyod_settings.insert_one({"user_id": "main", "security_owner_id": "owner"})
    payment = dict(ok=True, read_only=True, order_number="123", outcome="ready",
                   total_amount="100.00", paid_amount="100.00", remaining_amount="0",
                   currency="SAR", payment_method="mada", is_pending_payment=False)
    canon = dict(items=[dict(sku="synthetic", quantity=1, unit_price=100)],
                 total_amount="100.00", currency="SAR", payment_method="mada",
                 metadata=dict(received_at="volatile", salla_id=321))
    read = AsyncMock(side_effect=lambda *a, **kw: deepcopy(payment))
    snapshot_read = AsyncMock(side_effect=lambda *a, **kw: deepcopy(canon))
    refresh = AsyncMock(return_value=(True, {"after": {"user_id": "owner", "order_number": "123"}}))
    preview = dict(ok=True, diagnosis_status="pass", order_number="123", salla_total="100.00")
    diagnostic = AsyncMock(side_effect=lambda *a, **kw: deepcopy(preview))

    async def provider_boundary(db, **kw):
        # Save the exact actor-bound lock the real sender must save.
        await db.qoyod_manual_send_locks.insert_one(dict(user_id="main", order_number="123",
            actor=kw["actor"], status="succeeded", manual_qoyod_invoice_id=101,
            manual_qoyod_payment_id=201))
        return dict(ok=True, order_number="123", invoice_id=101, payment_id=201)

    sender = AsyncMock(side_effect=provider_boundary)
    monkeypatch.setattr(payment_recheck, "recheck_payment_read_only", read)
    monkeypatch.setattr(send, "_find_unified_salla_accounting_canon", snapshot_read)
    monkeypatch.setattr(auto_send, "_refresh_and_verify_salla_status", refresh)
    monkeypatch.setattr(diagnose, "diagnose_totals", diagnostic)
    monkeypatch.setattr(auto_send, "manual_send_one", sender)
    for method in ("claim", "renew", "is_current"):
        monkeypatch.setattr(runner_lease, method, AsyncMock(return_value=True))
    monkeypatch.setattr(runner_lease, "release", AsyncMock())
    return SimpleNamespace(db=db, payment=payment, canon=canon, read=read,
        snapshot_read=snapshot_read, refresh=refresh, preview=preview,
        diagnostic=diagnostic, sender=sender, row=dict(order_number="123", orders_user_id="owner"))


async def execute(case):
    return await prepaid.send_settled_prepaid(case.db, case.row, "synthetic-actor",
                                            prewrite_codes=jobs.PRE_WRITE_REFUSALS)


async def hold(case, **changes):
    saved = dict(_id="main:123", user_id="main", order_number="123", status="open",
                 code="qoyod_preflight_total_mismatch", run_id="synthetic-run", attempt_count=1,
                 detail={"difference": "0.01"})
    saved.update(changes)
    await case.db.qoyod_manual_auto_quarantines.insert_one(saved)
    return saved


@pytest.mark.asyncio
async def test_settled_snapshot_and_sar_are_bound_to_original_sender(case):
    await hold(case)
    assert (await execute(case))["payment_id"] == 201
    args = case.sender.await_args.kwargs
    assert args["prepaid_only"] is True
    assert args["recovery_expected_total"] == "100.00"
    assert args["orders_user_id"] == "owner"
    assert args["reviewed_salla_snapshot"] == {**case.canon, "metadata": {"salla_id": 321}}
    assert case.read.await_count == 2
    assert all(c.kwargs == dict(orders_user_id="owner", order_number="123") for c in case.read.await_args_list)
    saved = await case.db.qoyod_manual_auto_quarantines.find_one({"_id": "main:123"})
    assert saved["status"] == "resolved"
    assert (saved["resolved_invoice_id"], saved["resolved_payment_id"]) == (101, 201)
    assert saved["detail"] == {"difference": "0.01"}


async def initial_refresh_hold(case):
    now = datetime.now(timezone.utc)
    saved = await hold(case, code="salla_status_refresh_failed",
        run_id="qoyod-auto-synthetic-initial", last_seen_at=now - timedelta(minutes=3),
        first_seen_at=now - timedelta(minutes=3),
        detail={"order_number": "123", "stage": "fetch_order_details",
                "error": "synthetic_unavailable", "needs_reauth": False})
    await case.db.qoyod_manual_auto_runs.insert_one({
        "run_id": saved["run_id"], "actor": "auto-plan-b", "status": "succeeded",
        "candidate_snapshot": {"orders_user_id": "owner"},
        "order_numbers": ["123"], "active_order_number": None,
        "started_at": now - timedelta(minutes=4), "finished_at": now - timedelta(minutes=2),
        "results": [{"order_number": "123", "outcome": "retry_later",
                     "code": "salla_status_refresh_failed", "detail": deepcopy(saved["detail"])}],
    })
    return saved


@pytest.mark.asyncio
async def test_proven_initial_salla_failure_requires_a_new_lock_and_resolves_only_after_receipt(case):
    original = await initial_refresh_hold(case)
    assert (await execute(case))["payment_id"] == 201
    assert case.sender.await_args.kwargs["require_new_lock"] is True
    assert case.sender.await_args.kwargs["prepaid_only"] is True
    saved = await case.db.qoyod_manual_auto_quarantines.find_one({"_id": original["_id"]})
    assert saved["status"] == "resolved"
    assert saved["resolution"] == "verified_prepaid_initial_refresh_retry"
    assert saved["detail"] == original["detail"]
    assert (saved["resolved_invoice_id"], saved["resolved_payment_id"]) == (101, 201)


@pytest.mark.asyncio
async def test_initial_refresh_recovery_uses_the_durable_prepaid_job_and_never_replays_success(case):
    await initial_refresh_hold(case)
    ack = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="one")
    assert ack["job"]["status"] == "queued"
    assert await jobs.run_once(case.db) is True
    result = (await jobs.read_job(case.db, user=OWNER, job_id=ack["job"]["id"]))["job"]
    assert result["status"] == "succeeded"
    assert (result["result"]["invoice_id"], result["result"]["payment_id"]) == (101, 201)
    assert case.sender.await_args.kwargs["require_new_lock"] is True
    assert (await jobs.enqueue(case.db, user=OWNER, order_number="123",
                               operation="send_prepaid", request_id="two"))["job"]["status"] == "succeeded"
    assert await jobs.run_once(case.db) is False
    case.sender.assert_awaited_once()


@pytest.mark.asyncio
async def test_initial_refresh_preview_is_owner_scoped_read_only_and_does_not_queue(case):
    from httpx import ASGITransport, AsyncClient

    await initial_refresh_hold(case)
    original = await case.db.qoyod_manual_auto_quarantines.find_one({})
    audit_before = await case.db.qoyod_manual_auto_runs.find_one({})
    async with AsyncClient(transport=ASGITransport(app=preview_app(case.db)), base_url="http://test") as client:
        for _ in range(2):
            response = await client.get("/api/integrations/qoyod/manual/prepaid-initial-refresh/123")
            assert response.status_code == 200
            assert response.json() == {"ok": True, "read_only": True, "order_number": "123",
                                       "eligible": True, "code": "initial_refresh_retry_proven"}
    assert await case.db.qoyod_manual_auto_quarantines.find_one({}) == original
    assert await case.db.qoyod_manual_auto_runs.find_one({}) == audit_before
    assert await case.db.qoyod_manual_send_jobs.count_documents({}) == 0
    assert await case.db.qoyod_manual_send_locks.count_documents({}) == 0
    case.read.assert_not_awaited()
    case.refresh.assert_not_awaited()
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
async def test_initial_refresh_preview_preserves_unknowns_and_denies_another_user(case):
    from httpx import ASGITransport, AsyncClient

    await initial_refresh_hold(case)
    original = await case.db.qoyod_manual_auto_quarantines.find_one({})
    await case.db.users.insert_one({"id": "other", "role": "owner"})
    async with AsyncClient(transport=ASGITransport(app=preview_app(case.db, {"id": "other", "role": "owner"})), base_url="http://test") as client:
        assert (await client.get("/api/integrations/qoyod/manual/prepaid-initial-refresh/123")).status_code == 403
    unknown = {"_id": "old-job", "user_id": "main", "order_number": "123",
               "orders_user_id": "owner", "status": "needs_review", "operation": "send"}
    await case.db.qoyod_manual_send_jobs.insert_one(deepcopy(unknown))
    async with AsyncClient(transport=ASGITransport(app=preview_app(case.db)), base_url="http://test") as client:
        response = await client.get("/api/integrations/qoyod/manual/prepaid-initial-refresh/123")
        assert response.status_code == 200
        assert response.json()["eligible"] is False
        assert response.json()["read_only"] is True
    assert await case.db.qoyod_manual_auto_quarantines.find_one({}) == original
    assert await case.db.qoyod_manual_send_jobs.find_one({}) == unknown
    assert await case.db.qoyod_manual_send_locks.count_documents({}) == 0
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", [
    "audit_missing", "owner", "running", "active_order", "missing_result", "duplicate_result",
    "outcome", "code", "invoice", "unrelated_order", "time", "hold_time", "future_finish",
    "lock_failed", "lock_running", "lock_succeeded", "unknown_job", "hold_written",
    "manual_retry", "unpaid", "cod", "multiple_attempts", "first_seen", "stage", "detail",
    "competing_running", "competing_queued", "competing_reference_queued",
])
async def test_unproven_initial_refresh_recovery_never_reaches_sender(case, defect):
    original = await initial_refresh_hold(case)
    audits = case.db.qoyod_manual_auto_runs
    if defect == "audit_missing":
        await audits.delete_many({})
    elif defect in {"owner", "running", "active_order", "unrelated_order", "time", "future_finish"}:
        patch = {
            "owner": {"candidate_snapshot.orders_user_id": "other"},
            "running": {"status": "in_progress"},
            "active_order": {"active_order_number": "123"},
            "unrelated_order": {"order_numbers": ["124"]},
            "time": {"finished_at": original["last_seen_at"] - timedelta(seconds=1)},
            "future_finish": {"finished_at": datetime.now(timezone.utc) + timedelta(minutes=5)},
        }[defect]
        await audits.update_one({}, {"$set": patch})
    elif defect == "hold_time":
        await case.db.qoyod_manual_auto_quarantines.update_one({}, {"$set": {"last_seen_at": None}})
    elif defect in {"missing_result", "duplicate_result", "outcome", "code", "invoice", "detail"}:
        result = {"order_number": "123", "outcome": "retry_later", "code": "salla_status_refresh_failed",
                  "detail": deepcopy(original["detail"])}
        if defect == "outcome": result["outcome"] = "manual_review"
        if defect == "code": result["code"] = "qoyod_http_error"
        if defect == "invoice": result["invoice_id"] = 101
        if defect == "detail": result["detail"]["stage"] = "after_provider_write"
        rows = [] if defect == "missing_result" else [result, result] if defect == "duplicate_result" else [result]
        await audits.update_one({}, {"$set": {"results": rows}})
    elif defect.startswith("lock_"):
        await case.db.qoyod_manual_send_locks.insert_one({"user_id": "main", "order_number": "123",
            "status": defect.removeprefix("lock_")})
    elif defect == "unknown_job" or defect.startswith("competing_"):
        await case.db.qoyod_manual_send_jobs.insert_one({"user_id": "main", "order_number": "123",
            "status": "needs_review" if defect == "unknown_job" else defect.removeprefix("competing_"),
            "operation": "send", "orders_user_id": "owner"})
    elif defect in {"hold_written", "manual_retry", "multiple_attempts", "first_seen", "stage"}:
        patch = {
            "hold_written": {"payment_id": 201}, "manual_retry": {"manual_retry_attempt_count": 1},
            "multiple_attempts": {"attempt_count": 2}, "first_seen": {"first_seen_at": None},
            "stage": {"detail.stage": "after_provider_write"},
        }[defect]
        await case.db.qoyod_manual_auto_quarantines.update_one({}, {"$set": patch})
    elif defect == "unpaid":
        case.payment.update(paid_amount="40", remaining_amount="60")
    elif defect == "cod":
        case.payment["payment_method"] = "cod"
    before = await case.db.qoyod_manual_auto_quarantines.find_one({})
    with pytest.raises(ManualSendRefused):
        await execute(case)
    assert await case.db.qoyod_manual_auto_quarantines.find_one({}) == before
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
async def test_initial_refresh_new_lock_gate_refuses_a_concurrent_lock_without_overwriting_it(case):
    await initial_refresh_hold(case)
    async def raced(db, **kwargs):
        await db.qoyod_manual_send_locks.insert_one({"user_id": "main", "order_number": "123",
            "status": "in_progress", "lock_id": "other-lock", "actor": "other"})
        return await send._acquire_lock(db, user_id="main", order_number="123", actor=kwargs["actor"],
                                       require_new_lock=kwargs.get("require_new_lock", False))
    case.sender.side_effect = raced
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    # An exception after entering the sender cannot certify an unwritten
    # outcome. The durable worker must hold it rather than rearm it.
    assert exc.value.code == "prepaid_outcome_unconfirmed"
    assert (await case.db.qoyod_manual_send_locks.find_one({}))["lock_id"] == "other-lock"
    assert (await case.db.qoyod_manual_auto_quarantines.find_one({}))["status"] == "open"


@pytest.mark.asyncio
async def test_native_currency_settlement_is_separate_from_sar_invoice_target(case):
    case.payment["currency"] = case.canon["currency"] = "USD"
    case.preview["salla_total"] = "375.00"
    await execute(case)
    assert case.sender.await_args.kwargs["recovery_expected_total"] == "375.00"
    assert case.sender.await_args.kwargs["reviewed_salla_snapshot"]["total_amount"] == "100.00"


@pytest.mark.asyncio
@pytest.mark.parametrize("changed,code", [
    ({"paid_amount": "40", "remaining_amount": "60"}, "authoritative_payment_not_eligible"),
    ({"paid_amount": "101"}, "authoritative_payment_not_eligible"),
    ({"paid_amount": "NaN"}, "authoritative_payment_not_eligible"),
    ({"remaining_amount": "1"}, "authoritative_payment_not_eligible"),
    ({"currency": None}, "authoritative_payment_not_eligible"),
    ({"is_pending_payment": True}, "authoritative_payment_not_eligible"),
    ({"order_number": "124"}, "authoritative_payment_not_eligible"),
    ({"read_only": False}, "authoritative_payment_not_eligible"),
    ({"payment_method": "cod"}, "prepaid_scope_changed"),
    ({"payment_method": "unknown"}, "prepaid_scope_changed"),
])
async def test_unsettled_or_unknown_facts_never_reach_status_refresh_or_sender(case, changed, code):
    case.payment.update(changed)
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == code
    case.refresh.assert_not_awaited()
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    {"currency": "USD"}, {"payment_method": "credit_card"},
    {"total_amount": "101", "paid_amount": "101"},
])
async def test_changed_payment_between_reads_never_reaches_sender(case, changed):
    case.read.side_effect = [deepcopy(case.payment), {**case.payment, **changed}]
    with pytest.raises(ManualSendRefused, match="تغيرت"):
        await execute(case)
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    {"items": []}, {"total_amount": "99"}, {"currency": "USD"}, {"payment_method": "cod"},
])
async def test_accounting_validator_is_not_bypassed(case, changed):
    case.canon.update(changed)
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == "prepaid_preflight_unconfirmed"
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    {"ok": False}, {"diagnosis_status": "blocked"}, {"order_number": "124"},
    {"salla_total": "99.99"}, {"salla_total": "NaN"}, {"salla_total": "Infinity"},
])
async def test_unconfirmed_diagnostic_or_sar_target_blocks_sender(case, changed):
    case.preview.update(changed)
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == "prepaid_preflight_unconfirmed"
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("eligible,after", [
    (False, {"user_id": "owner", "order_number": "123"}),
    (True, {"user_id": "other", "order_number": "123"}),
    (True, {"user_id": "owner", "order_number": "124"}),
])
async def test_status_refresh_is_exact_owner_and_order_bound(case, eligible, after):
    case.refresh.return_value = (eligible, {"after": after})
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == "not_qoyod_eligible_status"
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    {"code": "manual_job_outcome_unknown"}, {"code": "qoyod_http_error"},
    {"manual_qoyod_invoice_id": 101}, {"payment_id": 201}, {"resolved_at": "present"},
    {"manual_retry_attempt_count": 1}, {"last_manual_retry_at": "present"},
    {"last_manual_retry_error": {"code": "qoyod_http_error", "detail": {"endpoint": "POST /invoices"}}},
])
async def test_unknown_or_written_hold_is_preserved_without_provider_calls(case, changed):
    original = await hold(case, **changed)
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == "prepaid_existing_hold_blocked"
    assert await case.db.qoyod_manual_auto_quarantines.find_one({}) == original
    case.read.assert_not_awaited()
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_new_or_changed_hold_during_reads_blocks_sender(case, existing):
    if existing:
        await hold(case)
    async def changed(*args, **kwargs):
        await case.db.qoyod_manual_auto_quarantines.update_one({"_id": "main:123"},
            {"$set": dict(user_id="main", order_number="123", status="open",
                          code="manual_job_outcome_unknown")}, upsert=True)
        return deepcopy(case.payment)
    case.read.side_effect = changed
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == "recovery_live_facts_changed"
    case.sender.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_changed_hold_is_not_resolved_after_confirmed_receipt(case):
    await hold(case)
    original_sender = case.sender.side_effect
    async def concurrent(db, **kwargs):
        await db.qoyod_manual_auto_quarantines.update_one({"_id": "main:123"},
            {"$set": {"code": "concurrent-review", "detail": {"new": "evidence"}}})
        return await original_sender(db, **kwargs)
    case.sender.side_effect = concurrent
    assert (await execute(case))["payment_id"] == 201
    saved = await case.db.qoyod_manual_auto_quarantines.find_one({})
    assert saved["status"] == "open" and saved["code"] == "concurrent-review"
    assert saved["detail"] == {"new": "evidence"}
    assert "resolved_at" not in saved


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["payment", "invoice_only", "actor", "lock_payment", "already_sent"])
async def test_incomplete_receipt_is_held_and_never_rearmed(case, defect):
    async def broken(db, **kwargs):
        if defect == "already_sent":
            raise ManualSendRefused("already_sent", "existing invoice")
        await db.qoyod_manual_send_locks.insert_one(dict(user_id="main", order_number="123",
            actor="other" if defect == "actor" else kwargs["actor"], status="succeeded",
            manual_qoyod_invoice_id=101, manual_qoyod_payment_id=999 if defect == "lock_payment" else 201))
        return dict(ok=True, order_number="123", invoice_id=101,
                    payment_id=None if defect == "payment" else 201, invoice_only=defect == "invoice_only")
    case.sender.side_effect = broken
    queued = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="one")
    await jobs.run_once(case.db)
    saved = (await jobs.read_job(case.db, user=OWNER, job_id=queued["job"]["id"]))["job"]
    assert saved["status"] == "needs_review"
    assert saved["error"]["code"] == "prepaid_receipt_unconfirmed"
    again = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="two")
    assert again["job"]["status"] == "needs_review"
    assert await jobs.run_once(case.db) is False
    case.sender.assert_awaited_once()


@pytest.mark.asyncio
async def test_explicit_retry_rearms_only_refusal_and_double_click_never_resends(case):
    case.payment.update(paid_amount="40", remaining_amount="60")
    await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="one")
    await jobs.run_once(case.db)
    case.payment.update(paid_amount="100.00", remaining_amount="0")
    again = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="two")
    assert again["job"]["status"] == "queued"
    duplicate = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="three")
    assert duplicate["job"]["id"] == again["job"]["id"]
    await jobs.run_once(case.db)
    assert (await jobs.read_job(case.db, user=OWNER, job_id=again["job"]["id"]))["job"]["status"] == "succeeded"
    assert (await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="four"))["job"]["status"] == "succeeded"
    assert await jobs.run_once(case.db) is False
    case.sender.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,expected", [
    ("write_possible", "needs_review"), ("lookup", "refused"), (None, "needs_review"),
])
async def test_business_code_alone_cannot_rearm_after_provider_write_phase(case, stage, expected):
    async def final_preflight_failure(db, **kwargs):
        if stage:
            now = datetime.now(timezone.utc)
            await db.qoyod_manual_send_locks.insert_one(dict(user_id="main", order_number="123",
                actor=kwargs["actor"], lock_id="current", status="failed",
                started_at=now, finished_at=now, last_error={"code": "qoyod_preflight_total_mismatch",
                    "message": "final payload mismatch", "detail": {}},
                reference_phase=dict(lock_id="current", stage=stage, at=now)))
        raise ManualSendRefused("qoyod_preflight_total_mismatch", "final payload mismatch")
    case.sender.side_effect = final_preflight_failure
    queued = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="one")
    await jobs.run_once(case.db)
    saved = (await jobs.read_job(case.db, user=OWNER, job_id=queued["job"]["id"]))["job"]
    assert saved["status"] == expected
    if expected == "needs_review":
        assert saved["error"]["code"] == "prepaid_outcome_unconfirmed"
        again = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="two")
        assert again["job"]["status"] == "needs_review"
        assert await jobs.run_once(case.db) is False
    case.sender.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("existing,after_first_post", [(False, False), (True, False), (True, True)])
async def test_hold_change_during_sender_lookup_or_between_posts_is_fenced(case, monkeypatch, existing, after_first_post):
    import httpx
    from integrations.qoyod_manual.client import ManualQoyodClient
    if existing:
        await hold(case)
    request = AsyncMock(return_value=httpx.Response(200, json={"id": 101}))
    monkeypatch.setattr(httpx.AsyncClient, "request", request)
    async def lookup_then_post(db, **kwargs):
        client = ManualQoyodClient(api_key="synthetic-key", base_url="https://qoyod.invalid/2.0")
        await client._request("GET", "/invoices")
        if after_first_post:
            await client._request("POST", "/customers", json_body={})
        await db.qoyod_manual_auto_quarantines.update_one({"_id": "main:123"},
            {"$set": dict(user_id="main", order_number="123", status="open",
                          code="concurrent-review")}, upsert=True)
        await client._request("POST", "/invoices", json_body={})
        raise AssertionError("changed hold must block next POST")
    case.sender.side_effect = lookup_then_post
    queued = await jobs.enqueue(case.db, user=OWNER, order_number="123", operation="send_prepaid", request_id="one")
    await jobs.run_once(case.db)
    posts = [call for call in request.await_args_list if call.args[0] == "POST"]
    assert len(posts) == (1 if after_first_post else 0)
    saved = (await jobs.read_job(case.db, user=OWNER, job_id=queued["job"]["id"]))["job"]
    assert saved["status"] == "needs_review"
    current_hold = await case.db.qoyod_manual_auto_quarantines.find_one({"_id": "main:123"})
    assert current_hold["code"] == "concurrent-review"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["payment", "refresh"])
async def test_read_failures_are_known_prewrite_refusals(case, boundary):
    if boundary == "payment":
        case.read.side_effect = TimeoutError("synthetic read timeout")
    else:
        case.refresh.side_effect = ManualSendRefused("salla_status_refresh_failed", "synthetic read failure")
    with pytest.raises(ManualSendRefused) as exc:
        await execute(case)
    assert exc.value.code == ("authoritative_payment_refresh_failed" if boundary == "payment" else "manual_prewrite_salla_refresh_failed")
    case.sender.assert_not_awaited()


@pytest.mark.parametrize("defect", ["missing_at", "early_at", "wrong_lock", "wrong_status", "wrong_error", "invoice_id"])
def test_incomplete_read_only_phase_is_not_prewrite_proof(defect):
    now = datetime.now(timezone.utc)
    error = ManualSendRefused("qoyod_preflight_total_mismatch", "synthetic", {"difference": 1})
    lock = dict(lock_id="current", status="failed", started_at=now, finished_at=now,
        last_error={"code": error.code, "message": error.message, "detail": error.extra},
        reference_phase=dict(lock_id="current", stage="lookup", at=now))
    assert prepaid._read_only_refusal(lock, error)
    if defect == "missing_at":
        lock["reference_phase"].pop("at")
    elif defect == "early_at":
        lock["reference_phase"]["at"] = now - timedelta(seconds=1)
    elif defect == "wrong_lock":
        lock["reference_phase"]["lock_id"] = "other"
    elif defect == "wrong_status":
        lock["status"] = "in_progress"
    elif defect == "wrong_error":
        lock["last_error"]["detail"] = {"different": "evidence"}
    else:
        lock["manual_qoyod_invoice_id"] = 101
    assert not prepaid._read_only_refusal(lock, error)
