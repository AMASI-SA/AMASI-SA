"""Isolated boundary tests against the accepted native projection functions."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import ipaddress
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit
import uuid

FILE = Path(__file__).with_name("cache_readiness.py")
SPEC = importlib.util.spec_from_file_location("wa_cache_readiness_tested", FILE)
tool = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = tool
SPEC.loader.exec_module(tool)
ROOT = Path(__file__).resolve().parents[2]
SOURCE = tool.load_source(ROOT)
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
OWNER = "private-fixture-owner-never-print"
TTL = [{"name": "expires_at_1", "key": {"expires_at": 1}, "expireAfterSeconds": 0}]


def environment():
    result = {tool.OWNER_ENV: OWNER, "AMASI_WHATSAPP_STAGE_OWNER_ID": OWNER}
    for scope in ("COMMERCIAL", "PRODUCT_COMMERCIAL"):
        result["AMASI_WHATSAPP_" + scope + "_OWNER_ID"] = OWNER
        result["AMASI_WHATSAPP_" + scope + "_ENABLED"] = "1"
    return result


def saved(kind, days=30):
    day = NOW.astimezone(tool.RIYADH).date().isoformat()
    filters = ({"from_date": day, "to_date": day} if kind == "executive"
               else SOURCE.product.filters_for(NOW, days))
    resource = "executive" if kind == "executive" else "top-products"
    spec = {"owner_id": OWNER, "actor_id": OWNER, "family": "dashboard_card",
            "resource": resource, "currency": "SAR", "projection_version": "dashboard-card-v1",
            "filters": filters, "period": list(filters.values()),
            "request": {"path": "/api/dashboard-v2/cards/" + resource, "method": "GET", "query": filters}}
    key = hashlib.sha256(json.dumps(["demand-read-v1", spec], sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    generation = hashlib.sha256((kind + str(days)).encode()).hexdigest()[:32]
    if kind == "executive":
        header = {"dashboard_source": "mezan_v2", "source_only": True,
            "accounting_write_reached": False, "qoyod_write_reached": False, "range": filters,
            "totals": {"accounting_currency": "SAR", "total_sales": 1000,
                "total_product_cost": 400, "total_shipping_cost": 100, "total_payment_fees": 50,
                "total_ads_cost": 150, "operating_expenses_total": 80, "net_profit": 220,
                "total_orders": 10, "missing_product_cost_count": 0,
                "incomplete_profit_orders_count": 0, "no_products_orders_count": 0},
            "shipping_breakdown": [{"name": "SMSA", "orders_count": 10, "total_cost": 100}],
            "payment_breakdown": [{"key": "salla", "orders_count": 10, "fee_amount": 50}]}
    else:
        header = {"financial_cohort": {"complete": True, "review_orders": 0,
                    "reader_version": "financial-cohort-deferred-dashboard-v2"},
                  "product_cost_v2": {"product_rows": [
                      {"identity": "123", "salla_product_id": "123", "mezan_product_id": "private-product-identity",
                       "catalog_product_found": True, "units_sold": 7, "total_sales": 100, "total_cost": 70,
                       "sales_currency_conversion_complete": True, "cost_status": "complete",
                       "cost_is_partial": False, "uses_salla_fallback": False, "missing_everywhere": False}]}}
    return {"_id": key, "owner_id": OWNER, "actor_id": OWNER, "family": "dashboard_card",
            "status": "ready", "generation": generation, "generated_at": NOW-timedelta(minutes=5),
            "code_version": "demand-read-v1", "paged": False, "spec": spec, "header": header}


def job(row, kind):
    return tool.Job(kind, row["_id"], row["generation"])


def get(row, path):
    for part in path.split("."):
        row = row.get(part) if isinstance(row, dict) else None
    return row


def expression(value, row):
    """Small test store evaluator, never a production compatibility substitute."""
    if isinstance(value, str) and value.startswith("$"):
        return get(row, value[1:])
    if isinstance(value, dict):
        if "$literal" in value:
            return deepcopy(value["$literal"])
        if "$ifNull" in value:
            first, fallback = value["$ifNull"]
            found = expression(first, row)
            return found if found is not None else expression(fallback, row)
        if "$lt" in value:
            left, right = value["$lt"]
            return expression(left, row) < expression(right, row)
        if "$cond" in value:
            condition, yes, no = value["$cond"]
            return expression(yes if expression(condition, row) else no, row)
    return deepcopy(value)


class Cursor:
    def __init__(self, rows, delay=0):
        self.rows, self.delay = rows, delay

    async def to_list(self, length):
        await asyncio.sleep(self.delay)
        return deepcopy(self.rows[:length])


class Collection:
    def __init__(self, name, rows=()):
        self.name, self.rows = name, {row["_id"]: deepcopy(row) for row in rows}
        self.reads, self.writes, self.index_reads = [], [], []
        self.indexes, self.delay, self.on_read, self.on_write = deepcopy(TTL), 0, None, None

    def list_indexes(self, session=None, comment=None):
        # Match PyMongo 4.18.3, not Motor's forwarding **kwargs signature:
        # accepting arbitrary options here hid the real maxTimeMS failure.
        self.index_reads.append({"session": session, "comment": comment})
        return Cursor(self.indexes, self.delay)

    async def find_one(self, query, projection, **kwargs):
        self.reads.append((deepcopy(query), deepcopy(projection), kwargs))
        if self.on_read:
            self.on_read(self, query)
        row = self.rows.get(query.get("_id"))
        if row is None or any(get(row, key) != value for key, value in query.items()):
            return None
        # Actual production projections are asserted below; fixtures themselves
        # contain only the native saved-report fields, not customer records.
        return deepcopy(row)

    async def update_one(self, query, update, **kwargs):
        self.writes.append((deepcopy(query), deepcopy(update), kwargs))
        if self.on_write:
            self.on_write(self, query)
        row = self.rows.get(query["_id"], {"_id": query["_id"]})
        changed = {name: expression(value, row) for name, value in update[0]["$set"].items()}
        self.rows[query["_id"]] = {**row, **changed}
        return types.SimpleNamespace(matched_count=1, modified_count=1)


class DB(dict):
    def __init__(self, rows=()):
        super().__init__({name: Collection(name, rows if name == tool.JOBS else ())
                         for name in (tool.JOBS, tool.COMMERCIAL, tool.PRODUCT, tool.INVENTORY)})
        self.touched = []

    def __getitem__(self, name):
        self.touched.append(name)
        if name not in self:
            raise AssertionError("unpermitted collection access")
        return super().__getitem__(name)


class ReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def run_tool(self, db, jobs=(), **kwargs):
        return await tool.inspect(db, SOURCE, kwargs.pop("env", environment()),
                                  jobs=jobs, clock=kwargs.pop("clock", lambda: NOW), **kwargs)

    def assert_safe(self, result):
        text = json.dumps(result)
        for forbidden in (OWNER, "private-product-identity", "total_sales", "totals_sar", "mongodb://", "secret-fixture"):
            self.assertNotIn(forbidden, text)

    async def test_default_preview_has_no_mutations_even_with_ready_jobs(self):
        rows = [saved("executive"), saved("product")]
        db = DB(rows)
        answer = await self.run_tool(db, [job(rows[0], "executive"), job(rows[1], "product")])
        self.assertTrue(answer["ok"])
        self.assertTrue(answer["apply_ready"])
        self.assertEqual(answer["writes_attempted"], 0)
        self.assertTrue(all(not collection.writes for collection in db.values()))
        self.assertTrue(all(source["eligible"] for source in answer["sources"]))
        self.assert_safe(answer)
        projection = db[tool.JOBS].reads[0][1]
        self.assertIn("$map", projection["header.shipping_breakdown"]["$cond"][1])
        self.assertEqual(projection["header.shipping_breakdown"]["$cond"][1]["$map"]["input"]["$slice"][-1], 101)
        self.assertNotIn("header", projection)
        self.assertEqual(db[tool.JOBS].reads[1][1]["header.product_cost_v2.product_rows"], {"$slice": 1001})

    async def test_preview_useful_before_flags_enabled(self):
        row = saved("product")
        env = environment()
        env.pop("AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED")
        answer = await self.run_tool(DB([row]), [job(row, "product")], env=env)
        self.assertTrue(answer["ok"])
        self.assertFalse(answer["apply_ready"])
        self.assertTrue(answer["sources"][0]["eligible"])
        self.assertIn("product_feature_not_enabled", answer["blockers"])

    async def test_apply_four_exact_jobs_readback_and_only_derived_writes(self):
        rows = [saved("executive")] + [saved("product", days) for days in (7, 30, 90)]
        db = DB(rows)
        answer = await self.run_tool(db, [job(row, "executive" if i == 0 else "product")
                                        for i, row in enumerate(rows)], apply=True)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["writes_completed"], 4)
        self.assertTrue(answer["after"]["commercial"]["available"])
        self.assertEqual(answer["after"]["commercial"]["quality"], "partial")
        self.assertEqual([row["observed_product_count"] for row in answer["after"]["product_windows"]], [1, 1, 1])
        self.assertTrue(all(not row["profit_verified"] for row in answer["after"]["product_windows"]))
        self.assertEqual(len(db[tool.COMMERCIAL].writes), 1)
        self.assertEqual(len(db[tool.PRODUCT].writes), 3)
        self.assertEqual(db[tool.JOBS].writes, [])
        self.assertEqual(db[tool.INVENTORY].writes, [])
        self.assertLessEqual(answer["bounded_reads"], tool.MAX_READS)
        self.assert_safe(answer)

    async def test_all_requested_scopes_and_ttls_checked_before_first_write(self):
        rows = [saved("executive"), saved("product")]
        requests = [job(rows[0], "executive"), job(rows[1], "product")]
        for cause in ("missing_ttl", "partial_ttl", "wrong_owner", "disabled"):
            with self.subTest(cause=cause):
                db, env = DB(rows), environment()
                if cause == "missing_ttl":
                    db[tool.PRODUCT].indexes = []
                elif cause == "partial_ttl":
                    db[tool.PRODUCT].indexes[0]["partialFilterExpression"] = {"schema": "different"}
                elif cause == "wrong_owner":
                    env["AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID"] = "other-owner"
                else:
                    env["AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED"] = "0"
                answer = await self.run_tool(db, requests, env=env, apply=True)
                self.assertFalse(answer["ok"])
                self.assertEqual(answer["writes_attempted"], 0)
                self.assertFalse(db[tool.COMMERCIAL].writes)

    async def test_ttl_accepts_bson_integer_subclass_but_not_boolean(self):
        class Int64(int):
            pass
        class SON(dict):
            pass
        row = saved("product")
        for value, expected in ((Int64(0), True), (False, False), (Int64(60), False)):
            db = DB([row])
            # list_indexes uses PyMongo CodecOptions(SON), unlike find_one.
            db[tool.PRODUCT].indexes[0] = SON(db[tool.PRODUCT].indexes[0])
            db[tool.PRODUCT].indexes[0]["expireAfterSeconds"] = value
            answer = await self.run_tool(db, [job(row, "product")])
            self.assertEqual(answer["apply_ready"], expected)

    async def test_foreign_superseded_future_previous_day_and_filtered_sources_rejected(self):
        for kind in ("executive", "product"):
            for change in ("owner", "generation", "future", "yesterday", "filtered", "incomplete"):
                with self.subTest(kind=kind, change=change):
                    row = saved(kind)
                    request = job(row, kind)
                    if change == "owner": row["owner_id"] = "other-owner"
                    elif change == "generation": row["generation"] = "f" * 32
                    elif change == "future": row["generated_at"] = NOW + timedelta(seconds=1)
                    elif change == "yesterday": row["generated_at"] = NOW - timedelta(days=1)
                    elif change == "filtered": row["spec"]["filters"]["extra"] = "anything"
                    elif kind == "product": row["header"]["financial_cohort"]["complete"] = False
                    else: row["header"]["source_only"] = False
                    answer = await self.run_tool(DB([row]), [request], apply=True)
                    self.assertFalse(answer["ok"])
                    self.assertEqual(answer["writes_attempted"], 0)

    async def test_generation_changed_between_preview_and_apply(self):
        row = saved("product")
        db = DB([row])
        def changed(collection, _query):
            if len(collection.reads) == 2:
                collection.rows[row["_id"]]["generation"] = "f" * 32
        db[tool.JOBS].on_read = changed
        answer = await self.run_tool(db, [job(row, "product")], apply=True)
        self.assertFalse(answer["ok"])
        self.assertIn("job_changed_since_preview", answer["blockers"])
        self.assertEqual(answer["writes_attempted"], 0)

    async def test_generation_changed_immediately_before_write(self):
        row = saved("product")
        db = DB([row])
        def changed(collection, _query):
            if len(collection.reads) == 3:
                collection.rows[row["_id"]]["generation"] = "f" * 32
        db[tool.JOBS].on_read = changed
        answer = await self.run_tool(db, [job(row, "product")], apply=True)
        self.assertIn("job_changed_before_write", answer["blockers"])
        self.assertEqual(answer["writes_attempted"], 0)

    async def test_partial_apply_is_reported_without_rollback_or_false_success(self):
        rows = [saved("executive"), saved("product")]
        db = DB(rows)
        db[tool.COMMERCIAL].on_write = lambda *_: db[tool.JOBS].rows[rows[1]["_id"]].update(generation="f" * 32)
        answer = await self.run_tool(db, [job(rows[0], "executive"), job(rows[1], "product")], apply=True)
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["writes_completed"], 1)
        self.assertEqual(len(answer["publish_results"]), 1)
        self.assertEqual(db[tool.PRODUCT].writes, [])
        self.assertTrue(answer["after"]["commercial"]["available"])
        self.assertFalse(answer["after"]["product_windows"][1]["available"])

    async def test_scope_or_ttl_removed_during_apply_blocks_write(self):
        for change in ("scope", "ttl"):
            row, env = saved("product"), environment()
            db = DB([row])
            def changed(collection, _query):
                if len(collection.reads) == 2:
                    if change == "scope":
                        env["AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED"] = "0"
                    else:
                        db[tool.PRODUCT].indexes = []
            db[tool.JOBS].on_read = changed
            answer = await self.run_tool(db, [job(row, "product")], apply=True, env=env)
            self.assertFalse(answer["ok"])
            self.assertEqual(answer["writes_attempted"], 0)

    async def test_write_exception_is_uncertain_and_never_echoes_details(self):
        row, db = saved("product"), DB([saved("product")])
        def fail(*_): raise RuntimeError("secret-fixture " + OWNER)
        db[tool.PRODUCT].on_write = fail
        answer = await self.run_tool(db, [job(row, "product")], apply=True)
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["writes_attempted"], 1)
        self.assertEqual(answer["writes_completed"], 0)
        self.assertTrue(answer["write_completion_unknown"])
        self.assertIn("cache_write_completion_unknown", answer["blockers"])
        self.assert_safe(answer)

    async def test_publisher_success_does_not_claim_preserved_unusable_cache_ready(self):
        row = saved("product")
        db = DB([row])
        key = SOURCE.cache._owner_key(OWNER, SOURCE.cache._closed_day(NOW))
        db[tool.PRODUCT].rows[key] = {"_id": key, "schema": "wrong-schema",
            "window_end_riyadh": "2026-12-07", "expires_at": NOW+timedelta(hours=1),
            "dashboard_30": {"as_of": NOW, "generation": "c" * 32, "window_days": 30, "products": {}}}
        answer = await self.run_tool(db, [job(row, "product")], apply=True)
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["publish_results"][0]["publisher_status"], "published_or_unchanged")
        self.assertFalse(answer["after"]["product_windows"][1]["available"])

    async def test_inventory_reports_hook_requirement_and_never_rebuilds(self):
        db = DB()
        answer = await self.run_tool(db)
        self.assertTrue(answer["ok"])
        self.assertFalse(answer["apply_ready"])
        self.assertEqual(answer["before"]["inventory"]["next_action"], "needs_native_refresh_hook")
        self.assertEqual(set(db.touched), {tool.JOBS, tool.COMMERCIAL, tool.PRODUCT, tool.INVENTORY} - {tool.JOBS})
        self.assertEqual(len(db[tool.INVENTORY].reads), 1)
        self.assertFalse(answer["before"]["inventory"]["inventory_refresh_requested"])

    async def test_inventory_stale_at_ten_minutes_and_no_stock_guessed(self):
        key = SOURCE.cache._owner_key(OWNER, SOURCE.cache._closed_day(NOW))
        for seconds, expected in ((599, True), (601, False)):
            db = DB()
            db[tool.PRODUCT].rows[key] = {"_id": key, "schema": SOURCE.cache.SCHEMA,
                "window_end_riyadh": "2026-12-07", "expires_at": NOW+timedelta(hours=1),
                "catalog_stock": {"as_of": NOW-timedelta(seconds=seconds), "inventory_generation": "a" * 32,
                                  "products": {"123": "observed_positive", "456": "unknown"}}}
            answer = await self.run_tool(db)
            self.assertEqual(answer["before"]["inventory"]["cache_available"], expected)
            self.assertFalse(answer["before"]["inventory"]["saleability_verified"])

    async def test_readback_rejects_naive_iso_strings_and_invalid_product_ids(self):
        row = saved("product")
        observation = SOURCE.product.project_saved_card(row, owner=OWNER, key=row["_id"],
                                                      generation=row["generation"], now=NOW)
        for bad in ("naive_string", "invalid_id"):
            key = SOURCE.cache._owner_key(OWNER, SOURCE.cache._closed_day(NOW))
            value = deepcopy(observation)
            stock = {"as_of": NOW, "inventory_generation": "a" * 32, "products": {"123": "observed_positive"}}
            if bad == "naive_string":
                value["as_of"] = NOW.replace(tzinfo=None).isoformat()
                stock["as_of"] = NOW.replace(tzinfo=None).isoformat()
            else:
                value["products"] = {"not-a-canonical-product": next(iter(value["products"].values()))}
                stock["products"] = {"0": "observed_positive"}
            db = DB()
            db[tool.PRODUCT].rows[key] = {"_id": key, "schema": SOURCE.cache.SCHEMA,
                "window_end_riyadh": "2026-12-07", "expires_at": NOW+timedelta(hours=1),
                "dashboard_30": value, "catalog_stock": stock}
            answer = await self.run_tool(db)
            self.assertFalse(answer["before"]["product_windows"][1]["available"])
            self.assertFalse(answer["before"]["inventory"]["cache_available"])
        self.assertEqual(tool._stamp(NOW.replace(tzinfo=None)), NOW)

    def test_source_pin_rejects_modified_missing_foreign_and_symlink_before_import(self):
        for change in ("modified", "missing", "foreign", "symlink"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for relative in tool.SOURCE_HASHES:
                    path = root / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes((ROOT / relative).read_bytes())
                target = root / "backend/order_engine/whatsapp_product_commercial_facts.py"
                if change == "modified":
                    target.write_bytes(target.read_bytes() + b"\nraise RuntimeError('unreviewed')\n")
                elif change == "missing":
                    target.unlink()
                elif change == "foreign":
                    target.write_bytes(b"raise RuntimeError('unreviewed foreign source')\n")
                else:
                    target.unlink()
                    target.symlink_to(ROOT / "backend/order_engine/whatsapp_product_commercial_facts.py")
                with patch("builtins.compile", side_effect=AssertionError("source executed before pins checked")) as compiler:
                    with self.assertRaises(tool.ReadinessError):
                        tool.load_source(root)
                    compiler.assert_not_called()

    async def test_index_timeout_is_bounded_and_sanitized(self):
        db = DB()
        db[tool.COMMERCIAL].delay = 1
        with patch.object(tool, "READ_SECONDS", .01):
            answer = await self.run_tool(db)
        self.assertIn("database_timeout", answer["blockers"])
        self.assertEqual(answer["writes_attempted"], 0)
        self.assert_safe(answer)

    async def test_database_error_never_echoes_uri_or_private_value(self):
        db = DB()
        def fail(*_): raise RuntimeError("mongodb://secret-fixture@host/" + OWNER)
        db[tool.COMMERCIAL].on_read = fail
        answer = await self.run_tool(db)
        self.assertIn("database_read_failed", answer["blockers"])
        self.assert_safe(answer)

    async def test_capacity_and_explicit_operator_scope(self):
        row = saved("product")
        for requests, env, code in (([job(row, "product")] * 4, environment(), "job_scope_invalid"),
                                    ([], {}, "operator_owner_required")):
            answer = await self.run_tool(DB([row]), requests, env=env, apply=True)
            self.assertIn(code, answer["blockers"])
            self.assertEqual(answer["writes_attempted"], 0)
        row["header"]["product_cost_v2"]["product_rows"] *= 1001
        answer = await self.run_tool(DB([row]), [job(row, "product")], apply=True)
        self.assertIn("selected_source_unavailable", answer["blockers"])

    async def test_midnight_change_does_not_publish_previous_business_day(self):
        row, current = saved("product"), [NOW]
        db = DB([row])
        def move_clock(collection, _query):
            if len(collection.reads) == 2:
                current[0] = NOW+timedelta(days=1)
        db[tool.JOBS].on_read = move_clock
        answer = await self.run_tool(db, [job(row, "product")], apply=True, clock=lambda: current[0])
        self.assertIn("business_day_changed", answer["blockers"])
        self.assertEqual(answer["writes_attempted"], 0)

    def test_cli_invalid_input_sanitized(self):
        out = io.StringIO()
        with patch("sys.stdout", out):
            code = tool.main(["--source-root", str(ROOT), "--bad-secret-fixture", OWNER])
        self.assertEqual(code, 2)
        self.assertNotIn(OWNER, out.getvalue())
        self.assertNotIn("secret-fixture", out.getvalue())

    def test_integration_uri_rejects_nonloopback_credentials_srv_and_options(self):
        for value in ("mongodb://203.0.113.1:27017", "mongodb://localhost:27017",
                      "mongodb://user:password@127.0.0.1", "mongodb+srv://127.0.0.1",
                      "mongodb://127.0.0.1/production", "mongodb://127.0.0.1/?replicaSet=untrusted",
                      "mongodb://127.0.0.1,203.0.113.1"):
            with self.subTest(value=value), self.assertRaises(AssertionError):
                loopback_test_uri(value)
        self.assertEqual(loopback_test_uri("mongodb://127.0.0.1:27017"), "mongodb://127.0.0.1:27017")


def loopback_test_uri(value):
    """No DNS, credentials, external peer discovery, or operator database."""
    try:
        uri = urlsplit(value)
        if (uri.scheme != "mongodb" or uri.username is not None or uri.password is not None
                or uri.path not in ("", "/") or uri.fragment or "," in uri.netloc
                or parse_qsl(uri.query) not in ([], [("directConnection", "true")])
                or not ipaddress.ip_address(uri.hostname).is_loopback
                or (uri.port is not None and not 1 <= uri.port <= 65535)):
            raise ValueError
    except (ValueError, TypeError):
        raise AssertionError("integration_requires_literal_loopback_mongodb") from None
    return value


@unittest.skipUnless(os.environ.get("WA_READINESS_TEST_MONGO_URI"), "isolated Mongo integration opt-in not set")
class MongoIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = loopback_test_uri(os.environ["WA_READINESS_TEST_MONGO_URI"])
        from motor.motor_asyncio import AsyncIOMotorClient
        from pymongo.monitoring import CommandListener
        class Commands(CommandListener):
            def __init__(self): self.names = []
            def started(self, event): self.names.append(event.command_name)
            def succeeded(self, event): pass
            def failed(self, event): pass
        self.commands = Commands()
        self.client = AsyncIOMotorClient(uri, directConnection=True, tz_aware=True,
            serverSelectionTimeoutMS=2000, socketTimeoutMS=2500, maxPoolSize=2,
            event_listeners=[self.commands])
        await self.client.admin.command("ping")
        self.database_name = "wa_readiness_test_" + uuid.uuid4().hex
        self.db = self.client[self.database_name]
        # Synthetic source clock: noon of the current Riyadh day keeps the
        # five-minute fixture age within that day and its TTL in the future.
        self.now = datetime.now(timezone.utc).astimezone(tool.RIYADH).replace(
            hour=12, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        with patch.object(sys.modules[__name__], "NOW", self.now):
            self.rows = [saved("executive")] + [saved("product", days) for days in tool.WINDOWS]
        await self.db[tool.JOBS].insert_many(deepcopy(self.rows))
        for name in (tool.COMMERCIAL, tool.PRODUCT):
            await self.db[name].create_index("expires_at", expireAfterSeconds=0)
        self.jobs = [job(row, "executive" if i == 0 else "product") for i, row in enumerate(self.rows)]
        self.commands.names.clear()

    async def asyncTearDown(self):
        if hasattr(self, "database_name"):
            self.assertRegex(self.database_name, r"^wa_readiness_test_[a-f0-9]{32}$")
            await self.client.drop_database(self.database_name)
        if hasattr(self, "client"):
            self.client.close()

    async def test_real_projection_preview_apply_and_readback(self):
        # The production query must bound arrays without fetching extra fields.
        extra = {"name": "SMSA", "orders_count": 1, "total_cost": 1,
                 "private_extra": "must-not-be-projected"}
        await self.db[tool.JOBS].update_one({"_id": self.rows[0]["_id"]},
            {"$set": {"header.shipping_breakdown": [extra] * 120}})
        projection = tool._bounded_job_projection({"header.shipping_breakdown.name": 1,
            "header.shipping_breakdown.orders_count": 1, "header.shipping_breakdown.total_cost": 1})
        observed = await self.db[tool.JOBS].find_one({"_id": self.rows[0]["_id"]}, projection, max_time_ms=1500)
        self.assertEqual(len(observed["header"]["shipping_breakdown"]), 101)
        self.assertEqual(set(observed["header"]["shipping_breakdown"][0]), {"name", "orders_count", "total_cost"})
        await self.db[tool.JOBS].replace_one({"_id": self.rows[0]["_id"]}, deepcopy(self.rows[0]))
        self.commands.names.clear()
        preview = await tool.inspect(self.db, SOURCE, environment(), jobs=self.jobs, clock=lambda: self.now)
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(preview["apply_ready"], preview)
        self.assertEqual(preview["writes_attempted"], 0)
        self.assertFalse(set(self.commands.names) & {"insert", "update", "delete", "findAndModify", "createIndexes"})
        self.assertEqual(await self.db[tool.COMMERCIAL].count_documents({}), 0)
        self.assertEqual(await self.db[tool.PRODUCT].count_documents({}), 0)
        applied = await tool.inspect(self.db, SOURCE, environment(), jobs=self.jobs, apply=True, clock=lambda: self.now)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["writes_completed"], 4)
        self.assertTrue(applied["after"]["commercial"]["available"])
        self.assertEqual([row["observed_product_count"] for row in applied["after"]["product_windows"]], [1, 1, 1])
        self.assertEqual(await self.db[tool.COMMERCIAL].count_documents({}), 1)
        self.assertEqual(await self.db[tool.PRODUCT].count_documents({}), 1)
        self.assertEqual(set(await self.db.list_collection_names()), {tool.JOBS, tool.COMMERCIAL, tool.PRODUCT})
        self.assertEqual(await self.db[tool.JOBS].count_documents({"status": "ready"}), 4)

    async def test_real_superseded_generation_is_never_applied(self):
        await self.db[tool.JOBS].update_one({"_id": self.rows[1]["_id"]}, {"$set": {"generation": "f" * 32}})
        answer = await tool.inspect(self.db, SOURCE, environment(), jobs=[self.jobs[1]], apply=True, clock=lambda: self.now)
        self.assertFalse(answer["ok"])
        self.assertIn("selected_source_unavailable", answer["blockers"])
        self.assertNotIn("database_read_failed", answer["blockers"])
        self.assertEqual(answer["writes_attempted"], 0)
        self.assertEqual(await self.db[tool.PRODUCT].count_documents({}), 0)


if __name__ == "__main__":
    unittest.main()
