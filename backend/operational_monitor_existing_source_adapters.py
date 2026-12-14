"""Read-only adapters for existing supplier comparison and driver receipt evidence.

These helpers accept certified bounded inputs, not live database connections.
No posting, source refresh, bank proof approval, or financial mutation.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

MAX_INVOICES = 2000
MAX_REVIEWS = 2000


def _money(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("monitor amount missing")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as error:
        raise ValueError("monitor amount invalid") from error
    if (not number.is_finite() or number < 0 or
            number != number.quantize(Decimal("0.01"))):
        raise ValueError("monitor amount invalid")
    return format(number, ".2f")


def supplier_invoice_findings(comparison, *, owner_id, source_complete):
    """Normalize existing operational_supplier_reconciliation comparison.

    A clean difference does not approve opening coverage or authorize an
    invoice to post. The approved invoice's effect is checked elsewhere.
    """
    if not isinstance(owner_id, str) or not owner_id:
        raise ValueError("monitor owner missing")
    if type(source_complete) is not bool or not isinstance(comparison, dict):
        raise ValueError("supplier comparison invalid")
    if (comparison.get("schema") != "supplier_invoice_readonly_comparison_v1"
            or comparison.get("owner_id") != owner_id
            or comparison.get("posting_allowed") is not False
            or not isinstance(comparison.get("rows"), list)
            or len(comparison["rows"]) > MAX_INVOICES
            or not isinstance(comparison.get("issues"), list)):
        raise ValueError("supplier comparison scope/integrity invalid")
    findings, seen = [], set()
    uncertain = not (source_complete and comparison.get("arithmetic_complete") is True
                     and comparison.get("opening_coverage_verified") is True
                     and not comparison["issues"])
    for row in comparison["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("invoice_id"), str):
            raise ValueError("supplier comparison row invalid")
        invoice_id = row["invoice_id"]
        if not invoice_id or invoice_id in seen:
            raise ValueError("supplier invoice duplicate identity")
        seen.add(invoice_id)
        reason = row.get("reason")
        issues = row.get("issues") or []
        if not isinstance(issues, list):
            raise ValueError("supplier comparison row issues invalid")
        if reason == "already_matched" and not issues:
            continue
        if reason in {"missing_invoice", "partially_counted_invoice"} and not issues:
            difference = _money(row.get("difference"))
            if Decimal(difference) == 0:
                uncertain = True
                continue
            opening_verified = comparison.get("opening_coverage_verified") is True
            findings.append({
                "source_type": "approved_supplier_invoice", "source_id": invoice_id,
                "reference": str(row.get("invoice_number") or invoice_id),
                # A proposed missing amount is not an actual missing payable
                # until pre-opening coverage and source effects are certified.
                "status": (
                    "not_posted" if reason == "missing_invoice" else "partial_posting"
                ) if opening_verified else "needs_review",
                "reason_code": "supplier_invoice_effect_missing" if opening_verified
                               else "supplier_invoice_opening_coverage_review",
                "reason_label": "فاتورة مورد معتمدة لم يكتمل إثبات قيدها" if opening_verified
                                else "راجع تغطية الرصيد الافتتاحي قبل اعتبار الفاتورة غير مسجلة",
                "amount": difference, "currency": "SAR",
                "business_date": str(row.get("approved_at") or "")[:10],
                "expected_effect": "supplier_invoice_payable",
            })
        else:
            uncertain = True
            findings.append({
                "source_type": "approved_supplier_invoice", "source_id": invoice_id,
                "reference": str(row.get("invoice_number") or invoice_id),
                "status": "needs_review", "reason_code": "supplier_invoice_source_conflict",
                "reason_label": "بيانات فاتورة المورد أو مطابقتها تحتاج مراجعة",
                "currency": "SAR",
            })
    return {
        "category": "suppliers", "coverage": "partial" if uncertain else "complete",
        "count": None if uncertain else len(findings), "observed_count": len(findings),
        "findings": findings, "source_reads_performed": False,
        "financial_posting_performed": False,
    }


def driver_receipt_findings(reviews, *, owner_id, source_complete,
                            effect_ids=None, effects_complete=False):
    """Pending manager approval is distinct from absent accounting effect.

    effect_ids must derive from validated_review_facts and both the correct
    existing operational bank/receivable effect, never a pending job marker.
    """
    if (not isinstance(owner_id, str) or not owner_id or type(source_complete) is not bool
            or type(effects_complete) is not bool or not isinstance(reviews, (list, tuple))
            or len(reviews) > MAX_REVIEWS):
        raise ValueError("driver receipt source invalid")
    if effect_ids is None:
        effect_ids = set()
    if not isinstance(effect_ids, (set, frozenset)) or len(effect_ids) > MAX_REVIEWS:
        raise ValueError("driver receipt effect inventory invalid")
    findings, seen = [], set()
    uncertain = not (source_complete and effects_complete)
    for row in reviews:
        if not isinstance(row, dict) or row.get("user_id") != owner_id:
            raise ValueError("driver receipt owner conflict")
        rid, order = row.get("id"), row.get("order_number")
        if not isinstance(rid, str) or not rid or not isinstance(order, (str, int)) or not str(order):
            raise ValueError("driver receipt identity invalid")
        if rid in seen:
            raise ValueError("driver receipt duplicate")
        seen.add(rid)
        method = row.get("payment_method")
        status = row.get("status")
        if status in {"rejected", "cancelled"}:
            continue
        if method not in {"bank_transfer", "card_terminal"} or status not in {"pending", "approved"}:
            uncertain = True
            findings.append({
                "source_type": "driver_payment_review", "source_id": rid,
                "reference": str(order), "status": "source_unavailable",
                "reason_code": "driver_review_status_unverified",
                "reason_label": "تعذر تحديد حالة اعتماد تحصيل الموصل",
            })
            continue
        if status == "approved":
            if not effects_complete:
                uncertain = True
                findings.append({
                    "source_type": "driver_payment_review", "source_id": rid,
                    "reference": str(order), "status": "source_unavailable",
                    "reason_code": "driver_committed_effect_coverage_unverified",
                    "reason_label": "تم اعتماد الإيصال ولكن مطابقة الأثر المالي لم تكتمل",
                })
                continue
            if rid in effect_ids:
                continue
            findings.append({
                "source_type": "driver_payment_review", "source_id": rid,
                "reference": str(order), "status": "not_posted",
                "reason_code": "driver_approved_receipt_effect_missing",
                "reason_label": "الإيصال معتمد ولكن أثره المحاسبي غير مثبت",
                "expected_effect": "driver_bank_or_pos_receivable",
            })
            continue
        reference = row.get("receipt_reference")
        if not isinstance(reference, str) or not reference.strip():
            findings.append({
                "source_type": "driver_payment_review", "source_id": rid,
                "reference": str(order), "status": "needs_review",
                "reason_code": "driver_receipt_reference_missing",
                "reason_label": "إيصال الموصل لم يرفق أو لم يتم إثبات مرجعه",
            })
        else:
            findings.append({
                "source_type": "driver_payment_review", "source_id": rid,
                "reference": str(order), "status": "awaiting_approval",
                "reason_code": "driver_receipt_approval_pending",
                "reason_label": "إيصال شبكة أو تحويل بانتظار اعتماد المحاسب",
                "refund_reference": reference,
            })
    return {
        "category": "driver_receipts",
        "coverage": "partial" if uncertain else "complete",
        "count": None if uncertain else len(findings),
        "observed_count": len(findings),
        "findings": findings,
        "source_reads_performed": False, "financial_posting_performed": False,
    }
