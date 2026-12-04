#!/usr/bin/env python3
"""Metadata-only capacity probe for a shell without the Mezan backend packages.

Uses only pymongo and python-dotenv in an isolated temporary interpreter.
No backend startup, source page hydration, scans, provider calls or writes.
Run only with the authorized Amasi production environment. Never print secrets,
owner identities, raw exceptions, source records or archive references.
"""
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta

PAGED = "paged_operational_state_v1"
SNAPSHOT = "packed_financial_snapshot_v1"
ISSUES = "packed_source_issues_v1"
MARKER = "engine_audit_archive"
STATES = "operational_balance_states_v1"
COPY = "operational_finance_read_models_v1"
HISTORY = {"requests", "audit", "engine.audit"}
MAX_BYTES = 32 * 1024 * 1024
MAX_PAGES = 256
REQUIRED = ("MONGO_URL", "DB_NAME", "MEZAN_MCP_FINANCE_OWNER_BINDING",
            "MEZAN_MCP_OAUTH_ISSUER", "MEZAN_CAPACITY_EXPECTED_REVISION",
            "MEZAN_CAPACITY_LIVE_ATTEMPT_AT")


class Stop(Exception):
    pass


def require(condition, code):
    if not condition:
        raise Stop(code)


def binding_from_env():
    raw = os.environ["MEZAN_MCP_FINANCE_OWNER_BINDING"]
    issuer = os.environ["MEZAN_MCP_OAUTH_ISSUER"].strip()
    # This is an owner-authorized administrative metadata probe, not the
    # application MCP endpoint. Never enable or modify its local feature flag.
    require(0 < len(raw) <= 4096, "owner_binding_invalid")
    try:
        b = json.loads(raw)
    except ValueError:
        raise Stop("owner_binding_invalid") from None
    require(isinstance(b, dict) and set(b) ==
            {"schema_version", "issuer", "subject", "tenant_id", "actor_id", "enabled"}
            and type(b["schema_version"]) is int and b["schema_version"] == 1
            and b["enabled"] is True
            and all(isinstance(b[k], str) and 1 <= len(b[k]) <= 512
                    for k in ("issuer", "subject", "tenant_id", "actor_id"))
            and b["actor_id"] == b["tenant_id"] and b["issuer"] == issuer,
            "owner_binding_invalid")
    return b


def verify_owner(db, b):
    # Same owner-bound service identity checks as finance_read.authorize.
    bid = hashlib.sha256(json.dumps([b["issuer"], b["subject"], b["tenant_id"]],
                         ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
    row = db.mezan_mcp_actor_bindings_v1.find_one({"_id": bid},
              {"issuer": 1, "subject": 1, "tenant_id": 1, "actor_id": 1,
               "enabled": 1, "finance_read_enabled": 1}, max_time_ms=2500)
    if row is not None:
        require(row.get("enabled") is True and row.get("finance_read_enabled") is True
                and all(row.get(k) == b[k] for k in ("issuer", "subject", "tenant_id", "actor_id")),
                "owner_binding_revoked")
    actor = db.users.find_one({"id": b["actor_id"]},
               {"_id": 0, "role": 1, "disabled": 1, "deleted_at": 1, "is_active": 1},
               max_time_ms=2500)
    require(actor and actor.get("role") == "owner" and not actor.get("disabled")
            and not actor.get("deleted_at") and actor.get("is_active") is not False,
            "owner_inactive")


def live_copy_witness(db, q):
    """Require the shell's DB to match recent authenticated MCP failure evidence.

    Compare the owner-bound revision and exact/latest attempt to the live
    MCP sample, not the development shell's feature switches. A later
    attempt is provisional evidence; the returned timestamp is checked
    against MCP again before using the result for release decisions.
    """
    expected = int(os.environ["MEZAN_CAPACITY_EXPECTED_REVISION"])
    sampled = datetime.fromisoformat(os.environ["MEZAN_CAPACITY_LIVE_ATTEMPT_AT"])
    require(sampled.tzinfo is not None, "live_witness_invalid")
    now = datetime.now(timezone.utc)
    require(now - timedelta(minutes=30) <= sampled <= now + timedelta(seconds=30),
            "live_witness_expired")
    header = db[STATES].find_one(q, {"_id": 0, "revision": 1}, max_time_ms=2500)
    require(header and type(header.get("revision")) is int
            and header["revision"] >= expected, "database_revision_mismatch")
    row = db[COPY].find_one(q, {"_id": 0, "attempted_revision": 1, "attempted_at": 1,
                          "failed_at": 1, "ready_revision": 1,
                          "update_state": 1, "last_error_code": 1}, max_time_ms=2500)
    require(row and row.get("update_state") == "failed"
            and row.get("last_error_code") == "finance_mcp_capacity_exceeded"
            and row.get("ready_revision") is None
            and row.get("attempted_revision") == header["revision"],
            "database_copy_status_mismatch")
    attempted = row.get("attempted_at")
    failed = row.get("failed_at")
    require(isinstance(attempted, datetime) and isinstance(failed, datetime),
            "database_copy_timestamp_missing")
    attempted = attempted.replace(tzinfo=timezone.utc) if attempted.tzinfo is None else attempted
    failed = failed.replace(tzinfo=timezone.utc) if failed.tzinfo is None else failed
    require(sampled <= attempted <= now + timedelta(seconds=30)
            and now - timedelta(minutes=5) <= attempted <= failed
            and failed <= now + timedelta(seconds=30),
            "database_copy_timestamp_mismatch")
    return {"revision": header["revision"], "attempted_at": attempted.isoformat(),
            "failed_at": failed.isoformat(),
            "matches_exact_live_sample": attempted == sampled and header["revision"] == expected}


def classify(header, owner):
    from bson import BSON
    fields = {}
    packet = header.get(SNAPSHOT) or {}
    if PAGED in header:
        meta = header[PAGED]
        require(packet == {"version": 2, "paged_operational_state": True}
                and isinstance(meta, dict) and set(meta) == {"version", "fields", "sha256"}
                and type(meta["version"]) is int and meta["version"] == 1
                and isinstance(meta["fields"], dict) and bool(meta["fields"]),
                "archive_manifest_invalid")
        fields = meta["fields"]
        for path, ref in fields.items():
            require(isinstance(path, str) and re.fullmatch(r"(?:engine\.)?[A-Za-z_][A-Za-z0-9_]*", path)
                    and isinstance(ref, dict) and set(ref) == {"id", "size", "leaves"}
                    and isinstance(ref["id"], str) and re.fullmatch(r"[0-9a-f]{64}", ref["id"])
                    and type(ref["size"]) is int and ref["size"] > 0
                    and type(ref["leaves"]) is int and 0 < ref["leaves"] <= ref["size"],
                    "archive_manifest_invalid")
        body = {"version": 1, "fields": {p: fields[p] for p in sorted(fields)}}
        require(meta["sha256"] == hashlib.sha256(BSON.encode({"owner_id": owner, **body})).hexdigest(),
                "archive_manifest_hash_invalid")
    else:
        require(not (packet.get("version") == 2 or "paged_operational_state" in packet),
                "archive_manifest_missing")

    def size(field):
        return (header.get(field) or {}).get("size")

    raw = [
        ("stored_bson_bytes", header["stored_bson_bytes"], MAX_BYTES),
        ("paged_root_bytes", sum(r["size"] for r in fields.values()), MAX_BYTES),
        ("paged_leaf_count", sum(r["leaves"] for r in fields.values()), MAX_PAGES),
        ("packed_issues_bytes", size(ISSUES), MAX_BYTES),
        ("packed_snapshot_bytes", size(SNAPSHOT), MAX_BYTES),
        ("audit_manifest_pages", header["audit_manifest_pages"], MAX_PAGES),
    ]
    require(type(header.get("revision")) is int and header["revision"] >= 0
            and all(n is None or type(n) is int and n >= 0 for _, n, _ in raw),
            "invalid_capacity_metadata")
    rows = [{"reason": k, "actual": n, "limit": limit,
             "exceeded": n is not None and n > limit} for k, n, limit in raw]
    report = {k: r for k, r in fields.items() if k not in HISTORY}
    return {
        "source_revision": header["revision"],
        "original_preflight_checks": rows,
        "first_original_preflight_failure": next((r for r in rows if r["exceeded"]), None),
        "report_only_paged_root_bytes": sum(r["size"] for r in report.values()),
        "report_only_paged_leaf_count": sum(r["leaves"] for r in report.values()),
        "report_only_excluded_paged_bytes": sum(r["size"] for k, r in fields.items() if k in HISTORY),
        "history_roots": {k: {"bytes": fields[k]["size"], "leaves": fields[k]["leaves"]}
                          for k in sorted(HISTORY.intersection(fields))},
        "hydration_capacity_measured": False,
        "raw_records_returned": False,
    }


def main():
    from dotenv import load_dotenv
    from pymongo import MongoClient, timeout
    from pymongo.errors import PyMongoError

    load_dotenv("/app/backend/.env", override=False)
    missing = [key for key in REQUIRED if not os.environ.get(key)]
    if missing:
        print(json.dumps({"read_only": True, "error": "runtime_configuration_missing",
                          "missing_variable_names": missing}))
        return 1

    client = None
    try:
        b = binding_from_env()
        owner = b["tenant_id"]
        client = MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000,
                             connectTimeoutMS=3000, maxPoolSize=1, appname="mezan-capacity-probe",
                             retryWrites=False)
        db = client[os.environ["DB_NAME"]]
        q = {"_id": owner, "owner_id": owner}
        with timeout(5):
            verify_owner(db, b)
            witness = live_copy_witness(db, q)
        with timeout(5):
            headers = list(db[STATES].aggregate([
                {"$match": q}, {"$limit": 1},
                {"$project": {"_id": 0, "revision": 1, PAGED: 1,
                              SNAPSHOT + ".version": 1,
                              SNAPSHOT + ".paged_operational_state": 1,
                              SNAPSHOT + ".size": 1, ISSUES + ".size": 1,
                              "stored_bson_bytes": {"$bsonSize": "$$ROOT"},
                              "audit_manifest_pages": {"$cond": [
                                  {"$isArray": "$" + MARKER + ".pages"},
                                  {"$size": "$" + MARKER + ".pages"}, 0]}}}
            ], maxTimeMS=4000))
        require(len(headers) == 1, "owner_finance_state_missing")
        require(headers[0].get("revision") == witness["revision"], "revision_changed_retry")
        result = classify(headers[0], owner)
        with timeout(5):
            verify_owner(db, b)
            after = db[STATES].find_one(q, {"_id": 0, "revision": 1}, max_time_ms=2500)
            require(after and after.get("revision") == result["source_revision"],
                    "revision_changed_retry")
        print(json.dumps({"read_only": True, "diagnosis_scope": "committed_storage_metadata_only",
                          "mcp_read_switch_changed": False,
                          "live_copy_witness": witness,
                          **result}, indent=2))
        return 0
    except Stop as exc:
        print(json.dumps({"read_only": True, "error": str(exc)}))
    except PyMongoError as exc:
        print(json.dumps({"read_only": True, "error": "database_read_unavailable",
                          "exception_type": type(exc).__name__}))
    except Exception:
        print(json.dumps({"read_only": True, "error": "capacity_probe_unavailable"}))
    finally:
        if client is not None:
            client.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
