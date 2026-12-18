"""Saved item-return and return-shipping review candidates only.

Customer returns live in the existing owner-scoped Mezan operational state.
Physical return, repayment, and return-shipping are distinct obligations;
none of their pending states proves an unrecorded money movement. This
module reads saved metadata, not Salla or a bank, and never posts/retries.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from datetime import datetime, timezone

MAX_CASES = 600
ALLOWED_STATUSES = frozenset({
    "pending", "refunded", "salla_refund_recorded",
    "salla_refund_confirmed", "bank_matched", "provider_matched",
})
CATEGORIES = frozenset({"returns", "return_shipping"})


def _instant(value):
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def prepared_saved_item_returns(snapshot, *, owner_id, category, as_of=None):
    if category not in CATEGORIES:
        raise ValueError("return monitor category invalid")
    if (not isinstance(owner_id, str) or not owner_id
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not isinstance(snapshot.get("started_at"), str)
            or not snapshot["started_at"]):
        raise ValueError("return monitor owner state invalid")
    now = datetime.now(timezone.utc) if as_of is None else as_of
    start = _instant(snapshot["started_at"])
    if (not isinstance(now, datetime) or now.utcoffset() is None
            or start is None or start > now):
        raise ValueError("return monitor active window invalid")
    cases = snapshot.get("customer_returns", [])
    if not isinstance(cases, list) or len(cases) > MAX_CASES:
        raise ValueError("return monitor source not bounded")
    findings, seen = [], set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("return monitor case invalid")
        case_id, oid, number = (
            case.get("id"), case.get("order_id"), case.get("order_number"))
        if (not isinstance(case_id, str) or not case_id or len(case_id) > 180
                or not isinstance(oid, str) or not oid
                or not isinstance(number, (str, int)) or not str(number).strip()):
            raise ValueError("return monitor case identity invalid")
        if case_id in seen:
            raise ValueError("return monitor duplicate case identity")
        seen.add(case_id)
        if case.get("owner_id") not in (None, owner_id):
            raise ValueError("return monitor tenant mismatch")
        if case.get("case_type", "item_return") != "item_return":
            continue  # financial refund/compensation is monitored elsewhere
        status = case.get("status")
        base = {
            **identity_fields(owner_id, "return", case_id),
            "source_id": case_id, "case_id": case_id,
            "reference": str(number)[:160],
            "source_type": "saved_item_return",
            "currency": "SAR",
        }
        shipping = case.get("shipping")
        if category == "return_shipping" and isinstance(shipping, dict) and shipping.get("kind") in (None, "none"):
            continue
        # Native shipping obligations use the return CASE date; this is not
        # the original order date. An actual refunded item uses refunded_at,
        # so a current refund on an older case stays in the current review.
        action_at = _instant(case.get(
            "refunded_at" if category == "returns" and status == "refunded" else "created_at"
        ))
        if action_at is None:
            findings.append({
                **base, "status": "source_unavailable",
                "reason_code": "item_return_action_date_unverified",
                "reason_label": "تاريخ إجراء المرتجع غير مثبت؛ لا يمكن نسبته للفترة الحالية",
            })
            continue
        if not start <= action_at <= now:
            continue
        if status not in ALLOWED_STATUSES:
            if category == "returns":
                findings.append({
                    **base, "status": "source_unavailable",
                    "reason_code": "item_return_status_unverified",
                    "reason_label": "حالة المرتجع المحفوظة تحتاج مراجعة",
                })
            continue
        if category == "returns":
            if status == "pending":
                findings.append({
                    **base, "status": "awaiting_execution",
                    "reason_code": "item_return_pending_execution",
                    "reason_label": "مرتجع منتجات قيد الإجراء؛ ليس قيد استرجاع ماليًا مفقودًا",
                })
            elif status == "refunded":
                # The existing customer-return writer already owns booked
                # bank/provider effects. A saved case without payout identity
                # is a review anomaly, not permission for a second debit.
                kind, account = case.get("refund_source_type"), case.get("refund_source_id")
                if kind not in {"bank", "provider"} or not isinstance(account, str) or not account:
                    findings.append({
                        **base, "status": "awaiting_account_source",
                        "reason_code": "item_return_payout_account_unverified",
                        "reason_label": "مرتجع منتجات منفذ دون تحديد حساب الصرف الفعلي",
                    })
        else:
            if not isinstance(shipping, dict):
                findings.append({
                    **base, "status": "source_unavailable",
                    "reason_code": "return_shipping_evidence_missing",
                    "reason_label": "بيانات شحن المرتجع غير مكتملة",
                })
                continue
            if shipping.get("kind") in (None, "none"):
                continue
            if shipping.get("status") == "pending":
                findings.append({
                    **base, "status": "awaiting_execution",
                    "reason_code": "return_shipping_pending_completion",
                    "reason_label": "شحنة المرتجع لم يثبت اكتمال تنفيذها بعد",
                })
            elif shipping.get("status") != "completed":
                findings.append({
                    **base, "status": "needs_review",
                    "reason_code": "return_shipping_state_unverified",
                    "reason_label": "حالة شحن المرتجع تحتاج مطابقة",
                })
    return {
        "category": category, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_item_returns_not_authoritative_refund_or_fee_inventory",
    }


async def collect_saved_item_return_cases(db, owner_id, *, category):
    if category not in CATEGORIES or not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("return monitor collector scope invalid")
    from operational_state_pages import read_view
    state = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1,
         "customer_returns": 1},
    )
    return prepared_saved_item_returns(state, owner_id=owner_id, category=category)
