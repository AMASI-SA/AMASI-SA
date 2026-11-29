"""Private synthetic metadata boundary; no Mongo/network/customer records."""
import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import whatsapp_sender_index_audit as audit


FLAG = "AMASI_WHATSAPP_SENDER_INDEX_AUDIT_ENABLED"
INDEXES = {
    "wa_sender_mobile_recent_v1": [
        ("user_id", 1), ("customer_mobile", 1),
        ("order_date", -1), ("order_number", -1),
    ],
    "wa_sender_salla_mobile_recent_v1": [
        ("user_id", 1), ("raw_by_source.salla_direct.customer.mobile", 1),
        ("order_date", -1), ("order_number", -1),
    ],
    "wa_sender_salla_phone_recent_v1": [
        ("user_id", 1), ("raw_by_source.salla_direct.customer.phone", 1),
        ("order_date", -1), ("order_number", -1),
    ],
}


def metadata():
    return {
        name: {"key": keys, "partialFilterExpression": {
            "raw_by_source.salla_direct": {"$exists": True},
        }} for name, keys in INDEXES.items()
    }


class Log:
    def __init__(self):
        self.lines = []

    def info(self, template, value):
        self.lines.append(template % value)


class Database:
    """Only an index-metadata boundary is supported by this fake database."""
    def __init__(self, result=None, *, block=False, error=False, cursor_id=0):
        self.result = metadata() if result is None else result
        self.block = block
        self.error = error
        self.cursor_id = cursor_id
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def command(self, command):
        self.calls.append(copy.deepcopy(command))
        if "killCursors" in command:
            return {"ok": 1}
        if command != {"listIndexes": "unified_orders", "cursor": {"batchSize": 512},
                       "maxTimeMS": 1500}:
            raise AssertionError("unexpected database command")
        self.entered.set()
        if self.block:
            await self.release.wait()
        if self.error:
            raise RuntimeError("PRIVATE-URI-OWNER-PHONE")
        if type(self.result) is not dict:
            return self.result
        batch = []
        for name, value in self.result.items():
            doc = copy.deepcopy(value)
            if isinstance(doc.get("key"), (list, tuple)):
                doc["key"] = dict(doc["key"])
            doc["name"] = name
            batch.append(doc)
        return {"ok": 1.0, "cursor": {"id": self.cursor_id,
                                         "firstBatch": batch}}


class SenderIndexAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_off_and_invalid_flags_never_access_database(self):
        class NoDatabase:
            def __getattr__(self, name):
                self.fail_if_accessed = name
                raise AssertionError("disabled audit accessed database")

        for env in ({}, {FLAG: "0"}, {FLAG: "true"}, {FLAG: "PRIVATE"}):
            with self.subTest(env=env):
                app = SimpleNamespace(state=SimpleNamespace())
                log = Log()
                self.assertIsNone(audit.start_sender_index_audit(
                    app, NoDatabase(), environment=env, log=log))
                self.assertFalse(log.lines)

    async def test_all_lookup_modes_must_be_off(self):
        for name in (
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED",
            "AMASI_WHATSAPP_SENDER_ORDERS_ENABLED",
        ):
            for value in ("1", "invalid"):
                db = Database()
                app = SimpleNamespace(state=SimpleNamespace())
                self.assertIsNone(audit.start_sender_index_audit(
                    app, db, environment={FLAG: "1", name: value}, log=Log()))
                self.assertFalse(db.calls)

    async def test_async_nonblocking_once_owned_and_bounded_metadata_read(self):
        app = SimpleNamespace(state=SimpleNamespace())
        db, log = Database(block=True), Log()
        task = audit.start_sender_index_audit(
            app, db, environment={FLAG: "1"}, log=log)
        self.assertIsInstance(task, asyncio.Task)
        self.assertFalse(task.done())
        await db.entered.wait()
        self.assertIs(audit.start_sender_index_audit(
            app, db, environment={FLAG: "1"}, log=log), task)
        db.release.set()
        report = await task
        self.assertEqual(db.calls, [{"listIndexes": "unified_orders",
                                    "cursor": {"batchSize": 512}, "maxTimeMS": 1500}])
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["matching_index_count"], 3)
        self.assertEqual({x["name"]: x["state"] for x in report["indexes"]},
                         {name: "matching" for name in INDEXES})
        self.assertEqual(len(log.lines), 1)
        self.assertEqual(json.loads(log.lines[0].split(" ", 1)[1]), report)
        await audit.stop_sender_index_audit(app)
        self.assertIs(audit.start_sender_index_audit(
            app, db, environment={FLAG: "1"}, log=log), task)
        self.assertEqual(len(db.calls), 1)

    async def test_missing_and_conflicting_definitions_are_not_ready(self):
        first = next(iter(INDEXES))
        cases = [
            ({}, "missing"),
            ({first: {"key": [("customer_mobile", 1)]}}, "conflicting"),
        ]
        mutations = (
            {"unique": True}, {"expireAfterSeconds": 0}, {"sparse": True},
            {"hidden": True}, {"collation": {"locale": "en"}},
            {"partialFilterExpression": {"PRIVATE-OWNER": "PRIVATE-PHONE"}},
        )
        for mutation in mutations:
            d = metadata()
            d[first].update(mutation)
            cases.append((d, "conflicting"))
        for data, expected in cases:
            app, db, log = (SimpleNamespace(state=SimpleNamespace()),
                            Database(result=data), Log())
            report = await audit.start_sender_index_audit(
                app, db, environment={FLAG: "1"}, log=log)
            self.assertEqual(report["indexes"][0]["state"], expected)
            self.assertLess(report["matching_index_count"], 3)
            self.assertNotIn("ready", report)
            self.assertNotIn("PRIVATE", "".join(log.lines))

    async def test_unrelated_metadata_and_options_cannot_enter_output(self):
        data = metadata()
        data["PRIVATE-INDEX-NAME"] = {"key": [("PRIVATE-PHONE", 1)],
                                      "partialFilterExpression": {"user_id": "PRIVATE"}}
        for value in data.values():
            value["ns"] = "PRIVATE-DATABASE"
            value["secret-option"] = "PRIVATE-URI"
        original = copy.deepcopy(data)
        app, log = SimpleNamespace(state=SimpleNamespace()), Log()
        report = await audit.start_sender_index_audit(
            app, Database(result=data), environment={FLAG: "1"}, log=log)
        self.assertEqual(report["matching_index_count"], 3)
        self.assertEqual(report["total_index_count"], 4)
        self.assertNotIn("PRIVATE", json.dumps(report) + "".join(log.lines))
        self.assertEqual(data, original)

    async def test_error_and_timeout_are_sanitized_and_do_not_retry(self):
        for db, status in ((Database(error=True), "unavailable"),
                           (Database(block=True), "timeout"),
                           (Database(result=[]), "invalid_metadata")):
            app, log = SimpleNamespace(state=SimpleNamespace()), Log()
            with patch.object(audit, "READ_TIMEOUT_SECONDS", 0.02):
                report = await audit.start_sender_index_audit(
                    app, db, environment={FLAG: "1"}, log=log)
            self.assertEqual(report["status"], status)
            self.assertEqual(len(db.calls), 1)
            self.assertEqual(len(log.lines), 1)
            self.assertNotIn("PRIVATE", "".join(log.lines))

    async def test_shutdown_cancels_inflight_read_without_logging_partial_report(self):
        app, db, log = (SimpleNamespace(state=SimpleNamespace()),
                        Database(block=True), Log())
        task = audit.start_sender_index_audit(
            app, db, environment={FLAG: "1"}, log=log)
        await db.entered.wait()
        await audit.stop_sender_index_audit(app)
        self.assertTrue(task.cancelled())
        self.assertFalse(log.lines)
        self.assertEqual(len(db.calls), 1)

    async def test_partial_cursor_is_closed_and_never_reported_as_complete(self):
        app, db, log = (SimpleNamespace(state=SimpleNamespace()),
                        Database(cursor_id=19), Log())
        report = await audit.start_sender_index_audit(
            app, db, environment={FLAG: "1"}, log=log)
        self.assertEqual(report["status"], "invalid_metadata")
        self.assertEqual(db.calls[-1], {"killCursors": "unified_orders",
                                        "cursors": [19], "maxTimeMS": 1500})
        self.assertEqual(len(db.calls), 2)
        self.assertNotIn("19", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
