"""Fixed health projection and explicitly opted-in, synthetic-only DB preflight."""
import asyncio
import ast
import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import whatsapp_sender_index_audit as audit
from backend.tests.test_whatsapp_sender_index_audit import Database, Log, metadata


OWNER = "synthetic-owner-canary"


def environment(**changes):
    result = {
        audit.AUDIT_FLAG: "1", audit.PREFLIGHT_FLAG: "1", audit.SETUP_FLAG: "0",
        "AMASI_WHATSAPP_STAGE_OWNER_ID": OWNER,
        "MEZAN_AMASI_BROWSER_OWNER_ID": OWNER,
    }
    result.update(changes)
    return result


def indexed_plan():
    return {"ok": 1, "queryPlanner": {"winningPlan": {
        "stage": "SORT_MERGE", "inputStages": [
            {"stage": "IXSCAN", "keyPattern": dict(spec["key"]),
             "indexName": "PRIVATE-INDEX-CANARY", "filter": {"PRIVATE": OWNER}}
            for spec in metadata().values()
        ],
    }}}


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.limit_value = None
        self.time_limit = None

    def limit(self, value):
        self.limit_value = value
        return self

    def max_time_ms(self, value):
        self.time_limit = value
        return self

    def __aiter__(self):
        async def iterate():
            for row in self.rows[:self.limit_value]:
                yield copy.deepcopy(row)
        return iterate()


class PreflightDatabase(Database):
    def __init__(self, *, rows=None, result=None, plan=None, cost=None):
        super().__init__(result=result)
        self.rows = rows if rows is not None else [{
            "user_id": OWNER, "store_id": 1673234356,
            "status": "connected", "store_domain": "https://amasi-sa.com/ar",
            "access_token": "PRIVATE-TOKEN-CANARY",
        }]
        self.salla_integrations = self
        self.finds = []
        self.plan = indexed_plan() if plan is None else plan
        self.cost = {"executionSuccess": True, "nReturned": 0,
                     "totalDocsExamined": 0, "totalKeysExamined": 24,
                     "executionTimeMillis": 1} if cost is None else cost

    def find(self, query, projection):
        cursor = Cursor(self.rows)
        self.finds.append((copy.deepcopy(query), copy.deepcopy(projection), cursor))
        return cursor

    async def command(self, command):
        if "createIndexes" in command:
            self.calls.append(copy.deepcopy(command))
            for spec in command["indexes"]:
                self.result[spec["name"]] = copy.deepcopy(spec)
            return {"ok": 1}
        if "explain" in command:
            self.calls.append(copy.deepcopy(command))
            result = copy.deepcopy(self.plan)
            if command["verbosity"] == "executionStats":
                result["executionStats"] = copy.deepcopy(self.cost)
            return result
        return await super().command(command)


class SenderPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_indexable_or_branch_carries_the_same_tenant_date_and_source_bounds(self):
        from backend.whatsapp_sender_query import sender_recent_filter
        values = ["__SYNTHETIC_PHONE__", -101]
        query = sender_recent_filter(
            user_id=OWNER, exact_values=values, oldest="2026-11-14", tomorrow="2026-11-30")
        self.assertEqual(set(query), {"$or"})
        self.assertEqual(len(query["$or"]), 3)
        fields = {"customer_mobile", "raw_by_source.salla_direct.customer.mobile",
                  "raw_by_source.salla_direct.customer.phone"}
        found = set()
        for branch in query["$or"]:
            self.assertEqual(branch["user_id"], OWNER)
            self.assertEqual(branch["order_date"], {"$gte": "2026-11-14", "$lt": "2026-11-30"})
            self.assertEqual(branch["raw_by_source.salla_direct"], {"$exists": True})
            field, = fields.intersection(branch)
            self.assertEqual(set(branch), {field, "user_id", "order_date", "raw_by_source.salla_direct"})
            self.assertEqual(branch[field], {"$in": values})
            found.add(field)
        self.assertEqual(found, fields)

    async def run_audit(self, db, env=None):
        app, log = SimpleNamespace(state=SimpleNamespace()), Log()
        task = audit.start_sender_index_audit(
            app, db, environment=environment() if env is None else env, log=log)
        self.assertIsNotNone(task)
        return app, await task, log

    async def test_retained_health_result_never_reads_database_or_exposes_private_values(self):
        app, report, log = await self.run_audit(PreflightDatabase())
        self.assertEqual(report["preflight"]["status"], "passed")
        self.assertEqual(report["matching_index_count"], 3)
        snapshot = audit.sender_readiness_snapshot(app, environment=environment())
        self.assertEqual(snapshot["audit"], "complete")
        self.assertEqual(snapshot["mode"], "off")
        self.assertFalse(snapshot["routes_mounted"])
        self.assertEqual(snapshot["preflight"]["status"], "passed")
        serialized = json.dumps(snapshot) + "".join(log.lines)
        self.assertNotIn("PRIVATE", serialized)
        self.assertNotIn(OWNER, serialized)
        # A completed task result is still an untrusted projection boundary.
        report["unexpected"] = OWNER
        report["preflight"]["probe_cost"]["private"] = OWNER
        self.assertNotIn(OWNER, json.dumps(audit.sender_readiness_snapshot(
            app, environment=environment())))

    async def test_unique_store_and_both_owner_settings_are_required_before_any_explain_or_ddl(self):
        for rows, change, verdict in (
            ([], {}, "not_found"),
            ([{"user_id": OWNER}] * 2, {}, "ambiguous"),
            ([{"user_id": "another-owner", "store_id": 1673234356,
               "status": "connected"}], {}, "owner_mismatch"),
            (None, {"MEZAN_AMASI_BROWSER_OWNER_ID": "another-owner"}, "configuration_mismatch"),
            (None, {"AMASI_WHATSAPP_STAGE_OWNER_ID": ""}, "unconfigured"),
            ([{"user_id": OWNER, "store_id": 1673234356, "status": "connected",
               "store_domain": "https://wrong.example"}], {}, "store_mismatch"),
        ):
            with self.subTest(verdict=verdict):
                db = PreflightDatabase(rows=rows, result={})
                _, report, _ = await self.run_audit(db, environment(**{
                    audit.SETUP_FLAG: "1", **change}))
                self.assertEqual(report["preflight"]["tenant"], verdict)
                self.assertFalse(any("explain" in c or "createIndexes" in c for c in db.calls))

    async def test_only_missing_approved_definitions_can_be_created_and_rechecked(self):
        data = metadata()
        kept = next(iter(data))
        data = {kept: data[kept]}
        db = PreflightDatabase(result=data)
        _, report, _ = await self.run_audit(db, environment(**{audit.SETUP_FLAG: "1"}))
        self.assertEqual(report["preflight"]["status"], "passed")
        self.assertEqual(report["matching_index_count"], 3)
        self.assertTrue(all(i["state"] == "matching" for i in report["indexes"]))
        self.assertNotIn("refreshed_metadata_projection", report["preflight"])
        writes = [c for c in db.calls if "createIndexes" in c]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["createIndexes"], "unified_orders")
        self.assertEqual(writes[0]["maxTimeMS"], 15000)
        self.assertEqual({i["name"] for i in writes[0]["indexes"]}, set(metadata()) - {kept})
        for definition in writes[0]["indexes"]:
            self.assertEqual(set(definition), {"name", "key", "partialFilterExpression", "collation"})
            self.assertEqual(definition["partialFilterExpression"], {
                "raw_by_source.salla_direct": {"$exists": True}})
            self.assertEqual(definition["collation"], {"locale": "simple"})
        self.assertEqual(sum("listIndexes" in c for c in db.calls), 2)

    async def test_missing_without_explicit_setup_and_conflicting_name_never_write(self):
        wrong = metadata()
        wrong[next(iter(wrong))]["unique"] = True
        for data, env, state in (({}, environment(), "missing"),
                                  (wrong, environment(**{audit.SETUP_FLAG: "1"}), "conflicting")):
            db = PreflightDatabase(result=data)
            _, report, _ = await self.run_audit(db, env)
            self.assertEqual(report["preflight"]["setup"], state)
            self.assertFalse(any("createIndexes" in c or "explain" in c for c in db.calls))

    async def test_equivalent_existing_names_are_reused_without_index_write(self):
        db = PreflightDatabase(result={"PRIVATE-ALIAS-" + str(i): spec
                                      for i, spec in enumerate(metadata().values())})
        _, report, _ = await self.run_audit(db, environment(**{audit.SETUP_FLAG: "1"}))
        self.assertEqual(report["preflight"]["status"], "passed")
        self.assertFalse(any("createIndexes" in c for c in db.calls))
        self.assertNotIn("PRIVATE", json.dumps(report))

    async def test_planner_must_pass_before_statistics_and_cost_must_be_bounded(self):
        for stage in ("COLLSCAN", "SORT"):
            plan = indexed_plan()
            plan["queryPlanner"]["winningPlan"]["inputStages"].append({"stage": stage})
            db = PreflightDatabase(plan=plan)
            _, report, _ = await self.run_audit(db)
            self.assertEqual(report["preflight"]["plan"], "blocked")
            self.assertEqual(report["preflight"]["plan_reason"],
                             "collection_scan" if stage == "COLLSCAN" else "blocking_sort")
            self.assertEqual([c["verbosity"] for c in db.calls if "explain" in c], ["queryPlanner"])
        db = PreflightDatabase(cost={"executionSuccess": True, "nReturned": 0,
                                    "totalDocsExamined": 257, "totalKeysExamined": 1,
                                    "executionTimeMillis": 1})
        _, report, _ = await self.run_audit(db)
        self.assertEqual(report["preflight"]["plan"], "cost_exceeded")
        self.assertNotIn("probe_cost", report["preflight"])

    async def test_tenant_query_projection_and_synthetic_find_never_request_customer_documents(self):
        db = PreflightDatabase()
        await self.run_audit(db)
        query, projection, cursor = db.finds[0]
        self.assertEqual(query, {"status": "connected", "store_id": {"$in": [1673234356, "1673234356"]}})
        self.assertEqual(projection, {"_id": 0, "user_id": 1, "store_id": 1, "store_domain": 1, "status": 1})
        self.assertEqual((cursor.limit_value, cursor.time_limit), (2, 1500))
        probes = [c for c in db.calls if "explain" in c]
        self.assertEqual([c["verbosity"] for c in probes], ["queryPlanner", "executionStats"])
        for command in probes:
            find = command["explain"]
            self.assertEqual(find["projection"], {"_id": 0, "order_number": 1})
            self.assertEqual((find["limit"], find["maxTimeMS"]), (4, 1500))
            for branch in find["filter"]["$or"]:
                self.assertEqual(branch["user_id"], OWNER)
                self.assertIn("$gte", branch["order_date"])
                self.assertIn("$lt", branch["order_date"])
                self.assertEqual(branch["raw_by_source.salla_direct"], {"$exists": True})
                field, = {f for _, f in audit.EXPECTED_INDEXES}.intersection(branch)
                values = branch[field]["$in"]
                self.assertEqual(len(values), 8)
                self.assertTrue(all((type(v) is int and v < 0) or
                                    (type(v) is str and v.startswith("__WA_PLAN_")) for v in values))

    async def test_invalid_preflight_configuration_and_enabled_lookup_never_access_database(self):
        for change in ({audit.PREFLIGHT_FLAG: "true"}, {audit.SETUP_FLAG: "true"},
                       {audit.PREFLIGHT_FLAG: "0", audit.SETUP_FLAG: "1"},
                       {audit.LOOKUP_FLAGS[1]: "1"}, {audit.LOOKUP_FLAGS[2]: "invalid"}):
            db, app = PreflightDatabase(), SimpleNamespace(state=SimpleNamespace())
            self.assertIsNone(audit.start_sender_index_audit(
                app, db, environment=environment(**change), log=Log()))
            self.assertFalse(db.calls)
            self.assertFalse(db.finds)

    async def test_health_states_are_fixed_and_follow_actual_route_mount(self):
        app = SimpleNamespace(state=SimpleNamespace(whatsapp_readonly_routes_mounted=True))
        snapshot = audit.sender_readiness_snapshot(app, environment={
            audit.LOOKUP_FLAGS[0]: "0", audit.LOOKUP_FLAGS[1]: "1", audit.LOOKUP_FLAGS[2]: "1"})
        self.assertEqual(snapshot["mode"], "attested_with_sender")
        self.assertTrue(snapshot["routes_mounted"])
        task = asyncio.create_task(asyncio.sleep(10))
        setattr(app.state, audit.TASK_ATTRIBUTE, task)
        self.assertEqual(audit.sender_readiness_snapshot(app, environment=environment())["audit"], "pending")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(audit.sender_readiness_snapshot(app, environment=environment())["audit"], "cancelled")

    async def test_lookup_enable_during_planning_prevents_execution_stats(self):
        env = environment()

        class ChangingDatabase(PreflightDatabase):
            async def command(self, command):
                reply = await super().command(command)
                if command.get("verbosity") == "queryPlanner":
                    env[audit.LOOKUP_FLAGS[1]] = "1"
                return reply

        db = ChangingDatabase()
        _, report, _ = await self.run_audit(db, env)
        self.assertEqual(report["preflight"]["status"], "blocked")
        self.assertEqual([c["verbosity"] for c in db.calls if "explain" in c], ["queryPlanner"])

    async def test_existing_health_handler_preserves_identity_and_readiness_without_network(self):
        # Load only the actual handler, avoiding the monolithic server's DB,
        # credentials and external background-worker import side effects.
        source = Path(__file__).resolve().parents[1] / "server.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        handler = next(node for node in tree.body
                       if isinstance(node, ast.AsyncFunctionDef) and node.name == "health_check")
        handler.decorator_list = []
        namespace = {
            "Response": SimpleNamespace,
            "app": SimpleNamespace(state=SimpleNamespace()),
            "is_ready": lambda app: False,
        }
        original = {"git_sha": "synthetic-source", "verified_identity_available": True}
        namespace["release_health_payload"] = lambda: original
        exec(compile(ast.Module(body=[handler], type_ignores=[]), str(source), "exec"), namespace)
        response = SimpleNamespace(headers={})
        with patch.dict("sys.modules", {"whatsapp_sender_index_audit": audit}), patch.dict("os.environ", {}, clear=True):
            result = await namespace["health_check"](response)
        self.assertEqual(response.status_code, 503)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(result["git_sha"], original["git_sha"])
        self.assertIsNot(result, original)
        self.assertNotIn("whatsapp_sender_readiness", original)
        self.assertEqual(result["whatsapp_sender_readiness"]["mode"], "off")


if __name__ == "__main__":
    unittest.main()
