"""Retained Salla capture commissions after a native, reconciled item refund.

An item deletion reduces sales, not the original payment commission. This
dashboard-only estimate prices that original tender once using saved tariffs.
Native refund summaries establish the amount bridge, never an executed refund
reference/date or a ledger fact. Actual statement fees retain precedence.
"""
from decimal import Decimal

from dashboard_split_payment_fees import _cutoff, native_order_created
from operational_configured_provider_fees import configured_projection, _policy_day
from operational_fee_methods import fee_rail
from operational_payment_evidence import _instant, _method_rows
from operational_provider_fees import EXECUTED, _cash
from order_currency import currency_code, money_decimal, order_total_sar

SOURCE = "retained_original_payment_after_edit"


def _amount(value, *, explicit_currency=False):
    if isinstance(value, dict):
        if value.get("currency") != "SAR":
            raise ValueError("provider_payment_currency_conflict")
    elif explicit_currency:
        raise ValueError("provider_payment_currency_conflict")
    amount = money_decimal(value)
    if amount is None:
        raise ValueError("provider_payment_amount_invalid")
    return _cash(amount)


def retained_edited_payment_fee(order, context, raw, payment, rail):
    """Price one original Salla tender only after every current amount agrees.

    This is deliberately separate from payment recognition: no refund status,
    identity, capture date or financial event is synthesized. Undated native
    evidence requires an unchanged tariff over the whole source interval.
    """
    if currency_code(order.get("original_currency") or order.get("currency"), default="SAR") != "SAR":
        return None
    actions = raw.get("payment_actions") or {}
    if not isinstance(actions, dict):
        raise ValueError("provider_payment_shape_invalid")
    refund = actions.get("refund_action") or {}
    if not isinstance(refund, dict):
        raise ValueError("provider_payment_shape_invalid")
    rows = refund.get("refunded_transactions")
    methods = raw.get("payment_methods")
    if not rows or not isinstance(methods, list) or len(methods) != 1:
        return None
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("provider_refund_fee_source_incomplete")
    native_id = raw.get("id")
    if (not context.get("owner_id") or order.get("user_id") != context["owner_id"]
            or isinstance(native_id, bool) or not isinstance(native_id, (str, int)) or not str(native_id).strip()
            or order.get("salla_order_id") is not None and str(order["salla_order_id"]) != str(native_id)
            or str(raw.get("reference_id") or raw.get("order_number")) != str(order.get("order_number"))
            or raw.get("order_number") is not None and str(raw["order_number"]) != str(order.get("order_number"))):
        raise ValueError("provider_order_page_identity_conflict")
    tender, = _method_rows(raw, "salla", "SAR", page_balance=True)
    reference, original, _plan = tender
    if not reference:
        raise ValueError("provider_payment_reference_missing")
    if fee_rail(methods[0].get("payment_method")) != rail:
        raise ValueError("provider_payment_method_conflict")
    original, current = _cash(original), _amount(order_total_sar(order))
    if not 0 < current < original:
        return None
    if payment.get("captures") or payment.get("refunds") or payment.get("cancellations") or payment.get("split"):
        return None  # Canonical event contracts keep their existing strict path.
    for container, keys in (
        (order, ("actual_canceled_amount",)), (payment, ("cancelled",)), (raw, ("cancelled",)),
        (raw, ("pending_refund_amount",)), (payment, ("pending_refund_amount",)),
        (refund, ("pending_refund_amount", "refund_amount")),
    ):
        if any(_amount(container[key]) != 0 for key in keys if container.get(key) is not None):
            raise ValueError("provider_refund_execution_evidence_required")
    if raw.get("cancellations") or raw.get("refunds"):
        raise ValueError("provider_refund_execution_evidence_required")
    observed = Decimal(0)
    for row in rows:
        if (not isinstance(row, dict) or fee_rail(row.get("payment_method")) != rail
                or row.get("status") is not None and row["status"] not in EXECUTED):
            raise ValueError("provider_refund_fee_source_incomplete")
        value = _amount(row.get("amount"), explicit_currency=True)
        if value <= 0:
            raise ValueError("provider_refund_fee_source_incomplete")
        observed += value
    if original - observed != current:
        raise ValueError("provider_payment_amount_conflict")
    for container, keys in (
        (order, ("actual_refund_amount", "actual_partial_refund_amount")),
        (raw, ("refunded", "refunded_amount")), (payment, ("refunded", "refunded_amount")),
    ):
        values = [_amount(container[key]) for key in keys if container.get(key) is not None]
        if container is order:
            values = [sum(values, Decimal(0))]
        if any(value not in (0, observed) for value in values):
            raise ValueError("provider_refund_fee_source_incomplete")
    amounts = raw.get("amounts") or {}
    remaining = actions.get("remaining_action") or {}
    if not isinstance(amounts, dict) or not isinstance(remaining, dict):
        raise ValueError("provider_payment_shape_invalid")
    if raw.get("currency") not in (None, "SAR") or payment.get("currency") not in (None, "SAR"):
        raise ValueError("provider_payment_currency_conflict")
    if _amount(amounts.get("total"), explicit_currency=True) != current:
        raise ValueError("provider_payment_amount_conflict")
    for key in ("total", "total_amount"):
        if raw.get(key) is not None and _amount(raw[key]) != current:
            raise ValueError("provider_payment_amount_conflict")
    if remaining.get("has_remaining_amount") is not False:
        raise ValueError("provider_payment_amount_conflict")
    for container in (raw, payment, refund, remaining):
        if container.get("has_remaining_amount") is not None and container["has_remaining_amount"] is not False:
            raise ValueError("provider_payment_amount_conflict")
        for key, expected in (("paid_amount", current), ("remaining_amount", Decimal(0))):
            if container.get(key) is not None and _amount(container[key]) != expected:
                raise ValueError("provider_payment_amount_conflict")
    if any(_amount(container.get("paid_amount"), explicit_currency=True) != current for container in (refund, remaining)):
        raise ValueError("provider_payment_amount_conflict")
    status = raw.get("status")
    statuses = (status.get("slug"), status.get("name")) if isinstance(status, dict) else (status,)
    blocked = {"pending", "pending_payment", "awaiting_payment", "waiting_payment", "unpaid", "authorized",
               "authorised", "failed", "declined", "refunded", "restored", "reversed", "voided", "cancelled",
               "canceled", "بانتظار الدفع", "بإنتظار الدفع", "غير مدفوع", "ملغي", "ملغى", "مسترجع"}
    if raw.get("is_pending_payment") is True or any(str(s or "").strip().lower() in blocked for s in (
            *statuses, payment.get("status"), raw.get("payment_status"), raw.get("payment_collection_status"))):
        raise ValueError("provider_capture_status_conflict")
    created, updated = native_order_created(raw), raw.get("updated_at") or raw.get("date_updated")
    start, end = _instant(created), _instant(updated)
    if not start <= end <= _cutoff(context.get("evidence_as_of") or context["as_of"]) or start > _cutoff(context["as_of"]):
        raise ValueError("provider_order_page_version_conflict")
    if payment.get("paid_at") is not None and not start <= _instant(payment["paid_at"]) <= end:
        raise ValueError("provider_capture_timestamp_conflict")
    policies = context.get("policies") or []
    if any(p.get("provider") == "salla" and p.get("currency") == "SAR" and p.get("status") == "active"
           and p.get("event_type") == "refund" and p.get("payment_method") in (None, "", rail)
           and _policy_day(p["effective_from"]) <= _policy_day(updated)
           and (not p.get("effective_to") or _policy_day(p["effective_to"]) >= _policy_day(created))
           for p in policies):
        raise ValueError("provider_refund_fee_event_date_required")
    projection = configured_projection(policies, "salla", original, method=rail, payment=payment,
        refunded=Decimal(0), refunds=[], created_at=created, observed_at=updated,
        source_mode=context["source_mode"], as_of=context["as_of"])
    if projection is None:
        raise ValueError("provider_fee_policy_incomplete_or_ambiguous")
    selected, = [p for p in policies if p.get("id") == projection["policy_id"]]
    components = selected.get("components") if selected.get("fee_model_version", 1) == 2 else [selected]
    # The requested retained-capture rule must never override explicit contrary terms.
    if any(c.get("refund_fee_treatment") not in (None, "", "retain") for c in components):
        raise ValueError("provider_refund_fee_policy_conflict")
    metadata = {"provider": "salla", "basis": SOURCE, "native_currency": "SAR",
        "original_payment_amount": format(original, ".2f"), "observed_refund_amount": format(observed, ".2f"),
        "current_order_amount": format(current, ".2f"), "refund_fee_treatment": "retain"}
    return Decimal(projection["estimated_fee_net"]), Decimal(projection["estimated_fee_tax"]), SOURCE, metadata
