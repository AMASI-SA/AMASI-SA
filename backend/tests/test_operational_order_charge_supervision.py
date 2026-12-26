"""Real post-ready child supervision, including the production parent-pipe exit."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

import pytest

import demand_read_jobs as jobs
import demand_read_store as store
from tests.demand_read_mongo_fixture import read_db, read_mongo_uri


@asynccontextmanager
async def supervised(db, uri, monkeypatch, tmp_path, *, mode="success", finance_delay=0,
                     charge_delay=0, builder_delay=0, post_seconds=8, hard_seconds=180):
    """Replace only the builder/export boundaries; run real claim/publication/EOF."""
    value = {"family": "operational_ledger", "owner_id": "owner", "actor_id": "actor",
             "client_kind": "web", "permission_fingerprint": "synthetic-owner-grants",
             "request": {"path": "/api/operational-balances/workspace/ledger/bank/a", "method": "GET", "query": {}},
             "source_revision": {"revision": 8}, "resource": ["bank", "a"],
             "currency": "SAR", "period": ["2026-11-01", "2026-11-22"],
             "filters": {"q": "synthetic"}, "projection_version": "ledger-v1"}
    await db.authoritative_sentinel.insert_one({"_id": "canonical", "amount": "143.21"})
    await store.demand(db, value, "post_ready_consumer")
    row = await jobs.claim_next(db)
    config = {"uri": uri, "database": db.name, "mode": mode, "finance_delay": finance_delay,
              "charge_delay": charge_delay, "builder_delay": builder_delay,
              "post_seconds": post_seconds, "hard_seconds": hard_seconds}
    script = tmp_path / "post_ready_child.py"
    script.write_text(
        "import asyncio, os, sys, time\n"
        "from types import SimpleNamespace\n"
        "from urllib.parse import urlsplit\n"
        f"sys.path.insert(0, {str(Path(jobs.__file__).resolve().parent)!r})\n"
        "from demand_read_runner import watch_parent_pipe\n"
        "watch_parent_pipe()\n"
        "from motor.motor_asyncio import AsyncIOMotorClient\n"
        "import demand_read_jobs as jobs\n"
        "import operational_finance_native_export as finance\n"
        "import operational_order_charge_export as charge\n"
        f"config = {config!r}\n"
        "assert urlsplit(config['uri']).hostname == '127.0.0.1'\n"
        "assert config['database'].startswith('demand_read_test_')\n"
        "jobs.MAX_JOB_SECONDS = config['hard_seconds']\n"
        "jobs.POST_READY_SECONDS = config['post_seconds']\n"
        "async def main(key, token, generation, launch):\n"
        "    client = AsyncIOMotorClient(config['uri'], tz_aware=True, serverSelectionTimeoutMS=1000)\n"
        "    db = client[config['database']]\n"
        "    async def begin(*args, **kwargs):\n"
        "        return SimpleNamespace(order_charges=object(), principal='synthetic-owner')\n"
        "    async def publish_finance(data, capture):\n"
        "        await data.supervision_markers.insert_one({'_id': 'finance_started'})\n"
        "        if config['mode'] == 'hang':\n"
        "            while True:\n"
        "                time.sleep(.05)\n"
        "        if config['mode'] == 'finance_error':\n"
        "            raise RuntimeError('synthetic optional failure')\n"
        "        await asyncio.sleep(config['finance_delay'])\n"
        "        await data.supervision_markers.insert_one({'_id': 'finance_completed'})\n"
        "        return 'updated'\n"
        "    async def publish_charge(data, capture, *, principal):\n"
        "        await data.supervision_markers.insert_one({'_id': 'charge_started'})\n"
        "        if config['mode'] == 'exit':\n"
        "            os._exit(7)\n"
        "        if config['mode'] == 'charge_error':\n"
        "            raise RuntimeError('synthetic optional failure')\n"
        "        await asyncio.sleep(config['charge_delay'])\n"
        "        await data.supervision_markers.insert_one({'_id': 'charge_completed'})\n"
        "        return 'updated'\n"
        "    async def build(data, value, checkpoint):\n"
        "        await checkpoint()\n"
        "        await asyncio.sleep(config['builder_delay'])\n"
        "        await checkpoint()\n"
        "        return {'header': {'opening_balance': '19.00'}, 'rows': [{'id': 'one'}]}\n"
        "    async def authorize(data, value):\n"
        "        return True\n"
        "    finance.begin_capture, finance.publish_capture = begin, publish_finance\n"
        "    charge.publish_capture = publish_charge\n"
        "    try:\n"
        "        return await jobs.execute_claim(db, key, token, generation, builder=build,\n"
        "            authorize=authorize, startup_started=float(launch))\n"
        "    finally:\n"
        "        client.close()\n"
        "raise SystemExit(0 if asyncio.run(main(*sys.argv[1:])) else 1)\n",
        encoding="utf-8")
    processes, metrics = [], []

    async def launcher(*args, **kwargs):
        process = await asyncio.create_subprocess_exec(args[0], args[1], str(script), *args[3:], **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(jobs, "MONITOR_SECONDS", .02)
    monkeypatch.setattr(jobs, "MAX_JOB_SECONDS", hard_seconds)
    monkeypatch.setattr(jobs, "POST_READY_SECONDS", post_seconds, raising=False)
    monkeypatch.setattr(jobs, "_emit_metrics", metrics.append)
    started = time.monotonic()
    task = asyncio.create_task(jobs.run_claim(db, row, launcher=launcher))
    case = {"task": task, "processes": processes, "metrics": metrics, "spec": value,
            "row": row, "started": started}
    try:
        yield case
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for process in processes:
            if process.returncode is None:
                process.kill()
            await process.wait()
        assert await db.authoritative_sentinel.find_one({"_id": "canonical"}) == {
            "_id": "canonical", "amount": "143.21"}


async def reached(db, marker):
    async with asyncio.timeout(6):
        while await db.supervision_markers.find_one({"_id": marker}) is None:
            await asyncio.sleep(.01)


async def assert_ready_unchanged(db, case, before):
    saved = await db[store.JOBS].find_one({"_id": case["row"]["_id"]})
    assert saved == before
    ready = await store.read_ready(db, case["spec"])
    assert ready["header"]["opening_balance"] == "19.00" and ready["items"] == [{"id": "one"}]
    assert case["metrics"][-1]["outcome"] == "ready"


@pytest.mark.asyncio
async def test_real_supervisor_allows_healthy_four_second_postlude_and_report_is_immediately_usable(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path,
                          finance_delay=2.1, charge_delay=2.1) as case:
        await reached(read_db, "finance_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        assert before["status"] == "ready" and not case["task"].done()
        assert (await store.read_ready(read_db, case["spec"]))["header"]["opening_balance"] == "19.00"
        await asyncio.wait_for(asyncio.shield(case["task"]), 10)
        assert await read_db.supervision_markers.find_one({"_id": "charge_completed"}) is not None
        assert case["processes"][0].returncode == 0
        await assert_ready_unchanged(read_db, case, before)


@pytest.mark.asyncio
async def test_two_optional_publishers_share_one_eight_second_total_budget(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path,
                          finance_delay=4.2, charge_delay=4.2) as case:
        await reached(read_db, "finance_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        await asyncio.wait_for(asyncio.shield(case["task"]), 10)
        assert await read_db.supervision_markers.find_one({"_id": "finance_completed"}) is not None
        assert await read_db.supervision_markers.find_one({"_id": "charge_started"}) is not None
        assert await read_db.supervision_markers.find_one({"_id": "charge_completed"}) is None
        assert time.monotonic() - case["started"] < 10
        await assert_ready_unchanged(read_db, case, before)


@pytest.mark.asyncio
async def test_hung_postlude_is_stopped_by_real_parent_pipe_eof_and_runner_is_released(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path,
                          mode="hang", post_seconds=.35) as case:
        await reached(read_db, "finance_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        await asyncio.wait_for(asyncio.shield(case["task"]), 3)
        assert case["processes"][0].returncode == 2
        assert time.monotonic() - case["started"] < 3
        runner = await read_db[store.JOBS].find_one({"_id": jobs.RUNNER_ID})
        assert runner["lease_until"] <= datetime.now(timezone.utc)
        await assert_ready_unchanged(read_db, case, before)


@pytest.mark.asyncio
async def test_postlude_uses_remaining_absolute_job_budget_without_extending_it(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path,
                          builder_delay=2, charge_delay=4.2, hard_seconds=4) as case:
        await reached(read_db, "charge_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        await asyncio.wait_for(asyncio.shield(case["task"]), 3)
        assert time.monotonic() - case["started"] < 5
        assert await read_db.supervision_markers.find_one({"_id": "charge_completed"}) is None
        await assert_ready_unchanged(read_db, case, before)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["finance_error", "charge_error"])
async def test_optional_publisher_failure_keeps_real_native_report_ready(
        read_db, read_mongo_uri, monkeypatch, tmp_path, mode):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path, mode=mode) as case:
        await reached(read_db, "finance_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        await asyncio.wait_for(asyncio.shield(case["task"]), 5)
        assert case["processes"][0].returncode == 0
        assert await read_db.supervision_markers.find_one({"_id": "charge_completed"}) is None
        await assert_ready_unchanged(read_db, case, before)


@pytest.mark.asyncio
async def test_hard_deadline_before_ready_terminates_child_without_publishing(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path,
                          builder_delay=10, hard_seconds=.75) as case:
        await asyncio.wait_for(asyncio.shield(case["task"]), 3)
        row = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        assert row["status"] == "queued" and row["error_code"] == "read_preparation_timeout"
        assert not row.get("header")
        assert await store.read_ready(read_db, case["spec"]) is None
        assert case["processes"][0].returncode == 2
        assert case["metrics"][-1]["outcome"] == "failed"


@pytest.mark.asyncio
async def test_nonzero_child_exit_after_ready_preserves_saved_report_and_success_outcome(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path, mode="exit") as case:
        # Make the real process waiter win, rather than the readiness monitor.
        monkeypatch.setattr(jobs, "MONITOR_SECONDS", 2)
        await reached(read_db, "finance_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        await asyncio.wait_for(asyncio.shield(case["task"]), 5)
        assert case["processes"][0].returncode == 7
        await assert_ready_unchanged(read_db, case, before)


@pytest.mark.asyncio
async def test_cancelling_supervisor_after_ready_drains_real_child_and_preserves_report(
        read_db, read_mongo_uri, monkeypatch, tmp_path):
    async with supervised(read_db, read_mongo_uri, monkeypatch, tmp_path, mode="hang") as case:
        await reached(read_db, "finance_started")
        before = await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]})
        case["task"].cancel()
        with pytest.raises(asyncio.CancelledError):
            await case["task"]
        assert case["processes"][0].returncode == 2
        assert await read_db[store.JOBS].find_one({"_id": case["row"]["_id"]}) == before
        assert (await store.read_ready(read_db, case["spec"]))["header"]["opening_balance"] == "19.00"
