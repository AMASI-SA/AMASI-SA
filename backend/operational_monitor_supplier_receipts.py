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
        if row.get("status") not in ("completed", "تم التنفيذ", "ready_for_receipt", "received", "in_progress", "قيد التنفيذ"):
            continue
        quantity = row.get("required_quantity")
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("invalid required quantity")
        completed = row["status"] in ("completed", "تم التنفيذ", "ready_for_receipt", "received")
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


def supplier_receipt_gaps_from_mezan_stock_preparation(
    orders, inventory_receipts, *, merchant_id, orders_complete=False,
    receipts_complete=False,
):
    """Adapt actual Mezan stock-preparation and inventory-receipt field names.

    Stock preparation orders: mezan_stock_preparation_orders_v2, user_id/id,
    supplier_id, items[id,quantity], status=ready_for_receipt.
    Inventory rows: inventory_receipts, user_id, status=posted,
    source_type=stock_preparation_order, source_id, source_line_id, quantity.
    No network/database reads happen here. Both bounded inventories must be
    independently complete before reporting a confirmed missing receipt.
    """
    if type(orders_complete) is not bool or type(receipts_complete) is not bool:
        raise ValueError("explicit original source coverage required")
    if any(not isinstance(rows, (tuple, list)) or len(rows) > MAX_ROWS
           for rows in (orders, inventory_receipts)):
        raise ValueError("bounded stock source required")
    expected, posted = [], []
    order_supplier = {}
    for order in orders:
        if not isinstance(order, dict) or order.get("user_id") != merchant_id:
            raise ValueError("stock order merchant mismatch")
        oid, supplier = order.get("id"), order.get("supplier_id")
        if not isinstance(oid, str) or not oid or not isinstance(supplier, str) or not supplier:
            raise ValueError("unverified supplier order")
        if oid in order_supplier:
            raise ValueError("duplicate stock preparation order")
        order_supplier[oid] = supplier
        rows = order.get("items")
        if not isinstance(rows, list):
            raise ValueError("unverified preparation items")
        for part in rows:
            if not isinstance(part, dict):
                raise ValueError("malformed preparation item")
            expected.append({
                "owner_id": merchant_id, "order_id": oid,
                "item_id": part.get("id"), "supplier_id": supplier,
                "required_quantity": part.get("quantity"),
                "status": order.get("status"),
            })
    if len(expected) > MAX_ROWS:
        raise ValueError("too many order items")
    for receipt in inventory_receipts:
        if not isinstance(receipt, dict) or receipt.get("user_id") != merchant_id:
            raise ValueError("inventory receipt merchant mismatch")
        if receipt.get("source_type") != "stock_preparation_order":
            continue
        source_id = receipt.get("source_id")
        if source_id not in order_supplier:
            # A receipt for a different stock-preparation batch is not
            # evidence of receipt for these bounded order IDs.
            continue
        if receipt.get("status") != "posted":
            continue
        posted.append({
            "owner_id": merchant_id, "order_id": source_id,
            "item_id": receipt.get("source_line_id"),
            "supplier_id": order_supplier[source_id],
            "received_quantity": receipt.get("quantity"),
            "receipt_id": receipt.get("id"), "state": "posted",
        })
    result = supplier_receipt_gaps(
        expected, posted, owner_id=merchant_id,
        receipt_inventory_complete=orders_complete and receipts_complete,
    )
    result["orders_inventory_complete"] = orders_complete
    result["receipt_inventory_complete"] = receipts_complete
    return result
