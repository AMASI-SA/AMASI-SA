#!/usr/bin/env python3
"""One-shot metadata-only diagnosis of the ORIGINAL finance MCP preflight.

Run from a trusted application checkout with the deployment environment.
No server import, collection scan, archive hydration, job trigger, write, or
provider call. Only aggregate sizes and counts leave the process. Never print
environment values, owner IDs, page references, or raw exceptions.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def classify(header, owner):
    from mezan_mcp import finance_read as reads
    from operational_balance_archive import ISSUES, SNAPSHOT
    from operational_state_pages import storage_fields

    fields = storage_fields(owner, header)
    report_fields = {k: v for k, v in fields.items()
                     if k not in {"requests", "audit", "engine.audit"}}
    # Fixed labels only. Unrecognized storage keys are never returned.
    groups = {
        "movements": {"movements"}, "openings": {"openings"},
        "obligations": {"engine.obligations"}, "facts": {"engine.facts"},
        "provider": {"engine.provider_reports", "engine.provider_fee_inputs"},
        "coverage_and_recovery": {"engine.automatic_source_coverage", "engine.recovery_proof_v1"},
    }
    grouped = {label: sum(report_fields[k]["size"] for k in keys if k in report_fields)
               for label, keys in groups.items()}
    grouped["other_report_inputs"] = sum(v["size"] for v in report_fields.values()) - sum(grouped.values())

    def size(key):
        value = (header.get(key) or {}).get("size")
        return value if type(value) is int and value >= 0 else None

    checks = [
        ("stored_bson_bytes", header["stored_bson_bytes"], reads.MAX_BYTES),
        ("paged_root_bytes", sum(r["size"] for r in fields.values()), reads.MAX_BYTES),
        ("paged_leaf_count", sum(r["leaves"] for r in fields.values()), reads.MAX_PAGES),
        ("packed_issues_bytes", size(ISSUES), reads.MAX_BYTES),
        ("packed_snapshot_bytes", size(SNAPSHOT), reads.MAX_BYTES),
        ("audit_manifest_pages", header["audit_manifest_pages"], reads.MAX_PAGES),
    ]
    if type(header.get("revision")) is not int or header["revision"] < 0:
        raise ValueError("invalid_revision")
    if any(value is not None and (type(value) is not int or value < 0)
           for _, value, _ in checks):
        raise ValueError("invalid_capacity_metadata")
    rows = [{"reason": key, "actual": value, "limit": limit,
             "exceeded": value > limit if value is not None else False}
            for key, value, limit in checks]
    return {
        "read_only": True,
        "source_revision": header["revision"],
        "original_preflight_checks": rows,
        "first_original_preflight_failure": next((row for row in rows if row["exceeded"]), None),
        "report_only_paged_root_bytes": sum(r["size"] for r in report_fields.values()),
        "report_paged_bytes_by_group": grouped,
        "report_only_paged_leaf_count": sum(r["leaves"] for r in report_fields.values()),
        "report_only_excluded_paged_bytes": sum(r["size"] for r in fields.values()) -
                                          sum(r["size"] for r in report_fields.values()),
        "hydration_capacity_measured": False,
        "raw_records_returned": False,
        "diagnosis_scope": "committed_storage_metadata_only",
    }


async def diagnose(db):
    import pymongo
    from mezan_mcp import finance_read as reads
    from operational_balance_archive import ISSUES, SNAPSHOT, MARKER
    from operational_state_pages import PAGED
    from operational_finance_read_model import configured_identity

    identity = configured_identity()
    owner = await reads.authorize(db, identity, deadline=time.monotonic() + 5)
    query = {"_id": owner, "owner_id": owner}
    pipeline = [
        {"$match": query},
        {"$limit": 1},
        {"$project": {"_id": 0, "owner_id": 1, "revision": 1, PAGED: 1,
                      SNAPSHOT + ".version": 1, SNAPSHOT + ".paged_operational_state": 1,
                      SNAPSHOT + ".size": 1, ISSUES + ".size": 1,
                      "stored_bson_bytes": {"$bsonSize": "$$ROOT"},
                      "audit_manifest_pages": {"$cond": [
                          {"$isArray": "$" + MARKER + ".pages"},
                          {"$size": "$" + MARKER + ".pages"}, 0]}}},
    ]
    with pymongo.timeout(5):
        result = await db[reads.STATES].aggregate(pipeline, maxTimeMS=4000).to_list(1)
    if not result:
        reads.fail("state_missing", 404)
    response = classify(result[0], owner)
    await reads.authorize(db, identity, deadline=time.monotonic() + 5)
    after = await reads.bounded_read(db[reads.STATES], query, {"revision": 1},
                                    deadline=time.monotonic() + 5)
    if not after or after.get("revision") != response["source_revision"]:
        reads.fail("revision_changed")
    return response


async def main():
    from dotenv import load_dotenv
    from motor.motor_asyncio import AsyncIOMotorClient

    load_dotenv(Path(__file__).resolve().parents[1] / "backend" / ".env")
    client = None
    try:
        client = AsyncIOMotorClient(os.environ["MONGO_URL"],
                                   serverSelectionTimeoutMS=3000, maxPoolSize=1)
        result = await diagnose(client[os.environ["DB_NAME"]])
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except Exception:
        print(json.dumps({"read_only": True, "error": "capacity_probe_unavailable"}))
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
