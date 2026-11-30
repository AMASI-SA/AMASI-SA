"""Fresh, bounded category resolution and product membership reads.

Only the signed catalog route calls these helpers. Category results are
resolution candidates, not proof of a customer's semantic product intent.
The historical search/product v1 contract does not use this module.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from urllib.parse import urlencode

from .whatsapp_catalog_paging import (
    CatalogPageError, product_in_category, validate_category,
)
from .whatsapp_salla_catalog_projection import InvalidProduct, ident

PAGE_SIZE = 50
MAX_PAGES = 100
MAX_RESPONSE_BYTES = 64 * 1024
READ_TIMEOUT_SECONDS = 15


class CatalogScopeError(Exception):
    """Public fixed diagnostics; provider and customer strings never escape."""

    CODES = {
        "invalid_catalog_query": 400,
        "catalog_product_outside_scope": 404,
        "catalog_product_unavailable": 404,
    }

    def __init__(self, code):
        self.code = code if code in self.CODES else "invalid_catalog_query"
        self.status_code = self.CODES[self.code]
        super().__init__(self.code)


def _query(payload):
    if type(payload) is not dict:
        raise CatalogScopeError("invalid_catalog_query")
    action = payload.get("action")
    if action == "search_categories":
        if set(payload) != {"action", "keyword", "page"}:
            raise CatalogScopeError("invalid_catalog_query")
        keyword, page = payload["keyword"], payload["page"]
        if (type(keyword) is not str or not 2 <= len(keyword.strip()) <= 80
                or any(ord(c) < 32 or ord(c) == 127 for c in keyword)
                or type(page) is not int or not 1 <= page <= MAX_PAGES):
            raise CatalogScopeError("invalid_catalog_query")
        return action, keyword.strip(), page
    if action == "product_in_category":
        if set(payload) != {"action", "product_id", "category_id"}:
            raise CatalogScopeError("invalid_catalog_query")
        try:
            for field in ("product_id", "category_id"):
                if type(payload[field]) is not str:
                    raise InvalidProduct("identity")
                ident(payload[field])
        except InvalidProduct:
            raise CatalogScopeError("invalid_catalog_query") from None
        return action, payload["category_id"], payload["product_id"]
    raise CatalogScopeError("invalid_catalog_query")


def _envelope(response, *, rows=False):
    if (type(response) is not dict or response.get("success") is not True
            or type(response.get("status")) is not int or response["status"] != 200
            or type(response.get("data")) is not (list if rows else dict)):
        raise CatalogPageError("catalog_source_incomplete")
    return response["data"]


def _category_page(response, requested_page):
    rows = _envelope(response, rows=True)
    pagination = response.get("pagination")
    keys = ("count", "total", "perPage", "currentPage", "totalPages")
    if (len(rows) > PAGE_SIZE or type(pagination) is not dict
            or any(type(pagination.get(key)) is not int for key in keys)):
        raise CatalogPageError("catalog_source_incomplete")
    count, total, size, page, pages = (pagination[key] for key in keys)
    if (count != len(rows) or size != PAGE_SIZE or page != requested_page
            or not 0 <= total <= PAGE_SIZE * MAX_PAGES):
        raise CatalogPageError("catalog_source_incomplete")
    if total == 0:
        valid = page == 1 and pages in (0, 1) and count == 0
    else:
        valid = (pages == (total + size - 1) // size and page <= pages
                 and count == min(size, total - (page - 1) * size))
    if not valid:
        raise CatalogPageError("catalog_source_incomplete")

    categories, seen = [], set()
    for row in rows:
        if type(row) is not dict or row.get("status") not in ("active", "hidden"):
            raise CatalogPageError("catalog_source_incomplete")
        try:
            category_id = ident(row.get("id"))
        except InvalidProduct:
            raise CatalogPageError("catalog_source_incomplete") from None
        if category_id in seen:
            raise CatalogPageError("catalog_source_incomplete")
        seen.add(category_id)
        # Source status filters are not assumed to work. Never expose hidden rows.
        if row["status"] != "active":
            continue
        category = validate_category({"status": 200, "success": True, "data": row}, category_id)
        parent = row.get("parent_id")
        if parent is None or type(parent) in (str, int) and parent in (0, "0"):
            parent = None
        else:
            try:
                parent = ident(parent)
            except InvalidProduct:
                raise CatalogPageError("catalog_source_incomplete") from None
        categories.append({"id": category_id, "name": category["category_name"],
                           "parent_id": parent})
    return {
        "categories": categories,
        "selection_required": True,
        # These are raw source counts, not matching/active category totals.
        "source_page": {"current_page": page, "per_page": size, "count": count,
                        "total": total, "total_pages": pages},
        "next_page": page + 1 if page < pages else None,
        "source_exhausted": page >= pages,
    }


def _timestamp(now_fn):
    value = now_fn()
    if type(value) is not int or not 0 < value < 253402299900:
        raise CatalogPageError("catalog_service_unavailable")
    return value, datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _bounded(result):
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise CatalogPageError("catalog_response_too_large")
    return result


async def read_scoped_catalog(payload, *, read_source, project_product, now_fn):
    action, first, second = _query(payload)

    async def work():
        if action == "search_categories":
            response = await read_source("/categories?" + urlencode({
                "keyword": first, "page": second, "per_page": PAGE_SIZE, "status": "active",
            }))
            page = _category_page(response, second)
            _, checked = _timestamp(now_fn)
            return _bounded({"schema": "amasi_verified_salla_categories_v1",
                             "source_checked_at_utc": checked, **page})

        category_id, product_id = first, second
        category = validate_category(await read_source("/categories/" + category_id), category_id)
        row = _envelope(await read_source("/products/" + product_id))
        try:
            if ident(row.get("id")) != product_id:
                raise InvalidProduct("identity")
        except InvalidProduct:
            raise CatalogPageError("catalog_source_incomplete") from None
        if not product_in_category(row, category_id):
            raise CatalogScopeError("catalog_product_outside_scope")
        fetched, checked = _timestamp(now_fn)
        try:
            item = project_product(row, fetched_at=fetched, detailed=True)
        except InvalidProduct as exc:
            if str(exc) == "not_publicly_purchasable":
                raise CatalogScopeError("catalog_product_unavailable") from None
            raise CatalogPageError("catalog_source_incomplete") from None
        return _bounded({
            "schema": "amasi_verified_salla_scoped_product_v1",
            "source_checked_at_utc": checked,
            "scope": {**category, "type_match_required": True},
            "products": [item], "quote_required": True,
        })

    try:
        return await asyncio.wait_for(work(), timeout=READ_TIMEOUT_SECONDS)
    except (CatalogPageError, CatalogScopeError):
        raise
    except asyncio.TimeoutError:
        raise CatalogPageError("catalog_read_timeout") from None
    except Exception:
        raise CatalogPageError("catalog_source_unavailable") from None
