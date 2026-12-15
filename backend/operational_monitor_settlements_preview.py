"""Unmounted, default-off reconciliation preview for the settlements monitor.

Rechecks the whole saved monitoring generation around two independent owner-
authorized receipt samples. Returns only a candidate with partial coverage;
never publishes, creates a journal, updates an operational balance, or scans
Salla. A read-only preview cannot establish merchant-wide completeness.
"""
from __future__ import annotations

import os

from operational_monitor_settlements_candidate_merge import (
    compose_verified_saved_settlement_preview,
)
from operational_monitor_settlement_generation_read import (
    FLAG as GENERATION_FLAG, HEX, read_exact_saved_settlement_generation,
)
from operational_monitor_provider_receipt_batch import (
    FLAG as BATCH_FLAG, RECEIPT_FLAG, MAX_RECEIPTS,
    _inspect_owner_receipt_readbacks,
)
from operational_monitor_provider_receipt_findings import _id

FLAG = "MEZAN_MONITOR_SETTLEMENTS_COMBINED_PREVIEW_ENABLED"


def _unavailable(code, *, enabled):
    return {
        "enabled": enabled, "status": "source_unavailable",
        "reason_code": code, "category": "settlements",
        "coverage": "unavailable", "count": None, "observed_count": None,
        "findings": [], "resolved_evidence": [], "inspected_receipts": None,
        "source_reads_performed": False,
        "monitor_projection_reads_performed": False,
        "financial_posting_performed": False,
        "source_full_inventory_verified": False,
        "eligible_for_independent_category_publication": False,
    }


def _verified_sample(value):
    """A private native receipt read may not invent total coverage or writes."""
    if not isinstance(value, dict):
        return False
    readings = value.get("_verified_readings")
    return (
        value.get("enabled") is True
        and value.get("status") == "sampled"
        and value.get("category") == "settlements"
        and value.get("coverage") == "partial"
        and value.get("count") is None
        and value.get("source_reads_performed") is True
        and value.get("financial_posting_performed") is False
        and value.get("source_full_inventory_verified") is False
        and value.get("eligible_for_independent_category_publication") is False
        and isinstance(value.get("sample_identity_digest"), str)
        and bool(HEX.fullmatch(value["sample_identity_digest"]))
        and isinstance(readings, list)
        and len(readings) <= MAX_RECEIPTS
        and type(value.get("inspected_receipts")) is int
        and value["inspected_receipts"] == len(readings)
        and type(value.get("observed_count")) is int
        and 0 <= value["observed_count"] <= len(readings)
    )


async def preview_owner_settlement_receipt_findings(
    db, *, owner_id, bound_owner_id, expected_generation, authorize_owner,
):
    """Compose stable saved monitor rows and native receipt evidence, for review.

    Four independent disabled-by-default flags are required. This path is not
    mounted to HTTP, scheduler, report refresh or financial posting.
    """
    if any(os.environ.get(flag) != "1" for flag in (
        FLAG, GENERATION_FLAG, BATCH_FLAG, RECEIPT_FLAG,
    )):
        return _unavailable("settlement_preview_disabled", enabled=False)
    if (not _id(owner_id) or bound_owner_id != owner_id
            or not isinstance(expected_generation, str)
            or not HEX.fullmatch(expected_generation)
            or not callable(authorize_owner)):
        raise ValueError("settlement preview owner and generation scope invalid")

    kwargs = {
        "owner_id": owner_id, "bound_owner_id": bound_owner_id,
        "authorize_owner": authorize_owner,
    }

    if await authorize_owner() != owner_id:
        raise PermissionError("settlement preview owner not authorized")

    saved_before = await read_exact_saved_settlement_generation(
        db, expected_generation=expected_generation, **kwargs,
    )
    if saved_before.get("status") != "verified_saved_generation":
        return _unavailable("settlement_prior_generation_unavailable", enabled=True)

    observed = await _inspect_owner_receipt_readbacks(db, **kwargs)
    if not _verified_sample(observed):
        return _unavailable("settlement_receipt_sample_unavailable", enabled=True)

    second = await _inspect_owner_receipt_readbacks(db, **kwargs)
    if not _verified_sample(second) or observed != second:
        return _unavailable("settlement_receipt_sample_changed_during_read", enabled=True)

    saved_after = await read_exact_saved_settlement_generation(
        db, expected_generation=expected_generation, **kwargs,
    )
    if saved_before != saved_after:
        return _unavailable("settlement_prior_generation_changed", enabled=True)

    if await authorize_owner() != owner_id:
        raise PermissionError("settlement preview owner changed")

    try:
        combined = compose_verified_saved_settlement_preview(
            saved_after, second["_verified_readings"], owner_id=owner_id,
        )
    except (ValueError, KeyError, TypeError):
        return _unavailable("settlement_receipt_merge_evidence_invalid", enabled=True)

    # Only emit allowed monitoring findings and stable evidence references.
    # Never return the internal per-receipt readbacks or bank statement source.
    return {
        **combined, "enabled": True, "status": "preview_only",
        "source_reads_performed": True,
        "monitor_projection_reads_performed": True,
        "source_full_inventory_verified": False,
        "eligible_for_independent_category_publication": False,
        "financial_posting_performed": False,
        "receipt_sample_identity_digest": second["sample_identity_digest"],
    }
