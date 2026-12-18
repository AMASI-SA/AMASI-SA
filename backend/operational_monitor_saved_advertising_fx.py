"""Optional read-only FX snapshot consistency monitor for advertising bills.

Grounded source: the existing liabilities(kind=ad_account) snapshot written by
liabilities_routes + ads_currency_routes.compute_ads_amounts. The source stores
the original currency, amount, conversion rate USED AT BILL CREATION and SAR
amount. This is not a foreign Salla order posting, an FX market-rate oracle,
or the bank/journal ledger; it cannot certify missing or incorrect GL entries.

SAVED snapshots only. No live rate lookup, posting, account edits or sources.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from hashlib import sha256

CATEGORY = "fx"
COLLECTION = "liabilities"
SOURCE_KIND = "ad_account"
MAX_ROWS = 350
MAX_MONEY = Decimal("999999999999.99")
CENT = Decimal("0.01")
MAX_RATE = Decimal("100")
CURRENCIES = frozenset({"SAR", "USD"})
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "kind": 1,
    "original_currency": 1, "original_amount": 1,
    "exchange_rate_used": 1, "sar_amount": 1,
}


def _id(value):
    return (
        type(value) is str and 0 < len(value) <= 256
        and value.strip() == value
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def _decimal(value, *, positive=False, max_value=MAX_MONEY):
    if type(value) not in (float, int, str, Decimal):
        return None
    try:
        result = Decimal(str(value))
        if (
            result.is_finite()
            and (result > 0 if positive else result >= 0)
            and result <= max_value
        ):
            return result
    except (InvalidOperation, ValueError, ArithmeticError):
        pass
    return None


def prepared_saved_advertising_fx_reviews(rows, *, owner_id):
    """Review only original ad bill FX arithmetic; always partial/unknown.

    A saved SAR ad liability intentionally has exchange_rate_used=0.
    A native USD ad liability snapshots a USD→SAR rate at its creation,
    which must NOT be replaced by today's exchange rate. Never inspect
    or change the booked charge, payment, bank transfer, GL or Salla order.
    """
    if not _id(owner_id) or type(rows) not in (tuple, list) or len(rows) > MAX_ROWS:
        raise ValueError("advertising fx owner or source scope invalid")

    findings, seen = [], set()
    for row in rows:
        if (type(row) is not dict or row.get("user_id") != owner_id
                or row.get("kind") != SOURCE_KIND):
            raise ValueError("advertising fx source or owner invalid")
        ident = row.get("id")
        if not _id(ident) or ident in seen:
            raise ValueError("advertising fx bill identity invalid")
        seen.add(ident)
        currency = row.get("original_currency")
        original = _decimal(row.get("original_amount"), positive=True)
        rate = _decimal(row.get("exchange_rate_used"), max_value=MAX_RATE)
        sar = _decimal(row.get("sar_amount"), positive=True)
        has_valid_source = (
            currency in CURRENCIES and original is not None
            and rate is not None and sar is not None
        )
        if not has_valid_source:
            status, code, label = (
                "source_unavailable", "advertising_fx_original_snapshot_unavailable",
                "فاتورة الإعلان لا تملك بيانات تحويل محفوظة مكتملة؛ لا تستنتج سعر صرف أو قيدًا مفقودًا",
            )
        elif currency == "SAR" and rate != 0:
            status, code, label = (
                "needs_review", "advertising_sar_bill_unexpected_fx_rate",
                "فاتورة إعلان بالريال تحمل سعر تحويل غير متوقع؛ راجع بيانات المصدر",
            )
        elif currency == "USD" and rate <= 0:
            status, code, label = (
                "source_unavailable", "advertising_usd_rate_unverified",
                "فاتورة إعلان بالدولار دون سعر تحويل محفوظ صالح؛ لا تستخدم سعر اليوم بدلًا منه",
            )
        else:
            # Existing native ad calculation rounds the converted amount
            # separately from the commission and payable; avoid recomputing
            # bank fees or treating payable changes as currency posting gaps.
            try:
                expected_sar = (original * (
                    rate if currency == "USD" else Decimal("1")
                )).quantize(CENT, rounding=ROUND_HALF_EVEN)
            except (InvalidOperation, ArithmeticError):
                raise ValueError("advertising fx source arithmetic overflow")
            if abs(sar - expected_sar) <= CENT:
                # Minor legacy float rounding tolerance, source evidence
                # remains partial, and GL posting is NOT independently read.
                continue
            status, code, label = (
                "needs_review", "advertising_fx_saved_sar_amount_discrepancy",
                "المبلغ المحول للريال لا يطابق المبلغ وسعر الصرف المحفوظين في الفاتورة؛ راجع المصدر فقط",
            )

        opaque = sha256(("\0".join(("ads-fx-saved-review-v1", owner_id, ident))).encode()).hexdigest()
        findings.append({
            **identity_fields(owner_id, "invoice", ident),
            "source_id": "advertising-fx:" + opaque,
            "reference": "تحويل إعلان / " + opaque[:12],
            "source_type": "saved_ad_liability_currency_snapshot",
            "status": status,
            "reason_code": code,
            "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_ad_currency_snapshots_only_not_order_fx_or_ledger",
    }


async def collect_saved_advertising_fx_reviews(db, owner_id):
    """Optional worker-only owner-bound projection, no foreign APIs or writes."""
    if not _id(owner_id):
        raise ValueError("advertising fx monitor owner invalid")
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "kind": SOURCE_KIND},
        FIELDS, max_time_ms=1500,
    ).sort([("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("advertising fx saved source truncated")
    return prepared_saved_advertising_fx_reviews(rows, owner_id=owner_id)
