"""Start only the jobs already enabled in the web runtime being replaced.

Imports happen after the canonical application composition has installed its
existing sender/ownership/security wrappers. Existing per-job Mongo fences
remain the authority across replicas; no disabled legacy/AI job is enabled.
"""
import asyncio


async def start_tasks(db, *, wake_event=None, assembly_wake_event=None, read_wake_event=None):
    tasks = []
    try:
        from salla_orders_v3.worker import start_salla_orders_v3_shadow_runtime
        shadow = await start_salla_orders_v3_shadow_runtime(db)
        if shadow is not None:
            tasks.append(shadow)
        from integrations.qoyod.worker import start_worker as pipeline
        tasks.append(pipeline(db, interval_sec=5.0, batch_limit=25))
        from integrations.qoyod_manual.auto_send import start_worker as automatic
        tasks.append(automatic(db, batch_limit=5, wake_event=wake_event))
        from integrations.qoyod_manual.auto_cycle import followup_loop
        from integrations.qoyod_manual.send_jobs import run as manual_sends
        from salla_integration.scheduled_reconciliation import scheduler as salla_reconciliation
        from salla_integration.service import salla_token_maintenance_loop
        from order_review_resume_worker import start_worker as review
        from assembly_completion_delivery import start_worker as delivery
        from salla_integration.shipping_label_inbox import start_worker as labels
        from salla_integration.payment_update_inbox import start_worker as payments
        from salla_integration.cost_option_recovery import start_worker as cost_options
        from salla_integration.webhook_inbox import start_worker as webhook_events
        from inventory_order_intake import start_worker as inventory_intake
        from inventory_salla_observer import start_worker as inventory_observer
        from operational_push import run as push
        for name, factory in (
            ('qoyod-followup', followup_loop), ('qoyod-manual-send-jobs', manual_sends),
            ('salla-token-maintenance', salla_token_maintenance_loop),
            ('salla-daily-refresh', salla_reconciliation),
            ('operational-push', push),
        ):
            tasks.append(asyncio.create_task(factory(db), name=name))
        task = await delivery(db, wake_event=assembly_wake_event)
        if task is not None:
            tasks.append(task)
        for start in (review, labels, payments, cost_options, webhook_events, inventory_intake, inventory_observer):
            task = await start(db)
            if task is not None:
                tasks.append(task)
        # This optional inbox consumes only newly queued cash delivery events.
        # Never start the legacy full operational balance worker here.
        from store_delivery_cash_post_inbox import start_worker as driver_cash_posting
        task = await driver_cash_posting(db)
        if task is not None:
            tasks.append(task)
        from store_delivery_noncash_post_inbox import start_worker as driver_noncash_posting
        task = await driver_noncash_posting(db)
        if task is not None:
            tasks.append(task)
        from operational_manual_receipt_worker import start_worker as manual_receipt_posting
        tasks.append(await manual_receipt_posting(db))
        from campaign_ai_shadow_jobs import run as campaign_shadow_jobs
        tasks.append(asyncio.create_task(campaign_shadow_jobs(db), name='campaign-ai-shadow-jobs'))
        from demand_read_jobs import run as demand_reads
        tasks.append(asyncio.create_task(demand_reads(db, wake_event=read_wake_event), name='demand-read-projections'))
        from whatsapp_outreach.worker import run as whatsapp_outreach
        tasks.append(asyncio.create_task(whatsapp_outreach(db), name='whatsapp-template-outreach'))
        from operational_finance_read_model import start as ready_balances
        ready_balances_task = ready_balances(db)
        if ready_balances_task is not None:
            tasks.append(ready_balances_task)
        from operational_balance_automation import supervise as operational_automation
        tasks.append(asyncio.create_task(operational_automation(db), name='operational-balance-automation'))
        from integrations_control_center.ads_auto_sync_scheduler import auto_sync_enabled, auto_sync_loop
        if auto_sync_enabled():
            tasks.append(asyncio.create_task(auto_sync_loop(db), name='advertising-sync'))
            from integrations_control_center.snapchat_spend_auto_scheduler import auto_spend_enabled, auto_spend_loop
            if auto_spend_enabled():
                tasks.append(asyncio.create_task(auto_spend_loop(db), name='snapchat-spend-only-auto'))
        from snapchat_v2.scheduler import shadow_scheduler_enabled, shadow_scheduler_loop
        if shadow_scheduler_enabled():
            tasks.append(asyncio.create_task(shadow_scheduler_loop(db), name='snapchat-shadow'))
        from operational_monitor_worker_service import start_worker as saved_monitor
        monitor_task = saved_monitor(db)
        if monitor_task is not None:
            tasks.append(monitor_task)
        return tasks
    except BaseException:
        await stop_tasks(tasks)
        raise


async def stop_tasks(tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    from integrations.qoyod.scheduled_scan import stop_scans
    await stop_scans()
