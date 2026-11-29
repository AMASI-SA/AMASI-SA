"""Finite, default-OFF sender readiness check on the existing DB connection.

Metadata audit remains read-only. Two additional, explicit OFF-by-default
flags permit a tenant-bound synthetic query preflight and creation of only
the three approved missing indexes. No customer phone or document is used.
Health reads only a fixed projection of the retained task result.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from urllib.parse import urlsplit


AUDIT_FLAG = "AMASI_WHATSAPP_SENDER_INDEX_AUDIT_ENABLED"
PREFLIGHT_FLAG = "AMASI_WHATSAPP_SENDER_DB_PREFLIGHT_ENABLED"
SETUP_FLAG = "AMASI_WHATSAPP_SENDER_INDEX_SETUP_ENABLED"
LOOKUP_FLAGS = (
    "AMASI_WHATSAPP_ORDER_STAGE_ENABLED",
    "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED",
    "AMASI_WHATSAPP_SENDER_ORDERS_ENABLED",
)
READ_TIMEOUT_SECONDS = 3.0
READ_MAX_TIME_MS = 1500
TASK_ATTRIBUTE = "whatsapp_sender_index_audit_task"
SCHEMA = "amasi_wa_sender_index_metadata_v1"
AMASI_STORE_ID = 1673234356
AMASI_STORE_HOST = "amasi-sa.com"
CREATE_MAX_TIME_MS = 15000
PREFLIGHT_TIMEOUT_SECONDS = 35.0
EXPECTED_INDEXES = (
    ("wa_sender_mobile_recent_v1", "customer_mobile"),
    ("wa_sender_salla_mobile_recent_v1", "raw_by_source.salla_direct.customer.mobile"),
    ("wa_sender_salla_phone_recent_v1", "raw_by_source.salla_direct.customer.phone"),
)
log = logging.getLogger(__name__)


def _lookups_off(env: Mapping[str, str]) -> bool:
    return all(env.get(name, "0") == "0" for name in LOOKUP_FLAGS)


def _valid_audit_flags(env: Mapping[str, str]) -> bool:
    if any(env.get(name, "0") not in ("0", "1")
           for name in (AUDIT_FLAG, PREFLIGHT_FLAG, SETUP_FLAG)):
        return False
    if env.get(SETUP_FLAG, "0") == "1" and env.get(PREFLIGHT_FLAG, "0") != "1":
        return False
    return env.get(PREFLIGHT_FLAG, "0") != "1" or env.get(AUDIT_FLAG, "0") == "1"


def _coverage(metadata: dict[str, Any]) -> dict[str, str]:
    result = {}
    for name, field in EXPECTED_INDEXES:
        if name in metadata:
            result[name] = "matching" if _matches(metadata[name], field) else "conflicting"
        elif any(_matches(spec, field) for spec in metadata.values()):
            result[name] = "matching_alias"
        else:
            result[name] = "missing"
    return result


async def _tenant_binding(db: Any, env: Mapping[str, str]) -> str:
    owner = env.get("AMASI_WHATSAPP_STAGE_OWNER_ID", "").strip()
    browser = env.get("MEZAN_AMASI_BROWSER_OWNER_ID", "").strip()
    if not owner or not browser:
        return "unconfigured"
    if owner != browser:
        return "configuration_mismatch"
    # Only connection metadata for the independently observed Amasi merchant.
    # Never read tokens, profiles, customers or the first available user.
    cursor = db.salla_integrations.find(
        {"status": "connected", "store_id": {"$in": [AMASI_STORE_ID, str(AMASI_STORE_ID)]}},
        {"_id": 0, "user_id": 1, "store_id": 1, "store_domain": 1, "status": 1},
    ).limit(2).max_time_ms(READ_MAX_TIME_MS)
    rows = []
    async for row in cursor:
        rows.append(row)
        if len(rows) == 2:
            break
    if not rows:
        return "not_found"
    if len(rows) != 1:
        return "ambiguous"
    row = rows[0]
    if (type(row) is not dict or row.get("status") != "connected"
            or row.get("store_id") not in (AMASI_STORE_ID, str(AMASI_STORE_ID))):
        return "invalid_metadata"
    domain = row.get("store_domain")
    if domain:
        if type(domain) is not str or len(domain) > 512:
            return "store_mismatch"
        parsed = urlsplit(domain if "://" in domain else "https://" + domain)
        if (parsed.scheme != "https" or parsed.hostname != AMASI_STORE_HOST
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            return "store_mismatch"
    return "matching" if type(row.get("user_id")) is str and row["user_id"] == owner else "owner_mismatch"


def _probe_find(owner: str) -> dict[str, Any]:
    today = datetime.now(timezone(timedelta(hours=3))).date()
    # Match the live adapter's eight-value/three-path query shape without a
    # real or plausible customer mobile. These values cannot be phone numbers.
    values: list[Any] = ["__WA_PLAN_A__", "__WA_PLAN_B__", "__WA_PLAN_C__",
                         "__WA_PLAN_D__", "__WA_PLAN_E__", -101, -202, -303]
    return {
        "find": "unified_orders",
        "filter": {
            "user_id": owner,
            "order_date": {
                "$gte": (today - timedelta(days=15)).isoformat(),
                "$lt": (today + timedelta(days=1)).isoformat(),
            },
            "raw_by_source.salla_direct": {"$exists": True},
            "$or": [{field: {"$in": values}} for _, field in EXPECTED_INDEXES],
        },
        "projection": {"_id": 0, "order_number": 1},
        "sort": {"order_date": -1, "order_number": -1},
        "limit": 4,
        "maxTimeMS": READ_MAX_TIME_MS,
    }


def _plan_verdict(response: Any) -> str:
    if type(response) is not dict or response.get("ok") != 1:
        return "invalid_plan"
    planner = response.get("queryPlanner")
    if type(planner) is not dict or type(planner.get("winningPlan")) is not dict:
        return "invalid_plan"
    pending = [planner["winningPlan"]]
    covered = set()
    visited = 0
    while pending:
        value = pending.pop()
        visited += 1
        if visited > 8192:
            return "plan_too_large"
        if type(value) is dict:
            if value.get("stage") == "COLLSCAN":
                return "collection_scan"
            if value.get("stage") == "SORT":
                return "blocking_sort"
            if value.get("stage") in ("IXSCAN", "EXPRESS_IXSCAN"):
                keys = value.get("keyPattern")
                if type(keys) is dict:
                    for _, field in EXPECTED_INDEXES:
                        if list(keys.items()) == [
                            ("user_id", 1), (field, 1), ("order_date", -1), ("order_number", -1)
                        ]:
                            covered.add(field)
            pending.extend(value.values())
        elif type(value) is list:
            pending.extend(value)
    return "matching" if len(covered) == len(EXPECTED_INDEXES) else "incomplete_index_paths"


async def _run_preflight(db: Any, metadata: dict[str, Any],
                         env: Mapping[str, str]) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "blocked", "tenant": "not_checked",
                              "setup": "disabled", "plan": "not_checked"}
    if not _lookups_off(env):
        return result
    result["tenant"] = await asyncio.wait_for(
        _tenant_binding(db, env), timeout=READ_TIMEOUT_SECONDS,
    )
    if result["tenant"] != "matching" or not _lookups_off(env):
        return result
    coverage = _coverage(metadata)
    if "conflicting" in coverage.values():
        result["setup"] = "conflicting"
        return result
    missing = [name for name, _ in EXPECTED_INDEXES if coverage[name] == "missing"]
    if missing:
        if env.get(SETUP_FLAG, "0") != "1":
            result["setup"] = "missing"
            return result
        definitions = []
        for name, field in EXPECTED_INDEXES:
            if name in missing:
                definitions.append({
                    "name": name,
                    "key": {"user_id": 1, field: 1, "order_date": -1, "order_number": -1},
                    "partialFilterExpression": {"raw_by_source.salla_direct": {"$exists": True}},
                    "collation": {"locale": "simple"},
                })
        if not _lookups_off(env):
            return result
        # The only write capability: at most these three reviewed, non-unique,
        # non-TTL definitions. No existing index is dropped, renamed or altered.
        reply = await asyncio.wait_for(db.command({
            "createIndexes": "unified_orders", "indexes": definitions,
            "maxTimeMS": CREATE_MAX_TIME_MS,
        }), timeout=18.0)
        if type(reply) is not dict or reply.get("ok") != 1:
            result["setup"] = "unavailable"
            return result
        metadata = await asyncio.wait_for(_read_metadata(db), timeout=READ_TIMEOUT_SECONDS)
        if type(metadata) is not dict:
            result["setup"] = "unavailable"
            return result
        coverage = _coverage(metadata)
        result["setup"] = "created"
        result["refreshed_metadata_projection"] = _project(metadata)
    else:
        result["setup"] = "not_needed"
    result["definition_matches"] = sum(v in ("matching", "matching_alias") for v in coverage.values())
    if result["definition_matches"] != 3 or not _lookups_off(env):
        return result
    find = _probe_find(env["AMASI_WHATSAPP_STAGE_OWNER_ID"].strip())
    planner = await asyncio.wait_for(db.command({
        "explain": find, "verbosity": "queryPlanner",
    }), timeout=READ_TIMEOUT_SECONDS)
    verdict = _plan_verdict(planner)
    if verdict != "matching":
        result["plan"] = "blocked"
        result["plan_reason"] = verdict
        return result
    result["plan"] = "matching"
    if not _lookups_off(env):
        return result
    # Execution statistics are allowed only after the exact indexed/sorted
    # plan passes. Never return parsed queries, plans, index names or documents.
    statistics = await asyncio.wait_for(db.command({
        "explain": find, "verbosity": "executionStats",
    }), timeout=READ_TIMEOUT_SECONDS)
    stats = statistics.get("executionStats") if type(statistics) is dict else None
    if (_plan_verdict(statistics) != "matching" or type(stats) is not dict
            or stats.get("executionSuccess") is not True):
        result["plan"] = "unavailable"
        return result
    limits = {"nReturned": 4, "totalDocsExamined": 256,
              "totalKeysExamined": 512, "executionTimeMillis": READ_MAX_TIME_MS}
    if any(type(stats.get(k)) is not int or not 0 <= stats[k] <= maximum
           for k, maximum in limits.items()):
        result["plan"] = "cost_exceeded"
        return result
    result["probe_cost"] = {k: stats[k] for k in limits}
    result["status"] = "passed"
    return result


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
    for name, state in _coverage(metadata).items():
        result.append({"name": name, "state": state})
    return {
        "schema": SCHEMA,
        "status": "complete",
        "total_index_count": len(metadata),
        "indexes": result,
        "matching_index_count": sum(item["state"] in ("matching", "matching_alias") for item in result),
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
    """Schedule at most one bounded readiness check per opted-in app process.

    Called after normal local initialization. All lookup modes must remain OFF.
    Failure is diagnostic only and never changes web readiness or other jobs.
    """
    env = os.environ if environment is None else environment
    if env.get(AUDIT_FLAG, "0") != "1" or not _valid_audit_flags(env):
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
            if env.get(PREFLIGHT_FLAG, "0") == "1" and report["status"] == "complete":
                try:
                    report["preflight"] = await asyncio.wait_for(
                        _run_preflight(db, metadata, env), timeout=PREFLIGHT_TIMEOUT_SECONDS,
                    )
                    refreshed = report["preflight"].pop("refreshed_metadata_projection", None)
                    if refreshed is not None:
                        report.update(refreshed)
                except TimeoutError:
                    report["preflight"] = {"status": "timeout"}
                except asyncio.CancelledError:
                    raise
                except Exception:
                    report["preflight"] = {"status": "unavailable"}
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


def sender_readiness_snapshot(
    app: Any, *, environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Public, fixed vocabulary only; no DB, network or task scheduling.

    Never copy a task result or an environment mapping into a health response.
    This boundary stays safe even if a future diagnostic adds private fields.
    """
    env = os.environ if environment is None else environment
    legacy, attested, sender = (env.get(name, "0") for name in LOOKUP_FLAGS)
    if (any(v not in ("0", "1") for v in (legacy, attested, sender))
            or (legacy == attested == "1") or (sender == "1" and attested != "1")):
        mode = "invalid"
    elif legacy == "1":
        mode = "legacy"
    elif attested == "1":
        mode = "attested_with_sender" if sender == "1" else "attested_only"
    else:
        mode = "off"
    result: dict[str, Any] = {
        "schema": "amasi_wa_sender_readiness_v1", "mode": mode,
        "routes_mounted": getattr(app.state, "whatsapp_readonly_routes_mounted", False) is True,
    }
    task = getattr(app.state, TASK_ATTRIBUTE, None)
    if task is None:
        result["audit"] = ("invalid_configuration" if not _valid_audit_flags(env) else
                           "disabled" if env.get(AUDIT_FLAG, "0") != "1" else
                           "disabled_while_lookup_enabled" if not _lookups_off(env) else "not_started")
        return result
    try:
        if not task.done():
            result["audit"] = "pending"
            return result
        if task.cancelled():
            result["audit"] = "cancelled"
            return result
        report = task.result()
    except Exception:
        report = None
    if type(report) is not dict:
        result["audit"] = "unavailable"
        return result
    state = report.get("status")
    result["audit"] = state if state in ("complete", "invalid_metadata", "timeout", "unavailable") else "unavailable"
    for source, target, maximum in (("matching_index_count", "matching_indexes", 3),
                                     ("total_index_count", "total_indexes", 512)):
        value = report.get(source)
        if type(value) is int and 0 <= value <= maximum:
            result[target] = value
    preflight = report.get("preflight")
    if type(preflight) is dict:
        safe: dict[str, Any] = {}
        vocabulary = {
            "status": ("passed", "blocked", "timeout", "unavailable"),
            "tenant": ("not_checked", "unconfigured", "configuration_mismatch", "not_found",
                       "ambiguous", "invalid_metadata", "store_mismatch", "owner_mismatch", "matching"),
            "setup": ("disabled", "conflicting", "missing", "unavailable", "created", "not_needed"),
            "plan": ("not_checked", "blocked", "matching", "unavailable", "cost_exceeded"),
            "plan_reason": ("invalid_plan", "plan_too_large", "collection_scan",
                            "blocking_sort", "incomplete_index_paths"),
        }
        for key, choices in vocabulary.items():
            value = preflight.get(key)
            if type(value) is str and value in choices:
                safe[key] = value
        if "status" not in safe:
            safe["status"] = "unavailable"
        count = preflight.get("definition_matches")
        if type(count) is int and 0 <= count <= 3:
            safe["definition_matches"] = count
        cost = preflight.get("probe_cost")
        if type(cost) is dict:
            selected = {}
            for key, maximum in (("nReturned", 4), ("totalDocsExamined", 256),
                                 ("totalKeysExamined", 512), ("executionTimeMillis", READ_MAX_TIME_MS)):
                value = cost.get(key)
                if type(value) is int and 0 <= value <= maximum:
                    selected[key] = value
            if len(selected) == 4:
                safe["probe_cost"] = selected
        result["preflight"] = safe
    return result


async def stop_sender_index_audit(app: Any) -> None:
    task = getattr(app.state, TASK_ATTRIBUTE, None)
    if task is not None:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
