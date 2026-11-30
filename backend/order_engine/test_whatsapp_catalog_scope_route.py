"""Signed HTTP boundary and live-fact projection, using synthetic sources only."""
import asyncio
import copy
import json
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.order_engine import whatsapp_catalog_route as route
from backend.order_engine import whatsapp_catalog_scope as scoped
from backend.order_engine.whatsapp_catalog_paging import CatalogPager, CatalogPageError
from backend.order_engine.test_whatsapp_catalog_route import (
    product, signed, NOW, KEY, KID,
)
from backend.order_engine.whatsapp_stage_service_auth import CATALOG_PATH

CATEGORY = "278136242"
PRODUCT_ID = "963652299"


def category(identifier=CATEGORY, **changes):
    row = {"id": int(identifier), "name": "فروات رجالي", "parent_id": 14361890,
           "status": "active", "cost_price": "private", "customer_email": "private"}
    row.update(changes)
    return row


def envelope(data):
    return {"status": 200, "success": True, "data": data}


def page(rows, *, number=1, total=None):
    total = len(rows) if total is None else total
    return {**envelope(rows), "pagination": {
        "count": len(rows), "total": total, "perPage": 50, "currentPage": number,
        "totalPages": max(1, (total + 49) // 50),
    }}


def scoped_product(**changes):
    return product(categories=[{"id": int(CATEGORY)}], **changes)


class NoDatabase:
    def __getitem__(self, _key):
        raise AssertionError("unexpected_database_access")


class MemorySnapshots:
    """Repository seam; atomic Mongo behavior has a separate acceptance gate."""
    def __init__(self):
        self.documents = {}

    async def create(self, template):
        import hashlib
        identifier = "000-" + "1" * 32
        document = {**copy.deepcopy(template), "snapshot_id": identifier,
                    "_id": hashlib.sha256(template["owner_id"].encode()).hexdigest() + ":0"}
        self.documents[identifier] = document
        return copy.deepcopy(document)

    async def get(self, owner_id, identifier):
        document = self.documents.get(identifier)
        return copy.deepcopy(document) if document and document["owner_id"] == owner_id else None


class ScopedCatalogRouteTest(unittest.TestCase):
    def client(self, *, claim_nonce=None, rate_limit=None, repository=None):
        app = FastAPI()
        factory = lambda db, owner, keys, now: CatalogPager(db, owner, keys, now, repository=repository)
        with patch.object(route, "CatalogPager", side_effect=factory):
            app.include_router(route.make_whatsapp_catalog_router(
                db=NoDatabase(), fixed_owner_id="test_tenant", active_keys={KID: KEY},
                claim_nonce=claim_nonce or (lambda *_: True), rate_limit=rate_limit,
                now_fn=lambda: NOW), prefix="/api")
        return TestClient(app)

    def post(self, payload, provider, *, client=None, headers=None):
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = signed(body) if headers is None else headers
        with patch.object(route, "call_salla", provider):
            return (client or self.client()).post(CATALOG_PATH, content=body, headers=headers)

    def test_existing_v1_search_and_product_contract_unchanged(self):
        for action, field in (("search", {"keyword": "فروة"}), ("product", {"product_id": PRODUCT_ID})):
            with self.subTest(action=action):
                raw = product()
                fake = AsyncMock(return_value={"success": True, "data": [raw] if action == "search" else raw})
                response = self.post({"action": action, **field}, fake)
                self.assertEqual(response.status_code, 200, response.text)
                output = response.json()
                self.assertEqual(set(output), {"schema", "source_checked_at_utc", "products", "quote_required"})
                self.assertEqual(output["schema"], "amasi_verified_salla_catalog_v1")
                self.assertEqual(len(output["products"]), 1)
                self.assertEqual(len(output["products"][0]), 18)
                self.assertEqual(fake.await_count, 1)
                self.assertEqual(fake.await_args.args[1:3], ("test_tenant", "GET"))
                path = fake.await_args.args[3]
                if action == "search":
                    self.assertEqual(parse_qs(urlsplit(path).query),
                                     {"page": ["1"], "per_page": ["5"], "keyword": ["فروة"], "status": ["sale"]})
                else:
                    self.assertEqual(path, "/products/" + PRODUCT_ID)

    def test_new_actions_authentication_precedes_source_and_database(self):
        payloads = [
            {"action": "search_categories", "keyword": "فروات", "page": 1},
            {"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID},
            {"action": "search_page", "category_id": CATEGORY, "type_key": "fur", "audience": "men", "cursor": None},
        ]
        for payload in payloads:
            for mode in ("signature", "timestamp", "nonce"):
                with self.subTest(action=payload["action"], mode=mode):
                    body = json.dumps(payload, separators=(",", ":")).encode()
                    headers = signed(body)
                    if mode == "signature":
                        headers["x-amasi-signature"] = "0" * 64
                    elif mode == "timestamp":
                        headers["x-amasi-timestamp"] = str(NOW - 1000)
                    fake = AsyncMock()
                    response = self.post(payload, fake, headers=headers,
                                         client=self.client(claim_nonce=lambda *_: mode != "nonce"))
                    self.assertEqual(response.status_code, 401)
                    fake.assert_not_awaited()

    def test_signed_scope_tampering_blocked(self):
        payload = {"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID}
        headers = signed(json.dumps(payload, separators=(",", ":")).encode())
        payload["category_id"] = "777"
        fake = AsyncMock()
        self.assertEqual(self.post(payload, fake, headers=headers).status_code, 401)
        fake.assert_not_awaited()

    def test_rate_limit_still_covers_new_actions(self):
        fake = AsyncMock()
        response = self.post({"action": "search_categories", "keyword": "فروات", "page": 1}, fake,
                             client=self.client(rate_limit=lambda *_: False))
        self.assertEqual(response.status_code, 429)
        fake.assert_not_awaited()

    def test_query_bounds_reject_before_source(self):
        base = {"action": "search_categories", "keyword": "فروات", "page": 1}
        cases = [{**base, "page": True}, {**base, "page": 0}, {**base, "page": 101},
                 {**base, "keyword": "x"}, {**base, "keyword": "فرو\nات"},
                 {**base, "url": "https://other.invalid"},
                 {"action": "product_in_category", "category_id": 278136242, "product_id": PRODUCT_ID},
                 {"action": "product_in_category", "category_id": CATEGORY, "product_id": "../orders"}]
        for payload in cases:
            with self.subTest(payload=payload):
                fake = AsyncMock()
                self.assertEqual(self.post(payload, fake).status_code, 400)
                fake.assert_not_awaited()

    def test_hidden_source_page_is_not_false_exhaustion(self):
        hidden = [category(str(1000 + index), status="hidden") for index in range(50)]
        fake = AsyncMock(side_effect=[page(hidden, total=51), page([category()], number=2, total=51)])
        first = self.post({"action": "search_categories", "keyword": "فروات", "page": 1}, fake)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["categories"], [])
        self.assertEqual(first.json()["next_page"], 2)
        self.assertFalse(first.json()["source_exhausted"])
        second = self.post({"action": "search_categories", "keyword": "فروات", "page": 2}, fake)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["categories"], [{"id": CATEGORY, "name": "فروات رجالي", "parent_id": "14361890"}])
        self.assertTrue(second.json()["source_exhausted"])
        self.assertIsNone(second.json()["next_page"])
        self.assertTrue(second.json()["selection_required"])
        self.assertNotIn("private", second.text)

    def test_category_malformed_or_incomplete_source_is_error(self):
        good = page([category()])
        bad = [
            {**good, "success": 1}, {**good, "status": "200"},
            {**good, "pagination": {**good["pagination"], "count": 2}},
            {**good, "pagination": {**good["pagination"], "currentPage": 2}},
            page([category(), category()]), page([category(status="unknown")]),
            page([category(parent_id=True)]), page([category(name="<script>private</script>")]),
            page([category()], total=5001),
        ]
        for response in bad:
            with self.subTest(response=response):
                result = self.post({"action": "search_categories", "keyword": "فروات", "page": 1}, AsyncMock(return_value=response))
                self.assertEqual(result.status_code, 503, result.text)
                self.assertEqual(result.json(), {"detail": "catalog_source_incomplete"})

    def test_scoped_detail_fresh_public_price_and_multiple_membership(self):
        raw = scoped_product()
        raw["categories"].append({"id": 363554550})
        fake = AsyncMock(side_effect=[envelope(category()), envelope(raw)])
        result = self.post({"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID}, fake)
        self.assertEqual(result.status_code, 200, result.text)
        output = result.json()
        self.assertEqual(output["schema"], "amasi_verified_salla_scoped_product_v1")
        self.assertTrue(output["scope"]["category_verified"])
        self.assertTrue(output["scope"]["type_match_required"])
        item = output["products"][0]
        self.assertEqual(len(item), 18)
        self.assertEqual(item["display_price_sar"], "106.92")
        self.assertTrue(item["price_includes_tax"])
        self.assertTrue(item["options_verified"])
        self.assertEqual(item["image_urls"], ["https://cdn.salla.sa/product.png"])
        self.assertNotIn("private", result.text)
        self.assertEqual([call.args[3] for call in fake.await_args_list],
                         ["/categories/" + CATEGORY, "/products/" + PRODUCT_ID])

    def test_product_moved_outside_scope_or_parent_only_is_not_returned(self):
        for memberships in ([], [{"id": 777, "parent_id": int(CATEGORY)}]):
            raw = scoped_product()
            raw["categories"] = memberships
            fake = AsyncMock(side_effect=[envelope(category()), envelope(raw)])
            result = self.post({"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID}, fake)
            self.assertEqual(result.status_code, 404)
            self.assertEqual(result.json(), {"detail": "catalog_product_outside_scope"})

    def test_wrong_identity_or_malformed_membership_is_source_error(self):
        for changes in ({"id": 777}, {"categories": None}, {"categories": [{"id": True}]}):
            raw = scoped_product()
            raw.update(changes)
            fake = AsyncMock(side_effect=[envelope(category()), envelope(raw)])
            result = self.post({"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID}, fake)
            self.assertEqual(result.status_code, 503, result.text)
            self.assertEqual(result.json(), {"detail": "catalog_source_incomplete"})

    def test_hidden_or_wrong_category_stops_before_detail(self):
        for row in (category(status="hidden"), category(identifier="777")):
            fake = AsyncMock(return_value=envelope(row))
            result = self.post({"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID}, fake)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(fake.await_count, 1)

    def test_unavailable_detail_is_distinct_from_invalid_price_or_image(self):
        for changes, expected in (({"status": "hidden"}, 404), ({"quantity": 0}, 404),
                                  ({"taxed_price": None}, 503),
                                  ({"main_image": "https://other.invalid/image.png"}, 503)):
            fake = AsyncMock(side_effect=[envelope(category()), envelope(scoped_product(**changes))])
            result = self.post({"action": "product_in_category", "category_id": CATEGORY, "product_id": PRODUCT_ID}, fake)
            self.assertEqual(result.status_code, expected, result.text)

    def test_provider_exception_is_sanitized(self):
        fake = AsyncMock(side_effect=RuntimeError("secret_token private_customer"))
        result = self.post({"action": "search_categories", "keyword": "فروات", "page": 1}, fake)
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "catalog_source_unavailable"})

    def test_scoped_total_deadline_is_bounded(self):
        async def slow(*_args):
            await asyncio.sleep(0.1)
        with patch.object(scoped, "READ_TIMEOUT_SECONDS", 0.005):
            result = self.post({"action": "search_categories", "keyword": "فروات", "page": 1}, AsyncMock(side_effect=slow))
        self.assertEqual(result.json(), {"detail": "catalog_read_timeout"})

    def test_real_shape_missing_creation_rejected_before_database(self):
        rows = [{"id": 1000 + n, "categories": [{"id": int(CATEGORY)}], "sold_quantity": n,
                 "updated_at": "2026-11-01T00:00:00Z", "pinned_date": "2021-01-01T00:00:00Z"}
                for n in range(40)]
        fake = AsyncMock(side_effect=[envelope(category()), page(rows)])
        result = self.post({"action": "search_page", "category_id": CATEGORY,
                            "type_key": "fur", "audience": "men", "cursor": None}, fake)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json(), {"detail": "catalog_order_evidence_missing"})
        self.assertEqual(fake.await_count, 2)

    def test_signed_full_traversal_and_replay_preserve_order(self):
        rows = []
        for index in range(12):
            identifier = 1000 + index
            rows.append(scoped_product(id=identifier,
                urls={"customer": "https://amasi-sa.com/ar/fur/p" + str(identifier)},
                created_at="2026-01-01T00:00:00Z", sold_quantity=index))
        by_id = {str(row["id"]): row for row in rows}
        async def source(_db, owner, method, path):
            self.assertEqual((owner, method), ("test_tenant", "GET"))
            if path == "/categories/" + CATEGORY:
                return envelope(category())
            if path.startswith("/products?"):
                self.assertNotIn("keyword", parse_qs(urlsplit(path).query))
                return page(rows)
            return envelope(by_id[path.rsplit("/", 1)[1]])
        fake = AsyncMock(side_effect=source)
        client = self.client(repository=MemorySnapshots())
        payload = {"action": "search_page", "category_id": CATEGORY,
                   "type_key": "fur", "audience": "men", "cursor": None}
        first = self.post(payload, fake, client=client)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(len(first.json()["products"]), 5)
        payload["cursor"] = first.json()["paging"]["next_cursor"]
        second = self.post(payload, fake, client=client)
        self.assertEqual(second.status_code, 200, second.text)
        replay = self.post(payload, fake, client=client)
        self.assertEqual(second.json(), replay.json())
        payload["cursor"] = second.json()["paging"]["next_cursor"]
        last = self.post(payload, fake, client=client)
        self.assertEqual(last.status_code, 200, last.text)
        self.assertEqual(len(last.json()["products"]), 2)
        self.assertTrue(last.json()["paging"]["exhausted"])
        self.assertIsNone(last.json()["paging"]["next_cursor"])
        actual = [p["product_id"] for result in (first, second, last) for p in result.json()["products"]]
        self.assertEqual(actual, [str(n) for n in range(1011, 999, -1)])
        self.assertEqual(len(set(actual)), 12)
        self.assertTrue(last.json()["scope"]["type_match_required"])

    def test_pager_error_mapping_is_not_swallowed(self):
        payload = {"action": "search_page", "category_id": CATEGORY,
                   "type_key": "fur", "audience": "men", "cursor": "invalid"}
        fake = AsyncMock()
        with patch.object(CatalogPager, "read", AsyncMock(side_effect=CatalogPageError("catalog_cursor_expired"))):
            result = self.post(payload, fake)
        self.assertEqual(result.status_code, 410)
        self.assertEqual(result.json(), {"detail": "catalog_cursor_expired"})
        fake.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
