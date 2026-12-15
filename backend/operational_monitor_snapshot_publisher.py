"""Unmounted, independent exception snapshot publisher.

Writes ONLY operational_accounting_monitor_*_v1 collections, never posts money,
refreshes balances, updates provider data or changes an existing journal path.

The scheduled source collector is NOT part of this module. It MUST independently
prove owner/merchant bindings, cutoff and actual committed effect inventory.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from operational_monitor_projection_integrity import (
    FIELDS, MAX_SNAPSHOT_ROWS, ROW_INTEGRITY_SCHEMA, row_digest,
)

SCHEMA = "operational-accounting-monitor-v1"
HEADERS = "operational_accounting_monitor_headers_v1"
ITEMS = "operational_accounting_monitor_items_v1"
VALID_CATEGORIES = frozenset((
    "orders", "order_payments", "returns", "refund_sources", "return_shipping",
    "suppliers", "supplier_payments", "inventory", "shipping", "drivers",
    "driver_receipts", "pos_receipts", "cash_receipts", "providers",
    "gateway_fees", "settlements", "commissions", "expenses", "advertising",
    "payroll", "custody", "bank_transfers", "taxes", "fx", "other",
))
VALID_STATUSES = frozenset((
    "not_posted", "posting_failed", "partial_posting", "awaiting_approval",
    "source_unavailable", "needs_review", "unmatched_receipt",
    "awaiting_account_source", "awaiting_execution", "pending_settlement",
))
HEX = re.compile(r"[a-f0-9]{64}\Z")
ISO = re.compile(r"\d{4}-\d{2}-\d{2}T[^\s]{6,40}\Z")
MAX_FINDINGS = MAX_SNAPSHOT_ROWS
MAX_FIELD = 180


class ProjectionConflict(RuntimeError):
    pass


def fingerprint(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


def normalize(proof, rows):
    """Validate a *completed producer read*, not original business eligibility."""
    if not isinstance(proof, dict) or not isinstance(rows, (list, tuple)) or len(rows) > MAX_FINDINGS:
        raise ValueError("monitor producer proof or batch invalid")
    owner, category = proof.get("owner_id"), proof.get("category")
    observed = proof.get("observed_at")
    if (not isinstance(owner, str) or not owner.strip() or len(owner) > 200
            or category not in VALID_CATEGORIES
            or not isinstance(observed, str) or not ISO.fullmatch(observed)
            or type(proof.get("source_complete")) is not bool
            or type(proof.get("effects_complete")) is not bool
            or type(proof.get("source_available")) is not bool
            or any(not isinstance(proof.get(key), str) or not HEX.fullmatch(proof[key])
                   for key in ("source_digest", "effects_digest"))):
        raise ValueError("monitor source and effect proof incomplete")
    if proof.get("source_available") is False:
        return {"owner_id": owner, "category": category, "skipped_unavailable": True}
    try:
        datetime.fromisoformat(observed.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("monitor source time invalid") from exc

    normalized = []
    unique = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("status") not in VALID_STATUSES:
            raise ValueError("monitor finding invalid")
        if row.get("owner_id") not in (None, owner):
            raise ValueError("monitor finding tenant mismatch")
        clean = {}
        for key in FIELDS:
            value = row.get(key)
            if value is None:
                continue
            if type(value) not in (str, int, float) or len(str(value)) > MAX_FIELD:
                raise ValueError("monitor output field invalid")
            clean[key] = str(value)
        if (not clean.get("reference") or not clean.get("source_id") or
                not clean.get("reason_code") or not clean.get("status")):
            raise ValueError("monitor finding missing identity or reason")
        key = tuple(clean.get(field) for field in (
            "source_id", "case_id", "refund_reference", "expected_effect",
            "reason_code", "status",
        ))
        if key in unique:
            raise ValueError("monitor finding duplicated")
        unique.add(key)
        normalized.append(clean)
    normalized.sort(key=lambda row: tuple(row.get(key, "") for key in (
        "business_date", "source_id", "case_id", "refund_reference",
        "expected_effect", "reason_code", "status",
    )))
    header = {
        "_id": fingerprint(["monitor-header", owner, category]),
        "owner_id": owner,
        "schema": SCHEMA,
        "category": category,
        "coverage": "complete" if proof["source_complete"] and proof["effects_complete"] else "partial",
        "count": len(normalized),
        "scanned_at": observed,
    }
    # Immutable monitoring rows need their own independently verifiable
    # content seal. The generation digest also incorporates private producer
    # source digests, which are intentionally not stored in the page header;
    # the row-content seal lets read-only consumers detect a changed saved
    # reason/amount without exposing or re-reading those source credentials.
    header["items_digest"] = fingerprint(["monitor-items-v1", normalized])
    header["generation"] = fingerprint([
        ROW_INTEGRITY_SCHEMA, owner, category, proof["source_digest"], proof["effects_digest"],
        header["coverage"], normalized,
    ])
    # Bind each page row to its original position and content without loading
    # the entire generation on every GET. This manifest stays in the private
    # header; overview and public responses never include the digest array.
    header["row_integrity_schema"] = ROW_INTEGRITY_SCHEMA
    header["row_digests"] = [
        row_digest(owner, category, header["generation"], i, row)
        for i, row in enumerate(normalized)
    ]
    return {
        "header": header, "owner_id": owner, "category": category,
        "rows": [
            {
                "_id": fingerprint(["monitor-row", header["generation"], i]),
                "owner_id": owner, "schema": SCHEMA,
                "category": category, "generation": header["generation"],
                # Strictly unique key avoids unstable pagination when one
                # original order yields multiple missing effects.
                "sort_key": i, **row,
            }
            for i, row in enumerate(normalized)
        ],
        "skipped_unavailable": False,
    }


async def publish_verified_projection(db, proof, findings, *, expected_generation=None):
    """Stage all immutable rows first; CAS-publish only the owner category header.

    Do not expose as a web route. The caller must independently verify the exact
    original source and committed ledger evidence before setting complete flags.
    Existing writers never invoke this function.
    """
    prepared = normalize(proof, findings)
    if prepared["skipped_unavailable"]:
        return {"published": False, "reason": "source_unavailable", "financial_posting_performed": False}
    header = prepared["header"]
    owner = prepared["owner_id"]
    category = prepared["category"]
    existing = await db[HEADERS].find_one(
        {"_id": header["_id"], "owner_id": owner, "schema": SCHEMA, "category": category},
        {"_id": 1, "generation": 1},
    )
    current = existing.get("generation") if existing else None
    if current != expected_generation:
        raise ProjectionConflict("monitor projection generation changed")
    if current == header["generation"]:
        return {"published": False, "reason": "already_published",
                "generation": current, "financial_posting_performed": False}
    for row in prepared["rows"]:
        # Idempotent orphan staging is harmless; nothing sees items without a
        # matching published header generation.
        await db[ITEMS].update_one(
            {"_id": row["_id"], "owner_id": owner, "generation": header["generation"]},
            {"$setOnInsert": row}, upsert=True,
        )
    if existing is None:
        await db[HEADERS].insert_one(header)
    else:
        result = await db[HEADERS].replace_one(
            {"_id": header["_id"], "owner_id": owner,
             "schema": SCHEMA, "category": category,
             "generation": expected_generation},
            header,
        )
        if result.matched_count != 1:
            raise ProjectionConflict("monitor publication lost a CAS race")
    return {
        "published": True, "generation": header["generation"],
        "coverage": header["coverage"],
        "count": header["count"] if header["coverage"] == "complete" else None,
        "financial_posting_performed": False, "collections_written": [HEADERS, ITEMS],
    }
