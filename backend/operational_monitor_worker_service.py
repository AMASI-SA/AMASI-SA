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

    def __aiter__(self):
        self._iterator = self._cursor.__aiter__()
        return self

    async def __anext__(self):
        await self._authorize()
        try:
            row = await self._iterator.__anext__()
        except StopAsyncIteration:
            await self._authorize()
            raise
        await self._authorize()
        return row

    async def to_list(self, length):
        await self._authorize()
        rows = await self._cursor.to_list(length)
        await self._authorize()
        return rows


class _Snapshot:
    def __init__(self, session, read_concern):
        self.session, self.read_concern = session, read_concern

    async def __aenter__(self):
        await self.session.db.read_authorize()
        self.context = self.session.raw.start_transaction(read_concern=self.read_concern)
        await self.context.__aenter__()
        self.session.snapshot = True
        return self

    async def __aexit__(self, *args):
        try:
            return await self.context.__aexit__(*args)
        finally:
            self.session.snapshot = False


class _Session:
    def __init__(self, db, raw):
        self.db, self.raw, self.open, self.snapshot = db, raw, False, False

    def __getattr__(self, name):
        raise PermissionError("monitor session operation forbidden")

    async def __aenter__(self):
        await self.db.read_authorize()
        await self.raw.__aenter__()
        self.open = True
        return self

    async def __aexit__(self, *args):
        try:
            return await self.raw.__aexit__(*args)
        finally:
            self.open = self.snapshot = False

    def start_transaction(self, **kwargs):
        concern = kwargs.get("read_concern")
        if (not self.open or self.snapshot or set(kwargs) != {"read_concern"}
                or getattr(concern, "level", None) != "snapshot"):
            raise PermissionError("monitor requires a read snapshot")
        return _Snapshot(self, concern)


class _Client:
    def __init__(self, db):
        self.db = db

    def __getattr__(self, name):
        raise PermissionError("monitor client operation forbidden")

    async def start_session(self):
        await self.db.read_authorize()
        return _Session(self.db, await self.db.raw.client.start_session())


class _Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.raw = db.raw[name]

    def __getattr__(self, name):
        raise PermissionError("monitor database operation forbidden")

    def _read_kwargs(self, kwargs):
        session = kwargs.get("session")
        if session is not None:
            if (not isinstance(session, _Session) or session.db is not self.db
                    or not session.open or not session.snapshot):
                raise PermissionError("monitor snapshot scope forbidden")
            kwargs = {**kwargs, "session": session.raw}
        return kwargs

    def find(self, *args, **kwargs):
        cursor = self.raw.find(*args, **self._read_kwargs(kwargs))
        async def authorize():
            await self.db.read_authorize()
            self._read_kwargs(kwargs)
        return _Cursor(cursor, authorize)

    async def find_one(self, *args, **kwargs):
        await self.db.read_authorize()
        value = await self.raw.find_one(*args, **self._read_kwargs(kwargs))
        await self.db.read_authorize()
        self._read_kwargs(kwargs)
        return value

    def aggregate(self, pipeline, **kwargs):
        # Native saved BNPL/advertising readers use pure aggregation. Never
        # forward writes, cross-collection joins, or executable expressions.
        stages = {"$match", "$group", "$project", "$sort", "$limit", "$unwind", "$count", "$replaceRoot"}
        forbidden = {"$out", "$merge", "$lookup", "$unionWith", "$function", "$accumulator", "$where"}
        def safe(value):
            if isinstance(value, dict):
                return not forbidden.intersection(value) and all(safe(v) for v in value.values())
            if isinstance(value, (list, tuple)):
                return all(safe(v) for v in value)
            return True
        if (not isinstance(pipeline, list) or not pipeline or len(pipeline) > 20
                or any(not isinstance(stage, dict) or len(stage) != 1
                       or not set(stage).issubset(stages) for stage in pipeline)
                or not safe(pipeline)
                or set(kwargs) - {"session", "maxTimeMS", "allowDiskUse"}):
            raise PermissionError("monitor aggregation must be a pure saved-source read")
        cursor = self.raw.aggregate(pipeline, **self._read_kwargs(kwargs))
        async def authorize():
            await self.db.read_authorize()
            self._read_kwargs(kwargs)
        return _Cursor(cursor, authorize)

    def _owner_document(self, doc):
        return (isinstance(doc, dict) and doc.get("owner_id") == self.db.owner
                and doc.get("schema") == SCHEMA)

    async def stage_monitor_items(self, rows):
        """One bounded immutable cache batch, with no generic bulk capability."""
        from operational_monitor_projection_integrity import MAX_SNAPSHOT_ROWS
        from operational_monitor_snapshot_publisher import VALID_CATEGORIES
        if (self.name != ITEMS or not isinstance(rows, list) or not rows
                or len(rows) > MAX_SNAPSHOT_ROWS):
            raise PermissionError("monitor staging scope forbidden")
        generation, category = rows[0].get("generation"), rows[0].get("category")
        if not isinstance(generation, str) or category not in VALID_CATEGORIES:
            raise PermissionError("monitor staging identity forbidden")
        seen = set()
        for row in rows:
            if (not self._owner_document(row) or row.get("generation") != generation
                    or row.get("category") != category or type(row.get("sort_key")) is not int
                    or row["sort_key"] < 0
                    or row.get("_id") != fingerprint(["monitor-row", generation, row["sort_key"]])
                    or row["_id"] in seen):
                raise PermissionError("monitor staging row scope forbidden")
            seen.add(row["_id"])
        from pymongo import UpdateOne
        operations = [UpdateOne(
            {k: row[k] for k in ("_id", "owner_id", "generation")},
            {"$setOnInsert": row}, upsert=True) for row in rows]
        await self.db.write_authorize()
        result = await self.raw.bulk_write(operations, ordered=False)
        await self.db.write_authorize()
        return result

    async def insert_one(self, doc, **kwargs):
        if (self.name != HEADERS or not self._owner_document(doc)
                or kwargs.get("session") is not None):
            raise PermissionError("monitor header scope forbidden")
        await self.db.write_authorize()
        return await self.raw.insert_one(doc, **kwargs)

    async def update_one(self, query, update, **kwargs):
        row = update.get("$setOnInsert") if isinstance(update, dict) else None
        if (self.name != ITEMS or not self._owner_document(row)
                or kwargs.get("session") is not None
                or set(update) != {"$setOnInsert"} or kwargs.get("upsert") is not True
                or any(query.get(k) != row.get(k) for k in
                       ("_id", "owner_id", "generation"))):
            raise PermissionError("monitor item scope forbidden")
        await self.db.write_authorize()
        return await self.raw.update_one(query, update, **kwargs)

    async def replace_one(self, query, doc, **kwargs):
        if (self.name != HEADERS or not self._owner_document(doc)
                or kwargs.get("session") is not None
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

    @property
    def client(self):
        # Existing supplier receiving comparison requires a consistent snapshot.
        # Expose only its session capability, never a general MongoDB client.
        return _Client(self)

    def __getitem__(self, name):
        return _Collection(self, name)

    def __getattr__(self, name):
        # Attribute-style access in the existing read services must still
        # return this restricted collection, never a raw Motor capability.
        if name in {
            "ads_currency_settings", "bnpl_settings", "settings", "users",
            "payment_transactions", "payment_refunds", "accounts",
            "account_transactions", "settlement_entries", "settlement_files",
            "counterparties", "general_ledger", "accounting_cutoffs",
        }:
            return self[name]
        raise AttributeError(name)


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
    # Fixed coordinator fields only; never save source payloads or error text.
    from operational_monitor_failure_diagnostics import DIAGNOSTIC_SCHEMA, sanitized_diagnostic
    categories = []
    for row in result.get("categories", []):
        item = {"category": row["category"], "status": row["status"]}
        if row["status"] == "source_unavailable":
            diagnostic = sanitized_diagnostic(row.get("diagnostic"))
            if diagnostic is not None:
                item["diagnostic"] = diagnostic
        categories.append(item)
    saved = await db[STATE].update_one(
        {"_id": _identity(owner), "owner_id": owner, "lease_token": token},
        [{"$set": {
            "last_finished_at": "$$NOW", "lease_expires_at": "$$NOW",
            "last_status": result["status"], "categories": categories,
            "diagnostic_schema": DIAGNOSTIC_SCHEMA,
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
