"""Synthetic pager/atomic-repository tests without Backend bootstrap or I/O."""
import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

DIRECTORY = Path(__file__).resolve().parent
PACKAGE = "_whatsapp_catalog_paging_offline"
package = ModuleType(PACKAGE)
package.__path__ = [str(DIRECTORY)]
sys.modules[PACKAGE] = package
spec = importlib.util.spec_from_file_location(PACKAGE + ".whatsapp_catalog_paging", DIRECTORY / "whatsapp_catalog_paging.py")
paging = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = paging
spec.loader.exec_module(paging)

CATEGORY = "278136242"
KEY = b"synthetic-catalog-paging-service-key-0001"
KEYS = {"test-key": KEY, "second-key": KEY}
NOW = 1_800_000_000
PRIVATE = "SYNTHETIC_PRIVATE_SOURCE_COST_CUSTOMER_TOKEN"


def product(identifier, **changes):
    row = {"id": identifier, "categories": [{"id": int(CATEGORY)}],
           "created_at": f"2026-11-{identifier:02d}T12:00:00Z", "sold_quantity": identifier,
           "name": "Public product", "status": "sale", "quantity": 5,
           "unlimited_quantity": False, "taxed_price": "108.00",
           "cost_price": PRIVATE, "description": PRIVATE, "customer": PRIVATE}
    row.update(changes)
    return row


def query(cursor=None, **changes):
    value = {"action": "search_page", "category_id": CATEGORY,
             "type_key": "fur", "audience": "men", "cursor": cursor}
    value.update(changes)
    return value


def projection(row, *, fetched_at, detailed):
    if detailed is not False:
        raise AssertionError("candidate_must_not_assert_options")
    return {"source": "verified_salla_mezan_read_v1", "source_fetched_at": fetched_at,
            "product_id": str(row["id"]), "name": "Public product",
            "url": "https://amasi-sa.com/ar/product/p" + str(row["id"]), "sku": None,
            "list_status": "sale", "base_price_sar": "100.00", "currency": "SAR",
            "inventory_hint": "available", "final_quote_required": True,
            "description_public": "Public description", "image_urls": [], "options": [],
            "variants": [], "display_price_sar": row["taxed_price"],
            "price_includes_tax": True, "options_verified": False}


class Source:
    def __init__(self, rows, size=3):
        self.rows = copy.deepcopy(rows)
        self.details = {str(row["id"]): copy.deepcopy(row) for row in rows}
        self.size = size
        self.calls = []
        self.category = {"id": int(CATEGORY), "name": "فروات رجالية", "status": "active", "parent_id": 10}
        self.failure = None
        self.bad_page = None
        self.delay_details = False

    async def __call__(self, url):
        self.calls.append(url)
        if self.failure == url:
            raise RuntimeError(PRIVATE)
        if url == "/categories/" + CATEGORY:
            return {"status": 200, "success": True, "data": copy.deepcopy(self.category)}
        parts = urlsplit(url)
        if parts.path == "/products":
            args = parse_qs(parts.query)
            assert set(args) == {"page", "per_page", "category", "status"}
            assert args["category"] == [CATEGORY]
            assert args["status"] == ["sale"]
            assert args["per_page"] == ["50"]
            number = int(args["page"][0])
            total = len(self.rows)
            rows = self.rows[(number - 1) * self.size:number * self.size]
            response = {"status": 200, "success": True, "data": copy.deepcopy(rows),
                        "pagination": {"count": len(rows), "total": total, "perPage": self.size,
                                       "currentPage": number, "totalPages": (total + self.size - 1) // self.size}}
            if self.bad_page and number == self.bad_page[0]:
                self.bad_page[1](response)
            return response
        if parts.path.startswith("/products/"):
            if self.delay_details:
                await asyncio.sleep(1)
            return {"status": 200, "success": True,
                    "data": copy.deepcopy(self.details[parts.path.rsplit("/", 1)[1]])}
        raise AssertionError("unexpected_source_path")


class DuplicateSlot(Exception):
    code = 11000


class Collection:
    def __init__(self):
        self.documents = {}
        self.indexes = []
        self.writes = 0
        self.reads = 0
        self.fail = False

    async def create_index(self, keys, **options):
        if self.fail:
            raise RuntimeError(PRIVATE)
        self.indexes.append((keys, options))
        return options["name"]

    async def replace_one(self, selector, document, *, upsert):
        if self.fail:
            raise RuntimeError(PRIVATE)
        assert upsert is True
        assert set(selector) == {"_id", "owner_id", "expires_at"}
        assert set(selector["expires_at"]) == {"$lte"}
        # Yield before the atomic operation to exercise competing reservations.
        await asyncio.sleep(0)
        existing = self.documents.get(selector["_id"])
        if existing and (existing["owner_id"] != selector["owner_id"]
                         or existing["expires_at"] > selector["expires_at"]["$lte"]):
            raise DuplicateSlot()
        self.documents[selector["_id"]] = copy.deepcopy(document)
        self.writes += 1
        return SimpleNamespace(matched_count=int(existing is not None),
                               upserted_id=None if existing else selector["_id"])

    async def find_one(self, selector):
        if self.fail:
            raise RuntimeError(PRIVATE)
        self.reads += 1
        assert set(selector) == {"_id", "owner_id", "snapshot_id"}
        row = self.documents.get(selector["_id"])
        if row and all(row[key] == value for key, value in selector.items()):
            return copy.deepcopy(row)
        return None


class Database:
    def __init__(self):
        self.collection = Collection()
        self.accesses = 0

    def __getitem__(self, name):
        assert name == "whatsapp_catalog_snapshots_v1"
        self.accesses += 1
        return self.collection


class NoDatabase:
    def __init__(self):
        self.accesses = 0

    def __getitem__(self, _name):
        self.accesses += 1
        raise AssertionError("database_access_before_order_proof")


class CatalogPagingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = NOW
        self.db = Database()
        self.source = Source([product(index) for index in range(1, 13)])
        self.pager = paging.CatalogPager(self.db, "synthetic-owner", KEYS, lambda: self.clock)

    async def read(self, cursor=None, **changes):
        return await self.pager.read(query(cursor, **changes), key_id="test-key",
                                     read_source=self.source, project_product=projection)

    async def error(self, awaitable, code, status):
        with self.assertRaises(paging.CatalogPageError) as caught:
            await awaitable
        self.assertEqual((caught.exception.code, caught.exception.status_code), (code, status))
        self.assertEqual(str(caught.exception), code)
        self.assertNotIn(PRIVATE, str(caught.exception))

    def signed_cursor(self, cursor, update=None, *, noncanonical=False):
        raw = self.pager._decode(cursor.split(".")[0])
        claims = json.loads(raw)
        if update:
            claims.update(update)
        raw = (json.dumps(claims, indent=1).encode() if noncanonical else paging._canonical(claims))
        signature = hmac.new(KEY, paging.CURSOR_DOMAIN + raw, hashlib.sha256).digest()
        return self.pager._encode(raw) + "." + self.pager._encode(signature)

    async def test_global_order_crosses_source_pages_then_five_five_two_without_duplicates(self):
        received = []
        first = await self.read()
        response = first
        sizes = []
        while True:
            sizes.append(len(response["products"]))
            received.extend(row["product_id"] for row in response["products"])
            self.assertEqual(response["paging"]["snapshot_id"], first["paging"]["snapshot_id"])
            self.assertEqual(response["paging"]["ranked_at_utc"], first["paging"]["ranked_at_utc"])
            self.assertTrue(response["paging"]["source_complete"])
            if response["paging"]["exhausted"]:
                self.assertIsNone(response["paging"]["next_cursor"])
                break
            response = await self.read(response["paging"]["next_cursor"])
        self.assertEqual(sizes, [5, 5, 2])
        self.assertEqual(received, [str(i) for i in range(12, 0, -1)])
        self.assertEqual(len(set(received)), 12)
        self.assertEqual(sum(url.startswith("/products?") for url in self.source.calls), 4)

    async def test_ties_use_sales_then_numeric_id_not_source_page_or_pin(self):
        stamp = "2026-11-20T12:00:00Z"
        self.source = Source([product(100, created_at=stamp, sold_quantity=10),
                              product(10, created_at=stamp, sold_quantity=9, pinned=True),
                              product(2, created_at=stamp, sold_quantity=10)], size=1)
        result = await self.read()
        self.assertEqual([row["product_id"] for row in result["products"]], ["2", "100", "10"])

    async def test_ten_detail_limit_can_return_empty_continuation(self):
        for identifier in range(3, 13):
            self.source.details[str(identifier)]["status"] = "hidden"
        first = await self.read()
        self.assertEqual(first["products"], [])
        self.assertEqual(first["paging"]["position"], 10)
        self.assertFalse(first["paging"]["exhausted"])
        self.assertIsNotNone(first["paging"]["next_cursor"])
        last = await self.read(first["paging"]["next_cursor"])
        self.assertEqual([row["product_id"] for row in last["products"]], ["2", "1"])
        self.assertTrue(last["paging"]["exhausted"])

    async def test_changed_category_and_stock_skip_without_filling_from_other_scope(self):
        first = await self.read()
        self.source.details["7"]["categories"] = [{"id": 999, "parent_id": CATEGORY}]
        self.source.details["6"]["quantity"] = 0
        next_page = await self.read(first["paging"]["next_cursor"])
        self.assertEqual([row["product_id"] for row in next_page["products"]], ["5", "4", "3", "2", "1"])
        self.assertEqual(next_page["paging"]["position"], 12)
        self.assertTrue(next_page["paging"]["exhausted"])

    async def test_cursor_replay_rereads_current_prices_without_advancing_or_retiming_rank(self):
        first = await self.read()
        cursor = first["paging"]["next_cursor"]
        old = await self.read(cursor)
        self.clock += 7
        self.source.details["7"]["taxed_price"] = "109.00"
        fresh = await self.read(cursor)
        self.assertEqual([x["product_id"] for x in old["products"]], [x["product_id"] for x in fresh["products"]])
        self.assertEqual(old["products"][0]["display_price_sar"], "108.00")
        self.assertEqual(fresh["products"][0]["display_price_sar"], "109.00")
        self.assertEqual(fresh["products"][0]["source_fetched_at"], NOW + 7)
        self.assertEqual(old["paging"], fresh["paging"])
        self.assertEqual(self.db.collection.writes, 1)

    async def test_continuation_rechecks_active_category_and_uses_current_name(self):
        first = await self.read()
        cursor = first["paging"]["next_cursor"]
        self.source.category["name"] = "Current public category"
        fresh = await self.read(cursor)
        self.assertEqual(fresh["scope"]["category_name"], "Current public category")
        stored = next(iter(self.db.collection.documents.values()))
        self.assertEqual(stored["category_name"], first["scope"]["category_name"])
        self.assertEqual(fresh["paging"]["ranked_at_utc"], first["paging"]["ranked_at_utc"])
        before_calls = len(self.source.calls)
        self.source.category["status"] = "hidden"
        await self.error(self.read(cursor), "catalog_source_incomplete", 503)
        self.assertEqual(self.source.calls[before_calls:], ["/categories/" + CATEGORY])
        self.assertEqual(self.db.collection.writes, 1)

    async def test_source_failure_fails_page_not_exhaustion_and_same_cursor_can_retry(self):
        first = await self.read()
        cursor = first["paging"]["next_cursor"]
        self.source.failure = "/products/7"
        await self.error(self.read(cursor), "catalog_source_unavailable", 503)
        self.source.failure = None
        retry = await self.read(cursor)
        self.assertEqual(retry["products"][0]["product_id"], "7")
        self.assertEqual(self.db.collection.writes, 1)

    async def test_wrong_detail_id_or_bad_projection_is_not_exhaustion(self):
        self.source.details["12"]["id"] = 111
        await self.error(self.read(), "catalog_source_incomplete", 503)
        self.source.details["12"]["id"] = 12
        def bad_projection(row, **kwargs):
            return {**projection(row, **kwargs), "supplier_cost": PRIVATE}
        await self.error(self.pager.read(query(), key_id="test-key", read_source=self.source,
                                         project_product=bad_projection), "catalog_source_incomplete", 503)

    async def test_malformed_price_projection_fails_instead_of_skip(self):
        def broken(_row, **_kwargs):
            raise paging.InvalidProduct(PRIVATE)
        await self.error(self.pager.read(query(), key_id="test-key", read_source=self.source,
                                         project_product=broken), "catalog_source_incomplete", 503)

    async def test_fixed_public_projector_unsellable_result_is_skipped(self):
        def stock_checked(row, **kwargs):
            if row["id"] == 12:
                raise paging.InvalidProduct("not_publicly_purchasable")
            return projection(row, **kwargs)
        result = await self.pager.read(query(), key_id="test-key", read_source=self.source,
                                       project_product=stock_checked)
        self.assertEqual([row["product_id"] for row in result["products"]], ["11", "10", "9", "8", "7"])
        self.assertEqual(result["paging"]["position"], 6)
        self.assertFalse(result["paging"]["exhausted"])

    async def test_actual_shape_forty_missing_creation_dates_rejects_before_any_database_access(self):
        rows = [product(index, created_at=None, updated_at="2026-11-30T10:00:00Z") for index in range(1, 41)]
        for row in rows:
            row.pop("created_at")
        self.source = Source(rows, size=20)
        poison = NoDatabase()
        self.pager = paging.CatalogPager(poison, "synthetic-owner", KEYS, lambda: self.clock)
        await self.error(self.read(), "catalog_order_evidence_missing", 409)
        self.assertEqual(poison.accesses, 0)
        self.assertEqual(len(self.source.calls), 3)

    async def test_missing_sales_or_invalid_dates_reject_before_database(self):
        for change in ({"sold_quantity": None}, {"created_at": "2026-11-20T10:00:00"}):
            poison = NoDatabase()
            self.pager = paging.CatalogPager(poison, "synthetic-owner", KEYS, lambda: self.clock)
            self.source = Source([product(1, **change)])
            await self.error(self.read(), "catalog_order_evidence_missing", 409)
            self.assertEqual(poison.accesses, 0)

    async def test_duplicate_ids_category_drift_or_incomplete_pages_do_not_create_snapshot(self):
        for kind in ("duplicate", "category", "incomplete"):
            poison = NoDatabase()
            self.pager = paging.CatalogPager(poison, "synthetic-owner", KEYS, lambda: self.clock)
            self.source = Source([product(1), product(2), product(3)], size=2)
            if kind == "duplicate":
                self.source.rows[-1]["id"] = 1
            elif kind == "category":
                self.source.rows[-1]["categories"] = [{"id": 9}]
            else:
                self.source.bad_page = (2, lambda page: page["pagination"].update(total=4))
            await self.error(self.read(), "catalog_source_incomplete", 503)
            self.assertEqual(poison.accesses, 0)

    async def test_category_must_have_exact_identity_active_status_and_safe_name(self):
        for change in ({"id": 999}, {"status": "hidden"}, {"name": "<script>"}, {"name": "x\ny"}):
            self.source.category.update(id=int(CATEGORY), status="active", name="Public category")
            self.source.category.update(change)
            await self.error(self.read(), "catalog_source_incomplete", 503)
        self.assertEqual(self.db.accesses, 0)

    async def test_empty_source_needs_verified_category_and_complete_zero_pagination(self):
        self.source = Source([])
        result = await self.read()
        self.assertEqual(result["products"], [])
        self.assertEqual(result["paging"]["candidate_count"], 0)
        self.assertTrue(result["paging"]["exhausted"])
        self.assertIsNone(result["paging"]["next_cursor"])
        self.source.category["status"] = "hidden"
        await self.error(self.read(), "catalog_source_incomplete", 503)

    async def test_constructor_and_invalid_query_do_not_touch_database_or_source(self):
        poison = NoDatabase()
        pager = paging.CatalogPager(poison, "synthetic-owner", KEYS, lambda: self.clock)
        for changes in ({"action": "search"}, {"type_key": "Fur"}, {"type_key": "f"},
                        {"audience": "private"}, {"category_id": 123}, {"extra": PRIVATE}, {"cursor": ""}):
            await self.error(pager.read(query(**changes), key_id="test-key", read_source=self.source,
                                        project_product=projection), "invalid_catalog_page_query", 400)
        self.assertEqual(poison.accesses, 0)
        self.assertEqual(self.source.calls, [])

    async def test_type_and_audience_are_bound_not_semantically_filtered(self):
        result = await self.read(type_key="jacket", audience="unisex")
        self.assertEqual(len(result["products"]), 5)
        self.assertEqual(result["scope"]["type_key"], "jacket")
        self.assertEqual(result["scope"]["audience"], "unisex")
        self.assertTrue(result["scope"]["type_match_required"])

    async def test_cursor_tamper_padding_noncanonical_json_and_negative_offset_are_rejected(self):
        cursor = (await self.read())["paging"]["next_cursor"]
        encoded, signed = cursor.split(".")
        tampered = encoded + "." + ("A" if signed[0] != "A" else "B") + signed[1:]
        for value in (tampered, cursor + "=", self.signed_cursor(cursor, noncanonical=True),
                      self.signed_cursor(cursor, {"o": -1}), "private." + PRIVATE):
            await self.error(self.read(value), "catalog_cursor_invalid", 400)

    def test_decoder_rejects_oversized_and_non_url_segments_before_base64(self):
        for value in ("-" * (paging.MAX_CURSOR_BYTES + 4),
                      "_" * (paging.MAX_CURSOR_BYTES + 4),
                      "-" * (paging.MAX_CURSOR_BYTES - 1) + "!",
                      "", "-_8=", "+/8", "-_8\n", "فروة"):
            with self.subTest(value_length=len(value)):
                with patch.object(paging.base64, "b64decode", side_effect=AssertionError(
                        "invalid_segment_reached_decoder")) as decode:
                    with self.assertRaises(paging.CatalogPageError) as caught:
                        self.pager._decode(value)
                self.assertEqual(caught.exception.code, "catalog_cursor_invalid")
                decode.assert_not_called()

    def test_decoder_keeps_bounded_url_alphabet_and_canonical_encoding(self):
        self.assertEqual(self.pager._decode("-_8"), b"\xfb\xff")
        self.assertEqual(self.pager._decode("-" * paging.MAX_CURSOR_BYTES),
                         b"\xfb\xef\xbe" * (paging.MAX_CURSOR_BYTES // 4))
        self.assertEqual(self.pager._decode("_" * paging.MAX_CURSOR_BYTES),
                         b"\xff" * (paging.MAX_CURSOR_BYTES * 3 // 4))
        for value in ("-_9", "A"):
            with self.subTest(value=value):
                with self.assertRaises(paging.CatalogPageError) as caught:
                    self.pager._decode(value)
                self.assertEqual(caught.exception.code, "catalog_cursor_invalid")

    async def test_other_owner_category_type_audience_or_key_cannot_use_cursor(self):
        cursor = (await self.read())["paging"]["next_cursor"]
        before_reads = self.db.collection.reads
        for changes in ({"category_id": "99"}, {"type_key": "thobe"}, {"audience": "women"}):
            await self.error(self.read(cursor, **changes), "catalog_cursor_scope_mismatch", 409)
        other = paging.CatalogPager(NoDatabase(), "other-owner", KEYS, lambda: self.clock)
        await self.error(other.read(query(cursor), key_id="test-key", read_source=self.source,
                                     project_product=projection), "catalog_cursor_scope_mismatch", 409)
        await self.error(self.pager.read(query(cursor), key_id="second-key", read_source=self.source,
                                         project_product=projection), "catalog_cursor_scope_mismatch", 409)
        self.assertEqual(self.db.collection.reads, before_reads)

    async def test_expired_and_missing_snapshots_return_gone_not_empty_success(self):
        cursor = (await self.read())["paging"]["next_cursor"]
        self.clock += paging.TTL_SECONDS
        await self.error(self.read(cursor), "catalog_cursor_expired", 410)
        self.assertEqual(self.db.collection.reads, 0)
        self.clock = NOW
        self.db.collection.documents.clear()
        await self.error(self.read(cursor), "catalog_snapshot_missing", 410)

    async def test_snapshot_contains_only_order_identity_metadata_and_ttl_is_lazy(self):
        self.assertEqual(self.db.accesses, 0)
        result = await self.read()
        document = next(iter(self.db.collection.documents.values()))
        self.assertEqual(set(document), paging.SNAPSHOT_FIELDS)
        self.assertEqual(document["ranked_ids"], [str(i) for i in range(12, 0, -1)])
        self.assertEqual(document["expires_at"], datetime.fromtimestamp(NOW + 900, timezone.utc))
        self.assertEqual(self.db.collection.indexes, [
            ([("expires_at", 1)], {"expireAfterSeconds": 0, "name": "whatsapp_catalog_snapshots_expiry_v1"})])
        self.assertNotIn(PRIVATE, json.dumps(document, default=str))
        self.assertNotIn(PRIVATE, json.dumps(result))
        self.assertNotIn(KEY.decode(), json.dumps(document, default=str))

    async def test_atomic_slots_limit_concurrent_snapshots_and_expired_slot_reuse(self):
        self.source = Source([product(1)])
        with patch.object(paging, "MAX_ACTIVE_SNAPSHOTS", 2), patch.object(paging.secrets, "token_hex", return_value="a" * 32):
            results = await asyncio.gather(self.read(), self.read(), self.read(), return_exceptions=True)
            successes = [result for result in results if isinstance(result, dict)]
            failures = [result for result in results if isinstance(result, paging.CatalogPageError)]
            self.assertEqual(len(successes), 2)
            self.assertEqual([failure.code for failure in failures], ["catalog_snapshot_capacity"])
            self.assertEqual(len(self.db.collection.documents), 2)
            self.clock += paging.TTL_SECONDS
            result = await self.read()
            self.assertTrue(result["paging"]["exhausted"])
            self.assertEqual(len(self.db.collection.documents), 2)

    async def test_database_failure_and_corrupt_snapshot_are_safe_errors(self):
        self.db.collection.fail = True
        await self.error(self.read(), "catalog_snapshot_unavailable", 503)
        self.db.collection.fail = False
        cursor = (await self.read())["paging"]["next_cursor"]
        next(iter(self.db.collection.documents.values()))["raw_product"] = PRIVATE
        await self.error(self.read(cursor), "catalog_snapshot_unavailable", 503)

    async def test_overall_timeout_covers_detail_reads_and_keeps_cursor_retryable(self):
        first = await self.read()
        cursor = first["paging"]["next_cursor"]
        self.source.delay_details = True
        with patch.object(paging, "READ_TIMEOUT_SECONDS", 0.01):
            await self.error(self.read(cursor), "catalog_read_timeout", 503)
        self.source.delay_details = False
        response = await self.read(cursor)
        self.assertEqual(response["products"][0]["product_id"], "7")
        self.assertEqual(self.db.collection.writes, 1)

    async def test_source_limits_and_response_limit_fail_closed(self):
        for changes in ({"totalPages": 101}, {"total": 5001}, {"perPage": 51}):
            self.source.bad_page = (1, lambda page, changes=changes: page["pagination"].update(changes))
            await self.error(self.read(), "catalog_source_incomplete", 503)
        self.assertEqual(self.db.accesses, 0)
        self.source.bad_page = None
        def large(row, **kwargs):
            return {**projection(row, **kwargs), "description_public": "x" * 20000}
        await self.error(self.pager.read(query(), key_id="test-key", read_source=self.source,
                                         project_product=large), "catalog_response_too_large", 503)

    async def test_runtime_module_does_not_import_repository_scripts(self):
        code = (DIRECTORY / "whatsapp_catalog_paging.py").read_text()
        self.assertNotIn("from scripts", code)
        self.assertNotIn("import scripts", code)
        self.assertTrue(paging.readiness.audit({"category_id": CATEGORY, "pages": []})["ready"] is False)


if __name__ == "__main__":
    unittest.main()
