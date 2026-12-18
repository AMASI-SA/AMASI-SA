"""Bridge saved, PARTIAL source observations to the separate monitor cache.

A producer must independently authorize the owner and invoke existing
read-only candidate scanners. This module NEVER elevates cached order/receipt
hints to complete source or booked accounting evidence. It is unmounted and
unscheduled, and writes only via the monitor-only publisher's collections.
"""
from __future__ import annotations

from datetime import datetime, timezone
from operational_monitor_snapshot_publisher import (
    FIELDS, fingerprint, publish_verified_projection,
)

ALLOWED_CANDIDATES = frozenset({"refund_sources", "driver_receipts", "pos_receipts", "inventory", "suppliers", "supplier_payments", "advertising", "gateway_fees", "expenses", "payroll", "commissions", "custody", "taxes", "fx", "providers", "other", "shipping", "order_payments", "orders", "cash_receipts", "drivers", "settlements", "returns", "return_shipping", "bank_transfers"})
from operational_monitor_projection_integrity import MAX_PROJECTION_ROWS, MAX_SNAPSHOT_ROWS
MAX_FINDINGS = MAX_PROJECTION_ROWS


def candidate_proof(owner_id, result, *, observed_at):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("monitor owner required")
    if not isinstance(result, dict) or result.get("category") not in ALLOWED_CANDIDATES:
        raise ValueError("unsupported monitor candidate category")
    if (result.get("coverage") != "partial" or result.get("count") is not None
            or result.get("financial_posting_performed") is not False
            or result.get("source_reads_performed") is not True):
        raise ValueError("saved source cannot assert complete monitoring proof")
    if (not isinstance(result.get("findings"), list)
            or len(result["findings"]) > MAX_FINDINGS
            or type(result.get("observed_count")) is not int
            or result["observed_count"] != len(result["findings"])):
        raise ValueError("saved monitor candidate inventory inconsistent")
    if not isinstance(observed_at, str):
        raise ValueError("monitor scan timestamp unavailable")
    try:
        date = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("monitor scan timestamp invalid") from exc
    if date.tzinfo is None or date.utcoffset() is None:
        raise ValueError("monitor scan timestamp must include timezone")
    timestamp = date.astimezone(timezone.utc).isoformat()
    category = result["category"]

    # Strip customer/receipt fields before returning, hashing or staging any
    # monitor row. User note/image/customer data must not leave this boundary.
    safe_rows = [{**{k: v for k, v in row.items() if k in FIELDS},
                  "owner_id": owner_id}
                 for row in result["findings"]]
    # Digests identify the saved observation batch only; they are never a
    # substitute for authenticated Salla/finance-completeness certificates.
    source_digest = fingerprint([
        "cached_unverified_monitor_candidates", owner_id, category,
        result.get("provenance"), safe_rows,
    ])
    effects_digest = fingerprint([
        "committed_effect_inventory_not_verified", owner_id, category,
    ])
    proof = {
        "owner_id": owner_id, "category": category,
        "source_complete": False, "effects_complete": False,
        "source_available": True,
        "source_digest": source_digest,
        "effects_digest": effects_digest,
        "observed_at": timestamp,
    }
    return proof, safe_rows


async def publish_partial_candidates(db, owner_id, result, *,
                                     observed_at, expected_generation=None):
    """Optional explicit worker action; never invoked by report or posting API."""
    proof, rows = candidate_proof(owner_id, result, observed_at=observed_at)
    publisher = publish_verified_projection
    if len(rows) > MAX_SNAPSHOT_ROWS:
        from operational_monitor_segmented_projection import publish_segmented_projection
        publisher = publish_segmented_projection
    value = await publisher(
        db, proof, rows, expected_generation=expected_generation,
    )
    return {**value, "source_coverage_certified": False,
            "booked_effect_coverage_certified": False}
