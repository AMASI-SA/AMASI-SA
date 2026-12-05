"""Revision-fenced, disposable financial evidence pages.

Only the background producer writes these two derived collections. MCP never
hydrates source archives, schedules work, or modifies an original record.
Checkpoint and generation pointers survive worker restarts; incomplete or
outdated generations are never served as complete financial evidence.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import itertools
import json
import os
import re
import time
import uuid

from bson import BSON
from fastapi import HTTPException
import pymongo
from pymongo import UpdateOne, DeleteOne
from pymongo.errors import BulkWriteError, DuplicateKeyError

from operational_balance_archive import (
    ArchiveError, MARKER, SNAPSHOT, SNAPSHOT_FIELDS, SNAPSHOT_MARK,
)
from operational_state_pages import PAGED, VALUE_MARK, storage_fields
from operational_financial_activity_runtime import prepare_in_thread
from . import finance_read as reads
from . import finance_archive_batches as batches
from . import finance_order_pages as order_pages
from .finance_projection import SECTIONS, FEE_CHILD_SECTIONS, project_record

COLLECTION = "operational_finance_evidence_models_v1"
PAGES = "operational_finance_evidence_pages_v1"
SCHEMA = "financial-evidence-pages-v1"
NAMES = tuple(SECTIONS)
PAGE_SIZE = batches.PAGE_ROWS
INTERVAL = 5
# Per-claim limits, in addition to the existing CPU/RSS admission budget.
MAX_SLICES_PER_CLAIM = 4
BURST_SOFT_SECONDS = 8
GEN = re.compile(r"[a-f0-9]{32}")
STATS = ("private_fields_omitted", "unsupported_fields_omitted", "redacted_values")
MAX_SECTION_PAGES = (reads.MAX_ROWS + PAGE_SIZE - 1) // PAGE_SIZE


def enabled():
    return reads.enabled() and os.environ.get("MEZAN_FINANCE_EVIDENCE_READ_MODEL_ENABLED", "").lower() == "true"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                      allow_nan=False).encode()).hexdigest()


def key(owner, generation, section, ordinal):
    return digest([owner, generation, section, ordinal])


def get_path(value, parts):
    for part in parts:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


async def source_revision(db, owner, deadline):
    row = await reads.bounded_read(db[reads.STATES], {"_id": owner, "owner_id": owner},
                                  {"revision": 1}, deadline=deadline)
    if row is None:
        reads.fail("state_missing", 404)
    revision = row.get("revision")
    if type(revision) is not int or revision < 0:
        reads.fail("state_invalid", 503)
    return revision


async def fence(db, identity, owner, revision, release, deadline):
    if (not enabled() or await reads.authorize(db, identity, deadline=deadline) != owner):
        reads.fail("evidence_disabled", 403)
    if await source_revision(db, owner, deadline) != revision:
        reads.fail("revision_changed")
    if reads.release_identity()["release_id"] != release["release_id"]:
        reads.fail("release_unverified", 503)


def inline_batch(owner, name, value, offset, *, native_visit=False):
    if value in (VALUE_MARK, SNAPSHOT_MARK):
        raise ArchiveError("unresolved storage marker")
    if not isinstance(value, (list, dict)):
        if offset != 0:
            raise ArchiveError("invalid inline checkpoint")
        return {"present": value is not None, "readable_shape": False, "records": [],
                "done": True, "next_offset": 0, "cursor": None, "projection": {}}
    size = len(value)
    if size > reads.MAX_ROWS:
        reads.capacity_failure("section_rows", size, reads.MAX_ROWS)
    if not 0 <= offset <= size:
        raise ArchiveError("invalid inline checkpoint")
    if isinstance(value, list):
        part = [(str(i), value[i]) for i in range(offset, min(size, offset + PAGE_SIZE))]
    else:
        part = list(itertools.islice(value.items(), offset, offset + PAGE_SIZE))
    projected, stats = batches.project_rows(owner, name, part, array=isinstance(value, list),
                                            offset=offset)
    end = offset + len(projected)
    result = {"present": True, "readable_shape": True, "records": projected, "done": end == size,
              "next_offset": end, "cursor": None, "projection": stats, "ordering": "native_storage_order"}
    if name == "movements" and part:
        from .finance_report_fragments import build
        result["report_fragment"] = build(owner, part, offset)
    if name in order_pages.SECTIONS and part:
        result["report_order_refs"] = order_pages.order_refs(owner, name, part)
        if native_visit:
            result["_native_pairs"] = part
    return result


async def source_batch(db, owner, revision, staging, deadline, *, native_visit=False):
    name = NAMES[staging["section_index"]]
    path = SECTIONS[name]
    root_path = ".".join(path[:2] if path[0] == "engine" else path[:1])
    nested = path[2:] if path[0] == "engine" else path[1:]
    query = {"_id": owner, "owner_id": owner, "revision": revision}
    header = await reads.bounded_read(db[reads.STATES], query,
        {"owner_id": 1, "revision": 1, PAGED: 1, SNAPSHOT + ".version": 1,
         SNAPSHOT + ".paged_operational_state": 1, SNAPSHOT + ".fields": 1,
         MARKER + ".version": 1, "status": 1, "started_at": 1, "engine.as_of": 1},
        deadline=deadline)
    if header is None:
        reads.fail("revision_changed")
    fields = storage_fields(owner, header)
    offset, cursor = staging["offset"], staging.get("cursor")
    packet = header.get(SNAPSHOT)
    packed_fields = packet.get("fields", []) if isinstance(packet, dict) else []
    if root_path in fields:
        selected = await reads.bounded_read(db[reads.STATES], query, {root_path: 1}, deadline=deadline)
        if selected is None or get_path(selected, root_path.split(".")) != VALUE_MARK:
            raise ArchiveError("missing native storage marker")
        result = await batches.read_paged_batch(db, owner, root_path, fields[root_path], name,
                     deadline=deadline, offset=offset, cursor=cursor, nested=nested, report_inputs=name == "movements" or name in order_pages.SECTIONS, native_visit=native_visit)
    elif name == "reconciliation_audit" and MARKER in header:
        selected = await reads.bounded_read(db[reads.STATES], query,
            {"owner_id": 1, MARKER: 1, "engine.audit": 1}, deadline=deadline)
        if selected is None:
            reads.fail("revision_changed")
        result = await batches.read_legacy_audit_batch(db, owner, selected, deadline=deadline, offset=offset)
    elif path[0] == "engine" and path[1] in packed_fields:
        columns = {"owner_id": 1, SNAPSHOT: 1, **{"engine." + field: 1 for field in SNAPSHOT_FIELDS}}
        selected = await reads.bounded_read(db[reads.STATES], query, columns, deadline=deadline)
        if selected is None:
            reads.fail("revision_changed")
        result = await batches.read_packed_batch(owner, selected, path[1], name,
                    offset=offset, cursor=cursor, verified_index=staging.get("packet_index"), nested=nested,
                    report_inputs=name == "movements" or name in order_pages.SECTIONS, native_visit=native_visit)
    else:
        inline_path = ".".join(path)
        selected = await reads.bounded_read(db[reads.STATES], query, {inline_path: 1}, deadline=deadline)
        if selected is None:
            reads.fail("revision_changed")
        if cursor is not None:
            raise ArchiveError("invalid native inline checkpoint")
        value = get_path(selected, root_path.split("."))
        if value in (VALUE_MARK, SNAPSHOT_MARK):
            raise ArchiveError("unresolved storage marker")
        result = await prepare_in_thread(inline_batch, owner, name, get_path(value, nested), offset, native_visit=native_visit)
    metadata = await prepare_in_thread(project_record, owner,
        {"status": header.get("status"), "started_at": header.get("started_at"),
         "as_of": get_path(header, ("engine", "as_of"))},
        {"visited": 0, **{k: 0 for k in STATS}})
    return result, metadata


def valid_count(value):
    return type(value) is int and 0 <= value <= reads.MAX_ROWS


def valid_meta(meta, *, complete=False):
    if (not isinstance(meta, dict) or not isinstance(meta.get("generation"), str)
            or not GEN.fullmatch(meta["generation"]) or type(meta.get("revision")) is not int
            or meta["revision"] < 0 or not re.fullmatch(r"rg5-[a-f0-9]{64}", str(meta.get("release_id")))
            or not isinstance(meta.get("sections"), list) or len(meta["sections"]) > len(NAMES)):
        return False
    if complete and len(meta["sections"]) != len(NAMES):
        return False
    for i, section in enumerate(meta["sections"]):
        if (not isinstance(section, dict) or set(section)!={"section","present","readable_shape","records","projection"}
                or section.get("section") != NAMES[i]
                or type(section.get("present")) is not bool or type(section.get("readable_shape")) is not bool
                or not valid_count(section.get("records"))
                or not isinstance(section.get("projection"), dict)
                or set(section["projection"]) != set(STATS)
                or any(type(v) is not int or v < 0 for v in section["projection"].values())
                or not section["readable_shape"] and section["records"] != 0):
            return False
    return True


def valid_staging(meta):
    return (valid_meta(meta) and type(meta.get("section_index")) is int
            and meta["section_index"] == len(meta["sections"]) < len(NAMES)
            and valid_count(meta.get("offset")) and meta["offset"] % PAGE_SIZE == 0
            and isinstance(meta.get("stats"), dict) and set(meta["stats"]) == set(STATS)
            and all(type(v) is int and v >= 0 for v in meta["stats"].values())
            and (meta.get("cursor") is None or type(meta["cursor"]) is int and meta["cursor"] >= 0))


def retired(meta):
    """Record every possible staged page, including a reserved interrupted page."""
    if not valid_meta(meta):
        reads.fail("evidence_checkpoint_invalid", 503)
    counts = [(s["records"] + PAGE_SIZE - 1) // PAGE_SIZE for s in meta["sections"]]
    if "section_index" in meta:
        if not valid_staging(meta):
            reads.fail("evidence_checkpoint_invalid", 503)
        counts.append(min(MAX_SECTION_PAGES, meta["offset"] // PAGE_SIZE + 1))
    return {"generation": meta["generation"], "counts": counts, "section_index": 0, "page": 0}


async def cleanup_step(db, owner, entry, ready_generation):
    """At most eight exact derived pages per attempt; no source collection scans."""
    if (not isinstance(entry, dict) or not GEN.fullmatch(str(entry.get("generation")))
            or entry["generation"] == ready_generation or not isinstance(entry.get("counts"), list)
            or len(entry["counts"]) > len(NAMES)
            or any(type(n) is not int or not 0 <= n <= MAX_SECTION_PAGES for n in entry["counts"])
            or type(entry.get("section_index")) is not int or type(entry.get("page")) is not int
            or not 0 <= entry["section_index"] <= len(entry["counts"]) or entry["page"] < 0):
        reads.fail("evidence_checkpoint_invalid", 503)
    generation, counts = entry["generation"], entry["counts"]
    section, index = entry["section_index"], entry["page"]
    for _ in range(8):
        while section < len(counts) and index >= counts[section]:
            section, index = section + 1, 0
        if section == len(counts):
            return None
        page_id = key(owner, generation, NAMES[section], index)
        query = {"_id": page_id, "owner_id": owner, "generation": generation}
        page = await reads.bounded_read(db[PAGES], query, {"rows": 1}, deadline=time.monotonic()+4)
        if page and NAMES[section] == "movements":
            rows = page.get("rows")
            if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
                reads.fail("evidence_page_invalid", 503)
            deletions = []
            for row in rows:
                identity = row.get("erpnext_source_key")
                if not re.fullmatch(r"mezan:movement:v1:ref_[a-f0-9]{64}", str(identity)):
                    reads.fail("evidence_page_invalid", 503)
                deletions.append(DeleteOne({"_id": key(owner, generation, "movement_identity", identity),
                          "owner_id": owner, "generation": generation, "index": row["index"]}))
            if deletions:
                with pymongo.timeout(3):
                    await db[PAGES].bulk_write(deletions, ordered=True)
        with pymongo.timeout(3):
            await db[PAGES].delete_one(query)
        index += 1
        await asyncio.sleep(0)
    return {**entry, "section_index": section, "page": index}


async def finish_claim(db, owner, token, fields, unset=()):
    from operational_finance_read_model import live_claim
    with pymongo.timeout(5):
        result = await db[COLLECTION].update_one(live_claim(owner, token),
            {"$set": fields, "$currentDate": {"lease_until": True},
             "$unset": {"build_token": "", **{k: "" for k in unset}}})
    return result.matched_count == 1


def validate_projected(value, depth=0):
    from .finance_projection import NUMBERS, FLAGS, DATES, IDENTITIES, CONTAINERS, ENUM_KEYS, ENUM_VALUES, numeric
    if depth > 24:
        reads.fail("evidence_page_invalid", 503)
    if isinstance(value, list):
        for item in value:
            validate_projected(item, depth+1)
        return
    if not isinstance(value, dict):
        if value is None or type(value) is bool or isinstance(value, str) and numeric(value) is not None:
            return
        reads.fail("evidence_page_invalid", 503)
    for field, item in value.items():
        if field.endswith("_ref") and field[:-4] in IDENTITIES:
            if item is None or isinstance(item,str) and re.fullmatch(r"ref_[a-f0-9]{64}",item):
                continue
        elif field in NUMBERS and isinstance(item,str) and numeric(item) is not None:
            continue
        elif field in FLAGS and (item is None or type(item) is bool):
            continue
        elif field in DATES:
            if item is None:
                continue
            if isinstance(item,str) and re.fullmatch(r"[0-9T:+.Z-]{10,40}",item):
                try:
                    datetime.fromisoformat(item.replace("Z","+00:00"))
                    continue
                except ValueError:
                    pass
        elif field in ENUM_KEYS and (item is None or isinstance(item,str) and item in ENUM_VALUES):
            continue
        elif field in CONTAINERS:
            validate_projected(item,depth+1)
            continue
        reads.fail("evidence_page_invalid",503)


def validate_rows(section, rows, offset):
    for i, row in enumerate(rows):
        if not isinstance(row,dict):
            reads.fail("evidence_page_invalid",503)
        fields = {"value","index"} if "index" in row else {"value","key_ref"}
        if "nested_section" in row:
            if (section != "provider_fees" or "key_ref" not in row or row.get("value") is not None
                    or row["nested_section"] not in FEE_CHILD_SECTIONS.values()):
                reads.fail("evidence_page_invalid", 503)
            fields.add("nested_section")
        if section=="movements":
            fields |= {"erpnext_source_key","source_movement_id","source_reference_ref","source_record_sha256"}
        if set(row)!=fields or ("index" in row and (type(row["index"]) is not int or row["index"]!=offset+i)):
            reads.fail("evidence_page_invalid",503)
        if "key_ref" in row and not re.fullmatch(r"ref_[a-f0-9]{64}",str(row["key_ref"])):
            reads.fail("evidence_page_invalid",503)
        validate_projected(row["value"])
        if section=="movements":
            value=row["value"]
            if ("index" not in row or not isinstance(value,dict)
                    or row["erpnext_source_key"]!="mezan:movement:v1:"+str(value.get("id_ref"))
                    or not re.fullmatch(r"mezan:movement:v1:ref_[a-f0-9]{64}",str(row["erpnext_source_key"]))
                    or row["source_movement_id"] is not None and not re.fullmatch(
                        r"[a-f0-9]{64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",str(row["source_movement_id"]))
                    or row["source_reference_ref"] is not None and not re.fullmatch(r"ref_[a-f0-9]{64}",str(row["source_reference_ref"]))
                    or row["source_record_sha256"]!=digest(value)):
                reads.fail("evidence_page_invalid",503)


def advance_allocations(fragment, offset, previous):
    from decimal import DecimalException
    from .finance_report_fragments import UnsupportedFragment, reduce_slice

    if previous is False:
        return False
    try:
        return reduce_slice([fragment], offset=offset, previous=previous)
    except (UnsupportedFragment, DecimalException):
        # Evidence exports also cover movements outside the exact report subset.
        return False


async def stage_page(db, owner, staging, name, rows, report_fragment=None, *, order_refs=None):
    generation, offset = staging["generation"], staging["offset"]
    await prepare_in_thread(validate_rows,name,rows,offset)
    document = {"_id": key(owner, generation, name, offset // PAGE_SIZE), "owner_id": owner,
                "generation": generation, "section": name, "offset": offset,
                "rows": rows, "content_sha256": digest(rows)}
    match_fields = ["_id", "owner_id", "generation", "content_sha256"]
    if name in order_pages.SECTIONS:
        order_pages.check_refs(order_refs, len(rows))
        cursor = staging.get("cursor")
        document.update(report_order_refs=order_refs, report_order_cursor=cursor,
                        report_order_digest=digest([document["_id"], cursor, order_refs]))
        match_fields.append("report_order_digest")
    if name == "movements":
        from .finance_report_fragments import valid
        if not valid(report_fragment, offset, len(rows)):
            reads.fail("report_fragment_invalid", 503)
        document["report_fragment"] = report_fragment
        document["report_fragment_sha256"] = digest(report_fragment)
        match_fields.append("report_fragment_sha256")
        if "final_allocations" in staging:
            final_allocations = staging["final_allocations"]
            document["final_allocations"] = final_allocations
            document["final_allocations_sha256"] = digest(final_allocations)
            match_fields.append("final_allocations_sha256")
    elif report_fragment is not None:
        reads.fail("report_fragment_invalid", 503)
    # Exact content replay is idempotent; conflicting retries are rejected.
    # The preparatory fragment is internal; MCP projects only rows/checksum.
    with pymongo.timeout(5):
        await db[PAGES].update_one({k: document[k] for k in match_fields},
                                   {"$setOnInsert": document}, upsert=True)
    if name == "movements":
        markers = []
        for row in rows:
            identity = row["erpnext_source_key"]
            marker = {"_id": key(owner, generation, "movement_identity", identity),
                      "owner_id": owner, "generation": generation, "index": row["index"]}
            # A duplicate _id with a different ordinal fails even across pages;
            # the same page retry remains an exact no-op.
            markers.append(UpdateOne(marker, {"$setOnInsert": marker}, upsert=True))
        try:
            if markers:
                with pymongo.timeout(5):
                    await db[PAGES].bulk_write(markers, ordered=True)
        except (DuplicateKeyError, BulkWriteError) as exc:
            if isinstance(exc, BulkWriteError):
                errors = exc.details.get("writeErrors", [])
                if not errors or any(entry.get("code") != 11000 for entry in errors):
                    raise
            reads.fail("movement_identity_invalid", 503)


async def build_once(db, *, max_slices=1):
    if type(max_slices) is not int or not 1 <= max_slices <= MAX_SLICES_PER_CLAIM:
        raise ValueError("invalid evidence slice budget")
    from operational_finance_read_model import claim, configured_identity, live_claim, limited_build, resource_sample
    if not enabled():
        return "disabled"
    identity = configured_identity()
    owner = await reads.authorize(db, identity, deadline=time.monotonic()+5)
    release = reads.release_identity()
    revision = await source_revision(db, owner, time.monotonic()+5)
    prior = await reads.bounded_read(db[COLLECTION], {"_id":owner,"owner_id":owner},
          {"schema":1,"ready":1,"retired":1,"staging":1},deadline=time.monotonic()+5)
    if (prior and prior.get("schema")==SCHEMA and not prior.get("retired") and not prior.get("staging")
            and valid_meta(prior.get("ready"),complete=True)
            and prior["ready"]["revision"]==revision and prior["ready"]["release_id"]==release["release_id"]):
        return "current"
    token = uuid.uuid4().hex
    with pymongo.timeout(5):
        if not await claim(db, owner, revision, token, collection=COLLECTION, interval=INTERVAL):
            return "busy"
    try:
        resource_sample()
        row = await reads.bounded_read(db[COLLECTION], live_claim(owner, token), deadline=time.monotonic()+5)
        if row is None:
            return "claim_lost"
        ready, staging, old = row.get("ready"), row.get("staging"), row.get("retired")
        if ready is not None and not valid_meta(ready, complete=True):
            reads.fail("evidence_checkpoint_invalid", 503)
        if staging is not None and not valid_staging(staging):
            reads.fail("evidence_checkpoint_invalid", 503)
        if old is not None:
            left = await cleanup_step(db, owner, old, (ready or {}).get("generation"))
            await finish_claim(db, owner, token, {"retired": left, "update_state": "pending"})
            return "cleanup"
        current = ready and ready["revision"] == revision and ready["release_id"] == release["release_id"]
        if current:
            await finish_claim(db, owner, token, {"update_state": "ready"})
            return "current"
        if staging is not None and (staging["revision"], staging["release_id"]) != (revision, release["release_id"]):
            await finish_claim(db, owner, token, {"retired": retired(staging), "update_state": "pending"}, ("staging",))
            return "revision_restarted"
        if staging is None:
            await order_pages.ensure_index(db[PAGES])
            staging = {"generation": uuid.uuid4().hex, "revision": revision,
                       "release_id": release["release_id"], "sections": [], "section_index": 0,
                       "offset": 0, "cursor": None, "stats": {k: 0 for k in STATS}}
            with pymongo.timeout(5):
                saved = await db[COLLECTION].update_one(live_claim(owner, token), {"$set": {"staging": staging}})
            if saved.matched_count != 1:
                return "claim_lost"
        async def advance():
            # One cooperative CPU/RSS budget covers the whole claim, not each
            # slice independently. Durable checkpoint after every sealed page.
            from operational_financial_activity_runtime import preparation_checkpoint
            current_stage = staging
            totals = {"native_pages_read": 0, "native_wire_bytes": 0, "native_decoded_bytes": 0,
                      "slices_completed": 0, "records_processed": 0}
            started = time.monotonic()
            for _ in range(max_slices):
                preparation_checkpoint()
                name = NAMES[current_stage["section_index"]]
                part, metadata = await source_batch(db, owner, revision, current_stage,
                                                     time.monotonic()+reads.MAX_SECONDS)
                count, rows = part["next_offset"], part["records"]
                if not valid_count(count):
                    reads.capacity_failure("section_rows", count, reads.MAX_ROWS)
                if (not isinstance(rows, list) or len(rows) > PAGE_SIZE
                        or count != current_stage["offset"] + len(rows)
                        or not part["done"] and len(rows) != PAGE_SIZE):
                    reads.fail("evidence_page_invalid", 503)
                await fence(db, identity, owner, revision, release, time.monotonic()+5)
                if not await reads.bounded_read(db[COLLECTION], live_claim(owner, token),
                                                {"_id": 1}, deadline=time.monotonic()+3):
                    return "claim_lost", None, totals
                allocations = None
                page_stage = current_stage
                if name == "movements" and rows:
                    allocations = await prepare_in_thread(
                        advance_allocations, part.get("report_fragment"), current_stage["offset"],
                        current_stage.get("allocation_checkpoint"))
                    if part["done"]:
                        page_stage = {**current_stage, "final_allocations": allocations}
                if rows:
                    await stage_page(db, owner, page_stage, name, rows, part.get("report_fragment"),
                                     order_refs=part.get("report_order_refs"))
                stats = {k: current_stage["stats"][k] + part["projection"].get(k, 0) for k in STATS}
                updated = {**current_stage, "stats": stats, "offset": count, "cursor": part.get("cursor")}
                if allocations is not None:
                    if part["done"]:
                        updated.pop("allocation_checkpoint", None)
                    else:
                        updated["allocation_checkpoint"] = allocations
                if part.get("packet_index") is not None:
                    updated["packet_index"] = part["packet_index"]
                if part["done"]:
                    updated["sections"] = current_stage["sections"] + [{"section": name, "present": part["present"],
                        "readable_shape": part["readable_shape"], "records": count, "projection": stats}]
                    updated.update(section_index=current_stage["section_index"] + 1, offset=0,
                                   cursor=None, stats={k: 0 for k in STATS})
                await fence(db, identity, owner, revision, release, time.monotonic()+5)
                for k in ("native_pages_read", "native_wire_bytes", "native_decoded_bytes"):
                    n = part.get("metrics", {}).get(k, 0)
                    if type(n) is int and n >= 0:
                        totals[k] += n
                totals["slices_completed"] += 1
                totals["records_processed"] += len(rows)
                if updated["section_index"] == len(NAMES):
                    final = {k: updated[k] for k in ("generation", "revision", "release_id", "sections")}
                    final["order_page_schema"] = order_pages.SCHEMA
                    final["stored_metadata"] = metadata
                    return "updated", final, totals
                # No lease extension. If interrupted here, exact immutable
                # page replay and this persisted cursor prevent double counting.
                progress = {"staging": updated, "update_state": "building"}
                if name == "movements" and part["done"] and count:
                    # This sealed section is complete even while unrelated
                    # evidence sections (including audit history) are pending.
                    progress["movement_checkpoint"] = {
                        "generation": updated["generation"], "revision": revision,
                        "release_id": release["release_id"], "count": count,
                    }
                with pymongo.timeout(5):
                    saved = await db[COLLECTION].update_one(live_claim(owner, token),
                        {"$set": progress})
                if saved.matched_count != 1:
                    return "claim_lost", None, totals
                current_stage = updated
                if time.monotonic() - started >= BURST_SOFT_SECONDS:
                    break
                await asyncio.sleep(0)
            return "progress", current_stage, totals

        (outcome, value, totals), metrics = await limited_build(advance)
        if outcome == "claim_lost":
            return outcome
        metrics.update(totals)
        await fence(db, identity, owner, revision, release, time.monotonic()+5)
        if outcome == "updated":
            fields = {"schema": SCHEMA, "ready": value, "retired": retired(ready) if ready else None,
                      "update_state": "ready", "updated_at": datetime.now(timezone.utc),
                      "last_error_code": None, "build_metrics": metrics}
            return "updated" if await finish_claim(db, owner, token, fields, ("staging",)) else "claim_lost"
        fields = {"staging": value, "update_state": "pending", "build_metrics": metrics}
        return "progress" if await finish_claim(db, owner, token, fields) else "claim_lost"
    except Exception as exc:
        code = exc.detail.get("code") if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else None
        if isinstance(exc, ArchiveError):
            code = "operational_audit_archive_invalid"
        if not isinstance(code, str) or not re.fullmatch(r"finance_mcp_[a-z_]+|operational_audit_archive_invalid", code):
            code = "finance_mcp_evidence_build_failed"
        await finish_claim(db, owner, token, {"update_state": "failed", "last_error_code": code,
            "failed_at": datetime.now(timezone.utc), "last_capacity": reads.safe_capacity(exc.detail)
            if isinstance(exc, HTTPException) else None})
        return "failed"


def date_string(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc).isoformat() if value.tzinfo is None else value.isoformat()
    return None


async def ready_report_inputs(db, owner, revision, release_id, count, deadline):
    """Use a sealed movement section without waiting for audit exports."""
    if not enabled() or not count:
        return None
    row = await reads.bounded_read(db[COLLECTION], {"_id": owner, "owner_id": owner,
        "movement_checkpoint.revision": revision, "movement_checkpoint.release_id": release_id},
        {"movement_checkpoint": 1}, deadline=deadline)
    if row is None:
        return None
    checkpoint = row["movement_checkpoint"]
    generation = checkpoint.get("generation")
    if (not isinstance(generation, str) or not GEN.fullmatch(generation)
            or not valid_count(checkpoint.get("count")) or checkpoint["count"] != count):
        reads.fail("evidence_checkpoint_invalid", 503)
    last = (count - 1) // PAGE_SIZE
    page = await reads.bounded_read(db[PAGES], {
        "_id": key(owner, generation, "movements", last), "owner_id": owner,
        "generation": generation, "section": "movements", "offset": last * PAGE_SIZE},
        {"final_allocations": 1, "final_allocations_sha256": 1}, deadline=deadline)
    if not page or "final_allocations" not in page:
        return None
    def decode():
        from .finance_report_fragments import report_inputs, UnsupportedFragment
        checkpoint = page["final_allocations"]
        if digest(checkpoint) != page.get("final_allocations_sha256"):
            reads.fail("report_fragment_invalid", 503)
        if checkpoint is False:
            return None
        try:
            return report_inputs(owner, checkpoint, count)
        except UnsupportedFragment:
            reads.fail("report_fragment_invalid", 503)
    return await prepare_in_thread(decode)


async def read_ready(db, principal, name, arguments):
    """Consumer only: indexed exact lookups; revision and generation checked again."""
    async with asyncio.timeout(reads.MAX_SECONDS):
        deadline = time.monotonic()+reads.MAX_SECONDS
        owner = await reads.authorize(db, principal, deadline=deadline)
        release = reads.release_identity()
        revision = await source_revision(db, owner, deadline)
        if arguments.get("expected_revision", revision) != revision:
            reads.fail("revision_changed")
        query = {"_id": owner, "owner_id": owner}
        row = await reads.bounded_read(db[COLLECTION], query, {"ready": 1, "schema": 1, "updated_at": 1,
              "update_state": 1, "attempted_at": 1, "failed_at": 1, "last_error_code": 1, "last_capacity": 1,
              "retry_after": 1, "lease_until": 1, "build_metrics": 1, "staging.section_index": 1,
              "staging.offset": 1, "staging.revision": 1}, deadline=deadline) or {}
        ready = row.get("ready")
        if ready is not None and not valid_meta(ready, complete=True):
            reads.fail("evidence_checkpoint_invalid", 503)
        current = bool(row.get("schema") == SCHEMA and ready and
                       ready["revision"] == revision and ready["release_id"] == release["release_id"])
        error = row.get("last_error_code")
        state = row.get("update_state")
        if state not in {"pending", "building", "failed"}:
            state = "pending"
        lease = row.get("lease_until")
        if state == "building" and isinstance(lease, datetime) and lease.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
            state = "delayed"
        result = {"read_only": True, "revision": revision, "source_revision": revision,
                  "snapshot_revision": ready["revision"] if ready else None,
                  "snapshot_complete": current, "current_for_revision": current,
                  "revision_lag": revision-ready["revision"] if ready and ready["revision"] <= revision else None,
                  "update_state": "ready" if current else state, "updated_at": date_string(row.get("updated_at")),
                  "attempted_at": date_string(row.get("attempted_at")), "retry_after": date_string(row.get("retry_after")),
                  "failed_at": date_string(row.get("failed_at")),
                  "last_error_code": error if isinstance(error, str) and re.fullmatch(
                      r"finance_mcp_[a-z_]+|operational_audit_archive_invalid", error) else None,
                  "capacity_failure": reads.safe_capacity({"capacity": row.get("last_capacity")}),
                  "release": release, "source": reads.STATES, "archive_source": reads.PAGES,
                  "native_logical_state_verified": False,
                  "native_exported_sections_integrity_verified": current,
                  "balance_recalculated": False, "financial_coverage_complete": False,
                  "current_balances_tool": "mezan_finance_balances",
                  "coverage_gaps": ["inventory_requires_its_separate_native_read_boundary",
                                    "explicit_financial_field_projection_not_full_raw_export"],
                  "consistency": "committed_revision_and_generation_checked_before_and_after",
                  "ordering": "native_storage_order"}
        result["build_metrics"] = {k:v for k,v in (row.get("build_metrics") or {}).items()
            if k in {"build_duration_ms", "build_cpu_ms", "sampled_peak_rss_growth_bytes",
                     "native_pages_read", "native_wire_bytes", "native_decoded_bytes", "streaming_window_bytes",
                     "slices_completed", "records_processed"}
            and type(v) is int and v >= 0}
        if name == "mezan_finance_manifest":
            result["sections"] = ready["sections"] if current else []
            metadata=ready.get("stored_metadata") if current else None
            if current:
                if not isinstance(metadata,dict) or set(metadata)-{"status","started_at","as_of"}:
                    reads.fail("evidence_page_invalid",503)
                await prepare_in_thread(validate_projected,metadata)
            result["stored_metadata"] = metadata
        else:
            if not current:
                reads.fail("evidence_snapshot_not_current")
            section = arguments["section"]
            meta = ready["sections"][NAMES.index(section)]
            if not meta["present"]:
                reads.fail("section_not_stored", 404)
            if not meta["readable_shape"]:
                reads.fail("section_shape_unsupported", 503)
            total = meta["records"]
            offset, limit = arguments.get("offset",0), arguments.get("limit",25)
            if offset > total:
                reads.fail("offset_out_of_range",422)
            end, rows = min(total, offset+limit), []
            if end > offset:
                for index in range(offset//PAGE_SIZE, (end-1)//PAGE_SIZE+1):
                    page = await reads.bounded_read(db[PAGES], {"_id": key(owner, ready["generation"], section, index),
                        "owner_id": owner, "generation": ready["generation"], "section": section, "offset": index*PAGE_SIZE},
                        {"rows":1,"content_sha256":1}, deadline=deadline)
                    part = (page or {}).get("rows")
                    if (not isinstance(part,list) or len(part) != min(PAGE_SIZE,total-index*PAGE_SIZE)
                            or digest(part) != page.get("content_sha256")):
                        reads.fail("evidence_page_invalid",503)
                    await prepare_in_thread(validate_rows,section,part,index*PAGE_SIZE)
                    rows.extend(part[max(0,offset-index*PAGE_SIZE):min(PAGE_SIZE,end-index*PAGE_SIZE)])
            if len(rows) != end-offset:
                reads.fail("evidence_page_invalid",503)
            result.update(section=section,records=rows,total_records=total,offset=offset,
                          next_offset=end if end<total else None,page_complete=True,
                          section_complete=offset==0 and end==total,
                          projection={"schema":"financial_fields_v1","identifiers":"tenant_scoped_aliases",
                                      "scope":"complete_section",**meta["projection"]})
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 1024*1024:
            reads.fail("response_capacity",503)
        await fence(db, principal, owner, revision, release, deadline)
        after = await reads.bounded_read(db[COLLECTION], query, {"ready.generation":1}, deadline=deadline) or {}
        if (after.get("ready") or {}).get("generation") != (ready or {}).get("generation"):
            reads.fail("revision_changed")
        return result
