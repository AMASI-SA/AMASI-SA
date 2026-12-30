import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.permissions import PAGE_ID, WEB_PAGE, enforce_observatory_web_access, observation_scope


@pytest.mark.parametrize("method,path,allowed", [
    ("GET", "/sources", True), ("GET", "/report", True), ("GET", "/runs", True),
    ("GET", "/alerts", True), ("GET", "/export.xlsx", True), ("GET", "/export.pdf", True),
    ("GET", "/products/list/product/history", True), ("POST", "/sources", False),
    ("POST", "/sources/preview", False), ("POST", "/sources/batch", False),
    ("PATCH", "/sources/id", False), ("POST", "/sources/id/runs", False),
    ("PATCH", "/products/list/product/flags", False), ("POST", "/archive/preview", False),
    ("POST", "/archive/import", False), ("POST", "/alerts/id/ack", False),
])
def test_page_read_grant_cannot_write(method, path, allowed):
    full = "/api/competitor-observatory" + path
    if allowed:
        assert enforce_observatory_web_access({PAGE_ID: "read"}, full, method)
    else:
        with pytest.raises(HTTPException) as error:
            enforce_observatory_web_access({PAGE_ID: "read"}, full, method)
        assert error.value.status_code == 403
    assert enforce_observatory_web_access({PAGE_ID: "write"}, full, method)


def test_observatory_does_not_grant_other_workspaces_or_unknown_operations():
    assert WEB_PAGE["to"] == "/competitor-observatory"
    assert not enforce_observatory_web_access({PAGE_ID: "write"}, "/api/orders-v2", "POST")
    for method, path in [("DELETE", "/sources/id"), ("POST", "/export.pdf"), ("GET", "/worker/run")]:
        with pytest.raises(HTTPException):
            enforce_observatory_web_access({PAGE_ID: "write"}, "/api/competitor-observatory" + path, method)
    with pytest.raises(HTTPException):
        enforce_observatory_web_access({"marketing.google": "write"}, "/api/competitor-observatory/report", "GET")


@pytest.mark.asyncio
async def test_trusted_account_binding_and_disabled_owner():
    db = AsyncMongoMockClient().db
    await db.users.insert_one({"id": "store-a", "role": "owner"})
    user = {"id": "staff", "created_by": "store-a", "role": "user", "web_page_access": {
        "owner_id": "store-a", "grants": [{"id": PAGE_ID, "mode": "read"}],
    }}
    assert await observation_scope(db, user) == "store-a"
    with pytest.raises(HTTPException):
        await observation_scope(db, user, write=True)
    user["web_page_access"]["grants"][0]["mode"] = "write"
    assert await observation_scope(db, user, write=True) == "store-a"
    await db.users.update_one({"id": "store-a"}, {"$set": {"disabled": True}})
    with pytest.raises(HTTPException) as error:
        await observation_scope(db, user)
    assert error.value.detail["code"] == "observatory_owner_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [
    {}, {"id": "staff", "role": "admin"}, {"id": "staff", "is_owner": True, "role": "user"},
    {"id": "owner", "role": "owner", "disabled": True},
    {"id": "owner", "role": "owner", "_mobile_actor_id": "staff"},
    {"id": "staff", "role": "meta_reviewer", "created_by": "owner"},
    {"id": "staff", "role": "user", "permissions": ["competitor_observatory.manage"]},
    {"id": "staff", "role": "user", "created_by": "one", "web_page_access": {
        "owner_id": "two", "grants": [{"id": PAGE_ID, "mode": "write"}]}},
])
async def test_ungranted_and_misbound_identities_fail_closed(user):
    with pytest.raises(HTTPException):
        await observation_scope(AsyncMongoMockClient().db, user)


@pytest.mark.asyncio
async def test_owner_uses_only_own_namespace():
    assert await observation_scope(AsyncMongoMockClient().db, {"id": "a", "role": "owner"}, write=True) == "a"
