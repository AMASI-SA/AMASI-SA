"""Pure read-only classification of partial/full customer refund monitoring gaps.

Never infers actual payout bank from original tender or a Salla refund hint.
This module does not read Salla/Mongo, modify accounts, or post entries.
The calling worker MUST obtain coherent authenticated owner/period evidence.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

COMPLETED = frozenset({"refunded", "salla_refund_confirmed", "bank_matched", "provider_matched"})
DOCUMENTED_ONLY = "salla_refund_recorded"
MAX_CASES = 200
MAX_EFFECTS = 300


def amount(value, *, zero=False):
    """Validated SAR amount, never a float, implicit zero, or negative."""
    if isinstance(value, bool) or value is None:
        raise ValueError("refund amount missing")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("refund amount invalid") from exc
    if not number.is_finite() or number < 0 or (not zero and number == 0) or number != number.quantize(Decimal("0.01")):
        raise ValueError("refund amount invalid")
    return number


def money(value):
    return format(value.quantize(Decimal("0.01")), ".2f")


def monitor_refunds(*, owner_id, order, cases, effect_by_case=None,
                    source_complete=False, effects_complete=False, within_period=None):
    """Monitor one independently verified original Salla order and its refund cases.

    effect_by_case maps local *confirmed* case ID to observed committed effect
    bool. Only a COMPLETE effect inventory may declare a missing recorded effect.
    Absence of a key is unknown, not False. No source collector is implemented.
    """
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("owner identity required")
    if not isinstance(order, dict) or not isinstance(cases, (list, tuple)) or len(cases) > MAX_CASES:
        raise ValueError("bounded refund evidence required")
    if type(source_complete) is not bool or type(effects_complete) is not bool:
        raise ValueError("explicit source and posting completeness required")
    if type(within_period) not in (bool, type(None)):
        raise ValueError("invalid operating period proof")
    if (order.get("owner_id") != owner_id or not isinstance(order.get("order_id"), str)
            or not order["order_id"] or not isinstance(order.get("order_number"), str)
            or not order["order_number"]):
        raise ValueError("order tenant/identity mismatch")
    if effect_by_case is None:
        effect_by_case = {}
    if not isinstance(effect_by_case, dict) or len(effect_by_case) > MAX_EFFECTS:
        raise ValueError("effect evidence must be bounded")
    if within_period is False:
        return {"coverage": "complete" if source_complete else "partial", "count": 0 if source_complete else None,
                "observed_count": 0, "findings": [], "financial_posting_performed": False}

    uncertain = not source_complete or within_period is None or not effects_complete
    found = []
    by_id = {}
    documented = Decimal("0.00")
    confirmed = Decimal("0.00")
    refund_identities = set()
    order_id = order["order_id"]
    number = order["order_number"]
    paid_raw = order.get("paid_original_sar")
    try:
        if paid_raw is None:
            raise ValueError("original paid basis unavailable")
        paid = amount(paid_raw)
    except ValueError:
        paid = None
        uncertain = True

    def add(status, reason_code, label, value=None, reference=None, case_id=None, effect=None):
        row = {
            "source_id": order_id, "reference": number,
            "source_type": "salla_customer_refund",
            "status": status, "reason_code": reason_code,
            "reason_label": label, "currency": "SAR",
        }
        if value is not None:
            row["amount"] = money(value)
        if reference:
            row["refund_reference"] = reference
        if case_id:
            row["case_id"] = case_id
        if effect:
            row["expected_effect"] = effect
        found.append(row)

    for case in cases:
        if not isinstance(case, dict) or (case.get("owner_id") not in (None, owner_id)):
            raise ValueError("refund case tenant mismatch")
        if str(case.get("order_id") or "") != order_id:
            raise ValueError("refund case order mismatch")
        identity = case.get("id")
        if not isinstance(identity, str) or not identity or identity in by_id:
            raise ValueError("duplicate or missing refund case identity")
        by_id[identity] = case

    for case_id, case in by_id.items():
        status = case.get("status")
        if status not in COMPLETED | {"pending", DOCUMENTED_ONLY, "cancelled", "rejected"}:
            uncertain = True
            add("source_unavailable", "refund_status_unverified",
                "حالة الاسترجاع غير مثبتة", case_id=case_id)
            continue
        if status in {"cancelled", "rejected"}:
            continue
        try:
            value = amount(case.get("amount"))
        except ValueError:
            uncertain = True
            add("source_unavailable", "refund_amount_unverified",
                "مبلغ الاسترجاع غير مثبت", case_id=case_id)
            continue
        # Existing reconciled provider cases may use the evidence's exact
        # provider reference rather than the accountant's manual reference.
        reference = (case.get("provider_evidence_reference")
                     if status == "provider_matched" else case.get("refund_reference"))
        reference = reference.strip() if isinstance(reference, str) else ""
        if status == "pending":
            if case.get("case_type") == "financial_refund":
                add("awaiting_execution", "refund_request_pending",
                    "طلب رد مبلغ بانتظار تنفيذ التحويل أو إثباته", value, reference, case_id)
            continue
        if status == DOCUMENTED_ONLY:
            linked_id = case.get("resolved_by_case_id")
            if linked_id:
                linked = by_id.get(linked_id)
                if (not linked or linked.get("status") not in COMPLETED or linked.get("amount") != case.get("amount")
                        or (linked.get("refund_reference") or linked.get("provider_evidence_reference")) != reference):
                    uncertain = True
                    add("needs_review", "refund_resolution_link_conflict",
                        "توثيق استرجاع مرتبط بعملية غير مطابقة", value, reference, case_id)
                continue
            documented += value
            add("awaiting_account_source", "refund_payout_account_missing",
                "الاسترجاع موثق لكن لم يُحدد البنك أو منصة الدفع التي خرج منها المبلغ", value, reference, case_id)
            continue

        # A posted/refunded case must name the REAL debited bank/platform. Original
        # payment method is only a suggestion and NEVER serves as payout proof.
        kind, account_id = case.get("refund_source_type"), case.get("refund_source_id")
        if kind not in {"bank", "provider"} or not isinstance(account_id, str) or not account_id.strip():
            uncertain = True
            add("awaiting_account_source", "refund_payout_account_missing",
                "استرجاع مؤكد دون تحديد مصدر الصرف الفعلي", value, reference, case_id)
            continue
        if not reference:
            uncertain = True
            add("needs_review", "refund_execution_reference_missing",
                "مرجع تنفيذ الاسترجاع غير مثبت", value, case_id=case_id)
            continue
        identity = (kind, account_id, reference)
        if identity in refund_identities:
            uncertain = True
            add("needs_review", "refund_execution_duplicate",
                "الاسترجاع قد يكون مكررًا؛ يحتاج مطابقة", value, reference, case_id)
            continue
        refund_identities.add(identity)
        confirmed += value
        if effects_complete:
            if case_id not in effect_by_case or type(effect_by_case[case_id]) is not bool:
                uncertain = True
                add("source_unavailable", "refund_posting_evidence_missing",
                    "لم يكتمل التحقق من وجود القيد الفعلي", value, reference, case_id)
            elif effect_by_case[case_id] is False:
                add("not_posted", "refund_accounting_effect_missing",
                    "تم توثيق مصدر الاسترجاع ولكن قيده المحاسبي غير موجود",
                    value, reference, case_id, effect="customer_refund_debit")
                found[-1]["refund_source_type"] = kind
                found[-1]["refund_source_id"] = account_id

    obs = order.get("salla_refund_observation")
    if not isinstance(obs, dict) or obs.get("status") not in {
        "observed_requires_execution_evidence", "not_observed", "invalid_evidence",
    }:
        uncertain = True
        add("source_unavailable", "salla_refund_observation_unavailable",
            "تعذر التحقق من بيانات استرجاع سلة")
    elif obs["status"] == "invalid_evidence":
        uncertain = True
        add("source_unavailable", "salla_refund_observation_invalid",
            "سلة أعادت دليل استرجاع غير صالح")
    elif obs["status"] == "observed_requires_execution_evidence":
        try:
            observed = amount(obs.get("amount"))
        except ValueError:
            uncertain = True
            add("source_unavailable", "salla_refund_amount_unverified",
                "مجموع استرجاعات سلة غير مثبت")
        else:
            if paid is not None and confirmed + documented > paid:
                uncertain = True
                add("needs_review", "refund_exceeds_original_paid",
                    "مجموع الاسترجاعات الموثقة أكبر من التحصيل الأصلي", confirmed + documented)
            # These are aggregate Salla observations, not guaranteed exact
            # per-operation proofs. Never auto-post or choose an account.
            if observed > confirmed + documented:
                unknown_amount = observed - confirmed - documented
                uncertain = True
                add("awaiting_account_source", "salla_refund_unmatched",
                    "سلة تعرض استرجاعًا لم يُربط بمصدر صرف أو تنفيذ محاسبي مثبت",
                    unknown_amount)
            if observed < confirmed + documented:
                uncertain = True
                add("needs_review", "salla_refund_source_conflict",
                    "مجموع عمليات الاسترجاع المالية لا يطابق ما رُصد من سلة",
                    confirmed + documented - observed)

    total_observed = obs.get("amount") if isinstance(obs, dict) else None
    # A pending request or a Salla order with no observed refund does NOT
    # establish that a partial refund has happened.
    classification = "unknown"
    if isinstance(obs, dict) and obs.get("status") == "observed_requires_execution_evidence":
        try:
            total = amount(total_observed)
            if paid is not None:
                classification = "partial" if total < paid else "full" if total == paid else "unknown"
        except ValueError:
            pass
    for item in found:
        item["refund_scope"] = classification

    return {
        "coverage": "partial" if uncertain else "complete",
        "count": None if uncertain else len(found),
        "observed_count": len(found),
        "findings": found,
        "source_reads_performed": False,
        "financial_posting_performed": False,
    }
