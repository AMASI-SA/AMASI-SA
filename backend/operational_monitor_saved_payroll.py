"""Read-only salary-liability review for the independent Mezan monitor.

The EXISTING liabilities workflow owns monthly Employee OS salary generation,
advance application and salary payments. It stores salary `liabilities` rows
with expected_amount, paid_amount, advance_deducted, status and due_date.
This collector observes ONLY those SAVED rows; it cannot prove a bank
payment, a posted general_ledger journal, or complete payroll obligations.

An overdue salary is a work queue, NOT evidence of an unposted GL entry.
The actual accrual calculation can be dynamic and may not need a journal.
Never invoke salary generators, POST /pay, account transactions or ledger.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from zoneinfo import ZoneInfo

CATEGORY = "payroll"
SOURCE = "liabilities"
MAX_ROWS = 350
RIYADH = ZoneInfo("Asia/Riyadh")
STATES = frozenset({"unpaid", "partial", "paid"})
CENT = Decimal("0.01")
MAX_MONEY = Decimal("999999999999.99")
FIELDS = {
    "_id": 0, "id": 1, "user_id": 1, "kind": 1,
    "employee_salary_id": 1, "status": 1,
    "expected_amount": 1, "paid_amount": 1,
    "advance_deducted": 1, "due_date": 1,
}


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value == value.strip()
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value))


def _money(value):
    if value is None or isinstance(value, bool) or not isinstance(
        value, (str, int, float, Decimal)
    ):
        raise ValueError("salary liability money invalid")
    try:
        v = Decimal(str(value))
        if v.is_finite() and 0 <= v <= MAX_MONEY and v == v.quantize(CENT):
            return v
    except (ValueError, InvalidOperation, ArithmeticError):
        pass
    raise ValueError("salary liability money invalid")


def _date(value):
    if type(value) is not str or len(value) != 10:
        raise ValueError("salary liability date invalid")
    try:
        d = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("salary liability date invalid") from exc
    if d.isoformat() != value:
        raise ValueError("salary liability date noncanonical")
    return d


def prepared_saved_payroll_review(rows, *, owner_id, as_of_date):
    """Only classify saved obligation status and due-date inconsistencies."""
    if not _id(owner_id) or type(rows) not in (tuple, list) or len(rows) > MAX_ROWS:
        raise ValueError("payroll monitor owner or source scope invalid")
    today = _date(as_of_date)
    seen, findings = set(), []
    for row in rows:
        if (type(row) is not dict or row.get("user_id") != owner_id
                or row.get("kind") != "salary"):
            raise ValueError("payroll liability owner or kind invalid")
        uid, employee, status = (
            row.get("id"), row.get("employee_salary_id"), row.get("status")
        )
        if (not _id(uid) or uid in seen or not _id(employee)
                or status not in STATES):
            raise ValueError("payroll liability identity or status invalid")
        seen.add(uid)
        due = _date(row.get("due_date"))
        expected = _money(row.get("expected_amount"))
        paid = _money(row.get("paid_amount"))
        advance = _money(row.get("advance_deducted", 0))
        actual_status = (
            "paid" if expected <= 0 or paid + CENT >= expected
            else "unpaid" if paid <= 0 else "partial"
        )
        if advance > paid + CENT or paid > expected + CENT:
            label, reason, out_state = (
                "قيم سداد الراتب وخصم السلفة غير متسقة؛ راجع الالتزام دون إعادة صرف",
                "salary_liability_paid_or_advance_conflict", "needs_review",
            )
        elif actual_status != status:
            label, reason, out_state = (
                "حالة التزام الراتب لا تطابق المبالغ المحفوظة؛ يلزم تصحيح المصدر بعد مراجعة المحاسب",
                "salary_liability_status_amount_conflict", "needs_review",
            )
        elif due < today and expected - paid > CENT:
            label, reason, out_state = (
                "راتب مستحق متأخر عن موعده؛ هذه متابعة سداد وليست إثبات قيد مفقود",
                "salary_liability_overdue_unpaid", "awaiting_execution",
            )
        else:
            continue
        key = sha256(("\0".join(("payroll-saved-review-v1", owner_id, uid))).encode()).hexdigest()
        findings.append({
            "source_id": "salary-liability:" + key,
            "reference": "راتب " + due.isoformat() + " / " + key[:8],
            "source_type": "saved_salary_liability_review",
            "status": out_state, "reason_code": reason, "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_salary_liability_only_no_bank_or_gl_effect_proof",
    }


async def collect_saved_payroll_review(db, owner_id):
    """Unscheduled bounded owner-scoped metadata read, no payroll/GL writes."""
    if not _id(owner_id):
        raise ValueError("payroll monitor owner invalid")
    cursor = db[SOURCE].find(
        {"user_id": owner_id, "kind": "salary",
         "status": {"$in": sorted(STATES)}},
        FIELDS, max_time_ms=1500,
    ).sort([("due_date", -1), ("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("payroll monitor source truncated")
    return prepared_saved_payroll_review(
        rows, owner_id=owner_id,
        as_of_date=datetime.now(RIYADH).date().isoformat(),
    )
