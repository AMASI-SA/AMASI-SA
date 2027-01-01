"""Dedicated process for the existing automatic jobs, with parent-death cleanup."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import os
import signal
import sys
import threading
from time import monotonic
from datetime import datetime, timedelta, timezone


async def parent_closed(wake_event, assembly_wake_event=None, read_wake_event=None):
    # A real anonymous pipe, not a file path, is owned by the web parent.
    # A daemon reader does not keep asyncio.run's executor alive on SIGTERM.
    closed = asyncio.Event()
    loop = asyncio.get_running_loop()
    def read_pipe():
        while True:
            line = sys.stdin.buffer.readline(32)
            if not line:
                break
            if line == b'wake\n':
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(wake_event.set)
            elif line == b'assembly\n' and assembly_wake_event is not None:
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(assembly_wake_event.set)
            elif line == b'read\n' and read_wake_event is not None:
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(read_wake_event.set)
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(closed.set)
    threading.Thread(target=read_pipe, daemon=True).start()
    await closed.wait()


async def _saved_review_observation(db, tasks):
    """Authorize only the captured native Task; failure cannot stop other jobs."""
    try:
        import mezan_ai_team_runtime as team
        from operational_finance_read_model import configured_identity
        from mezan_mcp import finance_read
        if not team.worker_enabled():
            return None
        selected = [task for task in tasks if isinstance(task, asyncio.Task)
                    and task.get_name() == team.SAVED_REVIEW_JOB_NAME]
        if len(selected) != 1:
            return None
        task = selected[0]
        context = team.saved_review_context(task)
        if context is None or configured_identity() != context.principal:
            return None
        release = finance_read.release_identity()
        if (release["source_git_sha"], release["release_id"]) != (context.source_git_sha, context.release_id):
            return None
        deadline = monotonic() + 1
        owner = await asyncio.wait_for(finance_read.authorize(db, context.principal, deadline=deadline), timeout=1)
        if monotonic() >= deadline:
            return None
        # Sampling happens after all optional I/O, on the same still-live Task.
        current = [candidate for candidate in tasks if isinstance(candidate, asyncio.Task)
                   and candidate.get_name() == team.SAVED_REVIEW_JOB_NAME]
        checked_release = finance_read.release_identity()
        if (current != [task] or team.saved_review_context(task) is not context
                or owner != context.user_id or not team.worker_enabled()
                or configured_identity() != context.principal
                or (checked_release["source_git_sha"], checked_release["release_id"])
                != (context.source_git_sha, context.release_id)):
            return None
        sampled = datetime.now(timezone.utc)
        return {"schema_version": 1, "user_id": context.user_id,
            "source_git_sha": context.source_git_sha, "release_id": context.release_id,
            "job_name": team.SAVED_REVIEW_JOB_NAME, "running": True, "sampled_at": sampled}
    except asyncio.CancelledError:
        raise
    except Exception:
        return None


def _saved_review_expression(observation):
    if observation is None:
        return "$$REMOVE"
    sample = observation["sampled_at"]
    expiry = sample + timedelta(seconds=45)
    # Strings and dates from configuration/context remain literal data. A slow
    # write never turns an expired sample into a fresh observation.
    return {"$cond": [{"$and": [
        {"$gte": ["$$NOW", {"$literal": sample}]},
        {"$lt": ["$$NOW", {"$literal": expiry}]},
    ]}, {"$mergeObjects": [{"$literal": observation}, {
        "stored_at": "$$NOW",
        "expires_at": {"$min": [{"$literal": expiry}, {"$add": ["$$NOW", 45000]}]},
    }]}, "$$REMOVE"]}


async def heartbeat(db, tasks):
    from integrations.qoyod.worker import liveness
    parent_id = os.environ['MEZAN_BACKGROUND_PARENT_ID']
    while True:
        pipeline = liveness()
        observation = await _saved_review_observation(db, tasks)
        await db.background_worker_status.update_one({'_id': parent_id}, [{'$set': {
            'updated_at': '$$NOW', 'expires_at': {'$add': ['$$NOW', 45000]},
            'jobs': {task.get_name(): not task.done() for task in tasks},
            'qoyod_pipeline': {key: pipeline.get(key) for key in
                               ('running', 'last_run_at', 'last_run_ok')},
            'ai_team_saved_review': _saved_review_expression(observation),
        }}], upsert=True)
        await asyncio.sleep(10)


async def record_worker_exit(db, done, jobs, monitors=()):
    """Best-effort bounded cause record, without provider messages or payloads."""
    def summarize(tasks):
        outcomes = []
        for task in tasks:
            if task not in done:
                continue
            outcome = {'job': task.get_name()[:80]}
            if task.cancelled():
                outcome['outcome'] = 'cancelled'
            elif task.exception() is not None:
                outcome.update(outcome='failed', error_type=type(task.exception()).__name__)
            else:
                outcome['outcome'] = 'returned'
            outcomes.append(outcome)
        return outcomes
    # Diagnostics must never prevent the normal shutdown/restart path.
    with suppress(Exception):
        await asyncio.wait_for(db.background_worker_status.update_one(
            {'_id': os.environ['MEZAN_BACKGROUND_PARENT_ID']},
            [{'$set': {'last_exit': {'jobs': summarize(jobs), 'monitors': summarize(monitors)},
                       'last_exit_at': '$$NOW'}}],
            upsert=True,
        ), timeout=2)


async def add_team_review_task(db, tasks):
    """Supervise the opt-in saved reviews in the existing dedicated process."""
    from mezan_ai_team_runtime import start_worker
    task = await start_worker(db)
    if task is not None:
        tasks.append(task)


async def run():
    if os.environ.get('MEZAN_BACKGROUND_WORKER_PROCESS') != '1':
        raise RuntimeError('background_worker_requires_parent')
    # Compose the same canonical modules and safety installers as the web.
    # Importing the ASGI application does not execute its startup callbacks.
    import server
    from background_worker_runtime import start_tasks, stop_tasks
    from boot_runtime import process_local_readiness_event
    await server.install_process_local_auth_security(server.db)
    await server.db.background_worker_status.create_index('expires_at', expireAfterSeconds=0)
    process_local_readiness_event.set()
    tasks = []
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    monitors = []
    try:
        wake_event = asyncio.Event()
        assembly_wake_event = asyncio.Event()
        read_wake_event = asyncio.Event()
        tasks = await start_tasks(server.db, wake_event=wake_event, assembly_wake_event=assembly_wake_event,
                                 read_wake_event=read_wake_event)
        await add_team_review_task(server.db, tasks)
        from inventory_worker_runtime import start_tasks as start_inventory_tasks
        tasks.extend(await start_inventory_tasks(server.db))
        monitors = [asyncio.create_task(parent_closed(wake_event, assembly_wake_event, read_wake_event), name='parent-closed'),
                    asyncio.create_task(stop.wait(), name='stop-signal'),
                    asyncio.create_task(heartbeat(server.db, tasks), name='heartbeat')]
        done, _ = await asyncio.wait([*tasks, *monitors], return_when=asyncio.FIRST_COMPLETED)
        await record_worker_exit(server.db, done, tasks, monitors)
        for task in done:
            if not task.cancelled() and task.exception() is not None:
                raise RuntimeError('background_job_failed') from task.exception()
    finally:
        process_local_readiness_event.clear()
        await stop_tasks(tasks)
        for task in monitors:
            task.cancel()
        await asyncio.gather(*monitors, return_exceptions=True)
        server.client.close()


if __name__ == '__main__':
    try:
        asyncio.run(run())
    except Exception:
        # Parent logs only the exit code; never emit raw provider exceptions.
        raise SystemExit(1) from None
