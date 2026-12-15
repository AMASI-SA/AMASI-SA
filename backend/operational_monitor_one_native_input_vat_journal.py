"""One-invoice, opt-in, owner-authenticated READ-ONLY native VAT/GL proof.

A separate monitor-only drilldown, NEVER mounted into the financial writer,
FastAPI routes, saved-source worker, page mount or scheduled scanner. The
operator must explicitly enable a new default-OFF switch AND supply an
owner-bound authorization callback; reading one invoice does not attest full
supplier/VAT or source/ledger inventory completeness.

Uses canonical supplier_native_invoice_v2.verify_native_invoice to check
persisted source, sealed V2 journal, immutable audit, invoice digest and
reversal evidence. Independently compares its INPUT_VAT debit leg against
the exact owner-confirmed tax amount, entity and original journal identity.
No invoice, supplier, employee, bank, attachment or journal data is emitted.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import os

FLAG = "MEZAN_MONITOR_ONE_NATIVE_VAT_LEDGER_READ_ENABLED"
INVOICES = "mezan_supplier_invoices_v2"
SESSIONS = "mezan_supplier_receiving_sessions_v1"
CONTRACT = "mz2_supplier_invoice_v1"
MAX_SOURCE_BYTES = 262144
MAX_JOURNAL_LEGS = 1000
SOURCE_FIELDS = {
    "_id": 0, "id": 1, "user_id": 1, "session_id": 1,
    "supplier_id": 1, "status": 1, "experiment_mode": 1,
    "approved_at": 1, "approved_by": 1,
    "currency": 1, "lines": 1, "subtotal_halalas": 1,
    "total_halalas": 1, "piece_count": 1, "line_count": 1,
    "purchase_tax": 1, "mz2_effective_at": 1,
    "mz2_close_payload_hash": 1, "mz2_debit_mapping_snapshots": 1,
    "mz2_financial_contract": 1, "mz2_txn_group_id": 1,
}
SESSION_FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "status": 1,
    "supplier_id": 1, "supplier_invoice_id": 1,
}


def enabled():
    return os.environ.get(FLAG, "") == "1"


def _id(s):
    return (
        type(s) is str and 0 < len(s) <= 256
        and s == s.strip() and all(ord(c) >= 32 and ord(c) != 127 for c in s)
    )


def _digest(row):
    if type(row) is not dict:
        raise ValueError("one native VAT proof source unavailable")
    serialized = json.dumps(
        row, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        default=str, allow_nan=False,
    ).encode("utf-8")
    if len(serialized) > MAX_SOURCE_BYTES:
        raise ValueError("one native VAT proof document over bound")
    return sha256(serialized).hexdigest()


def _result(owner, invoice_id, status, code, label, *, matched=False):
    opaque = sha256(
        ("\0".join(("native-input-vat-committed-effect-v1", owner, invoice_id))).encode()
    ).hexdigest()
    return {
        "enabled": True,
        "category": "taxes",
        "scope": "one_native_supplier_input_vat",
        "coverage": "partial",
        "status": status,
        "reason_code": code,
        "reason_label": label,
        "source_id": "native-vat-effect:" + opaque,
        "source_reads_performed": True,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "one_journal_verified": bool(matched),
        "count": None,
        "financial_posting_performed": False,
        "writes_performed": False,
    }


def _tax_leg_matches(invoice, journal, verification, invoice_digest):
    """Pure bounded cross-proof: immutable group, invoice and INPUT_VAT debit."""
    if (type(verification) is not dict or verification.get("verified") is not True
            or type(journal) is not dict
            or type(journal.get("group")) is not dict
            or type(journal.get("entries")) is not list
            or len(journal["entries"]) > MAX_JOURNAL_LEGS):
        return False
    group = journal["group"]
    tax = invoice.get("purchase_tax")
    if type(tax) is not dict:
        return False
    amount = tax.get("amount_halalas")
    if type(amount) is not int or amount <= 0:
        return False
    if (
        group.get("txn_group_id") != invoice.get("mz2_txn_group_id")
        or group.get("idempotency_key") != "supplier-native-invoice:" + invoice["id"]
        or group.get("txn_type") != "supplier_invoice"
        or group.get("source") != CONTRACT
        or group.get("content_hash") != verification.get("content_hash")
        or type(group.get("metadata")) is not dict
        or group["metadata"].get("supplier_invoice_id") != invoice["id"]
        or group["metadata"].get("invoice_contract") != CONTRACT
        or group["metadata"].get("invoice_digest") != invoice_digest
    ):
        return False
    vat = [leg for leg in journal["entries"] if leg.get("leg_key") == "input-vat"]
    if len(vat) != 1:
        return False
    entry = vat[0]
    return (
        entry.get("txn_group_id") == group["txn_group_id"]
        and entry.get("entity_type") == "tax"
        and entry.get("entity_id") == tax.get("entity_id")
        and entry.get("sub_account") == "input_vat"
        and entry.get("entry_type") == "supplier_invoice"
        and entry.get("side") == "debit"
        and type(entry.get("amount_minor")) is not bool
        and isinstance(entry.get("amount_minor"), int)
        and entry["amount_minor"] == amount
    )


async def read_one_native_input_vat_journal(
    db, *, owner_id, bound_owner_id, authorize_owner, invoice_id,
):
    """Explicit opt-in owner-only, one-invoice read; no journal/receipt writes.

    The caller must supply bound_owner_id and authorize_owner obtained from
    server-side owner session. Never accept either from a browser payload.
    If any source or financial verification fails, the result requests human
    review, never asserts a missing committed financial journal. A matching
    single invoice does NOT upgrade the category/global coverage from partial.
    """
    if not enabled():
        return {
            "enabled": False, "source_reads_performed": False,
            "financial_posting_performed": False, "writes_performed": False,
        }
    if (not _id(owner_id) or owner_id != bound_owner_id
            or not _id(invoice_id) or not callable(authorize_owner)):
        raise ValueError("native input VAT owner/invoice binding invalid")
    if await authorize_owner() != owner_id:
        raise ValueError("native input VAT owner authorization denied")

    async def authorized_result(*args, **kwargs):
        # No source-derived result may outlive owner permission, including early exits.
        if await authorize_owner() != owner_id:
            raise ValueError("native VAT owner authorization revoked")
        return _result(*args, **kwargs)

    async def read_invoice():
        return await db[INVOICES].find_one(
            {"user_id": owner_id, "id": invoice_id},
            SOURCE_FIELDS, max_time_ms=1500,
        )

    invoice = await read_invoice()
    if invoice is None:
        return await authorized_result(
            owner_id, invoice_id, "source_unavailable",
            "native_vat_invoice_not_available",
            "لم يُعثر على فاتورة ضريبة مدخلات ضمن هوية المالك المحددة",
        )
    source_before = _digest(invoice)
    if (invoice.get("user_id") != owner_id or invoice.get("id") != invoice_id
            or invoice.get("experiment_mode") is not False):
        raise ValueError("native input VAT source identity mismatch")
    if (type(invoice.get("purchase_tax")) is not dict
            or invoice["purchase_tax"].get("treatment") != "INPUT_VAT"):
        return await authorized_result(
            owner_id, invoice_id, "source_unavailable",
            "native_vat_source_tax_contract_unverified",
            "الفاتورة لا تحمل إثبات ضريبة مدخلات أصليًا قابلًا للتحقق",
        )
    if invoice.get("status") != "payable_posted":
        return await authorized_result(
            owner_id, invoice_id, "awaiting_approval",
            "native_vat_invoice_not_finalized",
            "فاتورة ضريبة المدخلات لم تستوفِ حالة الاعتماد المالي النهائي",
        )
    gid = invoice.get("mz2_txn_group_id")
    sid = invoice.get("session_id")
    if (not _id(sid) or not _id(gid)
            or invoice.get("mz2_financial_contract") != CONTRACT):
        return await authorized_result(
            owner_id, invoice_id, "needs_review",
            "native_vat_group_link_unverified",
            "رابط القيد المختوم للفاتورة غير مكتمل؛ راجع الدفتر قبل أي إعادة",
        )

    async def read_session():
        return await db[SESSIONS].find_one(
            {"user_id": owner_id, "id": sid},
            SESSION_FIELDS, max_time_ms=1500,
        )

    session = await read_session()
    if session is None:
        return await authorized_result(
            owner_id, invoice_id, "source_unavailable",
            "native_vat_receiving_session_unavailable",
            "جلسة استلام المورد الأصلية غير متاحة للتحقق",
        )
    session_before = _digest(session)
    if session.get("user_id") != owner_id or session.get("id") != sid:
        raise ValueError("native VAT receiving session identity mismatch")

    matched = False
    try:
        # Canonical native source/journal/digest/reversal checker.
        from supplier_native_invoice_v2 import (
            verify_native_invoice, invoice_digest,
        )
        from accounting_ledger_v2 import (
            get_journal_v2, verify_journal_v2,
        )
        await verify_native_invoice(
            db, invoice=invoice, session=session, mongo_session=None,
        )
        # Recheck the exact sealed group after the native verifier, and
        # explicitly ensure an INPUT_VAT debit equals the original source
        # tax entity and integer halalas. Neither operation writes.
        journal = await get_journal_v2(
            db, user_id=owner_id, txn_group_id=gid,
        )
        verified = await verify_journal_v2(
            db, user_id=owner_id, txn_group_id=gid,
        )
        matched = _tax_leg_matches(
            invoice, journal, verified, invoice_digest(invoice),
        )
    except Exception:
        # Missing, corrupt, reversed or temporarily unreadable journal is
        # NOT proof of an unposted entry; never leak original exception/PII.
        matched = False

    # A concurrent source change/revoked permission cannot be silently
    # reported as a verified journal. This drilldown does not claim a
    # transactional snapshot across invoice, session and sealed ledger.
    if await authorize_owner() != owner_id:
        raise ValueError("native VAT owner authorization revoked")
    after_invoice = await read_invoice()
    after_session = await read_session()
    if _digest(after_invoice) != source_before or _digest(after_session) != session_before:
        raise ValueError("native input VAT source changed during verification")

    if not matched:
        return await authorized_result(
            owner_id, invoice_id, "needs_review",
            "native_vat_committed_effect_unverified",
            "تعذر تأكيد تطابق فاتورة المورد وضريبة المدخلات مع القيد المختوم؛ يلزم مراجعة الأصل",
        )
    return await authorized_result(
        owner_id, invoice_id, "verified",
        "native_vat_one_journal_tax_leg_matched",
        "تطابق بند ضريبة المدخلات مع قيد المورد المختوم في الفحص الحالي فقط",
        matched=True,
    )
