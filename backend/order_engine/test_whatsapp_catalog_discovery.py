"""Signed discovery contract over synthetic sources, never a semantic-model test.

Candidate pages deliberately require the consumer to verify the requested
meaning. These checks do not send WhatsApp messages or use a live catalog.
"""
import asyncio
import base64
import copy
import hashlib
import hmac
import json
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.order_engine import whatsapp_catalog_route as route
from backend.order_engine import whatsapp_catalog_paging as paging
from backend.order_engine import whatsapp_stage_service_auth as auth
from backend.order_engine.test_whatsapp_catalog_route import KEY, KID, NOW, product, signed
from backend.order_engine.test_whatsapp_catalog_scope_route import MemorySnapshots, NoDatabase
from backend.order_engine.whatsapp_catalog_paging import CatalogPager, PUBLIC_PRODUCT_FIELDS
from backend.order_engine.whatsapp_stage_service_auth import CATALOG_PATH


CATEGORY = "278136242"
OTHER_CATEGORY = "14361890"
PRIVATE = "SYNTHETIC_PRIVATE_COST_CUSTOMER_TOKEN"
SOURCE_ORDER = "source_catalog_order_v1"
BESTSELLING = "bestselling_v1"
STRICT_ORDER = "newest_then_bestselling_v1"


def candidate(identifier, **changes):
    row = product(
        id=identifier, name="فروة شتوية رجالية",
        urls={"customer": "https://amasi-sa.com/ar/product/p" + str(identifier)},
        description="<p>فروة للرجال مبطنة، الاسم حسب خيارات المنتج.</p>",
        categories=[{"id": int(CATEGORY), "name": "ملابس شتوية", "status": "active"}],
        supplier_cost=PRIVATE, customer_mobile=PRIVATE, secret_token=PRIVATE,
    )
    row.update(changes)
    return row


def query(cursor=None, **changes):
    payload = {
        "action": "search_candidates", "scope": {"kind": "catalog"},
        "intent": "اشتي فروات شتوية رجالية غير اللي قبل", "order": SOURCE_ORDER,
        "cursor": cursor,
    }
    payload.update(changes)
    return payload


def wire_bytes(payload):
    # UTF-8 tests exercise byte bounds independently of JSON escape expansion.
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")


class SyntheticCatalog:
    def __init__(self, rows, *, size=4):
        self.rows = copy.deepcopy(rows)
        self.details = {str(row["id"]): copy.deepcopy(row) for row in rows}
        self.size = size
        self.calls = []
        self.category_status = "active"
        self.bad_page = None
        self.failure_page = None

    async def __call__(self, _db, owner, method, url):
        assert owner == "test_tenant" and method == "GET"
        self.calls.append(url)
        parts = urlsplit(url)
        if parts.path.startswith("/categories/"):
            identifier = parts.path.rsplit("/", 1)[1]
            return {"status": 200, "success": True, "data": {
                "id": int(identifier), "name": "ملابس شتوية", "status": self.category_status,
                "customer_mobile": PRIVATE,
            }}
        if parts.path == "/products":
            args = parse_qs(parts.query)
            assert set(args) in ({"page", "per_page", "status"},
                                 {"page", "per_page", "status", "category"})
            assert args["per_page"] == ["50"] and args["status"] == ["sale"]
            number = int(args["page"][0])
            if number == self.failure_page:
                raise RuntimeError(PRIVATE)
            rows = self.rows
            if "category" in args:
                wanted = args["category"][0]
                rows = [row for row in rows if any(
                    str(item["id"]) == wanted for item in row.get("categories", []))]
            selected = rows[(number - 1) * self.size:number * self.size]
            response = {"status": 200, "success": True, "data": copy.deepcopy(selected),
                        "pagination": {"count": len(selected), "total": len(rows),
                                       "perPage": self.size, "currentPage": number,
                                       "totalPages": (len(rows) + self.size - 1) // self.size}}
            if self.bad_page and self.bad_page[0] == number:
                self.bad_page[1](response)
            return response
        if parts.path.startswith("/products/"):
            return {"status": 200, "success": True,
                    "data": copy.deepcopy(self.details[parts.path.rsplit("/", 1)[1]])}
        raise AssertionError("unexpected_source_path")


class CatalogDiscoveryRouteTest(unittest.TestCase):
    def client(self, repository=None, *, rate_limit=None, claim_nonce=None):
        repository = repository if repository is not None else MemorySnapshots()
        app = FastAPI()
        legacy_factory = lambda db, owner, keys, now: CatalogPager(
            db, owner, keys, now, repository=repository)
        with ExitStack() as stack:
            stack.enter_context(patch.object(route, "CatalogPager", side_effect=legacy_factory))
            discovery = getattr(route, "CatalogDiscoveryPager", None)
            if discovery is not None:
                stack.enter_context(patch.object(
                    route, "CatalogDiscoveryPager",
                    side_effect=lambda db, owner, keys, now: discovery(
                        db, owner, keys, now, repository=repository)))
            app.include_router(route.make_whatsapp_catalog_router(
                db=NoDatabase(), fixed_owner_id="test_tenant", active_keys={KID: KEY},
                claim_nonce=claim_nonce or (lambda *_: True), rate_limit=rate_limit,
                now_fn=lambda: NOW), prefix="/api")
        return TestClient(app)

    def post(self, payload, provider, *, client=None, headers=None):
        body = wire_bytes(payload)
        with patch.object(route, "call_salla", provider):
            return (client or self.client()).post(
                CATALOG_PATH, content=body, headers=signed(body) if headers is None else headers)

    def success(self, payload, source, *, client=None):
        response = self.post(payload, source, client=client)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    @staticmethod
    def identifiers(response):
        return [item["product"]["product_id"] for item in response["candidates"]]

    def test_catalog_discovery_needs_no_matching_category_or_ranking_fields(self):
        source = SyntheticCatalog([candidate(1)])
        result = self.success(query(), source)
        self.assertEqual(result["schema"], "amasi_verified_salla_catalog_candidates_v1")
        self.assertEqual(result["scope"], {"kind": "catalog", "category_id": None,
                                          "category_name": None, "category_verified": False})
        self.assertIs(result["semantic_match_verified"], False)
        self.assertIs(result["semantic_match_required"], True)
        self.assertIs(result["paging"]["semantic_count_verified"], False)
        self.assertEqual(result["paging"]["order"], SOURCE_ORDER)
        self.assertEqual(result["paging"]["candidate_count"], 1)
        self.assertFalse(any(url.startswith("/categories/") for url in source.calls))
        item = result["candidates"][0]
        self.assertEqual(set(item), {"product", "categories"})
        self.assertEqual(set(item["product"]), PUBLIC_PRODUCT_FIELDS)
        self.assertEqual(item["product"], route.public_salla_product(
            source.details["1"], fetched_at=NOW, detailed=False))
        self.assertEqual(item["product"]["image_urls"], ["https://cdn.salla.sa/product.png"])
        self.assertEqual(item["product"]["display_price_sar"], "106.92")
        self.assertIs(item["product"]["options_verified"], False)

    def test_free_intent_accepts_dialects_plurals_and_unlisted_product_types(self):
        for intent in ("اشتي فروات شتويه رجاليه 5 اشكال", "رسلي اشكال غير هذي",
                       "أبغى سلسال نسائي بحرف العين", "وريني أكواب قهوة للسفر",
                       "هل عندكم هدية تنفع لخريجة؟"):
            with self.subTest(intent=intent):
                source = SyntheticCatalog([candidate(1)])
                result = self.success(query(intent=intent), source)
                self.assertEqual(self.identifiers(result), ["1"])
                self.assertIs(result["semantic_match_verified"], False)
                for url in source.calls:
                    args = parse_qs(urlsplit(url).query)
                    self.assertNotIn("keyword", args)
                    self.assertNotIn("category", args)
                    self.assertNotIn(intent, url)

    def test_candidates_include_alternate_memberships_and_no_supplied_category_facts(self):
        rows = [candidate(1), candidate(2, categories=[{"id": int(OTHER_CATEGORY),
                                                      "name": "هدايا", "status": "active"}]),
                candidate(3, categories=[{"id": int(OTHER_CATEGORY), "name": "Unverified category name"}]),
                candidate(4, categories=[]), candidate(5)]
        rows[-1].pop("categories")
        result = self.success(query(), SyntheticCatalog(rows))
        self.assertEqual(self.identifiers(result), ["1", "2", "3", "4", "5"])
        self.assertEqual([item["categories"] for item in result["candidates"]], [
            [{"id": CATEGORY, "name": "ملابس شتوية"}],
            [{"id": OTHER_CATEGORY, "name": "هدايا"}],
            [{"id": OTHER_CATEGORY, "name": None}], [], [],
        ])

    def test_category_visibility_omits_hidden_facts_and_unverified_names_without_lookup(self):
        hidden_name = "SYNTHETIC_HIDDEN_CATEGORY_NAME"
        unknown_name = "SYNTHETIC_UNVERIFIED_CATEGORY_NAME"
        unknown_id = "14361891"
        source = SyntheticCatalog([candidate(1, categories=[
            {"id": int(CATEGORY), "name": "ملابس شتوية", "status": "active"},
            {"id": int(OTHER_CATEGORY), "name": hidden_name, "status": "hidden"},
            {"id": int(unknown_id), "name": unknown_name},
        ])])
        result = self.success(query(), source)
        self.assertEqual(result["candidates"][0]["categories"], [
            {"id": CATEGORY, "name": "ملابس شتوية"},
            {"id": unknown_id, "name": None},
        ])
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(hidden_name, serialized)
        self.assertNotIn(OTHER_CATEGORY, serialized)
        self.assertNotIn(unknown_name, serialized)
        self.assertFalse(any(url.startswith("/categories/") for url in source.calls))

    def test_source_order_reads_every_page_then_returns_five_five_two_without_repeats(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 13)])
        repository = MemorySnapshots()
        client = self.client(repository)
        result = self.success(query(), source, client=client)
        snapshot = result["paging"]["snapshot_id"]
        ids, sizes = [], []
        for _ in range(3):
            ids.extend(self.identifiers(result))
            sizes.append(len(result["candidates"]))
            self.assertEqual(result["paging"]["snapshot_id"], snapshot)
            self.assertEqual(result["paging"]["candidate_count"], 12)
            self.assertIs(result["paging"]["source_complete"], True)
            self.assertIs(result["paging"]["semantic_count_verified"], False)
            if result["paging"]["exhausted"]:
                break
            result = self.success(query(result["paging"]["next_cursor"]), source, client=client)
        self.assertEqual(sizes, [5, 5, 2])
        self.assertEqual(ids, [str(i) for i in range(1, 13)])
        self.assertEqual(len(set(ids)), 12)
        self.assertIsNone(result["paging"]["next_cursor"])
        self.assertEqual(result["paging"]["position"], 12)
        self.assertEqual(len(repository.documents), 1)
        list_reads = [url for url in source.calls if url.startswith("/products?")]
        self.assertEqual(len(list_reads), 3)
        self.assertTrue(all(url.startswith("/products?") for url in source.calls[:3]))

    def test_requested_product_after_unrelated_first_five_remains_reachable_by_cursor(self):
        # This proves candidate reachability, not model matching or a claim
        # that the first five raw candidates should be shown to a customer.
        unrelated = [candidate(i, name="علبة تغليف هدايا",
                               description="علبة فارغة لتغليف الهدايا.",
                               categories=[{"id": int(OTHER_CATEGORY), "name": "التغليف", "status": "active"}])
                     for i in range(1, 12)]
        source = SyntheticCatalog(unrelated + [candidate(12)])
        client = self.client()
        first = self.success(query(intent="اشتي فروة رجالية"), source, client=client)
        self.assertEqual(self.identifiers(first), ["1", "2", "3", "4", "5"])
        self.assertTrue(all(item["product"]["name"] == "علبة تغليف هدايا"
                            for item in first["candidates"]))
        self.assertIs(first["semantic_match_verified"], False)
        self.assertIs(first["semantic_match_required"], True)
        self.assertIs(first["paging"]["semantic_count_verified"], False)
        self.assertIs(first["paging"]["exhausted"], False)
        self.assertEqual(first["paging"]["candidate_count"], 12)
        self.assertIsInstance(first["paging"]["next_cursor"], str)
        second = self.success(query(first["paging"]["next_cursor"], intent="اشتي فروة رجالية"),
                              source, client=client)
        third = self.success(query(second["paging"]["next_cursor"], intent="اشتي فروة رجالية"),
                             source, client=client)
        self.assertEqual(self.identifiers(second), ["6", "7", "8", "9", "10"])
        self.assertEqual(self.identifiers(third), ["11", "12"])
        self.assertEqual(third["candidates"][-1]["product"]["name"], "فروة شتوية رجالية")
        self.assertIs(third["paging"]["exhausted"], True)
        self.assertIsNone(third["paging"]["next_cursor"])
        self.assertEqual(source.calls.count("/products/12"), 1)

    def test_exact_product_lookup_reads_id_outside_first_five_without_list_search(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 13)])
        repository = MemorySnapshots()
        client = self.client(repository)
        first = self.success(query(), source, client=client)
        self.assertEqual(self.identifiers(first), ["1", "2", "3", "4", "5"])
        snapshots_before = copy.deepcopy(repository.documents)
        source.calls.clear()
        # A consumer may obtain this ID from an official product URL. URL
        # parsing and photo recognition are not performed by this endpoint.
        response = self.success({"action": "product", "product_id": "12"}, source, client=client)
        self.assertEqual(source.calls, ["/products/12"])
        self.assertEqual(response["schema"], "amasi_verified_salla_catalog_v1")
        self.assertEqual(response["products"], [route.public_salla_product(
            source.details["12"], fetched_at=NOW, detailed=True)])
        self.assertEqual(response["products"][0]["product_id"], "12")
        self.assertEqual(response["products"][0]["source"], "verified_salla_mezan_read_v1")
        self.assertEqual(repository.documents, snapshots_before)

    def test_bestselling_sorts_globally_across_pages_with_numeric_id_ties(self):
        ids = [100, 9, 20, 3, 200, 4]
        sold = [1, 55, 2, 55, 100, 5]
        source = SyntheticCatalog([candidate(i, sold_quantity=s) for i, s in zip(ids, sold)], size=2)
        client = self.client()
        first = self.success(query(order=BESTSELLING), source, client=client)
        second = self.success(query(first["paging"]["next_cursor"], order=BESTSELLING), source, client=client)
        self.assertEqual(self.identifiers(first) + self.identifiers(second), ["200", "3", "9", "4", "20", "100"])
        self.assertEqual(first["paging"]["order"], BESTSELLING)
        self.assertEqual(len([url for url in source.calls if url.startswith("/products?")]), 3)

    def test_bestselling_requires_nonnegative_integer_sales_for_every_source_row(self):
        for invalid in (None, -1, True, "6", 1.5):
            with self.subTest(invalid=invalid):
                rows = [candidate(1, sold_quantity=100), candidate(2, sold_quantity=invalid)]
                source = SyntheticCatalog(rows, size=1)
                repository = MemorySnapshots()
                response = self.post(query(order=BESTSELLING), source, client=self.client(repository))
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["detail"], "catalog_order_evidence_missing")
                self.assertEqual(repository.documents, {})

    def test_strict_order_rejects_missing_original_dates_before_snapshot_storage(self):
        source = SyntheticCatalog([candidate(1, sold_quantity=10, updated_at="2026-11-29T00:00:00Z")])
        repository = MemorySnapshots()
        response = self.post(query(order=STRICT_ORDER), source, client=self.client(repository))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"], "catalog_order_evidence_missing")
        self.assertEqual(repository.documents, {})

    def test_strict_order_uses_creation_then_sales_then_numeric_id(self):
        rows = [candidate(9, created_at="2026-11-29T00:00:00Z", sold_quantity=10),
                candidate(2, created_at="2026-11-29T00:00:00Z", sold_quantity=10),
                candidate(8, created_at="2026-11-28T00:00:00Z", sold_quantity=999),
                candidate(5, created_at="2026-11-29T00:00:00Z", sold_quantity=50)]
        result = self.success(query(order=STRICT_ORDER), SyntheticCatalog(rows, size=2))
        self.assertEqual(self.identifiers(result), ["5", "2", "9", "8"])

    def test_cursor_binds_intent_scope_and_order_before_any_source_read(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 8)])
        client = self.client()
        first = self.success(query(), source, client=client)
        cursor = first["paging"]["next_cursor"]
        for changes in ({"intent": "اشتي سلاسل نسائية"},
                        {"scope": {"kind": "category", "category_id": CATEGORY}},
                        {"order": BESTSELLING}):
            with self.subTest(changes=changes):
                forbidden_source = AsyncMock()
                response = self.post(query(cursor, **changes), forbidden_source, client=client)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["detail"], "catalog_cursor_scope_mismatch")
                forbidden_source.assert_not_awaited()

    def test_intent_is_trimmed_consistently_for_continuation(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 7)])
        client = self.client()
        first = self.success(query(intent="  اشتي فروات رجالي  "), source, client=client)
        second = self.success(query(first["paging"]["next_cursor"], intent="اشتي فروات رجالي"), source, client=client)
        self.assertEqual(self.identifiers(second), ["6"])

    def test_snapshot_cursor_and_response_never_store_or_echo_raw_intent_or_private_rows(self):
        intent = "اشتي فروة من غير اللي قبل synthetic-private-intent-842"
        repository = MemorySnapshots()
        source = SyntheticCatalog([candidate(i) for i in range(1, 7)])
        result = self.success(query(intent=intent), source, client=self.client(repository))
        stored = next(iter(repository.documents.values()))
        self.assertNotEqual(stored["schema"], "amasi_whatsapp_catalog_snapshot_v1")
        self.assertEqual(stored["ranked_ids"], [str(i) for i in range(1, 7)])
        cursor = result["paging"]["next_cursor"]
        cursor_payload = base64.urlsafe_b64decode(cursor.split(".")[0] + "=" * (-len(cursor.split(".")[0]) % 4)).decode()
        for blob in (json.dumps(result, ensure_ascii=False), json.dumps(stored, ensure_ascii=False, default=str), cursor_payload):
            self.assertNotIn(intent, blob)
            self.assertNotIn("synthetic-private-intent-842", blob)
            self.assertNotIn(PRIVATE, blob)
        for key in ("intent", "products", "candidates", "description", "price", "secret_token"):
            self.assertNotIn(key, stored)

    def test_query_contract_rejects_unknown_fields_scope_and_unsafe_intents_before_source(self):
        invalid = [query(extra=True), query(intent="x"), query(intent="  "),
                   query(intent=True), query(intent="ا" * 281), query(intent="😀" * 257),
                   query(intent="فرو\nات"), query(intent="فرو\x7fات"),
                   query(intent="فرو\u0085ات"), query(intent="فرو\ud800ات"),
                   query(order="random"), query(scope={"kind": "all"}),
                   query(scope={"kind": "catalog", "category_id": CATEGORY}),
                   query(scope={"kind": "category", "category_id": int(CATEGORY)}),
                   query(scope={"kind": "category", "category_id": "0" + CATEGORY}),
                   query(cursor="")]
        missing = query()
        missing.pop("intent")
        invalid.append(missing)
        for payload in invalid:
            with self.subTest(payload=repr(payload)):
                source = AsyncMock()
                response = self.post(payload, source)
                self.assertEqual(response.status_code, 400, response.text)
                source.assert_not_awaited()
        self.assertEqual(self.success(query(intent="😀" * 256), SyntheticCatalog([candidate(1)]))["paging"]["candidate_count"], 1)

    def test_standard_escaped_long_intents_can_continue_without_reinterpreting_content(self):
        for intent, changed in (("ا" * 280, "ا" * 279 + "ب"),
                                ("😀" * 256, "😀" * 255 + "😁")):
            with self.subTest(character=intent[0]):
                source = SyntheticCatalog([candidate(i) for i in range(1, 7)])
                client = self.client()
                body = json.dumps(query(intent=intent), ensure_ascii=True,
                                  separators=(",", ":")).encode("ascii")
                with patch.object(route, "call_salla", source):
                    response = client.post(CATALOG_PATH, content=body, headers=signed(body))
                self.assertEqual(response.status_code, 200, response.text)
                first = response.json()
                self.assertEqual(self.identifiers(first), ["1", "2", "3", "4", "5"])
                cursor = first["paging"]["next_cursor"]
                body = json.dumps(query(cursor, intent=intent), ensure_ascii=True,
                                  separators=(",", ":")).encode("ascii")
                self.assertGreater(len(body), 2048)
                self.assertLessEqual(len(body), 4096)
                with patch.object(route, "call_salla", source):
                    response = client.post(CATALOG_PATH, content=body, headers=signed(body))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.identifiers(response.json()), ["6"])
                # Escaping is transport only: a different final character must
                # remain a different intent binding, even at the maximum size.
                body = json.dumps(query(cursor, intent=changed), ensure_ascii=True,
                                  separators=(",", ":")).encode("ascii")
                forbidden_source = AsyncMock()
                with patch.object(route, "call_salla", forbidden_source):
                    response = client.post(CATALOG_PATH, content=body, headers=signed(body))
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["detail"], "catalog_cursor_scope_mismatch")
                forbidden_source.assert_not_awaited()
                self.assertFalse(any("keyword" in parse_qs(urlsplit(url).query)
                                     for url in source.calls))

    def test_authentic_per_path_byte_limits_catalog_4096_and_orders_2048(self):
        initial = wire_bytes(query())
        body = initial + b" " * (4096 - len(initial))
        source = SyntheticCatalog([candidate(1)])
        with patch.object(route, "call_salla", source):
            response = self.client().post(CATALOG_PATH, content=body, headers=signed(body))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.identifiers(response.json()), ["1"])

        oversized = body + b" "
        forbidden_source = AsyncMock()
        nonce_claim = Mock(return_value=True)
        with patch.object(route, "call_salla", forbidden_source):
            response = self.client(claim_nonce=nonce_claim).post(
                CATALOG_PATH, content=oversized, headers=signed(oversized))
        self.assertEqual(response.status_code, 401, response.text)
        forbidden_source.assert_not_awaited()
        nonce_claim.assert_not_called()

        # Check every supported service path with a fresh authentic HMAC for
        # the exact body/path, so an over-limit rejection cannot be explained
        # by a stale signature. Order handlers themselves are outside scope.
        for path in (auth.CATALOG_PATH, auth.EXPECTED_PATH, auth.ATTESTED_PATH,
                     auth.SENDER_ORDERS_PATH, auth.NUMBER_STAGE_PATH):
            limit = 4096 if path == auth.CATALOG_PATH else 2048
            for size in (limit, limit + 1):
                with self.subTest(path=path, size=size):
                    payload = b"{}" + b" " * (size - 2)
                    headers = signed(payload)
                    message = "\n".join(("POST", path, str(NOW),
                                         headers["x-amasi-nonce"], KID,
                                         hashlib.sha256(payload).hexdigest())).encode("ascii")
                    claim = Mock(return_value=True)
                    args = {"method": "POST", "path": path, "body": payload,
                            "timestamp": str(NOW), "nonce": headers["x-amasi-nonce"],
                            "key_id": KID, "signature": hmac.new(KEY, message, hashlib.sha256).hexdigest(),
                            "active_keys": {KID: KEY}, "claim_nonce": claim,
                            "now": NOW, "expected_path": path}
                    if size == limit:
                        auth.verify_stage_service_request(**args)
                        claim.assert_called_once()
                    else:
                        with self.assertRaisesRegex(auth.StageServiceUnauthorized, "^service_unauthorized$"):
                            auth.verify_stage_service_request(**args)
                        claim.assert_not_called()

    def test_explicit_category_scope_is_preserved_and_moved_product_never_widens_it(self):
        rows = [candidate(i) for i in range(1, 8)] + [candidate(99, categories=[{"id": int(OTHER_CATEGORY)}])]
        source = SyntheticCatalog(rows)
        client = self.client()
        scope = {"kind": "category", "category_id": CATEGORY}
        first = self.success(query(scope=scope), source, client=client)
        self.assertEqual(first["scope"], {**scope, "category_name": "ملابس شتوية", "category_verified": True})
        source.details["6"]["categories"] = [{"id": int(OTHER_CATEGORY)}]
        second = self.success(query(first["paging"]["next_cursor"], scope=scope), source, client=client)
        self.assertEqual(self.identifiers(second), ["7"])
        self.assertNotIn("/products/99", source.calls)
        for url in source.calls:
            if url.startswith("/products?"):
                self.assertEqual(parse_qs(urlsplit(url).query)["category"], [CATEGORY])

    def test_hidden_category_cannot_become_catalog_wide_on_continuation(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 8)])
        client = self.client()
        scope = {"kind": "category", "category_id": CATEGORY}
        first = self.success(query(scope=scope), source, client=client)
        source.calls.clear()
        source.category_status = "hidden"
        response = self.post(query(first["paging"]["next_cursor"], scope=scope), source, client=client)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(source.calls, ["/categories/" + CATEGORY])

    def test_continuation_and_replay_refresh_stock_price_and_current_memberships(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 9)])
        client = self.client()
        first = self.success(query(), source, client=client)
        cursor = first["paging"]["next_cursor"]
        source.details["6"]["status"] = "out"
        source.details["7"].update(pre_tax_price={"amount": 200, "currency": "SAR"},
                                   tax={"amount": 40, "currency": "SAR"},
                                   taxed_price={"amount": 240, "currency": "SAR"},
                                   categories=[{"id": int(OTHER_CATEGORY), "name": "هدايا", "status": "active"}])
        second = self.success(query(cursor), source, client=client)
        self.assertEqual(self.identifiers(second), ["7", "8"])
        self.assertEqual(second["candidates"][0]["product"]["display_price_sar"], "240.00")
        self.assertEqual(second["candidates"][0]["categories"], [{"id": OTHER_CATEGORY, "name": "هدايا"}])
        source.details["7"].update(pre_tax_price={"amount": 250, "currency": "SAR"},
                                   tax={"amount": 50, "currency": "SAR"},
                                   taxed_price={"amount": 300, "currency": "SAR"})
        source.details["8"]["quantity"] = 0
        replay = self.success(query(cursor), source, client=client)
        self.assertEqual(self.identifiers(replay), ["7"])
        self.assertEqual(replay["candidates"][0]["product"]["display_price_sar"], "300.00")
        self.assertEqual(second["paging"]["snapshot_id"], replay["paging"]["snapshot_id"])

    def test_incomplete_or_over_limit_source_fails_before_snapshot_and_details(self):
        for change in ({"total": 5001, "totalPages": 1251}, {"totalPages": 101}, {"count": 3}):
            with self.subTest(change=change):
                source = SyntheticCatalog([candidate(i) for i in range(1, 7)])
                source.bad_page = (1, lambda response: response["pagination"].update(change))
                repository = MemorySnapshots()
                response = self.post(query(), source, client=self.client(repository))
                self.assertEqual(response.status_code, 503, response.text)
                self.assertEqual(response.json()["detail"], "catalog_source_incomplete")
                self.assertEqual(repository.documents, {})
                self.assertFalse(any(url.startswith("/products/") for url in source.calls))

    def test_later_source_failure_is_not_reported_as_empty_success_or_saved_partial_order(self):
        source = SyntheticCatalog([candidate(i) for i in range(1, 9)])
        source.failure_page = 2
        repository = MemorySnapshots()
        response = self.post(query(), source, client=self.client(repository))
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["detail"], "catalog_source_unavailable")
        self.assertNotIn(PRIVATE, response.text)
        self.assertEqual(repository.documents, {})

    def test_complete_empty_catalog_is_explicitly_exhausted_without_semantic_count_claim(self):
        source = SyntheticCatalog([])
        result = self.success(query(), source)
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["paging"]["candidate_count"], 0)
        self.assertEqual(result["paging"]["position"], 0)
        self.assertIs(result["paging"]["source_complete"], True)
        self.assertIs(result["paging"]["exhausted"], True)
        self.assertIs(result["paging"]["semantic_count_verified"], False)
        self.assertIsNone(result["paging"]["next_cursor"])
        self.assertEqual(len(source.calls), 1)

    def test_read_deadline_rejects_stalled_source_without_partial_snapshot(self):
        async def stalled(*_args):
            await asyncio.sleep(0.1)
            raise AssertionError("source_read_should_have_been_cancelled")

        source = AsyncMock(side_effect=stalled)
        repository = MemorySnapshots()
        with patch.object(paging, "READ_TIMEOUT_SECONDS", 0.005):
            response = self.post(query(), source, client=self.client(repository))
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["detail"], "catalog_read_timeout")
        self.assertEqual(repository.documents, {})
        source.assert_awaited_once()

    def test_authentication_nonce_and_rate_limits_reject_before_source_and_database(self):
        payload = query()
        bad_signature = signed(wire_bytes(payload))
        bad_signature["x-amasi-signature"] = "0" * 64
        for headers, client, status in (
            (bad_signature, self.client(), 401),
            (None, self.client(claim_nonce=lambda *_: False), 401),
            (None, self.client(rate_limit=lambda *_: False), 429),
        ):
            with self.subTest(status=status):
                source = AsyncMock()
                response = self.post(payload, source, headers=headers, client=client)
                self.assertEqual(response.status_code, status, response.text)
                source.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
