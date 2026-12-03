"""Production browser grants and tenant authority for assisted bank review."""

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from auth import create_access_token, get_current_user_from_db
from salla_order_creation import routes
from web_page_access import (
    FIELD, PAGES, configured_page_modes, enforce_web_catalog_access,
    make_web_page_access_router, web_page_access_for_user,
)


PAGE = "intelligence.bank_review"
BASE = "/api/orders-v2/assisted-salla"
OWNER = "owner-merchant"
RECEIPT_PATH = "/bank-review/manual-" + "a" * 32 + "/receipt"


def staff(actor="staff", *, owner=OWNER, page=PAGE, permitted=True):
    return {
        "id": actor, "role": "employee", "created_by": owner,
        "extra_permissions": ["bank_receipts.view"] if permitted else [],
        FIELD: {"owner_id": owner, "grants": [{"id": page, "mode": "read"}]},
    }


def test_bank_review_catalogue_exposes_one_read_only_nonfinancial_page():
    pages = [page for page in PAGES if page["id"] == PAGE]
    assert len(pages) == 1
    assert pages[0]["to"] == "/whatsapp-bank-review"
    assert pages[0]["section"] == "intelligence"
    assert "write_label" not in pages[0]
    session = web_page_access_for_user(staff())
    assert [(page["id"], page["mode"]) for page in session["pages"]] == [(PAGE, "read")]
    forged = staff()
    forged[FIELD]["grants"][0]["mode"] = "write"
    assert configured_page_modes(forged) == {}


@pytest.mark.parametrize("path", [
    BASE + "/bank-review/worklist", BASE + "/bank-review/intent-0001", BASE + RECEIPT_PATH,
])
def test_exact_bank_gets_are_available_to_the_read_page_grant(path):
    enforce_web_catalog_access(staff(), path, "GET")


@pytest.mark.parametrize("method,path", [
    ("POST", "/bank-review/worklist"),
    ("PUT", "/bank-review/intent-0001"),
    ("PATCH", "/bank-review/intent-0001"),
    ("DELETE", "/bank-review/intent-0001"),
    ("GET", "/bank-review/intent-0001/private"),
    ("GET", "/bank-review/intent-0001/receipt"),
    ("POST", RECEIPT_PATH),
    ("GET", "/bank-review/intent-0001/confirm"),
    ("GET", "/intents/intent-0001"),
    ("POST", "/create-confirmed"),
    ("POST", "/prepare-unpaid-intent"),
    ("POST", "/signed-create"),
    ("POST", "/signed-bank-receipt"),
])
def test_bank_page_grant_never_opens_write_or_other_assisted_routes(method, path):
    with pytest.raises(HTTPException) as denied:
        enforce_web_catalog_access(staff(), BASE + path, method)
    assert denied.value.status_code == 403


async def client_for(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "synthetic-bank-page-authentication-secret-only")
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_OWNER_ID", OWNER)
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED", "1")
    db = AsyncMongoMockClient().assisted_bank_page_test
    legacy_foreign = staff("foreign-legacy", owner="other-merchant")
    legacy_foreign.pop(FIELD)
    await db.users.insert_many([
        {"id": OWNER, "role": "owner"},
        {"id": "other-merchant", "role": "owner"},
        staff(), staff("no-permission", permitted=False),
        staff("no-page", page="orders.list"),
        staff("foreign", owner="other-merchant"), legacy_foreign,
    ])
    reads = []

    async def current_user(request: Request):
        return await get_current_user_from_db(request, db)

    def can_read(user):
        return ("bank_receipts.view" in (user.get("extra_permissions") or [])
                and "bank_receipts.view" not in (user.get("denied_permissions") or []))

    async def provider_get(database, owner_id, method, path, **kwargs):
        assert database is db and owner_id == OWNER
        assert (method, path) == ("GET", "/orders/statuses")
        reads.append(("provider", owner_id))
        return {"data": [{"id": 780246489, "name": "بإنتظار المراجعة",
                          "slug": "under_review", "is_active": True,
                          "original": {"name": "بإنتظار المراجعة"}}]}

    async def recover(database, *, user_id, intent_id, provider_get):
        assert database is db and user_id == OWNER and intent_id == "intent-0001"
        reads.append(("reference", user_id))

    async def readback(database, *, user_id, intent_id, **kwargs):
        assert database is db and user_id == OWNER and intent_id == "intent-0001"
        assert kwargs["expected_review_customized_id"] == 780246489
        reads.append(("readback", user_id))
        return {"read_only": True, "paid": False, "bank_credit_confirmed": False,
                "fulfillment_eligible": False}

    monkeypatch.setattr(routes, "call_salla", provider_get)
    monkeypatch.setattr(routes, "recover_salla_reference", recover)
    monkeypatch.setattr(routes, "read_synced_bank_review", readback)
    app = FastAPI()
    app.include_router(routes.make_assisted_salla_order_router(
        db, current_user, can_read_bank_review=can_read,
    ), prefix="/api")
    app.include_router(make_web_page_access_router(db, current_user), prefix="/api")
    return db, AsyncClient(transport=ASGITransport(app=app), base_url="http://test"), reads


def actor(user_id):
    return {"Authorization": "Bearer " + create_access_token(
        user_id, "synthetic@example.invalid", mfa_verified=True,
    )}


@pytest.mark.asyncio
async def test_actual_authenticated_staff_reads_only_after_both_page_and_bank_permission(monkeypatch):
    db, client, reads = await client_for(monkeypatch)
    async with client:
        for user in ("no-permission", "no-page"):
            for path in ("/bank-review/worklist", "/bank-review/intent-0001"):
                denied = await client.get(BASE + path, headers=actor(user))
                assert denied.status_code == 403, denied.text
        assert reads == []
        worklist = await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))
        assert worklist.status_code == 200, worklist.text
        assert worklist.headers["cache-control"] == "private, no-store"
        assert worklist.json()["items"] == [] and worklist.json()["read_only"] is True
        detail = await client.get(BASE + "/bank-review/intent-0001", headers=actor("staff"))
        assert detail.status_code == 200, detail.text
        assert detail.headers["cache-control"] == "private, no-store"
        assert detail.json() == {"read_only": True, "paid": False,
                                 "bank_credit_confirmed": False, "fulfillment_eligible": False}
        assert reads == [("reference", OWNER), ("provider", OWNER), ("readback", OWNER)]
        assert await db.salla_ai_order_intents.count_documents({}) == 0


@pytest.mark.asyncio
async def test_manual_receipt_requires_both_read_grants_and_same_merchant(monkeypatch):
    from salla_order_creation import manual_bank_receipt

    db, client, reads = await client_for(monkeypatch)

    async def read_attachment(database, *, owner_id, intent_id):
        assert database is db
        assert owner_id == OWNER
        assert intent_id == "manual-" + "a" * 32
        reads.append(("receipt", owner_id))
        return "application/pdf", b"%PDF-synthetic"

    monkeypatch.setattr(manual_bank_receipt, "read_manual_review_attachment", read_attachment)
    async with client:
        for user in ("no-permission", "no-page", "foreign", "foreign-legacy"):
            denied = await client.get(BASE + RECEIPT_PATH, headers=actor(user))
            assert denied.status_code == 403, denied.text
        assert reads == []
        allowed = await client.get(BASE + RECEIPT_PATH, headers=actor("staff"))
        assert allowed.status_code == 200, allowed.text
        assert allowed.content == b"%PDF-synthetic"
        assert allowed.headers["cache-control"] == "private, no-store"
        assert allowed.headers["content-disposition"] == 'attachment; filename="bank-receipt.pdf"'
        assert reads == [("receipt", OWNER)]


@pytest.mark.asyncio
@pytest.mark.parametrize("user", ["foreign", "foreign-legacy", "other-merchant"])
async def test_foreign_merchant_authority_cannot_read_configured_owner_cases(monkeypatch, user):
    db, client, reads = await client_for(monkeypatch)
    async with client:
        for path in ("/bank-review/worklist", "/bank-review/intent-0001"):
            response = await client.get(BASE + path, headers=actor(user),
                                        params={"user_id": OWNER, "created_by": OWNER})
            assert response.status_code == 403, response.text
        assert reads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled", [{"disabled": True}, {"is_active": False}, {"deleted_at": "2026-11-28"}])
async def test_staff_cannot_read_for_a_disabled_merchant(monkeypatch, disabled):
    db, client, reads = await client_for(monkeypatch)
    await db.users.update_one({"id": OWNER}, {"$set": disabled})
    async with client:
        response = await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))
        assert response.status_code == 403, response.text
        assert reads == []


@pytest.mark.asyncio
async def test_missing_merchant_or_staff_owner_binding_fails_closed(monkeypatch):
    db, client, reads = await client_for(monkeypatch)
    async with client:
        await db.users.update_one({"id": "staff"}, {"$unset": {"created_by": ""}})
        assert (await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))).status_code == 403
        await db.users.update_one({"id": "staff"}, {"$set": {"created_by": OWNER}})
        await db.users.delete_one({"id": OWNER})
        assert (await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))).status_code == 403
        assert reads == []


@pytest.mark.asyncio
async def test_legacy_same_merchant_keeps_permissioned_read_and_explicit_denial_wins(monkeypatch):
    db, client, reads = await client_for(monkeypatch)
    await db.users.update_one({"id": "staff"}, {"$unset": {FIELD: ""}})
    async with client:
        allowed = await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))
        assert allowed.status_code == 200, allowed.text
        await db.users.update_one({"id": "staff"}, {"$set": {"denied_permissions": ["bank_receipts.view"]}})
        assert (await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))).status_code == 403
        assert reads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/create-confirmed", "/prepare-unpaid-intent"])
async def test_actual_staff_page_grant_never_authorizes_order_write(monkeypatch, path):
    db, client, reads = await client_for(monkeypatch)
    async with client:
        response = await client.post(BASE + path, headers=actor("staff"), json={})
        assert response.status_code == 403, response.text
        assert reads == []
        assert await db.salla_ai_order_intents.count_documents({}) == 0
        assert await db.salla_ai_bank_staff_reviews.count_documents({}) == 0


@pytest.mark.asyncio
async def test_grant_write_mode_is_denied_and_read_assignment_preserves_separate_permissions(monkeypatch):
    db, client, reads = await client_for(monkeypatch)
    async with client:
        grant = "/api/web-page-access-v1/staff"
        denied = await client.put(grant, headers=actor(OWNER), json={
            "page_modes": {PAGE: "write"}, "expected_revision": 0,
        })
        assert denied.status_code == 422
        allowed = await client.put(grant, headers=actor(OWNER), json={
            "page_modes": {PAGE: "read"}, "expected_revision": 0,
        })
        assert allowed.status_code == 200, allowed.text
        stored = await db.users.find_one({"id": "staff"})
        assert stored["extra_permissions"] == ["bank_receipts.view"]
        assert configured_page_modes(stored) == {PAGE: "read"}
        assert reads == []


@pytest.mark.asyncio
async def test_bank_read_flag_remains_off_by_default_after_valid_authorization(monkeypatch):
    db, client, reads = await client_for(monkeypatch)
    monkeypatch.delenv("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED")
    async with client:
        response = await client.get(BASE + "/bank-review/worklist", headers=actor("staff"))
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "bank_review_read_disabled"
        assert reads == []
