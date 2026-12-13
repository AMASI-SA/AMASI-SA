"""Read-only customer order item/service receiving exceptions.

Detect supplier-owned item/service not confirmed received *after* customer
order leaves the configured supplier-receiving window (e.g. reviewed,
processing). Do not confuse warehouse stock-preparation receipts, fulfillment
completion, or customer shipment with original supplier/service acceptance.

All inputs are independently authenticated and bounded; no journal writes.
"""
from __future__ import annotations

MAX_ROWS = 4000

# Only explicitly verified downstream states, never an arbitrary unknown state.
CLOSED_RECEIVING_STATUSES = frozenset({
    "تم التنفيذ", "جاري التوصيل", "تم التوصيل",
    "completed", "delivering", "out for delivery", "delivered",
})


def _id(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 180


def customer_order_supplier_receipt_gaps(
    order_items, supplier_acceptances, *,
    owner_id, allowed_receiving_statuses,
    orders_complete=False, acceptances_complete=False,
    assignment_inventory_complete=False,
):
    """Compare order item/service quantity with committed supplier acceptance.

    An item triggers only when its current order status is outside the caller's
    certified receiving-eligible statuses AND has verifiable employee assignment.\n    Only known completed/delivery statuses trigger this exception. Incomplete evidence -> needs_review
    rather than claiming 'not received'. A service uses acceptance quantity
    (typically 1) instead of inventory receipt and must have an actual
    service-acceptance record. Distinct suppliers/items never offset each other.
    """
    if not _id(owner_id) or any(type(x) is not bool for x in (
        orders_complete, acceptances_complete, assignment_inventory_complete,
    )):
        raise ValueError("owner and independent coverage must be explicit")
    if (not isinstance(allowed_receiving_statuses, (tuple, list, set, frozenset))
            or not allowed_receiving_statuses
            or any(not _id(s) for s in allowed_receiving_statuses)):
        raise ValueError("receiving-status policy not verified")
    if any(not isinstance(x, (tuple, list)) or len(x) > MAX_ROWS
           for x in (order_items, supplier_acceptances)):
        raise ValueError("bounded source inventory required")
    allowed = {s.strip().casefold() for s in allowed_receiving_statuses}
    def key(row):
        if not isinstance(row, dict) or row.get("owner_id") != owner_id:
            raise ValueError("owner scope mismatch")
        keys = ("order_id", "item_id", "supplier_id")
        if not all(_id(row.get(k)) for k in keys):
            raise ValueError("incomplete supplier item identity")
        return tuple(row[k].strip() for k in keys)

    receipts, receipt_ids = {}, set()
    for a in supplier_acceptances:
        k = key(a)
        quantity = a.get("accepted_quantity")
        if type(quantity) is not int or quantity < 0:
            raise ValueError("invalid accepted quantity")
        if a.get("state") != "confirmed":
            continue
        if not _id(a.get("acceptance_id")):
            raise ValueError("missing supplier acceptance reference")
        rid = (k, a["acceptance_id"])
        if rid in receipt_ids:
            raise ValueError("duplicate supplier acceptance")
        receipt_ids.add(rid)
        receipts[k] = receipts.get(k, 0) + quantity

    seen, findings = set(), []
    complete = orders_complete and acceptances_complete and assignment_inventory_complete
    for item in order_items:
        k = key(item)
        if k in seen:
            raise ValueError("duplicate supplier order item")
        seen.add(k)
        if item.get("kind") not in ("product", "service"):
            raise ValueError("supplier item kind unverified")
        status = item.get("order_status")
        if not _id(status):
            raise ValueError("order status unavailable")
        qty = item.get("required_quantity")
        if type(qty) is not int or qty <= 0:
            raise ValueError("invalid supplier quantity")
        if item.get("supplier_receipt_required") is not True:
            if item.get("supplier_receipt_required") is not False:
                raise ValueError("supplier receiving applicability unverified")
            continue
        received = receipts.get(k, 0)
        # A missing assignment is an independent operational anomaly. Never
        # accuse a supplier of not delivering to an unassigned employee.
        assigned = item.get("assigned_employee_id")
        status_normalized = status.strip().casefold()
        downstream = status_normalized in CLOSED_RECEIVING_STATUSES
        if downstream and status_normalized not in allowed and not _id(assigned):
            findings.append({"order_id": k[0], "item_id": k[1],
                "supplier_id": k[2], "kind": item["kind"],
                "order_status": status, "status": "needs_review",
                "reason": ("order_has_no_employee_assignment" if assignment_inventory_complete
                           else "employee_assignment_evidence_incomplete"),
                "received_quantity": received, "required_quantity": qty})
            continue
        if received > qty:
            findings.append({"order_id": k[0], "item_id": k[1],
                "supplier_id": k[2], "kind": item["kind"],
                "order_status": status, "status": "needs_review",
                "reason": "supplier_acceptance_exceeds_required_quantity",
                "received_quantity": received, "required_quantity": qty})
        elif downstream and status_normalized not in allowed and received < qty:
            findings.append({"order_id": k[0], "item_id": k[1],
                "supplier_id": k[2], "kind": item["kind"],
                "order_status": status, "assigned_employee_id": assigned,
                "status": "not_received" if complete else "needs_review",
                "reason": ("receiving_window_closed_without_supplier_acceptance"
                           if complete else "source_or_receipt_coverage_incomplete"),
                "received_quantity": received, "required_quantity": qty,
                "missing_quantity": qty - received})
    return {
        "coverage": "complete" if complete else "partial",
        "assignment_inventory_complete": assignment_inventory_complete,
        "count": len(findings) if complete else None,
        "observed_count": len(findings), "findings": findings,
        "financial_posting_performed": False, "stock_mutation_performed": False,
    }

def reconcile_supplier_receipts_with_workflow_assignments(
    order_items, supplier_acceptances, workflow_rows, *,
    owner_id, allowed_receiving_statuses,
    orders_complete=False, acceptances_complete=False,
    assignments_complete=False,
):
    """Join original supplier line evidence to Mezan reviewed-preparation workflow.

    Real workflow source: last_preparation_assignment by order_number.
    Never infer assignment from order status or unrelated preparation file.
    """
    if any(type(v) is not bool for v in (
        orders_complete, acceptances_complete, assignments_complete,
    )):
        raise ValueError("explicit source coverage required")
    if not isinstance(workflow_rows, (list, tuple)) or len(workflow_rows) > MAX_ROWS:
        raise ValueError("bounded assignment inventory required")
    assignments = {}
    for workflow in workflow_rows:
        if not isinstance(workflow, dict) or workflow.get("user_id") != owner_id:
            raise ValueError("preparation assignment tenant scope mismatch")
        number = workflow.get("order_number")
        if not _id(number):
            raise ValueError("missing assignment order number")
        if number in assignments:
            raise ValueError("ambiguous preparation assignment for order")
        raw = workflow.get("last_preparation_assignment")
        if raw is not None and not isinstance(raw, dict):
            raise ValueError("corrupt preparation assignment")
        if isinstance(raw, dict):
            employee = raw.get("responsible_employee_id")
            if not _id(employee) or not _id(raw.get("batch_id")):
                raise ValueError("incomplete assigned preparation file")
            assignments[number] = employee.strip()
        else:
            assignments[number] = None
    bound = []
    for item in order_items:
        if not isinstance(item, dict) or item.get("owner_id") != owner_id:
            raise ValueError("source order owner mismatch")
        number = item.get("order_number")
        if not _id(number):
            raise ValueError("order number required for workflow linkage")
        assigned = assignments.get(number)
        if _id(item.get("assigned_employee_id")) and item["assigned_employee_id"] != assigned:
            raise ValueError("inline assignment conflicts with workflow source")
        bound.append({**item, "assigned_employee_id": assigned})
    return customer_order_supplier_receipt_gaps(
        bound, supplier_acceptances, owner_id=owner_id,
        allowed_receiving_statuses=allowed_receiving_statuses,
        orders_complete=orders_complete,
        acceptances_complete=acceptances_complete,
        assignment_inventory_complete=assignments_complete,
    )
