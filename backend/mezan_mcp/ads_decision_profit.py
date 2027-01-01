"""Presentation calculations over existing Mezan order-cost authority; no writers."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MARGIN_SCOPE = "native_order_margin_ex_explicit_sales_vat_before_unallocated_direct_and_shared_expenses"
MARGIN_SOURCE = "order_profitability_summary:summarize_order_profitability"
NATIVE_COST_SCOPES = {
    "operational_balance_engine:frozen_confirmed_shipping": "native_confirmed_order_shipping_aggregate",
    "accounting_shipping_native:verified_unreversed_journal": "sealed_native_shipping_source_and_unreversed_journal",
    "dashboard_operational_statement_fees:accepted_actual_events": "native_accepted_order_payment_capture_and_refund_events",
    "settlements_import:consolidated_exact_current_file_rows": "last_native_import_file_matching_current_actual_fields;not_full_payment_timeline",
}
NATIVE_SHIPPING_SOURCES = ("operational_balance_engine:frozen_confirmed_shipping", "accounting_shipping_native:verified_unreversed_journal")
NATIVE_PAYMENT_SOURCES = ("dashboard_operational_statement_fees:accepted_actual_events", "settlements_import:consolidated_exact_current_file_rows")
# These codes are native reader outcomes, never provider text or source IDs.
NATIVE_COST_GAPS = frozenset("""
    historical_shipping_actual_unavailable legacy_posted_shipping_event_needs_separate_verified_journal_adapter
    native_accepted_payment_fee_unavailable native_accepted_payment_fee_incomplete
    native_cost_read_timeout native_cost_source_capacity native_cost_read_capacity native_cost_source_unavailable
    native_cost_collection_denied native_cost_tenant_scope_denied native_cost_evidence_review_required
    native_cost_source_revision_unproven native_shipping_evidence_invalid native_payment_evidence_invalid
    native_shipping_complete_proof_missing native_payment_complete_proof_missing
    native_state_header_unavailable native_state_revision_changed native_state_integrity_unavailable
    native_state_manifest_capacity native_state_selected_roots_capacity native_state_packet_capacity
    native_state_selected_pages_capacity native_state_shape_invalid native_state_entry_capacity
    native_order_version_unproven native_order_version_changed native_order_authoritative_refresh_required
    native_shipping_delivery_binding_incomplete native_shipping_source_review_required
    native_shipping_confirmed_fee_mismatch native_shipping_component_set_not_certified
    native_shipping_event_identity_ambiguous native_shipping_sealed_source_binding_invalid
    native_shipping_order_amount_changed native_shipping_tax_components_invalid
    native_zero_shipping_contract_journal_proof_unavailable native_shipping_journal_scope_invalid
    native_shipping_journal_metadata_changed native_shipping_retained_rate_mismatch
    native_shipping_journal_legs_mismatch native_shipping_multiple_accounting_authorities
    native_shipping_journal_or_source_integrity_invalid native_payment_order_identity_changed
    native_payment_refund_coverage_changed native_payment_pending_refund_coverage_unproven
    native_payment_actual_statement_required native_payment_fee_vat_unverified
    native_payment_current_order_binding_invalid native_imported_settlement_trace_missing_or_ambiguous
    native_imported_settlement_source_or_currency_mismatch native_imported_settlement_application_binding_unproven
    native_imported_settlement_amounts_or_identity_incomplete native_imported_settlement_economic_identity_ambiguous
    native_imported_zero_vat_column_provenance_unavailable native_imported_settlement_gross_net_not_reconciled
    native_imported_settlement_current_order_mismatch native_imported_settlement_refund_or_cancel_review_required
    native_imported_settlement_trace_invalid provider_statement_fee_review_required
    provider_statement_fee_provider_conflict provider_split_payment_review_required provider_statement_refund_alias_review
    provider_statement_fee_currency_conflict provider_statement_fee_coverage_incomplete
    provider_statement_fee_evidence_changed provider_statement_fee_amount_conflict provider_statement_fee_scope_limit
    provider_statement_fee_source_invalid provider_statement_fee_source_future provider_statement_fee_order_ambiguous
""".split())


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


def _native_gap_codes(values):
    if not isinstance(values, (list, tuple)):
        return ["native_cost_evidence_review_required"] if values else []
    result = {value for value in values if isinstance(value, str) and value in NATIVE_COST_GAPS}
    if any(not isinstance(value, str) or value not in NATIVE_COST_GAPS for value in values):
        result.add("native_cost_evidence_review_required")
    return sorted(result)


def _native_cent(value):
    # Reader financial leaves are scalar SAR values already at halala precision.
    if isinstance(value, (dict, list, tuple)):
        return None
    value = number(value)
    try:
        return value if value is not None and value == value.quantize(Decimal(".01")) else None
    except InvalidOperation:
        return None


def _native_cost_components(evidence):
    """Consume an internal reader result; public output is an explicit allowlist.

    The loader owns tenant/order/snapshot qualification. This pure consumer
    cannot promote raw order actuals, saved revenue-only facts, or free text
    into that proof. A component may remain usable when another native source
    was unavailable; source coverage gaps remain separately disclosed.
    """
    evidence = evidence if isinstance(evidence, dict) else {}
    revision = evidence.get("source_revision")
    valid_revision = (isinstance(revision, dict) and type(revision.get("revision")) is int
                      and revision["revision"] >= 0 and revision.get("status") == "active")
    result = {"revision": revision["revision"] if valid_revision else None,
              "source_coverage_gaps": _native_gap_codes(evidence.get("gaps")),
              "scope": "native_historical_shipping_and_actual_payment_only"}
    for name in ("shipping", "payment"):
        raw = evidence.get(name)
        raw = raw if isinstance(raw, dict) else {}
        allowed = NATIVE_SHIPPING_SOURCES if name == "shipping" else NATIVE_PAYMENT_SOURCES
        source = raw.get("source") if raw.get("source") in allowed else None
        gaps = set(_native_gap_codes(raw.get("gaps")))
        if not valid_revision:
            gaps.add("native_cost_source_revision_unproven")
        value = _native_cent(raw.get("amount_sar"))
        complete = raw.get("complete") is True and source is not None and valid_revision and not gaps and value is not None
        details = {}
        if name == "payment":
            net, vat = _native_cent(raw.get("fee_net_sar")), _native_cent(raw.get("fee_vat_sar"))
            complete = complete and net is not None and vat is not None and net + vat == value
            details = {"fee_net_sar": money(net) if complete else None, "fee_vat_sar": money(vat) if complete else None,
                "vat_treatment": ("native_actual_statement_net_plus_explicit_vat" if source == allowed[0]
                    else "native_imported_positive_explicit_vat_reconciled_to_gross_net" if source else None)}
        else:
            expense, vat, gross = (_native_cent(raw.get(key)) for key in ("expense_net_sar", "input_vat_sar", "gross_payable_sar"))
            if source == allowed[1]:
                complete = complete and all(v is not None and v >= 0 for v in (expense, vat, gross)) and expense == value and expense + vat == gross
                treatment = "native_sealed_separate_input_vat"
            else:
                complete = (complete and value >= 0 and gross == value
                            and raw.get("expense_net_sar") is None and raw.get("input_vat_sar") is None)
                treatment = "native_recorded_aggregate_fee_no_separate_input_vat_assertion" if source else None
            details = {"expense_net_sar": money(expense) if complete else None,
                "input_vat_sar": money(vat) if complete else None, "gross_payable_sar": money(gross) if complete else None,
                "vat_treatment": treatment}
        if not complete:
            gaps.add("native_" + name + ("_evidence_invalid" if raw.get("complete") is True else "_complete_proof_missing"))
        subtotal = _native_cent(raw.get("known_subtotal_sar"))
        result[name] = {"amount_sar": money(value) if complete else None,
            "known_subtotal_sar": money(subtotal) if source is not None and valid_revision else None,
            "complete": bool(complete), "source": source,
            "proof_scope": NATIVE_COST_SCOPES.get(source), **details, "gaps": sorted(gaps)}
    return result


def order_facts(order, costs, settings, configs, status_category, *, native_cost_evidence=None):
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
    qualified = _native_cost_components(native_cost_evidence) if native_cost_evidence is not None else None
    if qualified is not None:
        # Public loaders always provide the reader result (or an empty mapping).
        # None preserves arithmetic compatibility for legacy internal callers.
        shipping = number(qualified["shipping"]["amount_sar"])
        fees = number(qualified["payment"]["amount_sar"])
        fee_net = number(qualified["payment"]["fee_net_sar"])
        fee_vat = number(qualified["payment"]["fee_vat_sar"])
        actual_fee_complete = qualified["payment"]["complete"]
    direct = {"shipping_cost_source": "saved_order_financial_fact" if shipping is not None else "historical_charge_unproven",
        "payment_fee_source": "actual_statement_net_plus_explicit_vat" if actual_fee and fees is not None else "saved_order_financial_fact" if fees is not None else "historical_charge_unproven"}
    if qualified is not None:
        direct = {"shipping_cost_source": qualified["shipping"]["source"] if shipping is not None else "historical_charge_unproven",
            "payment_fee_source": qualified["payment"]["source"] if fees is not None else "historical_charge_unproven"}
    native_fact = next((value for value in (order.get("mezan_profit"), order.get("profit_facts"), order.get("profit"))
        if isinstance(value, dict) and (value.get("known") is True or value.get("profit_accounting_known") is True)
        and number(value.get("revenue_sar")) == number(revenue)), {})
    direct_opex = number(native_fact.get("direct_operating_expenses_sar")) if bound_fact and native_fact.get("direct_operating_expenses_complete") is True else None
    if qualified is not None:
        # This reader certifies only historical shipping/payment components.
        # Raw order fields do not establish other direct expense coverage.
        direct_opex = None
    if direct_opex is not None and direct_opex < 0:
        direct_opex = None
    expense_gaps = ["shared_operating_expenses_not_allocated"]
    if direct_opex is None:
        expense_gaps.insert(0, "direct_operating_expense_coverage_unproven")
    # Pending refunds require reconciliation before profit can be confirmed,
    # but only the refunded lifecycle or recorded actual refunds count as executed.
    refund_adjustment = status_category == "refunded" or any(
        (number(order.get(field)) or Decimal(0)) > 0 for field in
        ("actual_refund_amount", "actual_partial_refund_amount"))
    pending_refund = (number(order.get("pending_refund_amount")) or Decimal(0)) > 0
    adjusted = status_category == "cancelled" or refund_adjustment or pending_refund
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
        components, components_complete = _component_details(cost, q) if available else ([], False)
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
            "packaging_cost_sar": _packaging(cost, details=(components, components_complete)) if available else None,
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
            "cost_components": components,
            "cost_components_complete": components_complete,
            "cost_components_missing_data": [] if components_complete else ["historical_cost_breakdown_unavailable"],
            "cost_components_amount_basis": "frozen_component_amounts_before_aggregate_rounding",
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
    if qualified is not None:
        fee_vat_gaps.update(gap for name in ("shipping", "payment") for gap in qualified[name]["gaps"])
    elif actual_fee and fee_vat is None:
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
        "refund_adjustment_present": refund_adjustment,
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
        **({"cost_component_provenance": qualified} if qualified is not None else {}),
        "source_updated_at": order.get("updated_at") or order.get("last_salla_direct_sync_at"),
        "sources": {"sales": "unified_orders:order_total_sar:explicit_order_fx",
            "product_cost": "order_cost_authority:historical_snapshots_or_verified_actual_or_approved_correction",
            "shipping": direct.get("shipping_cost_source"), "payment_fees": direct.get("payment_fee_source"),
            "advertising": "saved_order_allocation_matching_current_revenue" if advertising is not None else None}}


def _component_details(cost, quantity=None):
    try:
        return _frozen_component_details(cost, quantity)
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return [], False


def _legacy_component_details(cost):
    """Normalize optional legacy evidence without copying arbitrary payloads."""
    rows = cost.get("components_detail")
    parent = number(cost.get("line_total"))
    if not isinstance(rows, list) or not rows or len(rows) > 100 or parent is None or parent < 0:
        return [], False
    result, amounts = [], []
    for source in rows:
        if not isinstance(source, dict) or source.get("kind") not in {
                "product", "component", "resource", "service", "packaging", "box", "bag"}:
            return [], False
        row, values = {"kind": source["kind"]}, {}
        for key in ("quantity", "unit_cost", "total_cost", "line_cost_sar", "line_total"):
            if key not in source:
                continue
            raw = source[key]
            if (isinstance(raw, bool) or not isinstance(raw, (str, int, float, Decimal))
                    or isinstance(raw, str) and len(raw) > 128):
                return [], False
            value = number(raw)
            if value is None or value < 0 or number(float(value)) is None:
                return [], False
            values[key], row[key] = value, float(value)
        aliases = [values[key] for key in ("total_cost", "line_cost_sar", "line_total") if key in values]
        if not aliases or any(value != aliases[0] for value in aliases) or aliases[0] > parent:
            return [], False
        if ("quantity" in values and "unit_cost" in values
                and values["quantity"] * values["unit_cost"] != aliases[0]):
            return [], False
        row["total_cost"] = float(aliases[0])
        for key in ("product_id", "variant_id", "resource_id"):
            value = source.get(key)
            if isinstance(value, str) and value.strip() and len(value) <= 100 and all(
                    ord(char) >= 32 and not 127 <= ord(char) <= 159 for char in value):
                row[key] = str(value)
            elif isinstance(value, int) and not isinstance(value, bool) and -(2**63) <= value < 2**63:
                row[key] = int(value)
        if cost.get("cost_stage") in {"actual", "expected"}:
            row["cost_stage"] = cost["cost_stage"]
        result.append(row)
        amounts.append(aliases[0])
    subtotal = sum(amounts, Decimal(0))
    if subtotal > parent:
        return [], False
    return result, subtotal == parent and cost.get("cost_detail_scope_complete") is not False


def _frozen_component_details(cost, quantity=None):
    """Present frozen authority cells without repricing or adding deductions.

    Native cells are per unit; consumed bundles can retain distinct unit costs.
    Their labels and grouping keys are not public financial evidence. Only a
    bounded, reconciled breakdown can claim completeness independently of the
    already verified whole-line cost.
    """
    native = any(key in cost for key in ("cost_detail_cells", "cost_detail_units",
        "applied_product_resources", "applied_option_costs"))
    if not native:
        return _legacy_component_details(cost)
    quantity = number(quantity if quantity is not None else cost.get("quantity"))
    if quantity is None or quantity <= 0:
        return [], False
    # Bound nested detail before asking the native presentation helper to copy it.
    for key in ("cost_detail_cells", "cost_detail_units", "applied_product_resources", "applied_option_costs"):
        rows = cost.get(key)
        if rows is not None and (not isinstance(rows, list) or len(rows) > 100
                or any(not isinstance(row, dict) for row in rows)):
            return [], False
    units = cost.get("cost_detail_units") or []
    if units and any(not isinstance(unit.get("cost_detail_cells"), list)
            or not unit["cost_detail_cells"] or len(unit["cost_detail_cells"]) > 100
            or any(not isinstance(cell, dict) for cell in unit["cost_detail_cells"]) for unit in units):
        return [], False
    if len(cost.get("cost_detail_cells") or []) + sum(len(unit["cost_detail_cells"]) for unit in units) > 100:
        return [], False
    if units:
        counts = [number(unit.get("quantity")) for unit in units]
        amounts = [number(unit.get("line_total")) for unit in units]
        if (any(value is None or value <= 0 for value in counts)
                or any(value is None or value < 0 for value in amounts)
                or sum(counts, Decimal(0)) != quantity
                or money(sum(amounts, Decimal(0))) != money(cost.get("line_total"))):
            return [], False
    cells = [*(cost.get("cost_detail_cells") or []),
        *(cell for unit in units for cell in unit["cost_detail_cells"])]
    if any(isinstance(cell.get("unit_cost"), (dict, list, tuple)) for cell in cells):
        return [], False
    if not (units or cost.get("cost_detail_cells") or (
            "applied_product_resources" in cost and "applied_option_costs" in cost)):
        return [], False
    from sold_product_cost_details import detail_groups
    try:
        groups = detail_groups(cost, {}, quantity)
        if units and len(groups) != len(units):
            return [], False
        result, amounts, counts = [], [], []
        for group in groups:
            count, amount = number(group.get("quantity")), number(group.get("total_cost"))
            cells = group.get("cells")
            if (count is None or count <= 0 or amount is None or amount < 0
                    or not isinstance(cells, list) or not cells or len(result) + len(cells) > 100):
                return [], False
            subtotal = Decimal(0)
            for cell in cells:
                if cell.get("status") in {"included_in_base", "not_required"}:
                    continue
                unit = number(cell.get("unit_cost"))
                kind = cell.get("kind")
                if (cell.get("status") != "costed" or unit is None or unit < 0
                        or kind not in {"product", "component", "service", "packaging", "box", "bag"}):
                    return [], False
                subtotal += unit * count
                row = {"kind": kind, "quantity": float(count), "unit_cost": float(unit),
                    "total_cost": float(unit * count), "cost_stage": cost.get("cost_stage")}
                for key in ("product_id", "resource_id"):
                    value = cell.get(key)
                    if isinstance(value, (str, int)) and not isinstance(value, bool):
                        row[key] = value
                result.append(row)
            if money(subtotal) != money(amount):
                return [], False
            amounts.append(amount)
            counts.append(count)
        if (sum(counts, Decimal(0)) != quantity
                or money(sum(amounts, Decimal(0))) != money(cost.get("line_total"))):
            return [], False
        return result, (bool(result) and cost.get("cost_detail_scope_complete") is not False
            and all(unit.get("cost_detail_scope_complete") is not False for unit in units))
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return [], False


def _components(cost, quantity=None):
    return _component_details(cost, quantity)[0]


def _packaging(cost, *, details=None):
    native = any(key in cost for key in ("cost_detail_cells", "cost_detail_units",
        "applied_product_resources", "applied_option_costs"))
    rows, complete = details if details is not None else _component_details(cost)
    selected = [row for row in rows if row["kind"] in {"packaging", "box", "bag"}]
    if not selected or native and not complete:
        return None
    # Valid partial legacy detail can establish an explicit packaging subtotal
    # while the complete product breakdown remains unknown.
    return total(selected, "total_cost")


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
            "refunded_orders": len({fact["order_key"] for fact, row in entries if fact["status_category"] == "refunded"
                or fact.get("refund_adjustment_present") is True}),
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
