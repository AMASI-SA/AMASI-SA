"""Optional read-only internal stock-preparation receiving exception adapter.

Authoritative saved sources:
  mezan_stock_preparation_orders_v2 (internal work orders, NOT customer orders)
  mezan_inventory_receipts_v2 (stock_preparation_order receipt rows)

Checks each assigned, ready/received internal preparation line against its
owner-bound saved receipt quantities. This is a partial operational receiving
review only, NOT proof of customer-order supplier handoff, physical stock,
inventory valuation, cost of goods or a missing financial ledger entry.

No startup hook, scheduler, inventory decrement, receipt approval or journal.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from hashlib import sha256
import re

CATEGORY = "inventory"
ORDERS = "mezan_stock_preparation_orders_v2"
RECEIPTS = "mezan_inventory_receipts_v2"
SOURCE = "stock_preparation_order"
READY = "ready_for_receipt"
RECEIVED = "received"
MAX_ORDERS = 200
MAX_RECEIPTS = 1500
MAX_ITEMS = 100
MAX_FINDINGS = 1500
ORDER_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "reference": 1,
    "source_type": 1, "retention_mode": 1,
    "customer_order_id": 1, "customer_shipping_allowed": 1,
    "financial_invoice_created_automatically": 1,
    "assigned_employee_id": 1,
    "status": 1, "items.id": 1, "items.quantity": 1,
    "updated_at": 1, "revision": 1,
}
RECEIPT_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "status": 1,
    "source_type": 1, "source_id": 1, "source_line_id": 1,
    "quantity": 1,
}
REFERENCE_RE = re.compile(r"STK-[0-9]{8}-[A-F0-9]{6}\Z")


def _id(value, limit=160):
    return (
        type(value) is str and 0 < len(value) <= limit
        and value == value.strip()
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _qty(value):
    return type(value) is int and 0 < value <= 1000000000


def prepared_saved_stock_receiving_candidates(orders, receipts, *, owner_id):
    """Summarize only known internal ready/received lines; never infer a GL."""
    if not _id(owner_id, 256):
        raise ValueError("inventory monitor owner invalid")
    if (not isinstance(orders, (tuple, list)) or len(orders) > MAX_ORDERS
            or not isinstance(receipts, (tuple, list))
            or len(receipts) > MAX_RECEIPTS):
        raise ValueError("inventory monitor source over limit")

    order_items = {}
    order_status = {}
    order_employees = {}
    for order in orders:
        if not isinstance(order, dict) or order.get("user_id") != owner_id:
            raise ValueError("inventory monitor order owner invalid")
        oid = order.get("id")
        reference = order.get("reference")
        if (
            not _id(oid) or oid in order_status
            or type(reference) is not str or not REFERENCE_RE.fullmatch(reference)
            or order.get("source_type") != SOURCE
            or order.get("retention_mode") != "keep_in_inventory"
            or order.get("customer_order_id") is not None
            or order.get("customer_shipping_allowed") is not False
            or order.get("financial_invoice_created_automatically") is not False
            or not _id(order.get("assigned_employee_id"))
            or order.get("status") not in {READY, RECEIVED}
            or type(order.get("revision")) is not int or order["revision"] < 1
            or not _id(order.get("updated_at"), 80)
        ):
            raise ValueError("inventory monitor work order scope invalid")
        items = order.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
            raise ValueError("inventory monitor items invalid")
        order_status[oid] = (reference, order["status"])
        order_employees[oid] = order["assigned_employee_id"]
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("inventory monitor line invalid")
            line, qty = item.get("id"), item.get("quantity")
            if not _id(line) or not _qty(qty) or (oid, line) in order_items:
                raise ValueError("inventory monitor line identity or quantity invalid")
            order_items[oid, line] = qty

    posted = {key: 0 for key in order_items}
    pending = set()
    failed = set()
    seen_receipts = set()
    for receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("user_id") != owner_id:
            raise ValueError("inventory monitor receipt owner invalid")
        rid = receipt.get("id")
        key = receipt.get("source_id"), receipt.get("source_line_id")
        status = receipt.get("status")
        if (
            not _id(rid) or rid in seen_receipts
            or receipt.get("source_type") != SOURCE or key not in order_items
            or status not in {"pending", "posted", "failed"}
            or not _qty(receipt.get("quantity"))
        ):
            raise ValueError("inventory monitor receipt identity invalid")
        seen_receipts.add(rid)
        if status == "posted":
            posted[key] += receipt["quantity"]
        elif status == "pending":
            pending.add(key)
        else:
            failed.add(key)

    findings = []
    for oid, line in sorted(order_items):
        quantity = order_items[oid, line]
        received_quantity = posted[oid, line]
        reference, state = order_status[oid]
        if state == RECEIVED and received_quantity == quantity:
            continue
        if state == READY and received_quantity == quantity:
            status, reason, label = (
                "needs_review", "stock_receipt_state_lag",
                "اكتمل الاستلام المحفوظ لكن أمر التجهيز ما زال جاهزًا للاستلام؛ راجع الحالة",
            )
        elif received_quantity > quantity:
            status, reason, label = (
                "needs_review", "stock_receipt_quantity_overage",
                "مجموع سندات استلام البند يتجاوز الكمية المطلوبة؛ يلزم فحص السندات",
            )
        elif state == RECEIVED:
            status, reason, label = (
                "needs_review", "stock_received_without_full_receipt",
                "أمر تجهيز مخزون معلّم مستلمًا لكن سنداته لا تغطي الكمية المطلوبة",
            )
        elif (oid, line) in failed:
            status, reason, label = (
                "needs_review", "stock_receipt_failed_attempt",
                "توجد محاولة استلام فاشلة لهذا البند؛ راجع المصدر دون إعادة تلقائية",
            )
        else:
            # Ready without full receipt (including an in-flight pending
            # receipt) is normally a work queue, not a missing invoice.
            status, reason, label = (
                "awaiting_execution", "stock_ready_receipt_pending",
                "بند تجهيز مخزون جاهز للاستلام ولم يكتمل تسجيل استلامه",
            )
        identity = sha256(
            ("stock-preparation-receipt-review-v1\0" + owner_id
             + "\0" + oid + "\0" + line).encode("utf-8")
        ).hexdigest()
        if len(findings) >= MAX_FINDINGS:
            raise ValueError("inventory monitor findings over publication bound")
        findings.append({
            **identity_fields(owner_id, "stock_order", oid, "workspace_user", order_employees[oid]),
            "source_id": "stock-receiving:" + identity,
            "reference": reference + " / " + line[-8:],
            "source_type": "saved_internal_stock_preparation_receiving",
            "status": status,
            "reason_code": reason,
            "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "internal_stock_preparation_receipts_only_not_customer_orders",
    }


async def collect_saved_stock_receiving_candidates(db, owner_id):
    """Bound two saved owner-scoped snapshots without any source mutation."""
    if not _id(owner_id, 256):
        raise ValueError("inventory monitor owner invalid")
    cursor = db[ORDERS].find(
        {"user_id": owner_id, "status": {"$in": [READY, RECEIVED]},
         "source_type": SOURCE, "retention_mode": "keep_in_inventory",
         "customer_order_id": None},
        ORDER_FIELDS, max_time_ms=1500,
    ).sort([("updated_at", -1), ("id", 1)]).limit(MAX_ORDERS + 1)
    orders = await cursor.to_list(MAX_ORDERS + 1)
    if len(orders) > MAX_ORDERS:
        raise ValueError("inventory monitor order scan truncated")
    if not orders:
        return prepared_saved_stock_receiving_candidates([], [], owner_id=owner_id)

    ids = [order.get("id") for order in orders]
    if any(not _id(value) for value in ids) or len(ids) != len(set(ids)):
        raise ValueError("inventory monitor order identity duplicate")
    cursor = db[RECEIPTS].find(
        {"user_id": owner_id, "source_type": SOURCE,
         "source_id": {"$in": sorted(ids)},
         "status": {"$in": ["pending", "posted", "failed"]}},
        RECEIPT_FIELDS, max_time_ms=1500,
    ).sort([("source_id", 1), ("source_line_id", 1), ("id", 1)]
    ).limit(MAX_RECEIPTS + 1)
    receipts = await cursor.to_list(MAX_RECEIPTS + 1)
    if len(receipts) > MAX_RECEIPTS:
        raise ValueError("inventory monitor receipt scan truncated")
    return prepared_saved_stock_receiving_candidates(
        orders, receipts, owner_id=owner_id
    )
