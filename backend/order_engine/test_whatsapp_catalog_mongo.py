"""Real local Mongo acceptance; synthetic source, no provider or application I/O.

Run only with scripts/verify_whatsapp_catalog_mongo.py. The runner permits
connections to 127.0.0.1:27017 only. Every test owns a fresh UUID database;
neither environment URIs nor production database names are accepted.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import json
import re
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import uuid

from motor.motor_asyncio import AsyncIOMotorClient

from backend.order_engine import whatsapp_catalog_paging as paging
from backend.order_engine.whatsapp_catalog_discovery import CatalogDiscoveryPager, SNAPSHOT_SCHEMA as DISCOVERY_SCHEMA
from backend.order_engine.whatsapp_catalog_route import public_salla_product


MONGO_URI = "mongodb://127.0.0.1:27017/?directConnection=true"
DATABASE_PATTERN = re.compile(r"whatsapp_catalog_test_[0-9a-f]{32}\Z", re.ASCII)
SENTINEL_COLLECTION = "unrelated_synthetic_control"
OWNER = "synthetic-catalog-owner"
OTHER_OWNER = "synthetic-other-owner"
CATEGORY = "278136242"
KEY_ID = "synthetic-mongo-key"
KEYS = {KEY_ID: b"synthetic-real-mongo-catalog-test-key-0001"}


def request(cursor=None):
    return {"action": "search_page", "category_id": CATEGORY,
            "type_key": "fur", "audience": "men", "cursor": cursor}


def template(now, *, owner=OWNER):
    return {"schema": paging.SNAPSHOT_SCHEMA, "owner_id": owner,
            "scope_hash": "a" * 64, "category_id": CATEGORY,
            "category_name": "قسم اصطناعي", "ranked_ids": ["900000001"],
            "ranked_at": now,
            "expires_at": datetime.fromtimestamp(now + paging.TTL_SECONDS, timezone.utc)}


class SyntheticSource:
    """Exact GET allowlist; returns full public product inputs to the real projector."""

    def __init__(self, *, scoped=True):
        self.scoped = scoped
        self.calls = []
        self.rows = []
        for number in range(1, 13):
            identifier = 900000000 + number
            self.rows.append({
                "id": identifier, "name": "فروة رجالية اصطناعية " + str(number),
                "categories": [{"id": int(CATEGORY)}],
                "created_at": f"2026-11-{number:02d}T10:00:00Z",
                "sold_quantity": number,
                "status": "sale", "quantity": 3, "unlimited_quantity": False,
                "price": {"amount": "100.00", "currency": "SAR"},
                "pre_tax_price": {"amount": "100.00", "currency": "SAR"},
                "tax": {"amount": "8.00", "currency": "SAR"},
                "taxed_price": {"amount": "108.00", "currency": "SAR"},
                "urls": {"customer": "https://amasi-sa.com/ar/synthetic/p" + str(identifier)},
                "images": [{"url": "https://cdn.salla.sa/synthetic/" + str(identifier) + ".jpg"}],
                "options": [], "supplier_cost": "SYNTHETIC_PRIVATE_COST",
                "customer_mobile": "SYNTHETIC_PRIVATE_CUSTOMER",
            })
        self.details = {str(row["id"]): copy.deepcopy(row) for row in self.rows}

    async def __call__(self, url):
        self.calls.append(url)
        if self.scoped and url == "/categories/" + CATEGORY:
            return {"status": 200, "success": True, "data": {
                "id": int(CATEGORY), "name": "قسم اصطناعي", "status": "active", "parent_id": None,
            }}
        parsed = urlsplit(url)
        if parsed.path == "/products":
            expected = {"page": ["1"], "per_page": ["50"], "status": ["sale"]}
            if self.scoped:
                expected["category"] = [CATEGORY]
            if parse_qs(parsed.query) != expected:
                raise AssertionError("unexpected_synthetic_product_query")
            return {"status": 200, "success": True, "data": copy.deepcopy(self.rows),
                    "pagination": {"count": 12, "total": 12, "perPage": 50,
                                   "currentPage": 1, "totalPages": 1}}
        if not parsed.query and url.startswith("/products/"):
            identifier = url.removeprefix("/products/")
            if identifier in self.details:
                return {"status": 200, "success": True, "data": copy.deepcopy(self.details[identifier])}
        raise AssertionError("unexpected_synthetic_source_path")


class RealMongoCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database_name = "whatsapp_catalog_test_" + uuid.uuid4().hex
        if not DATABASE_PATTERN.fullmatch(self.database_name):
            raise AssertionError("invalid_owned_test_database")
        self.client = AsyncIOMotorClient(
            MONGO_URI, connect=False, serverSelectionTimeoutMS=2000,
            connectTimeoutMS=1000, socketTimeoutMS=5000, tz_aware=True,
        )
        self.addCleanup(self.client.close)
        try:
            await self.client.admin.command("ping")
        except Exception:
            raise RuntimeError("real_mongo_required_at_127_0_0_1_27017") from None
        self.db = self.client[self.database_name]
        if await self.db.list_collection_names():
            raise AssertionError("generated_test_database_is_not_empty")
        self.sentinel = {"_id": "owned_test_control", "owner_token": uuid.uuid4().hex,
                         "value": {"unchanged": True, "purpose": "synthetic_catalog_isolation"}}
        await self.db[SENTINEL_COLLECTION].insert_one(copy.deepcopy(self.sentinel))
        self.addAsyncCleanup(self._drop_owned_database)
        # Keep BSON expiry dates in the future so TTL-monitor scheduling cannot
        # race deterministic tests. Expiry/reuse below advances the injected clock.
        self.clock = int(time.time()) + 60

    async def _drop_owned_database(self):
        if (not DATABASE_PATTERN.fullmatch(self.database_name)
                or self.db.name != self.database_name):
            raise AssertionError("refusing_unowned_database_cleanup")
        control = await self.db[SENTINEL_COLLECTION].find_one({"_id": self.sentinel["_id"]})
        if not control or control.get("owner_token") != self.sentinel["owner_token"]:
            raise AssertionError("test_database_ownership_changed")
        await self.client.drop_database(self.database_name)

    async def asyncTearDown(self):
        self.assertEqual(
            await self.db[SENTINEL_COLLECTION].find_one({"_id": self.sentinel["_id"]}),
            self.sentinel,
        )

    def pager(self, *, owner=OWNER, now_fn=None):
        return paging.CatalogPager(self.db, owner, KEYS, now_fn or (lambda: self.clock))

    async def read(self, pager, source, cursor=None):
        return await pager.read(request(cursor), key_id=KEY_ID,
                                read_source=source, project_product=public_salla_product)

    async def test_real_conditional_upsert_limits_nine_requests_to_three_slots(self):
        repositories = [paging.MongoSnapshotRepository(self.db), paging.MongoSnapshotRepository(self.db)]
        # Different snapshot identities, identical starting slot: force actual
        # Mongo unique-_id contention rather than relying on random slot choices.
        nonces = [f"{number:032x}" for number in range(1, 10)]
        with patch.object(paging, "MAX_ACTIVE_SNAPSHOTS", 3), \
                patch.object(paging.secrets, "token_hex", side_effect=nonces):
            results = await asyncio.wait_for(asyncio.gather(*(
                repositories[index % 2].create(template(self.clock)) for index in range(9)
            ), return_exceptions=True), timeout=20)
        successes = [value for value in results if type(value) is dict]
        failures = [value for value in results if isinstance(value, paging.CatalogPageError)]
        self.assertEqual(len(successes), 3, results)
        self.assertEqual(len(failures), 6, results)
        self.assertTrue(all(value.code == "catalog_snapshot_capacity" and value.status_code == 503
                            for value in failures))
        stored = await self.db[paging.COLLECTION].find({}).to_list(length=10)
        self.assertEqual(len(stored), 3)
        self.assertEqual({row["snapshot_id"][:3] for row in stored}, {"000", "001", "002"})
        self.assertEqual(len({row["_id"] for row in stored}), 3)
        self.assertEqual(len({row["snapshot_id"] for row in stored}), 3)

    async def test_ttl_index_is_lazy_and_snapshot_stores_only_metadata(self):
        repository = paging.MongoSnapshotRepository(self.db)
        self.assertNotIn(paging.COLLECTION, await self.db.list_collection_names())
        document = await repository.create(template(self.clock))
        index = (await self.db[paging.COLLECTION].index_information())["whatsapp_catalog_snapshots_expiry_v1"]
        self.assertEqual(list(index["key"]), [("expires_at", 1)])
        self.assertEqual(index["expireAfterSeconds"], 0)
        stored = await repository.get(OWNER, document["snapshot_id"])
        self.assertEqual(set(stored), paging.SNAPSHOT_FIELDS)
        self.assertEqual(stored["expires_at"], datetime.fromtimestamp(self.clock + 900, timezone.utc))
        self.assertEqual(stored["ranked_ids"], ["900000001"])
        self.assertNotIn(KEYS[KEY_ID].decode(), json.dumps(stored, default=str))

    async def test_expired_slot_reuse_does_not_resolve_old_identity_or_cursor(self):
        source = SyntheticSource()
        pager = self.pager()
        original_clock = self.clock
        with patch.object(paging, "MAX_ACTIVE_SNAPSHOTS", 1):
            first = await self.read(pager, source)
            old_cursor = first["paging"]["next_cursor"]
            old_snapshot = first["paging"]["snapshot_id"]
            self.clock += paging.TTL_SECONDS
            replacement = await self.read(pager, source)
            self.assertNotEqual(replacement["paging"]["snapshot_id"], old_snapshot)
            self.assertEqual(await self.db[paging.COLLECTION].count_documents({}), 1)
            repository = paging.MongoSnapshotRepository(self.db)
            self.assertIsNone(await repository.get(OWNER, old_snapshot))
            with self.assertRaises(paging.CatalogPageError) as expired:
                await self.read(pager, source, old_cursor)
            self.assertEqual(expired.exception.code, "catalog_cursor_expired")
            # Isolate the DB-identity guard from the clock guard: even a reader
            # whose clock still accepts the old token cannot alias the new slot.
            old_clock_reader = self.pager(now_fn=lambda: original_clock)
            before = len(source.calls)
            with self.assertRaises(paging.CatalogPageError) as missing:
                await self.read(old_clock_reader, source, old_cursor)
            self.assertEqual(missing.exception.code, "catalog_snapshot_missing")
            self.assertEqual(missing.exception.status_code, 410)
            self.assertEqual(len(source.calls), before)

    async def test_owner_slots_and_snapshot_lookup_are_isolated(self):
        repository = paging.MongoSnapshotRepository(self.db)
        with patch.object(paging, "MAX_ACTIVE_SNAPSHOTS", 1):
            first = await repository.create(template(self.clock, owner=OWNER))
            second = await repository.create(template(self.clock, owner=OTHER_OWNER))
            self.assertNotEqual(first["_id"], second["_id"])
            self.assertEqual(await self.db[paging.COLLECTION].count_documents({}), 2)
            self.assertIsNone(await repository.get(OWNER, second["snapshot_id"]))
            self.assertIsNone(await repository.get(OTHER_OWNER, first["snapshot_id"]))
            self.assertEqual((await repository.get(OWNER, first["snapshot_id"]))["owner_id"], OWNER)
            self.assertEqual((await repository.get(OTHER_OWNER, second["snapshot_id"]))["owner_id"], OTHER_OWNER)

    async def test_real_pager_five_five_two_and_current_price_without_duplicate_ids(self):
        source = SyntheticSource()
        pager = self.pager()
        first = await self.read(pager, source)
        cursor = first["paging"]["next_cursor"]
        second = await self.read(pager, source, cursor)
        changed_id = "900000007"
        self.assertEqual(second["products"][0]["product_id"], changed_id)
        self.assertEqual(second["products"][0]["display_price_sar"], "108.00")
        for field, amount in (("price", "150.00"), ("pre_tax_price", "150.00"),
                              ("tax", "12.00"), ("taxed_price", "162.00")):
            source.details[changed_id][field] = {"amount": amount, "currency": "SAR"}
        self.clock += 1
        replay = await self.read(pager, source, cursor)
        self.assertEqual(replay["products"][0]["display_price_sar"], "162.00")
        self.assertEqual(replay["products"][0]["source_fetched_at"], self.clock)
        self.assertEqual(replay["paging"], second["paging"])
        last = await self.read(pager, source, second["paging"]["next_cursor"])
        pages = (first, second, last)
        self.assertEqual([len(value["products"]) for value in pages], [5, 5, 2])
        identifiers = [row["product_id"] for value in pages for row in value["products"]]
        self.assertEqual(identifiers, [str(number) for number in range(900000012, 900000000, -1)])
        self.assertEqual(len(set(identifiers)), 12)
        self.assertTrue(last["paging"]["exhausted"])
        self.assertIsNone(last["paging"]["next_cursor"])
        self.assertTrue(all(value["scope"]["type_match_required"] for value in pages))
        self.assertEqual(await self.db[paging.COLLECTION].count_documents({}), 1)
        self.assertNotIn("SYNTHETIC_PRIVATE", json.dumps([*pages, replay], ensure_ascii=False))
        self.assertEqual(sum(url.startswith("/products?") for url in source.calls), 1)

    async def test_discovery_null_category_survives_new_reader_and_shares_bounded_store(self):
        source = SyntheticSource(scoped=False)
        for row in [*source.rows, *source.details.values()]:
            row.pop("created_at")
            row.pop("sold_quantity")
            row.pop("categories")
        intent = "هدية شتوية للوالد synthetic-intent-not-stored"
        payload = {"action": "search_candidates", "scope": {"kind": "catalog"},
                   "intent": intent, "order": "source_catalog_order_v1", "cursor": None}

        async def discover(cursor=None):
            # Every call has a fresh reader/repository, so continuation must use
            # actual persisted Mongo metadata rather than instance-local state.
            reader = CatalogDiscoveryPager(self.db, OWNER, KEYS, lambda: self.clock)
            return await reader.read({**payload, "cursor": cursor}, key_id=KEY_ID,
                                     read_source=source, project_product=public_salla_product)

        first = await discover()
        stored = await self.db[paging.COLLECTION].find_one({"snapshot_id": first["paging"]["snapshot_id"]})
        self.assertEqual(set(stored), paging.SNAPSHOT_FIELDS)
        self.assertEqual(stored["schema"], DISCOVERY_SCHEMA)
        self.assertIsNone(stored["category_id"])
        self.assertIsNone(stored["category_name"])
        self.assertEqual(stored["expires_at"], datetime.fromtimestamp(self.clock + 900, timezone.utc))
        self.assertNotIn(intent, json.dumps(stored, ensure_ascii=False, default=str))
        self.assertNotIn("SYNTHETIC_PRIVATE", json.dumps(stored, default=str))
        second = await discover(first["paging"]["next_cursor"])
        last = await discover(second["paging"]["next_cursor"])
        pages = (first, second, last)
        self.assertEqual([len(page["candidates"]) for page in pages], [5, 5, 2])
        self.assertEqual([row["product"]["product_id"] for page in pages for row in page["candidates"]],
                         [str(number) for number in range(900000001, 900000013)])
        self.assertTrue(last["paging"]["exhausted"])
        self.assertIsNone(last["paging"]["next_cursor"])
        self.assertTrue(all(row["categories"] == [] for page in pages for row in page["candidates"]))
        before = len(source.calls)
        with self.assertRaises(paging.CatalogPageError) as incompatible:
            await self.read(self.pager(), source, first["paging"]["next_cursor"])
        self.assertEqual(incompatible.exception.code, "catalog_cursor_scope_mismatch")
        self.assertEqual(len(source.calls), before)
        await self.read(self.pager(), SyntheticSource())
        self.assertEqual(await self.db[paging.COLLECTION].count_documents({}), 2)
        self.assertEqual({row["schema"] async for row in self.db[paging.COLLECTION].find({})},
                         {DISCOVERY_SCHEMA, paging.SNAPSHOT_SCHEMA})


if __name__ == "__main__":
    raise SystemExit("run_scripts_verify_whatsapp_catalog_mongo_py")
