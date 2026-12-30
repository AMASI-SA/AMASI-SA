"""Pure proposed order effects; never reserves, ships, settles or journals.

Approved context must come from the existing authorities through a server-owned
resolver. Native records alone cannot prove component mappings, shipping quotes
or financial policy; missing evidence remains unknown, never a zero fee/cost.
"""
from decimal import Decimal, InvalidOperation

from .impact_evidence import lifecycle_issue, mapping_identity, matching_components


def _money(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and 0 <= result <= 1000000000 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _shown(value):
    return format(value.quantize(Decimal("0.01")), ".2f") if value is not None else None


def preview_impact(records, context=None):
    context = context if isinstance(context, dict) and context.get("approved") is True else {}
    bindings = context.get("component_bindings", {})
    requirements, unknown, excluded_platform = {}, 0, 0
    quarantined, mapping_issues = [], []
    records = records if isinstance(records, list) else [None]
    gross, gross_known, settlement_lifecycle_known = Decimal(0), bool(records), bool(records)
    matching_known = bool(records)
    for order in records:
        issue = lifecycle_issue(order)
        if issue:
            lines = order.get("lines") if isinstance(order, dict) else None
            unknown += len(lines) if isinstance(lines, list) and lines else 1
            quarantined.append({"external_order_id": order.get("external_order_id") if isinstance(order, dict) else None, "reason": issue})
            gross_known = settlement_lifecycle_known = matching_known = False
            continue
        lines = order["lines"]
        for line in lines:
            quantity = line.get("quantity")
            lifecycle = [line.get(name) for name in ("quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity")]
            if (order.get("status") not in {"confirmed", "pending", "partially_shipped", "shipped"}
                    or any(type(value) is not int or value < 0 for value in lifecycle)
                    or lifecycle[0] <= 0 or lifecycle[1] + lifecycle[2] > lifecycle[0]
                    or lifecycle[3] > lifecycle[1] or lifecycle[2] or lifecycle[3]):
                settlement_lifecycle_known = False
            price = _money(line.get("unit_price"))
            if order.get("currency") != "SAR" or type(quantity) is not int or price is None:
                gross_known = False
            else:
                gross += price * quantity
            if order.get("fulfillment") == "platform":
                excluded_platform += 1
                matching_known = False
                continue
            counters = [line.get(name) for name in ("quantity", "shipped_quantity", "cancelled_quantity")]
            outstanding = counters[0] - counters[1] - counters[2]
            components, mapping_issue = matching_components(line, bindings)
            if order.get("fulfillment") != "merchant" or mapping_issue:
                unknown += int(outstanding > 0)
                matching_known = False
                mapping_issues.append({"external_order_id": order.get("external_order_id"),
                                       "external_line_id": line["external_line_id"],
                                       "reason": "fulfillment_unproven" if order.get("fulfillment") != "merchant" else mapping_issue})
                continue
            for part in components:
                if outstanding:
                    sku = part["component_sku"]
                    requirements[sku] = requirements.get(sku, 0) + part["units"] * outstanding
    shipping = context.get("shipping_quote")
    shipping_amount = _money(shipping.get("amount")) if isinstance(shipping, dict) and shipping.get("currency") == "SAR" and not quarantined else None
    policy = context.get("settlement_policy")
    fees = [_money(policy.get(key)) for key in ("commission", "tax", "other_fees", "product_cost")] if isinstance(policy, dict) and policy.get("currency") == "SAR" else [None] * 4
    financial_known = gross_known and settlement_lifecycle_known and matching_known and shipping_amount is not None and all(value is not None for value in fees)
    net = gross - shipping_amount - sum(fees[:3]) if financial_known else None
    return {"operational_effect": False,
            "validation": {"quarantined_orders": quarantined, "mapping_issues": mapping_issues},
            "inventory": {"known": bool(context) and unknown == 0, "requirements": [{"component_sku": sku, "required_units": value} for sku, value in sorted(requirements.items())],
                          "unknown_lines": unknown, "quarantined_orders": len(quarantined), "excluded_platform_lines": excluded_platform, "reservation_effect": False},
            "shipping": {"known": shipping_amount is not None, "amount": _shown(shipping_amount), "currency": "SAR", "purchase_effect": False},
            "settlement": {"known": financial_known, "estimate_only": True, "gross_listed": _shown(gross) if gross_known else None,
                           "net_payout_estimate": _shown(net), "net_profit_estimate": _shown(net - fees[3]) if financial_known else None,
                           "currency": "SAR", "journal_effect": False}}
