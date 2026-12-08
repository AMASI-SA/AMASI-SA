import hashlib
import json
import unittest
from datetime import timedelta

if __package__:
    from .test_whatsapp_product_commercial_cache import Collection, NOW
    from .whatsapp_product_dashboard_projection import (
        filters_for, project_saved_card, publish_completed_product_card, JOBS, CACHE, PATH,
    )
    from .whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day, read_product_advisory
else:
    from test_whatsapp_product_commercial_cache import Collection, NOW
    from whatsapp_product_dashboard_projection import (
        filters_for, project_saved_card, publish_completed_product_card, JOBS, CACHE, PATH,
    )
    from whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day, read_product_advisory


def product(**changes):
    row = {"identity": "123", "salla_product_id": "123", "mezan_product_id": "m1",
           "catalog_product_found": True, "units_sold": 7, "total_sales": 100,
           "total_cost": 70, "sales_currency_conversion_complete": True,
           "cost_status": "complete", "cost_is_partial": False,
           "uses_salla_fallback": False, "missing_everywhere": False}
    row.update(changes)
    return row


def saved(days=30):
    filters = filters_for(NOW, days)
    spec = {"owner_id": "fixture-owner", "actor_id": "fixture-owner",
            "family": "dashboard_card", "resource": "top-products", "currency": "SAR",
            "projection_version": "dashboard-card-v1", "filters": filters,
            "period": list(filters.values()), "request": {"path": PATH, "method": "GET", "query": filters}}
    key = hashlib.sha256(json.dumps(["demand-read-v1", spec], sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return {"_id": key, "generation": "a"*32, "owner_id": "fixture-owner",
            "actor_id": "fixture-owner", "status": "ready", "family": "dashboard_card",
            "code_version": "demand-read-v1", "paged": False, "spec": spec,
            "generated_at": NOW, "header": {"financial_cohort": {"complete": True,
            "review_orders": 0, "reader_version": "financial-cohort-deferred-dashboard-v2"},
            "product_cost_v2": {"product_rows": [product()]}}}


def project(row):
    return project_saved_card(row, owner="fixture-owner", key=row["_id"],
                              generation="a"*32, now=NOW)


class DashboardProjectionTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_card_and_margin_quality(self):
        row = saved()
        self.assertEqual(project(row)["products"]["123"]["reported_product_margin"], "positive")
        for change in ({"total_cost": 110}, {"total_cost": 100},
                       {"cost_status": "salla_fallback"}, {"total_cost": None}):
            row["header"]["product_cost_v2"]["product_rows"] = [product(**change)]
            expected = ("negative" if change == {"total_cost": 110} else
                        "break_even" if change == {"total_cost": 100} else "unknown")
            self.assertEqual(project(row)["products"]["123"]["reported_product_margin"], expected)

    def test_scope_and_coverage_reject(self):
        for key, value in (("actor_id", "other"), ("paged", True),
                           ("generation", "b"*32), ("generated_at", NOW-timedelta(days=1))):
            row = saved()
            row[key] = value
            self.assertIsNone(project(row))
        row = saved()
        row["header"]["financial_cohort"]["complete"] = False
        self.assertIsNone(project(row))
        row = saved()
        row["spec"]["filters"]["payment_methods"] = "other"
        self.assertIsNone(project(row))

    def test_duplicate_or_unlinked_products_not_published(self):
        row = saved()
        row["header"]["product_cost_v2"]["product_rows"] = [product(), product()]
        self.assertEqual(project(row)["products"], {})
        row["header"]["product_cost_v2"]["product_rows"] = [product(catalog_product_found=False)]
        self.assertEqual(project(row)["products"], {})

    async def test_default_off_and_derived_write_only(self):
        row = saved()
        jobs, cache = Collection(row), Collection()
        db = {JOBS: jobs, CACHE: cache}
        self.assertEqual(await publish_completed_product_card(db, row, enabled=False,
                         owner="fixture-owner", now=NOW), "skipped")
        self.assertEqual(jobs.reads, [])
        self.assertEqual(await publish_completed_product_card(db, row, enabled=True,
                         owner="fixture-owner", now=NOW), "published_or_unchanged")
        self.assertEqual(len(jobs.reads), 1)
        self.assertEqual(len(cache.writes), 1)
        self.assertEqual(cache.writes[0][0]["_id"], _owner_key("fixture-owner", _closed_day(NOW)))
        self.assertEqual(jobs.writes, [])

    async def test_independent_30_day_observation_not_coherent_history(self):
        row = saved()
        document = {"_id": _owner_key("fixture-owner", _closed_day(NOW)), "schema": SCHEMA,
                    "window_end_riyadh": _closed_day(NOW), "expires_at": NOW+timedelta(hours=1),
                    "dashboard_30": project(row)}
        collection = Collection(document)
        answer = await read_product_advisory(collection, owner_id="fixture-owner",
                                             product_ids=["123"], now=NOW)
        result = answer["products"][0]
        self.assertEqual(result["sales_history_basis"], "dashboard_financial_cohort_not_paid_net")
        self.assertEqual(result["observed_sales_windows"], {"7":"unknown", "30":"observed", "90":"unknown"})
        self.assertEqual(result["reported_30d_margin_before_other_costs"], "positive")
        self.assertEqual(result["recent_sales_rate"], "unknown")
        self.assertFalse(result["profit_verified"])
        self.assertFalse(result["can_commit_offer"])
        self.assertEqual(len(collection.reads), 1)
        self.assertNotIn("total_sales", str(answer))

    async def test_independent_completed_windows_and_scope(self):
        doc = {"_id":_owner_key("fixture-owner",_closed_day(NOW)), "schema":SCHEMA,
               "window_end_riyadh":_closed_day(NOW), "expires_at":NOW+timedelta(hours=1)}
        for days in (7,30,90):
            row=saved(days)
            observation=project(row)
            self.assertEqual(observation["window_days"],days)
            collection=Collection()
            result=await publish_completed_product_card({JOBS:Collection(row),CACHE:collection},
                         row,enabled=True,owner="fixture-owner",now=NOW)
            self.assertEqual(result,"published_or_unchanged")
            self.assertIn("dashboard_"+str(days),collection.writes[0][1][0]["$set"])
            doc["dashboard_"+str(days)]=observation
        result=await read_product_advisory(Collection(doc),owner_id="fixture-owner",
                                           product_ids=["123"],now=NOW)
        advice=result["products"][0]
        self.assertEqual(advice["observed_sales_windows"],{"7":"observed","30":"observed","90":"observed"})
        self.assertEqual(advice["recent_sales_rate"],"unknown")
        self.assertEqual(advice["history_observation_basis"],"independent_completed_windows_not_common_revision")
        self.assertEqual(advice["reported_margin_before_other_costs_by_window"],
                         {"7":"positive","30":"positive","90":"positive"})
        doc["dashboard_30"]=None
        doc["dashboard_90"]["as_of"]=NOW-timedelta(days=1)
        advice=(await read_product_advisory(Collection(doc),owner_id="fixture-owner",
                  product_ids=["123"],now=NOW))["products"][0]
        self.assertEqual(advice["observed_sales_windows"],{"7":"observed","30":"unknown","90":"unknown"})
        self.assertNotIn("reported_30d_margin_before_other_costs",advice)
        self.assertFalse(advice["profit_verified"])
