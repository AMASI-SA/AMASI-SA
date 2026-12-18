"""Partial owner-scoped review of saved employee *salary advances* only.

Source: existing liabilities(kind=salary_advance). Native liability workflow
records expected_amount == paid_amount when cash leaves the bank and advances
consumed_amount through salary deductions. An open advance is a NORMAL
receivable from the employee, not overdue salary or missing GL.

This optional saved monitor does not read bank payments or posted journals,
create/repay/consume an advance, or imply every employee custody record is
included. Cash custody/grants and transfers use other source workflows.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from decimal import Decimal, InvalidOperation
from hashlib import sha256

CATEGORY = "custody"
COLLECTION = "liabilities"
MAX_ROWS = 350
MAX_MONEY = Decimal("999999999999.99")
CENT = Decimal("0.01")
ADVANCE_STATES = frozenset({"open", "fully_consumed"})
SOURCE_KIND = "salary_advance"
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "kind": 1,
    "employee_salary_id": 1, "status": 1,
    "advance_status": 1, "expected_amount": 1,
    "paid_amount": 1, "consumed_amount": 1,
}


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value.strip() == value
            and all(ord(ch) >= 32 and ord(ch) != 127 for ch in value))


def _money(value):
    if value is None or isinstance(value, bool) or type(value) not in (
        int, float, str, Decimal,
    ):
        raise ValueError("salary advance amount invalid")
    try:
        result = Decimal(str(value))
        if result.is_finite() and 0 <= result <= MAX_MONEY and (
            result == result.quantize(CENT)
        ):
            return result
    except (InvalidOperation, ValueError, ArithmeticError):
        pass
    raise ValueError("salary advance amount invalid")


def prepared_saved_employee_advance_review(rows, *, owner_id):
    """Review ONLY saved salary-advance invariants, not actual GL payment."""
    if not _id(owner_id) or type(rows) not in (tuple, list) or len(rows) > MAX_ROWS:
        raise ValueError("employee advance owner or scope invalid")
    seen, findings = set(), []
    for row in rows:
        if (type(row) is not dict or row.get("user_id") != owner_id
                or row.get("kind") != SOURCE_KIND):
            raise ValueError("employee advance source or owner invalid")
        ident, employee = row.get("id"), row.get("employee_salary_id")
        if not _id(ident) or ident in seen or not _id(employee):
            raise ValueError("employee advance identity invalid")
        seen.add(ident)
        original = _money(row.get("expected_amount"))
        paid = _money(row.get("paid_amount"))
        consumed = _money(row.get("consumed_amount", 0))
        state = row.get("advance_status")
        status = row.get("status")
        if state not in ADVANCE_STATES or status not in {
            "unpaid", "partial", "paid"
        }:
            kind, code, label = (
                "source_unavailable", "employee_advance_saved_state_unverified",
                "حالة السلفة المحفوظة غير قابلة للتحقق؛ راجع المصدر دون إنشاء دفعة",
            )
        elif original <= 0 or paid != original or consumed > original:
            kind, code, label = (
                "needs_review", "employee_advance_payment_or_consumption_conflict",
                "قيم تسليم السلفة أو ما خُصم منها لا تتطابق؛ راجع السجل البنكي الأصلي",
            )
        elif status != "paid":
            kind, code, label = (
                "needs_review", "employee_advance_payment_status_conflict",
                "السلفة المحفوظة لا تظهر بحالة مدفوعة رغم تسجيل مبلغ التسليم",
            )
        elif (state == "fully_consumed" and consumed + CENT < original
              or state == "open" and consumed + CENT >= original):
            kind, code, label = (
                "needs_review", "employee_advance_consumption_state_conflict",
                "حالة إقفال السلفة لا تطابق مقدار ما خُصم منها؛ راجع التسويات",
            )
        else:
            # A normally open (or fully consumed) advance is NOT an alert.
            # Neither status attests a committed bank/GL journal.
            continue
        opaque = sha256(("\0".join(("salary-advance-review-v1", owner_id, ident))).encode()).hexdigest()
        findings.append({
            **identity_fields(owner_id, "advance", ident, "employee_salary", employee),
            "source_id": "employee-advance:" + opaque,
            "reference": "سلفة موظف / " + opaque[:12],
            "source_type": "saved_employee_salary_advance",
            "status": kind, "reason_code": code, "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_salary_advance_consistency_not_all_custody_or_gl",
    }


async def collect_saved_employee_advance_review(db, owner_id):
    """Optional owner-bound worker-only read, no original bank/GL access."""
    if not _id(owner_id):
        raise ValueError("employee advance monitor owner invalid")
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "kind": SOURCE_KIND},
        FIELDS, max_time_ms=1500,
    ).sort([("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("employee advance source truncated")
    return prepared_saved_employee_advance_review(rows, owner_id=owner_id)
