"""Pure read-only projection adapter for accountant-recorded provider receipts.

This does not scan receipts, certify merchant-wide coverage, or write financial
journals/monitor generations. A future authenticated owner-only source producer
may supply independently checked receipt readbacks to this adapter and then
use the existing immutable monitoring projection publisher.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from hashlib import sha256
import re

CATEGORY = "settlements"
PROVIDERS = frozenset({"tabby", "tamara", "salla", "emkan"})
REASONS = {
    "posted_receipt_journal_evidence_absent": "سند قبض مرحّل دون دليل قيد محاسبي مطابق",
    "receipt_duplicate": "احتمال تكرار سند قبض للحوالة نفسها",
    "account_receipt_native_overlap": "قد تكون الحوالة مسجلة في مصدرين محاسبيين",
    "receipt_journal_reversed": "قيد سند القبض معكوس ويحتاج مراجعة",
    "receipt_journal_leg_conflict": "أطراف القيد لا تطابق سند القبض",
    "receipt_journal_totals_conflict": "مبالغ القيد لا تطابق كشف التسوية",
    "receipt_journal_link_invalid": "ربط سند القبض بالقيد يحتاج مراجعة",
    "statement_original_invalid": "ملف التسوية الأصلي غير قابل للتحقق",
    "receipt_read_unavailable": "مصدر السند غير متاح للتحقق حاليًا",
}
CODE = re.compile(r"[a-z][a-z0-9_]{1,100}\Z")
def _id(value):
    return (isinstance(value, str) and 0 < len(value) <= 160
            and value == value.strip() and all(ord(c) >= 32 for c in value))


def _amount(value):
    if not isinstance(value, str):
        return None
    try:
        amount = Decimal(value)
        if amount.is_finite() and 0 < amount <= Decimal("999999999999.99") and amount == amount.quantize(Decimal(".01")):
            return format(amount, ".2f")
    except (ValueError, InvalidOperation, ArithmeticError):
        pass
    return None


def project_one_provider_receipt(*, owner_id, receipt_id, readback):
    """Return bounded candidate findings without asserting completeness.

    Only source-proved statuses can mean a receipt is present or posted.
    `waiting_statement` never implies that the original receipt is absent;
    `linked` is pending review, NOT an already-missing journal.
    """
    if not _id(owner_id) or not _id(receipt_id) or not isinstance(readback, dict):
        raise ValueError("monitor receipt projection owner/identity invalid")
    base = {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": 0, "findings": [], "source_reads_performed": False,
        "financial_posting_performed": False, "source_full_inventory_verified": False,
    }
    if readback.get("enabled") is not True:
        return {**base, "coverage": "unavailable", "observed_count": None}

    status = readback.get("status")
    recorded = readback.get("receipt_recorded") is True
    if status in ("waiting_statement", "recorded_on_account") and recorded:
        return base
    # A source may display a posted marker even though the ledger journal is
    # missing or reversed. Never suppress it without independent journal and
    # preserved statement verification supplied by the trusted reader.
    if (status == "posted" and recorded
            and readback.get("statement_verified") is True
            and readback.get("journal_verified") is True):
        return base

    if status == "linked" and recorded and readback.get("statement_verified") is True:
        state = "pending_settlement"
        reason = "accountant_receipt_settlement_not_posted"
        label = "سند قبض مرتبط بكشف تسوية ولم يُرحّل بعد"
    elif status == "needs_review":
        state = "needs_review"
        reason = readback.get("reason_code")
        if not isinstance(reason, str) or not CODE.fullmatch(reason):
            reason = "provider_receipt_evidence_unverified"
        label = REASONS.get(reason, "سند قبض أو كشف تسوية يحتاج مطابقة")
    elif status == "source_unavailable":
        state = "source_unavailable"
        reason = "receipt_read_unavailable"
        label = REASONS[reason]
    else:
        # Never trust unknown or inconsistent readback statuses as proof of a
        # successful posting, a definitive missing entry or a certified zero.
        state = "needs_review"
        reason = "provider_receipt_state_unverified"
        label = "تعذر التحقق من حالة سند القبض"

    # Stable opaque row identity; no bank-message, phone or raw provider data.
    key = sha256(("\x00".join(("provider-bank-receipt-monitor-v1", owner_id, receipt_id))).encode()).hexdigest()
    finding = {
        "source_id": "provider-bank-receipt:" + key,
        "reference": receipt_id, "source_type": "accountant_provider_bank_receipt",
        "status": state, "reason_code": reason, "reason_label": label,
    }
    # A numeric amount is shown only when the independent native reader
    # validated the original receipt, its SAR currency and known provider.
    amount = _amount(readback.get("amount"))
    if recorded and amount and readback.get("currency") == "SAR" and readback.get("provider") in PROVIDERS:
        finding.update(amount=amount, currency="SAR")
    return {**base, "observed_count": 1, "findings": [finding]}
