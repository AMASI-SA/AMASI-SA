"""Compose only the separately opted-in inventory jobs in the managed child.

The canonical finance, shipping and read-monitor task factory is unchanged.
These tasks share its parent-death supervision and orderly cancellation.
"""
import asyncio


async def start_tasks(db):
    from inventory_order_intake import start_worker as intake, enabled as intake_enabled
    from inventory_salla_observer import start_worker as observer, enabled as observer_enabled
    from background_worker_process import is_worker_process
    if not is_worker_process():
        if intake_enabled() or observer_enabled():
            raise RuntimeError("inventory_jobs_require_background_process")
        return []
    tasks = []
    try:
        for start in (intake, observer):
            task = await start(db)
            if task is not None:
                tasks.append(task)
        return tasks
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
