"""One read-only partial inventory monitoring category across two sources.

Independent saved source adapters:
  (1) internal stock-preparation work orders and posted inventory receipts
  (2) materialized supplier-piece receipts in advanced assigned customer orders

Both sources remain partial and cannot authorize stock movements or financial
journals. A failure in either source fails the category closed instead of
silently presenting the other as a complete inventory of missing receipts.
"""
from __future__ import annotations

from operational_monitor_saved_stock_receiving import (
    collect_saved_stock_receiving_candidates,
)
from operational_monitor_saved_customer_supplier_receipts import (
    collect_customer_supplier_receipt_reviews,
)

CATEGORY = "inventory"
from operational_monitor_projection_integrity import MAX_PROJECTION_ROWS
MAX_FINDINGS = MAX_PROJECTION_ROWS


def combine_saved_inventory_receiving(internal, customer):
    combined = []
    seen = set()
    for record in (internal, customer):
        if (
            not isinstance(record, dict)
            or record.get("category") != CATEGORY
            or record.get("coverage") != "partial"
            or record.get("count") is not None
            or record.get("financial_posting_performed") is not False
            or record.get("source_reads_performed") is not True
            or type(record.get("observed_count")) is not int
            or not isinstance(record.get("findings"), list)
            or record["observed_count"] != len(record["findings"])
        ):
            raise ValueError("inventory saved source evidence invalid")
        for row in record["findings"]:
            if not isinstance(row, dict):
                raise ValueError("inventory saved source row invalid")
            source_id = row.get("source_id")
            if (
                not isinstance(source_id, str) or not source_id
                or source_id in seen or len(combined) >= MAX_FINDINGS
            ):
                raise ValueError("inventory source rows duplicated or over limit")
            seen.add(source_id)
            combined.append(row)
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(combined), "findings": combined,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "internal_stock_receipts_plus_materialized_customer_supplier_piece_hints_not_full_inventory",
    }


async def collect_saved_inventory_receiving_candidates(db, owner_id):
    """Two bounded owner-scoped local reads, sequential; NO posting/retry."""
    internal = await collect_saved_stock_receiving_candidates(db, owner_id)
    customer = await collect_customer_supplier_receipt_reviews(db, owner_id)
    return combine_saved_inventory_receiving(internal, customer)
