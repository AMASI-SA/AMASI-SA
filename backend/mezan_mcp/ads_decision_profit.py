"""Presentation calculations over existing Mezan order-cost authority; no writers."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MARGIN_SCOPE = "native_order_margin_ex_explicit_sales_vat_before_unallocated_direct_and_shared_expenses"
MARGIN_SOURCE = "order_profitability_summary:summarize_order_profitability"


def number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dict):
        value = value.get("amount", value.get("value"))
    try:
        value = Decimal(str(value))
        return value if value.is_finite() else None
    except (TypeError, ValueError, InvalidOperation):
        return None


def money(value):
    value = number(value)
    return float(value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)) if value is not None else None


def total(rows, key):
    values = [number(row.get(key)) for row in rows]
    return money(sum(values, Decimal(0))) if all(value is not None for value in values) else None


def known_total(rows, key):
    values = [number(row.get(key)) for row in rows]
    return money(sum((v for v in values if v is not None), Decimal(0))) if any(v is not None for v in values) else None


def _path(row, path):
    for key in path.split("."):
        if not isinstance(row, dict):
            return None
        row = row.get(key)
    return row


def first_number(row, *paths):
    return next((value for path in paths if (value := number(_path(row, path))) is not None), None)


def _difference(left, right):
    return money(number(left) - number(right)) if number(left) is not None and number(right) is not None else None


def order_facts(order, costs, settings, configs, status_category):
    from marketing_report_costs import allocate
    from order_cost_authority import order_items
    from order_currency import order_amount_to_sar, order_total_sar
    from mezan_attribution_ledger_sync import profit_facts_from_order
    from mezan_attribution_order_ledger import _order_key

    items = order_items(order)
    revenue = order_total_sar(order)
    tax_native = first_number(order, "tax", "raw_by_source.salla_direct.amounts.tax")
    tax = order_amount_to_sar(tax_native, order)
    if tax is not None and (tax < 0 or revenue is None or tax > revenue):
        tax = None
    ex_vat = _difference(revenue, tax)
    saved_ads = profit_facts_from_order(order) or {}
    bound_fact = number(saved_ads.get("revenue_sar")) == number(revenue) and revenue is not None
    # Native current shipping/payment settings are estimates, not proof of a
    # historical charge. Only persisted order financial facts or actual fees
    # may support a historical contribution or acquisition ceiling.
    shipping = number(saved_ads.get("shipping_sar")) if bound_fact else None
    actual_fee = order.get("payment_fee_status") == "actual"
    fee_net = number(order.get("actual_payment_fee")) if actual_fee else None
    fee_vat = number(order.get("actual_payment_vat")) if actual_fee else None
    # Native settlement imports store the net fee and its VAT separately in
    # SAR. The existing dashboard fee authority requires both; absence is not
    # an explicit zero and must not fall back to an older saved fee amount.
    actual_fee_complete = (fee_net is not None and fee_net >= 0
                           and fee_vat is not None and fee_vat >= 0)
    fees = fee_net + fee_vat if actual_fee_complete else None
    if not actual_fee:
        fees = number(saved_ads.get("fees_sar")) if bound_fact else None
    if shipping is not None and shipping < 0:
        shipping = None
    if fees is not None and fees < 0:
        fees = None
    direct = {"shipping_cost_source": "saved_order_financial_fact" if shipping is not None else "historical_charge_unproven",
        "payment_fee_source": "actual_statement_net_plus_explicit_vat" if actual_fee and fees is not None else "saved_order_financial_fact" if fees is not None else "historical_charge_unproven"}
    native_fact = next((value for value in (order.get("mezan_profit"), order.get("profit_facts"), order.get("profit"))
        if isinstance(value, dict) and (value.get("known") is True or value.get("profit_accounting_known") is True)
        and number(value.get("revenue_sar")) == number(revenue)), {})
    direct_opex = number(native_fact.get("direct_operating_expenses_sar")) if bound_fact and native_fact.get("direct_operating_expenses_complete") is True else None
    if direct_opex is not None and direct_opex < 0:
        direct_opex = None
    expense_gaps = ["shared_operating_expenses_not_allocated"]
    if direct_opex is None:
        expense_gaps.insert(0, "direct_operating_expense_coverage_unproven")
    adjusted = status_category in {"cancelled", "refunded"} or any(
        (number(order.get(field)) or Decimal(0)) > 0 for field in
        ("actual_refund_amount", "actual_partial_refund_amount", "pending_refund_amount"))
    confirmed = status_category == "confirmed" and not adjusted
    advertising = number(saved_ads.get("allocated_ad_spend_sar"))
    if number(saved_ads.get("revenue_sar")) != number(revenue) or advertising is not None and advertising < 0:
        advertising = None
    weights = [first_number(item, "total_price", "line_total", "total", "amounts.total",
                            "raw_item.amounts.total") for item in items]
    if any(value is None or value < 0 for value in weights):
        # Unit price is valid only with an explicit positive quantity.
        weights = []
        for item in items:
            price = first_number(item, "price", "unit_price", "amounts.price", "raw_item.amounts.price")
            quantity = number(item.get("quantity"))
            weights.append(price * quantity if price is not None and quantity is not None and quantity > 0 else None)
    allocation_known = bool(items) and all(w is not None and w >= 0 for w in weights) and sum(weights) > 0
    def allocated(value):
        return allocate(value, weights) if allocation_known else [None] * len(items)
    revenues, taxes = allocated(revenue), allocated(tax)
    shipping_parts, fee_parts, ad_parts = allocated(shipping), allocated(fees), allocated(advertising)
    fee_net_parts, fee_vat_parts = allocated(fee_net), allocated(fee_vat)
    if actual_fee_complete and allocation_known:
        # Allocate the explicit fee components independently, then add them.
        # Allocating the gross fee a third time can disagree by one halala
        # with the displayed net+VAT components on the same product line.
        fee_parts = [money(number(net) + number(vat)) for net, vat in zip(fee_net_parts, fee_vat_parts)]
    opex_parts = allocated(direct_opex)
    customer_shipping = first_number(order, "raw_by_source.salla_direct.amounts.shipping", "customer_shipping_amount")
    customer_shipping = order_amount_to_sar(customer_shipping, order)
    shipping_paid_parts = allocated(customer_shipping)
    discount = first_number(order, "discount", "raw_by_source.salla_direct.amounts.discount")
    discounts = allocated(order_amount_to_sar(discount, order))
    result = []
    for index, item in enumerate(items):
        cost = costs[index] if index < len(costs) else {}
        available = (cost.get("historical_cost_verified") is True and cost.get("mezan_cost_complete") is True
                     and cost.get("calculation_cost_available") is True and number(cost.get("line_total")) is not None
                     and number(cost["line_total"]) >= 0 and cost.get("cost_stage") == "actual")
        cost_total = money(cost["line_total"]) if available else None
        line_net = _difference(revenues[index], taxes[index])
        line_execution = total([{"v": shipping_parts[index]}, {"v": fee_parts[index]}, {"v": opex_parts[index]}], "v")
        native_execution = total([{"v": shipping_parts[index]}, {"v": fee_parts[index]}], "v")
        native_margin = (money(number(line_net) - number(cost_total) - number(native_execution))
                         if confirmed and actual_fee_complete and all(number(v) is not None for v in
                             (line_net, cost_total, native_execution)) else None)
        profit = (money(number(line_net) - number(cost_total) - number(line_execution))
                  if confirmed and all(number(v) is not None for v in (line_net, cost_total, line_execution)) else None)
        q = number(item.get("quantity"))
        selling = _difference(revenues[index], shipping_paid_parts[index])
        selling_net = _difference(selling, taxes[index])
        result.append({"product_id": str(item.get("parent_product_id") or item.get("product_id") or item.get("salla_product_id") or ""),
            "sku": str(item.get("sku") or "")[:100], "variant_id": str(item.get("variant_id") or ""),
            "quantity": float(q) if q is not None and q > 0 else None,
            "revenue_sar": revenues[index], "revenue_ex_vat_sar": line_net,
            "sale_price_after_tax_sar": money(number(selling) / q) if number(selling) is not None and q and q > 0 else None,
            "sale_price_before_tax_sar": money(number(selling_net) / q) if number(selling_net) is not None and q and q > 0 else None,
            "supplier_cost_sar": money(cost.get("base_total")) if available else None,
            "product_resources_cost_sar": money(cost.get("product_components_total")) if available else None,
            "customization_cost_sar": money(cost.get("selected_options_total")) if available else None,
            "packaging_cost_sar": _packaging(cost) if available else None,
            "product_cost_sar": cost_total, "shipping_cost_sar": shipping_parts[index],
            "historical_expected_product_cost_sar": money(cost.get("line_total")) if cost.get("historical_cost_verified") is True and cost.get("cost_stage") == "expected" else None,
            "direct_operating_expenses_sar": opex_parts[index],
            "customer_shipping_sar": shipping_paid_parts[index], "payment_fees_sar": fee_parts[index],
            "payment_fee_net_sar": fee_net_parts[index], "payment_fee_vat_sar": fee_vat_parts[index],
            "discount_sar": discounts[index], "advertising_cost_sar": money(ad_parts[index]),
            "profit_before_ads_sar": profit, "profit_after_ads_sar": _difference(profit, ad_parts[index]),
            "order_margin_before_shared_operating_expenses_sar": native_margin,
            "native_order_margin_complete": native_margin is not None,
            "margin_scope": MARGIN_SCOPE, "margin_source_contract": MARGIN_SOURCE,
            "expense_coverage_gaps": list(expense_gaps),
            "cost_authority": cost.get("cost_authority"), "cost_stage": cost.get("cost_stage"),
            "historical_cost_verified": available, "confirmed": confirmed,
            "cost_components": _components(cost) if available else [],
            "missing_cost_reasons": sorted(set(cost.get("missing_cost_reasons") or []) | (
                {"historical_mezan_cost_unproven"} if not available else set()))})
    product_cost = total(result, "product_cost_sar") if result else None
    execution = total([{"v": shipping}, {"v": fees}, {"v": direct_opex}], "v")
    before = (money(number(ex_vat) - number(product_cost) - number(execution))
              if confirmed and all(number(v) is not None for v in (ex_vat, product_cost, execution)) else None)
    # Reuse the canonical, pure order contribution reducer. Its scope covers
    # goods, shipping and payment only, before shared expenses. Sales VAT is
    # removed explicitly here because the native reducer uses order totals.
    # This separately named metric never fills strict profit/CPA/scale fields.
    from order_profitability_summary import summarize_order_profitability
    native_lines = [{"line_total": row["product_cost_sar"],
                     "mezan_cost_complete": row["product_cost_sar"] is not None,
                     "missing_cost_reasons": row["missing_cost_reasons"]} for row in result]
    native_summary = summarize_order_profitability(order, native_lines,
        {"shipping_cost_sar": money(shipping), "payment_fees_sar": money(fees) if actual_fee_complete else None})
    native_margin = (_difference(native_summary.get("profit_before_advertising_sar"), tax)
                     if confirmed else None)
    reasons = {reason for row in result for reason in row["missing_cost_reasons"]}
    if tax is None:
        reasons.add("sales_vat_missing")
    if shipping is None:
        reasons.add("historical_shipping_charge_unproven")
    if fees is None:
        reasons.add("historical_payment_fee_unproven")
    if direct_opex is None:
        reasons.add("direct_operating_expense_coverage_unproven")
    if not allocation_known:
        reasons.add("native_line_amounts_missing")
    if adjusted:
        reasons.add("refund_cost_reconciliation_required")
    if not confirmed:
        reasons.add("order_not_confirmed")
    fee_vat_gaps = set()
    if actual_fee and fee_vat is None:
        fee_vat_gaps.add("actual_payment_fee_vat_missing")
    elif actual_fee and fee_vat < 0:
        fee_vat_gaps.add("actual_payment_fee_vat_invalid")
    elif not actual_fee:
        fee_vat_gaps.add("payment_fee_vat_coverage_unproven")
    reasons.update(fee_vat_gaps)
    common_margin_gaps = reasons - {"direct_operating_expense_coverage_unproven"} - {
        reason for row in result for reason in row["missing_cost_reasons"]}
    for row in result:
        row["margin_missing_data"] = sorted(common_margin_gaps | set(row["missing_cost_reasons"]))
    return {"order_number": str(order.get("order_number") or ""), "order_key": _order_key(order),
        "status_category": status_category, "confirmed": confirmed,
        "revenue_sar": money(revenue), "revenue_ex_vat_sar": ex_vat, "sales_vat_sar": money(tax),
        "product_cost_sar": product_cost, "execution_cost_sar": execution,
        "shipping_cost_sar": money(shipping), "payment_fees_sar": money(fees),
        "payment_fee_net_sar": money(fee_net), "payment_fee_vat_sar": money(fee_vat),
        "payment_fee_allocation": "explicit_net_and_vat_separately_largest_remainder_halalas" if actual_fee_complete else None,
        "direct_operating_expenses_sar": money(direct_opex),
        "advertising_cost_sar": money(advertising), "profit_before_ads_sar": before,
        "profit_after_ads_sar": _difference(before, advertising), "products": result,
        "order_margin_before_shared_operating_expenses_sar": native_margin,
        "native_order_margin_complete": native_margin is not None,
        "margin_scope": MARGIN_SCOPE, "margin_source_contract": MARGIN_SOURCE,
        "margin_missing_data": sorted(reasons - {"direct_operating_expense_coverage_unproven"}),
        "expense_coverage_gaps": expense_gaps,
        "complete": before is not None, "missing_data": sorted(reasons),
        "source_updated_at": order.get("updated_at") or order.get("last_salla_direct_sync_at"),
        "sources": {"sales": "unified_orders:order_total_sar:explicit_order_fx",
            "product_cost": "order_cost_authority:historical_snapshots_or_verified_actual_or_approved_correction",
            "shipping": direct.get("shipping_cost_source"), "payment_fees": direct.get("payment_fee_source"),
            "advertising": "saved_order_allocation_matching_current_revenue" if advertising is not None else None}}


def _components(cost):
    # Preserve financial leaf costs and identity, never supplier/customer free text.
    result = []
    for row in cost.get("components_detail") or []:
        if not isinstance(row, dict):
            continue
        result.append({key: row[key] for key in ("kind", "product_id", "variant_id", "resource_id", "quantity",
            "unit_cost", "total_cost", "line_cost_sar", "cost_stage", "cost_source") if key in row})
    return result[:100]


def _packaging(cost):
    rows = cost.get("components_detail")
    if not isinstance(rows, list):
        return None
    # A combined resource total does not establish which portion was packaging.
    selected = [row for row in rows if isinstance(row, dict) and row.get("kind") in {"packaging", "box", "bag"}]
    amounts = [first_number(row, "total_cost", "line_cost_sar", "line_total") for row in selected]
    return money(sum(amounts, Decimal(0))) if selected and all(v is not None for v in amounts) else None


def product_summary(facts, arguments):
    groups = defaultdict(list)
    for fact in facts:
        for row in fact["products"]:
            if any(arguments.get(key) and arguments[key] != row[key] for key in ("product_id", "sku", "variant_id")):
                continue
            groups[(row["product_id"], row["sku"], row["variant_id"])].append((fact, row))
    result = []
    target = number(arguments.get("target_profit_per_order_sar", 0))
    target_margin = number(arguments.get("target_profit_margin_percent"))
    for identity, entries in sorted(groups.items()):
        confirmed = [row for fact, row in entries if fact["confirmed"]]
        orders = {fact["order_key"] for fact, row in entries if fact["confirmed"]}
        count = len(orders)
        quantity = total(confirmed, "quantity")
        revenue, profit = total(confirmed, "revenue_ex_vat_sar"), total(confirmed, "profit_before_ads_sar")
        native_margin = total(confirmed, "order_margin_before_shared_operating_expenses_sar") if confirmed else None
        before = profit if confirmed else None
        cpa = money(number(before) / count) if before is not None and count else None
        desired = money(number(revenue) * target_margin / 100 / count) if target_margin is not None and revenue is not None and count else target
        result.append({"product_id": identity[0], "sku": identity[1], "variant_id": identity[2],
            "confirmed_orders": count, "quantity": quantity, "all_orders": len({fact["order_key"] for fact, row in entries}),
            "pending_orders": len({fact["order_key"] for fact, row in entries if fact["status_category"] == "pending"}),
            "cancelled_orders": len({fact["order_key"] for fact, row in entries if fact["status_category"] == "cancelled"}),
            "refunded_orders": len({fact["order_key"] for fact, row in entries if fact["status_category"] == "refunded" or "refund_cost_reconciliation_required" in fact["missing_data"]}),
            **{key: total(confirmed, key) if confirmed else None for key in ("revenue_sar", "revenue_ex_vat_sar", "supplier_cost_sar",
                "product_resources_cost_sar", "customization_cost_sar", "packaging_cost_sar", "product_cost_sar", "shipping_cost_sar",
                "customer_shipping_sar", "payment_fees_sar", "discount_sar", "advertising_cost_sar", "profit_after_ads_sar", "direct_operating_expenses_sar", "historical_expected_product_cost_sar")},
            "payment_fee_net_sar": total(confirmed, "payment_fee_net_sar") if confirmed else None,
            "payment_fee_vat_sar": total(confirmed, "payment_fee_vat_sar") if confirmed else None,
            "sale_price_after_tax_sar": _weighted_price(confirmed, "sale_price_after_tax_sar"),
            "sale_price_before_tax_sar": _weighted_price(confirmed, "sale_price_before_tax_sar"),
            "profit_before_ads_sar": before, "known_profit_before_ads_subtotal_sar": known_total(confirmed, "profit_before_ads_sar"),
            "order_margin_before_shared_operating_expenses_sar": native_margin,
            "known_order_margin_before_shared_operating_expenses_subtotal_sar": known_total(confirmed, "order_margin_before_shared_operating_expenses_sar"),
            "native_order_margin_complete": bool(confirmed) and native_margin is not None,
            "margin_scope": MARGIN_SCOPE, "margin_source_contract": MARGIN_SOURCE,
            "margin_missing_data": sorted({reason for fact, row in entries for reason in row.get("margin_missing_data", [])}),
            "expense_coverage_gaps": sorted({reason for fact, row in entries for reason in row.get("expense_coverage_gaps", [])}),
            "contribution_margin_percent": money(number(before) / number(revenue) * 100) if before is not None and revenue and revenue > 0 else None,
            "break_even_cpa_sar": cpa,
            "target_cpa_sar": money(max(Decimal(0), number(cpa) - desired)) if cpa is not None and desired is not None else None,
            "requested_profit_feasible": number(cpa) >= desired if cpa is not None and desired is not None else None,
            "break_even_roas": money(number(revenue) / number(before)) if before is not None and before > 0 and revenue is not None else None,
            "direct_expenses_allocation": "explicit_complete_native_order_facts_only;shared_expenses_not_allocated",
            "cost_stages": sorted({row["cost_stage"] for fact, row in entries if row.get("cost_stage")}),
            "cost_authorities": sorted({row["cost_authority"] for fact, row in entries if row.get("cost_authority")}),
            "complete": bool(confirmed) and before is not None,
            "missing_data": sorted({reason for fact, row in entries for reason in fact["missing_data"]}),
            "allocation_basis": "order_totals_after_discounts_by_native_line_amount_largest_remainder_halalas",
            "product_cost_includes_resources_and_customization": True,
            "profit_scope": "order_contribution_ex_explicit_sales_vat_before_shared_operating_expenses",
            "source_updated_at": max((str(fact["source_updated_at"]) for fact, row in entries if fact.get("source_updated_at")), default=None)})
    return result


def _weighted_price(rows, key):
    q = total(rows, "quantity")
    if not rows or not q or any(number(row.get(key)) is None for row in rows):
        return None
    return money(sum((number(row[key]) * number(row["quantity"]) for row in rows), Decimal(0)) / number(q))
