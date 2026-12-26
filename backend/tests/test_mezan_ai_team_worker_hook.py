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
