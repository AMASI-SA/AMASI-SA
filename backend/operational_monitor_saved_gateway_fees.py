"""Independent saved provider statement *fee review* monitor (partial only).

Sources: the EXISTING owner-scoped, sealed operational provider statement
metadata and stored review summaries; NEVER a payment-method estimate. This
does not compare original fee lines to committed GL debits. It detects
fee-bearing statement review gaps, not certified *unposted* fees or a complete
merchant fee inventory. No imported XLSX bytes or raw payout references read.

This adapter is only called from the separately enabled saved-monitor worker.
No source refresh, bank transfer, journal posting, or scheduler is added here.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from decimal import Decimal, InvalidOperation

from operational_monitor_saved_statements import (
    COLLECTION, SUMMARIES, MAX_STATEMENTS, FIELDS, PROVIDERS,
    prepared_saved_statement_reviews,
)

CATEGORY = "gateway_fees"
CENT = Decimal("0.01")
MAX_MONEY = Decimal("999999999999.99")
FEE_KEYS = ("fee_net", "fee_vat", "fee_total", "payout_fee_total")


def _money(value):
    # Strings only: never turn missing, approximate, NaN or bool into zero.
    if type(value) is not str:
        return None
    try:
        amount = Decimal(value)
        if amount.is_finite() and abs(amount) <= MAX_MONEY and (
            amount == amount.quantize(CENT)
        ):
            return amount
    except (ValueError, InvalidOperation, ArithmeticError):
        pass
    return None


def prepared_saved_gateway_fee_reviews(snapshot, documents, *, owner_id):
    """Fee-scoped projection of the EXISTING statement review inventory.

    The shared saved statement projection validates owner identity, source
    metadata hash, bounded document count, and summary row counts. No
    statement row/fee posting is inferred by this adapter.
    """
    reviewed = prepared_saved_statement_reviews(
        snapshot, documents, owner_id=owner_id
    )
    review_by_id = {
        row["source_id"]: row
        for row in reviewed["findings"]
    }
    findings = []
    for doc in documents:
        meta = doc["metadata"]  # already verified by shared projection
        statement_id, provider = meta["id"], meta["provider"]
        totals = meta.get("totals")
        fee_values = (
            {key: _money(totals.get(key)) for key in FEE_KEYS}
            if type(totals) is dict else None
        )
        usable = (
            meta.get("native_currency") == "SAR"
            and fee_values is not None
            and all(value is not None for value in fee_values.values())
            and fee_values["fee_net"] + fee_values["fee_vat"]
                == fee_values["fee_total"]
        )
        # A corrupted fee subtotal or unavailable FX/currency is not
        # permissible evidence of a zero fee even if the saved review
        # summary reports matched rows.
        if not usable:
            status = "source_unavailable"
            code = "provider_statement_fee_source_unverified"
            label = "بيانات عمولة الكشف أو عملتها غير مكتملة؛ راجع أصل الكشف دون إنشاء قيد"
        elif not (fee_values["fee_total"] or fee_values["payout_fee_total"]):
            # Explicit zero fees IN THIS SAVED STATEMENT ONLY; not a certified
            # assertion that all orders/platforms had no fees.
            continue
        else:
            issue = review_by_id.get(statement_id)
            if issue is None:
                # Reviewed summary carries no unresolved rows; this still
                # does NOT certify exact GL recognition for its fees.
                continue
            if issue["status"] == "source_unavailable":
                status = "source_unavailable"
                code = "provider_statement_fee_review_invalid"
                label = "ملخص مراجعة عمولة الكشف غير متسق؛ يلزم فحص المصدر المحفوظ"
            else:
                status = "needs_review"
                code = "provider_statement_fee_review_pending"
                label = "كشف يتضمن رسوم بوابة دفع ولم تكتمل مراجعته؛ قد يظهر أيضًا بقسم التسويات"
        findings.append({
            **identity_fields(owner_id, "statement", statement_id, "provider", provider),
            # Immutable saved statement ID, not bank reference or order ID.
            "source_id": "gateway-fee-review:" + statement_id,
            "reference": "كشف رسوم " + provider + " " + statement_id[:12],
            "source_type": "saved_provider_statement_fee_review",
            "status": status,
            "reason_code": code,
            "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_provider_statement_fee_review_only_no_gl_matching",
    }


async def collect_saved_gateway_fee_reviews(db, owner_id):
    """Bounded, owner-scoped metadata projection; no original upload reads."""
    if type(owner_id) is not str or not owner_id.strip() or len(owner_id) > 256:
        raise ValueError("fee monitor owner invalid")
    from operational_state_pages import read_view
    snapshot = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1,
         "started_at": 1, SUMMARIES: 1},
    )
    cursor = db[COLLECTION].find(
        {"owner_id": owner_id},
        FIELDS, max_time_ms=1500,
    ).sort([("uploaded_at", -1), ("_id", 1)]).limit(MAX_STATEMENTS + 1)
    docs = await cursor.to_list(MAX_STATEMENTS + 1)
    if len(docs) > MAX_STATEMENTS:
        raise ValueError("fee monitor statement source truncated")
    return prepared_saved_gateway_fee_reviews(
        snapshot, docs, owner_id=owner_id
    )
