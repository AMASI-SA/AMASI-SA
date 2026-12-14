"""Unmounted read-only full-generation loader for the Mezan settlements monitor.

This reads ONLY the existing immutable monitoring projection collections.
It does not touch the original payments, balances, source APIs or journals.
An unknown, truncated, replaced, mixed-owner or changed generation is
unavailable: it must never become an empty successful monitoring category.
"""
from __future__ import annotations

import os
import re

from operational_monitor_settlements_candidate_merge import _public
from operational_monitor_snapshot_publisher import (
    FIELDS, HEADERS, ITEMS, MAX_FINDINGS, SCHEMA, fingerprint,
)

FLAG = "MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED"
HEX = re.compile(r"[0-9a-f]{64}\Z")


def _unavailable(reason, *, enabled):
    return {
        "enabled": enabled, "status": "source_unavailable",
        "category": "settlements", "reason_code": reason,
        "coverage": "unavailable", "count": None, "observed_count": None,
        "recorded_prior_rows": None, "rows": [],
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
    }


async def read_exact_saved_settlement_generation(
    db, *, owner_id, expected_generation, bound_owner_id, authorize_owner,
):
    """Verify every saved row, owner and header twice before a candidate merge.

    The authoritative owner callback must be obtained from the server-side
    session, not a browser payload. A saved header's 'complete' classification
    does not certify a new receipt sample or its source inventory.
    """
    if os.environ.get(FLAG) != "1":
        return _unavailable("settlement_generation_preview_disabled", enabled=False)
    if (not isinstance(owner_id, str) or not 0 < len(owner_id) <= 160
            or owner_id.strip() != owner_id
            or bound_owner_id != owner_id or not callable(authorize_owner)
            or not isinstance(expected_generation, str)
            or not HEX.fullmatch(expected_generation)):
        raise ValueError("settlement generation reader scope invalid")

    from operational_monitor_provider_receipt_common import _authorized
    from pymongo.errors import PyMongoError

    if await authorize_owner() != owner_id:
        raise PermissionError("settlement generation owner not authorized")
    await _authorized(db, owner_id, journal=True)
    expected_header_id = fingerprint(["monitor-header", owner_id, "settlements"])
    query = {"_id": expected_header_id, "owner_id": owner_id,
             "schema": SCHEMA, "category": "settlements"}

    async def snapshot():
        header = await db[HEADERS].find_one(
            query, {"_id": 1, "owner_id": 1, "schema": 1, "category": 1,
                    "generation": 1, "coverage": 1, "count": 1, "scanned_at": 1,
                    "items_digest": 1},
            max_time_ms=1500,
        )
        if (not isinstance(header, dict)
                or header.get("generation") != expected_generation
                or header.get("coverage") not in ("complete", "partial")
                or type(header.get("count")) is not int
                or not 0 <= header["count"] <= MAX_FINDINGS
                or not isinstance(header.get("scanned_at"), str)
                or not header["scanned_at"]
                or not isinstance(header.get("items_digest"), str)
                or not HEX.fullmatch(header["items_digest"])):
            return None
        count = header["count"]
        rows = await db[ITEMS].find(
            {"owner_id": owner_id, "schema": SCHEMA,
             "category": "settlements", "generation": expected_generation},
            max_time_ms=1500,
        ).sort([("sort_key", 1)]).limit(count + 1).to_list(count + 1)
        if len(rows) != count:
            return None
        public = []
        for i, raw in enumerate(rows):
            if (not isinstance(raw, dict) or type(raw.get("sort_key")) is not int
                    or raw["sort_key"] != i
                    or raw.get("_id") != fingerprint([
                        "monitor-row", expected_generation, i,
                    ])
                    or raw.get("generation") != expected_generation
                    or raw.get("category") != "settlements"
                    or raw.get("schema") != SCHEMA):
                return None
            public.append({"owner_id": owner_id, **_public(raw, owner_id)})
        # A valid generation ID and row locator do not prove the row's actual
        # content was unchanged. Verify the canonical field-allowlisted rows
        # against the content digest published with this exact generation.
        content = [{key: row[key] for key in FIELDS if key in row}
                   for row in public]
        if fingerprint(["monitor-items-v1", content]) != header["items_digest"]:
            return None
        return header, public

    try:
        first = await snapshot()
        if first is None:
            return _unavailable("settlement_generation_missing_or_incomplete", enabled=True)
        second = await snapshot()
        if first != second:
            return _unavailable("settlement_generation_changed_during_read", enabled=True)
        if await authorize_owner() != owner_id:
            raise PermissionError("settlement generation owner changed")
        await _authorized(db, owner_id, journal=True)
    except PyMongoError:
        return _unavailable("settlement_generation_read_unavailable", enabled=True)
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return _unavailable("settlement_generation_invalid_saved_rows", enabled=True)
    header, rows = first
    return {
        "enabled": True, "status": "verified_saved_generation",
        "category": "settlements", "coverage": "partial",
        "previous_coverage": header["coverage"], "count": None,
        "observed_count": len(rows), "recorded_prior_rows": len(rows),
        "generation": header["generation"], "rows": rows,
        "source_reads_performed": False,
        "monitor_projection_reads_performed": True,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
    }
