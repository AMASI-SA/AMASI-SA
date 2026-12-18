"""Advertising search must find exact commerce identities in a large catalogue."""
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI
from mongomock_motor import AsyncMongoMockClient

from campaign_product_catalog import get_snapchat_ad_products
from product_v2_routes import PRODUCTS, make_product_v2_router


def product(**changes):
    return {"user_id": "owner", "salla_product_id": "1632717766", "mezan_product_id": "mpv2_1632717766",
        "name": "سلسال وردة ولؤلؤة من أماسي", "sku": "100", "status": "active", "product_type": "service",
        "quantity": None, "unlimited_quantity": True, "price": 82.41, "currency": "SAR",
        "main_image": "https://cdn.example/product.jpg", "raw_salla": {"id": 1632717766,
            "urls": {"product": "https://amasi-sa.com/ar/p1632717766"}}, **changes}


@pytest.mark.asyncio
async def test_exact_sku_precedes_more_than_a_page_of_partial_matches():
    db = AsyncMongoMockClient().test
    partial = [product(salla_product_id=str(100000 + i), mezan_product_id=f"mpv2_{100000 + i}",
        name=f"AAA {i:02d}", sku=f"100-{i:02d}", product_type="product", quantity=5, unlimited_quantity=False)
        for i in range(45)]
    await db[PRODUCTS].insert_many([*partial, product(), product(user_id="another-owner")])
    # This is the former UI query: the exact product is absent from its first page.
    legacy = await db[PRODUCTS].find({"user_id": "owner", "sku": {"$regex": "100"}}).sort("name", 1).limit(30).to_list(30)
    assert "1632717766" not in [row["salla_product_id"] for row in legacy]
    first = await get_snapchat_ad_products(db, "owner", "100", 30)
    assert first["items"][0]["salla_product_id"] == "1632717766"
    assert first["items"][0]["stock_available"] is True
    assert first["items"][0]["made_to_order"] is True
    assert first["items"][0]["destination_url"] == "https://amasi-sa.com/ar/p1632717766"
    assert first["items"][0]["price"] == 82.41
    assert first["items"][0]["image_url"] == "https://cdn.example/product.jpg"
    assert first["total"] == 46
    second = await get_snapchat_ad_products(db, "owner", "100", 30, first["next_offset"])
    identities = [row["salla_product_id"] for row in first["items"] + second["items"]]
    assert len(identities) == len(set(identities)) == 46
    assert second["next_offset"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["100", "1632717766", "سلسال وردة ولؤلؤة"])
async def test_name_sku_and_numeric_salla_ids_include_made_to_order_unlimited(query):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_many([product(salla_product_id=1632717766),
        product(salla_product_id="old", sku="100-OLD", status="inactive"),
        product(salla_product_id="archived", archived=True)])
    response = await get_snapchat_ad_products(db, "owner", query)
    assert [row["salla_product_id"] for row in response["items"]] == ["1632717766"]
    assert response["items"][0]["quantity"] is None
    assert response["items"][0]["unlimited_quantity"] is True


@pytest.mark.asyncio
async def test_search_is_literal_and_reloads_new_products_without_a_cached_list():
    db = AsyncMongoMockClient().test
    assert (await get_snapchat_ad_products(db, "owner", "100"))["total"] == 0
    await db[PRODUCTS].insert_one(product())
    assert (await get_snapchat_ad_products(db, "owner", "100"))["total"] == 1
    assert (await get_snapchat_ad_products(db, "owner", "100.*"))["total"] == 0


@pytest.mark.asyncio
async def test_destination_does_not_fall_back_to_stale_details_or_export_private_fields():
    db = AsyncMongoMockClient().test
    row = product(raw_salla={"id": 1632717766}, cost_price_from_salla=42,
        raw_salla_details={"url": "https://amasi-sa.com/stale"})
    await db[PRODUCTS].insert_one(deepcopy(row))
    item = (await get_snapchat_ad_products(db, "owner", "100"))["items"][0]
    assert item["destination_url"] is None
    assert not {"raw_salla", "raw_salla_details", "user_id", "cost_price_from_salla", "_id"}.intersection(item)


@pytest.mark.asyncio
async def test_ad_catalog_route_is_owner_scoped_and_never_cached():
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_many([product(), product(user_id="someone-else")])
    actor = {"id": "owner", "role": "owner"}

    async def user():
        return actor

    app = FastAPI()
    app.include_router(make_product_v2_router(db, user))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get("/products-v2/ad-catalog", params={"q": "100"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["total"] == 1
        actor["role"] = "employee"
        assert (await client.get("/products-v2/ad-catalog")).status_code == 403
