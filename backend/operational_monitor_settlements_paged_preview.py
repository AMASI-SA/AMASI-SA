"""Dormant multi-page, read-only settlements monitoring preview.

Combines a full verified SAVED monitoring generation with a bounded original
provider-receipt manifest. The result is a candidate for the owner's review,
NEVER an automatic source collector, monitoring publisher or financial writer.
"""
from __future__ import annotations

import os

from operational_monitor_provider_receipt_paging import (
    FLAG as PAGING_FLAG, RECEIPT_FLAG, PAGE_SIZE, MAX_MANIFEST,
    _read_private_receipt_page,
)
from operational_monitor_settlement_generation_read import (
    FLAG as GENERATION_FLAG, HEX, read_exact_saved_settlement_generation,
)
from operational_monitor_settlements_candidate_merge import (
    compose_saved_settlements_with_receipt_pages,
)
from operational_monitor_provider_receipt_findings import _id

FLAG = "MEZAN_MONITOR_SETTLEMENTS_PAGED_PREVIEW_ENABLED"
MAX_PAGES = (MAX_MANIFEST + PAGE_SIZE - 1) // PAGE_SIZE


def _unknown(reason, *, enabled):
    return {
        "enabled": enabled, "status": "source_unavailable",
        "reason_code": reason, "category": "settlements",
        "coverage": "unavailable", "count": None, "observed_count": None,
        "findings": [], "resolved_evidence": [],
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
        "source_full_inventory_verified": False,
    }


async def preview_owner_paged_settlement_findings(
    db, *, owner_id, bound_owner_id, authorize_owner, expected_generation,
):
    """Read at most 512 receipt IDs over 21 bound pages, preserving old alerts.

    The owner authorization and complete saved-generation identity are
    checked before and after source sampling; each source page additionally
    checks its unchanged owner-bound manifest. It is not an atomic
    cross-system snapshot: a successful outcome remains PARTIAL and cannot
    resolve old monetary findings or authorize financial/accounting writes.
    """
    if any(os.environ.get(f) != "1" for f in (
        FLAG, PAGING_FLAG, RECEIPT_FLAG, GENERATION_FLAG,
    )):
        return _unknown("paged_settlement_preview_disabled", enabled=False)
    if (not _id(owner_id) or bound_owner_id != owner_id
            or not callable(authorize_owner)
            or not isinstance(expected_generation, str)
            or not HEX.fullmatch(expected_generation)):
        raise ValueError("paged settlement preview owner or generation invalid")
    if await authorize_owner() != owner_id:
        raise PermissionError("paged settlement preview owner unverified")
    kwargs = dict(owner_id=owner_id, bound_owner_id=bound_owner_id,
                  authorize_owner=authorize_owner)
    prior = await read_exact_saved_settlement_generation(
        db, **kwargs, expected_generation=expected_generation)
    if prior.get("status") != "verified_saved_generation":
        return _unknown("paged_settlement_saved_generation_unavailable", enabled=True)

    pages, next_offset, digest = [], 0, None
    for _ in range(MAX_PAGES):
        page = await _read_private_receipt_page(
            db, **kwargs, offset=next_offset,
            expected_manifest_digest=digest,
        )
        if (page.get("status") != "page_inspected"
                or page.get("coverage") != "partial"
                or page.get("financial_posting_performed") is not False):
            return _unknown("paged_settlement_receipt_source_unavailable", enabled=True)
        if (page.get("page_offset") != next_offset
                or not isinstance(page.get("manifest_digest"), str)
                or not HEX.fullmatch(page["manifest_digest"])
                or (digest is not None and digest != page["manifest_digest"])):
            return _unknown("paged_settlement_manifest_changed", enabled=True)
        digest = page["manifest_digest"]
        pages.append(page)
        if page.get("next_offset") is None:
            break
        next_step = page["next_offset"]
        if (type(next_step) is not int or next_step <= next_offset
                or next_step > MAX_MANIFEST):
            return _unknown("paged_settlement_invalid_continuation", enabled=True)
        next_offset = next_step
    else:
        return _unknown("paged_settlement_scan_over_limit", enabled=True)

    last = await read_exact_saved_settlement_generation(
        db, **kwargs, expected_generation=expected_generation)
    if prior != last:
        return _unknown("paged_settlement_generation_changed", enabled=True)
    if await authorize_owner() != owner_id:
        raise PermissionError("paged settlement owner revoked")

    try:
        candidate = compose_saved_settlements_with_receipt_pages(
            last, pages, owner_id=owner_id,
        )
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return _unknown("paged_settlement_evidence_incomplete", enabled=True)

    return {
        **candidate, "enabled": True, "status": "preview_only",
        "source_reads_performed": True,
        "monitor_projection_reads_performed": True,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
        "source_full_inventory_verified": False,
    }
