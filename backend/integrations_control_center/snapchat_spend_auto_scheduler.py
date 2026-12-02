"""Ten-minute dashboard spend observations using the existing manual job.

No campaign sync, provider mutation, or financial posting. Mongo server time
owns the per-tenant cadence; the existing job's active unique index and CAS
own execution and manual/automatic coalescing across replicas.
"""
from __future__ import annotations

import asyncio
import logging
import os
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from snapchat_v2 import manual_spend as spend
from .snapchat_manual_spend_refresh import ManualSpendJobs, ManualSpendPeriod
from .snapchat_oauth_security import snapchat_oauth_configured

log = logging.getLogger(__name__)
INTERVAL_SECONDS = 600
POLL_SECONDS = 30
STARTUP_DELAY_SECONDS = 90
MAX_TARGETS = 2000
CADENCE_COLLECTION = "mezan_snapchat_spend_only_cadence_v2"
ENABLED_ENV = "MEZAN_SNAPCHAT_SPEND_ONLY_AUTO_SYNC_ENABLED"


def auto_spend_enabled():
    return (os.environ.get(ENABLED_ENV, "1").strip().lower() in {"1", "true", "yes", "on"}
            and snapchat_oauth_configured())


async def claim_due(db, user_id):
    """Atomically admit at most one automatic attempt per 600 seconds.

    A failed, busy or crashed attempt also cools down. No missed-slot replay.
    A manual refresh is independent of this cadence gate.
    """
    token = uuid4().hex
    try:
        row = await db[CADENCE_COLLECTION].find_one_and_update(
            {"_id": user_id},
            [
                {"$set": {"_due": {"$lte": [{"$ifNull": ["$next_due_at", "$$NOW"]}, "$$NOW"]}}},
                {"$set": {
                    "claim_token": {"$cond": ["$_due", {"$literal": token}, "$claim_token"]},
                    "last_attempt_at": {"$cond": ["$_due", "$$NOW", "$last_attempt_at"]},
                    "last_status": {"$cond": ["$_due", "admitted", "$last_status"]},
                    "next_due_at": {"$cond": ["$_due", {"$add": ["$$NOW", INTERVAL_SECONDS * 1000]}, "$next_due_at"]},
                }},
                {"$unset": "_due"},
            ],
            upsert=True, return_document=ReturnDocument.AFTER,
            projection={"claim_token": 1},
        )
    except DuplicateKeyError:
        return None
    return token if row and row.get("claim_token") == token else None


async def _targets(db):
    # Only connected Snapchat tenants, never discover campaigns or call the
    # provider to list accounts. ManualSpendJobs repeats enabled-account checks.
    rows = await db["mezan_integrations_v2"].find(
        {"provider": "snapchat_ads", "connection_status": "connected"},
        {"_id": 0, "user_id": 1},
    ).sort("user_id", 1).limit(MAX_TARGETS + 1).to_list(length=MAX_TARGETS + 1)
    if len(rows) > MAX_TARGETS:
        raise RuntimeError("snapchat_spend_auto_target_limit")
    return sorted({value for row in rows if isinstance((value := row.get("user_id")), str)
                   and value and value == value.strip()})


async def run_auto_spend_cycle(db, jobs, *, now=spend.utcnow):
    """One bounded pass, sequential per owner; browser is not involved."""
    admitted = 0
    for user_id in await _targets(db):
        try:
            token = await claim_due(db, user_id)
            if token is None:
                continue
            admitted += 1
            today = spend.stored_time(now()).astimezone(ZoneInfo(spend.RIYADH)).date()
            # request() validates this period against the same job clock.
            period = ManualSpendPeriod.model_construct(date_from=today, date_to=today)
            job = await jobs.request(user_id, period, automatic=True)
            owned = jobs.owned.get(job["run_id"])
            if owned is not None:
                await owned
                job = await jobs.read(user_id, job["run_id"])
            status = job["status"]
            if status in {"queued", "running"}:
                status = "joined"
            await db[CADENCE_COLLECTION].update_one(
                {"_id": user_id, "claim_token": token},
                {"$set": {"last_status": status}},
            )
        except HTTPException as exc:
            # No enabled accounts, incompatible manual period, etc. Never
            # interfere with the active job or reset the ten-minute gate.
            log.info("Snapchat spend-only automatic admission HTTP %s", exc.status_code)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Snapchat spend-only automatic attempt unavailable: %s", type(exc).__name__)
    return admitted


async def auto_spend_loop(db):
    from background_worker_process import is_worker_process
    if not is_worker_process():
        raise RuntimeError("snapchat_spend_auto_requires_background_worker")
    jobs = ManualSpendJobs(db)
    try:
        await asyncio.sleep(STARTUP_DELAY_SECONDS)
        while True:
            try:
                await run_auto_spend_cycle(db, jobs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Snapchat spend-only automatic cycle unavailable: %s", type(exc).__name__)
            await asyncio.sleep(POLL_SECONDS)
    finally:
        await jobs.stop()
