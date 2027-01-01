"""Managed child inventory extension without changing canonical legacy jobs."""
import asyncio
import ast
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from inventory_worker_runtime import start_tasks


class InventoryWorkerComposition(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_composition_has_no_database_work(self):
        with patch.dict(os.environ, {"MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "false",
                "MEZAN_INVENTORY_SALLA_OBSERVATION_ENABLED": "false"}):
            self.assertEqual(await start_tasks(object()), [])

    async def test_enabled_jobs_cannot_start_in_web_process(self):
        with patch.dict(os.environ, {"MEZAN_BACKGROUND_WORKER_PROCESS": "0",
                "MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "true"}):
            with self.assertRaisesRegex(RuntimeError, "inventory_jobs_require_background_process"):
                await start_tasks(object())

    async def test_failed_extension_start_cleans_up_only_its_own_tasks(self):
        inventory_task = asyncio.create_task(asyncio.Event().wait(), name="inventory-order-intake")
        legacy_task = asyncio.create_task(asyncio.Event().wait(), name="existing-shipping-task")
        try:
            with patch.dict(os.environ, {"MEZAN_BACKGROUND_WORKER_PROCESS": "1"}), \
                    patch("inventory_order_intake.start_worker", AsyncMock(return_value=inventory_task)), \
                    patch("inventory_salla_observer.start_worker", AsyncMock(side_effect=RuntimeError("synthetic startup failure"))):
                with self.assertRaisesRegex(RuntimeError, "synthetic startup failure"):
                    await start_tasks(object())
            self.assertTrue(inventory_task.cancelled())
            self.assertFalse(legacy_task.done())
        finally:
            legacy_task.cancel()
            await asyncio.gather(legacy_task, return_exceptions=True)

    def test_runner_extension_is_inside_existing_parent_death_supervision(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "background_worker_runner.py").read_text(encoding="utf-8"))
        run = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run")
        block = next(n for n in run.body if isinstance(n, ast.Try))
        body = ast.unparse(block)
        self.assertIn("tasks.extend(await start_inventory_tasks(server.db))", body)
        self.assertIn("await stop_tasks(tasks)", ast.unparse(ast.Module(body=block.finalbody, type_ignores=[])))
        self.assertLess(body.index("tasks = await start_tasks"), body.index("tasks.extend(await start_inventory_tasks"))
        self.assertLess(body.index("tasks.extend(await start_inventory_tasks"), body.index("monitors ="))


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires isolated replica set")
class InventoryWorkerMongo(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        await InventoryIntakePipeline.asyncSetUp(self)

    async def asyncTearDown(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        await InventoryIntakePipeline.asyncTearDown(self)

    async def test_real_extension_reserves_without_starting_legacy_jobs(self):
        from tests.test_inventory_intake_pipeline import InventoryIntakePipeline
        raw = InventoryIntakePipeline.payload(self)
        await InventoryIntakePipeline.source(self, raw)
        with patch.dict(os.environ, {"MEZAN_BACKGROUND_WORKER_PROCESS": "1",
                "MEZAN_INVENTORY_SALLA_OBSERVATION_ENABLED": "false"}):
            tasks = await start_tasks(self.db)
        try:
            self.assertEqual([task.get_name() for task in tasks], ["inventory-order-intake"])
            async def reserved():
                while True:
                    balance = await InventoryIntakePipeline.balance(self)
                    if balance == (100, 2, 98):
                        return
                    await asyncio.sleep(.02)
            await asyncio.wait_for(reserved(), 10)
            self.assertEqual(await self.db.order_review_workflows.count_documents({}), 0)
            self.assertEqual(await self.db.accounting_general_ledger_v2.count_documents({}), 0)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
