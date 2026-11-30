"""Public catalog evidence for model-led product selection.

An intent is a continuation binding, never a keyword query or a claim that a
candidate matches. The model interprets product facts and conversation context.
Catalog scope is explicit; a chosen category is never silently widened. Source
sequence, sales rank and proven chronological rank are distinct ordering modes.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import unicodedata
from urllib.parse import urlencode

from . import whatsapp_catalog_paging as paging
from . import whatsapp_catalog_source_readiness as readiness
from .whatsapp_salla_catalog_projection import InvalidProduct, ident, label

SCHEMA = "amasi_verified_salla_catalog_candidates_v1"
SNAPSHOT_SCHEMA = "amasi_whatsapp_catalog_candidates_snapshot_v1"
SCOPE_DOMAIN = b"amasi-whatsapp-catalog-candidate-intent-v1\x00"
ORDERS = frozenset({"source_catalog_order_v1", "bestselling_v1",
                    "newest_then_bestselling_v1"})


def _categories(row):
    """Bounded current public category facts, without a name-matching gate."""
    # Some valid public product details omit category facts entirely. That is
    # not a semantic selection gate in catalog scope. Explicit category scope
    # separately requires positive, current membership before projection.
    values = row.get("categories", [])
    paging._require(type(values) is list and len(values) <= readiness.MAX_CATEGORIES_PER_PRODUCT,
                    "catalog_source_incomplete")
    result = {}
    try:
        for value in values:
            paging._require(type(value) is dict, "catalog_source_incomplete")
            identifier = ident(value.get("id"))
            if value.get("status") == "hidden":
                continue
            paging._require("status" not in value or value["status"] == "active",
                            "catalog_source_incomplete")
            # Product membership alone does not establish that its category
            # name is publicly visible. Unknown visibility keeps only the ID.
            name = value.get("name") if value.get("status") == "active" else None
            if name is not None:
                name = label(name)
                paging._require(not any(char in name for char in "<>"), "catalog_source_incomplete")
            category = {"id": identifier, "name": name}
            paging._require(identifier not in result or result[identifier] == category,
                            "catalog_source_incomplete")
            result[identifier] = category
    except InvalidProduct:
        raise paging.CatalogPageError("catalog_source_incomplete") from None
    return list(result.values())


class CatalogDiscoveryPager(paging.CatalogPager):
    snapshot_schema = SNAPSHOT_SCHEMA

    def _query(self, payload, key):
        paging._require(type(payload) is dict and set(payload) == {
            "action", "scope", "intent", "order", "cursor"
        } and payload.get("action") == "search_candidates", "invalid_catalog_page_query")
        requested = payload["scope"]
        paging._require(type(requested) is dict, "invalid_catalog_page_query")
        kind = requested.get("kind")
        if kind == "catalog":
            paging._require(set(requested) == {"kind"}, "invalid_catalog_page_query")
            category = None
        else:
            category = requested.get("category_id")
            paging._require(kind == "category" and set(requested) == {"kind", "category_id"}
                            and type(category) is str and readiness._identifier(category) == category,
                            "invalid_catalog_page_query")
        intent = payload["intent"]
        paging._require(type(intent) is str and 2 <= len(intent.strip()) <= 280
                        and not any(unicodedata.category(char).startswith("C") for char in intent),
                        "invalid_catalog_page_query")
        intent = intent.strip()
        paging._require(len(intent.encode("utf-8")) <= 1024, "invalid_catalog_page_query")
        order = payload["order"]
        paging._require(type(order) is str and order in ORDERS, "invalid_catalog_page_query")
        cursor = payload["cursor"]
        paging._require(cursor is None or type(cursor) is str and 0 < len(cursor) <= paging.MAX_CURSOR_BYTES,
                        "invalid_catalog_page_query")
        scope = {"kind": kind, "category_id": category, "intent": intent, "order": order}
        # Neither clear intent nor an enumerable unsalted intent hash is stored
        # or exposed. The authenticated cursor additionally binds owner/key ID.
        scope_hash = hmac.new(key, SCOPE_DOMAIN + paging._canonical(scope), hashlib.sha256).hexdigest()
        return scope, scope_hash, cursor

    async def _initial(self, scope, scope_hash, read_source):
        category = scope["category_id"]
        name = None
        if category is not None:
            information = paging.validate_category(await self._source(
                read_source, "/categories/" + category), category)
            name = information["category_name"]
        identifiers = []
        identities = set()
        order_facts = []
        baseline = None
        for number in range(1, paging.MAX_SOURCE_PAGES + 1):
            params = {"page": number, "per_page": paging.SOURCE_PAGE_SIZE, "status": "sale"}
            if category is not None:
                params["category"] = category
            response = await self._source(read_source, "/products?" + urlencode(params))
            rows = paging._envelope(response, rows=True)
            pagination = response.get("pagination")
            paging._require(type(pagination) is dict and all(type(pagination.get(field)) is int
                            for field in readiness.PAGINATION_KEYS), "catalog_source_incomplete")
            count, total, size, current, last = (pagination[field] for field in readiness.PAGINATION_KEYS)
            paging._require(0 <= count <= paging.SOURCE_PAGE_SIZE and count == len(rows)
                            and 0 <= total <= paging.MAX_SOURCE_PRODUCTS and 1 <= size <= paging.SOURCE_PAGE_SIZE
                            and current == number and 0 <= last <= paging.MAX_SOURCE_PAGES
                            and (last == (total + size - 1) // size or total == 0 and last == 1)
                            and count == min(size, max(0, total - (number - 1) * size)),
                            "catalog_source_incomplete")
            signature = (total, size, last)
            paging._require(baseline is None or baseline == signature, "catalog_source_incomplete")
            baseline = signature
            for row in rows:
                paging._require(type(row) is dict, "catalog_source_incomplete")
                identifier = readiness._identifier(row.get("id"))
                paging._require(identifier is not None and identifier not in identities,
                                "catalog_source_incomplete")
                if category is not None:
                    paging._require(paging.product_in_category(row, category), "catalog_source_incomplete")
                identities.add(identifier)
                identifiers.append(identifier)
                if scope["order"] != "source_catalog_order_v1":
                    sold = row.get("sold_quantity")
                    paging._require(type(sold) is int and sold >= 0, "catalog_order_evidence_missing")
                    created = None
                    if scope["order"] == "newest_then_bestselling_v1":
                        try:
                            created = readiness._original_creation(row)
                        except readiness.InvalidDate:
                            raise paging.CatalogPageError("catalog_order_evidence_missing") from None
                        paging._require(created is not None, "catalog_order_evidence_missing")
                    order_facts.append((identifier, created, sold))
            paging._require(len(identifiers) <= paging.MAX_SOURCE_PRODUCTS, "catalog_source_incomplete")
            if total == 0 or number == last:
                break
        else:
            raise paging.CatalogPageError("catalog_source_incomplete")
        paging._require(baseline is not None and len(identifiers) == baseline[0], "catalog_source_incomplete")
        if scope["order"] == "bestselling_v1":
            identifiers = [fact[0] for fact in sorted(order_facts, key=lambda fact: (-fact[2], int(fact[0])))]
        elif scope["order"] == "newest_then_bestselling_v1":
            identifiers = [fact[0] for fact in sorted(
                order_facts, key=lambda fact: (fact[1], fact[2], -int(fact[0])), reverse=True)]
        ranked_at = self._now()
        template = {"schema": SNAPSHOT_SCHEMA, "owner_id": self.owner_id, "scope_hash": scope_hash,
                    "category_id": category, "category_name": name, "ranked_ids": identifiers,
                    "ranked_at": ranked_at,
                    "expires_at": datetime.fromtimestamp(ranked_at + paging.TTL_SECONDS, timezone.utc)}
        document = await self._repo().create(template)
        return self._snapshot(document, scope, scope_hash)

    async def read(self, payload, *, key_id, read_source, project_product):
        paging._require(type(self.owner_id) is str and 0 < len(self.owner_id) <= 128
                        and not any(ord(char) < 32 for char in self.owner_id)
                        and callable(read_source) and callable(project_product), "catalog_service_unavailable")
        key = self._key(key_id)
        scope, scope_hash, cursor = self._query(payload, key)
        categories = {}

        def project_candidate(row, *, fetched_at, detailed):
            product = project_product(row, fetched_at=fetched_at, detailed=detailed)
            categories[product["product_id"]] = _categories(row)
            return product

        try:
            result = await asyncio.wait_for(
                self._read(scope, scope_hash, cursor, key_id, key, read_source, project_candidate),
                timeout=paging.READ_TIMEOUT_SECONDS)
            response = {"schema": SCHEMA, "source_checked_at_utc": result["source_checked_at_utc"],
                        "candidates": [{"product": product, "categories": categories[product["product_id"]]}
                                       for product in result["products"]],
                        "quote_required": True, "semantic_match_verified": False,
                        "semantic_match_required": True,
                        "scope": {"kind": scope["kind"], "category_id": scope["category_id"],
                                  "category_name": result["scope"]["category_name"],
                                  "category_verified": scope["category_id"] is not None},
                        "paging": {**result["paging"], "order": scope["order"],
                                   "semantic_count_verified": False}}
            paging._require(len(paging._canonical(response)) <= paging.MAX_RESPONSE_BYTES,
                            "catalog_response_too_large")
            return response
        except paging.CatalogPageError:
            raise
        except asyncio.TimeoutError:
            raise paging.CatalogPageError("catalog_read_timeout") from None
        except Exception:
            raise paging.CatalogPageError("catalog_service_unavailable") from None
