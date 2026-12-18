"""Read-only saved Mezan V2 supplier-payment operation exceptions.

The native supplier_payment_service is the *only* payment/journal writer.
This independent monitor observes a bounded owner-scoped set of saved
operation statuses and never retries, approves or posts a payment. A pending,
failed or recovery-required operation is NOT proof of a missing journal. An
empty partial result is NOT evidence all supplier payments were recorded.

This collector MUST NOT be mounted in finance pages or startup hooks.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

import re

COLLECTION = "mz2_supplier_payment_operations"
CATEGORY = "supplier_payments"
MAX_ROWS = 300
OP_ID = re.compile(r"supplier-payment:[0-9a-f]{64}\Z")
STATES = frozenset({"pending", "failed", "recovery_required"})
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1,
    "supplier_entity_id": 1, "status": 1,
}

LABELS = {
    "pending": (
        "awaiting_execution",
        "supplier_payment_operation_pending",
        "سداد مورد محفوظ ولم تنتهِ معالجته؛ ليس دليلًا على فقدان قيد",
    ),
    "failed": (
        "needs_review",
        "supplier_payment_operation_failed",
        "فشلت محاولة سداد المورد المحفوظة؛ راجع السبب في مسار السداد الحالي",
    ),
    "recovery_required": (
        "needs_review",
        "supplier_payment_operation_recovery_required",
        "نتيجة سداد المورد غير محسومة؛ راجع القيد القائم قبل أي إعادة",
    ),
}


def prepared_saved_supplier_payment_cases(rows, *, owner_id):
    """Project only redacted, partial-source exceptions from saved operations.

    No monetary obligation, approved transfer, or posted GL effect is inferred
    from operation status. Never copy request payload, bank/employee identity,
    notes, error messages or supplier information to monitor findings.
    """
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
        raise ValueError("supplier payment monitor owner invalid")
    if not isinstance(rows, (tuple, list)) or len(rows) > MAX_ROWS:
        raise ValueError("supplier payment monitor source unbounded")
    findings, seen = [], set()
    for record in rows:
        if not isinstance(record, dict) or record.get("user_id") != owner_id:
            raise ValueError("supplier payment monitor tenant mismatch")
        operation_id = record.get("id")
        if (not isinstance(operation_id, str)
                or not OP_ID.fullmatch(operation_id)
                or operation_id in seen):
            raise ValueError("supplier payment monitor identity invalid")
        seen.add(operation_id)
        supplier_id = record.get("supplier_entity_id")
        if (not isinstance(supplier_id, str) or not supplier_id.strip()
                or len(supplier_id) > 200):
            raise ValueError("supplier payment monitor supplier identity missing")
        status = record.get("status")
        if status not in STATES:
            # A succeeded operation must be checked separately against a
            # committed journal inventory. Never treat a succeeded marker
            # as proof that all payments are accounted for.
            raise ValueError("supplier payment monitor status unexpected")
        public_status, reason_code, reason_label = LABELS[status]
        findings.append({
            **identity_fields(owner_id, "payment", operation_id, "supplier", supplier_id),
            "source_id": operation_id,
            "reference": "عملية سداد " + operation_id[-12:],
            "source_type": "saved_mz2_supplier_payment_operation",
            "status": public_status,
            "reason_code": reason_code,
            "reason_label": reason_label,
        })
    return {
        "category": CATEGORY,
        "coverage": "partial",
        "count": None,
        "observed_count": len(findings),
        "findings": findings,
        "source_reads_performed": True,
        "financial_posting_performed": False,
        "provenance": "mz2_saved_supplier_payment_operations_not_posted_effect_inventory",
    }


async def collect_saved_supplier_payment_cases(db, owner_id):
    """Unscheduled, owner-bound, bounded Mongo projection. READ ONLY."""
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
        raise ValueError("supplier payment monitor owner invalid")
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "status": {"$in": sorted(STATES)}},
        FIELDS,
        max_time_ms=1500,
    ).sort([("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("supplier payment monitor cursor truncated")
    return prepared_saved_supplier_payment_cases(rows, owner_id=owner_id)
