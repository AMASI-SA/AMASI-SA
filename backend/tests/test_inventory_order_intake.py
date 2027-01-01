"""Real Mongo outbox claims/restarts/version fencing; no production fallback."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient

import inventory_order_intake as intake


AT = datetime(2027, 1, 1, 10, tzinfo=timezone.utc)


class InventoryIntakeDisabledTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_never_reads_indexes_enqueues_or_starts_worker(self):
        with patch.dict(os.environ, {intake.FLAG: "false"}):
            self.assertFalse((await intake.enqueue_snapshot(object(), user_id="owner", order_number="n", source_revision=1))["queued"])
            self.assertTrue((await intake.run_once(object()))["disabled"])
            await intake.ensure_indexes(object())
            self.assertIsNone(await intake.start_worker(object()))

    async def test_trusted_webhook_timestamp_scope_is_reset(self):
        self.assertIsNone(intake.current_webhook_receipt())
        with intake.verified_webhook_receipt(AT.replace(tzinfo=None)):
            self.assertEqual(intake.current_webhook_receipt(), AT)
        self.assertIsNone(intake.current_webhook_receipt())


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires isolated loopback replica set")
class InventoryIntakeMongoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = os.environ["MZ2_TEST_MONGO_URI"]
        self.assertIn(urlsplit(uri).hostname, {"127.0.0.1", "localhost", "::1"})
        self.client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000, tz_aware=True)
        self.db = self.client["inventory_intake_2703_test_" + uuid4().hex]
        self.addCleanup(self.client.close)
        async def drop():
            self.assertTrue(self.db.name.startswith("inventory_intake_2703_test_"))
            await self.client.drop_database(self.db.name)
        self.addAsyncCleanup(drop)
        self.assertTrue((await self.db.command("hello")).get("setName"))
        self.flag = patch.dict(os.environ, {intake.FLAG: "true"})
        self.flag.start()
        self.addCleanup(self.flag.stop)
        await intake.ensure_indexes(self.db)

    async def seed(self, number="n", revision=1):
        await self.db.unified_orders.insert_one({"user_id": "owner", "order_number": number,
            "g47_salla_snapshot": {"revision": revision}, "financial_marker": "unchanged"})

    async def enqueue(self, number="n", revision=1, **kwargs):
        return await intake.enqueue_snapshot(self.db, user_id="owner", order_number=number,
            source_revision=revision, source_updated_at=AT.isoformat(), allow_new=True,
            received_at=kwargs.pop("received_at", AT), now=kwargs.pop("now", AT), **kwargs)

    async def job(self, number="n"):
        return (await self.db.unified_orders.find_one({"order_number": number}))[intake.FIELD]

    async def accepted(self, *args, **kwargs):
        return {"state": "reserved", "reservation_completed": True, "reservation_count": 2, "retry_required": False}

    async def test_source_only_refresh_cannot_enroll_historical_order(self):
        await self.seed()
        result = await intake.enqueue_snapshot(self.db, user_id="owner", order_number="n", source_revision=1, now=AT)
        self.assertEqual(result["reason"], "inventory_intake_not_opted_in")
        self.assertNotIn(intake.FIELD, await self.db.unified_orders.find_one({"order_number": "n"}))
        await self.enqueue()
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        result = await intake.enqueue_snapshot(self.db, user_id="owner", order_number="n", source_revision=2,
            allow_new=False, now=AT + timedelta(seconds=2))
        self.assertTrue(result["queued"])
        self.assertEqual((await self.job())["first_received_at"], AT)

    async def test_first_reservation_proof_survives_fully_issued_source_revision(self):
        await self.seed()
        await self.enqueue()
        await intake.run_once(self.db, now=AT + timedelta(seconds=3), processor=self.accepted)
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        await self.enqueue(revision=2, now=AT + timedelta(seconds=20), received_at=AT + timedelta(seconds=20))
        async def issued(*args, **kwargs):
            return {"state": "consumed", "reservation_completed": False}
        await intake.run_once(self.db, now=AT + timedelta(seconds=21), processor=issued)
        job = await self.job()
        self.assertNotIn("reservation_latency_ms", job)
        self.assertEqual(job["first_reservation_latency_ms"], 3000)
        self.assertTrue(job["first_reservation_target_met"])
        self.assertEqual(job["first_reservation_receipt_basis"], "webhook_ingress")

    async def test_duplicate_keeps_claim_attempts_and_receipt_time(self):
        await self.seed()
        await self.enqueue()
        claim = await intake._claim(self.db, AT)
        before = await self.job()
        result = await self.enqueue(now=AT + timedelta(seconds=2), received_at=AT + timedelta(seconds=2))
        self.assertTrue(result["duplicate"])
        self.assertEqual(before, await self.job())
        self.assertEqual(claim[intake.FIELD]["attempts"], 1)

    async def test_concurrent_workers_process_last_due_job_once(self):
        await self.seed()
        await self.enqueue()
        calls = []
        async def processor(db, **values):
            calls.append(values)
            await asyncio.sleep(.03)
            return await self.accepted()
        results = await asyncio.gather(*(intake.run_once(self.db, now=AT, processor=processor) for _ in range(8)))
        self.assertEqual(sum(result["claimed"] for result in results), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["source_revision"], 1)
        self.assertEqual((await self.job())["state"], "done")

    async def test_source_revision_change_invalidates_worker_completion(self):
        await self.seed()
        await self.enqueue()
        old = await intake._claim(self.db, AT)
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        await self.enqueue(revision=2, now=AT + timedelta(seconds=1))
        self.assertFalse(await intake._settle(self.db, old, await self.accepted(), AT + timedelta(seconds=2)))
        self.assertEqual((await self.job())["state"], "pending")
        result = await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=self.accepted)
        self.assertEqual(result["done"], 1)
        self.assertEqual((await self.job())["source_revision"], 2)

    async def test_restart_recovers_expired_claim_with_same_receipt(self):
        await self.seed()
        await self.enqueue()
        await intake._claim(self.db, AT)
        early = await intake.run_once(self.db, now=AT + timedelta(seconds=89), processor=self.accepted)
        self.assertEqual(early["claimed"], 0)
        late = await intake.run_once(self.db, now=AT + timedelta(seconds=91), processor=self.accepted)
        self.assertEqual(late["done"], 1)
        job = await self.job()
        self.assertEqual(job["attempts"], 2)
        self.assertEqual(job["received_at"], AT)
        self.assertFalse(job["reservation_target_met"])

    async def test_retry_keeps_sanitized_error_and_event_time(self):
        await self.seed()
        await self.enqueue()
        async def fails(*args, **kwargs):
            raise ValueError("customer-secret https://private.example.test")
        first = await intake.run_once(self.db, now=AT, processor=fails)
        self.assertEqual(first["retry"], 1)
        job = await self.job()
        self.assertEqual(job["last_error_code"], "inventory_intake_retry_required")
        self.assertNotIn("customer-secret", str(job))
        self.assertEqual(job["next_attempt_at"], AT + timedelta(seconds=2))
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=1), processor=self.accepted))["claimed"], 0)
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=self.accepted))["done"], 1)
        self.assertNotIn("last_error_code", await self.job())
        self.assertEqual((await self.job())["reservation_latency_ms"], 2000)

    async def test_five_minute_review_preserves_original_latency(self):
        await self.seed()
        await self.enqueue()
        first = await intake.run_once(self.db, now=AT + timedelta(seconds=3), processor=self.accepted)
        self.assertEqual(first["done"], 1)
        self.assertEqual((await self.job())["reservation_latency_ms"], 3000)
        before = await intake.run_once(self.db, now=AT + timedelta(seconds=302), processor=self.accepted)
        self.assertEqual(before["claimed"], 0)
        due = await intake.run_once(self.db, now=AT + timedelta(seconds=303), processor=self.accepted)
        self.assertEqual(due["done"], 1)
        job = await self.job()
        self.assertEqual(job["reservation_latency_ms"], 3000)
        self.assertTrue(job["reservation_target_met"])
        self.assertEqual(job["total_attempts"], 2)

    async def test_bounded_batch_does_not_process_unopted_or_future_rows(self):
        for number in ("a", "b", "c", "historical"):
            await self.seed(number)
        for number in ("a", "b", "c"):
            await self.enqueue(number)
        result = await intake.run_once(self.db, now=AT, limit=2, processor=self.accepted)
        self.assertEqual(result["done"], 2)
        self.assertEqual(await self.db.unified_orders.count_documents({f"{intake.FIELD}.state": "pending"}), 1)
        self.assertNotIn(intake.FIELD, await self.db.unified_orders.find_one({"order_number": "historical"}))
        self.assertEqual(await self.db.financial_movements.count_documents({}), 0)
        for doc in await self.db.unified_orders.find({}).to_list(10):
            self.assertEqual(doc["financial_marker"], "unchanged")

    async def test_cancellation_acknowledgement_leaves_retryable_job(self):
        await self.seed()
        await self.enqueue()
        started = asyncio.Event()
        finished = asyncio.Event()
        async def processor(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()
        work = asyncio.create_task(intake.run_once(self.db, now=AT, processor=processor))
        await started.wait()
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertTrue(finished.is_set())
        self.assertEqual((await self.job())["state"], "retry")
        self.assertEqual((await self.job())["last_error_code"], "inventory_intake_worker_interrupted")

    async def test_source_revision_and_timestamp_validation_do_not_mutate(self):
        await self.seed()
        result = await self.enqueue(revision=2)
        self.assertFalse(result["queued"])
        self.assertNotIn(intake.FIELD, await self.db.unified_orders.find_one({"order_number": "n"}))
        with self.assertRaises(ValueError):
            await self.enqueue(received_at=datetime(2027, 1, 1))
        with self.assertRaises(ValueError):
            await intake.enqueue_snapshot(self.db, user_id="owner", order_number="n", source_revision=True)

    async def test_default_motor_naive_bson_reads_preserve_latency(self):
        await self.seed()
        await self.enqueue()
        client = AsyncIOMotorClient(os.environ["MZ2_TEST_MONGO_URI"], serverSelectionTimeoutMS=3000)
        try:
            result = await intake.run_once(client[self.db.name], now=AT + timedelta(seconds=4), processor=self.accepted)
            self.assertEqual(result["done"], 1)
            self.assertEqual((await self.job())["reservation_latency_ms"], 4000)
        finally:
            client.close()

    async def test_no_hold_result_does_not_claim_reservation_latency(self):
        await self.seed()
        await self.enqueue()
        async def ignored(*args, **kwargs):
            return {"state": "outside_intake", "reservation_completed": False}
        await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=ignored)
        self.assertNotIn("reservation_latency_ms", await self.job())

    async def test_new_intake_precedes_older_due_periodic_review(self):
        await self.seed("old")
        await self.enqueue("old")
        await intake.run_once(self.db, now=AT, processor=self.accepted)
        await self.seed("new")
        await self.enqueue("new", now=AT + timedelta(seconds=400), received_at=AT + timedelta(seconds=400))
        seen = []
        async def processor(db, **values):
            seen.append(values["order_number"])
            return await self.accepted()
        result = await intake.run_once(self.db, now=AT + timedelta(seconds=400), limit=1, processor=processor)
        self.assertEqual(result["done"], 1)
        self.assertEqual(seen, ["new"])
        self.assertEqual((await self.job("old"))["attempts"], 1)

    async def test_terminal_job_retires_and_new_source_can_wake_it(self):
        await self.seed()
        await self.enqueue()
        async def cancelled(*args, **kwargs):
            return {"status": "cancelled", "state": "cancelled", "reservation_completed": False}
        await intake.run_once(self.db, now=AT, processor=cancelled)
        self.assertEqual((await self.job())["state"], "retired")
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=400), processor=self.accepted))["claimed"], 0)
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        await self.enqueue(revision=2, now=AT + timedelta(seconds=401))
        self.assertEqual((await self.job())["state"], "pending")
        self.assertEqual((await self.job())["priority"], 0)
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=401), processor=self.accepted))["done"], 1)

    async def test_issued_cancellation_keeps_reconciliation_checks_active(self):
        await self.seed()
        await self.enqueue()
        async def cancelled(*args, **kwargs):
            return {"status": "cancelled", "state": "cancelled", "component_intake": {"reconciliation_required": True}}
        await intake.run_once(self.db, now=AT, processor=cancelled)
        self.assertEqual((await self.job())["state"], "done")

    async def test_reenabled_worker_catches_up_existing_jobs_to_current_update_and_cancellation(self):
        from operational_atomic import operational_owner
        for number in ("updated", "cancelled", "historical"):
            await self.seed(number)
        for number in ("updated", "cancelled"):
            await self.enqueue(number)
        with patch.dict(os.environ, {intake.FLAG: "false"}):
            for number in ("updated", "cancelled"):
                async def source_commit(scoped):
                    await scoped.unified_orders.update_one({"user_id": "owner", "order_number": number}, {"$set": {
                        "g47_salla_snapshot.revision": 2,
                        "g47_salla_snapshot.cancelled": number == "cancelled",
                        "g47_salla_snapshot.source_updated_at": (AT + timedelta(seconds=1)).isoformat(),
                    }})
                    return await intake.enqueue_snapshot(scoped, user_id="owner", order_number=number,
                        source_revision=2, now=AT + timedelta(seconds=1))
                self.assertFalse((await operational_owner(self.db, "owner", source_commit))["queued"])
                self.assertEqual((await self.job(number))["source_revision"], 1)
        seen = []
        async def processor(db, **values):
            seen.append((values["order_number"], values["source_revision"]))
            self.assertEqual(values["source_revision"], 2)
            source = await db.unified_orders.find_one({"order_number": values["order_number"]})
            if source["g47_salla_snapshot"].get("cancelled"):
                return {"status": "cancelled", "state": "cancelled"}
            return await self.accepted()
        result = await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=processor)
        self.assertEqual(result["done"], 2)
        self.assertEqual(set(seen), {("updated", 2), ("cancelled", 2)})
        self.assertEqual((await self.job("cancelled"))["state"], "retired")
        self.assertEqual((await self.job("updated"))["receipt_basis"], "resume_catchup")
        self.assertEqual((await self.job("updated"))["first_received_at"], AT)
        self.assertNotIn(intake.FIELD, await self.db.unified_orders.find_one({"order_number": "historical"}))

    async def test_paused_source_can_wake_only_existing_retired_jobs_without_running_them(self):
        from operational_atomic import operational_owner
        await self.seed()
        await self.seed("historical")
        await self.enqueue()
        async def terminal(*args, **kwargs):
            return {"state": "cancelled"}
        await intake.run_once(self.db, now=AT, processor=terminal)
        self.assertEqual((await self.job())["state"], "retired")
        with patch.dict(os.environ, {intake.FLAG: "false"}):
            async def source_commit(scoped):
                await scoped.unified_orders.update_one({"user_id": "owner", "order_number": "n"},
                    {"$set": {"g47_salla_snapshot.revision": 2}})
                return await intake.enqueue_snapshot(scoped, user_id="owner", order_number="n", source_revision=2,
                    force_existing=True, now=AT + timedelta(seconds=1))
            self.assertTrue((await operational_owner(self.db, "owner", source_commit))["queued"])
            rejected = await intake.enqueue_snapshot(self.db, user_id="owner", order_number="historical", source_revision=1,
                force_existing=True, allow_new=True, now=AT + timedelta(seconds=1))
            self.assertFalse(rejected["queued"])
            self.assertTrue((await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=self.accepted))["disabled"])
        self.assertEqual((await self.job())["state"], "pending")
        self.assertEqual((await self.job())["source_revision"], 2)
        self.assertNotIn(intake.FIELD, await self.db.unified_orders.find_one({"order_number": "historical"}))
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=self.accepted))["done"], 1)

    async def test_stale_claim_cannot_replace_successor_when_catching_up(self):
        await self.seed()
        await self.enqueue()
        stale = await intake._claim(self.db, AT)
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        successor = await intake._claim(self.db, AT + timedelta(seconds=91))
        self.assertFalse(await intake._catch_up_claim(self.db, stale, AT + timedelta(seconds=91)))
        self.assertEqual((await self.job())["claim_token"], successor[intake.FIELD]["claim_token"])
        self.assertTrue(await intake._catch_up_claim(self.db, successor, AT + timedelta(seconds=91)))
        self.assertEqual((await self.job())["source_revision"], 2)
        self.assertEqual((await self.job())["state"], "pending")

    async def test_expired_claim_cannot_catch_up_until_reclaimed(self):
        await self.seed()
        await self.enqueue()
        expired = await intake._claim(self.db, AT)
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        self.assertFalse(await intake._catch_up_claim(self.db, expired, AT + timedelta(seconds=91)))
        self.assertEqual((await self.job())["source_revision"], 1)
        seen = []
        async def processor(db, **values):
            seen.append(values["source_revision"])
            return await self.accepted()
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=91), processor=processor))["done"], 1)
        self.assertEqual(seen, [2])

    async def test_concurrent_new_source_and_catchup_never_process_an_old_revision(self):
        from operational_atomic import operational_owner
        await self.seed()
        await self.enqueue()
        item = await intake._claim(self.db, AT)
        await self.db.unified_orders.update_one({"order_number": "n"}, {"$set": {"g47_salla_snapshot.revision": 2}})
        async def source_commit(scoped):
            await scoped.unified_orders.update_one({"user_id": "owner", "order_number": "n"},
                {"$set": {"g47_salla_snapshot.revision": 3}})
        await asyncio.gather(intake._catch_up_claim(self.db, item, AT + timedelta(seconds=1)),
                             operational_owner(self.db, "owner", source_commit))
        seen = []
        async def processor(db, **values):
            seen.append(values["source_revision"])
            return await self.accepted()
        self.assertEqual((await intake.run_once(self.db, now=AT + timedelta(seconds=2), processor=processor))["done"], 1)
        self.assertEqual(seen, [3])
