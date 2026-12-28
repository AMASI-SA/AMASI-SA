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


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["owner", "release", "configuration_unavailable", "release_unavailable", "binding_disabled", "owner_disabled", "flag", "duplicate",
    "after_owner", "after_release", "after_done", "after_context", "after_flag", "after_deadline", "timeout"])
async def test_r4_optional_proof_clears_on_binding_task_races_and_failure_without_changing_generic_jobs(h, monkeypatch, change):
    from copy import deepcopy
    from dataclasses import replace
    import json
    import time
    from mezan_mcp import finance_read
    async with _r4_actual_review_task(monkeypatch, h.db) as task:
        first = await _r4_pulse(monkeypatch, h.db, [task])
        assert first["ai_team_saved_review"]["running"] is True
        captured = team.saved_review_context(task)
        tasks, extra, callback = [task], None, []

        async def mutate(kind):
            nonlocal extra
            if kind == "owner":
                other = {**h.binding, "actor_id": "r4-other-owner", "tenant_id": "r4-other-owner"}
                await h.db.users.insert_one({"id": "r4-other-owner", "role": "owner"})
                monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps(other))
            elif kind == "release":
                value = {**deepcopy(finance_read.release_identity()), "source_git_sha": "c" * 40, "release_id": "rg5-" + "d" * 64}
                monkeypatch.setattr(finance_read, "release_identity", lambda: value)
            elif kind == "binding_disabled":
                monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({**h.binding, "enabled": False}))
            elif kind == "configuration_unavailable":
                monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", "not-json")
            elif kind == "release_unavailable":
                from fastapi import HTTPException
                def unavailable():
                    raise HTTPException(503, {"code": "finance_mcp_release_unverified"})
                monkeypatch.setattr(finance_read, "release_identity", unavailable)
            elif kind == "owner_disabled":
                await h.db.users.update_one({"id": h.identity.tenant_id}, {"$set": {"disabled": True}})
            elif kind == "flag":
                monkeypatch.setenv("MEZAN_AI_TEAM_WORKER_ENABLED", "false")
            elif kind == "duplicate":
                extra = asyncio.create_task(asyncio.Event().wait(), name=task.get_name())
                tasks.append(extra)
            elif kind == "done":
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            elif kind == "context":
                task._mezan_saved_review_context = replace(captured)
            elif kind == "deadline":
                monkeypatch.setattr(runner, "monotonic", lambda: time.monotonic() + 2)

        try:
            if change.startswith("after_"):
                original = finance_read.authorize
                async def after(*args, **kwargs):
                    owner = await original(*args, **kwargs)
                    callback.append(True)
                    await mutate(change.removeprefix("after_"))
                    return owner
                monkeypatch.setattr(finance_read, "authorize", after)
            elif change == "timeout":
                async def stalled(*args, **kwargs):
                    callback.append(True)
                    await asyncio.Event().wait()
                monkeypatch.setattr(finance_read, "authorize", stalled)
            else:
                await mutate(change)
            began = time.monotonic()
            second = await _r4_pulse(monkeypatch, h.db, tasks)
            if change.startswith("after_") or change == "timeout":
                assert callback == [True], "The native authorization/race callback was never reached"
            assert time.monotonic() - began < 5
            assert "ai_team_saved_review" not in second
            assert second["jobs"] == {t.get_name(): not t.done() for t in tasks}
            assert second["qoyod_pipeline"] == first["qoyod_pipeline"]
            assert (second["expires_at"] - second["updated_at"]).total_seconds() == 45
            assert captured.user_id == h.identity.tenant_id
        finally:
            if extra is not None:
                extra.cancel()
                await asyncio.gather(extra, return_exceptions=True)


@pytest.mark.asyncio
async def test_r4_optional_authorization_cancellation_never_writes_a_post_cancel_pulse(h, monkeypatch):
    from mezan_mcp import finance_read
    async with _r4_actual_review_task(monkeypatch, h.db) as task:
        first = await _r4_pulse(monkeypatch, h.db, [task])
        entered = asyncio.Event()
        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        monkeypatch.setattr(finance_read, "authorize", blocked)
        pulse = asyncio.create_task(_r4_pulse(monkeypatch, h.db, [task]))
        await asyncio.wait_for(entered.wait(), timeout=2)
        pulse.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pulse
        assert await h.db.background_worker_status.find_one({"_id": first["_id"]}) == first


@pytest.mark.asyncio
async def test_r4_native_pipeline_keeps_dollar_owner_literal_and_never_renews_late_or_future_sample(h, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import json
    literal_owner = "$r4-literal-owner"
    await h.db.users.insert_one({"id": literal_owner, "role": "owner"})
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({**h.binding, "tenant_id": literal_owner, "actor_id": literal_owner}))
    async with _r4_actual_review_task(monkeypatch, h.db) as task:
        first = await _r4_pulse(monkeypatch, h.db, [task])
        assert first["ai_team_saved_review"]["user_id"] == literal_owner
        observation = {k: v for k, v in first["ai_team_saved_review"].items() if k not in {"stored_at", "expires_at"}}
        for seconds in (-46, 10):
            changed = {**observation, "sampled_at": datetime.now(timezone.utc) + timedelta(seconds=seconds)}
            await h.db.background_worker_status.update_one({"_id": first["_id"]}, [{"$set": {
                "updated_at": "$$NOW", "expires_at": {"$add": ["$$NOW", 45000]},
                "ai_team_saved_review": runner._saved_review_expression(changed)}}])
            row = await h.db.background_worker_status.find_one({"_id": first["_id"]})
            assert "ai_team_saved_review" not in row
            assert (row["expires_at"] - row["updated_at"]).total_seconds() == 45
        current = {**observation, "sampled_at": datetime.now(timezone.utc) - timedelta(seconds=10)}
        await h.db.background_worker_status.update_one({"_id": first["_id"]}, [{"$set": {"ai_team_saved_review": runner._saved_review_expression(current)}}])
        row = await h.db.background_worker_status.find_one({"_id": first["_id"]})
        proof = row["ai_team_saved_review"]
        assert proof["user_id"] == literal_owner
        assert (proof["expires_at"] - proof["sampled_at"]).total_seconds() == 45
        assert (proof["expires_at"] - proof["stored_at"]).total_seconds() < 36


@pytest.mark.asyncio
async def test_r4_generic_heartbeat_database_errors_are_not_hidden(monkeypatch):
    monkeypatch.delenv("MEZAN_AI_TEAM_WORKER_ENABLED", raising=False)
    monkeypatch.setenv("MEZAN_BACKGROUND_PARENT_ID", "r4-control-parent")
    async def failed(*args, **kwargs):
        raise RuntimeError("synthetic generic heartbeat failure")
    db = SimpleNamespace(background_worker_status=SimpleNamespace(update_one=failed))
    with pytest.raises(RuntimeError, match="generic heartbeat failure"):
        await runner.heartbeat(db, [])


@pytest.mark.asyncio
async def test_r4_enabled_but_unbound_task_clears_previous_proof_instead_of_borrowing_config_owner(h, monkeypatch):
    async with _r4_actual_review_task(monkeypatch, h.db) as actual:
        first = await _r4_pulse(monkeypatch, h.db, [actual])
        assert first["ai_team_saved_review"]["running"] is True
        assert team.worker_enabled() is True
        unbound = asyncio.create_task(asyncio.Event().wait(), name=actual.get_name())
        try:
            assert team.saved_review_context(unbound) is None
            second = await _r4_pulse(monkeypatch, h.db, [unbound])
            assert "ai_team_saved_review" not in second
            assert second["jobs"] == {unbound.get_name(): True}
            assert second["qoyod_pipeline"] == first["qoyod_pipeline"]
        finally:
            unbound.cancel()
            await asyncio.gather(unbound, return_exceptions=True)
