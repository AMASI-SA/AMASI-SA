"""The saved-review opt-in shares the native process supervision and shutdown."""
import asyncio
import sys
from types import SimpleNamespace

import pytest

import background_worker_runner as runner
import background_worker_runtime as native
import mezan_ai_team_runtime as team


@pytest.mark.asyncio
async def test_disabled_worker_hook_does_not_access_database_or_change_native_task_list(monkeypatch):
    monkeypatch.delenv("MEZAN_AI_TEAM_WORKER_ENABLED", raising=False)
    class Forbidden:
        def __getattr__(self, name):
            pytest.fail("Disabled saved-review hook accessed the database")
    existing = [object()]
    await runner.add_team_review_task(Forbidden(), existing)
    assert len(existing) == 1


@pytest.mark.asyncio
async def test_failed_opt_in_initialization_preserves_native_tasks(monkeypatch):
    async def failed(db):
        raise RuntimeError("synthetic initialization failure")
    monkeypatch.setattr(team, "start_worker", failed)
    marker = object()
    existing = [marker]
    with pytest.raises(RuntimeError, match="synthetic initialization"):
        await runner.add_team_review_task(object(), existing)
    assert existing == [marker]


@pytest.mark.asyncio
async def test_real_runner_supervises_review_failure_and_drains_all_tasks(monkeypatch):
    import boot_runtime
    monkeypatch.setenv("MEZAN_BACKGROUND_WORKER_PROCESS", "1")
    jobs, drains, closed = [], [], []
    async def idle(*args, **kwargs):
        await asyncio.Event().wait()
    async def start(db, **kwargs):
        task = asyncio.create_task(idle(), name="existing-native-job")
        jobs.append(task)
        return [task]
    async def stop(tasks):
        drains.extend(tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    async def failed_review():
        raise RuntimeError("synthetic saved review failure")
    async def start_review(db):
        task = asyncio.create_task(failed_review(), name="amasi-saved-reviews")
        jobs.append(task)
        return task
    async def noop(*args, **kwargs):
        pass
    server = SimpleNamespace(
        db=SimpleNamespace(background_worker_status=SimpleNamespace(create_index=noop)),
        install_process_local_auth_security=noop, client=SimpleNamespace(close=lambda: closed.append(True)),
    )
    monkeypatch.setitem(sys.modules, "server", server)
    monkeypatch.setattr(native, "start_tasks", start)
    monkeypatch.setattr(native, "stop_tasks", stop)
    monkeypatch.setattr(team, "start_worker", start_review)
    monkeypatch.setattr(runner, "parent_closed", idle)
    monkeypatch.setattr(runner, "heartbeat", idle)
    monkeypatch.setattr(runner, "record_worker_exit", noop)
    with pytest.raises(RuntimeError, match="background_job_failed"):
        await asyncio.wait_for(runner.run(), timeout=2)
    assert {task.get_name() for task in drains} == {"existing-native-job", "amasi-saved-reviews"}
    assert all(task.done() for task in jobs)
    assert jobs[0].cancelled() and closed == [True]
    assert not boot_runtime.process_local_readiness_event.is_set()


# These controls run one heartbeat and hold the actual native saved-review
# coroutine before any queue/handler work; no dedicated worker process starts.
from contextlib import asynccontextmanager
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h


@asynccontextmanager
async def _r4_actual_review_task(monkeypatch, db):
    entered, hold = asyncio.Event(), asyncio.Event()
    original = team.owner_available

    async def checked_owner(data, owner, **kwargs):
        assert await original(data, owner, **kwargs)
        entered.set()
        await hold.wait()
        return True

    monkeypatch.setenv("MEZAN_AI_TEAM_WORKER_ENABLED", "true")
    monkeypatch.setattr(team, "owner_available", checked_owner)
    task = asyncio.create_task(team.run(db), name="mezan-ai-team-saved-evidence")
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert not task.done()
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _r4_pulse(monkeypatch, db, tasks, parent="r4-private-parent"):
    from integrations.qoyod import worker as qoyod

    class PulseFinished(Exception):
        pass

    original_sleep = asyncio.sleep

    async def one_sleep(delay):
        if delay == 10:
            raise PulseFinished
        await original_sleep(delay)

    monkeypatch.setenv("MEZAN_BACKGROUND_PARENT_ID", parent)
    monkeypatch.setattr(qoyod, "liveness", lambda: {"running": True, "last_run_at": None, "last_run_ok": True})
    with monkeypatch.context() as pulse:
        pulse.setattr(runner.asyncio, "sleep", one_sleep)
        with pytest.raises(PulseFinished):
            await runner.heartbeat(db, tasks)
    return await db.background_worker_status.find_one({"_id": parent})


@pytest.mark.asyncio
async def test_r4_actual_task_native_owner_produces_one_bounded_proof_and_preserves_generic_heartbeat(h, monkeypatch):
    from mezan_mcp import finance_read
    async with _r4_actual_review_task(monkeypatch, h.db) as task:
        row = await _r4_pulse(monkeypatch, h.db, [task])
        proof = row.get("ai_team_saved_review")
        assert isinstance(proof, dict), "Native named Task has no owner/release-bound heartbeat proof"
        assert set(proof) == {"schema_version", "user_id", "source_git_sha", "release_id", "job_name", "running", "sampled_at", "stored_at", "expires_at"}
        assert proof["schema_version"] == 1 and type(proof["schema_version"]) is int
        assert proof["user_id"] == h.identity.tenant_id
        assert proof["source_git_sha"] == finance_read.release_identity()["source_git_sha"]
        assert proof["release_id"] == finance_read.release_identity()["release_id"]
        assert proof["job_name"] == task.get_name() and proof["running"] is True
        assert proof["sampled_at"] <= proof["stored_at"] < proof["expires_at"]
        assert (proof["expires_at"] - proof["sampled_at"]).total_seconds() == 45
        assert row["jobs"] == {task.get_name(): True}
        assert row["qoyod_pipeline"] == {"running": True, "last_run_at": None, "last_run_ok": True}
        assert (row["expires_at"] - row["updated_at"]).total_seconds() == 45
        assert "user_id" not in row


@pytest.mark.asyncio
async def test_r4_unbound_task_and_disabled_hook_never_invent_owner_proof(h, monkeypatch):
    monkeypatch.delenv("MEZAN_AI_TEAM_WORKER_ENABLED", raising=False)
    task = asyncio.create_task(asyncio.Event().wait(), name="mezan-ai-team-saved-evidence")
    try:
        row = await _r4_pulse(monkeypatch, h.db, [task])
        assert row.get("ai_team_saved_review") is None
        assert row["jobs"] == {task.get_name(): True}
        assert row["qoyod_pipeline"]["running"] is True
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
