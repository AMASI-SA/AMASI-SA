import unittest
from datetime import timedelta

if __package__:
    from .test_whatsapp_product_commercial_facts import NOW, IDS, report, inventory
    from .whatsapp_product_commercial_cache import (
        prepare_document, publish_completed_facts, read_product_advisory, refresh_stock_observation,
    )
else:
    from test_whatsapp_product_commercial_facts import NOW, IDS, report, inventory
    from whatsapp_product_commercial_cache import (
        prepare_document, publish_completed_facts, read_product_advisory, refresh_stock_observation,
    )


def inputs(**changes):
    reports = {7: report(7, 7), 30: report(30, 15), 90: report(90, 40)}
    for row in reports.values():
        row.update(source_revision="history-1", cohort_revision="cohort-1")
    data = dict(owner_id="fixture-owner", identities=IDS, reports=reports,
                inventory=inventory(), now=NOW, history_as_of=NOW,
                history_revision="history-1", cohort_revision="cohort-1")
    data.update(changes)
    return data


class Collection:
    def __init__(self, row=None):
        self.row = row
        self.reads = []
        self.writes = []

    async def find_one(self, query, projection):
        self.reads.append((query, projection))
        return self.row if self.row and self.row["_id"] == query["_id"] else None

    async def update_one(self, query, pipeline, *, upsert):
        self.writes.append((query, pipeline, upsert))
        from types import SimpleNamespace
        return SimpleNamespace(matched_count=1)


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_indexed_read_and_only_qualitative_signals(self):
        collection = Collection(prepare_document(**inputs()))
        result = await read_product_advisory(collection, owner_id="fixture-owner",
                                             product_ids=["123"], now=NOW)
        row = result["products"][0]
        self.assertEqual(row["recent_sales_rate"], "higher_recent_rate")
        self.assertEqual(row["physical_stock_signal"], "observed_positive")
        self.assertFalse(row["saleability_verified"])
        self.assertFalse(row["can_commit_offer"])
        self.assertFalse(row["profit_verified"])
        self.assertNotIn("reported_cost_sar", str(result))
        self.assertNotIn("available_pieces_observed", str(result))
        self.assertNotIn("history_revision", str(result))
        self.assertEqual(len(collection.reads), 1)
        self.assertIn("products.123", collection.reads[0][1])
        self.assertNotIn("products.456", collection.reads[0][1])

    async def test_stock_expiry_independent_of_history(self):
        collection = Collection(prepare_document(**inputs()))
        result = await read_product_advisory(collection, owner_id="fixture-owner",
                                             product_ids=["123"], now=NOW+timedelta(minutes=16))
        self.assertEqual(result["products"][0]["physical_stock_signal"], "unknown")
        self.assertEqual(result["products"][0]["recent_sales_rate"], "higher_recent_rate")

    async def test_midnight_and_tenant_isolation(self):
        collection = Collection(prepare_document(**inputs()))
        for owner, now in (("other-owner", NOW), ("fixture-owner", NOW+timedelta(hours=3))):
            result = await read_product_advisory(collection, owner_id=owner,
                                                 product_ids=["123"], now=now)
            self.assertEqual(result["status"], "unavailable")

    async def test_missing_product_and_missing_facts(self):
        collection = Collection(prepare_document(**inputs()))
        result = await read_product_advisory(collection, owner_id="fixture-owner",
                                             product_ids=["456", "789"], now=NOW)
        self.assertEqual(len(result["products"]), 1)
        row = result["products"][0]
        self.assertEqual(row["recent_sales_rate"], "unknown")
        self.assertEqual(row["physical_stock_signal"], "unknown")

    async def test_invalid_ids_never_read(self):
        collection = Collection()
        for ids in (["123", "123"], ["$where"], ["1.2"], ["1", "2", "3", "4", "5", "6"], []):
            with self.assertRaises(ValueError):
                await read_product_advisory(collection, owner_id="fixture-owner", product_ids=ids, now=NOW)
        self.assertEqual(collection.reads, [])

    async def test_source_generation_and_cohort_mismatch(self):
        data = inputs()
        data["reports"][30]["cohort_revision"] = "different"
        with self.assertRaises(ValueError):
            prepare_document(**data)
        data = inputs()
        data["reports"][7]["source_revision"] = "different"
        with self.assertRaises(ValueError):
            prepare_document(**data)

    async def test_future_or_previous_day_source_rejected(self):
        for source in (NOW+timedelta(seconds=1), NOW-timedelta(days=1)):
            with self.assertRaises(ValueError):
                prepare_document(**inputs(history_as_of=source))

    async def test_atomic_publish_uses_literal_and_time_fence(self):
        collection = Collection()
        self.assertEqual(await publish_completed_facts(collection, **inputs()), "published_or_unchanged")
        query, pipeline, upsert = collection.writes[0]
        self.assertTrue(upsert)
        condition, replacement, original = pipeline[0]["$replaceWith"]["$cond"]
        self.assertEqual(condition["$lt"][1], NOW)
        self.assertEqual(replacement["$mergeObjects"][0]["$literal"]["_id"], query["_id"])
        preserve = replacement["$mergeObjects"][2]["$cond"]
        self.assertIn("$and", preserve[0])
        self.assertEqual(preserve[1]["stock"], "$stock")
        self.assertEqual(original, "$$ROOT")

    async def test_corrupt_cache_and_inconsistent_windows(self):
        document = prepare_document(**inputs())
        document["products"]["123"]["sales_windows"]["7"]["reported_units"] = "100"
        collection = Collection(document)
        result = await read_product_advisory(collection, owner_id="fixture-owner",
                                             product_ids=["123"], now=NOW)
        self.assertEqual(result["status"], "unavailable")

    async def test_expired_cached_doc_rejected(self):
        document = prepare_document(**inputs())
        document["expires_at"] = NOW
        collection = Collection(document)
        result = await read_product_advisory(collection, owner_id="fixture-owner",
                                             product_ids=["123"], now=NOW)
        self.assertEqual(result["status"], "unavailable")

    async def test_independent_stock_refresh_is_scope_bound_and_no_upsert(self):
        collection = Collection()
        stamp = NOW + timedelta(minutes=5)
        source = dict(inventory(), observed_at=stamp.isoformat())
        result = await refresh_stock_observation(collection, owner_id="fixture-owner",
                                                  identities=IDS, inventory=source, now=stamp)
        self.assertEqual(result, "updated")
        query, update, upsert = collection.writes[0]
        self.assertFalse(upsert)
        self.assertEqual(query["scope_digest"], prepare_document(**inputs())["scope_digest"])
        self.assertEqual(query["$or"][1]["inventory_as_of"]["$lt"], stamp)
        self.assertEqual(update["$set"]["stock"]["123"]["available_pieces_observed"], "8")
        self.assertIsNone(update["$set"]["stock"]["456"])
        self.assertNotIn("products", update["$set"])

    async def test_unusable_new_stock_does_not_create_false_availability(self):
        collection = Collection()
        source = dict(inventory(), warnings=["unresolved"])
        await refresh_stock_observation(collection, owner_id="fixture-owner",
                                        identities=IDS, inventory=source, now=NOW)
        self.assertIsNone(collection.writes[0][1]["$set"]["stock"]["123"])
        collection.writes.clear()
        result = await refresh_stock_observation(collection, owner_id="fixture-owner",
                                                  identities=IDS, inventory=inventory(),
                                                  now=NOW+timedelta(minutes=16))
        self.assertEqual(result, "unavailable")
        self.assertEqual(collection.writes, [])
