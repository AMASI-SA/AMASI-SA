"""Read-only preparation-to-supplier-receipt discrepancy classifier.

Original order status and posted inventory receiving movements must be read
independently, scoped to the same owner and item. No supplier liability or stock
journal is created. Finishing production is not evidence of supplier receipt.
"""
from __future__ import annotations

MAX_ROWS = 4000


def supplier_receipt_gaps(items, receipts, *, owner_id, receipt_inventory_complete=False):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("owner identity missing")
    if type(receipt_inventory_complete) is not bool:
        raise ValueError("receipt coverage must be explicit")
    if any(not isinstance(rows, (list, tuple)) or len(rows) > MAX_ROWS for rows in (items, receipts)):
        raise ValueError("bounded input required")

    def identity(row, fields):
        if not isinstance(row, dict) or row.get("owner_id") != owner_id:
            raise ValueError("owner source mismatch")
        if not all(isinstance(row.get(k), str) and row[k].strip() for k in fields):
            raise ValueError("missing item identity")
        return tuple(row[k] for k in fields)

    receipt_qty = {}
    for row in receipts:
        key = identity(row, ("order_id", "item_id", "supplier_id"))
        count = row.get("received_quantity")
        if type(count) is not int or count < 0:
            raise ValueError("invalid inventory receipt quantity")
        if row.get("state") == "posted":
            # A posted, independently identified inventory receipt, not a
            # preparation checkbox or supplier dispatch announcement.
            if not isinstance(row.get("receipt_id"), str) or not row["receipt_id"]:
                raise ValueError("missing posted stock receipt identity")
            receipt_key = (key, row["receipt_id"])
            if receipt_key in receipt_qty:
                raise ValueError("duplicate inventory receiving evidence")
            receipt_qty[receipt_key] = count

    aggregated = {}
    for (key, _receipt_id), count in receipt_qty.items():
        aggregated[key] = aggregated.get(key, 0) + count

    findings, seen = [], set()
    for row in items:
        key = identity(row, ("order_id", "item_id", "supplier_id"))
        if key in seen:
            raise ValueError("duplicate order item allocation")
        seen.add(key)
        if row.get("status") not in ("completed", "تم التنفيذ", "in_progress", "قيد التنفيذ"):
            continue
        quantity = row.get("required_quantity")
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("invalid required quantity")
        completed = row["status"] in ("completed", "تم التنفيذ")
        received = aggregated.get(key, 0)
        if received > quantity:
            findings.append({"order_id": key[0], "item_id": key[1],
                             "supplier_id": key[2], "status": "needs_review",
                             "reason": "supplier_receipt_exceeds_required_quantity",
                             "required_quantity": quantity, "received_quantity": received})
        elif completed and received < quantity:
            findings.append({"order_id": key[0], "item_id": key[1],
                             "supplier_id": key[2],
                             "status": "not_received" if receipt_inventory_complete else "needs_review",
                             "reason": ("completed_item_without_supplier_receipt" if receipt_inventory_complete
                                        else "supplier_receipt_inventory_incomplete"),
                             "required_quantity": quantity, "received_quantity": received,
                             "missing_quantity": quantity - received})
    return {
        "coverage": "complete" if receipt_inventory_complete else "partial",
        "findings": findings, "observed_count": len(findings),
        "count": len(findings) if receipt_inventory_complete else None,
        "financial_posting_performed": False, "inventory_mutation_performed": False,
    }
