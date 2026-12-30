"""Constructed synthetic evidence, not seller responses, grants or tariffs.

These functions are application fixtures for the fixed GET preview. They import
only pure preview code; no tests, accounts, databases or transports are loaded.
The writer choices below are deliberately synthetic policy, not live ownership.
"""
from copy import deepcopy
from decimal import Decimal

from .fulfillment import fulfillment_scope, money_text, money_value


def synthetic_fulfillment_order(channel="amazon_sa", *, external_order_id="SYN-FULFILLMENT-ORDER",
                                package_id="SYN-PACKAGE", fulfillment="merchant", status="confirmed",
                                quantity=2, shipped=0, cancelled=0, returned=0):
    return {"synthetic": True, "channel": channel, "seller_id": "synthetic-fulfillment-" + channel,
        "external_order_id": external_order_id, "package_id": package_id, "currency": "SAR",
        "status": status, "fulfillment": fulfillment,
        "lines": [{"external_line_id": "SYN-LINE-1", "seller_sku": "SYN-PRODUCT", "variant_id": "SYN-RED",
            "listing_id": "SYN-LISTING", "options": [{"name": "color", "value": "red"}],
            "quantity": quantity, "shipped_quantity": shipped, "cancelled_quantity": cancelled,
            "returned_quantity": returned, "unit_price": "100.00"}]}


def synthetic_fulfillment_context(order, *, handoff="drop_off", cod=False, collected=False, refund_known=True):
    total = sum((money_value(line["unit_price"]) * (line["quantity"] - line["cancelled_quantity"])
                 for line in order["lines"]), Decimal("0"))
    context = {"synthetic": True, "approved": True, "source": "synthetic_server_context",
        "scope": fulfillment_scope(order),
        "shipping": {"fulfillment": order["fulfillment"], "handoff": handoff,
                     "fee": {"amount": "12.00", "currency": order["currency"]}},
        "label": {"synthetic": True, "reference": "SYN-LABEL-REFERENCE"},
        "tracking": {"synthetic": True, "reference": "SYN-TRACKING-REFERENCE"},
        "payment": {"method": "cod" if cod else "prepaid"}, "return_proofs": []}
    if cod:
        context["payment"]["collectable"] = {"amount": money_text(total), "currency": order["currency"]}
    if collected:
        context["payment"]["collection"] = {"amount": money_text(total), "currency": order["currency"],
                                                "reference": "SYN-COLLECTION-RECEIPT"}
    for line in order["lines"]:
        if line["returned_quantity"]:
            context["return_proofs"].append({"external_line_id": line["external_line_id"],
                "returned_quantity": line["returned_quantity"],
                "refund": {"amount": money_text(money_value(line["unit_price"]) * line["returned_quantity"]),
                           "currency": order["currency"]} if refund_known else None})
    return context


def synthetic_settlement_context(order):
    """Explicit alias mapping + one synthetic writer for each existing fact."""
    currency = order["currency"]
    gross = sum((money_value(line["unit_price"]) * (line["quantity"] - line["cancelled_quantity"])
                 for line in order["lines"]), Decimal("0"))
    effects = []

    def effect(key, kind, amount, writer, **extra):
        effects.append({"effect_id": "SYN-" + key, "kind": kind, "amount": money_text(amount),
            "currency": currency, "writer": writer,
            "references": [{"system": system, "reference": "SYN-" + system.upper() + "-" + key}
                           for system in ("salla", "erp", "qoyod")], **extra})

    effect("INVOICE", "invoice", gross, "qoyod")
    effect("SHIPPING", "deduction", Decimal("12"), "erp", category="shipping")
    effect("COMMISSION", "deduction", Decimal("5"), "erp", category="commission")
    allocations = [{"external_line_id": line["external_line_id"], "returned_quantity": line["returned_quantity"],
                    "amount": money_text(money_value(line["unit_price"]) * line["returned_quantity"])}
                   for line in order["lines"] if line["returned_quantity"]]
    if allocations:
        effect("REFUND", "refund", sum((money_value(row["amount"]) for row in allocations), Decimal("0")),
               "qoyod", line_allocations=allocations)
    return {"synthetic": True, "approved": True, "source": "synthetic_server_context",
        "policy_id": "SYN-ONLY-WRITER-POLICY", "scope": fulfillment_scope(order),
        "reconciliation_complete": True, "effects": effects}


def synthetic_settlement_observations(context):
    return [{"synthetic": True, "scope": deepcopy(context["scope"]), "system": ref["system"],
             "reference": ref["reference"], "kind": effect["kind"], "amount": effect["amount"],
             "currency": effect["currency"], "role": "writer" if ref["system"] == effect["writer"] else "reference"}
            for effect in context["effects"] for ref in effect["references"]]


def fulfillment_demo_inputs():
    scenarios = []

    def add(key, title, order, *, handoff="drop_off", cod=False):
        fulfillment = synthetic_fulfillment_context(order, handoff=handoff, cod=cod)
        settlement = synthetic_settlement_context(order)
        row = {"id": key, "title": title, "order": order, "fulfillment_context": fulfillment,
               "settlement_context": settlement, "observations": synthetic_settlement_observations(settlement)}
        scenarios.append(row)
        return row

    add("merchant_drop_off", "تسليم البائع لنقطة Drop-off", synthetic_fulfillment_order())
    add("merchant_pickup_cod", "استلام الناقل من المستودع وCOD دون إثبات تحصيل",
        synthetic_fulfillment_order("noon_ksa", status="partially_shipped", shipped=1), handoff="pickup", cod=True)
    add("platform_fulfilled", "تنفيذ المنصة منفصل عن تجهيز البائع",
        synthetic_fulfillment_order("trendyol_ksa", fulfillment="platform"), handoff="platform")
    unknown = add("shipping_unknown", "قراءة الطلب لا تثبت طريقة الشحن أو الرسوم", synthetic_fulfillment_order())
    unknown.update(fulfillment_context=None, settlement_context=None, observations=[])
    add("partial_return", "مرتجع جزئي بمبلغ مسترد مثبت اصطناعيًا دون إعادة مخزون",
        synthetic_fulfillment_order("noon_ksa", status="partially_returned", shipped=2, returned=1))
    duplicate = add("settlement_duplicate", "نفس الفاتورة والخصم عبر ثلاثة مراجع يحتسبان مرة",
        synthetic_fulfillment_order("trendyol_ksa"))
    duplicate["observations"] *= 2
    conflicting = add("settlement_conflict", "تعارض كاتب الفاتورة يعلّق التسوية دون تعطيل المستقل",
        synthetic_fulfillment_order(external_order_id="SYN-CONFLICT-ORDER"))
    next(row for row in conflicting["observations"] if row["kind"] == "invoice" and row["system"] == "erp")["role"] = "writer"
    return scenarios
