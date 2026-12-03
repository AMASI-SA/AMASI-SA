import asyncio

import pytest
from fastapi import HTTPException

from mobile_app_request_context import mobile_app_request_user


class Collection:
    def __init__(self, rows): self.rows = list(rows)
    async def find_one(self, query, projection=None):
        for row in self.rows:
            if all(row.get(k) == v for k, v in query.items()): return dict(row)
        return None


class DB:
    def __init__(self):
        self.users = Collection([{"id": "owner-1", "email": "owner@x", "role": "owner"}])
        self.cols = {
            "mezan_employees_v2": Collection([{"account_user_id": "staff-1", "user_id": "owner-1"}]),
            "mezan_mobile_app_access_v1": Collection([{
                "owner_user_id": "owner-1", "user_id": "staff-1", "enabled": True,
                "permissions": ["app.page.orders"],
            }]),
        }
    def __getitem__(self, name): return self.cols[name]


def staff():
    return {"id": "staff-1", "email": "staff@x", "role": "viewer", "_session_client": "amasi_mobile"}


def store_driver():
    return {
        "id": "driver-user-1",
        "email": "driver@x",
        "role": "store_driver",
        "created_by": "owner-1",
        "_session_client": "amasi_mobile",
    }


def test_linked_employee_reads_owner_orders_with_app_permission():
    result = asyncio.run(mobile_app_request_user(DB(), staff(), path="/api/orders-v2", method="GET"))
    assert result["id"] == "owner-1"
    assert result["role"] == "owner"
    assert result["_mobile_actor_id"] == "staff-1"


@pytest.mark.parametrize("path,method", [
    ("/api/order-tracking-notes/instructions/inbox", "GET"),
    ("/api/order-tracking-notes/instructions/n/tasks/submit", "POST"),
    ("/api/order-tracking-notes/instructions/n/tasks/t/comments", "POST"),
    ("/api/operational-notifications/devices/register", "POST"),
])
def test_native_notifications_preserve_actual_actor(path, method):
    result = asyncio.run(mobile_app_request_user(DB(), staff(), path=path, method=method))
    assert result["id"] == "staff-1"
    assert result["created_by"] == "owner-1"
    assert result.get("_mobile_actor_id") is None
    driver = asyncio.run(mobile_app_request_user(DB(), store_driver(), path=path, method=method))
    assert driver["id"] == "driver-user-1"


def test_disabled_native_notifications_fail_closed():
    db = DB(); db.cols["mezan_mobile_app_access_v1"].rows[0]["enabled"] = False
    with pytest.raises(HTTPException):
        asyncio.run(mobile_app_request_user(db, staff(), path="/api/order-tracking-notes/instructions/inbox", method="GET"))


@pytest.mark.parametrize("path,method", [
    ("/api/order-tracking-notes/instructions/n/approve", "POST"),
    ("/api/order-tracking-notes/orders/1/instructions", "POST"),
    ("/api/operational-notifications/arbitrary", "POST"),
    ("/api/order-tracking-notes/instructions/n", "DELETE"),
])
def test_driver_only_receives_explicit_notification_surface(path, method):
    with pytest.raises(HTTPException):
        asyncio.run(mobile_app_request_user(DB(), store_driver(), path=path, method=method))


def test_page_without_permission_fails_closed():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(mobile_app_request_user(DB(), staff(), path="/api/products-v2", method="GET"))
    assert caught.value.status_code == 403
    assert caught.value.detail["code"] == "mobile_app_page_permission_required"


def test_unknown_native_route_fails_closed():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(mobile_app_request_user(DB(), staff(), path="/api/admin/secrets", method="GET"))
    assert caught.value.detail["code"] == "mobile_app_route_not_allowed"


def test_auth_profile_keeps_employee_identity():
    result = asyncio.run(mobile_app_request_user(DB(), staff(), path="/api/auth/me", method="GET"))
    assert result["id"] == "staff-1"

def test_order_items_route_uses_orders_page_permission():
    result = asyncio.run(
        mobile_app_request_user(
            DB(),
            staff(),
            path="/api/order-items-v2",
            method="GET",
        )
    )
    assert result["id"] == "owner-1"
    assert result["_mobile_actor_id"] == "staff-1"


def test_native_store_driver_keeps_driver_identity_for_delivery_app_route():
    driver = store_driver()
    result = asyncio.run(
        mobile_app_request_user(
            DB(),
            driver,
            path="/api/store-delivery/app/deliveries/home",
            method="GET",
        )
    )
    assert result == driver
    assert result["role"] == "store_driver"


def test_native_store_driver_keeps_driver_identity_for_delivery_evidence_route():
    driver = store_driver()
    result = asyncio.run(
        mobile_app_request_user(
            DB(),
            driver,
            path="/api/store-delivery/evidence/receipt",
            method="POST",
        )
    )
    assert result == driver
    assert result["role"] == "store_driver"


def test_native_store_driver_cannot_enter_employee_store_delivery_routes():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            mobile_app_request_user(
                DB(),
                store_driver(),
                path="/api/store-delivery/drivers",
                method="GET",
            )
        )
    assert caught.value.status_code == 403
    assert caught.value.detail["code"] == "mobile_app_route_not_allowed"


def test_reviewed_preparation_only_can_use_preparation_file_safety_without_my_products():
    db = DB()
    db.cols["mezan_mobile_app_access_v1"].rows[0]["permissions"] = [
        "app.page.reviewed_preparation"
    ]
    result = asyncio.run(
        mobile_app_request_user(
            db,
            staff(),
            path="/api/preparation-file-safety-v1/drafts",
            method="POST",
        )
    )
    assert result["id"] == "owner-1"
    assert result["_mobile_actor_id"] == "staff-1"
    assert "app.page.my_products" not in result["_mobile_app_permissions"]


def test_preparation_file_safety_accepts_my_products_as_existing_alternative():
    db = DB()
    db.cols["mezan_mobile_app_access_v1"].rows[0]["permissions"] = [
        "app.page.my_products"
    ]
    result = asyncio.run(
        mobile_app_request_user(
            db,
            staff(),
            path="/api/preparation-file-safety-v1/drafts",
            method="POST",
        )
    )
    assert result["id"] == "owner-1"


@pytest.mark.parametrize("action", ["stop-acknowledgment", "send-edit"])
def test_staff_edit_flow_preserves_actor_and_is_not_a_driver_surface(action):
    path = "/api/order-tracking-notes/instructions/n/" + action
    result = asyncio.run(mobile_app_request_user(DB(), staff(), path=path, method="POST"))
    assert result["id"] == "staff-1"
    with pytest.raises(HTTPException):
        asyncio.run(mobile_app_request_user(DB(), store_driver(), path=path, method="POST"))


@pytest.mark.parametrize("path,method", [
    ("/api/store-delivery/drivers", "GET"),
    ("/api/store-delivery/drivers/d/account/password", "PUT"),
    ("/api/store-delivery/assignments/waiting", "GET"),
    ("/api/store-delivery/assignments/report", "GET"),
    ("/api/store-delivery/handover/sessions", "POST"),
    ("/api/store-delivery/settlements/accounts", "GET"),
    ("/api/store-delivery/payment-review/pending", "GET"),
])
def test_courier_management_requires_its_own_grant_or_manager(path, method):
    db = DB()
    access = db.cols["mezan_mobile_app_access_v1"].rows[0]
    access["permissions"] = ["app.page.carrier_handoff"]
    with pytest.raises(HTTPException) as denied:
        asyncio.run(mobile_app_request_user(db, staff(), path=path, method=method))
    assert denied.value.status_code == 403
    assert denied.value.detail["required_any"] == ["app.page.couriers"]
    for grant in ("app.page.couriers", "app.role.manager"):
        access["permissions"] = [grant]
        result = asyncio.run(mobile_app_request_user(db, staff(), path=path, method=method))
        assert result["_mobile_actor_id"] == "staff-1"
        assert "app.page.couriers" in result["_mobile_app_permissions"]
        if grant == "app.page.couriers":
            assert "app.action.couriers.payment_review" not in result["_mobile_app_permissions"]
    access["enabled"] = False
    with pytest.raises(HTTPException):
        asyncio.run(mobile_app_request_user(db, staff(), path=path, method=method))
