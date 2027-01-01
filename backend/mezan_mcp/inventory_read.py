"""Independent, opt-in physical-stock evidence copy; no accounting writer.

The source is the existing native physical inventory projection, including
receipt eligibility, reservations and authoritative cost evidence, at one
read-only Mongo snapshot. The producer alone writes disposable derived pages.
MCP reads an atomic generation pointer and at most two pages; it never builds.
Inventory has no shared financial revision: do not claim live source currency
or revision equivalence from a completed observed-at snapshot.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time
import uuid

from fastapi import HTTPException

from . import finance_read as reads

COLLECTION = "operational_inventory_read_models_v1"
PAGES = "operational_inventory_read_pages_v1"
SCHEMA = "native-physical-inventory-v1"
PAGE_SIZE = 50
MAX_ROWS = 20000
MAX_PAGE_BYTES = 512 * 1024
INTERVAL = 300
MAX_AGE = 600
GENERATION = re.compile(r"[a-f0-9]{32}")
REFERENCE = re.compile(r"ref_[a-f0-9]{64}")
UNITS = frozenset({"piece", "pieces", "unit", "set", "pair", "gram", "g",
                   "kg", "meter", "m", "cm", "pack", "box", "ml", "l",
                   "قطعة", "طقم", "جرام", "كيلو", "متر"})
IDENTITIES = ("product_id", "resource_id", "variant_id", "warehouse_id", "location_id")
NUMBERS = ("physical", "reserved", "held", "available", "financially_pending",
           "unit_cost", "inventory_value", "operational_unit_cost", "operational_inventory_value")
ROW_FIELDS = frozenset({"row_ref", "kind", "unit", "cost_basis", "operational_currency",
                        "availability_issue_count", "operational_cost_evidence_only"}
                       | {k + "_ref" for k in IDENTITIES} | set(NUMBERS))


def enabled():
    return reads.enabled() and os.environ.get("MEZAN_MCP_INVENTORY_READ_ENABLED", "").lower() == "true"


def descriptor(factory):
    identity = {"type": "string", "minLength": 1, "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}
    return factory("mezan_inventory_snapshot", "Native inventory quantities and costs",
                   "Read a separately saved physical-stock observation without building or writing. "
                   "Start with status then pass its expected_generation for items. "
                   "A generation is an inventory observation, not a financial revision or live stock guarantee. "
                   "Null cost and availability mean unproven; declared operational opening cost is not "
                   "authoritative inventory valuation. No customer text, financial posting or ERP transfer. "
                   "Optional product_evidence uses one exact saved SKU/native product and optional native variant "
                   "with expected_generation; structural headers do not calculate quantities or prove stock coverage.",
                   {"section": {"type": "string", "enum": ["status", "items", "product_evidence"], "default": "status"},
                    "expected_generation": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                    "sku": {**identity, "description": "Exact saved parent SKU, only for product_evidence."},
                    "product_id": {**identity, "description": "Exact native mezan_product_id, only for product_evidence."},
                    "variant_id": {**identity, "description": "Exact native variant ID, only for product_evidence."},
                    "offset": {"type": "integer", "minimum": 0, "maximum": MAX_ROWS, "default": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": PAGE_SIZE, "default": 25}})


def stamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        pass
    reads.fail("inventory_snapshot_invalid", 503)


def checksum(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=True,
                                      allow_nan=False).encode()).hexdigest()


def page_key(owner, generation, index):
    return hashlib.sha256(json.dumps([owner, generation, index], ensure_ascii=True).encode()).hexdigest()


def valid_generation(value):
    return isinstance(value, str) and GENERATION.fullmatch(value) is not None


def validate_rows(rows):
    from .finance_projection import numeric
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        reads.fail("inventory_snapshot_invalid", 503)
    for row in rows:
        if (not isinstance(row, dict) or set(row) != ROW_FIELDS
                or row["kind"] not in {"product", "component"}
                or not REFERENCE.fullmatch(str(row["row_ref"]))
                or any(row[k + "_ref"] is not None and not REFERENCE.fullmatch(str(row[k + "_ref"]))
                       for k in IDENTITIES)
                or row["unit"] is not None and row["unit"] not in UNITS
                or row["cost_basis"] not in {None, "moving-weighted-average-v1"}
                or row["operational_currency"] not in {None, "SAR"}
                or type(row["operational_cost_evidence_only"]) is not bool
                or type(row["availability_issue_count"]) is not int or row["availability_issue_count"] < 0
                or any(row[k] is not None and (not isinstance(row[k], str) or numeric(row[k]) is None
                                              or row[k].startswith("-")) for k in NUMBERS)
                or row["physical"] is None
                or row["cost_basis"] is None and (row["unit_cost"] is not None or row["inventory_value"] is not None)
                or not row["operational_cost_evidence_only"] and (row["operational_unit_cost"] is not None
                    or row["operational_inventory_value"] is not None or row["operational_currency"] is not None)):
            reads.fail("inventory_snapshot_invalid", 503)
    if len(json.dumps(rows, ensure_ascii=True, allow_nan=False).encode()) > MAX_PAGE_BYTES:
        reads.fail("inventory_snapshot_capacity", 503)


def project_native(owner, source):
    from .finance_projection import alias, numeric
    from operational_financial_activity_runtime import preparation_checkpoint
    if (source.get("schema_version") != 1 or source.get("source") != "warehouse_locations"
            or source.get("read_only") is not True or not isinstance(source.get("items"), list)
            or not isinstance(source.get("warnings"), list)):
        reads.fail("inventory_source_invalid", 503)
    observed = stamp(source.get("observed_at")).isoformat()
    if len(source["items"]) > MAX_ROWS:
        reads.fail("inventory_snapshot_capacity", 503)
    result, seen = [], set()
    for item in source["items"]:
        preparation_checkpoint()
        identity = item.get("id")
        if not isinstance(identity, str) or not identity or len(identity) > 512 or identity in seen:
            reads.fail("inventory_identity_invalid", 503)
        seen.add(identity)
        def ref(k):
            value = item.get(k)
            if value is None:
                return None
            if not isinstance(value, str) or not value or len(value) > 512:
                reads.fail("inventory_identity_invalid", 503)
            return alias(owner, value)
        def number(k):
            value = item.get(k)
            projected = numeric(value)
            if value is not None and projected is None:
                reads.fail("inventory_source_invalid", 503)
            return projected
        issues = item.get("availability_issues")
        if not isinstance(issues, list):
            reads.fail("inventory_source_invalid", 503)
        opening = (item.get("financial_effect") == "none"
                   and item.get("operational_currency") == "SAR"
                   and item.get("operational_unit_cost") is not None
                   and item.get("operational_inventory_value") is not None)
        row = {"row_ref": alias(owner, identity), "kind": item.get("kind"),
               **{k + "_ref": ref(k) for k in IDENTITIES},
               **{k: number(k) for k in NUMBERS if not k.startswith("operational_")},
               "unit": item.get("unit") if item.get("unit") in UNITS else None,
               "cost_basis": item.get("cost_basis"),
               "operational_cost_evidence_only": opening,
               "operational_unit_cost": number("operational_unit_cost") if opening else None,
               "operational_inventory_value": number("operational_inventory_value") if opening else None,
               "operational_currency": "SAR" if opening else None,
               "availability_issue_count": len(issues)}
        validate_rows([row])
        result.append(row)
    result.sort(key=lambda row: row["row_ref"])
    pages = [result[i:i + PAGE_SIZE] for i in range(0, len(result), PAGE_SIZE)]
    for rows in pages:
        preparation_checkpoint()
        validate_rows(rows)
    missing_cost = sum(row["unit_cost"] is None or row["inventory_value"] is None for row in result)
    missing_availability = sum(row["available"] is None or row["held"] is None
                               or row["reserved"] is None for row in result)
    meta = {"observed_at": observed, "count": len(result), "page_count": len(pages),
            "warning_count": len(source["warnings"]), "unknown_cost_count": missing_cost,
            "unknown_availability_count": missing_availability}
    return meta, pages


def page_count(meta):
    if (not isinstance(meta, dict) or not valid_generation(meta.get("generation"))
            or type(meta.get("page_count")) is not int or not 0 <= meta["page_count"] <= (MAX_ROWS + PAGE_SIZE - 1) // PAGE_SIZE):
        return None
    return meta["page_count"]


async def cleanup_generation(db, owner, meta, ready_generation):
    # Only delete known, bounded derived page IDs, never scan a source collection.
    count = page_count(meta)
    if count is None or meta["generation"] == ready_generation:
        return
    import pymongo
    for start in range(0, count, 16):
        ids = [page_key(owner, meta["generation"], i) for i in range(start, min(count, start + 16))]
        with pymongo.timeout(3):
            await db[PAGES].delete_many({"_id": {"$in": ids}, "owner_id": owner,
                                         "generation": meta["generation"]})
        await asyncio.sleep(0)


async def source_projection(db, owner, *, include_commercial_age=False):
    from operational_inventory_projection import projection
    # A single budget covers all source collections and receipt chunks in the
    # native read-only transaction. Do not materialize a large cursor to find
    # out after the fact that the source exceeded its admission budget.
    from bson import BSON
    from operational_financial_activity_runtime import prepare_in_thread
    remaining = reads.MAX_BYTES

    class Cursor:
        def __init__(self, cursor):
            self.cursor = cursor.batch_size(16)

        async def to_list(self, length):
            nonlocal remaining
            rows = []
            try:
                while len(rows) < length:
                    page = await self.cursor.to_list(length=min(16, length - len(rows)))
                    if not page:
                        break
                    size = await prepare_in_thread(lambda: sum(len(BSON.encode(row)) for row in page))
                    if size > remaining:
                        reads.fail("inventory_source_capacity", 503)
                    remaining -= size
                    rows.extend(page)
                return rows
            finally:
                await self.cursor.close()

    if include_commercial_age:
        return await projection(db, owner, cursor_wrapper=Cursor, include_commercial_age=True)
    return await projection(db, owner, cursor_wrapper=Cursor)


async def build_once(db):
    from operational_finance_read_model import (claim, configured_identity, live_claim,
                                                  limited_build, resource_sample)
    from operational_financial_activity_runtime import prepare_in_thread
    import pymongo
    if not enabled():
        return "disabled"
    identity = configured_identity()
    owner = await reads.authorize(db, identity, deadline=time.monotonic() + 5)
    release = reads.release_identity()
    token = uuid.uuid4().hex
    with pymongo.timeout(5):
        if not await claim(db, owner, None, token, collection=COLLECTION, interval=INTERVAL):
            return "busy"
    try:
        started = time.monotonic()
        prior = await reads.bounded_read(db[COLLECTION], live_claim(owner, token),
             {"ready": 1, "staging": 1, "retired": 1}, deadline=time.monotonic() + 5)
        if prior is None:
            return "claim_lost"
        ready = prior.get("ready") or {}
        resource_sample()
        # Remove only disposable pages from recorded previous attempts.
        for key in ("staging", "retired"):
            await cleanup_generation(db, owner, prior.get(key), ready.get("generation"))
        commercial_enabled = (os.environ.get("AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED") == "1"
                              and owner == os.environ.get("AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID"))
        ages, stock_identities = {}, {}
        async def prepare():
            source = (await source_projection(db, owner, include_commercial_age=True)
                      if commercial_enabled else await source_projection(db, owner))
            ages.update(source.pop("_commercial_age_by_product", {}))
            stock_identities.update(source.pop("_commercial_stock_identity_map", {}))
            return await prepare_in_thread(project_native, owner, source)
        (meta, pages), metrics = await limited_build(prepare)
        meta["generation"] = token
        meta["release_id"] = release["release_id"]
        with pymongo.timeout(5):
            staged = await db[COLLECTION].update_one(live_claim(owner, token), {"$set": {
                "staging": {"generation": token, "page_count": len(pages)},
                "staged_pages": 0}, "$unset": {"retired": ""}})
        if staged.matched_count != 1:
            return "claim_lost"
        from pymongo import ReplaceOne
        for start in range(0, len(pages), 8):
            resource_sample()
            if not enabled():
                reads.fail("inventory_disabled", 403)
            if not await reads.bounded_read(db[COLLECTION], live_claim(owner, token),
                                            {"_id": 1}, deadline=time.monotonic() + 3):
                return "claim_lost"
            batch = [ReplaceOne({"_id": page_key(owner, token, i), "owner_id": owner},
                                {"_id": page_key(owner, token, i), "owner_id": owner,
                                 "generation": token, "index": i, "rows": pages[i],
                                 "content_sha256": checksum(pages[i])}, upsert=True)
                     for i in range(start, min(start + 8, len(pages)))]
            with pymongo.timeout(5):
                await db[PAGES].bulk_write(batch, ordered=True)
                marked = await db[COLLECTION].update_one(live_claim(owner, token),
                    {"$set": {"staged_pages": min(start + 8, len(pages))}})
            if marked.matched_count != 1:
                return "claim_lost"
            await asyncio.sleep(0)
        if not enabled():
            reads.fail("inventory_disabled", 403)
        await reads.authorize(db, identity, deadline=time.monotonic() + 5)
        if reads.release_identity() != release:
            reads.fail("release_unverified", 503)
        metrics["build_duration_ms"] = round((time.monotonic() - started) * 1000)
        # Only the generation pointer publishes. Interrupted staging is never read.
        with pymongo.timeout(5):
            changed = await db[COLLECTION].update_one({**live_claim(owner, token),
                     "staged_pages": len(pages), "staging.generation": token}, [{"$set": {
                "schema": SCHEMA, "ready": {"$literal": meta}, "updated_at": "$$NOW",
                "update_state": "ready", "lease_until": "$$NOW", "last_error_code": None,
                "build_metrics": {"$literal": metrics},
                "retired": {"$literal": {"generation": ready.get("generation"), "page_count": ready.get("page_count")}},
            }}, {"$unset": ["build_token", "staging", "staged_pages"]}])
        if changed.matched_count == 1:
            # Reuse completed in-memory pages only; never delay or fail native stock on optional advice.
            if (os.environ.get("AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED") == "1"
                    and owner == os.environ.get("AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID")):
                try:
                    from .finance_projection import alias
                    from order_engine.whatsapp_product_inventory_projection import publish_native_catalog_stock
                    await asyncio.wait_for(publish_native_catalog_stock(
                        db, owner=owner, identities=stock_identities, meta=meta, pages=pages,
                        alias=alias, ages=ages, now=datetime.now(timezone.utc)), timeout=1.5)
                except Exception:
                    pass
            return "updated"
        return "claim_lost"
    except Exception as exc:
        code = exc.detail.get("code") if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else None
        if not isinstance(code, str) or not re.fullmatch(r"finance_mcp_(?:inventory_[a-z_]+|resource_[a-z_]+|cpu_budget_exceeded|read_timeout|release_unverified)", code):
            code = "finance_mcp_inventory_build_failed"
        with pymongo.timeout(5):
            await db[COLLECTION].update_one(live_claim(owner, token), [{"$set": {
                "update_state": "failed", "last_error_code": {"$literal": code},
                "failed_at": "$$NOW", "lease_until": "$$NOW"}}, {"$unset": "build_token"}])
        return "failed"


async def read_ready(db, principal, arguments):
    if not enabled():
        reads.fail("inventory_disabled", 403)
    async with asyncio.timeout(reads.MAX_SECONDS):
        deadline = time.monotonic() + reads.MAX_SECONDS
        owner = await reads.authorize(db, principal, deadline=deadline)
        release = reads.release_identity()
        query = {"_id": owner, "owner_id": owner}
        columns = {"schema": 1, "ready": 1, "update_state": 1, "updated_at": 1,
                   "attempted_at": 1, "failed_at": 1, "last_error_code": 1,
                   "retry_after": 1, "lease_until": 1, "staged_pages": 1, "build_metrics": 1}
        row = await reads.bounded_read(db[COLLECTION], query, columns, deadline=deadline) or {}
        meta = row.get("ready") or {}
        generation = meta.get("generation")
        complete = (row.get("schema") == SCHEMA and valid_generation(generation)
                    and meta.get("release_id") == release["release_id"])
        count = None
        age = None
        observed = None
        if complete:
            count = meta.get("count")
            if (type(count) is not int or not 0 <= count <= MAX_ROWS
                    or page_count(meta) != (count + PAGE_SIZE - 1) // PAGE_SIZE
                    or any(type(meta.get(k)) is not int or meta[k] < 0
                           for k in ("warning_count", "unknown_cost_count", "unknown_availability_count"))
                    or any(meta[k] > count for k in ("unknown_cost_count", "unknown_availability_count"))):
                reads.fail("inventory_snapshot_invalid", 503)
            observed = stamp(meta.get("observed_at"))
            age = (datetime.now(timezone.utc) - observed).total_seconds()
            if age < 0:
                reads.fail("inventory_snapshot_invalid", 503)
        fresh = complete and age <= MAX_AGE
        section = arguments.get("section", "status")
        if section != "product_evidence" and any(key in arguments for key in ("sku", "product_id", "variant_id")):
            reads.fail("inventory_evidence_section_required", 422)
        expected = arguments.get("expected_generation")
        if expected is not None and expected != generation:
            reads.fail("inventory_generation_changed")
        if section in {"items", "product_evidence"} and expected is None:
            reads.fail("inventory_generation_required", 422)
        state = row.get("update_state")
        state = state if state in {"building", "ready", "failed"} else "pending"
        def timestamp(k):
            value = row.get(k)
            return value.replace(tzinfo=timezone.utc).isoformat() if isinstance(value, datetime) else None
        error = row.get("last_error_code")
        if not isinstance(error, str) or not re.fullmatch(r"finance_mcp_(?:inventory_[a-z_]+|resource_[a-z_]+|cpu_budget_exceeded|read_timeout|release_unverified)", error):
            error = None
        result = {"read_only": True, "source": "native_physical_inventory",
                  "snapshot_generation": generation if complete else None,
                  "snapshot_complete": fresh, "observation_complete": complete, "within_observation_age_limit": fresh,
                  "observed_at": observed.isoformat() if observed else None,
                  "observation_age_seconds": int(age) if age is not None else None,
                  "maximum_observation_age_seconds": MAX_AGE,
                  "source_current": None, "financial_revision": None,
                  "source_consistency": "native_read_only_mongo_snapshot",
                  "automatic_updates_enabled": True, "minimum_build_interval_seconds": INTERVAL,
                  "update_state": "stale" if complete and not fresh and state == "ready" else state,
                  "last_error_code": error, "updated_at": timestamp("updated_at"),
                  "attempted_at": timestamp("attempted_at"), "failed_at": timestamp("failed_at"),
                  "retry_after": timestamp("retry_after"),
                  "total_records": count, "warning_count": meta.get("warning_count") if complete else None,
                  "unknown_cost_count": meta.get("unknown_cost_count") if complete else None,
                  "unknown_availability_count": meta.get("unknown_availability_count") if complete else None,
                  "data_complete": not any(meta[k] for k in ("warning_count", "unknown_cost_count", "unknown_availability_count")) if fresh else None,
                  "release": release,
                  "build_metrics": {k: v for k, v in (row.get("build_metrics") or {}).items()
                                    if k in {"build_duration_ms", "build_cpu_ms", "sampled_peak_rss_growth_bytes"}
                                    and type(v) is int and v >= 0}}
        if section == "items":
            if not fresh:
                reads.fail("inventory_snapshot_not_ready")
            offset, limit = arguments.get("offset", 0), arguments.get("limit", 25)
            if offset > count:
                reads.fail("offset_out_of_range", 422)
            end, records = min(count, offset + limit), []
            for index in range(offset // PAGE_SIZE, (end + PAGE_SIZE - 1) // PAGE_SIZE) if end > offset else ():
                page = await reads.bounded_read(db[PAGES], {"_id": page_key(owner, generation, index),
                    "owner_id": owner, "generation": generation, "index": index},
                    {"rows": 1, "content_sha256": 1}, deadline=deadline)
                if not page:
                    reads.fail("inventory_snapshot_invalid", 503)
                rows = page.get("rows")
                validate_rows(rows)
                if (len(rows) != min(PAGE_SIZE, count - index * PAGE_SIZE)
                        or checksum(rows) != page.get("content_sha256")):
                    reads.fail("inventory_snapshot_invalid", 503)
                records.extend(rows[max(0, offset - index * PAGE_SIZE):min(PAGE_SIZE, end - index * PAGE_SIZE)])
            if len(records) != end - offset:
                reads.fail("inventory_snapshot_invalid", 503)
            result.update(section=section, records=records, offset=offset,
                          next_offset=end if end < count else None)
        elif section == "product_evidence":
            if not fresh:
                reads.fail("inventory_snapshot_not_ready")
            from .inventory_evidence_read import inspect_product
            evidence = await inspect_product(db, owner, arguments, status=result, deadline=deadline, release=release)
            result.update(section=section, evidence=evidence, complete=False,
                          data_complete=False, physical_inventory_complete=False)
        authorized_after = await reads.authorize(db, principal, deadline=deadline)
        if section == "product_evidence" and authorized_after != owner:
            reads.fail("owner_binding_invalid", 403)
        after = await reads.bounded_read(db[COLLECTION], query, {"schema": 1, "ready": 1}, deadline=deadline) or {}
        if after.get("schema") != row.get("schema") or after.get("ready") != row.get("ready"):
            reads.fail("inventory_generation_changed")
        if section == "product_evidence":
            if reads.release_identity() != release:
                reads.fail("release_changed", 409)
            if time.monotonic() >= deadline:
                reads.fail("read_timeout", 503)
            close_age = (datetime.now(timezone.utc) - observed).total_seconds()
            if not 0 <= close_age <= MAX_AGE:
                reads.fail("inventory_observation_expired", 409)
        if len(json.dumps(result, ensure_ascii=True, allow_nan=False).encode()) > 1024 * 1024:
            reads.fail("response_capacity", 503)
        return result
