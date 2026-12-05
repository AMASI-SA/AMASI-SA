"""Synthetic executive report fixtures; no database or merchant records."""
import json
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock

from whatsapp_commercial_snapshot import (
    SnapshotError, build_snapshot, read_ready_snapshot, save_completed_snapshot, snapshot_key,
    latest_snapshot_key, publish_latest_snapshot, read_latest_snapshot,
)

from whatsapp_commercial_service import (
    BODY, COMMERCIAL_PATH, CommercialReadService, CommercialReadUnavailable,
    StageServiceUnauthorized,
)

DAY = "2026-12-05"
STAMP = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
REV = "synthetic-revision-1"


def report():
    return {
        "range": {"from_date": DAY, "to_date": DAY},
        "totals": {
            "total_sales": 1000, "total_product_cost": 400,
            "total_shipping_cost": 100, "total_payment_fees": 50,
            "total_ads_cost": 150, "operating_expenses_total": 80,
            "net_profit": 220, "total_orders": 10,
            "missing_product_cost_count": 0,
            "incomplete_profit_orders_count": 0, "no_products_orders_count": 0,
            "unapproved_extra": "synthetic-private-marker",
        },
        "shipping_breakdown": [
            {"name": "iMile", "orders_count": 3, "total_cost": 30},
            {"name": "i-mile", "orders_count": 2, "total_cost": 20},
            {"name": "SMSA", "orders_count": 4, "total_cost": 40},
            {"name": "synthetic-private-carrier-label", "orders_count": 1, "total_cost": 10},
        ],
        "payment_breakdown": [
            {"key": "salla", "orders_count": 5, "fee_amount": 20},
            {"key": "tamara", "orders_count": 5, "fee_amount": 30},
        ],
        "recent_orders": ["synthetic-private-order-marker"],
    }


def build(value=None, **kwargs):
    params = dict(day=DAY, source_revision=REV, source_as_of=STAMP,
                  coverage_verified=True, ads_source_as_of=STAMP)
    params.update(kwargs)
    return build_snapshot(report() if value is None else value, **params)


class ProjectionTests(TestCase):
    def test_projection_matches_dashboard_and_has_no_raw_records(self):
        result = build()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["profit_before_operating_sar"], "300.00")
        self.assertEqual(result["profit_before_ads_and_operating_sar"], "450.00")
        self.assertTrue(result["shipping_breakdown_reconciled"])
        self.assertTrue(result["payment_breakdown_reconciled"])
        by_key = {row["key"]: row for row in result["shipping"]}
        self.assertEqual(by_key["imile"]["orders_count"], 5)
        self.assertEqual(by_key["imile"]["reported_cost_sar"], "50.00")
        self.assertEqual(by_key["imile"]["observed_cost_per_order_sar"], "10.00")
        self.assertNotIn("synthetic-private", json.dumps(result))

    def test_unknown_cost_is_not_zero(self):
        value = report()
        value["totals"]["missing_product_cost_count"] = 1
        value["totals"]["incomplete_profit_orders_count"] = 1
        result = build(value)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["profit_quality"], "provisional")
        self.assertEqual(result["profit_before_ads_quality"], "provisional")
        self.assertFalse(result["product_costs_complete"])
        self.assertEqual(result["counts"]["incomplete_profit_orders_count"], 1)
        self.assertEqual(result["profit_before_operating_sar"], "300.00")
        self.assertEqual(result["totals_sar"]["total_sales"], "1000.00")
        self.assertIn("product_costs_incomplete", result["caveats"])
        del value["totals"]["missing_product_cost_count"]
        with self.assertRaises(SnapshotError):
            build(value)

    def test_delayed_advertising_retains_both_profit_views(self):
        result = build(ads_source_as_of=STAMP - timedelta(minutes=16))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["ads_freshness"], "delayed")
        self.assertEqual(result["ads_age_seconds"], 960)
        self.assertEqual(result["profit_quality"], "provisional")
        self.assertEqual(result["profit_before_ads_quality"], "reported")
        self.assertEqual(result["profit_before_operating_sar"], "300.00")
        self.assertEqual(result["profit_before_ads_and_operating_sar"], "450.00")

    def test_unknown_advertising_time_is_not_assumed_current(self):
        result = build(ads_source_as_of=None)
        self.assertEqual(result["ads_freshness"], "unknown")
        self.assertIsNone(result["ads_age_seconds"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["totals_sar"]["total_ads_cost"], "150.00")

    def test_future_advertising_time_rejected(self):
        with self.assertRaises(SnapshotError):
            build(ads_source_as_of=STAMP + timedelta(seconds=1))

    def test_unverified_coverage_does_not_produce_profit(self):
        result = build(coverage_verified=False)
        self.assertEqual(result["status"], "incomplete")
        self.assertNotIn("profit_before_operating_sar", result)

    def test_missing_amount_and_nonfinite_rejected(self):
        for bad in (True, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                value = report()
                value["totals"]["total_shipping_cost"] = bad
                with self.assertRaises(SnapshotError):
                    build(value)

    def test_hidden_dashboard_profit_keeps_recorded_contribution(self):
        value = report()
        value["totals"]["net_profit"] = None
        value["totals"]["missing_product_cost_count"] = 1
        value["totals"]["incomplete_profit_orders_count"] = 1
        result = build(value)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["totals_sar"]["net_profit"])
        self.assertEqual(result["profit_before_operating_sar"], "300.00")
        self.assertEqual(result["profit_basis"], "provisional_recorded_components")
        self.assertIn("dashboard_net_profit_unavailable", result["caveats"])
        self.assertIn("product_costs_incomplete", result["caveats"])

    def test_missing_ad_total_keeps_pre_ad_profit_and_known_subtotal(self):
        value = report()
        value["totals"].update(net_profit=None, total_ads_cost=None,
                               ads_spend_data_complete=False)
        value["ads_v2"] = {"spend_quality": {"known_subtotal_sar": 80}}
        result = build(value)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["profit_before_operating_sar"])
        self.assertIsNone(result["totals_sar"]["total_ads_cost"])
        self.assertEqual(result["profit_before_ads_and_operating_sar"], "450.00")
        self.assertEqual(result["known_ads_subtotal_sar"], "80.00")
        self.assertIn("advertising_amount_incomplete", result["caveats"])

    def test_unknown_payment_fee_retains_unrelated_payment_and_sales_facts(self):
        value = report()
        value["totals"].update(net_profit=None, total_payment_fees=None,
                               payment_fees_complete=False)
        value["payment_breakdown"][1]["fee_amount"] = None
        result = build(value)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["totals_sar"]["total_sales"], "1000.00")
        self.assertIsNone(result["profit_before_ads_and_operating_sar"])
        self.assertIsNone(result["profit_before_operating_sar"])
        self.assertFalse(result["payment_breakdown_reconciled"])
        payments = {x["key"]: x for x in result["payments"]}
        self.assertEqual(payments["salla"]["reported_cost_sar"], "20.00")
        self.assertIsNone(payments["tamara"]["reported_cost_sar"])
        self.assertIn("payment_fees_incomplete", result["caveats"])

    def test_unknown_shipping_is_not_zero_and_does_not_hide_sales(self):
        value = report()
        value["totals"].update(net_profit=None, total_shipping_cost=None)
        result = build(value)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["totals_sar"]["total_sales"], "1000.00")
        self.assertIsNone(result["totals_sar"]["total_shipping_cost"])
        self.assertIsNone(result["profit_before_ads_and_operating_sar"])

    def test_report_profit_mismatch_fails_closed(self):
        value = report()
        value["totals"]["net_profit"] += 10
        self.assertEqual(build(value)["reason"], "profit_reconciliation_failed")

    def test_breakdown_mismatch_explicit(self):
        value = report()
        value["payment_breakdown"] = []
        result = build(value)
        self.assertFalse(result["payment_breakdown_reconciled"])
        self.assertTrue(result["shipping_breakdown_reconciled"])

    def test_date_boundary_and_report_range(self):
        with self.assertRaises(SnapshotError):
            build(source_as_of=STAMP.replace(hour=22))
        value = report()
        value["range"]["to_date"] = "2026-12-06"
        with self.assertRaises(SnapshotError):
            build(value)

    def test_negative_profit_is_not_hidden(self):
        value = report()
        value["totals"]["total_product_cost"] = 800
        value["totals"]["net_profit"] = -180
        self.assertEqual(build(value)["profit_before_operating_sar"], "-100.00")

    def test_cache_key_separates_tenants_and_revisions(self):
        self.assertNotEqual(snapshot_key("merchant-one", DAY, REV),
                            snapshot_key("merchant-two", DAY, REV))
        self.assertNotEqual(snapshot_key("merchant-one", DAY, REV),
                            snapshot_key("merchant-one", DAY, "other-revision"))


class CacheTests(IsolatedAsyncioTestCase):
    async def test_producer_stores_projection_once_without_accounting_writes(self):
        collection = AsyncMock()
        status = await save_completed_snapshot(collection, report(),
            owner_id="synthetic-owner", day=DAY, source_revision=REV,
            source_as_of=STAMP, coverage_verified=True, now=STAMP,
            ads_source_as_of=STAMP)
        self.assertEqual(status, "ready")
        query, update = collection.update_one.await_args.args
        self.assertEqual(query, {"_id": snapshot_key("synthetic-owner", DAY, REV)})
        self.assertEqual(update["$setOnInsert"]["snapshot"], build())
        self.assertEqual(update["$setOnInsert"]["expires_at"], STAMP + timedelta(days=1))
        self.assertEqual(collection.update_one.await_args.kwargs, {"upsert": True})
        self.assertEqual(len(collection.mock_calls), 1)

    async def test_delayed_same_day_producer_writes_partial(self):
        collection = AsyncMock()
        status = await save_completed_snapshot(collection, report(),
            owner_id="synthetic-owner", day=DAY, source_revision=REV,
            source_as_of=STAMP, coverage_verified=True,
            now=STAMP + timedelta(minutes=31), ads_source_as_of=STAMP)
        self.assertEqual(status, "partial")
        value = collection.update_one.await_args.args[1]["$setOnInsert"]["snapshot"]
        self.assertEqual(value["snapshot_freshness"], "delayed")
        self.assertEqual(value["snapshot_age_seconds"], 1860)

    async def test_future_producer_cannot_write(self):
        collection = AsyncMock()
        with self.assertRaises(SnapshotError):
            await save_completed_snapshot(collection, report(),
                owner_id="synthetic-owner", day=DAY, source_revision=REV,
                source_as_of=STAMP, coverage_verified=True,
                now=STAMP - timedelta(seconds=1))
        self.assertEqual(collection.mock_calls, [])

    async def test_one_indexed_read_only(self):
        collection = AsyncMock()
        collection.find_one.return_value = {"snapshot": build()}
        result = await read_ready_snapshot(collection, owner_id="synthetic-owner",
            day=DAY, source_revision=REV, now=STAMP + timedelta(minutes=2))
        self.assertEqual(result["status"], "ready")
        collection.find_one.assert_awaited_once_with(
            {"_id": snapshot_key("synthetic-owner", DAY, REV)},
            {"_id": 0, "snapshot": 1})
        self.assertEqual(len(collection.mock_calls), 1)

    async def test_partial_or_delayed_snapshot_still_readable(self):
        value = report()
        value["totals"]["missing_product_cost_count"] = 1
        for snapshot, offset in ((build(value), 0), (build(), 31)):
            collection = AsyncMock()
            collection.find_one.return_value = {"snapshot": snapshot}
            result = await read_ready_snapshot(collection, owner_id="synthetic-owner",
                day=DAY, source_revision=REV, now=STAMP + timedelta(minutes=offset))
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["profit_quality"], "provisional")
            self.assertEqual(result["totals_sar"]["total_sales"], "1000.00")
            self.assertEqual(len(collection.mock_calls), 1)

    async def test_missing_wrong_revision_or_unverified_coverage_no_fallback(self):
        for value, offset in ((None, 0),
            ({"snapshot": build(source_revision="old")}, 0),
            ({"snapshot": build(coverage_verified=False)}, 0),
            ({"snapshot": build()}, -1)):
            collection = AsyncMock()
            collection.find_one.return_value = value
            result = await read_ready_snapshot(collection, owner_id="synthetic-owner",
                day=DAY, source_revision=REV, now=STAMP + timedelta(minutes=offset))
            self.assertIsNone(result)
            self.assertEqual(len(collection.mock_calls), 1)

    async def test_riyadh_rollover_no_read(self):
        collection = AsyncMock()
        result = await read_ready_snapshot(collection, owner_id="synthetic-owner",
            day=DAY, source_revision=REV, now=STAMP.replace(hour=21))
        self.assertIsNone(result)
        collection.find_one.assert_not_awaited()

class LatestCacheTests(IsolatedAsyncioTestCase):
    async def test_latest_partial_read_one_query_without_revision_input(self):
        collection = AsyncMock()
        source = report()
        source["totals"]["missing_product_cost_count"] = 1
        collection.find_one.return_value = {"snapshot": build(source)}
        result = await read_latest_snapshot(collection, owner_id="synthetic-owner",
                                            now=STAMP + timedelta(minutes=40))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["snapshot_freshness"], "delayed")
        self.assertEqual(result["profit_before_operating_sar"], "300.00")
        collection.find_one.assert_awaited_once_with(
            {"_id": latest_snapshot_key("synthetic-owner", DAY)},
            {"_id": 0, "snapshot": 1})
        self.assertEqual(len(collection.mock_calls), 1)

    async def test_publication_is_time_ordered_and_keeps_only_projection(self):
        collection = AsyncMock()
        status = await publish_latest_snapshot(collection, report(),
            owner_id="synthetic-owner", day=DAY, source_revision=REV,
            source_as_of=STAMP, now=STAMP, coverage_verified=True,
            ads_source_as_of=STAMP)
        self.assertEqual(status, "ready")
        query, pipeline = collection.update_one.await_args.args
        self.assertEqual(query, {"_id": latest_snapshot_key("synthetic-owner", DAY)})
        update = pipeline[0]["$set"]
        conditional = update["snapshot"]["$cond"]
        self.assertEqual(conditional[0]["$lt"][1], STAMP)
        self.assertEqual(conditional[2], "$snapshot")
        self.assertEqual(conditional[1]["$literal"], build())
        self.assertNotIn("synthetic-private", json.dumps(conditional[1]))
        self.assertEqual(update["published_source_time"]["$cond"][0], conditional[0])
        self.assertEqual(collection.update_one.await_args.kwargs, {"upsert": True})
        self.assertEqual(len(collection.mock_calls), 1)

    async def test_unusable_refresh_preserves_last_useful_summary(self):
        collection = AsyncMock()
        status = await publish_latest_snapshot(collection, report(),
            owner_id="synthetic-owner", day=DAY, source_revision=REV,
            source_as_of=STAMP, now=STAMP, coverage_verified=False)
        self.assertEqual(status, "unavailable")
        collection.update_one.assert_not_awaited()

    async def test_old_day_or_future_snapshot_is_not_returned(self):
        for now in (STAMP.replace(hour=21), STAMP - timedelta(seconds=1)):
            collection = AsyncMock()
            collection.find_one.return_value = {"snapshot": build()}
            self.assertIsNone(await read_latest_snapshot(
                collection, owner_id="synthetic-owner", now=now))
            self.assertEqual(len(collection.mock_calls), 1)

    def test_latest_key_cannot_overlap_revision_key(self):
        self.assertNotEqual(latest_snapshot_key("synthetic-owner", DAY),
                            snapshot_key("synthetic-owner", DAY, "pointer"))
        self.assertNotEqual(latest_snapshot_key("synthetic-owner", DAY),
                            latest_snapshot_key("other-owner", DAY))


class SavedExecutiveProjectionTests(IsolatedAsyncioTestCase):
    def fixture(self, *, filters=None):
        from whatsapp_dashboard_projection import JOBS, CACHE, EXECUTIVE_PATH
        scope = {"from_date": DAY, "to_date": DAY}
        if filters is not None:
            scope.update(filters)
        spec = {
            "family": "dashboard_card", "owner_id": "fixture-owner",
            "actor_id": "fixture-owner", "client_kind": "web",
            "permission_fingerprint": "synthetic-permission",
            "projection_version": "dashboard-card-v1",
            "resource": "executive", "currency": "SAR",
            "period": [DAY, DAY], "filters": scope,
            "request": {"path": EXECUTIVE_PATH, "method": "GET", "query": scope},
            "source_revision": {"known_binding": "synthetic-binding",
                                "freshness": "dated_display"},
            "cache_seconds": 60,
        }
        key = hashlib.sha256(json.dumps(["demand-read-v1", spec],
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode("utf-8")).hexdigest()
        generation = "c"*32
        header = report()
        header["totals"]["accounting_currency"] = "SAR"
        header.update(dashboard_source="mezan_v2", source_only=True,
                      accounting_write_reached=False, qoyod_write_reached=False)
        row = {"_id": key, "generation": generation, "owner_id": "fixture-owner",
               "actor_id": "fixture-owner", "family": "dashboard_card",
               "status": "ready", "spec": spec, "paged": False,
               "code_version": "demand-read-v1", "generated_at": STAMP,
               "header": header}
        jobs = Mock()
        jobs.find_one = AsyncMock(return_value=row)
        cache = Mock()
        cache.update_one = AsyncMock()
        return {JOBS: jobs, CACHE: cache}, row, jobs, cache, key, generation

    async def test_exact_saved_owner_daily_report_projects_to_derived_cache(self):
        from whatsapp_dashboard_projection import publish_saved_executive
        db, row, jobs, cache, key, generation = self.fixture()
        state = await publish_saved_executive(db, owner_id="fixture-owner",
            key=key, generation=generation, now=STAMP + timedelta(minutes=40))
        self.assertEqual(state, "partial")  # old report + unknown ad timestamp
        jobs.find_one.assert_awaited_once()
        query, projection = jobs.find_one.await_args.args
        self.assertEqual(query["_id"], key)
        self.assertEqual(query["generation"], generation)
        self.assertEqual(query["owner_id"], "fixture-owner")
        self.assertEqual(query["status"], "ready")
        self.assertNotIn("header", projection)
        self.assertNotIn("header.recent_orders", projection)
        cache.update_one.assert_awaited_once()
        cache_query, pipeline = cache.update_one.await_args.args
        self.assertEqual(cache_query, {"_id": latest_snapshot_key("fixture-owner", DAY)})
        value = pipeline[0]["$set"]["snapshot"]["$cond"][1]["$literal"]
        self.assertEqual(value["profit_before_operating_sar"], "300.00")
        self.assertEqual(value["source_revision"], generation)
        self.assertEqual(value["ads_freshness"], "unknown")
        self.assertNotIn("synthetic-private", json.dumps(value))

    async def test_filtered_foreign_or_unfinished_saved_card_never_writes(self):
        from whatsapp_dashboard_projection import publish_saved_executive
        for mode in ("filtered", "foreign", "running", "superseded", "wrong_source", "wrong_key"):
            db, row, jobs, cache, key, generation = self.fixture(
                filters={"payment_methods": "salla"} if mode == "filtered" else None)
            if mode == "foreign":
                row["owner_id"] = "other-owner"
            elif mode == "running":
                row["status"] = "running"
            elif mode == "superseded":
                row["generation"] = "d"*32
            elif mode == "wrong_source":
                row["header"]["source_only"] = False
            elif mode == "wrong_key":
                row["spec"]["cache_seconds"] = 120
            with self.subTest(mode=mode), self.assertRaises(SnapshotError):
                await publish_saved_executive(db, owner_id="fixture-owner",
                    key=key, generation=generation, now=STAMP)
            cache.update_one.assert_not_awaited()

    async def test_completed_generation_publisher_is_optional_and_scoped(self):
        from whatsapp_dashboard_projection import publish_completed_executive
        db, row, jobs, cache, key, generation = self.fixture()
        for enabled, owner, claim in (
            (False, "fixture-owner", row),
            (True, "another-owner", row),
            (True, "fixture-owner", {**row, "family": "operational_ledger"}),
            (True, "fixture-owner", {**row, "actor_id": "other"}),
            (True, "fixture-owner", {**row, "spec": {**row["spec"], "filters": {}}}),
        ):
            self.assertEqual(await publish_completed_executive(db, claim,
                enabled=enabled, owner_id=owner, now=STAMP), "skipped")
        jobs.find_one.assert_not_awaited()
        cache.update_one.assert_not_awaited()
        self.assertEqual(await publish_completed_executive(db, row,
            enabled=True, owner_id="fixture-owner", now=STAMP), "partial")
        jobs.find_one.assert_awaited_once()
        cache.update_one.assert_awaited_once()
        jobs.find_one.side_effect = OSError("synthetic-private-error")
        self.assertEqual(await publish_completed_executive(db, row,
            enabled=True, owner_id="fixture-owner", now=STAMP), "unavailable")
        cache.update_one.assert_awaited_once()

    async def test_missing_saved_report_never_requests_recomputation(self):
        from whatsapp_dashboard_projection import publish_saved_executive
        db, row, jobs, cache, key, generation = self.fixture()
        jobs.find_one.return_value = None
        self.assertEqual(await publish_saved_executive(db, owner_id="fixture-owner",
            key=key, generation=generation, now=STAMP), "unavailable")
        jobs.find_one.assert_awaited_once()
        cache.update_one.assert_not_awaited()


class SignedCommercialServiceTests(IsolatedAsyncioTestCase):
    def service(self, *, value=None, nonce_ok=True):
        collection = Mock()
        collection.find_one = AsyncMock(return_value={"snapshot": build() if value is None else value})
        claim = Mock(return_value=nonce_ok)
        service = CommercialReadService(collection, fixed_owner_id="fixture-owner",
            active_keys={"commercial-fixture": b"synthetic-commercial-key-32-bytes!"},
            claim_nonce=claim, clock=lambda: STAMP)
        return service, collection, claim

    def request(self, *, path=COMMERCIAL_PATH, body=BODY, nonce="b"*32,
                timestamp=str(int(STAMP.timestamp())), key_id="commercial-fixture",
                secret=b"synthetic-commercial-key-32-bytes!"):
        digest = hashlib.sha256(body).hexdigest()
        message = "\n".join(("POST", path, timestamp, nonce, key_id, digest)).encode("ascii")
        return dict(method="POST", path=path, body=body, timestamp=timestamp,
                    nonce=nonce, key_id=key_id,
                    signature=hmac.new(secret, message, hashlib.sha256).hexdigest())

    async def test_signed_latest_read_projects_only_fixed_merchant_data(self):
        snapshot = build()
        snapshot["customer_records"] = ["synthetic-private-marker"]
        snapshot["totals_sar"]["private_extra"] = "synthetic-private-marker"
        snapshot["shipping"][0]["private_extra"] = "synthetic-private-marker"
        service, collection, claim = self.service(value=snapshot)
        value = await service.read(**self.request())
        self.assertEqual(value["profit_before_operating_sar"], "300.00")
        self.assertEqual(value["schema"], "whatsapp_commercial_snapshot_v1")
        self.assertNotIn("synthetic-private-marker", json.dumps(value))
        collection.find_one.assert_awaited_once_with(
            {"_id": latest_snapshot_key("fixture-owner", DAY)}, {"_id": 0, "snapshot": 1})
        claim.assert_called_once()

    async def test_unknown_owner_field_wrong_purpose_and_bad_signature_denied_before_read(self):
        for request in (
            self.request(body=b'{"action":"latest","owner":"other"}'),
            self.request(path="/api/internal/whatsapp/catalog/read"),
            self.request(secret=b"other-synthetic-commercial-key-32"),
            self.request(timestamp=str(int(STAMP.timestamp()) - 301)),
            self.request(key_id="unknown-key"),
        ):
            service, collection, claim = self.service()
            with self.subTest(request=request), self.assertRaises(StageServiceUnauthorized):
                await service.read(**request)
            collection.find_one.assert_not_awaited()
            claim.assert_not_called()

    async def test_replayed_nonce_fails_before_cache_access(self):
        service, collection, claim = self.service(nonce_ok=False)
        with self.assertRaises(StageServiceUnauthorized):
            await service.read(**self.request())
        collection.find_one.assert_not_awaited()
        claim.assert_called_once()

    async def test_no_snapshot_and_database_failure_are_optional_unavailable(self):
        service, collection, claim = self.service()
        collection.find_one.return_value = None
        self.assertEqual(await service.read(**self.request()), {"status": "unavailable"})
        collection.find_one.side_effect = OSError("synthetic-private-error")
        with self.assertRaisesRegex(CommercialReadUnavailable, "^commercial_summary_unavailable$"):
            await service.read(**self.request(nonce="c"*32))
