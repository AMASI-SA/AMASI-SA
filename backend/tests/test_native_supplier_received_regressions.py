"""Exercise native supplier reads with the production identity/route guards installed."""
import asyncio

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from mongomock import MongoClient
from mongomock_motor import AsyncMongoMockClient

from component_category_policy import COMPONENT_CATEGORIES
from mezan_supplier_management_routes import MEZAN_SUPPLIERS_V2, make_mezan_supplier_management_router
from mobile_app_request_context import mobile_app_request_user
from mobile_employee_monitoring_workspace_routes import make_mobile_employee_monitoring_workspace_router
from preparation_supplier_dispatch import PIECES, make_preparation_supplier_dispatch_router
from product_option_cost_routes import RESOURCES
from supplier_mobile_routes import make_supplier_mobile_router


@pytest.fixture
def native_catalog():
    mongo = MongoClient()
    raw = mongo.native_supplier_received_regressions
    db = AsyncMongoMockClient(mock_mongo_client=mongo).native_supplier_received_regressions
    actors = {
        "owner": {"id": "owner", "role": "owner", "name": "Owner"},
        "staff": {"id": "staff", "role": "viewer", "created_by": "owner"},
        "foreign": {"id": "foreign", "role": "viewer", "created_by": "other"},
        "driver": {"id": "driver", "role": "store_driver", "created_by": "owner"},
    }
    raw.users.insert_many(list(actors.values()) + [{"id": "other", "role": "owner"}])
    raw.mezan_mobile_app_access_v1.insert_many([
        {"owner_user_id": owner, "user_id": actor, "enabled": True,
         "permissions": ["app.page.suppliers", "app.page.my_products"]}
        for owner, actor in (("owner", "staff"), ("other", "foreign"))
    ])
    raw.mezan_employees_v2.insert_one({
        "id": "employee-record", "user_id": "owner", "account_user_id": "staff",
        "display_name": "Synthetic employee", "status": "active",
    })
    raw[COMPONENT_CATEGORIES].insert_many([
        {"id": "clothes", "user_id": "owner", "name": "ملابس"},
        {"id": "plated", "user_id": "owner", "name": "مطليات"},
        {"id": "inactive", "user_id": "owner", "name": "موقوف", "status": "inactive"},
        {"id": "private", "user_id": "other", "name": "خاص"},
    ])
    raw[RESOURCES].insert_one({"id": "embroidery", "user_id": "owner", "name": "تطريز",
                              "kind": "service", "category_ids": ["clothes"]})

    async def current_user(request: Request):
        actor = {**actors[request.headers.get("X-Actor", "staff")], "_session_client": "amasi_mobile"}
        return await mobile_app_request_user(db, actor, path=request.url.path, method=request.method)

    app = FastAPI()
    app.include_router(make_mezan_supplier_management_router(db, current_user), prefix="/api")
    app.include_router(make_supplier_mobile_router(db, current_user), prefix="/api/reports/suppliers")
    app.include_router(make_preparation_supplier_dispatch_router(db, current_user), prefix="/api")
    app.include_router(make_mobile_employee_monitoring_workspace_router(db, current_user), prefix="/api")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, raw, db, actors
    mongo.close()


def test_employee_can_load_owned_categories_then_create_category_only_supplier(native_catalog):
    client, raw, _, _ = native_catalog
    response = client.get("/api/suppliers-v2/workspace")
    assert response.status_code == 200, response.text
    catalog = response.json()
    assert {row["id"] for row in catalog["categories"]} == {"clothes", "plated"}
    assert [row["id"] for row in catalog["services"]] == ["embroidery"]
    assert catalog["rules"]["service_required"] is False
    response = client.post("/api/reports/suppliers/mobile", json={
        "company_name": "Synthetic supplier", "contact_person": "Contact", "phone": "123",
        "category_ids": ["clothes"], "service_ids": [],
    })
    assert response.status_code == 201, response.text
    saved = raw[MEZAN_SUPPLIERS_V2].find_one({"company_name": "Synthetic supplier"})
    assert saved["user_id"] == "owner"
    assert saved["category_ids"] == ["clothes"]
    assert saved["service_ids"] == []


def test_catalog_remains_tenant_scoped_and_respects_revocation(native_catalog):
    client, raw, _, _ = native_catalog
    response = client.get("/api/suppliers-v2/workspace", headers={"X-Actor": "foreign"})
    assert response.status_code == 200, response.text
    assert [row["id"] for row in response.json()["categories"]] == ["private"]
    raw.mezan_mobile_app_access_v1.update_one({"user_id": "staff"}, {"$set": {"enabled": False}})
    assert client.get("/api/suppliers-v2/workspace").status_code == 403
    assert client.get("/api/suppliers-v2/workspace", headers={"X-Actor": "driver"}).status_code == 403


@pytest.mark.parametrize("path,method", [
    ("/api/suppliers-v2/workspace", "POST"),
    ("/api/suppliers-v2/workspace/private", "GET"),
    ("/api/suppliers-v2/financials", "GET"),
    ("/api/suppliers-v2/payment-workspace", "GET"),
    ("/api/suppliers-v2/supplier/payments", "POST"),
])
def test_catalog_read_does_not_authorize_other_supplier_routes(native_catalog, path, method):
    _, _, db, actors = native_catalog
    with pytest.raises(HTTPException) as caught:
        asyncio.run(mobile_app_request_user(db, {**actors["staff"], "_session_client": "amasi_mobile"},
                                           path=path, method=method))
    assert caught.value.status_code == 403


def test_catalog_requires_suppliers_page_permission(native_catalog):
    client, raw, _, _ = native_catalog
    raw.mezan_mobile_app_access_v1.update_one({"user_id": "staff"},
                                             {"$set": {"permissions": ["app.page.my_products"]}})
    assert client.get("/api/suppliers-v2/workspace").status_code == 403


def test_regular_native_workspace_accepts_explicit_false_and_keeps_route_guard(native_catalog):
    client, _, _, _ = native_catalog
    response = client.get("/api/supplier-dispatch-v1/workspace?limit=100&grain=piece")
    assert response.status_code == 200, response.text
    assert response.json()["employee_id"] == "staff"
    assert response.json()["files"] == []
    assert response.json()["route_status_enforced"] is True


def test_received_native_and_monitoring_lists_match_without_truncation_or_writes(native_catalog):
    client, raw, _, _ = native_catalog
    def source(number, status):
        return {"user_id": "owner", "order_number": number, "order_status": status,
                "raw_by_source": {"salla_direct": {"id": number, "reference_id": number,
                                                   "status": {"slug": status, "name": status}}}}
    raw.unified_orders.insert_many([source("1001", "in_progress"), source("1002", "reviewed"),
                                   source("1003", "completed"), source("1004", "under_review")])
    base = {"user_id": "owner", "responsible_employee_id": "staff", "status": "received",
            "supplier_dispatch_status": "received", "received_at": "2026-12-18T10:00:00Z",
            "order_number": "1001", "order_item_id": "item", "unit_index": 1,
            "product_name": "Synthetic", "experiment_archived_at": None}
    variants = [{"piece_id": f"live-{i}"} for i in range(104)] + [
        {"piece_id": "partial", "order_number": "1002", "experiment_archived_at": "",
         "status": "in_progress", "supplier_dispatch_status": "partial_received", "received_at": None,
         "supplier_receiving_history": [{"invoice_id": "synthetic-invoice", "received_at": base["received_at"]}]},
        {"piece_id": "handed", "branch_handoff_at": base["received_at"]},
        {"piece_id": "ready", "assembly_status": "ready"},
        {"piece_id": "cancelled", "status": "cancelled"},
        {"piece_id": "completed-order", "order_number": "1003"},
        {"piece_id": "pre-review-order", "order_number": "1004"},
        {"piece_id": "other-employee", "responsible_employee_id": "someone-else"},
        {"piece_id": "other-tenant", "user_id": "other"},
    ]
    raw[PIECES].insert_many([{**base, **row, "batch_id": "batch-" + row["piece_id"],
                             "file_number": "PF-" + row["piece_id"]} for row in variants])
    before = list(raw[PIECES].find({}).sort("piece_id", 1))
    response = client.get("/api/supplier-dispatch-v1/workspace?limit=100&grain=piece&received_only=true")
    assert response.status_code == 200, response.text
    native = response.json()
    response = client.get("/api/mobile/operations-monitoring/preparation/employee-record/workspace?received_only=true",
                          headers={"X-Actor": "owner"})
    assert response.status_code == 200, response.text
    monitored = response.json()["workspace"]
    expected = {f"live-{i}" for i in range(104)} | {"partial"}
    for workspace in (native, monitored):
        rows = [row for file in workspace["files"] for row in file["products"]]
        assert {row["piece_id"] for row in rows} == expected
        assert len(rows) == 105
        assert all(row["quantity"] == row["supplier_received_quantity"] == 1 for row in rows)
        assert workspace["received_stage_contract_version"] == 1
        assert workspace["summary"]["supplier_received_pieces_awaiting_handoff"] == 105
        assert workspace["summary"]["supplier_received_orders_awaiting_handoff"] == 2
    assert list(raw[PIECES].find({}).sort("piece_id", 1)) == before
    assert raw.mezan_preparation_route_events_v1.count_documents({}) == 0
    raw[PIECES].update_one({"piece_id": "live-0"}, {"$set": {"assembly_status": "ready"}})
    response = client.get("/api/supplier-dispatch-v1/workspace?grain=piece&received_only=true")
    assert response.status_code == 200, response.text
    assert response.json()["summary"]["supplier_received_pieces_awaiting_handoff"] == 104
