"""Offline, aggregate-only commercial outcome evaluation.

Consumes a bounded, already reconciled, pseudonymous opportunity cohort.
No chat text, customer identifiers, payment/order lookup, storage or mutations.
Associations are descriptive, not causal estimates of concession effectiveness.
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

TOKEN = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
STRATEGIES = frozenset(("regular_price", "coupon", "shipping_concession", "paid_add_on",
                        "gift_or_wrap", "mixed", "unknown"))
OUTCOMES = frozenset(("paid_retained", "not_purchased", "cancelled", "fully_refunded",
                     "pending", "unknown"))
MAX_ROWS = 10000
CENT = Decimal("0.01")
FIELDS = frozenset(("opportunity_ref", "strategy", "outcome", "order_ref",
                    "order_match_verified", "net_revenue_sar", "contribution_sar",
                    "contribution_complete", "add_on_verified", "concession_applied_verified"))


def _money(value, *, signed=False):
    if type(value) is not str or not re.fullmatch(r"-?[0-9]{1,10}(?:\.[0-9]{1,2})?", value):
        return None
    result = Decimal(value)
    return result if signed or result >= 0 else None


def _text(value):
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), ".2f")


def _row(raw):
    if (type(raw) is not dict or set(raw) != FIELDS
            or type(raw["opportunity_ref"]) is not str or TOKEN.fullmatch(raw["opportunity_ref"]) is None
            or type(raw["strategy"]) is not str or raw["strategy"] not in STRATEGIES
            or type(raw["outcome"]) is not str or raw["outcome"] not in OUTCOMES
            or any(type(raw[k]) is not bool for k in
                   ("order_match_verified", "contribution_complete"))
            or any(raw[k] is not None and type(raw[k]) is not bool for k in
                   ("add_on_verified", "concession_applied_verified"))):
        raise ValueError("invalid_outcome_evidence")
    order = raw["order_ref"]
    if order is not None and (type(order) is not str or TOKEN.fullmatch(order) is None):
        raise ValueError("invalid_outcome_order")
    if raw["order_match_verified"] != (order is not None):
        raise ValueError("unverified_outcome_order")
    state = raw["outcome"]
    if state in ("paid_retained", "cancelled", "fully_refunded") and order is None:
        raise ValueError("missing_outcome_order")
    if state == "not_purchased" and order is not None:
        raise ValueError("unexpected_outcome_order")
    revenue = _money(raw["net_revenue_sar"])
    contribution = _money(raw["contribution_sar"], signed=True)
    if (raw["net_revenue_sar"] is not None and revenue is None
            or raw["contribution_sar"] is not None and contribution is None
            or raw["contribution_complete"] != (contribution is not None)
            or state != "paid_retained" and revenue is not None
            or state in ("pending", "unknown") and contribution is not None
            or state != "paid_retained" and raw["add_on_verified"] is not None
            or order is None and raw["concession_applied_verified"] is not None):
        raise ValueError("inconsistent_outcome_economics")
    return raw, revenue, contribution


def summarize_outcomes(records, *, coverage_verified, cohort_matured):
    """One opportunity per row, one verified order per opportunity.

    Conversion denominator includes all eligible matured opportunities, not
    only successful orders. Pending/unknown suppress certification; missing
    contribution never becomes zero, including abandoned/cancelled sales.
    """
    if coverage_verified is not True or cohort_matured is not True:
        return {"status": "unavailable", "reason": "cohort_unverified"}
    if type(records) is not list or len(records) > MAX_ROWS:
        raise ValueError("outcome_capacity")
    opportunities, orders = set(), set()
    groups = {}
    for raw in records:
        row, revenue, contribution = _row(raw)
        opp, order = row["opportunity_ref"], row["order_ref"]
        if opp in opportunities or order is not None and order in orders:
            raise ValueError("duplicate_outcome_identity")
        opportunities.add(opp)
        if order is not None:
            orders.add(order)
        groups.setdefault(row["strategy"], []).append((row, revenue, contribution))
    def aggregate(rows):
        total = len(rows)
        paid = [x for x in rows if x[0]["outcome"] == "paid_retained"]
        unresolved = sum(x[0]["outcome"] in ("pending", "unknown") for x in rows)
        revenue_known = [x[1] for x in paid if x[1] is not None]
        contribution_known = [x[2] for x in rows if x[2] is not None]
        addon_known = [x[0]["add_on_verified"] for x in paid if x[0]["add_on_verified"] is not None]
        applied = [x[0]["concession_applied_verified"] for x in paid
                   if x[0]["concession_applied_verified"] is not None]
        return {"opportunities": total, "paid_retained_orders": len(paid),
                "unresolved": unresolved,
                "conversion_percent": _text(Decimal(len(paid))*100/total) if total and not unresolved else None,
                "average_order_value_sar": _text(sum(revenue_known, Decimal(0))/len(paid))
                    if paid and len(revenue_known) == len(paid) else None,
                "contribution_per_opportunity_sar": _text(sum(contribution_known, Decimal(0))/total)
                    if total and len(contribution_known) == total and not unresolved else None,
                "contribution_coverage_count": len(contribution_known),
                "add_on_rate_percent": _text(Decimal(sum(addon_known))*100/len(paid))
                    if paid and len(addon_known) == len(paid) else None,
                "concession_applied_paid_count": sum(applied),
                "concession_verification_count": len(applied)}
    return {"status": "descriptive_only", "causal_effect_verified": False,
            "total": aggregate([x for rows in groups.values() for x in rows]),
            "strategies": {key: aggregate(rows) for key, rows in sorted(groups.items())}}
