"""Read-only exact native Salla capture ↔ recorded Mezan effect review.

This *single-order* classifier is NOT a posting eligibility engine, an extra
writer gate, or a complete Salla source inventory. It receives separately
owner-authenticated native Salla order/transaction evidence and the already
owner-bound, integrity-checked saved operational financial snapshot. It never
calls a database, provider or writer and never invents an eligible paid order
from a list status, reference, webhook completion or pending bank/COD payment.

A missing effect is labelled NOT_POSTED only with explicit independent
certification of existing-writer eligibility, full native transaction
evidence, recorded effect inventory and possible alternative financial paths.
All other uncertainty is visible as needs_review/source_unavailable.
"""
from __future__ import annotations

import json
from datetime import timezone
from decimal import Decimal
from hashlib import sha256

from operational_monitor_paid_effect_overlaps import explicit_order_effect_overlap
from operational_monitor_snapshot_publisher import MAX_FIELD
from operational_payment_evidence import _amount, _instant, normalize_payment
from operational_payment_prospective_capture_plan import confirmed_principal
from salla_payment_collection import provider_order_page_balance
from operational_provider_transaction_evidence import (
    VERSION as NATIVE_VERSION, native_transaction_evidence,
)

PROVIDERS = frozenset({"salla", "tamara", "tabby", "emkan", "paypal"})
MAX_FACTS = 75000
MAX_OBLIGATIONS = 40000
MAX_MOVEMENTS = 40000
MAX_COLLECTIONS = 40000
MAX_TRANSACTIONS = 10


def native_capture_case_id(owner_id, order_id, order_number, native):
    """Stable identity for a verified, normalized transaction, not proof of authority."""
    # The canonical adapter normalizes timestamps to UTC and amounts to cents.
    # Keep the source transaction ID out of the public saved projection.
    identity = [
        "native-capture-v1", owner_id, order_id, order_number,
        native["transaction_id"], native["reference"], native["provider"],
        native["currency"], native["amount"], native["paid_at"],
    ]
    return sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


def _review(oid, number, status, code, label, *, effect=None, value=None, case_id=None):
    finding = {
        "source_id": "salla-native-payment:" + oid,
        "reference": number, "source_type": "verified_salla_provider_capture",
        "status": status, "reason_code": code, "reason_label": label,
    }
    if case_id is not None:
        finding["case_id"] = case_id
    if effect:
        finding["expected_effect"] = effect
    if value is not None:
        finding["amount"] = value
        finding["currency"] = "SAR"
    return {
        "category": "order_payments", "coverage": "partial",
        "count": None, "observed_count": 1, "findings": [finding],
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "source_full_inventory_verified": False,
        "posting_eligibility_certified": status in {"not_posted", "partial_posting"},
    }


def _matched():
    # An exact match for this one order never certifies every Salla order.
    return {
        "category": "order_payments", "coverage": "partial",
        "count": None, "observed_count": 0, "findings": [],
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "source_full_inventory_verified": False,
        "posting_eligibility_certified": False,
    }


def _money(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() and n >= 0 and n == n.quantize(Decimal(".01")) else None
    except (ArithmeticError, ValueError, TypeError):
        return None


def _at(value):
    try:
        return _instant(value).astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _principal_agrees(order, transaction, total, normalized, paid_at, actual, allow_partial):
    """Corroborate the dated transaction with the existing order and writer rules."""
    payment = order.get("payment") or {}
    refund = (order.get("payment_actions") or {}).get("refund_action") or {}
    if (payment.get("status") not in (None, "", "paid", "captured")
            or order.get("is_pending_payment") is True
            or (transaction.get("order_id") is not None
                and str(transaction["order_id"]) != str(order["id"]))):
        return False
    for source in (order, payment, transaction, refund):
        if (source.get("refunds") or source.get("cancellations")
                or source.get("refunded_transactions")
                or any(_amount(source[key], "SAR") != 0 for key in (
                    "pending_refund_amount", "refunded_amount", "cancelled",
                ) if source.get(key) is not None)):
            return False
    if any(_at(row["paid_at"]) != paid_at for row in (order, payment)
           if row.get("paid_at") is not None):
        return False
    # Both are pure existing readers. In particular, the partial-payment
    # flag cannot fabricate a positive remaining_action or its exact amount.
    balance = provider_order_page_balance(order, "SAR", total)
    return (balance is not None and _money(balance["paid"]) == actual
            and confirmed_principal(order, normalized, allow_native_partial=allow_partial) == actual)


def classify_verified_native_capture(
    *, owner_id, order_id, order_number, native_order, native_transactions,
    recorded_state, observed_at, owner_source_verified=False,
    native_transactions_complete=False, finance_snapshot_verified=False,
    committed_effects_complete=False, alternative_paths_complete=False,
    existing_writer_eligibility_verified=False,
    partial_payment_admission_verified=False,
):
    """Return ONLY source-matched evidence for one order, never post money.

    source_verified, complete, and eligibility booleans MUST be independently
    supplied by a trusted owner-worker after its existing checks. They never
    come from a browser or an original Salla API response alone.
    """
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or not isinstance(order_id, str) or not order_id.strip()
            or not isinstance(order_number, str) or not order_number.strip()
            or len(order_id) > 64 or len(order_number) > 64):
        raise ValueError("monitor paid order identity invalid")
    flags = (
        owner_source_verified, native_transactions_complete,
        finance_snapshot_verified, committed_effects_complete,
        alternative_paths_complete, existing_writer_eligibility_verified,
        partial_payment_admission_verified,
    )
    if any(type(flag) is not bool for flag in flags):
        raise ValueError("monitor payment proof flags must be explicit booleans")
    if (not isinstance(native_order, dict)
            or not isinstance(native_transactions, (list, tuple))
            or len(native_transactions) > MAX_TRANSACTIONS):
        raise ValueError("monitor native payment source must be bounded")
    if (not isinstance(recorded_state, dict)
            or recorded_state.get("owner_id") != owner_id
            or recorded_state.get("status") != "active"):
        raise ValueError("monitor saved financial owner/status invalid")
    engine = recorded_state.get("engine")
    facts = engine.get("facts") if isinstance(engine, dict) else None
    claims = engine.get("obligations") if isinstance(engine, dict) else None
    reports = engine.get("provider_reports") if isinstance(engine, dict) else None
    movements = recorded_state.get("movements")
    collections = recorded_state.get("customer_collections", [])
    if (not isinstance(facts, dict) or len(facts) > MAX_FACTS
            or not isinstance(claims, dict) or len(claims) > MAX_OBLIGATIONS
            or not isinstance(reports, dict) or len(reports) > MAX_OBLIGATIONS
            or not isinstance(movements, list) or len(movements) > MAX_MOVEMENTS
            or not isinstance(collections, list) or len(collections) > MAX_COLLECTIONS):
        raise ValueError("monitor saved financial inventory incomplete")

    if not owner_source_verified or not finance_snapshot_verified:
        return _review(order_id, order_number, "source_unavailable",
            "original_order_or_finance_authority_unverified",
            "لم تثبت ملكية المصدر ولقطة القيود المحفوظة معًا")
    if (str(native_order.get("id") or "") != order_id
            or str(native_order.get("reference_id") or native_order.get("order_number") or "") != order_number
            or native_order.get("order_number") is not None and str(native_order["order_number"]) != order_number):
        return _review(order_id, order_number, "needs_review",
            "original_order_native_identity_conflict",
            "هوية طلب سلة الأصلي لا تطابق المرجع المحاسبي")
    started = _at(recorded_state.get("started_at"))
    created = _at(native_order.get("created_at") or native_order.get("date") or native_order.get("order_date"))
    as_of = _at(observed_at)
    if started is None or created is None or as_of is None:
        return _review(order_id, order_number, "source_unavailable",
            "original_order_or_finance_clock_unverified",
            "تاريخ أصل الطلب أو بداية الأرصدة غير مثبت")
    if not started < created <= as_of:
        return _review(order_id, order_number, "needs_review",
            "original_paid_order_outside_new_posting_period",
            "الطلب خارج فترة تسجيل تحصيل جديد؛ راجع الرصيد الافتتاحي")

    amounts = native_order.get("amounts")
    total = amounts.get("total") if isinstance(amounts, dict) else None
    if amounts is None or isinstance(amounts, dict) and total is None:
        total = native_order.get("total")
    if not isinstance(total, dict) or total.get("currency") != "SAR":
        return _review(order_id, order_number, "needs_review",
            "original_paid_order_currency_or_amount_unverified",
            "عملة الطلب أو أساس التحصيل الأصلي يحتاج مراجعة")
    normalized, issues = normalize_payment(
        native_order, "SAR", total, created.isoformat(), as_of.isoformat())
    if (not isinstance(normalized, dict) or normalized.get("provider") not in PROVIDERS
            or normalized.get("currency") != "SAR"
            or normalized.get("refunds") or normalized.get("split")
            or normalized.get("split_captures")
            or normalized.get("cancellations")
            or any((not isinstance(i, dict) or i.get("code") != "provider_capture_evidence_incomplete")
                   for i in issues)):
        return _review(order_id, order_number, "needs_review",
            "original_capture_or_refund_review_required",
            "الدفع أو الاسترجاع أو تعدد وسائل التحصيل يحتاج مطابقة مستقلة")

    # An actual order-status/paid-total alone is never enough.
    if (not native_transactions_complete or len(native_transactions) != 1
            or not isinstance(native_transactions[0], dict)):
        return _review(order_id, order_number, "source_unavailable",
            "native_transaction_inventory_unverified",
            "قائمة معاملات الدفع الأصلية أو اكتمال صفحاتها غير مثبت")
    native = native_transaction_evidence(native_transactions[0], order_id)
    observed = (normalized.get("paid_observation") or {}).get("amount")
    payment = normalized.get("captures") or []
    paid = _money(observed)
    gross = _money(normalized.get("gross"))
    actual = _money(native.get("amount")) if isinstance(native, dict) else None
    paid_at = _at(native.get("paid_at")) if isinstance(native, dict) else None
    reference = native.get("reference") if isinstance(native, dict) else None
    if (not isinstance(native, dict)
            or native.get("schema") != NATIVE_VERSION
            or native.get("provider_order_id") != order_id
            or native.get("unbound_order")
            or native.get("provider") != normalized["provider"]
            or native.get("currency") != "SAR"
            or native.get("status") not in {"paid", "captured"}
            or not isinstance(reference, str) or not reference.strip()
            or len("capture:" + reference) > MAX_FIELD
            or paid is None or gross is None or actual is None
            or not 0 < paid == actual <= gross
            or paid_at is None or not created <= paid_at <= as_of):
        return _review(order_id, order_number, "source_unavailable",
            "native_capture_evidence_conflict",
            "تاريخ أو مرجع أو مبلغ التحصيل الأصلي غير مثبت بمطابقة المعاملات")
    # Even if Salla omitted the order's paid_at, its own reference on the
    # order detail must not conflict with the independently bound transaction.
    order_payment = native_order.get("payment")
    native_methods = native_order.get("payment_methods")
    references = [
        order_payment.get(key) for key in ("reference", "transaction_reference")
        if isinstance(order_payment, dict) and order_payment.get(key) is not None
    ]
    if isinstance(native_methods, list):
        references += [
            row.get("transaction_reference") for row in native_methods
            if isinstance(row, dict) and row.get("transaction_reference") is not None
        ]
    if any(value != reference for value in references):
        return _review(order_id, order_number, "needs_review",
            "native_capture_reference_conflicts_with_order_detail",
            "مرجع المعاملة الأصلية لا يطابق مرجع الدفع الموجود في تفاصيل الطلب")
    if payment and (
        len(payment) != 1 or payment[0].get("id") != reference
        or _money(payment[0].get("amount")) != actual
        or _at(payment[0].get("captured_at")) != paid_at
    ):
        return _review(order_id, order_number, "needs_review",
            "native_capture_conflicts_with_order_evidence",
            "عملية الدفع المؤرخة تتعارض مع بيانات التحصيل الأصلي للطلب")

    if actual < gross and not partial_payment_admission_verified:
        return _review(order_id, order_number, "needs_review",
            "partial_native_payment_requires_existing_writer_review",
            "دفعة جزئية مثبتة؛ يجب مطابقتها بمسار الدفع الجزئي الحالي", value=f"{actual:.2f}")

    try:
        consistent = _principal_agrees(
            native_order, native_transactions[0], total, normalized, paid_at, actual,
            partial_payment_admission_verified,
        )
    except (ValueError, ArithmeticError, TypeError, KeyError):
        consistent = False
    if not consistent:
        return _review(order_id, order_number, "needs_review",
            "native_payment_balance_or_reversal_conflict",
            "تحتاج الدفعة إلى مطابقة المدفوع والمتبقي وأي إلغاء أو استرجاع")

    # Even an otherwise exact saved capture and its obligation cannot
    # certify a payment after the time of that financial snapshot. No future
    # fact or original Salla source update may manufacture earlier balance
    # completeness.
    sealed_at = _at(engine.get("as_of"))
    if sealed_at is None or sealed_at < paid_at:
        return _review(order_id, order_number, "needs_review",
            "saved_accounting_snapshot_precedes_capture",
            "لقطة الأرصدة أقدم من التحصيل؛ لا يمكن تأكيد مطابقة القيد",
            effect="capture:" + reference)

    if sealed_at > as_of:
        return _review(order_id, order_number, "needs_review",
            "saved_accounting_snapshot_after_observation",
            "تاريخ لقطة الأرصدة لاحق لوقت الفحص؛ تعذر إثبات المطابقة")

    # Never use an inbox marker as a committed financial proof: compare the
    # actual sealed saved engine fact and its corresponding current obligation.
    fact_key, obligation_key = "capture:" + reference, "provider:" + order_id
    fact, obligation = facts.get(fact_key), claims.get(obligation_key)
    matching_fact = (
        isinstance(fact, dict)
        and str(fact.get("order_id")) == order_id
        and fact.get("provider") == normalized["provider"]
        and _money(fact.get("amount")) == actual
    )
    matching_obligation = (
        isinstance(obligation, dict)
        and obligation.get("id") == obligation_key
        and str(obligation.get("order_id", order_id)) == order_id
        and str(obligation.get("order_number", order_number)) == order_number
        and not any(obligation.get(k) for k in ("superseded", "incomplete", "derived_credit"))
        and "payment_entry_ids" not in obligation
        and not str(obligation.get("recognition_basis", "")).startswith("order_page_")
        and obligation.get("kind") == "provider"
        and obligation.get("party_type") == "provider"
        and obligation.get("party_id") == normalized["provider"]
        and obligation.get("currency") == "SAR"
        and obligation.get("direction") == "receivable"
        and _money(obligation.get("confirmed")) is not None
        and _money(obligation.get("confirmed")) == actual
    )
    if (fact_key in facts and not matching_fact or obligation_key in claims and not matching_obligation):
        return _review(order_id, order_number, "needs_review",
            "recorded_capture_or_obligation_identity_conflict",
            "سجل التحصيل أو مستحق المنصة موجود بهوية/مبلغ غير مطابق",
            effect=fact_key)
    # Two equal projection copies are not independent evidence. Reconcile
    # principal against the native order and capture, never estimated net fees.
    report = reports.get(obligation_key)
    if any(not isinstance(key, str) or key.startswith(obligation_key + ":") for key in reports):
        return _review(order_id, order_number, "needs_review",
            "recorded_provider_report_projection_conflict",
            "تعذرت مطابقة تقارير مستحقات المنصة مع دفعة واحدة",
            effect=obligation_key)
    if obligation_key in reports or (matching_obligation and "projection" in obligation):
        if (not isinstance(report, dict) or not matching_obligation
                or obligation.get("projection") != report
                or _money(report.get("gross")) != gross
                or _money(report.get("confirmed_receivable")) != actual
                or _money(report.get("refunded")) != 0
                or _money(report.get("cancelled")) != 0):
            return _review(order_id, order_number, "needs_review",
                "recorded_provider_report_projection_conflict",
                "بيانات مستحق المنصة لا تطابق أصل التحصيل أو الإلغاء أو الاسترجاع",
                effect=obligation_key)

    # Every outcome needs the same explicit overlap scan, even if one or
    # both canonical records are missing. A veto never authorizes posting.
    overlap, reason = explicit_order_effect_overlap(
        recorded_state, order_id=order_id, order_number=order_number,
        provider=normalized["provider"], capture_reference=reference,
    )
    if overlap or (report is not None and not matching_fact):
        return _review(order_id, order_number, "needs_review",
            reason or "alternate_recorded_payment_or_settlement_requires_matching",
            "تعذّر استبعاد تحصيل أو تسوية أو استرجاع مرتبط بالدفعة",
            effect=fact_key, value=f"{actual:.2f}")
    if matching_fact and matching_obligation:
        return _matched()

    # The EXISTING provider history gate knows about opening balances and
    # pooled provider settlements that a simple per-order fact lookup misses.
    # This reuse is monitor-only; it can veto a definitive missing label but
    # can never grant posting eligibility or trigger any financial write.
    from operational_monitor_provider_history_guard import review_for_prior_provider_effect
    history_review, history_reason = review_for_prior_provider_effect(
        recorded_state, order_id=order_id, order_number=order_number,
        provider=normalized["provider"], created_at=created.isoformat(),
        observed_at=as_of.isoformat(), normalized=normalized,
    )
    if history_review:
        return _review(order_id, order_number, "needs_review",
            history_reason,
            "رصيد افتتاحي أو تسوية منصة أو مرتجع سابق يحتاج مطابقة قبل تأكيد نقص القيد",
            effect=fact_key, value=f"{actual:.2f}")

    if not all((
        committed_effects_complete, alternative_paths_complete,
        existing_writer_eligibility_verified,
    )):
        return _review(order_id, order_number, "needs_review",
            "paid_capture_due_or_recorded_coverage_unverified",
            "التحصيل مثبت، لكن أهلية مسار التسجيل أو اكتمال مطابقة القيود غير مثبت",
            effect=fact_key, value=f"{actual:.2f}")

    return _review(order_id, order_number,
        "partial_posting" if matching_fact or matching_obligation else "not_posted",
        "verified_native_provider_capture_effect_missing",
        "تحصيل منصة مؤرخ ومؤهل لم يظهر له الأثر المحاسبي المثبت في اللقطة",
        effect=obligation_key if matching_fact else fact_key,
        case_id=native_capture_case_id(owner_id, order_id, order_number, native),
        value=f"{actual:.2f}")
