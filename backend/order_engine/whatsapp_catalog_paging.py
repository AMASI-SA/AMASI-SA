"""Bounded category candidates over a completely proven original source order.

The route authenticates each request before calling this service. Only the new
action uses snapshots; constructing a pager has no DB side effects. Snapshots
contain identity/order metadata only, and never prices, raw rows or credentials.
Type/audience are cursor scope, not product evidence. The consumer still has to
verify semantic eligibility and assemble its own final five matching products.
Replaying a cursor preserves its rank/position, not byte-identical products:
category availability, product availability and prices are read afresh.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlencode

from . import whatsapp_catalog_source_readiness as readiness
from .whatsapp_salla_catalog_projection import InvalidProduct, ident, label

SCHEMA = "amasi_verified_salla_catalog_page_v1"
SNAPSHOT_SCHEMA = "amasi_whatsapp_catalog_snapshot_v1"
COLLECTION = "whatsapp_catalog_snapshots_v1"
TTL_SECONDS = 15 * 60
READ_TIMEOUT_SECONDS = 15
MAX_SOURCE_PAGES = 100
MAX_SOURCE_PRODUCTS = 5000
SOURCE_PAGE_SIZE = 50
MAX_DETAIL_READS = 10
MAX_CANDIDATES = 5
MAX_ACTIVE_SNAPSHOTS = 128
MAX_CURSOR_BYTES = 1024
MAX_RESPONSE_BYTES = 64 * 1024
CURSOR_DOMAIN = b"amasi-whatsapp-catalog-page-cursor-v1\x00"
OWNER_DOMAIN = b"amasi-whatsapp-catalog-page-owner-v1\x00"
TYPE_KEY = re.compile(r"[a-z][a-z0-9_]{1,31}\Z", re.ASCII)
KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z", re.ASCII)
SNAPSHOT_ID = re.compile(r"[0-9]{3}-[a-f0-9]{32}\Z", re.ASCII)
HEX = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
BASE64_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
AUDIENCES = frozenset({"men", "women", "children", "unisex", "unspecified"})
PUBLIC_PRODUCT_FIELDS = frozenset({
    "source", "source_fetched_at", "product_id", "name", "url", "sku",
    "list_status", "base_price_sar", "currency", "inventory_hint",
    "final_quote_required", "description_public", "image_urls", "options",
    "variants", "display_price_sar", "price_includes_tax", "options_verified",
})
SNAPSHOT_FIELDS = frozenset({
    "_id", "snapshot_id", "schema", "owner_id", "scope_hash", "category_id",
    "category_name", "ranked_ids", "ranked_at", "expires_at",
})
ERRORS = {
    "invalid_catalog_page_query": 400,
    "catalog_cursor_invalid": 400,
    "catalog_cursor_scope_mismatch": 409,
    "catalog_cursor_expired": 410,
    "catalog_snapshot_missing": 410,
    "catalog_order_evidence_missing": 409,
    "catalog_source_incomplete": 503,
    "catalog_source_unavailable": 503,
    "catalog_snapshot_unavailable": 503,
    "catalog_snapshot_capacity": 503,
    "catalog_read_timeout": 503,
    "catalog_response_too_large": 503,
    "catalog_service_unavailable": 503,
}


class CatalogPageError(Exception):
    """Fixed public diagnostic, never source/DB exception text."""

    def __init__(self, code: str, status_code: int | None = None):
        if code not in ERRORS or status_code not in (None, ERRORS[code]):
            code = "catalog_service_unavailable"
        self.code = code
        self.status_code = ERRORS[code]
        super().__init__(code)


def _require(condition, code):
    if not condition:
        raise CatalogPageError(code)


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _utc(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _envelope(response, *, rows=False):
    _require(type(response) is dict and response.get("success") is True
             and type(response.get("status")) is int and response["status"] == 200,
             "catalog_source_incomplete")
    data = response.get("data")
    _require(type(data) is (list if rows else dict), "catalog_source_incomplete")
    return data


def validate_category(response, category_id: str) -> dict:
    """Validate one authenticated GET /categories/<id> response, without I/O."""
    row = _envelope(response)
    try:
        identifier = ident(row.get("id"))
        name = label(row.get("name"))
    except InvalidProduct:
        raise CatalogPageError("catalog_source_incomplete") from None
    _require(identifier == category_id and row.get("status") == "active"
             and not any(char in name for char in "<>"), "catalog_source_incomplete")
    return {"category_id": identifier, "category_name": name, "category_verified": True}


def product_in_category(row, category_id: str) -> bool:
    """Only direct provider category IDs establish membership; not parent/name."""
    _require(type(row) is dict, "catalog_source_incomplete")
    categories = row.get("categories")
    _require(type(categories) is list and len(categories) <= readiness.MAX_CATEGORIES_PER_PRODUCT,
             "catalog_source_incomplete")
    identifiers = set()
    try:
        for category in categories:
            _require(type(category) is dict, "catalog_source_incomplete")
            identifiers.add(ident(category.get("id")))
    except InvalidProduct:
        raise CatalogPageError("catalog_source_incomplete") from None
    return category_id in identifiers


def _slot_key(owner_id: str, slot: int) -> str:
    return hashlib.sha256(owner_id.encode("utf-8")).hexdigest() + ":" + str(slot)


def _slot(snapshot_id: str) -> int:
    _require(type(snapshot_id) is str and SNAPSHOT_ID.fullmatch(snapshot_id)
             and int(snapshot_id[:3]) < MAX_ACTIVE_SNAPSHOTS, "catalog_cursor_invalid")
    return int(snapshot_id[:3])


class MongoSnapshotRepository:
    """Atomic fixed slots bound active snapshots even across concurrent replicas.

    No count-then-insert race. A nonexpired slot causes the unique _id constraint
    to reject the conditional upsert. Expired slots may be replaced; old cursor
    identity no longer matches. TTL cleanup is additional, not the expiry gate.
    """

    def __init__(self, db):
        self.db = db
        self.index_ready = False

    async def create(self, template: dict) -> dict:
        try:
            collection = self.db[COLLECTION]
            if not self.index_ready:
                await collection.create_index(
                    [("expires_at", 1)], expireAfterSeconds=0,
                    name="whatsapp_catalog_snapshots_expiry_v1")
                self.index_ready = True
            nonce = secrets.token_hex(16)
            start = int(nonce[:8], 16) % MAX_ACTIVE_SNAPSHOTS
            now = datetime.fromtimestamp(template["ranked_at"], timezone.utc)
            for shift in range(MAX_ACTIVE_SNAPSHOTS):
                slot = (start + shift) % MAX_ACTIVE_SNAPSHOTS
                key = _slot_key(template["owner_id"], slot)
                document = {**template, "_id": key, "snapshot_id": f"{slot:03d}-{nonce}"}
                try:
                    result = await collection.replace_one(
                        {"_id": key, "owner_id": template["owner_id"],
                         "expires_at": {"$lte": now}}, document, upsert=True)
                except Exception as exc:
                    if getattr(exc, "code", None) == 11000:
                        continue
                    raise CatalogPageError("catalog_snapshot_unavailable") from None
                _require(result.matched_count == 1 or result.upserted_id == key,
                         "catalog_snapshot_unavailable")
                return document
            raise CatalogPageError("catalog_snapshot_capacity")
        except CatalogPageError:
            raise
        except Exception:
            raise CatalogPageError("catalog_snapshot_unavailable") from None

    async def get(self, owner_id: str, snapshot_id: str):
        slot = _slot(snapshot_id)
        try:
            return await self.db[COLLECTION].find_one({
                "_id": _slot_key(owner_id, slot), "owner_id": owner_id,
                "snapshot_id": snapshot_id,
            })
        except Exception:
            raise CatalogPageError("catalog_snapshot_unavailable") from None


class CatalogPager:
    snapshot_schema = SNAPSHOT_SCHEMA

    def __init__(self, db, owner_id: str, active_keys, now_fn, *, repository=None):
        self.db = db
        self.owner_id = owner_id
        self.active_keys = active_keys
        self.now_fn = now_fn
        self.repository = repository

    def _now(self) -> int:
        value = self.now_fn()
        _require(type(value) is int and 0 < value < 253402299900,
                 "catalog_service_unavailable")
        return value

    def _repo(self):
        if self.repository is None:
            self.repository = MongoSnapshotRepository(self.db)
        return self.repository

    def _key(self, key_id):
        _require(type(key_id) is str and KEY_ID.fullmatch(key_id), "catalog_cursor_invalid")
        try:
            key = self.active_keys.get(key_id)
        except Exception:
            raise CatalogPageError("catalog_service_unavailable") from None
        _require(type(key) is bytes and 32 <= len(key) <= 128, "catalog_cursor_invalid")
        return key

    def _owner_binding(self, key: bytes) -> str:
        return hmac.new(key, OWNER_DOMAIN + self.owner_id.encode("utf-8"), hashlib.sha256).hexdigest()

    def _scope(self, payload):
        _require(type(payload) is dict and set(payload) == {
            "action", "category_id", "type_key", "audience", "cursor"
        } and payload.get("action") == "search_page", "invalid_catalog_page_query")
        category = payload["category_id"]
        kind = payload["type_key"]
        audience = payload["audience"]
        _require(type(category) is str and readiness._identifier(category) == category
                 and type(kind) is str and TYPE_KEY.fullmatch(kind)
                 and type(audience) is str and audience in AUDIENCES,
                 "invalid_catalog_page_query")
        cursor = payload["cursor"]
        _require(cursor is None or type(cursor) is str and 0 < len(cursor) <= MAX_CURSOR_BYTES,
                 "invalid_catalog_page_query")
        scope = {"category_id": category, "type_key": kind, "audience": audience}
        return scope, hashlib.sha256(_canonical(scope)).hexdigest(), cursor

    @staticmethod
    def _encode(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    @classmethod
    def _decode(cls, text: str) -> bytes:
        # Validate each bounded segment without a backtracking regex. Keep the
        # bound here as well as at the complete authenticated-cursor boundary.
        _require(type(text) is str and 0 < len(text) <= MAX_CURSOR_BYTES
                 and all(char in BASE64_ALPHABET for char in text),
                 "catalog_cursor_invalid")
        try:
            raw = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
        except (ValueError, TypeError):
            raise CatalogPageError("catalog_cursor_invalid") from None
        _require(cls._encode(raw) == text, "catalog_cursor_invalid")
        return raw

    def _cursor(self, document, scope_hash, key_id, key, position):
        payload = {"v": 1, "s": document["snapshot_id"], "o": position,
                   "e": document["ranked_at"] + TTL_SECONDS, "k": key_id,
                   "h": scope_hash, "u": self._owner_binding(key)}
        raw = _canonical(payload)
        signature = hmac.new(key, CURSOR_DOMAIN + raw, hashlib.sha256).digest()
        return self._encode(raw) + "." + self._encode(signature)

    def _parse_cursor(self, cursor, scope_hash, key_id):
        _require(cursor.isascii() and len(cursor) <= MAX_CURSOR_BYTES and cursor.count(".") == 1,
                 "catalog_cursor_invalid")
        encoded, signed = cursor.split(".")
        raw, signature = self._decode(encoded), self._decode(signed)
        try:
            payload = json.loads(raw.decode("ascii"), object_pairs_hook=readiness._pairs,
                                 parse_constant=readiness._constant)
            _require(type(payload) is dict and set(payload) == {"v", "s", "o", "e", "k", "h", "u"}
                     and type(payload["v"]) is int and payload["v"] == 1
                     and type(payload["o"]) is int and 0 <= payload["o"] <= MAX_SOURCE_PRODUCTS
                     and type(payload["e"]) is int and payload["e"] > 0
                     and type(payload["h"]) is str and HEX.fullmatch(payload["h"])
                     and type(payload["u"]) is str and HEX.fullmatch(payload["u"])
                     and _canonical(payload) == raw, "catalog_cursor_invalid")
            _slot(payload["s"])
            key = self._key(payload["k"])
        except CatalogPageError:
            raise
        except (ValueError, UnicodeError, RecursionError, TypeError):
            raise CatalogPageError("catalog_cursor_invalid") from None
        expected = hmac.new(key, CURSOR_DOMAIN + raw, hashlib.sha256).digest()
        _require(hmac.compare_digest(signature, expected), "catalog_cursor_invalid")
        _require(payload["k"] == key_id and hmac.compare_digest(payload["h"], scope_hash)
                 and hmac.compare_digest(payload["u"], self._owner_binding(key)),
                 "catalog_cursor_scope_mismatch")
        _require(self._now() < payload["e"], "catalog_cursor_expired")
        return payload

    def _snapshot(self, document, scope, scope_hash, *, snapshot_id=None):
        _require(document is not None, "catalog_snapshot_missing")
        _require(type(document) is dict and set(document) == SNAPSHOT_FIELDS
                 and document.get("schema") == self.snapshot_schema
                 and document.get("owner_id") == self.owner_id
                 and document.get("scope_hash") == scope_hash
                 and document.get("category_id") == scope["category_id"],
                 "catalog_snapshot_unavailable")
        sid = document["snapshot_id"]
        slot = _slot(sid)
        _require(document["_id"] == _slot_key(self.owner_id, slot)
                 and (snapshot_id is None or sid == snapshot_id), "catalog_snapshot_missing")
        if scope["category_id"] is None:
            # Only the explicit catalog-discovery action accepts no category.
            # Historical search_page validation still requires an exact ID.
            _require(document["category_name"] is None, "catalog_snapshot_unavailable")
            name = ""
        else:
            try:
                name = label(document["category_name"])
            except InvalidProduct:
                raise CatalogPageError("catalog_snapshot_unavailable") from None
        identifiers = document["ranked_ids"]
        ranked_at = document["ranked_at"]
        expiry = document["expires_at"]
        _require(type(identifiers) is list and len(identifiers) <= MAX_SOURCE_PRODUCTS
                 and all(type(value) is str and readiness._identifier(value) == value for value in identifiers)
                 and len(set(identifiers)) == len(identifiers)
                 and type(ranked_at) is int and 0 < ranked_at <= self._now()
                 and type(expiry) is datetime and not any(char in name for char in "<>"),
                 "catalog_snapshot_unavailable")
        # Mongo BSON dates are UTC even when a driver returns a naive datetime.
        expiry = expiry.replace(tzinfo=timezone.utc) if expiry.tzinfo is None else expiry.astimezone(timezone.utc)
        _require(expiry == datetime.fromtimestamp(ranked_at + TTL_SECONDS, timezone.utc),
                 "catalog_snapshot_unavailable")
        _require(self._now() < ranked_at + TTL_SECONDS, "catalog_cursor_expired")
        return document

    async def _source(self, read_source, url):
        try:
            return await read_source(url)
        except CatalogPageError:
            raise
        except Exception:
            raise CatalogPageError("catalog_source_unavailable") from None

    async def _initial(self, scope, scope_hash, read_source):
        category = scope["category_id"]
        information = validate_category(await self._source(read_source, "/categories/" + category), category)
        pages = []
        checked = 0
        totals = None
        for number in range(1, MAX_SOURCE_PAGES + 1):
            query = urlencode({"page": number, "per_page": SOURCE_PAGE_SIZE,
                               "category": category, "status": "sale"})
            response = await self._source(read_source, "/products?" + query)
            rows = _envelope(response, rows=True)
            pagination = response.get("pagination")
            _require(type(pagination) is dict and all(type(pagination.get(key)) is int
                     for key in readiness.PAGINATION_KEYS), "catalog_source_incomplete")
            count, total, size, current, last = (pagination[key] for key in readiness.PAGINATION_KEYS)
            _require(0 <= count <= SOURCE_PAGE_SIZE and len(rows) == count
                     and 0 <= total <= MAX_SOURCE_PRODUCTS and 1 <= size <= SOURCE_PAGE_SIZE
                     and current == number and 0 <= last <= MAX_SOURCE_PAGES
                     and (last == (total + size - 1) // size or total == 0 and last == 1)
                     and count == min(size, max(0, total - (number - 1) * size)),
                     "catalog_source_incomplete")
            signature = (total, size, last)
            _require(totals is None or totals == signature, "catalog_source_incomplete")
            totals = signature
            checked += count
            _require(checked <= MAX_SOURCE_PRODUCTS, "catalog_source_incomplete")
            # Retain only the fields needed for source identity/order proof;
            # none of these raw rows is stored in a snapshot or returned.
            minimal_rows = [{key: row[key] for key in ("id", "categories", "created_at", "date_created", "sold_quantity")
                             if key in row} if type(row) is dict else None for row in rows]
            pages.append({"status": 200, "success": True, "data": minimal_rows,
                          "pagination": {key: pagination[key] for key in readiness.PAGINATION_KEYS}})
            if total == 0 or number == last:
                break
        else:
            raise CatalogPageError("catalog_source_incomplete")
        proof = readiness.audit({"category_id": category, "pages": pages})
        empty = proof["source_complete"] and proof["counts"]["declared_total"] == 0
        _require(proof["source_complete"] and (proof["category_scope_valid"] or empty),
                 "catalog_source_incomplete")
        _require(proof["ordering_ready"] or empty, "catalog_order_evidence_missing")
        ranked_at = self._now()
        template = {"schema": SNAPSHOT_SCHEMA, "owner_id": self.owner_id,
                    "scope_hash": scope_hash, "category_id": category,
                    "category_name": information["category_name"],
                    "ranked_ids": proof["ranked_product_ids"], "ranked_at": ranked_at,
                    "expires_at": datetime.fromtimestamp(ranked_at + TTL_SECONDS, timezone.utc)}
        # The first snapshot-store access is after complete category/order
        # evidence (or a verified empty category). The existing source adapter
        # can separately read OAuth integration state while fetching Salla.
        try:
            document = await self._repo().create(template)
        except CatalogPageError:
            raise
        except Exception:
            raise CatalogPageError("catalog_snapshot_unavailable") from None
        return self._snapshot(document, scope, scope_hash)

    async def _read(self, scope, scope_hash, cursor, key_id, key, read_source, project_product):
        if cursor is None:
            document = await self._initial(scope, scope_hash, read_source)
            category_name = document["category_name"]
            position = 0
        else:
            claims = self._parse_cursor(cursor, scope_hash, key_id)
            try:
                document = await self._repo().get(self.owner_id, claims["s"])
            except CatalogPageError:
                raise
            except Exception:
                raise CatalogPageError("catalog_snapshot_unavailable") from None
            document = self._snapshot(document, scope, scope_hash, snapshot_id=claims["s"])
            _require(claims["e"] == document["ranked_at"] + TTL_SECONDS
                     and claims["o"] < len(document["ranked_ids"]), "catalog_cursor_invalid")
            # Rank membership is stable, but a category can become hidden or
            # be renamed. Do not claim current verification from old metadata.
            if scope["category_id"] is None:
                category_name = None
            else:
                information = validate_category(await self._source(
                    read_source, "/categories/" + scope["category_id"]), scope["category_id"])
                category_name = information["category_name"]
            position = claims["o"]
        identifiers = document["ranked_ids"]
        products = []
        reads = 0
        while position < len(identifiers) and reads < MAX_DETAIL_READS and len(products) < MAX_CANDIDATES:
            _require(self._now() < document["ranked_at"] + TTL_SECONDS, "catalog_cursor_expired")
            identifier = identifiers[position]
            row = _envelope(await self._source(read_source, "/products/" + identifier))
            fetched = self._now()
            try:
                actual_id = ident(row.get("id"))
            except InvalidProduct:
                raise CatalogPageError("catalog_source_incomplete") from None
            _require(actual_id == identifier, "catalog_source_incomplete")
            reads += 1
            position += 1
            if scope["category_id"] is not None and not product_in_category(row, scope["category_id"]):
                continue
            _require(row.get("status") in ("sale", "out", "hidden"), "catalog_source_incomplete")
            if row["status"] != "sale":
                continue
            if row.get("unlimited_quantity") is False and type(row.get("quantity")) is int and row["quantity"] == 0:
                continue
            try:
                product = project_product(row, fetched_at=fetched, detailed=False)
            except InvalidProduct as exc:
                # The public projector also normalizes provider stock fields.
                # Only its fixed, known unsellable result may be skipped.
                if str(exc) == "not_publicly_purchasable":
                    continue
                # A malformed/unknown price is a source failure, not exhaustion.
                raise CatalogPageError("catalog_source_incomplete") from None
            _require(type(product) is dict and set(product) == PUBLIC_PRODUCT_FIELDS
                     and product.get("product_id") == identifier
                     and product.get("source") == "verified_salla_mezan_read_v1"
                     and type(product.get("source_fetched_at")) is int
                     and product["source_fetched_at"] == fetched
                     and product.get("list_status") == "sale"
                     and product.get("inventory_hint") in ("available", "unlimited", "unknown")
                     and product.get("currency") == "SAR" and product.get("final_quote_required") is True
                     and product.get("price_includes_tax") is True,
                     "catalog_source_incomplete")
            products.append(product)
        now = self._now()
        _require(now < document["ranked_at"] + TTL_SECONDS, "catalog_cursor_expired")
        exhausted = position >= len(identifiers)
        response = {"schema": SCHEMA, "source_checked_at_utc": _utc(now),
                    "products": products, "quote_required": True,
                    "scope": {**scope, "category_name": category_name,
                              "category_verified": scope["category_id"] is not None,
                              "type_match_required": True},
                    "paging": {"order": "newest_then_bestselling_v1",
                               "snapshot_id": document["snapshot_id"],
                               "ranked_at_utc": _utc(document["ranked_at"]), "source_complete": True,
                               "position": position, "candidate_count": len(identifiers),
                               "next_cursor": None if exhausted else self._cursor(document, scope_hash, key_id, key, position),
                               "exhausted": exhausted}}
        _require(len(_canonical(response)) <= MAX_RESPONSE_BYTES, "catalog_response_too_large")
        return response

    async def read(self, payload, *, key_id, read_source, project_product) -> dict:
        scope, scope_hash, cursor = self._scope(payload)
        _require(type(self.owner_id) is str and 0 < len(self.owner_id) <= 128
                 and not any(ord(char) < 32 for char in self.owner_id)
                 and callable(read_source) and callable(project_product), "catalog_service_unavailable")
        key = self._key(key_id)
        try:
            return await asyncio.wait_for(
                self._read(scope, scope_hash, cursor, key_id, key, read_source, project_product),
                timeout=READ_TIMEOUT_SECONDS)
        except CatalogPageError:
            raise
        except asyncio.TimeoutError:
            raise CatalogPageError("catalog_read_timeout") from None
        except Exception:
            raise CatalogPageError("catalog_service_unavailable") from None
