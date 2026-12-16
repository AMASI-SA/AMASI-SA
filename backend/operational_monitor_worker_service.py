"""Opt-in saved observations in the existing dedicated background process.

Only monitor cache/control collections are writable. Source failures retain old
generations and never certify complete financial coverage or trigger repairs.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import logging
import os
import uuid

from operational_monitor_snapshot_publisher import HEADERS, ITEMS, SCHEMA, fingerprint

OWNER_SETTING = "MEZAN_MONITOR_SAVED_SCAN_OWNER_ID"
STATE = "operational_accounting_monitor_worker_v1"
INTERVAL_SECONDS = 900
INITIAL_DELAY_SECONDS = 30
CYCLE_TIMEOUT_SECONDS = 120
LEASE_SECONDS = 180
log = logging.getLogger(__name__)


def configured_owner():
    from operational_monitor_saved_worker import enabled
    owner = os.environ.get(OWNER_SETTING, "")
    if (not enabled() or not owner or owner != owner.strip()
            or len(owner) > 200 or any(not 31 < ord(c) < 127 for c in owner)):
        return None
    return owner


async def authorize_owner(db, owner):
    record = await db["users"].find_one(
        {"id": owner},
        {"_id": 0, "id": 1, "role": 1, "disabled": 1,
         "is_active": 1, "deleted_at": 1},
    )
    # Same active-owner rules as the real workspace authorization boundary.
    if (not record or record.get("id") != owner or record.get("role") != "owner"
            or record.get("disabled") or record.get("is_active") is False
            or record.get("deleted_at")):
        raise PermissionError("monitor owner unavailable")


class _Cursor:
    def __init__(self, cursor, authorize):
        self._cursor, self._authorize = cursor, authorize

    def sort(self, *args, **kwargs):
        self._cursor = self._cursor.sort(*args, **kwargs)
        return self

    def limit(self, *args, **kwargs):
        self._cursor = self._cursor.limit(*args, **kwargs)
        return self

    async def to_list(self, length):
        await self._authorize()
        rows = await self._cursor.to_list(length)
        await self._authorize()
        return rows


class _Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.raw = db.raw[name]

    def __getattr__(self, name):
        raise PermissionError("monitor database operation forbidden")

    def find(self, *args, **kwargs):
        return _Cursor(self.raw.find(*args, **kwargs), self.db.read_authorize)

    async def find_one(self, *args, **kwargs):
        await self.db.read_authorize()
        value = await self.raw.find_one(*args, **kwargs)
        await self.db.read_authorize()
        return value

    def _owner_document(self, doc):
        return (isinstance(doc, dict) and doc.get("owner_id") == self.db.owner
                and doc.get("schema") == SCHEMA)

    async def insert_one(self, doc, **kwargs):
        if self.name != HEADERS or not self._owner_document(doc):
            raise PermissionError("monitor header scope forbidden")
        await self.db.write_authorize()
        return await self.raw.insert_one(doc, **kwargs)

    async def update_one(self, query, update, **kwargs):
        row = update.get("$setOnInsert") if isinstance(update, dict) else None
        if (self.name != ITEMS or not self._owner_document(row)
                or set(update) != {"$setOnInsert"} or kwargs.get("upsert") is not True
                or any(query.get(k) != row.get(k) for k in
                       ("_id", "owner_id", "generation"))):
            raise PermissionError("monitor item scope forbidden")
        await self.db.write_authorize()
        return await self.raw.update_one(query, update, **kwargs)

    async def replace_one(self, query, doc, **kwargs):
        if (self.name != HEADERS or not self._owner_document(doc)
                or query.get("owner_id") != self.db.owner
                or query.get("_id") != doc.get("_id")
                or query.get("schema") != SCHEMA
                or query.get("category") != doc.get("category")
                or kwargs.get("upsert")):
            raise PermissionError("monitor replacement scope forbidden")
        await self.db.write_authorize()
        return await self.raw.replace_one(query, doc, **kwargs)


class ScopedDatabase:
    def __init__(self, raw, owner, read_authorize, write_authorize):
        self.raw, self.owner = raw, owner
        self.read_authorize, self.write_authorize = read_authorize, write_authorize

    def __getitem__(self, name):
        return _Collection(self, name)


def _identity(owner):
    return fingerprint(["saved-monitor-worker-v1", owner])


async def _claim(db, owner, token):
    key = _identity(owner)
    # Initialize separately: MongoDB does not allow $expr in an upsert filter.
    await db[STATE].update_one(
        {"_id": key, "owner_id": owner},
        {"$setOnInsert": {
            "_id": key, "owner_id": owner, "schema": "saved-monitor-worker-v1",
            "lease_expires_at": datetime(1970, 1, 1, tzinfo=timezone.utc),
            "next_run_at": datetime(1970, 1, 1, tzinfo=timezone.utc),
        }}, upsert=True,
    )
    row = await db[STATE].find_one_and_update(
        {"_id": key, "owner_id": owner,
         "$expr": {"$and": [
             {"$lte": ["$lease_expires_at", "$$NOW"]},
             {"$lte": [{"$ifNull": ["$next_run_at", datetime(1970, 1, 1, tzinfo=timezone.utc)]}, "$$NOW"]},
         ]}},
        [{"$set": {
            "lease_token": token, "last_started_at": "$$NOW",
            "lease_expires_at": {"$add": ["$$NOW", LEASE_SECONDS * 1000]},
            "next_run_at": {"$add": ["$$NOW", INTERVAL_SECONDS * 1000]},
        }}],
        return_document=True,
    )
    return bool(row and row.get("lease_token") == token)


async def _active_lease(db, owner, token):
    return await db[STATE].find_one(
        {"_id": _identity(owner), "owner_id": owner, "lease_token": token,
         "$expr": {"$gt": ["$lease_expires_at", "$$NOW"]}},
        {"_id": 1},
    )


def _result(status, **extra):
    no_scan = status in {"another_replica_running", "not_due", "owner_or_coordination_unavailable"}
    return {"enabled": True, "status": status,
            "source_reads_performed": False if no_scan else None,
            "financial_posting_performed": False, "source_coverage": "partial",
            "categories": [], **extra}


async def _finish(db, owner, token, result):
    # Fixed coordinator fields only; never save source payloads or exceptions.
    categories = [
        {"category": row["category"], "status": row["status"]}
        for row in result.get("categories", [])
    ]
    saved = await db[STATE].update_one(
        {"_id": _identity(owner), "owner_id": owner, "lease_token": token},
        [{"$set": {
            "last_finished_at": "$$NOW", "lease_expires_at": "$$NOW",
            "last_status": result["status"], "categories": categories,
            "source_reads_performed": result.get("source_reads_performed"),
            "source_coverage": "partial", "financial_posting_performed": False,
        }}, {"$unset": "lease_token"}],
    )
    return saved.matched_count == 1


async def run_cycle(db):
    owner = configured_owner()
    if owner is None:
        return {"enabled": False, "source_reads_performed": False,
                "financial_posting_performed": False, "categories": []}
    token = uuid.uuid4().hex
    try:
        await authorize_owner(db, owner)
        if not await _claim(db, owner, token):
            held = await db[STATE].find_one(
                {"_id": _identity(owner), "owner_id": owner,
                 "$expr": {"$gt": ["$lease_expires_at", "$$NOW"]}},
                {"_id": 1},
            )
            return _result("another_replica_running" if held else "not_due")
    except Exception:
        return _result("owner_or_coordination_unavailable")

    async def read_authorize():
        if configured_owner() != owner:
            raise PermissionError("monitor configuration changed")
        await authorize_owner(db, owner)

    async def write_authorize():
        await read_authorize()
        if not await _active_lease(db, owner, token):
            raise PermissionError("monitor lease unavailable")

    result = _result("cycle_unavailable")
    try:
        from operational_monitor_saved_worker import run_saved_monitor_cycle
        guarded = ScopedDatabase(db, owner, read_authorize, write_authorize)
        outcome = await asyncio.wait_for(
            run_saved_monitor_cycle(guarded, owner_id=owner, bound_owner_id=owner),
            CYCLE_TIMEOUT_SECONDS,
        )
        await write_authorize()
        result = {**outcome, "status": "cycle_completed", "source_coverage": "partial"}
    except asyncio.CancelledError:
        with suppress(Exception):
            await asyncio.wait_for(_finish(db, owner, token, _result("cancelled")), 2)
        raise
    except Exception:
        # Includes timeout and revocation. No raw source/error text can escape.
        pass
    try:
        if not await asyncio.wait_for(_finish(db, owner, token, result), 2):
            return _result("lease_lost", source_reads_performed=result.get("source_reads_performed"))
    except Exception:
        return _result("coordination_unavailable", source_reads_performed=result.get("source_reads_performed"))
    return result


async def ensure_monitor_index(db):
    owner = configured_owner()
    if owner is None:
        return
    await authorize_owner(db, owner)
    keys = [
        ("owner_id", 1), ("schema", 1), ("category", 1),
        ("generation", 1), ("sort_key", -1), ("source_id", 1),
    ]
    # Reuse an equivalent existing index regardless of its original name.
    indexes = await db[ITEMS].index_information()
    if any(list(meta.get("key", [])) == keys and not meta.get("sparse")
           and not meta.get("partialFilterExpression") for meta in indexes.values()):
        return
    await authorize_owner(db, owner)
    await db[ITEMS].create_index(keys, name="monitor_owner_generation_page_v1")


async def _loop(db):
    await asyncio.sleep(INITIAL_DELAY_SECONDS)
    ready = False
    while True:
        try:
            if not ready:
                await asyncio.wait_for(ensure_monitor_index(db), CYCLE_TIMEOUT_SECONDS)
                ready = True
            result = await run_cycle(db)
            log.info("saved_monitor_cycle status=%s unavailable_categories=%s",
                     result.get("status", "disabled"),
                     sum(row.get("status") == "source_unavailable"
                         for row in result.get("categories", [])))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("saved_monitor_cycle unavailable")
        await asyncio.sleep(INTERVAL_SECONDS)


def start_worker(db):
    if (os.environ.get("MEZAN_BACKGROUND_WORKER_PROCESS") != "1"
            or configured_owner() is None):
        return None
    return asyncio.create_task(_loop(db), name="operational-monitor-saved")
