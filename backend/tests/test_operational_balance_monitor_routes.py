"""Real ASGI security contract for read-only operational monitoring routes.

Exercise the current FastAPI dependency, not a handler stub: only the actual
owner's web session can read saved monitoring data. This route cannot post any
financial or source mutation. All data is synthetic.
"""
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

import operational_monitoring_routes as routes
from operational_monitor_read_model import HEADERS, ITEMS, SCHEMA


class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def limit(self, size):
        self.rows = self.rows[:size]
        return self
    def sort(self, keys):
        return self
    def skip(self, offset):
        self.rows = self.rows[offset:]
        return self
    async def to_list(self, size):
        return self.rows[:size]


class Collection:
    def __init__(self, items):
        self.items = items
        self.read_queries = []
    def find(self, query, projection):
        self.read_queries.append(query)
        values = [v for v in self.items if v.get("owner_id") == query.get("owner_id")
                  and v.get("schema") == query.get("schema")
                  and (not isinstance(query.get("category"), str)
                       or v.get("category") == query.get("category"))]
        return Cursor(values)
    async def find_one(self, query, projection):
        self.read_queries.append(query)
        return next((dict(v) for v in self.items if
                     all(v.get(k) == q for k,q in query.items())), None)
    def __getattr__(self, key):
        if key.startswith(("insert", "update", "replace", "delete", "bulk")):
            raise AssertionError("monitor request must not issue a write")
        raise AttributeError(key)


def app_with_data(monkeypatch):
    import types
    async def visible_read(request, fn):
        return await fn()
    monkeypatch.setattr(routes, "run_visible_report_read", visible_read)

    headers = Collection([{
        "owner_id": "owner-1", "schema": SCHEMA, "category": "refund_sources",
        "generation": "a"*64, "coverage": "partial", "count": 1,
        "scanned_at": "2026-12-13T00:01:00+00:00",
    }, {
        "owner_id": "owner-2", "schema": SCHEMA, "category": "refund_sources",
        "generation": "b"*64, "coverage": "complete", "count": 999,
        "scanned_at": "2026-12-13T00:01:00+00:00",
    }])
    items = Collection([{
        "owner_id": "owner-1", "schema": SCHEMA, "category": "refund_sources",
        "generation": "a"*64, "reference": "123", "source_id": "o123",
        "reason_code": "refund_payout_account_missing",
        "reason_label": "الحساب الذي خرج منه الاسترجاع غير محدد",
        "status": "awaiting_account_source",
        "refund_scope": "partial", "amount": "80.00", "currency": "SAR",
        "customer_name": "PRIVATE CUSTOMER", "customer_phone": "0551234567",
    }, {
        "owner_id": "owner-2", "schema": SCHEMA, "category": "refund_sources",
        "generation": "b"*64, "reference": "private", "source_id": "private",
        "status": "not_posted", "amount": "999.00",
    }])
    db={HEADERS:headers,ITEMS:items}
    async def current_user():
        return {"id": current["id"], "role": current["role"], "source": current["source"]}
    async def scope(db_, actor, permission):
        assert permission == "workspace"
        return ({"id": actor["id"], "role": actor["role"]},
                "owner-1" if actor["id"] in {"owner-1", "staff"} else actor["id"],
                actor["source"])
    app=FastAPI()
    router=APIRouter(prefix="/operational-balances")
    routes.attach_monitoring_routes(router,db,current_user,scope)
    app.include_router(router)
    current = {"id":"owner-1","role":"owner","source":"mezan2"}
    return TestClient(app), current, headers, items


def test_owner_sees_only_owned_saved_projection_and_no_pii(monkeypatch):
    api, context, headers, items = app_with_data(monkeypatch)
    response = api.get("/operational-balances/workspace/monitoring")
    assert response.status_code == 200
    assert response.headers.get("cache-control") == "no-store"
    categories=response.json()["categories"]
    refund=next(row for row in categories if row["category"]=="refund_sources")
    assert refund["count"] is None and refund["coverage"] == "partial"
    page=api.get("/operational-balances/workspace/monitoring/refund_sources")
    assert page.status_code == 200
    assert page.headers.get("cache-control") == "no-store"
    body=page.json()
    assert body["items"][0]["amount"] == "80.00"
    assert body["items"][0]["status"] == "awaiting_account_source"
    assert "PRIVATE CUSTOMER" not in page.text
    assert "0551234567" not in page.text
    assert "999.00" not in page.text
    assert all(query["owner_id"] == "owner-1" for query in items.read_queries)
    assert all(query["owner_id"] == "owner-1" for query in headers.read_queries)


def test_non_owner_and_mobile_context_are_denied_before_saved_data_read(monkeypatch):
    api, context, headers, items = app_with_data(monkeypatch)
    context.update(id="staff",role="accountant")
    response = api.get("/operational-balances/workspace/monitoring")
    assert response.status_code == 403
    assert not headers.read_queries
    context.update(id="owner-1",role="owner",source="employee_app")
    assert api.get("/operational-balances/workspace/monitoring/refund_sources").status_code == 403
    assert not items.read_queries


def test_unknown_category_404_and_posting_post_denied(monkeypatch):
    api, context, headers, items = app_with_data(monkeypatch)
    assert api.get("/operational-balances/workspace/monitoring/secret").status_code == 404
    assert api.post("/operational-balances/workspace/monitoring").status_code == 405
    assert api.get("/operational-balances/workspace/monitoring/refund_sources?limit=1000").status_code == 422
    assert not items.read_queries
