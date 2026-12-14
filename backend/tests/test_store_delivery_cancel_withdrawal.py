"""A customer reverses cancellation; own courier or permitted staff resumes.

Real disposable Mongo transactions. No production data, provider status writes,
delivery completion, earning or cash mutation is allowed by withdrawal.
"""
import copy
import asyncio
import os
import uuid

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

import store_delivery_cancel_approval as cancellation
from store_delivery_driver_app_routes import MOBILE_APP_CLIENT, make_store_delivery_driver_app_router
from store_delivery_reassignment_routes import make_store_delivery_reassignment_router
from store_courier_domain import WORKFLOWS

OWNER = {"id": "merchant", "role": "owner"}
DRIVER = {"id": "courier-account", "created_by": "merchant", "role": "store_driver",
          "_session_client": MOBILE_APP_CLIENT}
AT = "2026-12-01T10:00:00+00:00"
AID = "assignment-cancel-test"
DID = "courier-test"
NUMBER = "900"
SID = "3155923424"


@pytest_asyncio.fixture
async def case(monkeypatch):
    uri = os.environ.get("MZ2_TEST_MONGO_URI", "")
    if not uri.startswith("mongodb://127.0.0.1:"):
        pytest.fail("This test requires the explicitly configured disposable loopback replica")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    db = mongo["cancel_withdrawal_test_" + uuid.uuid4().hex]
    assignment = {"user_id": "merchant", "id": AID, "driver_id": DID,
        "order_id": SID, "order_number": NUMBER, "status": "out_for_delivery", "active": True,
        "delivery_fee_snapshot": 20, "out_for_delivery_at": "2026-12-01T09:00:00+00:00",
        "delivery_exception_code": "customer_requested_cancel", "delivery_exception_at": AT,
        "delivery_exception_by_driver_id": DID, "delivery_exception_note": "طلب العميل الإلغاء",
        "delivery_exception_evidence_reference": "conversation-proof"}
    order = {"user_id": "merchant", "order_id": SID, "order_number": NUMBER,
        "order_status_slug": "delivering", "store_delivery_assignment_id": AID,
        "store_delivery_driver_id": DID, "store_delivery_status": "out_for_delivery",
        "store_delivery_exception_code": "customer_requested_cancel", "store_delivery_exception_at": AT,
        "store_delivery_exception_driver_id": DID, "store_delivery_exception_note": "طلب العميل الإلغاء",
        "store_delivery_customer_service_attention_required": True,
        "remaining_amount": 150, "total_amount": 150, "payment_method": "cod"}
    workflow = {"user_id": "merchant", "order_number": NUMBER, "stage": "delivering",
        "store_delivery_assignment_id": AID, "store_courier_driver_profile_id": DID,
        "store_courier_assignment_state": "delivering", "store_courier_exception_code": "customer_requested_cancel",
        "store_courier_exception_at": AT, "store_courier_exception_driver_id": DID,
        "customer_service_attention_required": True}
    await db.store_delivery_assignments.insert_one(copy.deepcopy(assignment))
    await db.unified_orders.insert_one(copy.deepcopy(order))
    await db[WORKFLOWS].insert_one(copy.deepcopy(workflow))
    await db.users.insert_many([copy.deepcopy(OWNER), copy.deepcopy(DRIVER)])
    await db.store_drivers.insert_one({"user_id": "merchant", "id": DID,
        "account_user_id": "courier-account", "status": "active", "name": "موصل تجريبي"})
    await db.store_delivery_events.insert_one({"user_id": "merchant", "id": "request-event",
        "assignment_id": AID, "driver_id": DID, "order_id": SID, "order_number": NUMBER,
        "event_type": "store_delivery_customer_requested_cancel", "occurred_at": AT,
        "exception_code": "customer_requested_cancel", "note": "طلب العميل الإلغاء"})
    actor = {"user": copy.deepcopy(OWNER)}
    async def current_user(): return actor["user"]
    app = FastAPI()
    app.include_router(make_store_delivery_reassignment_router(db, current_user), prefix="/api")
    app.include_router(make_store_delivery_driver_app_router(db, current_user), prefix="/api")
    from store_delivery_payment_evidence_routes import make_store_delivery_payment_evidence_router
    app.include_router(make_store_delivery_payment_evidence_router(db, current_user), prefix="/api")
    calls = []
    async def salla(_db, owner, method, path, **kwargs):
        calls.append((method, path))
        assert owner == "merchant" and method == "GET"
        return {"data": {"id": SID, "reference_id": NUMBER, "status": {"slug": "delivering"}}}
    monkeypatch.setattr(cancellation, "_call_salla", salla)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield db, client, actor, calls
    await mongo.drop_database(db.name)
    mongo.close()


def payload(**changes):
    return {"expected_exception_at": AT, "request_id": "withdraw-test-0001",
            "customer_reconfirmed": True, "reason": "عدل العميل عن الإلغاء ووافق على الاستلام", **changes}


@pytest.mark.asyncio
@pytest.mark.parametrize("as_driver", [False, True])
async def test_staff_or_own_driver_can_withdraw_before_approval_without_completing_delivery(case, as_driver):
    db, client, actor, calls = case
    actor["user"] = copy.deepcopy(DRIVER if as_driver else OWNER)
    path = (f"/api/store-delivery/app/deliveries/{AID}/withdraw-cancellation" if as_driver
            else f"/api/store-delivery/assignments/{AID}/reject-cancellation")
    body = payload() if as_driver else payload(expected_driver_id=DID)
    response = await client.post(path, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancellation_withdrawn"
    row = await db.store_delivery_assignments.find_one({"id": AID})
    assert row["active"] is True and row["status"] == "out_for_delivery"
    assert "delivery_exception_code" not in row and "delivered_at" not in row
    assert row["delivery_fee_snapshot"] == 20
    order = await db.unified_orders.find_one({"order_number": NUMBER})
    assert order["remaining_amount"] == 150 and order["order_status_slug"] == "delivering"
    assert "store_delivery_exception_code" not in order
    from store_courier_domain import WORKFLOWS
    workflow = await db[WORKFLOWS].find_one({"order_number": NUMBER})
    assert workflow["stage"] == "delivering" and "store_courier_exception_code" not in workflow
    assert workflow["customer_service_attention_required"] is True  # unrelated attention is not erased
    for name in ["store_delivery_driver_earnings", "store_delivery_collections", "operational_balance_states_v1"]:
        assert await db[name].count_documents({}) == 0
    assert calls and all(method == "GET" for method, _ in calls)
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_requested_cancel"}) == 1
    decision = await db.store_delivery_events.find_one({"event_type": "store_delivery_customer_cancellation_withdrawn"})
    assert decision["original_request"]["delivery_exception_note"] == "طلب العميل الإلغاء"
    assert decision["actor_kind"] == ("driver" if as_driver else "staff")
    again = await client.post(path, json=body)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 1
    actor["user"] = copy.deepcopy(DRIVER)
    still_requires_proof = await client.post("/api/store-delivery/app/deliveries/status",
        json={"barcode": NUMBER, "target_status": "delivered"})
    assert still_requires_proof.status_code == 422
    assert still_requires_proof.json()["detail"]["code"] == "delivery_proof_required"


async def assert_pending(db):
    assert (await db.store_delivery_assignments.find_one({"id": AID}))["delivery_exception_code"] == "customer_requested_cancel"
    assert (await db.unified_orders.find_one({"order_number": NUMBER}))["store_delivery_exception_code"] == "customer_requested_cancel"
    assert (await db[WORKFLOWS].find_one({"order_number": NUMBER}))["store_courier_exception_code"] == "customer_requested_cancel"
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("as_driver", [False, True])
@pytest.mark.parametrize("state", ["reserved", "completed", "unknown"])
async def test_cannot_withdraw_when_staff_approval_has_started(case, as_driver, state):
    db, client, actor, calls = case
    await db.store_delivery_assignments.update_one({"id": AID}, {"$set": {"cancel_approval_state": state}})
    actor["user"] = copy.deepcopy(DRIVER if as_driver else OWNER)
    path = (f"/api/store-delivery/app/deliveries/{AID}/withdraw-cancellation" if as_driver
            else f"/api/store-delivery/assignments/{AID}/reject-cancellation")
    response = await client.post(path, json=payload(**({} if as_driver else {"expected_driver_id": DID})))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "cancel_approval_in_progress"
    assert calls == []
    await assert_pending(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("account", [
    {"id": "wrong-account", "created_by": "merchant", "role": "store_driver", "_session_client": MOBILE_APP_CLIENT},
    {"id": "other-merchant", "role": "owner"},
    {"id": "receipt-only", "created_by": "merchant", "role": "employee", "extra_permissions": ["store_delivery.payment_review"]},
    {"id": "merchant", "role": "owner", "denied_permissions": ["store_delivery.handover"]},
])
async def test_owner_driver_and_current_operator_permissions_are_required(case, account):
    db, client, actor, calls = case
    actor["user"] = account
    path = (f"/api/store-delivery/app/deliveries/{AID}/withdraw-cancellation" if account["role"] == "store_driver"
            else f"/api/store-delivery/assignments/{AID}/reject-cancellation")
    response = await client.post(path, json=payload(**({} if account["role"] == "store_driver" else {"expected_driver_id": DID})))
    assert response.status_code in {403, 404, 409}
    assert calls == []
    await assert_pending(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"customer_reconfirmed": False}, {"customer_reconfirmed": "true"},
    {"expected_exception_at": "2026-12-01T10:00:00"}, {"request_id": "bad token"},
    {"reason": "   "}, {"physical_cash_amount": 150},
])
async def test_explicit_reconfirmation_and_typed_bounded_payload(case, changes):
    db, client, actor, calls = case
    response = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation",
        json=payload(expected_driver_id=DID, **changes))
    assert response.status_code == 422
    assert calls == []
    await assert_pending(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["canceled", "cancelled", "delivered", "unknown"])
async def test_provider_terminal_unknown_or_wrong_identity_is_not_revived(case, monkeypatch, slug):
    db, client, actor, calls = case
    async def salla(_db, owner, method, path, **kwargs):
        assert method == "GET"
        return {"data": {"id": SID, "reference_id": NUMBER, "status": {"slug": slug}}}
    monkeypatch.setattr(cancellation, "_call_salla", salla)
    response = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation", json=payload(expected_driver_id=DID))
    assert response.status_code == 409
    await assert_pending(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("race", ["staff_approval", "new_request", "reassignment"])
async def test_revalidates_request_and_assignment_after_provider_read(case, monkeypatch, race):
    db, client, actor, calls = case
    async def salla(_db, owner, method, path, **kwargs):
        assert method == "GET"
        patch = {"cancel_approval_state": "reserved"} if race == "staff_approval" else (
            {"delivery_exception_at": "2026-12-01T10:01:00+00:00"} if race == "new_request" else {"driver_id": "replacement"})
        await db.store_delivery_assignments.update_one({"id": AID}, {"$set": patch})
        return {"data": {"id": SID, "reference_id": NUMBER, "status": {"slug": "delivering"}}}
    monkeypatch.setattr(cancellation, "_call_salla", salla)
    response = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation", json=payload(expected_driver_id=DID))
    assert response.status_code == 409
    await assert_pending(db)


@pytest.mark.asyncio
async def test_transaction_rolls_back_all_projections_on_a_late_storage_failure(case, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import OperationFailure
    db, client, actor, calls = case
    original = AsyncIOMotorCollection.update_one
    async def fail_workflow(collection, *args, **kwargs):
        if collection.name == WORKFLOWS:
            raise OperationFailure("synthetic late storage failure")
        return await original(collection, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", fail_workflow)
    response = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation", json=payload(expected_driver_id=DID))
    assert response.status_code == 503
    await assert_pending(db)


@pytest.mark.asyncio
async def test_old_retry_never_withdraws_a_newer_request(case):
    db, client, actor, calls = case
    url = f"/api/store-delivery/assignments/{AID}/reject-cancellation"
    body = payload(expected_driver_id=DID)
    assert (await client.post(url, json=body)).status_code == 200
    new_at = "2026-12-01T11:00:00+00:00"
    for collection, prefix in (("store_delivery_assignments", "delivery_exception_"),
            ("unified_orders", "store_delivery_exception_"), (WORKFLOWS, "store_courier_exception_")):
        patch = {prefix + "code": "customer_requested_cancel", prefix + "at": new_at,
                 prefix + ("by_driver_id" if collection == "store_delivery_assignments" else "driver_id"): DID}
        await db[collection].update_one({"order_number": NUMBER}, {"$set": patch})
    replay = await client.post(url, json=body)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    current = await db.store_delivery_assignments.find_one({"id": AID})
    assert current["delivery_exception_at"] == new_at and current["delivery_exception_code"] == "customer_requested_cancel"
    changed_payload = await client.post(url, json=payload(expected_driver_id=DID, expected_exception_at=new_at))
    assert changed_payload.status_code == 409
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 1


@pytest.mark.asyncio
async def test_uploaded_delivery_proof_and_other_instructions_are_preserved(case):
    db, client, actor, calls = case
    proof = {"user_id": "merchant", "assignment_id": AID, "id": "unbound-upload", "status": "uploaded"}
    await db.store_delivery_delivery_proofs.insert_one(copy.deepcopy(proof))
    response = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation", json=payload(expected_driver_id=DID))
    assert response.status_code == 200
    assert await db.store_delivery_delivery_proofs.find_one({"id": "unbound-upload"}, {"_id": 0}) == proof


@pytest.mark.asyncio
async def test_current_request_projection_is_read_only_and_marks_reserved_state(case):
    db, client, actor, calls = case
    url = f"/api/store-delivery/assignments/cancellation-request?order_number={NUMBER}"
    response = await client.get(url)
    assert response.status_code == 200
    assert response.json()["can_withdraw"] is True
    assert response.json()["expected_exception_at"] == AT
    assert calls == []
    await db.store_delivery_assignments.update_one({"id": AID}, {"$set": {"cancel_approval_state": "reserved"}})
    blocked = await client.get(url)
    assert blocked.status_code == 200 and blocked.json()["can_withdraw"] is False
    await assert_pending(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", [False, True])
async def test_native_staff_resolution_records_real_employee_and_current_page_grant(case, denied):
    db, client, actor, _ = case
    await db.users.insert_one({"id": "native-operator", "role": "viewer", "created_by": "merchant",
        "denied_permissions": ["store_delivery.handover"] if denied else []})
    await db.mezan_mobile_app_access_v1.insert_one({"owner_user_id": "merchant", "user_id": "native-operator",
        "enabled": True, "permissions": ["app.page.couriers"]})
    actor["user"] = {**OWNER, "_session_client": MOBILE_APP_CLIENT, "_mobile_actor_id": "native-operator"}
    result = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation", json=payload(expected_driver_id=DID))
    assert result.status_code == (403 if denied else 200), result.text
    audit = await db.store_delivery_events.find_one({"event_type": "store_delivery_customer_cancellation_withdrawn"})
    if denied:
        assert audit is None
        await assert_pending(db)
    else:
        assert audit["actor_account_user_id"] == "native-operator"


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_staff_permission_revocation_during_provider_read_prevents_withdrawal(case, monkeypatch, native):
    db, client, actor, _ = case
    if native:
        await db.users.insert_one({"id": "native-operator", "role": "viewer", "created_by": "merchant"})
        await db.mezan_mobile_app_access_v1.insert_one({"owner_user_id": "merchant", "user_id": "native-operator",
            "enabled": True, "permissions": ["app.page.couriers"]})
        actor["user"] = {**OWNER, "_session_client": MOBILE_APP_CLIENT, "_mobile_actor_id": "native-operator"}
    async def revoke(_db, owner, method, path, **kwargs):
        if native:
            await db.mezan_mobile_app_access_v1.update_one({"user_id": "native-operator"}, {"$set": {"enabled": False}})
        else:
            await db.users.update_one({"id": "merchant"}, {"$set": {"denied_permissions": ["store_delivery.handover"]}})
        return {"data": {"id": SID, "reference_id": NUMBER, "status": {"slug": "delivering"}}}
    monkeypatch.setattr(cancellation, "_call_salla", revoke)
    result = await client.post(f"/api/store-delivery/assignments/{AID}/reject-cancellation", json=payload(expected_driver_id=DID))
    assert result.status_code == 403, result.text
    await assert_pending(db)
    assert await db.store_delivery_events.count_documents({"event_type": "store_delivery_customer_cancellation_withdrawn"}) == 0
