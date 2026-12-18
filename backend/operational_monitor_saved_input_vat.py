"""Independent read-only purchase INPUT_VAT source consistency monitor.

Original Mezan V2 supplier invoice contract explicitly stores `purchase_tax`
with owner-confirmed INPUT_VAT, exact halalas, evidence-file ID and SHA256.
Its native financial writer stores the sealed journal group ID. This monitor
only observes the saved source metadata: NO original evidence file, invoice
posting, journal writer, ZATCA filing, VAT calculation or VAT GL read.

This represents one narrow tax SOURCE only; output-VAT, refunds, other
supplier tax, returns and filing reconciliation remain unconnected.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from hashlib import sha256
import re

CATEGORY = "taxes"
COLLECTION = "mezan_supplier_invoices_v2"
MAX_ROWS = 350
MAX_HALALAS = (2**63) - 1
CONTRACT = "mz2_supplier_invoice_v1"
HEX = re.compile(r"[0-9a-f]{64}\Z")
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1,
    "status": 1, "currency": 1, "experiment_mode": 1,
    "purchase_tax": 1, "subtotal_halalas": 1,
    "total_halalas": 1, "approved_at": 1,
    "mz2_financial_contract": 1, "mz2_txn_group_id": 1,
}
AWAITING = frozenset({"pending", "draft"})


def _id(value):
    return (type(value) is str and 0 < len(value) <= 256
            and value.strip() == value
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _halalas(value, *, allow_zero=False):
    return (type(value) is int
            and (0 if allow_zero else 1) <= value <= MAX_HALALAS)


def prepared_saved_purchase_input_vat_review(rows, *, owner_id):
    """Review native supplier input-VAT source state, not GL completeness."""
    if not _id(owner_id) or type(rows) not in (tuple, list) or len(rows) > MAX_ROWS:
        raise ValueError("input vat monitor owner/scope invalid")
    seen, findings = set(), []
    for row in rows:
        if (type(row) is not dict or row.get("user_id") != owner_id
                or row.get("experiment_mode") is not False):
            raise ValueError("input vat monitor owner or experiment invalid")
        rid = row.get("id")
        if not _id(rid) or rid in seen:
            raise ValueError("input vat source invoice identity invalid")
        seen.add(rid)
        tax = row.get("purchase_tax")
        if type(tax) is not dict:
            raise ValueError("input vat statement tax proof invalid")
        tax_valid = bool(
            tax.get("treatment") == "INPUT_VAT"
            and tax.get("confirmed") is True
            and _halalas(tax.get("amount_halalas"))
            and _id(tax.get("entity_id"))
            and _id(tax.get("evidence_file_id"))
            and type(tax.get("evidence_sha256")) is str
            and HEX.fullmatch(tax["evidence_sha256"])
        )
        amount = tax.get("amount_halalas")
        total = row.get("total_halalas")
        subtotal = row.get("subtotal_halalas")
        amounts_valid = (
            _halalas(subtotal, allow_zero=True)
            and _halalas(total)
            and _halalas(amount)
        )
        if not tax_valid or row.get("currency") != "SAR" or not amounts_valid:
            status, code, label = (
                "source_unavailable", "supplier_input_vat_evidence_unverified",
                "مستند ضريبة المدخلات أو عملة الفاتورة غير قابل للتحقق؛ راجع الأصل",
            )
        elif subtotal + amount != total:
            status, code, label = (
                "needs_review", "supplier_input_vat_invoice_arithmetic_conflict",
                "ضريبة المدخلات في الفاتورة لا تطابق فرق الإجمالي عن الأساس",
            )
        elif row.get("status") in AWAITING:
            status, code, label = (
                "awaiting_execution", "supplier_input_vat_invoice_not_finalized",
                "فاتورة مورد تتضمن ضريبة مدخلات لم يكتمل اعتمادها؛ لا تنشئ قيدًا",
            )
        elif row.get("status") != "payable_posted":
            status, code, label = (
                "source_unavailable", "supplier_input_vat_approval_state_unknown",
                "حالة فاتورة ضريبة المدخلات غير معروفة في مسار الاعتماد",
            )
        elif (row.get("mz2_financial_contract") != CONTRACT
              or not _id(row.get("mz2_txn_group_id"))
              or row.get("approved_at") is None):
            status, code, label = (
                "needs_review", "supplier_input_vat_posted_group_link_unverified",
                "فاتورة ضريبة مدخلات موسومة مرحّلة وربط مجموعة القيد غير مكتمل؛ راجع الدفتر الأصلي",
            )
        else:
            # Correct metadata is NOT proof that the original source file or
            # exact sealed input_vat debit leg has been independently read.
            continue
        opaque = sha256(("\0".join(("saved-input-vat-review-v1", owner_id, rid))).encode()).hexdigest()
        findings.append({
            **identity_fields(owner_id, "invoice", rid),
            "source_id": "supplier-input-vat:" + opaque,
            "reference": "ضريبة فاتورة / " + opaque[:12],
            "source_type": "saved_supplier_native_input_vat",
            "status": status, "reason_code": code, "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_native_purchase_input_vat_not_all_tax_or_posted_gl",
    }


async def collect_saved_purchase_input_vat_review(db, owner_id):
    """Optional saved-monitor worker: owner-only projected read, no writes."""
    if not _id(owner_id):
        raise ValueError("input vat monitor owner invalid")
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "experiment_mode": False,
         "purchase_tax.treatment": "INPUT_VAT"},
        FIELDS, max_time_ms=1500,
    ).sort([("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("input vat saved source truncated")
    return prepared_saved_purchase_input_vat_review(rows, owner_id=owner_id)
