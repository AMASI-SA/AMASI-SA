"""Narrow owner-scoped current catalog identity for campaign research.

raw_salla is replaced by both list sync and details refresh. The separate
raw_salla_details snapshot can be older; neither it nor legacy products may
supply a stale destination when the current snapshot lacks a URL.
"""
import re
from urllib.parse import urlsplit

from fastapi import HTTPException

from product_v2_routes import PRODUCTS


async def current_catalog_product(db, user_id, product_id):
    product = await db[PRODUCTS].find_one(
        {"user_id": user_id, "salla_product_id": str(product_id)},
        {"_id": 0, "name": 1, "archived": 1, "raw_salla.id": 1,
         "raw_salla.url": 1, "raw_salla.urls.product": 1}, max_time_ms=2000)
    if not product or product.get("archived") is True:
        return None
    raw = product.get("raw_salla") or {}
    if not isinstance(raw, dict) or str(raw.get("id")) != str(product_id):
        return None
    urls = raw.get("urls") if isinstance(raw.get("urls"), dict) else {}
    url = urls.get("product") or raw.get("url")
    return {"name": product.get("name"), "url": url if isinstance(url, str) else None}


def _ad_product(row):
    """Project the current commerce identity, without stale details or costs."""
    raw = row.get("raw_salla")
    raw = raw if isinstance(raw, dict) else {}
    salla_id = str(row.get("salla_product_id") or "")
    urls = raw.get("urls") if isinstance(raw.get("urls"), dict) else {}
    url = urls.get("product") or raw.get("url")
    if str(raw.get("id")) != salla_id or not isinstance(url, str):
        url = None
    if url:
        try:
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                    or parsed.password or parsed.fragment or any(ord(c) < 33 for c in url)):
                url = None
        except ValueError:
            url = None
    result = {key: row.get(key) for key in (
        "id", "mezan_product_id", "name", "sku", "barcode", "status", "product_type",
        "price", "sale_price", "currency", "main_image", "quantity", "unlimited_quantity",
    )}
    result["salla_product_id"] = salla_id
    result["destination_url"] = url
    result["url"] = url
    result["image_url"] = row.get("main_image")
    result["last_synced_at"] = row.get("last_synced_at")
    if hasattr(result["last_synced_at"], "isoformat"):
        result["last_synced_at"] = result["last_synced_at"].isoformat()
    # An untracked quantity is not zero stock. A made-to-order product still
    # needs the explicit unlimited flag or a positive tracked observation.
    quantity = row.get("quantity")
    available = row.get("unlimited_quantity") is True or (
        type(quantity) in (int, float) and quantity > 0)
    result["stock_available"] = available
    result["made_to_order"] = row.get("product_type") == "service"
    return result


async def get_snapchat_ad_products(db, user_id, query="", limit=30, offset=0):
    """Read the existing catalogue afresh; exact SKU/IDs precede fuzzy matches.

    The previous name-sorted first page could hide SKU 100 behind 100-* and
    product IDs containing 100. Two disjoint bounded queries retain complete
    pagination without loading or syncing the catalogue or changing costs.
    """
    if (not isinstance(query, str) or len(query) > 200 or type(limit) is not int
            or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000):
        raise HTTPException(422, {"code": "snapchat_ad_product_search_invalid"})
    text = query.strip()
    base = {"user_id": str(user_id), "archived": {"$ne": True},
            "status": {"$in": ["active", "sale", "available", "published", "enabled"]}}
    broad, exact = dict(base), None
    if text:
        pattern = re.escape(text)
        ids = [text, int(text)] if text.isascii() and text.isdigit() and len(text) <= 18 else [text]
        exact_terms = [
            {"sku": {"$regex": "^" + pattern + "$", "$options": "i"}},
            {"barcode": {"$regex": "^" + pattern + "$", "$options": "i"}},
            {"salla_product_id": {"$in": ids}}, {"mezan_product_id": text}, {"id": text},
        ]
        exact = {**base, "$or": exact_terms}
        broad["$or"] = [{key: {"$regex": pattern, "$options": "i"}}
            for key in ("name", "sku", "barcode", "salla_product_id", "mezan_product_id", "id")]
        broad["$or"].append({"salla_product_id": {"$in": ids}})
    collection = db[PRODUCTS]
    total = await collection.count_documents(broad)
    fields = {"_id": 0, **{key: 1 for key in (
        "id", "mezan_product_id", "salla_product_id", "name", "sku", "barcode", "status",
        "product_type", "price", "sale_price", "currency", "main_image", "quantity",
        "unlimited_quantity", "last_synced_at", "raw_salla.id", "raw_salla.url", "raw_salla.urls.product",
    )}}
    sort = [("name", 1), ("salla_product_id", 1)]
    rows, exact_count = [], 0
    if exact:
        exact_count = await collection.count_documents(exact)
        if offset < exact_count:
            rows = await collection.find(exact, fields).sort(sort).skip(offset).limit(limit).to_list(length=limit)
        broad["$nor"] = exact["$or"]
    remaining = limit - len(rows)
    if remaining:
        rows.extend(await collection.find(broad, fields).sort(sort)
            .skip(max(0, offset - exact_count)).limit(remaining).to_list(length=remaining))
    return {"items": [_ad_product(row) for row in rows],
        "pagination": {"page": offset // limit + 1, "per_page": limit, "total": total,
                       "total_pages": max(1, (total + limit - 1) // limit)},
        "offset": offset, "limit": limit, "total": total,
        "next_offset": offset + len(rows) if offset + len(rows) < total else None,
        "meta": {"source": PRODUCTS, "read_only": True, "exact_identity_first": True,
                 "live_provider_read": False}}
