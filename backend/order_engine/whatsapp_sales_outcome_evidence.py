"""Build an outcome record only from trusted, reconciled evidence.

Native single-order profitability is a current estimate, NOT certified actual
contribution. This adapter accepts it only as a separate review observation;
the outcome evaluator never promotes that estimate to realized contribution.
No database access or inference of identity from customer or order text.
"""
import hashlib
import hmac
import re

if __package__:
    from .whatsapp_sales_outcomes import _row, _money
else:
    from whatsapp_sales_outcomes import _row, _money


def _ref(secret, owner, namespace, identity):
    if (type(secret) is not bytes or len(secret) < 32
            or type(owner) is not str or not 1 <= len(owner) <= 200
            or type(identity) is not str or not 1 <= len(identity) <= 200):
        raise ValueError("invalid_outcome_binding")
    import json
    body = json.dumps([owner, namespace, identity], ensure_ascii=True,
                      separators=(",", ":")).encode()
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


def build_outcome_record(*, secret, owner, opportunity_id, strategy,
                         settlement, match_verified, native_profitability=None):
    """Trusted caller must prove opportunity/order linkage and settlement.

    settlement is a deliberately narrow internal evidence contract, not a
    raw Salla or Mongo document. No inferred nonpurchase from mere inactivity.
    A missing native estimate does not prevent recording a verified outcome.
    """
    if (type(settlement) is not dict or set(settlement) != {
            "state", "order_id", "state_verified", "net_revenue_sar",
            "revenue_verified", "actual_contribution_sar", "actual_costs_verified",
            "add_on_verified", "concession_applied_verified"}
            or settlement["state_verified"] is not True
            or type(match_verified) is not bool
            or type(settlement["revenue_verified"]) is not bool
            or type(settlement["actual_costs_verified"]) is not bool):
        raise ValueError("unverified_outcome_evidence")
    order = settlement["order_id"]
    if match_verified != (order is not None):
        raise ValueError("unverified_outcome_binding")
    state = settlement["state"]
    revenue = settlement["net_revenue_sar"] if settlement["revenue_verified"] else None
    contribution = settlement["actual_contribution_sar"] if settlement["actual_costs_verified"] else None
    if settlement["revenue_verified"] and _money(revenue) is None:
        raise ValueError("invalid_verified_revenue")
    if settlement["actual_costs_verified"] and _money(contribution, signed=True) is None:
        raise ValueError("invalid_verified_contribution")
    if state == "paid_retained" and contribution is not None and revenue is None:
        raise ValueError("unverified_revenue_basis")
    record = {"opportunity_ref": _ref(secret, owner, "opportunity", opportunity_id),
              "order_ref": _ref(secret, owner, "order", order) if order is not None else None,
              "order_match_verified": match_verified, "strategy": strategy, "outcome": state,
              "net_revenue_sar": revenue, "contribution_sar": contribution,
              "contribution_complete": contribution is not None,
              "add_on_verified": settlement["add_on_verified"],
              "concession_applied_verified": settlement["concession_applied_verified"]}
    _row(record)
    # Deliberately ignore current estimate as an outcome input. It can inform
    # private review elsewhere; it cannot substitute for actual settlement.
    return record
