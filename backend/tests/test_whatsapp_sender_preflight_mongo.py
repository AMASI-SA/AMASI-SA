"""Isolated real MongoDB: approved index DDL, command options and query plans.

Only a credential-free loopback MongoDB is accepted. The random test database
is created and removed by this suite; no production connection is imported.
"""
import asyncio
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

from backend import whatsapp_sender_index_audit as audit
from backend.tests.test_whatsapp_sender_index_audit import Log


URI = os.environ.get("WA_PREFLIGHT_TEST_MONGO_URI", "")
OWNER = "synthetic-wa-preflight-owner"


@unittest.skipUnless(URI, "isolated loopback MongoDB was not configured")
class SenderPreflightMongoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from motor.motor_asyncio import AsyncIOMotorClient
        parsed = urlsplit(URI)
        self.assertEqual(parsed.scheme, "mongodb")
        self.assertIn(parsed.hostname, ("127.0.0.1", "localhost", "::1"))
        self.assertIsNone(parsed.username)
        self.assertIsNone(parsed.password)
        self.assertIn(parsed.path, ("", "/"))
        self.client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=3000)
        await self.client.admin.command("ping")
        self.db_name = "wa_preflight_test_" + uuid.uuid4().hex
        self.db = self.client[self.db_name]
        today = datetime.now(timezone(timedelta(hours=3))).date()
        documents = []
        for i in range(1024):
            documents.append({
                "user_id": OWNER if i < 128 else "synthetic-other-tenant",
                "customer_mobile": "__SYNTHETIC_OTHER_" + str(i),
                "order_date": (today - timedelta(days=i % 14)).isoformat(),
                "order_number": "__SYNTHETIC_ORDER_" + str(i),
                "raw_by_source": {"salla_direct": {"customer": {
                    "mobile": "__SYNTHETIC_MOBILE_" + str(i),
                    "phone": "__SYNTHETIC_PHONE_" + str(i),
                }}},
            })
        await self.db.unified_orders.insert_many(documents)
        await self.db.salla_integrations.insert_one({
            "user_id": OWNER, "status": "connected", "store_id": 1673234356,
            "store_domain": "https://amasi-sa.com/ar",
            "access_token": "SYNTHETIC-TOKEN-NOT-SELECTED",
        })
        self.env = {
            audit.AUDIT_FLAG: "1", audit.PREFLIGHT_FLAG: "1", audit.SETUP_FLAG: "1",
            "AMASI_WHATSAPP_STAGE_OWNER_ID": OWNER,
            "MEZAN_AMASI_BROWSER_OWNER_ID": OWNER,
        }

    async def asyncTearDown(self):
        if hasattr(self, "db_name"):
            self.assertTrue(self.db_name.startswith("wa_preflight_test_"))
            await self.client.drop_database(self.db_name)
        if hasattr(self, "client"):
            self.client.close()

    async def check(self):
        app = SimpleNamespace(state=SimpleNamespace())
        task = audit.start_sender_index_audit(app, self.db, environment=self.env, log=Log())
        self.assertIsNotNone(task)
        report = await asyncio.wait_for(task, timeout=45)
        return report, audit.sender_readiness_snapshot(app, environment=self.env)

    async def test_approved_indexes_and_explain_commands_work_and_repeat_without_mutation(self):
        report, snapshot = await self.check()
        self.assertEqual(report["status"], "complete", report)
        self.assertEqual(report["preflight"]["status"], "passed", report)
        self.assertEqual(report["preflight"]["tenant"], "matching")
        self.assertEqual(report["preflight"]["setup"], "created")
        self.assertEqual(snapshot["preflight"]["definition_matches"], 3)
        self.assertEqual(snapshot["preflight"]["probe_cost"]["nReturned"], 0)
        before = await self.db.unified_orders.index_information()
        self.assertEqual(set(before), {"_id_", "wa_sender_mobile_recent_v1",
                                      "wa_sender_salla_mobile_recent_v1", "wa_sender_salla_phone_recent_v1"})
        report, _ = await self.check()
        self.assertEqual(report["preflight"]["status"], "passed", report)
        self.assertEqual(report["preflight"]["setup"], "not_needed")
        self.assertEqual(await self.db.unified_orders.index_information(), before)
        self.assertEqual(await self.db.unified_orders.count_documents({}), 1024)

    async def test_existing_conflicting_index_is_preserved_and_never_used_for_statistics(self):
        await self.db.unified_orders.create_index(
            [("customer_mobile", 1)], name="wa_sender_mobile_recent_v1")
        before = await self.db.unified_orders.index_information()
        report, _ = await self.check()
        self.assertEqual(report["preflight"]["setup"], "conflicting", report)
        self.assertEqual(report["preflight"]["plan"], "not_checked")
        self.assertEqual(await self.db.unified_orders.index_information(), before)


if __name__ == "__main__":
    unittest.main()
