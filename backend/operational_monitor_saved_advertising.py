"""Independent, default-off advertising comparison monitor over LOCAL saved facts.

Delegates read-only source/GL comparison to the already-existing AdsManagerService,
which reads stored local provider reports and posted advertising journal entries.
Never contacts Snapchat/TikTok/Meta, writes ledger entries, refreshes tokens,
or infers that a diagnostic gap proves an accounting posting is missing.

This is deliberately **not** mounted in a finance request, source scheduler,
or startup event. Only the separately authorized saved-monitor worker may run it.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

CATEGORY = "advertising"
PROVIDERS = frozenset({"snapchat", "tiktok", "meta"})
RIYADH = ZoneInfo("Asia/Riyadh")
MAX_PERIOD_DAYS = 7

CLASSIFICATION = {
    ("drift", "account_day_aligned"): (
        "needs_review", "advertising_account_day_spend_drift",
        "فارق صرف إعلاني بين المنصة والقيد حسب الحساب واليوم؛ راجع المصدر ولا تنشئ قيدًا تلقائيًا",
    ),
    ("not_comparable", "aggregate_period_only"): (
        "source_unavailable", "advertising_aggregate_only_not_matched",
        "فرق إجمالي مصروف إعلاني دون تطابق الحساب واليوم؛ ليس دليل قيد مفقود",
    ),
    ("not_comparable", "unavailable"): (
        "source_unavailable", "advertising_source_or_ledger_incomplete",
        "مصدر الصرف أو المصروف المُرحّل غير مكتمل للمقارنة؛ لا يمكن إثبات فرق محاسبي",
    ),
    ("no_data", "unavailable"): (
        "source_unavailable", "advertising_provider_spend_unavailable",
        "لا توجد حقيقة صرف قابلة للمقارنة لهذه المنصة ضمن الفترة؛ الإجمالي غير معروف",
    ),
}


def _date(value):
    if not isinstance(value, str):
        raise ValueError("advertising source period invalid")
    try:
        if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
            raise ValueError("advertising source date noncanonical")
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("advertising source period invalid") from exc


def prepared_saved_advertising_gap_cases(result, *, owner_id,
                                         expected_from, expected_to):
    """Map read-only source evidence to bounded partial review cases.

    The report is from the existing authorized local service. Its owner scope
    is independently supplied by the owner-bound worker to that service.
    Do not use a caller-supplied report to authenticate a tenant.
    """
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
        raise ValueError("advertising monitor owner invalid")
    start, end = _date(expected_from), _date(expected_to)
    if end < start or (end - start).days >= MAX_PERIOD_DAYS:
        raise ValueError("advertising monitor window out of bounds")
    if not isinstance(result, dict):
        raise ValueError("advertising source report unavailable")
    window, policy = result.get("range"), result.get("policy")
    if (not isinstance(window, dict) or window.get("date_from") != expected_from
            or window.get("date_to") != expected_to
            or window.get("provider") != "all"
            or window.get("timezone") != "Asia/Riyadh"
            or not isinstance(policy, dict)
            or policy.get("mode") != "observe_only"
            or policy.get("mutations_allowed") is not False
            or policy.get("advertising_mutations_enabled") is not False):
        raise ValueError("advertising report scope or read-only policy invalid")
    coverage = result.get("coverage")
    if (not isinstance(coverage, dict)
            or not isinstance(coverage.get("source_row_limit_reached"), list)
            or not isinstance(coverage.get("source_warnings"), list)
            or len(coverage["source_row_limit_reached"]) > 24
            or len(coverage["source_warnings"]) > 24):
        raise ValueError("advertising report source coverage unverified")
    periods = result.get("providers")
    if not isinstance(periods, list) or len(periods) != 3:
        raise ValueError("advertising provider inventory incomplete")

    findings, seen = [], set()
    for row in periods:
        if not isinstance(row, dict):
            raise ValueError("advertising provider row invalid")
        provider = row.get("provider")
        if provider not in PROVIDERS or provider in seen:
            raise ValueError("advertising provider identity duplicate or invalid")
        seen.add(provider)
        evidence = row.get("reconciliation")
        if not isinstance(evidence, dict):
            raise ValueError("advertising reconciliation evidence unavailable")
        status, basis = evidence.get("status"), evidence.get("comparison_basis")
        incomplete = bool(
            coverage["source_row_limit_reached"] or coverage["source_warnings"]
        )
        if status == "matched" and basis == "account_day_aligned":
            if not incomplete:
                continue
            # A previously computed match is not sufficient when the wider
            # source inventory is truncated or carries unresolved warnings.
            public_status, code = (
                "source_unavailable", "advertising_period_evidence_incomplete"
            )
            label = "تغطية مصدر الإعلانات غير مكتملة أو محدودة؛ نتيجة المطابقة تحتاج مراجعة"
        else:
            kind = CLASSIFICATION.get((status, basis))
            if kind is None:
                raise ValueError("advertising reconciliation classification unverified")
            public_status, code, label = kind
            if incomplete:
                # A source-limit/warning cannot certify a disagreement even
                # if the cached account/day recon said it was aligned.
                public_status = "source_unavailable"
                code = "advertising_period_evidence_incomplete"
                label = "تغطية مصدر الإعلانات غير مكتملة أو محدودة؛ يجب مراجعة المصدر قبل اعتبار فرق الصرف مؤكدًا"
        findings.append({
            **identity_fields(owner_id, "period", provider + ":" + expected_from + ":" + expected_to,
                              "advertising", provider),
            "source_id": "ads-saved-period:" + provider + ":" + expected_from + ":" + expected_to,
            "reference": "إعلانات " + provider + " " + expected_from + " / " + expected_to,
            "source_type": "saved_ads_manager_provider_vs_booked_expense",
            "status": public_status,
            "reason_code": code,
            "reason_label": label,
            "currency": "SAR",
        })
    if seen != PROVIDERS:
        raise ValueError("advertising provider inventory missing rows")
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "local_ads_manager_readonly_7day_provider_vs_posted_expense_not_full_coverage",
    }


async def collect_saved_advertising_gap_cases(db, owner_id):
    """Read only the seven *completed* Riyadh days through existing service."""
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
        raise ValueError("advertising monitor owner invalid")
    now = datetime.now(timezone.utc)
    end = now.astimezone(RIYADH).date() - timedelta(days=1)
    start = end - timedelta(days=6)
    # The existing service explicitly reads LOCAL Mongo facts and posted
    # advertising debits only. It has no advertising-provider API calls or
    # write operations. Import lazily to keep unused worker paths isolated.
    from ads_manager.service import AdsManagerService
    report = await AdsManagerService(db, now=lambda: now).overview(
        owner_id, date_from=start.isoformat(), date_to=end.isoformat(),
        provider="all", page=1, limit=1,
    )
    return prepared_saved_advertising_gap_cases(
        report, owner_id=owner_id,
        expected_from=start.isoformat(), expected_to=end.isoformat(),
    )
