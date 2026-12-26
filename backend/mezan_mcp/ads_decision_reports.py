"""Native expense and verified inventory presentation for decision tools."""
from collections import defaultdict
from datetime import date

from .ads_decision_profit import known_total, money, number, product_summary, total
from .ads_decision_sources import catalogue, fail


async def business_profitability(db, owner, period, facts, scopes):
    from expenses_routes import compute_operating_expenses_for_range
    from recurring_obligations_routes import compute_recurring_obligations_for_range
    from .ads_decision_marketing import spend_for_period
    first, last = date.fromisoformat(period["from_date"]), date.fromisoformat(period["to_date"])
    payroll = await compute_operating_expenses_for_range(db, owner, first, last)
    recurring = await compute_recurring_obligations_for_range(db, owner, first, last)
    ads = await spend_for_period(db, owner, period, scopes=scopes)
    confirmed = [fact for fact in facts if fact["confirmed"]]
    revenue, ex_vat = total(confirmed, "revenue_sar"), total(confirmed, "revenue_ex_vat_sar")
    product_cost = total(confirmed, "product_cost_sar")
    gross = money(number(ex_vat) - number(product_cost)) if ex_vat is not None and product_cost is not None else None
    contribution = total(confirmed, "profit_before_ads_sar")
    spend = ads.get("total_spend_sar")
    before_overhead = money(number(contribution) - number(spend)) if contribution is not None and spend is not None else None
    salaries = payroll.get("salaries_total")
    fixed = money(number(salaries) + number(recurring.get("total"))) if number(salaries) is not None and number(recurring.get("total")) is not None else None
    operating = money(number(before_overhead) - number(fixed)) if before_overhead is not None and fixed is not None else None
    adjusted = any("refund_cost_reconciliation_required" in fact["missing_data"] for fact in facts)
    if adjusted:
        operating = None
    days = (last - first).days + 1
    margin = number(contribution) / number(ex_vat) if contribution is not None and ex_vat is not None and ex_vat > 0 else None
    daily_fixed = number(fixed) / days if fixed is not None else None
    break_even = money(daily_fixed / margin) if daily_fixed is not None and margin is not None and margin > 0 else None
    from calendar import monthrange
    missing = {reason for fact in facts for reason in fact["missing_data"] if reason != "order_not_confirmed"}
    missing.update({"financing_and_income_tax_coverage_unproven", "shared_expense_coverage_requires_native_accounting_review"})
    return {"confirmed_orders": len(confirmed), "pending_orders": sum(f["status_category"] == "pending" for f in facts),
        "cancelled_orders": sum(f["status_category"] == "cancelled" for f in facts),
        "refunded_orders": sum(f["status_category"] == "refunded" for f in facts),
        "confirmed_sales_sar": revenue, "sales_ex_vat_sar": ex_vat, "sales_vat_sar": total(confirmed, "sales_vat_sar"),
        "cost_of_goods_sar": product_cost, "gross_profit_sar": gross,
        "shipping_cost_sar": total(confirmed, "shipping_cost_sar"), "payment_fees_sar": total(confirmed, "payment_fees_sar"),
        "product_cost_includes_customization_packaging": True,
        "salaries_sar": salaries, "rentals_sar": recurring.get("rentals_total"),
        "subscriptions_and_renewals_sar": recurring.get("renewals_total"), "recurring_expenses_by_type": recurring.get("by_type"),
        "fixed_expenses_sar": fixed, "variable_order_costs_sar": total(confirmed, "execution_cost_sar"),
        "operating_expenses_sar": fixed, "contribution_before_ads_sar": contribution,
        "contribution_after_ads_sar": before_overhead, "advertising_spend_sar": spend,
        "advertising": ads, "operating_profit_known_scope_sar": operating,
        "net_profit_sar": None, "complete": False,
        "daily_break_even_sales_before_ads_sar": break_even,
        "monthly_break_even_sales_before_ads_sar": money(number(break_even) * monthrange(last.year, last.month)[1]) if break_even is not None else None,
        "break_even_basis": "fixed_accrual_per_calendar_day_divided_by_confirmed_contribution_margin_before_ads",
        "average_order_value_sar": money(number(revenue) / len(confirmed)) if revenue is not None and confirmed else None,
        "average_profit_before_ads_per_order_sar": money(number(contribution) / len(confirmed)) if contribution is not None and confirmed else None,
        "known_confirmed_profit_subtotal_sar": known_total(confirmed, "profit_before_ads_sar"),
        "month_end_profit_forecast_sar": None, "available_experiment_budget_sar": None,
        "expense_allocation": {"source": "operational_profit_sources:_component_readers",
            "salaries": "employee_payroll_status:effective_salary_history:calendar_days:unpaid_leave",
            "recurring": "recurring_obligations_routes:obligation_daily_amount",
            "shared_costs_allocated_to_products": False,
            "legacy_rentals_prepaids_and_operating_total_added": False,
            "order_ad_allocations_subtracted_again": False,
            "direct_daily_expenses_coverage": "not_certified_by_native_operational_profit_contract"},
        "revenue_basis": "canonical_total_after_discounts_with_explicit_sales_vat_shown_separately",
        "missing_data": sorted(missing)}


async def inventory_availability(raw_db, db, owner, principal, arguments, period, products, facts):
    from . import inventory_read
    from .finance_projection import alias
    status = await inventory_read.read_ready(raw_db, principal, {"section": "status"})
    by_product = defaultdict(list)
    if status.get("snapshot_complete"):
        refs = [alias(owner, str(p.get("mezan_product_id") or p.get("id") or p.get("salla_product_id"))) for p in products]
        query = {"owner_id": owner, "generation": status["snapshot_generation"], "rows.product_id_ref": {"$in": refs}}
        cursor = raw_db[inventory_read.PAGES].find(query, {"rows": 1, "content_sha256": 1, "index": 1}).max_time_ms(1500).batch_size(4)
        page_count = 0
        try:
            async for page in cursor:
                page_count += 1
                if page_count > 400:
                    fail("inventory_page_capacity")
                rows = page.get("rows")
                inventory_read.validate_rows(rows)
                index = page.get("index")
                if (type(index) is not int or index < 0 or index * inventory_read.PAGE_SIZE >= status["total_records"]
                        or len(rows) != min(inventory_read.PAGE_SIZE, status["total_records"] - index * inventory_read.PAGE_SIZE)
                        or inventory_read.checksum(rows) != page.get("content_sha256")):
                    fail("inventory_snapshot_invalid")
                for row in rows:
                    if row.get("product_id_ref") in refs:
                        by_product[row["product_id_ref"]].append(row)
        finally:
            await cursor.close()
        after = await inventory_read.read_ready(raw_db, principal, {"section": "status", "expected_generation": status["snapshot_generation"]})
        if not after.get("snapshot_complete"):
            fail("inventory_observation_expired", 409)
    sold = defaultdict(lambda: defaultdict(float))
    for fact in facts:
        if fact["confirmed"]:
            for row in fact["products"]:
                sold[row["product_id"]][row["variant_id"]] += row["quantity"] or 0
    result = []
    days = (period["end"] - period["start"]).days
    for product in products:
        pid = str(product.get("salla_product_id") or product.get("id") or "")
        mezan_id = str(product.get("mezan_product_id") or product.get("id") or pid)
        groups = defaultdict(list)
        for row in by_product[alias(owner, mezan_id)]:
            groups[row.get("variant_id_ref")].append(row)
        if not groups:
            groups[None] = []
        variants = {alias(owner, str(v["id"])): str(v["id"]) for v in product.get("variants") or [] if v.get("id")}
        for variant_ref, rows in groups.items():
            variant = variants.get(variant_ref, "")
            if arguments.get("variant_id") and arguments["variant_id"] != variant:
                continue
            quantities = {key: total(rows, key) if rows else None for key in ("physical", "reserved", "held", "available")}
            sales = sold[pid].get(variant, 0) if variant else sum(sold[pid].values())
            daily = sales / days if days > 0 else None
            stock_days = money(number(quantities["available"]) / number(daily)) if quantities["available"] is not None and daily else None
            made_to_order = product.get("unlimited_quantity") is True
            result.append({"product_id": pid, "sku": product.get("sku"), "variant_id": variant or None,
                "variant_ref": variant_ref, **quantities,
                "made_to_order": made_to_order, "supplier_capacity_confirmed": False,
                "supplier_lead_time_days": product.get("supplier_lead_time_days", product.get("lead_time_days")),
                "average_daily_confirmed_units": money(daily), "days_until_stockout": stock_days,
                "at_risk_of_stockout": stock_days < 7 if stock_days is not None else None,
                "slow_moving": quantities["physical"] > 0 and sales == 0 and days >= 30 if quantities["physical"] is not None else None,
                "complete": bool(rows) and all(v is not None for v in quantities.values()) and status.get("snapshot_complete") is True,
                "observed_at": status.get("observed_at"), "source": "native_physical_inventory:verified_generation",
                "missing_data": (["physical_inventory_unproven"] if not rows else []) + (["supplier_capacity_or_lead_time_unproven"] if made_to_order else [])})
    return {"items": result, "snapshot_generation": status.get("snapshot_generation"), "observed_at": status.get("observed_at"),
        "snapshot_complete": status.get("snapshot_complete"), "update_state": status.get("update_state"),
        "last_error_code": status.get("last_error_code"), "complete": bool(result) and all(row["complete"] for row in result)}


async def dashboard(raw_db, db, owner, principal, arguments, period, facts):
    from .ads_decision_marketing import budget_monitor, campaign_profitability
    rows = product_summary(facts, {})
    campaigns = await campaign_profitability(db, owner, period, facts, arguments=arguments, scopes=principal.scopes)
    known = [row for row in rows if row.get("profit_before_ads_sar") is not None]
    best = sorted(known, key=lambda r: -r["profit_before_ads_sar"])[:5]
    products = []
    for row in best:
        products.extend(await catalogue(db, owner, {"product_id": row["product_id"], "limit": 1}))
    inventory = await inventory_availability(raw_db, db, owner, principal, arguments, period, products, facts)
    budget = await budget_monitor(db, owner, period, scopes=principal.scopes)
    return {"most_profitable_products": best,
        "loss_making_products": sorted([r for r in known if r["profit_before_ads_sar"] < 0], key=lambda r: r["profit_before_ads_sar"])[:5],
        "campaigns": campaigns, "budget": budget, "inventory": inventory,
        "scale_eligible_campaigns": [], "scale_gate": "requires_complete_campaign_profit_attribution_inventory_and_daily_spend",
        "budget_wasting_campaigns": [{key: row.get(key) for key in ("platform", "account_id", "campaign_id", "spend_sar", "profit_after_advertising_sar")}
            for row in campaigns.get("items", []) if row.get("spend_sar") and row.get("salla_confirmed_orders") == 0][:5],
        "missing_cost_products": [{key: row.get(key) for key in ("product_id", "sku", "variant_id", "missing_data")} for row in rows if not row["complete"]][:5],
        "profitability_opportunities": ["resolve_missing_historical_costs", "confirm_supplier_capacity_before_scaling"] if any(not row["complete"] for row in rows) else [],
        "complete": False}
