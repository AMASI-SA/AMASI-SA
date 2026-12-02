from datetime import datetime, timezone, timedelta
import pytest
from mongomock_motor import AsyncMongoMockClient
from store_delivery_waiting_queue import START, build_item, candidate_query, eligible


def sample():
    return {"user_id": "owner", "order_number": "3001", "order_id": "42",
        "order_status": "completed", "order_status_slug": "completed",
        "shipping_company": "مندوب جدة", "shipping_company_code": 0,
        "raw_by_source": {"salla_direct": {"id": "42", "reference_id": "3001",
            "status": "completed"}}}


def test_queue_uses_current_courier_and_no_active_custody():
    row = sample()
    assert eligible(row, {}, set(), set(), "owner")
    assert not eligible(row, {}, {"42"}, set(), "owner")
    assert not eligible(row, {}, set(), {"3001"}, "owner")
    assert not eligible(row, {"store_courier_assignee_id": "employee"}, set(), set(), "owner")
    assert not eligible(row, {"store_courier_assignment_state": "delivered"}, set(), set(), "owner")
    assert not eligible(row, {"carrier_handoff_employee_id": "employee"}, set(), set(), "owner")
    assert not eligible(row, {}, set(), set(), "other")
    assert not eligible({**row, "shipping_company": "SMSA", "shipping_company_code": 1}, {}, set(), set(), "owner")
    assert not eligible({**row, "order_status_slug": "cancelled"}, {}, set(), set(), "owner")
    assert not eligible({**row, "g47_salla_snapshot": {"requires_authoritative_refresh": True}}, {}, set(), set(), "owner")


def test_fixed_creation_cutoff_not_execution_date():
    end = datetime(2026, 12, 3, tzinfo=timezone.utc)
    row = sample()
    assert START.isoformat() == "2026-10-31T21:00:00+00:00"
    assert "order_date" in str(candidate_query("owner", end))
    raw = row["raw_by_source"]["salla_direct"]
    raw["date"] = (START - timedelta(seconds=1)).isoformat()
    assert build_item(row, end) is None
    raw["date"] = START.isoformat()
    assert build_item(row, end) == {"order_number": "3001", "courier_name": "مندوب جدة",
        "created_at": START.isoformat(), "executed_at": None}

@pytest.mark.asyncio
async def test_actual_queue_pagination_scope_count_and_transitions(monkeypatch):
    import store_delivery_waiting_queue as module
    from store_delivery_reassignment_routes import make_store_delivery_reassignment_router
    from fastapi import FastAPI, Header
    import httpx
    from mobile_app_request_context import mobile_app_request_user
    from mobile_app_permissions import MOBILE_APP_ACCESS
    from fastapi import Request

    end = datetime(2026, 12, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(module, "now", lambda: end)
    db = AsyncMongoMockClient()["store_courier_waiting_synthetic"]
    await db.users.insert_many([
        {"id": "owner", "role": "owner", "name": "Synthetic"},
        {"id": "staff", "role": "employee", "created_by": "owner"},
        {"id": "carrier-staff", "role": "employee", "created_by": "owner"},
        {"id": "foreign", "role": "owner"},
    ])
    for actor, permission in [("staff", "app.page.couriers"), ("carrier-staff", "app.page.carrier_handoff")]:
        await db[MOBILE_APP_ACCESS].insert_one({"owner_user_id": "owner", "user_id": actor,
            "enabled": True, "permissions": [permission]})
    await db.unified_orders.create_index([("user_id", 1), ("order_date", -1)])
    def row(number, *, at=START, created=START, owner="owner", carrier="مندوب الرياض", status="completed"):
        # The native creation instant owns admission, even if no completion timestamp exists.
        native = {"id": "order-" + number, "reference_id": number,
            "date": created.isoformat(),
            "updated_at": (end - timedelta(minutes=1)).isoformat(),
            "status": {"slug": status, "name": "تم التنفيذ" if status == "completed" else status}}
        if at is not None:
            native["status"]["changed_at"] = at.isoformat()
        return {"user_id": owner, "order_number": number, "salla_order_id": native["id"],
            "order_date": created.date().isoformat(), "order_status": native["status"]["name"],
            "order_status_slug": status, "shipping_company": carrier,
            "salla_shipping_current": {"company_name": carrier,
                "company_code": 0 if "مندوب" in carrier else "imile",
                "source_kind": "order", "shipment_id": "shipment-" + number, "tracking_number": "AWB" + number, "status": "created"},
            "raw_by_source": {"salla_direct": native}}
    await db.unified_orders.insert_many([
        *[row(str(1000 + i), at=START + timedelta(minutes=i + 1), created=START + timedelta(minutes=i)) for i in range(11)],
        row("2000", at=START + timedelta(hours=1), created=START - timedelta(seconds=1)),
        row("1011", at=None, created=START + timedelta(minutes=11)),
        row("2002", carrier="iMile"),
        row("2003", status="delivered"),
        row("2004", owner="foreign"),
        row("2005"),
    ])
    await db.store_delivery_assignments.insert_one({"user_id": "owner", "order_id": "order-2005", "active": True})
    async def current_user(request: Request, x_actor: str = Header(default="staff")):
        user = await db.users.find_one({"id": x_actor}, {"_id": 0})
        user["_session_client"] = "amasi_mobile"
        return await mobile_app_request_user(db, user, path=request.url.path, method=request.method)
    app = FastAPI()
    app.include_router(make_store_delivery_reassignment_router(db, current_user), prefix="/api")
    path = "/api/store-delivery/assignments/waiting"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic") as client:
        first = await client.get(path)
        assert first.status_code == 200, first.text
        a = first.json()
        assert a["actor_id"] == "staff"
        assert a["waiting_count"] == a["total"] == 12
        assert a["basis"] == "created_at"
        assert a["items"][0]["executed_at"] is None
        assert len(a["items"]) == 10 and a["total_pages"] == 2
        assert a["items"][0]["order_number"] == "1011"
        assert set(a["items"][0]) == {"order_number", "courier_name", "created_at", "executed_at"}
        second = (await client.get(path, params={"page": 2})).json()
        assert len(second["items"]) == 2
        assert not ({r["order_number"] for r in a["items"]} & {r["order_number"] for r in second["items"]})
        original_read = module._read
        async def no_history_on_count(collection, *args, **kwargs):
            assert collection.name != module.HISTORY, "Count must never read transition history"
            return await original_read(collection, *args, **kwargs)
        with monkeypatch.context() as mp:
            mp.setattr(module, "_read", no_history_on_count)
            badge = (await client.get(path, params={"count_only": True})).json()
        assert badge["waiting_count"] == a["waiting_count"] and badge["items"] == []
        assert (await client.get(path, headers={"X-Actor": "carrier-staff"})).status_code == 403
        foreign = (await client.get(path, headers={"X-Actor": "foreign"})).json()
        assert foreign["waiting_count"] == 1 and foreign["items"][0]["order_number"] == "2004"
        # An active assignment removes the row without a financial write.
        await db.store_delivery_assignments.insert_one({"user_id": "owner", "order_number": "1011", "active": True})
        b = (await client.get(path)).json()
        assert b["waiting_count"] == 11 and b["items"][0]["order_number"] == "1010"
        await db.store_delivery_assignments.update_one({"order_number": "1011"}, {"$set": {"active": False}})
        assert (await client.get(path, params={"count_only": True})).json()["waiting_count"] == 12
        await db.unified_orders.update_one({"order_number": "1011"}, {"$set": {
            "order_status": "cancelled", "order_status_slug": "cancelled", "raw_by_source.salla_direct.status": {"slug": "cancelled"}}})
        assert (await client.get(path, params={"count_only": True})).json()["waiting_count"] == 11
