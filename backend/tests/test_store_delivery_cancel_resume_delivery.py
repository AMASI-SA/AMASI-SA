"""Existing installed-client command resumes an unapproved cancellation request."""
from base64 import b64decode
from copy import deepcopy
from unittest.mock import AsyncMock
from datetime import datetime, timezone

import pytest

import accounting_shipping_native_observer as observer
import store_delivery_driver_app_routes as delivery
import store_delivery_cancel_approval as cancellation
from .test_store_delivery_cancel_withdrawal import case, OWNER, DRIVER, AT, AID, DID, NUMBER, SID

PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf5kAAAAASUVORK5CYII=")
URL = "/api/store-delivery/app/deliveries/status"


async def installed_payload(case, monkeypatch, method="cash"):
    db, client, actor, _ = case
    actor["user"] = deepcopy(DRIVER)
    async def upload(kind, key):
        result = await client.post("/api/store-delivery/evidence/" + kind, data={"assignment_id": AID},
            files={"file": (kind + ".png", PNG, "image/png")})
        assert result.status_code == 200, result.text
        return result.json()[key]
    if method is None:
        await db.unified_orders.update_one({}, {"$set": {"remaining_amount": 0, "paid_amount": 150,
            "payment_method": "credit_card", "payment_status": "paid"}})
    if method == "bank_transfer":
        await db.mz2_financial_accounts.insert_one({"user_id": "merchant", "id": "bank", "account_type": "bank",
            "name": "Synthetic bank", "currency": "SAR", "status": "active"})
    provider = AsyncMock(return_value={"slug": "delivered"})
    monkeypatch.setattr(delivery, "_push_salla_delivery_status", provider)
    monkeypatch.setattr(observer, "observe_driver_delivery", AsyncMock(return_value={"state": "pending"}))
    body = {"barcode": NUMBER, "target_status": "delivered", "payment_method": method,
        "delivery_proof_reference": await upload("delivery-proof", "proof_reference"),
        "receipt_reference": await upload("receipt", "receipt_reference") if method in {"bank_transfer", "card_terminal"} else None,
        "bank_account_id": "bank" if method == "bank_transfer" else None,
        "physical_cash_amount": "150.00" if method == "cash" else None,
        "physical_cash_confirmed": method == "cash"}
    return body, provider


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["cash", "bank_transfer", "card_terminal", None])
async def test_existing_confirm_delivered_withdraws_own_pending_request_and_captures_once(case, monkeypatch, method):
    db, client, actor, calls = case
    body, provider = await installed_payload(case, monkeypatch, method)
    response = await client.post(URL, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "delivered"
    row = await db.store_delivery_assignments.find_one({"id": AID})
    assert row["driver_id"] == DID and row["delivery_fee_snapshot"] == 20
    assert "delivery_exception_code" not in row
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_requested_cancel"}) == 1
    audit = await db.store_delivery_events.find_one({"event_type": "store_delivery_customer_cancellation_withdrawn"})
    assert audit["actor_kind"] == "driver" and audit["actor_account_user_id"] == DRIVER["id"]
    assert audit["request_at"] == AT and audit["confirmation_source"] == "driver_delivery_confirmation"
    assert audit["delivery_proof_reference"] == body["delivery_proof_reference"]
    assert audit["original_request"]["delivery_exception_note"] == "طلب العميل الإلغاء"
    assert (await client.post(URL, json=body)).status_code == 200
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 1
    assert await db.store_delivery_driver_earnings.count_documents({}) == 1
    assert (await db.store_delivery_driver_earnings.find_one({}))["amount"] == 20
    assert await db.store_delivery_collections.count_documents({}) == 1
    collection = await db.store_delivery_collections.find_one({})
    assert collection["cod_custody_amount"] == (150 if method == "cash" else 0)
    assert await db.store_delivery_payment_reviews.count_documents({}) == (1 if method in {"bank_transfer", "card_terminal"} else 0)
    assert await db.general_ledger.count_documents({}) == 0
    assert await db.operational_balance_states_v1.count_documents({}) == 0
    provider.assert_awaited_once()
    assert calls and all(method == "GET" for method, _ in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("damage,status", [("missing_proof",409), ("foreign_proof",422), ("old_proof",422),
    ("cash_unconfirmed",422), ("receipt_missing",422), ("bank_invalid",422), ("reserved",409),
    ("completed",409), ("unknown_approval",409), ("inactive_actor",403), ("prior_attempt",409)])
async def test_invalid_or_started_commands_keep_pending_cancellation_and_post_nothing(case, monkeypatch, damage, status):
    db, client, _, _ = case
    body, provider = await installed_payload(case, monkeypatch,
        "bank_transfer" if damage in {"receipt_missing", "bank_invalid"} else "cash")
    if damage == "missing_proof": body["delivery_proof_reference"] = None
    if damage == "foreign_proof":
        await db.store_delivery_delivery_proofs.update_one({}, {"$set": {"driver_id": "someone-else"}})
    if damage == "old_proof":
        await db.store_delivery_delivery_proofs.update_one({}, {"$set": {"created_at": "2026-12-01T09:59:00+00:00"}})
    if damage == "cash_unconfirmed": body["physical_cash_confirmed"] = False
    if damage == "receipt_missing": body["receipt_reference"] = None
    if damage == "bank_invalid": body["bank_account_id"] = "unavailable"
    if damage in {"reserved", "completed", "unknown_approval"}:
        await db.store_delivery_assignments.update_one({}, {"$set": {"cancel_approval_state": damage}})
    if damage == "inactive_actor": await db.users.update_one({"id": DRIVER["id"]}, {"$set": {"disabled": True}})
    if damage == "prior_attempt": await db.store_delivery_assignments.update_one({}, {"$set": {"noncash_delivery_attempt": {"state": "uncertain"}}})
    result = await client.post(URL, json=body)
    assert result.status_code == status, result.text
    assert (await db.store_delivery_assignments.find_one({"id": AID}))["delivery_exception_code"] == "customer_requested_cancel"
    for name in ("store_delivery_driver_earnings", "store_delivery_collections", "store_delivery_payment_reviews"):
        assert await db[name].count_documents({}) == 0
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 0
    provider.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["cash", "bank_transfer", None])
@pytest.mark.parametrize("race", ["staff_reservation", "new_request"])
async def test_late_request_or_staff_decision_cannot_be_erased_by_delivery_capture(case, monkeypatch, method, race):
    db, client, _, _ = case
    body, provider = await installed_payload(case, monkeypatch, method)
    async def change_during_provider(*args, **kwargs):
        change = ({"cancel_approval_state": "reserved"} if race == "staff_reservation" else
            {"delivery_exception_code": "customer_requested_cancel", "delivery_exception_at": datetime.now(timezone.utc).isoformat()})
        await db.store_delivery_assignments.update_one({"id": AID}, {"$set": change})
        return {"slug": "delivered"}
    provider.side_effect = change_during_provider
    result = await client.post(URL, json=body)
    assert result.status_code == 409, result.text
    row = await db.store_delivery_assignments.find_one({"id": AID})
    assert row["status"] == "out_for_delivery" and row["active"] is True
    if race == "staff_reservation":
        assert row["cancel_approval_state"] == "reserved"
    else:
        assert row["delivery_exception_code"] == "customer_requested_cancel"
    assert await db.store_delivery_collections.count_documents({}) == 0
    assert await db.store_delivery_driver_earnings.count_documents({}) == 0


@pytest.mark.asyncio
async def test_unknown_noncash_retry_recovers_original_capture_without_another_withdrawal(case, monkeypatch):
    from fastapi import HTTPException
    db, client, _, _ = case
    body, provider = await installed_payload(case, monkeypatch, "bank_transfer")
    provider.side_effect = HTTPException(503, detail={"code": "synthetic_provider_unknown"})
    first = await client.post(URL, json=body)
    assert first.status_code == 503, first.text
    assert await db.store_delivery_collections.count_documents({}) == 0
    attempt = (await db.store_delivery_assignments.find_one({"id": AID}))["noncash_delivery_attempt"]
    assert attempt["collection"]["amount"] == 150
    # Provider webhook changes the order's outstanding amount after dispatch.
    await db.unified_orders.update_one({}, {"$set": {"remaining_amount": 0, "paid_amount": 150, "payment_status": "paid"}})
    monkeypatch.setattr(delivery, "_call_salla", AsyncMock(return_value={"data": {
        "id": SID, "reference_id": NUMBER, "status": {"slug": "delivered"}}}))
    retry = await client.post(URL, json=body)
    assert retry.status_code == 200, retry.text
    assert (await db.store_delivery_collections.find_one({}))["amount"] == 150
    assert await db.store_delivery_driver_earnings.count_documents({}) == 1
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 1
    provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_final_cancellation_keeps_driver_attribution_and_leaves_active_lists(case, monkeypatch):
    db, client, actor, _ = case
    monkeypatch.setenv("AMASI_COURIER_CANCELLATION_APPROVAL_ENABLED", "1")
    async def salla(_db, owner, method, path, **kwargs):
        return {"data": {"id": SID, "reference_id": NUMBER, "status": {"slug": "canceled"}}}
    monkeypatch.setattr(cancellation, "_call_salla", salla)
    # The original conversation reference is a historical note, not cash proof.
    approved = await client.post(f"/api/store-delivery/assignments/{AID}/approve-cancellation",
        json={"expected_driver_id": DID, "request_id": "approve-cancel-test-001"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "completed"
    row = await db.store_delivery_assignments.find_one({"id": AID})
    assert row["driver_id"] == DID and row["status"] == "canceled" and row["active"] is False
    assert row["delivery_exception_at"] == AT and row["canceled_at"]
    assert row["physical_return_pending"] is True
    assert row["courier_fee_due"] == row["courier_cod_due"] == 0
    actor["user"] = deepcopy(DRIVER)
    assert (await client.get("/api/store-delivery/app/deliveries")).json()["items"] == []
    assert (await client.get("/api/store-delivery/app/deliveries/home")).json()["items"] == []
    assert (await client.post(URL, json={"barcode": NUMBER, "target_status": "delivered"})).status_code == 404
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_requested_cancel"}) == 1
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_approved", "driver_id": DID}) == 1


@pytest.mark.asyncio
async def test_old_delivery_retry_cannot_withdraw_a_newer_cancellation_with_old_proof(case, monkeypatch):
    from fastapi import HTTPException
    db, client, _, _ = case
    body, provider = await installed_payload(case, monkeypatch)
    provider.side_effect = HTTPException(503, detail={"code": "synthetic_failure_before_cash_capture"})
    assert (await client.post(URL, json=body)).status_code == 503
    new_request = await client.post("/api/store-delivery/app/deliveries/exception", json={
        "barcode": NUMBER, "exception_code": "customer_requested_cancel", "note": "طلب العميل الإلغاء مجددًا"})
    assert new_request.status_code == 200, new_request.text
    current = await db.store_delivery_assignments.find_one({"id": AID})
    new_at = current["delivery_exception_at"]
    stale = await client.post(URL, json=body)
    assert stale.status_code == 422, stale.text
    assert stale.json()["detail"]["code"] == "cancel_delivery_proof_before_request"
    assert (await db.store_delivery_assignments.find_one({"id": AID}))["delivery_exception_at"] == new_at
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 1
    assert await db.store_delivery_collections.count_documents({}) == 0
    upload = await client.post("/api/store-delivery/evidence/delivery-proof", data={"assignment_id": AID},
        files={"file": ("new-proof.png", PNG, "image/png")})
    body["delivery_proof_reference"] = upload.json()["proof_reference"]
    provider.side_effect = None
    final = await client.post(URL, json=body)
    assert final.status_code == 200, final.text
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_requested_cancel"}) == 2
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 2
    assert await db.store_delivery_driver_earnings.count_documents({}) == 1


@pytest.mark.asyncio
async def test_new_cancellation_during_assigned_cash_pickup_is_not_cleared(case, monkeypatch):
    db, client, _, _ = case
    body, provider = await installed_payload(case, monkeypatch)
    await db.store_delivery_assignments.update_one({}, {"$set": {"status": "assigned"}})
    await db.unified_orders.update_one({}, {"$set": {"store_delivery_status": "assigned"}})
    await db.order_review_workflows.update_one({}, {"$set": {"stage": "store_courier", "store_courier_assignment_state": "assigned"}})
    async def late_request(*args, **kwargs):
        assert kwargs["slug"] == "delivering"
        await db.store_delivery_assignments.update_one({}, {"$set": {
            "delivery_exception_code": "customer_requested_cancel", "delivery_exception_at": datetime.now(timezone.utc).isoformat()}})
        return {"slug": "delivering"}
    provider.side_effect = late_request
    result = await client.post(URL, json=body)
    assert result.status_code == 409, result.text
    row = await db.store_delivery_assignments.find_one({})
    assert row["delivery_exception_code"] == "customer_requested_cancel" and row["status"] == "assigned"
    assert await db.store_delivery_driver_earnings.count_documents({}) == 0


@pytest.mark.asyncio
async def test_stale_exception_command_cannot_overwrite_a_new_delivery_journal(case, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    db, client, actor, _ = case
    actor["user"] = deepcopy(DRIVER)
    original = AsyncIOMotorCollection.find_one_and_update
    async def journal_before_write(collection, selector, update, *args, **kwargs):
        if collection.name == "store_delivery_assignments" and "delivery_exception_code" in update.get("$set", {}):
            await db.store_delivery_assignments.update_one({"id": AID}, {"$set": {
                "noncash_delivery_attempt": {"state": "dispatching", "token": "synthetic-in-flight"}}})
        return await original(collection, selector, update, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one_and_update", journal_before_write)
    response = await client.post("/api/store-delivery/app/deliveries/exception", json={
        "barcode": NUMBER, "exception_code": "customer_requested_cancel", "note": "طلب إلغاء أحدث"})
    assert response.status_code == 409, response.text
    row = await db.store_delivery_assignments.find_one({"id": AID})
    assert row["delivery_exception_at"] == AT
    assert row["noncash_delivery_attempt"]["token"] == "synthetic-in-flight"


@pytest.mark.asyncio
async def test_late_cancellation_after_pickup_cas_preserves_every_projection(case, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    db, client, _, _ = case
    body, provider = await installed_payload(case, monkeypatch)
    await db.store_delivery_assignments.update_one({}, {"$set": {"status": "assigned"}})
    await db.unified_orders.update_one({}, {"$set": {"store_delivery_status": "assigned"}})
    await db.order_review_workflows.update_one({}, {"$set": {"stage": "store_courier"}})
    original = AsyncIOMotorCollection.find_one_and_update
    async def request_after_pickup(collection, selector, update, *args, **kwargs):
        row = await original(collection, selector, update, *args, **kwargs)
        if row and collection.name == "store_delivery_assignments" and update.get("$set", {}).get("status") == "out_for_delivery":
            at = datetime.now(timezone.utc).isoformat()
            for name, prefix, driver_field in [("store_delivery_assignments", "delivery_exception_", "by_driver_id"),
                    ("unified_orders", "store_delivery_exception_", "driver_id"), ("order_review_workflows", "store_courier_exception_", "driver_id")]:
                await db[name].update_one({"order_number": NUMBER}, {"$set": {
                    prefix+"code": "customer_requested_cancel", prefix+"at": at, prefix+driver_field: DID}})
        return row
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one_and_update", request_after_pickup)
    response = await client.post(URL, json=body)
    assert response.status_code == 409, response.text
    for name, field in [("store_delivery_assignments", "delivery_exception_code"),
            ("unified_orders", "store_delivery_exception_code"), ("order_review_workflows", "store_courier_exception_code")]:
        assert (await db[name].find_one({"order_number": NUMBER}))[field] == "customer_requested_cancel"
    assert provider.await_count == 1  # pickup only; never a delivered POST
    assert await db.store_delivery_collections.count_documents({}) == 0
