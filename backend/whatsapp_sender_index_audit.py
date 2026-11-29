"""Explicitly enabled, finite index-metadata audit on the app's DB connection.

No request route, order read, index creation or scheduler. Output is a fixed
projection of the three reviewed definitions, never raw database metadata.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Mapping


AUDIT_FLAG = "AMASI_WHATSAPP_SENDER_INDEX_AUDIT_ENABLED"
LOOKUP_FLAGS = (
    "AMASI_WHATSAPP_ORDER_STAGE_ENABLED",
    "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED",
    "AMASI_WHATSAPP_SENDER_ORDERS_ENABLED",
)
READ_TIMEOUT_SECONDS = 3.0
READ_MAX_TIME_MS = 1500
TASK_ATTRIBUTE = "whatsapp_sender_index_audit_task"
SCHEMA = "amasi_wa_sender_index_metadata_v1"
EXPECTED_INDEXES = (
    ("wa_sender_mobile_recent_v1", "customer_mobile"),
    ("wa_sender_salla_mobile_recent_v1", "raw_by_source.salla_direct.customer.mobile"),
    ("wa_sender_salla_phone_recent_v1", "raw_by_source.salla_direct.customer.phone"),
)
log = logging.getLogger(__name__)


def _matches(spec: Any, field: str) -> bool:
    if type(spec) is not dict:
        return False
    keys = spec.get("key")
    if isinstance(keys, Mapping):
        keys = list(keys.items())
    if not isinstance(keys, (list, tuple)):
        return False
    expected = (("user_id", 1), (field, 1), ("order_date", -1), ("order_number", -1))
    if len(keys) != len(expected):
        return False
    for actual, wanted in zip(keys, expected):
        if (not isinstance(actual, (list, tuple)) or len(actual) != 2
                or type(actual[0]) is not str or type(actual[1]) is not int
                or tuple(actual) != wanted):
            return False
    if any(spec.get(option, False) is not False
           for option in ("unique", "sparse", "hidden")):
        return False
    if "expireAfterSeconds" in spec:
        return False
    if spec.get("collation") not in (None, {"locale": "simple"}):
        return False
    partial = spec.get("partialFilterExpression")
    return (type(partial) is dict and set(partial) == {"raw_by_source.salla_direct"}
            and type(partial["raw_by_source.salla_direct"]) is dict
            and set(partial["raw_by_source.salla_direct"]) == {"$exists"}
            and partial["raw_by_source.salla_direct"]["$exists"] is True)


def _project(metadata: Any) -> dict[str, Any]:
    if type(metadata) is not dict or len(metadata) > 512:
        return {"schema": SCHEMA, "status": "invalid_metadata"}
    result = []
    for name, field in EXPECTED_INDEXES:
        state = ("missing" if name not in metadata else
                 "matching" if _matches(metadata[name], field) else "conflicting")
        result.append({"name": name, "state": state})
    return {
        "schema": SCHEMA,
        "status": "complete",
        "total_index_count": len(metadata),
        "indexes": result,
        "matching_index_count": sum(item["state"] == "matching" for item in result),
    }


async def _read_metadata(db: Any) -> Any:
    # Driver index_information() does not accept maxTimeMS. Use the documented
    # listIndexes command so the bound also reaches MongoDB, not only asyncio.
    response = await db.command({
        "listIndexes": "unified_orders", "cursor": {"batchSize": 512},
        "maxTimeMS": READ_MAX_TIME_MS,
    })
    if type(response) is not dict or response.get("ok") != 1:
        return None
    cursor = response.get("cursor")
    if type(cursor) is not dict:
        return None
    cursor_id = cursor.get("id")
    if isinstance(cursor_id, bool) or not isinstance(cursor_id, int):
        return None
    if cursor_id != 0:
        if 0 < cursor_id < 2**63:
            # Close only this command's own metadata cursor; no getMore loop.
            await db.command({
                "killCursors": "unified_orders", "cursors": [cursor_id],
                "maxTimeMS": READ_MAX_TIME_MS,
            })
        return None
    batch = cursor.get("firstBatch")
    if type(batch) is not list or len(batch) > 512:
        return None
    result = {}
    for item in batch:
        if (type(item) is not dict or type(item.get("name")) is not str
                or item["name"] in result):
            return None
        result[item["name"]] = item
    return result


def start_sender_index_audit(
    app: Any, db: Any, *, environment: Mapping[str, str] | None = None,
    log: Any = log,
) -> asyncio.Task | None:
    """Schedule at most one bounded metadata read per opted-in app process.

    Called after normal local initialization. All lookup modes must remain OFF.
    Failure is diagnostic only and never changes web readiness or other jobs.
    """
    env = os.environ if environment is None else environment
    if env.get(AUDIT_FLAG, "0") != "1":
        return None
    if any(env.get(name, "0") != "0" for name in LOOKUP_FLAGS):
        return None
    existing = getattr(app.state, TASK_ATTRIBUTE, None)
    if existing is not None:
        return existing

    async def audit() -> dict[str, Any]:
        started = time.monotonic()
        try:
            metadata = await asyncio.wait_for(
                _read_metadata(db),
                timeout=READ_TIMEOUT_SECONDS,
            )
            report = _project(metadata)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            report = {"schema": SCHEMA, "status": "timeout"}
        except Exception:
            # Exception text, namespaces, partial filters and unrelated index
            # names can carry private values. None enter the report or logger.
            report = {"schema": SCHEMA, "status": "unavailable"}
        report["elapsed_ms"] = max(0, int((time.monotonic() - started) * 1000))
        log.info("wa_sender_index_audit %s", json.dumps(report, separators=(",", ":")))
        return report

    task = asyncio.create_task(audit(), name="whatsapp-sender-index-audit")
    setattr(app.state, TASK_ATTRIBUTE, task)
    return task


async def stop_sender_index_audit(app: Any) -> None:
    task = getattr(app.state, TASK_ATTRIBUTE, None)
    if task is not None:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
