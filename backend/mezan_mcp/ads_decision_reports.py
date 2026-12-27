"""Native expense and verified inventory presentation for decision tools."""
from collections import defaultdict
from datetime import date

from .ads_decision_profit import MARGIN_SCOPE, MARGIN_SOURCE, known_total, money, number, product_summary, total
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
    order_margin = total(confirmed, "order_margin_before_shared_operating_expenses_sar") if confirmed else None
    margin_complete = bool(confirmed) and all(fact.get("native_order_margin_complete") is True for fact in confirmed) and order_margin is not None
    if not margin_complete:
        order_margin = None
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
        "order_margin_before_shared_operating_expenses_sar": order_margin,
        "known_order_margin_before_shared_operating_expenses_subtotal_sar": known_total(confirmed, "order_margin_before_shared_operating_expenses_sar"),
        "native_order_margin_complete": margin_complete, "margin_scope": MARGIN_SCOPE, "margin_source_contract": MARGIN_SOURCE,
        "order_margin_after_ads_before_unallocated_expenses_sar": money(number(order_margin) - number(spend)) if order_margin is not None and spend is not None else None,
        "margin_missing_data": sorted({gap for fact in confirmed for gap in fact.get("margin_missing_data", [])}),
        "expense_coverage_gaps": sorted({gap for fact in confirmed for gap in fact.get("expense_coverage_gaps", [])}),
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
    from datetime import datetime, timezone
    from pymongo.read_concern import ReadConcern
    from . import inventory_read
    from .finance_projection import alias
    from salla_stock_opening import normalize_variants
    status = await inventory_read.read_ready(raw_db, principal, {"section": "status"})
    by_product = defaultdict(list)
    if status.get("snapshot_complete"):
        refs = [alias(owner, str(p.get("mezan_product_id") or p.get("id") or p.get("salla_product_id"))) for p in products]
        generation=status["snapshot_generation"]
        count=status["total_records"]
        expected_pages=(count+inventory_read.PAGE_SIZE-1)//inventory_read.PAGE_SIZE
        if expected_pages>400:
            fail("inventory_page_capacity")
        selector={"owner_id":owner,"generation":generation}
        # Prove that every canonical page is present before a filtered page
        # query can establish product coverage. Headers and selected contents
        # share their own read-only inventory snapshot; the financial snapshot
        # and its generation must never be presented as the same authority.
        async with await raw_db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern("snapshot")):
                headers={}
                columns={"index":1,"content_sha256":1,"row_count":{"$cond":[
                    {"$isArray":"$rows"},{"$size":"$rows"},-1]}}
                cursor=raw_db[inventory_read.PAGES].find(selector,columns,session=session).max_time_ms(db.remaining_ms()).batch_size(16)
                try:
                    async for header in cursor:
                        db.consume(inventory_read.PAGES,[header])
                        index=header.get("index")
                        checksum=header.get("content_sha256")
                        if (type(index) is not int or not 0<=index<expected_pages or index in headers
                                or header.get("_id")!=inventory_read.page_key(owner,generation,index)
                                or header.get("row_count")!=min(inventory_read.PAGE_SIZE,count-index*inventory_read.PAGE_SIZE)
                                or not isinstance(checksum,str) or len(checksum)!=64
                                or any(char not in '0123456789abcdef' for char in checksum)):
                            fail("inventory_snapshot_invalid")
                        headers[index]=checksum
                        if len(headers)>expected_pages:
                            fail("inventory_snapshot_invalid")
                finally:
                    await cursor.close()
                if len(headers)!=expected_pages:
                    fail("inventory_snapshot_incomplete")
                query={**selector,"rows.product_id_ref":{"$in":refs}}
                cursor=raw_db[inventory_read.PAGES].find(query,{"rows":1,"content_sha256":1,"index":1},session=session).max_time_ms(db.remaining_ms()).batch_size(4)
                seen_pages,seen_rows=set(),set()
                try:
                    async for page in cursor:
                        db.consume(inventory_read.PAGES,[page])
                        rows=page.get("rows")
                        inventory_read.validate_rows(rows)
                        index=page.get("index")
                        if (type(index) is not int or index not in headers or index in seen_pages
                                or page.get("_id")!=inventory_read.page_key(owner,generation,index)
                                or len(rows)!=min(inventory_read.PAGE_SIZE,count-index*inventory_read.PAGE_SIZE)
                                or page.get("content_sha256")!=headers[index]
                                or inventory_read.checksum(rows)!=headers[index]):
                            fail("inventory_snapshot_invalid")
                        seen_pages.add(index)
                        for row in rows:
                            if row["row_ref"] in seen_rows:
                                fail("inventory_snapshot_invalid")
                            seen_rows.add(row["row_ref"])
                            if row.get("product_id_ref") in refs:
                                by_product[row["product_id_ref"]].append(row)
                finally:
                    await cursor.close()
        after = await inventory_read.read_ready(raw_db, principal, {"section": "status", "expected_generation": status["snapshot_generation"]})
        if not after.get("snapshot_complete"):
            fail("inventory_observation_expired", 409)
    identities={}
    for product in products:
        pid=str(product.get("salla_product_id") or product.get("mezan_product_id") or product.get("id") or "")
        for key in ("salla_product_id","mezan_product_id","id"):
            value=product.get(key)
            if value is not None:
                value=str(value)
                if value in identities and identities[value]!=pid:
                    fail("inventory_catalog_identity_ambiguous",409)
                identities[value]=pid
    sold=defaultdict(lambda:defaultdict(lambda:number(0)))
    missing_sales=set()
    for fact in facts:
        if fact["confirmed"]:
            for row in fact["products"]:
                pid=identities.get(str(row.get("product_id") or ""))
                if pid is None:
                    continue
                variant=str(row.get("variant_id") or "")
                quantity=number(row.get("quantity"))
                if quantity is None or quantity<0:
                    missing_sales.add((pid,variant))
                else:
                    sold[pid][variant]+=quantity
    result = []
    observed_end=min(period["end"],period.get("now") or datetime.now(timezone.utc))
    days=max(0.0,(observed_end-period["start"]).total_seconds()/86400)
    for product in products:
        pid = str(product.get("salla_product_id") or product.get("mezan_product_id") or product.get("id") or "")
        mezan_id = str(product.get("mezan_product_id") or product.get("id") or pid)
        groups = defaultdict(list)
        for row in by_product[alias(owner, mezan_id)]:
            groups[row.get("variant_id_ref")].append(row)
        variants = {}
        for variant in normalize_variants(product).get("variants") or []:
            value = variant.get("id") if isinstance(variant, dict) else None
            if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value) == "":
                continue
            ref = alias(owner, str(value))
            if ref in variants:
                fail("inventory_variant_catalog_identity_ambiguous", 409)
            variants[ref] = {**variant, "id": str(value)}
        if arguments.get("variant_id"):
            requested = alias(owner, arguments["variant_id"])
            if requested not in variants:
                continue
            # A catalogue identity can be known while its physical stock is
            # unproven. Never borrow aggregate or another variant's rows.
            groups.setdefault(requested, [])
        elif not groups:
            groups[None] = []
        for variant_ref, rows in groups.items():
            variant=str(variants.get(variant_ref,{}).get("id") or "")
            variant_known=variant_ref is None or variant_ref in variants
            if arguments.get("variant_id") and arguments["variant_id"] != variant:
                continue
            quantities = {key: total(rows, key) if rows else None for key in ("physical", "reserved", "held", "available")}
            physical_complete=bool(rows) and status.get("snapshot_complete") is True and status.get("warning_count")==0
            known_quantities=dict(quantities)
            if not physical_complete:
                quantities={key:None for key in quantities}
            sales_missing=((pid,variant) in missing_sales if variant_ref is not None else any(key[0]==pid for key in missing_sales))
            sales=(sold[pid].get(variant,number(0)) if variant_ref is not None else sum(sold[pid].values(),number(0))) if variant_known and not sales_missing else None
            daily=number(sales)/number(days) if sales is not None and days>0 else None
            stock_days = money(number(quantities["available"]) / number(daily)) if quantities["available"] is not None and daily else None
            made_to_order = product.get("unlimited_quantity") is True
            lead=number(product.get("supplier_lead_time_days",product.get("lead_time_days")))
            lead=money(lead) if lead is not None and 0<=lead<=3650 else None
            missing=[]
            if not physical_complete:missing.append("physical_inventory_coverage_unproven")
            if not variant_known:missing.append("inventory_variant_catalog_identity_missing")
            if sales_missing:missing.append("confirmed_sales_quantity_missing")
            if made_to_order:missing.append("supplier_capacity_or_lead_time_unproven")
            result.append({"product_id": pid, "sku": variants.get(variant_ref,{}).get("sku") or product.get("sku"), "variant_id": variant or None,
                "variant_ref": variant_ref, **quantities,
                "known_observed_quantities":known_quantities,
                "made_to_order": made_to_order, "supplier_capacity_confirmed": False,
                "supplier_lead_time_days":lead,
                "average_daily_confirmed_units": money(daily), "days_until_stockout": stock_days,
                "sales_observation_days":round(days,6),"average_daily_sales_basis":"confirmed_purchased_units_per_elapsed_riyadh_day",
                "at_risk_of_stockout": stock_days < 7 if stock_days is not None else None,
                "slow_moving": quantities["physical"]>0 and sales==0 and days>=30 if quantities["physical"] is not None and sales is not None else None,
                "physical_inventory_complete":physical_complete and all(v is not None for v in quantities.values()),
                "complete":physical_complete and all(v is not None for v in quantities.values()) and variant_known and sales is not None and not made_to_order,
                "observed_at": status.get("observed_at"), "source": "native_physical_inventory:verified_generation",
                "missing_data":missing})
    return {"items": result, "snapshot_generation": status.get("snapshot_generation"), "observed_at": status.get("observed_at"),
        "snapshot_complete": status.get("snapshot_complete"), "update_state": status.get("update_state"),
        "last_error_code": status.get("last_error_code"), "complete": bool(result) and all(row["complete"] for row in result)}


async def dashboard(raw_db, db, owner, principal, arguments, period, facts):
    from fastapi import HTTPException
    from .ads_decision_marketing import budget_monitor, campaign_profitability
    rows = product_summary(facts, {})
    campaigns = await campaign_profitability(db, owner, period, facts, arguments=arguments, scopes=principal.scopes)
    known = [row for row in rows if row.get("profit_before_ads_sar") is not None]
    best = sorted(known, key=lambda r: -r["profit_before_ads_sar"])[:5]
    wanted = sorted({row["product_id"] for row in best} | {product["product_id"] for row in campaigns.get("items", [])
        if row.get("eligible_to_scale") for product in row.get("purchased_products") or [] if product.get("product_id")})
    products = (await catalogue(db, owner, {"_product_ids": wanted, "limit": 25}))[:25] if wanted else []
    try:
        inventory = await inventory_availability(raw_db, db, owner, principal, arguments, period, products, facts)
    except HTTPException as error:
        code = error.detail.get("code") if isinstance(error.detail, dict) else None
        if not ((error.status_code == 403 and code == "finance_mcp_inventory_disabled") or (error.status_code in {409, 503} and code in {
            "finance_mcp_inventory_snapshot_not_ready", "finance_mcp_inventory_generation_changed",
            "finance_mcp_inventory_source_capacity", "finance_mcp_inventory_snapshot_capacity",
            "finance_mcp_decision_inventory_page_capacity", "finance_mcp_decision_inventory_snapshot_incomplete",
        })):
            raise
        inventory = {"read_only": True, "snapshot_complete": False, "complete": False,
            "items": [], "availability_proven": False, "missing_data": [code]}
    budget = await budget_monitor(db, owner, period, scopes=principal.scopes)
    return {"most_profitable_products": best,
        "loss_making_products": sorted([r for r in known if r["profit_before_ads_sar"] < 0], key=lambda r: r["profit_before_ads_sar"])[:5],
        "campaigns": campaigns, "budget": budget, "inventory": inventory,
        "scale_eligible_campaigns": scale_readiness(campaigns, inventory, budget, products),
        "scale_gate": "complete_actual_profit_attribution_stock_current_hourly_spend_and_current_commitment_catalogue;proposal_still_requires_native_authority",
        "budget_wasting_campaigns": [{key: row.get(key) for key in ("platform", "account_id", "campaign_id", "spend_sar", "profit_after_advertising_sar")}
            for row in campaigns.get("items", []) if row.get("spend_sar") and (row.get("salla") or {}).get("confirmed_orders") == 0][:5],
        "missing_cost_products": [{key: row.get(key) for key in ("product_id", "sku", "variant_id", "missing_data")} for row in rows if not row["complete"]][:5],
        "profitability_opportunities": ["resolve_missing_historical_costs", "confirm_supplier_capacity_before_scaling"] if any(not row["complete"] for row in rows) else [],
        "complete": False}


def scale_readiness(campaigns, inventory, budget, products):
    """A bounded proposal candidate, never permission or an ad execution."""
    budgets = budget.get("budgets") or {}
    if (campaigns.get("complete") is not True or inventory.get("snapshot_complete") is not True
            or budget.get("complete") is not True or budgets.get("complete") is not True
            or not budgets.get("items") or any(row.get("current") is not True for row in budgets["items"])
            or number(budget.get("remaining_sar")) is None or number(budget["remaining_sar"]) <= 0
            or any(alert in budget.get("alerts", []) for alert in ("daily_cap_reached", "forecast_exceeds_daily_cap", "spend_coverage_incomplete"))):
        return []
    aliases = {str(product[key]): str(product.get("salla_product_id") or product.get("id")) for product in products
               for key in ("salla_product_id", "mezan_product_id", "id") if product.get(key)}
    available = defaultdict(list)
    for row in inventory.get("items") or []:
        available[(row.get("product_id"), row.get("variant_id") or "")].append(row)
    result = []
    for campaign in campaigns.get("items") or []:
        purchased = campaign.get("purchased_products") or []
        if campaign.get("complete") is not True or not campaign.get("eligible_to_scale") or not purchased:
            continue
        ready = True
        for product in purchased:
            pid = aliases.get(str(product.get("product_id") or ""))
            rows = available.get((pid, str(product.get("variant_id") or ""))) or []
            quantity = number(product.get("quantity"))
            if (not rows or quantity is None or quantity <= 0 or any(row.get("complete") is not True
                    or row.get("made_to_order") and row.get("supplier_capacity_confirmed") is not True
                    or number(row.get("available")) is None for row in rows)
                    or sum((number(row["available"]) for row in rows), number(0)) <= 0):
                ready = False
                break
        if ready:
            result.append({key: campaign.get(key) for key in ("platform", "account_id", "campaign_id", "group_id", "ad_id",
                "profit_after_advertising_sar", "cost_per_confirmed_order_sar")})
    return result[:5]
