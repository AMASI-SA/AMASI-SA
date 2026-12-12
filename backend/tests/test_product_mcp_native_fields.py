"""Native product contracts used by the ChatGPT product adapter.

Provider field names follow Salla's product/create-product.md schema.
These checks exercise the native workflow so a successful HTTP write cannot
be mistaken for a verified product when Salla ignored an intended field.
"""
from copy import deepcopy

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import product_control_center_routes as control
import product_creation_routes as creation
from tests.test_product_creation_workflow import DB, OWNER, endpoints


def hoodie(**changes):
    value = {
        "name": "هودي أماسي", "sku": "AMASI-HOODIE-279", "price": 279,
        "description": "هودي شتوي مع خيارات الإهداء", "product_type": "service",
        "weight": 0.5, "image_urls": ["https://cdn.example/hoodie.jpg"],
        "short_description": "هدية شتوية تختار مقاسها",
        "sale_price": 249, "sale_starts_at": "2026-12-15",
        "sale_ends_at": "2026-12-31", "visibility": "hidden",
        "seo": {"title": "هودي شتوي | أماسي", "description": "اختر مقاسك وتغليف هديتك"},
        "options": [
            {"name": "المقاس", "type": "choice", "required": True,
             "values": ["S", "M", "L", "XL", "XXL", "XXXL"]},
            {"name": "تغليف بكج هدية", "type": "choice", "values": ["بدون", "مع تغليف"],
             "value_prices": [0, 25]},
            {"name": "كرت إهداء", "type": "text"},
        ],
    }
    value.update(changes)
    return creation.ProductCreationDraftRequest(**value)


def remote_product(draft):
    sent = creation.build_salla_product_payload(draft)
    return {
        **sent, "id": 123, "type": draft["product_type"],
        "regular_price": {"amount": 279, "currency": "SAR"},
        "price": {"amount": 249, "currency": "SAR"},
        "sale_price": {"amount": 249, "currency": "SAR"},
        "promotion": {"sub_title": draft.get("short_description")},
        "metadata": deepcopy(draft.get("seo", {})),
    }


def test_complete_hoodie_payload_uses_documented_provider_fields():
    draft = creation.normalize_creation_input(hoodie())
    sent = creation.build_salla_product_payload(draft)
    assert sent["price"] == 279 and sent["weight"] == 0.5 and sent["weight_type"] == "kg"
    assert sent["status"] == "hidden"
    assert sent["subtitle"] == "هدية شتوية تختار مقاسها"
    assert sent["sale_price"] == 249
    assert sent["sale_start"] == "2026-12-15" and sent["sale_end"] == "2026-12-31"
    assert sent["metadata_title"] == "هودي شتوي | أماسي"
    assert sent["metadata_description"] == "اختر مقاسك وتغليف هديتك"
    assert [row["name"] for row in sent["options"][0]["values"]] == ["S", "M", "L", "XL", "XXL", "XXXL"]
    assert [row["price"] for row in sent["options"][1]["values"]] == [0, 25]
    assert not ({"short_description", "seo_title", "barcode", "quantity"} & sent.keys())


@pytest.mark.parametrize("changes", [
    {"sale_price": -1}, {"sale_price": 279}, {"sale_price": 300},
    {"sale_price": float("nan")}, {"sale_price": float("inf")},
    {"sale_ends_at": "2026-12-01"}, {"sale_starts_at": "2026-02-30"},
    {"sale_starts_at": "2026-12-15T12:00:00"},
    {"sale_price": None}, {"visibility": "deleted"},
    {"seo": {"keywords": "hoodie"}}, {"barcode": "not-a-GTIN"},
])
def test_invalid_metadata_fails_before_external_calls(changes):
    with pytest.raises((ValueError, ValidationError)):
        creation.normalize_creation_input(hoodie(**changes))


def test_timezone_aware_schedule_is_compared_as_instants():
    with pytest.raises(ValueError, match="sale_schedule_order"):
        creation.normalize_creation_input(hoodie(
            sale_starts_at="2026-12-15T23:00:00+03:00",
            sale_ends_at="2026-12-15T19:30:00Z",
        ))


def test_numeric_barcode_has_an_explicit_gtin_provider_mapping():
    draft = creation.normalize_creation_input(hoodie(product_type="product", barcode="6281234567890"))
    sent = creation.build_salla_product_payload(draft)
    assert sent["gtin"] == "6281234567890" and "barcode" not in sent


@pytest.mark.parametrize("field,changed", [
    ("name", "اسم قديم"), ("sku", "WRONG"), ("description", "قديم"),
    ("weight", 5), ("sale_price", {"amount": 240}),
    ("sale_start", "2026-12-16"), ("sale_end", "2026-12-30"),
    ("status", "sale"), ("metadata", {"title": "قديم", "description": "قديم"}),
])
def test_final_creation_readback_detects_ignored_requested_field(field, changed):
    draft = creation.normalize_creation_input(hoodie())
    remote = remote_product(draft)
    assert creation.creation_verification_errors(draft, remote, include_fields=True) == []
    remote[field] = changed
    assert creation.creation_verification_errors(draft, remote, include_fields=True)


def test_omitted_fields_and_legacy_option_preconditions_stay_compatible():
    draft = creation.normalize_creation_input(creation.ProductCreationDraftRequest(
        name="منتج", sku="LEGACY", price=100, product_type="service", weight=0.5,
    ))
    sent = creation.build_salla_product_payload(draft)
    assert not ({"subtitle", "sale_price", "sale_start", "sale_end", "metadata_title"} & sent.keys())
    assert creation.creation_verification_errors(draft, {"type": "service", "options": []}) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ignored", [None, "weight", "metadata_title", "subtitle"])
@pytest.mark.parametrize("with_condition", [False, True])
async def test_native_publish_keeps_hidden_and_reports_ignored_metadata(monkeypatch, ignored, with_condition):
    db = DB()
    await db.salla_integrations.insert_one({"user_id": OWNER["id"], "status": "connected", "scope": "products.read_write"})
    routes = endpoints(db)
    remote = None
    creates = 0
    product = hoodie()
    if with_condition:
        value = product.model_dump()
        value["options"][2]["condition"] = {"option_index": 1, "value": "مع تغليف"}
        product = creation.ProductCreationDraftRequest(**value)

    async def provider(db, merchant_id, method, path, **kwargs):
        nonlocal remote, creates
        assert merchant_id == OWNER["id"]
        sent = deepcopy(kwargs.get("json", {}))
        if path.startswith("/products/sku/"):
            return {"data": deepcopy(remote)}
        if method == "POST" and path == "/products":
            creates += 1
            remote = {**sent, "id": 123, "type": "service", "regular_price": 279}
            for index, option in enumerate(remote["options"]):
                option["id"] = 100 + index
                for value_index, value in enumerate(option.get("values", [])):
                    value["id"] = 1000 + index * 100 + value_index
            if ignored:
                remote.pop(ignored, None)
            return {"data": deepcopy(remote)}
        if method == "GET" and path == "/products/123":
            return {"data": deepcopy(remote)}
        if method == "POST" and path == "/products/quantities/bulk":
            remote["unlimited_quantity"] = True
            return {"success": True}
        if method == "POST" and path == "/products/123/status":
            assert sent["status"] == "hidden"
            remote["status"] = sent["status"]
            return {"data": deepcopy(remote)}
        if method == "PUT" and path == "/products/options/102":
            assert remote["status"] == "hidden"
            remote["options"][2].update(sent)
            return {"data": deepcopy(remote["options"][2])}
        raise AssertionError((method, path))

    async def save(*args, **kwargs):
        return {"mezan_product_id": "mpv2_123", "salla_product_id": "123"}

    monkeypatch.setattr(creation, "call_salla", provider)
    monkeypatch.setattr(creation, "_save_created_product", save)
    draft_id = (await routes["create_draft"](product, OWNER))["draft"]["id"]
    await routes["approve_draft"](draft_id, OWNER)
    result = await routes["publish_draft"](draft_id, {"confirmation": creation.PUBLISH_CONFIRMATION}, OWNER)
    assert result["verified"] is (ignored is None)
    assert result["draft"]["status"] == ("published" if ignored is None else "published_unverified")
    assert remote["status"] == "hidden" and creates == 1
    replay = await routes["publish_draft"](draft_id, {"confirmation": creation.PUBLISH_CONFIRMATION}, OWNER)
    assert replay["verified"] is (ignored is None) and creates == 1


@pytest.mark.asyncio
async def test_creation_draft_update_preserves_omitted_new_fields():
    db = DB()
    routes = endpoints(db)
    saved = (await routes["create_draft"](hoodie(), OWNER))["draft"]
    legacy_update = creation.ProductCreationDraftRequest(name="هودي باسم جديد", sku="AMASI-HOODIE-279", price=279)
    updated = (await routes["update_draft"](saved["id"], legacy_update, OWNER))["draft"]
    for key in ("short_description", "sale_price", "sale_starts_at", "sale_ends_at", "seo", "visibility"):
        assert updated[key] == saved[key]


@pytest.mark.parametrize("weight,unit,expected", [(0.5, "kg", 0.5), (500, "g", 0.5)])
def test_weight_edit_normalizes_to_kg_without_inventory_or_price_changes(weight, unit, expected):
    patch = control._clean_patch({"weight": weight, "weight_type": unit})
    assert patch == {"weight": expected, "weight_type": "kg"}
    sent, expected_prices = control._salla_payload_with_preserved_prices(patch, {"regular_price": 279, "sale_price": 249})
    assert sent == {"weight": 0.5, "weight_type": "kg", "price": 279, "sale_price": 249}
    assert expected_prices == {"price": 279, "sale_price": 249}
    assert control._clean_patch({"name": "هودي"}) == {"name": "هودي"}


@pytest.mark.parametrize("patch", [
    {"weight": 0}, {"weight": -1}, {"weight": float("nan")}, {"weight": float("inf")},
    {"weight": True}, {"weight": "500"}, {"weight_type": "g"},
    {"weight": 0.5, "weight_type": "ton"}, {"weight": None},
    {"weight": 0.5, "weight_type": []}, {"weight": 10 ** 400},
])
def test_invalid_weight_edit_fails_before_native_save(patch):
    with pytest.raises(HTTPException) as error:
        control._clean_patch(patch)
    assert error.value.status_code == 422


def test_control_content_payload_uses_verified_salla_aliases():
    sent = control._salla_payload({"short_description": "وصف قصير", "seo": {"title": "عنوان", "description": "وصف"}})
    assert sent == {"subtitle": "وصف قصير", "metadata_title": "عنوان", "metadata_description": "وصف"}


@pytest.mark.parametrize("seo", ["untyped", ["title"], {"keywords": ["unsupported"]}])
def test_control_rejects_unsupported_or_untyped_seo_before_publish(seo):
    with pytest.raises(HTTPException) as error:
        control._clean_patch({"seo": seo})
    assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_physical_additive_prices_are_identified_before_publish(monkeypatch):
    db = DB()
    routes = endpoints(db)
    async def forbidden(*args, **kwargs):
        raise AssertionError("An unsupported option price must not reach Salla")
    monkeypatch.setattr(creation, "call_salla", forbidden)
    draft = (await routes["create_draft"](hoodie(product_type="product"), OWNER))["draft"]
    preview = await routes["preview_draft"](draft["id"], OWNER)
    assert preview["validation"]["valid"] is False
    assert preview["validation"]["blockers"] == ["physical_option_prices_require_variant_workflow"]
    with pytest.raises(HTTPException) as error:
        await routes["approve_draft"](draft["id"], OWNER)
    assert error.value.detail["code"] == "product_creation_not_publishable"


@pytest.mark.asyncio
@pytest.mark.parametrize("ignored", [False, True])
async def test_native_weight_publish_verifies_provider_and_preserves_prices(monkeypatch, ignored):
    from mongomock_motor import AsyncMongoMockClient
    from product_sale_schedule_support import install_product_sale_schedule_support
    from product_category_publish_support import install_product_category_publish_support

    db = AsyncMongoMockClient()["native_product_fields"]
    await db[control.PRODUCTS].insert_one({"user_id": OWNER["id"], "mezan_product_id": "mpv2_123",
        "salla_product_id": "123", "price": 279, "sale_price": 249, "weight": 1, "weight_type": "kg"})
    remote = {"id": 123, "regular_price": 279, "price": 249, "sale_price": 249, "weight": 1, "weight_type": "kg"}
    calls = []

    async def provider(db, user_id, method, path, **kwargs):
        assert user_id == OWNER["id"]
        calls.append((method, path, deepcopy(kwargs)))
        if method == "GET":
            return {"data": deepcopy(remote)}
        assert method == "PUT" and path == "/products/123"
        sent = kwargs["json"]
        assert sent["price"] == 279 and sent["sale_price"] == 249
        assert "quantity" not in sent and "cost_price" not in sent
        if not ignored:
            remote.update(weight=sent["weight"], weight_type=sent["weight_type"])
        return {"data": deepcopy(remote)}

    monkeypatch.setattr(control, "call_salla", provider)
    install_product_sale_schedule_support()
    install_product_category_publish_support()
    routes = {route.endpoint.__name__: route.endpoint for route in control.make_product_control_center_router(db, lambda: OWNER).routes}
    saved = await routes["save_draft"]("123", {"changes": {"weight": 500, "weight_type": "g"}}, OWNER)
    draft_id = saved["draft"]["id"]
    await routes["approve_draft"]("123", draft_id, OWNER)
    if ignored:
        with pytest.raises(HTTPException) as error:
            await routes["publish_draft"]("123", draft_id, {"confirmation": "نشر التعديل إلى سلة"}, OWNER)
        assert error.value.detail == {"code": "salla_product_field_verification_failed", "fields": ["weight"]}
        assert await db[control.REVISIONS].count_documents({}) == 0
        assert (await db[control.PRODUCTS].find_one({"salla_product_id": "123"}))["weight"] == 1
    else:
        result = await routes["publish_draft"]("123", draft_id, {"confirmation": "نشر التعديل إلى سلة"}, OWNER)
        assert result["ok"] is True
        assert (await db[control.PRODUCTS].find_one({"salla_product_id": "123"}))["weight"] == 0.5
    assert [method for method, _, _ in calls] == ["GET", "PUT", "GET"]
