"""Order-detail paid principal vs saved Mezan receipts, without a transaction feed.

The detail proves a cumulative balance only. Even an authenticated fully paid
order missing from the saved source cannot authorize a journal or certify a
missing capture. This classifier never posts, retries, persists or reads data.
"""
from __future__ import annotations

from operational_monitor_native_paid_probe import _financial_source_vector
from operational_monitor_native_salla_gaps import _id, _source_order
from operational_monitor_paid_effect_overlaps import paid_page_overlap, MAX_SAVED_FACTS
from operational_monitor_verified_paid_effects import MAX_OBLIGATIONS, PROVIDERS, _at
from operational_payment_evidence import _amount, _identity, _instant, resolve_provider
from operational_provider_transaction_evidence import fully_paid_order_page_payment
from salla_payment_collection import provider_order_page_display_payment

LABELS = {
    "paid_page_authority_unverified": "تعذّر إثبات صلاحية قراءة الطلب والأرصدة",
    "paid_page_detail_unverified": "لم يثبت سداد كامل المبلغ من تفاصيل الطلب أو ظهرت إشارة استرجاع أو إلغاء",
    "paid_page_local_source_conflict": "تحتاج هوية الطلب أو آخر نسخة محفوظة في ميزان إلى مراجعة",
    "paid_page_order_absent_from_mezan": "تظهر تفاصيل سلة سداد الطلب بالكامل ولم يظهر الطلب في مصدر ميزان",
    "paid_page_snapshot_time_unverified": "تاريخ لقطة الأرصدة لا يثبت أنها تغطي آخر تحديث للطلب",
    "paid_page_recording_unverified": "الطلب مدفوع ولم تتأكد مطابقة الدفعات المحفوظة مع مستحق المنصة",
    "paid_page_existing_effect_review": "يوجد أثر مالي محتمل أو تعارض في السجلات يستلزم مطابقة الدفعة",
}
BAD_DATA = (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, OverflowError)


def _detail(raw, oid, number, start, now):
    """Use the same paid/due amount as Order Details, never a list badge."""
    identity = _source_order(raw)
    created = identity["created"]
    updated = _instant(raw.get("updated_at") or raw.get("date_updated"))
    if (identity["order_id"] != oid or identity["order_number"] != number
            or not start < created <= updated <= now
            or (raw.get("is_pending_payment") is not None and raw["is_pending_payment"] is not False)
            or (raw.get("status") is not None and not isinstance(raw["status"], (str, dict)))
            or any(raw.get(k) is not None and not isinstance(raw[k], dict)
                   for k in ("amounts", "payment", "payment_actions"))):
        raise ValueError("unverified order identity or time")
    amounts = raw.get("amounts") or {}
    total = amounts.get("total", raw.get("total"))
    if not isinstance(total, dict) or total.get("currency") != "SAR":
        raise ValueError("original SAR total required")
    gross = _amount(total, "SAR")
    payment = raw.get("payment") or {}
    actions = raw.get("payment_actions") or {}
    if any(actions.get(k) is not None and not isinstance(actions[k], dict)
           for k in ("refund_action", "remaining_action")):
        raise ValueError("invalid order payment action")
    refund = actions.get("refund_action") or {}
    methods = raw.get("payment_methods")
    if methods is None:
        methods = []
    if not isinstance(methods, list) or len(methods) > 1:
        raise ValueError("mixed tender outside page review")
    for item in (raw, payment, refund, actions.get("remaining_action") or {}, *methods):
        if (not isinstance(item, dict) or item.get("refunds") or item.get("cancellations")
                or item.get("refunded_transactions")
                or any(_amount(item[k], "SAR") != 0 for k in
                       ("pending_refund_amount", "refunded_amount", "cancelled", "refund_amount")
                       if item.get(k) is not None)):
            raise ValueError("reversal evidence")
    statuses = (raw.get("payment_status"), raw.get("payment_collection_status"),
                payment.get("status"), payment.get("collection_status"))
    if any(str(v).strip().lower() not in {"paid", "captured", "مدفوع", "تم الدفع"}
           for v in statuses if v is not None):
        raise ValueError("payment status conflict")
    dates = {_instant(row["paid_at"]) for row in (raw, payment) if row.get("paid_at") is not None}
    if len(dates) > 1 or any(not created <= value <= updated for value in dates):
        raise ValueError("payment time conflict")
    provider = resolve_provider(raw)
    display = provider_order_page_display_payment(raw, "SAR", total)
    if (provider not in PROVIDERS or not display or display["provider"] != provider
            or gross <= 0 or _amount(display["balance"]["paid"], "SAR") != gross
            or display["balance"]["remaining"] != "0.00"
            or (methods and display["provider_paid_totals"] != {provider: format(gross, ".2f")})):
        raise ValueError("single-provider paid balance required")
    refs = {_identity(row[k], "invalid payment reference") for row in (payment, *methods)
            for k in ("reference", "transaction_reference") if row.get(k) is not None}
    if len(refs) > 1:
        raise ValueError("reference conflict")
    return created, updated, total, provider, next(iter(refs), None)


def _local_payment(doc, raw, owner, oid, number, created, total, now):
    stored = doc["raw_by_source"]["salla_direct"]
    if (str(doc.get("order_number")) != number or str(doc.get("salla_order_id", oid)) != oid
            or _financial_source_vector(stored) != _financial_source_vector(raw)):
        return None
    return fully_paid_order_page_payment(stored, "SAR", total, created, now, owner=owner,
        order_number=number, provider_order_id=oid, source=doc)


def classify_paid_page(*, owner_id, order_id, order_number, native_order, local_orders,
                       recorded_state, observed_at, owner_source_verified=False,
                       finance_snapshot_verified=False):
    """Accept only an authenticated owner-bound order and checked financial snapshot."""
    oid, number, state = order_id, order_number, recorded_state
    if (not isinstance(owner_id, str) or not owner_id.strip() or not oid or not number
            or _id(oid) != oid or _id(number) != number
            or type(owner_source_verified) is not bool or type(finance_snapshot_verified) is not bool
            or not isinstance(local_orders, list) or len(local_orders) > 2
            or any(not isinstance(doc, dict) or doc.get("user_id") != owner_id for doc in local_orders)
            or not isinstance(state, dict) or state.get("owner_id") != owner_id
            or state.get("status") != "active"):
        raise ValueError("paid page owner or source scope invalid")

    def result(code=None, *, paid=None, unavailable=False):
        rows = []
        if code:
            rows.append({
                "source_id": "salla-paid-page:" + oid, "reference": number,
                "source_type": "salla_order_detail_paid_balance",
                "status": "source_unavailable" if unavailable else "needs_review",
                "reason_code": code, "reason_label": LABELS[code],
                **({"amount": paid, "currency": "SAR"} if paid else {}),
            })
        return {"category": "order_payments", "coverage": "partial", "count": None,
                "observed_count": len(rows), "findings": rows, "source_reads_performed": False,
                "source_full_inventory_verified": False, "posting_eligibility_certified": False,
                "financial_posting_performed": False, "committed_effect_inventory_certified": False,
                "recorded_principal_matched": True if not rows else None}

    if not owner_source_verified or not finance_snapshot_verified:
        return result("paid_page_authority_unverified", unavailable=True)
    now = _at(observed_at)
    try:
        created, updated, total, provider, reference = _detail(
            native_order, oid, number, _at(state.get("started_at")), now)
    except BAD_DATA:
        return result("paid_page_detail_unverified")
    paid = format(_amount(total, "SAR"), ".2f")
    engine = state.get("engine")
    sealed = _at(engine.get("as_of")) if isinstance(engine, dict) else None
    if sealed is None or not updated <= sealed <= now:
        return result("paid_page_snapshot_time_unverified", paid=paid, unavailable=True)
    facts, claims, reports = (engine.get(k) for k in ("facts", "obligations", "provider_reports"))
    if (not isinstance(facts, dict) or len(facts) > MAX_SAVED_FACTS
            or not isinstance(claims, dict) or len(claims) > MAX_OBLIGATIONS
            or not isinstance(reports, dict) or len(reports) > MAX_OBLIGATIONS):
        return result("paid_page_recording_unverified", paid=paid, unavailable=True)

    # These three arrays are lazily created by the actual operational store.
    # Only this positive receipt comparison uses its optional-list convention.
    # An explicit null or malformed list is never empty. No gap is certified.
    view = {"customer_returns": [], "customer_exchanges": [], "customer_collections": [], **state}
    parent = "provider:" + oid
    if local_orders:
        try:
            payment = (_local_payment(local_orders[0], native_order, owner_id, oid, number,
                                      created, total, now) if len(local_orders) == 1 else None)
        except BAD_DATA:
            payment = None
        if not payment or payment["provider"] != provider:
            return result("paid_page_local_source_conflict", paid=paid)
    else:
        payment = None
    if (any(not isinstance(key, str) or key == parent or key.startswith(parent + ":")
            for key in reports) or parent in claims and not payment):
        return result("paid_page_existing_effect_review", paid=paid)

    checked, allocation = set(), None
    if payment and parent in claims:
        from operational_monitor_paid_page_receipts import verified_page_keys
        from operational_monitor_paid_page_allocations import checked_allocations
        try:
            checked = verified_page_keys(state, oid, number, payment, created, sealed, reference)
            view, allocation = checked_allocations(view, oid, number, provider, sealed)
        except BAD_DATA:
            return result("paid_page_existing_effect_review", paid=paid)
    if paid_page_overlap(view, oid, number, reference, checked)[0]:
        return result("paid_page_existing_effect_review", paid=paid)
    if not local_orders:
        return result("paid_page_order_absent_from_mezan", paid=paid)
    if not checked:
        return result("paid_page_recording_unverified", paid=paid)
    matched = result()
    if allocation:
        matched["saved_provider_allocation"] = allocation
    return matched
