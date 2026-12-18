"""Partial read-only provider settlement *review* over native saved BNPL facts.

Grounded source is bnpl.settlements_service.compute_settlement_for_provider:
a native PURE READ of LOCAL payment transactions, refunds, fee rules/official
saved provider statement totals, account links and transfer records. It does
NOT contact a payment provider, verify bank deposits or match committed GL
journals. In particular a negative period balance may be a timing difference,
NOT evidence of an unrecorded or duplicate bank receipt.

This default-OFF optional source covers Tabby, Tamara, Emkan only. It does
NOT cover Salla pay rails, bank devices or every provider/accounting event.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

CATEGORY = "providers"
PROVIDERS = ("tabby", "tamara", "emkan")
RIYADH = ZoneInfo("Asia/Riyadh")
CENT = Decimal("0.01")
MAX_ABS = Decimal("999999999999.99")
MAX_COMPUTE_SECONDS = 12


def _id(value):
    return (
        type(value) is str and 0 < len(value) <= 256
        and value == value.strip()
        and all(ord(c) >= 32 and ord(c) != 127 for c in value)
    )


def _money(value):
    if type(value) not in (str, float, int, Decimal):
        return None
    try:
        v = Decimal(str(value))
        if v.is_finite() and abs(v) <= MAX_ABS:
            return v
    except (ValueError, InvalidOperation, ArithmeticError):
        pass
    return None


def completed_riyadh_week(now):
    """The most recent completely elapsed Riyadh Mon–Sun week."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("provider weekly clock invalid")
    today = now.astimezone(RIYADH).date()
    sunday = today - timedelta(days=today.weekday() + 1)
    monday = sunday - timedelta(days=6)
    return monday.isoformat(), sunday.isoformat()


def prepared_saved_bnpl_provider_reviews(reports, *, owner_id,
                                          expected_from, expected_to):
    """Map 3 local read-only provider summaries to partial diagnostic cases.

    Report provider IDs are validated against a fixed native set, and only
    static labels leave the monitor. A missing source/account link never
    becomes a certified missing financial posting.
    """
    if not _id(owner_id):
        raise ValueError("provider monitor owner invalid")
    if (type(reports) not in (tuple, list)
            or len(reports) != len(PROVIDERS)
            or type(expected_from) is not str
            or type(expected_to) is not str):
        raise ValueError("provider review inventory incomplete")
    findings, seen = [], set()
    for report in reports:
        if type(report) is not dict:
            raise ValueError("provider review source malformed")
        provider = report.get("provider")
        if provider not in PROVIDERS or provider in seen:
            raise ValueError("provider review duplicate or unknown")
        seen.add(provider)
        period, totals, bank = (report.get("period"), report.get("totals"),
                                report.get("bank"))
        if (type(period) is not dict
                or period.get("from") != expected_from
                or period.get("to") != expected_to
                or type(totals) is not dict or type(bank) is not dict
                or type(bank.get("is_linked")) is not bool
                or type(report.get("fees_complete")) is not bool
                or report.get("data_source") not in {
                    "provider_official_file", "computed",
                }):
            raise ValueError("provider report period or source integrity invalid")
        if report["fees_complete"] is False:
            status, code, label = (
                "source_unavailable", "bnpl_provider_fee_source_incomplete",
                "بيانات رسوم وتسوية المنصة غير مكتملة؛ لا تعتمد رصيدًا أو تنشئ قيدًا",
            )
        else:
            payable = _money(totals.get("net_payable"))
            remaining = _money(bank.get("remaining_with_provider"))
            if payable is None or remaining is None:
                status, code, label = (
                    "source_unavailable", "bnpl_provider_settlement_amount_unverified",
                    "بيانات رصيد التسوية المحفوظة غير صالحة للمطابقة؛ راجع الكشف",
                )
            elif payable > CENT and bank["is_linked"] is False:
                is_official = report["data_source"] == "provider_official_file"
                status, code, label = (
                    "needs_review" if is_official else "source_unavailable",
                    "bnpl_provider_account_link_review" if is_official
                    else "bnpl_provider_unverified_account_link",
                    "تسوية منصة لها رصيد محلي موجب دون ربط حساب؛ راجع الحساب والكشف الأصلي",
                )
            elif bank["is_linked"] and remaining < -CENT:
                is_official = report["data_source"] == "provider_official_file"
                status, code, label = (
                    "needs_review" if is_official else "source_unavailable",
                    "bnpl_provider_period_settlement_delta_review" if is_official
                    else "bnpl_provider_unverified_period_comparison",
                    "فرق في مقارنة التسوية والتحويلات للفترة؛ قد يكون اختلاف توقيت وليس قيدًا مفقودًا",
                )
            else:
                # A linked provider account and no discrepancy for this
                # period do NOT prove all captures, refunds or GL effects.
                continue
        findings.append({
            **identity_fields(owner_id, "period", provider + ":" + expected_from + ":" + expected_to,
                              "provider", provider),
            "source_id": ("bnpl-provider-week:" + provider + ":"
                          + expected_from + ":" + expected_to),
            "reference": ("تسوية " + provider + " / "
                          + expected_from + "–" + expected_to),
            "source_type": "saved_bnpl_provider_period_projection",
            "status": status, "reason_code": code, "reason_label": label,
        })
    if seen != set(PROVIDERS):
        raise ValueError("provider source missing native providers")
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "local_bnpl_provider_week_projection_not_bank_or_gl_proof",
    }


async def collect_saved_bnpl_provider_reviews(db, owner_id):
    """Weekly saved-data reads only; no provider network, bank or GL writes."""
    if not _id(owner_id):
        raise ValueError("provider monitor owner invalid")
    start, end = completed_riyadh_week(datetime.now(RIYADH))
    from bnpl.settlements_service import PROVIDERS as NATIVE_PROVIDERS
    from bnpl.settlements_service import compute_settlement_for_provider
    if tuple(NATIVE_PROVIDERS) != PROVIDERS:
        raise ValueError("provider native source schema changed")
    reports = []
    for provider in PROVIDERS:
        reports.append(await asyncio.wait_for(
            compute_settlement_for_provider(
                db, owner_id, provider, date_from=start, date_to=end,
            ),
            timeout=MAX_COMPUTE_SECONDS,
        ))
    return prepared_saved_bnpl_provider_reviews(
        reports, owner_id=owner_id,
        expected_from=start, expected_to=end,
    )
