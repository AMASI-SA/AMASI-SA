import unittest
from datetime import timedelta

if __package__:
    from .test_whatsapp_product_commercial_cache import Collection, NOW
    from .test_whatsapp_product_commercial_dashboard import saved, project
    from .whatsapp_product_inventory_projection import project_stock, publish_completed_stock, CACHE
    from .whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day, read_product_advisory
else:
    from test_whatsapp_product_commercial_cache import Collection, NOW
    from test_whatsapp_product_commercial_dashboard import saved, project
    from whatsapp_product_inventory_projection import project_stock, publish_completed_stock, CACHE
    from whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day, read_product_advisory


def alias(owner, mid):
    return owner + ":" + mid


def evidence(**changes):
    row = {"row_ref":"lot1", "kind":"product", "product_id_ref":"fixture-owner:m1",
           "unit":"piece", "physical":"10", "reserved":"2", "held":"0", "available":"8",
           "availability_issue_count":0}
    row.update(changes)
    return row


def meta(**changes):
    return dict({"observed_at": NOW.isoformat(), "count":1, "page_count":1,
                 "warning_count":0, "generation":"b"*32}, **changes)


def stock(rows=None, metadata=None, owner="fixture-owner"):
    return project_stock({"123":"m1","456":"m2"}, metadata or meta(), [rows or [evidence()]],
                         owner=owner, alias=alias, now=NOW)


class StockProjectionTests(unittest.IsolatedAsyncioTestCase):
    def test_known_available_and_missing_not_zero(self):
        self.assertEqual(stock(), {"123":"observed_positive","456":"unknown"})
        self.assertEqual(stock([evidence(reserved="10", available="0")])["123"], "observed_zero")

    def test_unknown_ambiguous_and_cross_tenant(self):
        for row in (evidence(available=None), evidence(available="9"),
                    evidence(availability_issue_count=1), evidence(unit="set")):
            self.assertEqual(stock([row])["123"], "unknown")
        self.assertEqual(stock(owner="another")["123"], "unknown")
        self.assertEqual(stock(metadata=meta(warning_count=1))["123"], "unknown")

    def test_stale_truncated_or_duplicate_generation(self):
        self.assertIsNone(stock(metadata=meta(observed_at=(NOW-timedelta(minutes=11)).isoformat())))
        self.assertIsNone(stock(metadata=meta(count=2)))
        self.assertEqual(stock([evidence(), evidence()], meta(count=2))["123"], "unknown")

    def test_dashboard_identity_map_is_private_and_unique(self):
        observation = project(saved())
        self.assertEqual(observation["identity_map"], {"123":"m1"})

    async def test_completed_generation_update_scope_and_no_upsert(self):
        doc = {"_id": _owner_key("fixture-owner", _closed_day(NOW)), "schema":SCHEMA,
               "window_end_riyadh":_closed_day(NOW), "expires_at":NOW+timedelta(hours=1),
               "dashboard_30":project(saved())}
        collection = Collection(doc)
        result = await publish_completed_stock({CACHE:collection}, owner="fixture-owner", meta=meta(),
                           pages=[[evidence()]], alias=alias, now=NOW)
        self.assertEqual(result,"updated")
        query, update, upsert = collection.writes[0]
        self.assertFalse(upsert)
        self.assertEqual(query["dashboard_30.generation"], "a"*32)
        self.assertEqual(update["$set"]["dashboard_stock"]["products"]["123"], "observed_positive")

    async def test_stock_advisory_fenced_to_dashboard_generation(self):
        doc = {"_id": _owner_key("fixture-owner", _closed_day(NOW)), "schema":SCHEMA,
               "window_end_riyadh":_closed_day(NOW), "expires_at":NOW+timedelta(hours=1),
               "dashboard_30":project(saved()), "dashboard_stock":{
                   "dashboard_generation":"a"*32,"inventory_generation":"b"*32,
                   "as_of":NOW,"products":{"123":"observed_positive"}}}
        collection = Collection(doc)
        result = await read_product_advisory(collection, owner_id="fixture-owner", product_ids=["123"], now=NOW)
        row = result["products"][0]
        self.assertEqual(row["physical_stock_signal"], "observed_positive")
        self.assertEqual(row["physical_stock_basis"], "native_inventory_observation_not_saleability")
        self.assertFalse(row["saleability_verified"])
        self.assertNotIn("identity_map",str(result))
        for change in ({"dashboard_generation":"c"*32},{"as_of":NOW-timedelta(minutes=11)}):
            doc["dashboard_stock"].update(change)
            result = await read_product_advisory(collection, owner_id="fixture-owner", product_ids=["123"], now=NOW)
            self.assertEqual(result["products"][0]["physical_stock_signal"], "unknown")

    async def test_age_bound_to_positive_stock_and_current_generation(self):
        doc = {"_id": _owner_key("fixture-owner", _closed_day(NOW)), "schema":SCHEMA,
               "window_end_riyadh":_closed_day(NOW), "expires_at":NOW+timedelta(hours=1),
               "dashboard_30":project(saved())}
        collection = Collection(doc)
        ages = {"m1":{"weighted_age_days":"25.50","oldest_available_lot_days":30}}
        result = await publish_completed_stock({CACHE:collection},owner="fixture-owner",
                         meta=meta(),pages=[[evidence()]],alias=alias,now=NOW,ages=ages)
        self.assertEqual(result,"updated")
        doc["dashboard_stock"] = collection.writes[-1][1]["$set"]["dashboard_stock"]
        result = await read_product_advisory(collection,owner_id="fixture-owner",
                                             product_ids=["123"],now=NOW)
        row=result["products"][0]
        self.assertEqual(row["observed_stock_age_days"],25)
        self.assertEqual(row["stock_age_basis"],"original_posted_intake_weighted_available_units")
        self.assertNotIn("m1",str(row))
        self.assertNotIn("oldest_available_lot_days",str(row))
        result = await read_product_advisory(collection,owner_id="fixture-owner",
                                             product_ids=["123"],now=NOW+timedelta(minutes=11))
        self.assertNotIn("observed_stock_age_days",result["products"][0])

    async def test_native_catalog_stock_without_sales_report(self):
        from types import SimpleNamespace
        if __package__:
            from .whatsapp_product_inventory_projection import native_stock_identity_map, publish_native_catalog_stock
        else:
            from whatsapp_product_inventory_projection import native_stock_identity_map, publish_native_catalog_stock
        catalog=[{"mezan_product_id":"m1","salla_product_id":123},
                 {"mezan_product_id":"m2","salla_product_id":"456"}]
        items=[{"kind":"product","product_id":"m1"}]
        self.assertEqual(native_stock_identity_map(catalog,items),{"123":"m1"})
        self.assertEqual(native_stock_identity_map(catalog+[{"salla_product_id":123}],items),{})
        self.assertEqual(native_stock_identity_map(catalog+[{"mezan_product_id":"m1"}],items),{})
        collection=Collection()
        result=await publish_native_catalog_stock({CACHE:collection},owner="fixture-owner",
            identities={"123":"m1"},meta=meta(),pages=[[evidence()]],alias=alias,now=NOW,
            ages={"m1":{"weighted_age_days":"25.50","oldest_available_lot_days":30}})
        self.assertEqual(result,"published_or_unchanged")
        obs=collection.writes[0][1][0]["$set"]["catalog_stock"]["$cond"][1]["$literal"]
        doc={"_id":_owner_key("fixture-owner",_closed_day(NOW)),"schema":SCHEMA,
             "window_end_riyadh":_closed_day(NOW),"expires_at":NOW+timedelta(hours=1),
             "catalog_stock":obs}
        result=await read_product_advisory(Collection(doc),owner_id="fixture-owner",
                                           product_ids=["123"],now=NOW)
        row=result["products"][0]
        self.assertEqual(row["sales_history_basis"],"native_inventory_only_not_sales")
        self.assertEqual(row["physical_stock_basis"],"native_catalog_inventory_observation_not_saleability")
        self.assertEqual(row["observed_sales_windows"],{"7":"unknown","30":"unknown","90":"unknown"})
        self.assertEqual(row["observed_stock_age_days"],25)
        self.assertFalse(row["saleability_verified"])
        self.assertNotIn("m1",str(row))
        self.assertEqual(await read_product_advisory(Collection(doc),owner_id="fixture-owner",
                         product_ids=["123"],now=NOW+timedelta(minutes=11)),
                         {"status":"unavailable","products":[]})
