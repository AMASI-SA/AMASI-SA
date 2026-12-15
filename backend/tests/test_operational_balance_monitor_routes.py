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
        for key, direction in reversed(keys):
            self.rows.sort(key=lambda row: row.get(key, ""), reverse=direction < 0)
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
    def find(self, query, projection, **kwargs):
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


def app_with_data(monkeypatch, *, native_audits=()):
    import types
    async def visible_read(request, fn):
        return await fn()
    monkeypatch.setattr(routes, "run_visible_report_read", visible_read)

    from operational_monitor_snapshot_publisher import normalize
    proof = {
        "owner_id": "owner-1", "category": "refund_sources",
        "source_complete": False, "effects_complete": False,
        "source_available": True, "source_digest": "a" * 64,
        "effects_digest": "b" * 64,
        "observed_at": "2026-12-13T00:01:00+00:00",
    }
    own = normalize(proof, [{
        "reference": "123", "source_id": "o123",
        "reason_code": "refund_payout_account_missing",
        "reason_label": "Unspecified refund payout account",
        "status": "awaiting_account_source", "refund_scope": "partial",
        "amount": "80.00", "currency": "SAR",
    }])
    foreign = normalize({**proof, "owner_id": "owner-2"}, [{
        "reference": "private", "source_id": "private",
        "reason_code": "private-review", "status": "not_posted", "amount": "999.00",
    }])
    own["rows"][0].update(customer_name="PRIVATE CUSTOMER", customer_phone="0551234567")
    headers = Collection([own["header"], foreign["header"]])
    items = Collection(own["rows"] + foreign["rows"])
    from operational_monitor_native_salla_audit_store import COLLECTION as SOURCE_AUDITS
    db={HEADERS:headers,ITEMS:items,SOURCE_AUDITS:Collection(list(native_audits))}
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


def test_http_continuation_requires_matching_generation_and_invalid_input_reads_nothing(monkeypatch):
    api, context, headers, items = app_with_data(monkeypatch)
    base = "/operational-balances/workspace/monitoring/refund_sources"
    first = api.get(base).json()
    assert first["coverage"] == "partial" and first["items"]
    items.read_queries.clear()
    missing = api.get(base, params={"offset": 1}).json()
    assert missing["coverage"] == "generation_required" and missing["count"] is None
    assert not items.read_queries
    changed = api.get(base, params={"offset": 1, "generation": "f" * 64}).json()
    assert changed["coverage"] == "generation_changed" and changed["items"] == []
    assert not items.read_queries
    headers.read_queries.clear()
    for invalid in ("invalid", "A" * 64, "a" * 63, "a" * 64 + "\n"):
        assert api.get(base, params={"offset": 1, "generation": invalid}).status_code == 422
    assert not headers.read_queries and not items.read_queries
    pinned = api.get(base, params={"generation": first["generation"]}).json()
    assert pinned["items"] == first["items"] and pinned["coverage"] == "partial"


def test_owner_can_view_only_saved_original_salla_source_gaps_and_never_create_accounting_entry(monkeypatch):
    from operational_monitor_native_salla_audit_store import (
        SOURCE, make_audit_document,
    )
    saved = {
        "enabled": True, "category": "orders", "coverage": "partial",
        "count": None, "observed_count": 1,
        "source_reads_performed": True, "financial_posting_performed": False,
        "financial_effects_checked": False,
        "source_full_inventory_verified": False,
        "date_windows_checked": 1, "pages_checked": 1,
        "from_date": "2026-12-12", "to_date": "2026-12-12",
        "provenance": SOURCE,
        "findings": [{
            "source_id": "salla-source:123", "reference": "451",
            "source_type": "native_salla_order_list", "currency": None,
            "status": "needs_review",
            "reason_code": "salla_order_absent_from_mezan_source",
            "reason_label": "PRIVATE CUSTOMER SECRET",
        }],
    }
    audit = make_audit_document(
        saved, owner_id="owner-1", observed_at="2026-12-13T16:00:00+03:00")
    api, current, headers, items = app_with_data(
        monkeypatch, native_audits=[audit])
    response = api.get(
        "/operational-balances/workspace/monitoring/orders/native-salla-gaps")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["category"] == "orders"
    assert body["origin"] == "original_salla_source"
    assert body["coverage"] == "partial"
    assert body["count"] is None
    assert body["observed_count"] == 1
    assert body["items"][0]["reference"] == "451"
    assert body["items"][0]["status"] == "needs_review"
    assert body["financial_effects_checked"] is False
    assert body["financial_posting_performed"] is False
    assert "PRIVATE CUSTOMER SECRET" not in response.text
    assert headers.read_queries == [] and items.read_queries == []


def test_nonowner_cannot_read_native_salla_source_audit_even_if_recorded(monkeypatch):
    api, current, headers, items = app_with_data(monkeypatch)
    current.update(id="staff", role="accountant")
    response = api.get(
        "/operational-balances/workspace/monitoring/orders/native-salla-gaps")
    assert response.status_code == 403
    assert not headers.read_queries and not items.read_queries
    assert api.post(
        "/operational-balances/workspace/monitoring/orders/native-salla-gaps"
    ).status_code == 405


def test_managed_page_policy_only_allows_exact_receipt_preview_get():
    """The managed browser policy must not block the owner preview, or open writes."""
    import pytest
    from fastapi import HTTPException
    from operational_web_page_policy import API, enforce_operational_web_pages

    managed = {"balances.home": "read"}
    preview = API + "/workspace/monitoring/settlements/receipt-preview"
    assert enforce_operational_web_pages(managed, preview, "GET") is None

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(HTTPException) as rejected:
            enforce_operational_web_pages(managed, preview, method)
        assert rejected.value.status_code == 403

    for unknown in (
        preview + "/delete", preview + "/admin",
        API + "/workspace/monitoring/settlements/receipt-preview-all",
        API + "/workspace/monitoring/settlements/other-source",
    ):
        with pytest.raises(HTTPException) as rejected:
            enforce_operational_web_pages(managed, unknown, "GET")
        assert rejected.value.status_code == 403
