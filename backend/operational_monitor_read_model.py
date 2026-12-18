"""Read-only, bounded monitoring projections. No financial/source reads or writes.

Projection producers are separate, deliberately NOT mounted here. A missing,
stale or inconsistent producer result means UNKNOWN, never zero missing rows.
Each read is owner-scoped and a monitor page load cannot refresh balances.
"""
from __future__ import annotations

import re

from operational_monitor_projection_integrity import (
    EMPTY_ITEMS_DIGEST, FIELDS, MAX_SNAPSHOT_ROWS, ROW_INTEGRITY_SCHEMA,
    fingerprint, row_digest, MAX_PROJECTION_ROWS, SEGMENT_INTEGRITY_SCHEMA, valid_segments,
)

SCHEMA = "operational-accounting-monitor-v1"
HEADERS = "operational_accounting_monitor_headers_v1"
ITEMS = "operational_accounting_monitor_items_v1"
# Classification only; each category has a separate saved source producer.
# Do not add source reads or posting dependencies to the finance workspace.
CATEGORIES = (
    "orders", "order_payments", "returns", "refund_sources", "return_shipping",
    "suppliers", "supplier_payments", "inventory",
    "shipping", "drivers", "driver_receipts",
    "pos_receipts", "cash_receipts", "providers", "gateway_fees",
    "settlements", "commissions", "expenses", "advertising",
    "payroll", "custody", "bank_transfers", "taxes", "fx", "other",
)
COVERAGE = frozenset({"complete", "partial", "unavailable"})
STATES = frozenset({
    "not_posted", "posting_failed", "partial_posting", "awaiting_approval",
    "source_unavailable", "needs_review", "unmatched_receipt",
    "awaiting_account_source", "awaiting_execution", "pending_settlement",
})
_GENERATION = re.compile(r"[a-f0-9]{64}\Z")
MAX_ITEMS = 25
MAX_OFFSET = MAX_PROJECTION_ROWS


def unknown(category, reason="not_connected"):
    return {
        "category": category, "coverage": reason, "count": None,
        "scanned_at": None, "generation": None, "message": None,
    }


def public_header(raw, category):
    """Fail closed rather than treating malformed or partial scans as empty."""
    if not isinstance(raw, dict):
        return unknown(category)
    generation = raw.get("generation")
    coverage = raw.get("coverage")
    counted = raw.get("count")
    scanned_at = raw.get("scanned_at")
    if (
        raw.get("schema") != SCHEMA or raw.get("category") != category
        or not isinstance(generation, str) or not _GENERATION.fullmatch(generation)
        or coverage not in COVERAGE
        or type(counted) is not int or not 0 <= counted <= MAX_PROJECTION_ROWS
        or not isinstance(scanned_at, str) or not scanned_at
        or not ((raw.get("row_integrity_schema") == ROW_INTEGRITY_SCHEMA and counted <= MAX_SNAPSHOT_ROWS)
                or valid_segments(raw))
        or not isinstance(raw.get("items_digest"), str)
        or not _GENERATION.fullmatch(raw["items_digest"])
        or (counted == 0 and raw["items_digest"] != EMPTY_ITEMS_DIGEST)
    ):
        return unknown(category, "invalid_projection")
    # A partial count is an observed subset, not the number of all exceptions.
    return {
        "category": category, "coverage": coverage,
        "count": counted if coverage == "complete" else None,
        "observed_count": counted if coverage == "partial" else None,
        "scanned_at": scanned_at, "generation": generation,
        "message": str(raw.get("message") or "")[:160] or None,
    }


def public_item(raw):
    """Allowlist source references; never export free-form customer fields."""
    if not isinstance(raw, dict) or raw.get("status") not in STATES:
        return None
    fields = (
        "reference", "source_type", "source_id", "reason_code",
        "reason_label", "status", "expected_effect", "recorded_effect_id",
        "business_date", "amount", "currency",
        "case_id", "refund_reference", "refund_scope",
        "refund_source_type", "refund_source_id", "refund_source_label",
    )
    result = {}
    for name in fields:
        value = raw.get(name)
        if value is not None and type(value) in (str, int, float):
            result[name] = str(value)[:180] if name not in {"amount"} else str(value)[:40]
    if not result.get("reference") or not result.get("source_id"):
        return None
    return result


async def overview(db, owner):
    raw = await db[HEADERS].find(
        {"owner_id": owner, "schema": SCHEMA, "category": {"$in": list(CATEGORIES)}},
        {"_id": 0, "category": 1, "schema": 1, "generation": 1,
         "coverage": 1, "count": 1, "scanned_at": 1, "message": 1,
         "row_integrity_schema": 1, "items_digest": 1, "segment_size": 1, "segment_digests": 1},
    ).limit(len(CATEGORIES)).to_list(len(CATEGORIES))
    by_category = {row.get("category"): row for row in raw if isinstance(row, dict)}
    return {
        "schema": SCHEMA,
        "categories": [public_header(by_category.get(category), category) for category in CATEGORIES],
        "read_only": True,
        "source_reads_performed": False,
        "financial_posting_performed": False,
    }


async def section(db, owner, category, offset=0, limit=MAX_ITEMS, *, expected_generation=None):
    if category not in CATEGORIES:
        raise ValueError("unknown monitoring category")
    if type(offset) is not int or offset < 0 or offset > MAX_OFFSET:
        raise ValueError("invalid monitoring offset")
    if type(limit) is not int or not 1 <= limit <= MAX_ITEMS:
        raise ValueError("invalid monitoring limit")
    if expected_generation is not None and (
        not isinstance(expected_generation, str) or not _GENERATION.fullmatch(expected_generation)
    ):
        raise ValueError("invalid monitoring generation")
    if offset > 0 and expected_generation is None:
        return {**unknown(category, "generation_required"), "items": [], "next_offset": None}
    raw = await db[HEADERS].find_one(
        {"owner_id": owner, "schema": SCHEMA, "category": category},
        {"_id": 0, "category": 1, "schema": 1, "generation": 1,
         "coverage": 1, "count": 1, "scanned_at": 1, "message": 1,
         "row_integrity_schema": 1, "items_digest": 1, "row_digests": 1,
         "segment_size": 1, "segment_digests": 1},
    )
    header = public_header(raw, category)
    if header["coverage"] not in {"complete", "partial"}:
        return {**header, "items": [], "next_offset": None}
    if expected_generation is not None and header["generation"] != expected_generation:
        return {**unknown(category, "generation_changed"), "items": [], "next_offset": None}
    digests = raw.get("row_digests")
    segmented = raw.get("row_integrity_schema") == SEGMENT_INTEGRITY_SCHEMA
    if not segmented and (type(digests) is not list or len(digests) != raw["count"]
            or any(type(value) is not str or not _GENERATION.fullmatch(value) for value in digests)):
        return {**unknown(category, "invalid_projection"), "items": [], "next_offset": None}
    query = {"owner_id": owner, "schema": SCHEMA, "category": category,
             "generation": header["generation"]}
    # An indexed immutable generation and stable row order prevent cross-scan
    # pagination. Any stale/invalid row makes the page unknown, not 'complete'.
    fields = {key: 1 for key in (*FIELDS, "_id", "owner_id", "schema",
                                "category", "generation", "sort_key")}
    rows = await db[ITEMS].find(query, fields
    ).sort([("sort_key", -1), ("source_id", 1)]).skip(offset).limit(limit + 1).to_list(limit + 1)
    # Both complete and partial headers store the actual number of immutable
    # *observed* rows. Never display a certified empty page when even one
    # expected stored exception is unavailable or a generation is truncated.
    total = header.get("count") if header["coverage"] == "complete" else header.get("observed_count")
    expected_visible = min(limit, max(0, total - offset))
    expected_lookahead = 1 if total > offset + limit else 0
    if len(rows) != expected_visible + expected_lookahead:
        return {**unknown(category, "invalid_projection"), "items": [],
                "next_offset": None}
    if segmented:
        from operational_monitor_segmented_projection import read_segment_digests
        positions = list(range(total - offset - len(rows), total - offset))
        digests = await read_segment_digests(db, owner, category, raw, positions)
        if digests is None:
            return {**unknown(category, "invalid_projection"), "items": [], "next_offset": None}
    for index, row in enumerate(rows):
        position = total - offset - index - 1
        try:
            valid = (
                isinstance(row, dict) and row.get("owner_id") == owner
                and row.get("schema") == SCHEMA and row.get("category") == category
                and row.get("generation") == header["generation"]
                and type(row.get("sort_key")) is int and row["sort_key"] == position
                and row.get("_id") == fingerprint(["monitor-row", header["generation"], position])
                and row_digest(owner, category, header["generation"], position, row) == digests[position]
            )
        except (TypeError, ValueError, KeyError, IndexError):
            valid = False
        if not valid:
            return {**unknown(category, "invalid_projection"), "items": [], "next_offset": None}
    page = [public_item(row) for row in rows[:expected_visible]]
    if any(item is None for item in page):
        return {**unknown(category, "invalid_projection"), "items": [],
                "next_offset": None}
    next_offset = offset + limit if expected_lookahead else None
    return {**header, "items": page, "next_offset": next_offset}
