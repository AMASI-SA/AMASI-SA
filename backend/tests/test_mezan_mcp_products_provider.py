"""Typed provider operations exercise the actual adapter, with HTTP only faked."""
import copy

import pytest
import pytest_asyncio
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError

from mezan_mcp.products_provider_contract import validate_operation
from mezan_mcp import products_provider as provider
from salla_integration.service import SallaError


OWNER = {"id": "owner", "role": "owner"}


@pytest.mark.parametrize("changes", [{"stock_quantity": 1}, {"cost_price": 2}, {"weight": float("nan")}, {}, {"price": True}, {"sale_price": None}])
def test_variant_contract_rejects_inventory_accounting_and_invalid_changes(changes):
    with pytest.raises(ValidationError):
        validate_operation({"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": changes})


class FakeSalla:
    def __init__(self):
        self.calls = []
        self.product = {"id": 100, "type": "product", "name": "هودي", "price": {"amount": 279},
                        "options": [{"id": 300, "name": "المقاس", "required": True,
                                     "display_type": "text", "visibility": "always",
                                     "values": [{"id": 301, "name": "S"}, {"id": 302, "name": "M"}]}],
                        "skus": [{"id": 200, "sku": "HOODIE-S", "price": {"amount": 279},
                                  "sale_price": {"amount": 0}, "weight": 0.5, "weight_type": "kg",
                                  "related_option_values": [301]}]}
        self.offers = {}
        self.ignored = set()
        self.timeout = False
        self.missing_created_id = False

    async def __call__(self, db, user_id, method, path, **kwargs):
        assert user_id == "owner"
        self.calls.append((method, path, copy.deepcopy(kwargs)))
        if method == "GET":
            if path == "/products/100":
                return {"data": copy.deepcopy(self.product)}
            if path == "/products/100/variants":
                return {"data": copy.deepcopy(self.product["skus"]), "pagination": {"totalPages": 1}}
            if path.startswith("/products/options/"):
                rows = [row for row in self.product["options"] if str(row["id"]) == path.rsplit("/", 1)[-1]]
                if rows:
                    return {"data": copy.deepcopy(rows[0])}
            if path.startswith("/products/variants/"):
                rows = [row for row in self.product["skus"] if str(row["id"]) == path.rsplit("/", 1)[-1]]
                if rows:
                    return {"data": copy.deepcopy(rows[0])}
            if path.startswith("/specialoffers/") and path.rsplit("/", 1)[-1] in self.offers:
                return {"data": copy.deepcopy(self.offers[path.rsplit("/", 1)[-1]])}
            raise SallaError("missing", status_code=404)
        if self.timeout:
            raise TimeoutError("provider outcome unknown")
        payload = copy.deepcopy(kwargs.get("json") or {})
        payload = {key: value for key, value in payload.items() if key not in self.ignored}
        if method == "PUT" and path == "/products/variants/200":
            self.product["skus"][0].update(payload)
            return {"data": copy.deepcopy(self.product["skus"][0])}
        if method == "PUT" and path == "/products/options/300":
            self.product["options"][0].update(payload)
            return {"data": copy.deepcopy(self.product["options"][0])}
        if method == "POST" and path == "/products/100/options":
            row = {"id": 400, **payload}
            self.product["options"].append(row)
            return {"data": row}
        if method == "DELETE" and path == "/products/options/300":
            self.product["options"] = []
            return {"success": True}
        if method == "POST" and path == "/specialoffers":
            self.offers["600"] = {"id": 600, "status": "inactive", **payload}
            if self.missing_created_id:
                return {"success": True, "data": {"message": "created"}}
            return {"data": self.offers["600"]}
        if method == "PUT" and path == "/specialoffers/600/status":
            self.offers["600"].update(payload)
            return {"success": True}
        if method == "PUT" and path == "/specialoffers/600":
            self.offers["600"].update(payload)
            return {"data": self.offers["600"]}
        raise AssertionError((method, path))


@pytest_asyncio.fixture
async def h(monkeypatch):
    db = AsyncMongoMockClient()["test_products_provider"]
    await db.mezan_products_v2.insert_one({"user_id": "owner", "salla_product_id": "100", "mezan_product_id": "mpv2_100"})
    await db.salla_integrations.insert_one({"user_id": "owner", "status": "connected", "scope": "products.read_write specialoffers.read_write"})
    fake = FakeSalla()
    monkeypatch.setattr(provider, "call_salla", fake)
    return db, fake


@pytest.mark.asyncio
async def test_variant_update_validates_parent_and_reads_back_weight_price(h):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "variant_update", "product_id": "mpv2_100", "variant_id": "200", "changes": {"price": 299, "weight": 0.7}})
    assert plan["resource_key"] == "product:100"
    assert all(method == "GET" for method, _, _ in fake.calls)
    result = await provider.execute(db, OWNER, plan)
    assert result["provider_id"] == "200"
    check = await provider.readback(db, OWNER, plan, result)
    assert check["verified"] and not check["mismatches"]
    assert check["resource"]["weight"] == 0.7
    assert len([c for c in fake.calls if c[0] != "GET"]) == 1


@pytest.mark.asyncio
async def test_variant_wrong_parent_and_revoked_scope_never_mutate(h):
    db, fake = h
    with pytest.raises(HTTPException):
        await provider.prepare(db, OWNER, {"kind": "variant_update", "product_id": "100", "variant_id": "999", "changes": {"price": 299}})
    plan = await provider.prepare(db, OWNER, {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"price": 299}})
    await db.salla_integrations.update_one({}, {"$set": {"scope": "products.read"}})
    with pytest.raises(HTTPException):
        await provider.execute(db, OWNER, plan)
    assert all(method == "GET" for method, _, _ in fake.calls)


@pytest.mark.asyncio
async def test_ignored_fields_and_stale_plan_not_reported_success(h):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"weight": 0.7}})
    fake.product["skus"][0]["price"] = {"amount": 280}
    with pytest.raises(HTTPException) as exc:
        await provider.execute(db, OWNER, plan)
    assert exc.value.detail["code"] == "products_mcp_provider_state_changed"
    plan = await provider.prepare(db, OWNER, plan["operation"])
    fake.ignored.add("weight")
    result = await provider.execute(db, OWNER, plan)
    check = await provider.readback(db, OWNER, plan, result)
    assert not check["verified"] and "weight" in check["mismatches"]


@pytest.mark.asyncio
async def test_options_validate_condition_parent_and_physical_variant_pricing(h):
    db, fake = h
    bad = {"kind": "option_create", "product_id": "100", "option": {"name": "هدية", "values": [{"name": "نعم", "price": 25}]}}
    with pytest.raises(HTTPException):
        await provider.prepare(db, OWNER, bad)
    conditional = {"kind": "option_create", "product_id": "100", "option": {"name": "هدية", "values": [{"name": "نعم"}], "visibility": "on_condition", "visibility_condition_type": "=", "visibility_condition_option": "300", "visibility_condition_value": "999"}}
    with pytest.raises(HTTPException):
        await provider.prepare(db, OWNER, conditional)
    assert all(method == "GET" for method, _, _ in fake.calls)


@pytest.mark.asyncio
async def test_option_create_and_delete_readback(h):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "option_create", "product_id": "100", "option": {"name": "التغليف", "required": False, "values": [{"name": "بدون"}, {"name": "بكج هدية"}]}})
    result = await provider.execute(db, OWNER, plan)
    assert (await provider.readback(db, OWNER, plan, result))["verified"]
    plan = await provider.prepare(db, OWNER, {"kind": "option_delete", "product_id": "100", "option_id": "300"})
    result = await provider.execute(db, OWNER, plan)
    assert (await provider.readback(db, OWNER, plan, result))["verified"]


@pytest.mark.asyncio
async def test_acknowledged_option_delete_checks_current_product_membership(h, monkeypatch):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "option_delete", "product_id": "100", "option_id": "300"})
    deleted_option = copy.deepcopy(fake.product["options"][0])
    result = await provider.execute(db, OWNER, plan)

    async def transport(db_arg, owner_id, method, path, **kwargs):
        if method == "GET" and path == "/products/options/300":
            return {"data": deleted_option}
        return await fake(db_arg, owner_id, method, path, **kwargs)

    monkeypatch.setattr(provider, "call_salla", transport)
    assert (await provider.readback(db, OWNER, plan, result))["verified"]
    assert not (await provider.readback(db, OWNER, plan))["verified"]
    fake.product["options"].append(deleted_option)
    assert not (await provider.readback(db, OWNER, plan, result))["verified"]


def offer():
    return {"name": "هدية مع قطعتين", "start_date": "2026-12-12", "expiry_date": "2026-12-31",
            "buy": {"quantity": 2, "products": [100]},
            "get": {"quantity": 1, "products": [100], "discount_amount": 100}}


@pytest.mark.asyncio
async def test_offer_create_requires_own_products_and_specialoffers_scope(h):
    db, fake = h
    bad = offer()
    bad["get"]["products"] = [999]
    with pytest.raises(HTTPException):
        await provider.prepare(db, OWNER, {"kind": "offer_create", "offer": bad})
    await db.salla_integrations.update_one({}, {"$set": {"scope": "products.read_write"}})
    with pytest.raises(HTTPException):
        await provider.prepare(db, OWNER, {"kind": "offer_create", "offer": offer()})
    assert all(method == "GET" for method, _, _ in fake.calls)


@pytest.mark.asyncio
async def test_offer_create_then_status_and_ambiguous_outcome(h):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "offer_create", "offer": offer()})
    result = await provider.execute(db, OWNER, plan)
    assert result["provider_id"] == "600"
    check = await provider.readback(db, OWNER, plan, result)
    assert check["verified"]
    plan = await provider.prepare(db, OWNER, {"kind": "offer_status", "offer_id": "600", "status": "active"})
    result = await provider.execute(db, OWNER, plan)
    assert (await provider.readback(db, OWNER, plan, result))["verified"]
    plan = await provider.prepare(db, OWNER, {"kind": "offer_create", "offer": offer()})
    fake.timeout = True
    with pytest.raises(TimeoutError):
        await provider.execute(db, OWNER, plan)
    calls = len(fake.calls)
    check = await provider.readback(db, OWNER, plan)
    assert not check["verified"] and check["status"] == "unknown"
    assert len(fake.calls) == calls


@pytest.mark.asyncio
async def test_accepted_create_without_id_stays_unknown_without_name_lookup(h):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "offer_create", "offer": offer()})
    fake.missing_created_id = True
    with pytest.raises(HTTPException) as exc:
        await provider.execute(db, OWNER, plan)
    assert exc.value.detail["code"] == "products_mcp_provider_create_outcome_unknown"
    assert "600" in fake.offers
    calls = copy.deepcopy(fake.calls)
    assert (await provider.readback(db, OWNER, plan))["status"] == "unknown"
    assert fake.calls == calls
    assert len([call for call in calls if call[0] != "GET"]) == 1


@pytest.mark.asyncio
async def test_product_id_cannot_cross_local_tenant_boundary(h):
    db, fake = h
    await db.mezan_products_v2.update_one({}, {"$set": {"user_id": "another_owner"}})
    with pytest.raises(HTTPException) as exc:
        await provider.prepare(db, OWNER, {"kind": "option_delete", "product_id": "100", "option_id": "300"})
    assert exc.value.status_code == 404
    assert fake.calls == []


@pytest.mark.asyncio
async def test_option_images_require_parent_image_ids_and_colors_allow_short_hex(h):
    db, fake = h
    valid = {"kind": "option_create", "product_id": "100", "option": {
        "name": "لون", "display_type": "color", "values": [{"name": "أسود", "display_value": "#000"}]}}
    await provider.prepare(db, OWNER, valid)
    valid["option"]["display_type"] = "image"
    valid["option"]["values"][0]["display_value"] = "500"
    with pytest.raises(HTTPException) as exc:
        await provider.prepare(db, OWNER, valid)
    assert exc.value.detail["code"] == "products_mcp_provider_option_image_not_in_product"
    fake.product["images"] = [{"id": 500, "url": "https://cdn.salla.sa/product-image.jpg"}]
    await provider.prepare(db, OWNER, valid)
    fake.product["options"][0]["display_type"] = "image"
    with pytest.raises(HTTPException):
        await provider.prepare(db, OWNER, {"kind": "option_update", "product_id": "100", "option_id": "300",
                                         "changes": {"values": [{"name": "غير تابع", "display_value": "999"}]}})
    assert all(call[0] == "GET" for call in fake.calls)


@pytest.mark.asyncio
async def test_readonly_reconciliation_does_not_need_write_scope(h):
    db, fake = h
    plan = await provider.prepare(db, OWNER, {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"weight": 0.8}})
    result = await provider.execute(db, OWNER, plan)
    await db.salla_integrations.update_one({}, {"$set": {"scope": "products.read"}})
    calls = len(fake.calls)
    assert (await provider.readback(db, OWNER, plan, result))["verified"]
    assert all(call[0] == "GET" for call in fake.calls[calls:])
