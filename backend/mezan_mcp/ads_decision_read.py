"""Owner-bound read-only MCP decision tools over Mezan's existing sources."""
import asyncio
from datetime import date, datetime, time as day_time, timedelta, timezone
import json
import os
import time
from zoneinfo import ZoneInfo

from pymongo.read_concern import ReadConcern

from . import finance_read
from .ads_decision_profit import product_summary, total
from .ads_decision_sources import DecisionDatabase, catalogue, fail, load_facts
from .finance_projection import project_record

RIYADH = ZoneInfo("Asia/Riyadh")
NAMES = frozenset({"mezan_product_profitability", "mezan_business_profitability", "mezan_campaign_profitability",
    "mezan_inventory_availability", "mezan_ads_budget_monitor", "mezan_ads_decision_dashboard", "mezan_order_profitability",
    "mezan_ai_executive_dashboard"})
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "minLength": 10, "maxLength": 10}
IDENTIFIER = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}


def descriptors(factory):
    if not finance_read.enabled():
        return []
    period = {"from_date": DATE, "to_date": DATE,
        "period": {"type": "string", "enum": ["daily", "yesterday", "weekly", "monthly", "yearly", "custom"], "default": "daily"},
        "compare_previous": {"type": "boolean", "default": False}, "comparison_from_date": DATE, "comparison_to_date": DATE}
    page = {"limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10},
            "offset": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 0}}
    products = {"product_id": IDENTIFIER, "sku": IDENTIFIER, "variant_id": IDENTIFIER}
    specs = [
        ("mezan_order_profitability", "Order and purchased-line profitability",
         "Read one exact order and its historical line/variant/bundle cost proof, actual charges and attribution-safe financial facts. "
         "No customer PII; missing historical charges and refunds stay unknown. Contribution is not cash collection or final business net profit.",
         {"order_number": IDENTIFIER}),
        ("mezan_product_profitability", "Product and variant profitability",
         "Read historical order/variant/bundle costs and contribution. Missing costs, VAT or refunds remain unknown. "
         "Cost components are included once; shared expenses are disclosed separately. Follow pagination and source coverage.",
         {**period, **page, **products, "target_profit_per_order_sar": {"type": "number", "minimum": 0, "maximum": 1000000, "default": 0},
          "target_profit_margin_percent": {"type": "number", "minimum": 0, "maximum": 100}}),
        ("mezan_business_profitability", "Business profitability",
         "Read confirmed order economics and native payroll/recurring accruals. Net profit stays unknown until all accounting data is complete. "
         "Dates are inclusive Riyadh calendar days. Optional equal-length previous-period comparison.", period),
        ("mezan_campaign_profitability", "Campaign profitability",
         "Read saved platform metrics separately from Salla attribution and actual purchased products. "
         "Each order is counted once across platforms; ambiguous attribution and missing spend remain unknown.",
         {**period, **page, "platform": {"type": "string", "enum": ["snapchat", "tiktok", "meta", "google"]},
          "account_id": IDENTIFIER, "campaign_id": IDENTIFIER, "group_id": IDENTIFIER, "ad_id": IDENTIFIER,
          "level": {"type": "string", "enum": ["campaign", "group", "ad"], "default": "campaign"}}),
        ("mezan_inventory_availability", "Product stock and selling availability",
         "Read verified physical stock/reservations/available-to-sell by product and variant. "
         "Unlimited catalogue quantity is not proof of supplier capacity. Includes observation age and sales-based stockout estimates.",
         {**period, **page, **products}),
        ("mezan_ads_budget_monitor", "Combined daily advertising budget",
         "Read all connected accounts against the combined 15000 SAR Riyadh-day cap using hourly UTC evidence and Mezan FX. "
         "Missing or stale platforms remain unknown. Alerts only; never changes budgets or campaigns.", {}),
        ("mezan_ads_decision_dashboard", "Compact advertising decision summary",
         "Read profitable/loss-making products, campaign financial evidence, waste, trends, stock/cost gaps and source freshness. "
         "Scaling requires complete profit, attribution, inventory and unified spending evidence.", {**period, **page}),
        ("mezan_ai_executive_dashboard", "AMASI executive decision dashboard",
         "Start here for a compact native financial, advertising, stock and team-status summary. Follow detailed tool links and coverage gaps. "
         "Unknown net profit/forecast/cash capacity never authorizes expansion or an experiment. "
         "Financials cover native today/yesterday/month-to-date windows; custom dates scope the envelope and detail links, "
         "so use those links rather than label financials as profit for the selected period. "
         "Optional financial_and_team returns financial and team summaries with advertising/stock details explicitly not requested.",
         {**period, **page, "view": {"type": "string", "enum": ["full", "financial_and_team"], "default": "full"}}),
    ]
    result = []
    for name, title, description, properties in specs:
        tool = factory(name, title, description, properties)
        if name == "mezan_order_profitability":
            tool["inputSchema"]["required"] = ["order_number"]
        security = [{"type": "oauth2", "scopes": [os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), finance_read.SCOPE]}]
        tool["securitySchemes"] = security
        tool["_meta"]["securitySchemes"] = security
        result.append(tool)
    return result


def period_for(arguments, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(RIYADH).date()
    mode = arguments.get("period", "daily")
    if mode == "custom" and not all(arguments.get(key) for key in ("from_date", "to_date")):
        raise ValueError("Custom period requires from_date and to_date")
    last = date.fromisoformat(arguments["to_date"]) if arguments.get("to_date") else today - timedelta(days=1) if mode == "yesterday" else today
    default_first = last - timedelta(days=6) if mode == "weekly" else last.replace(day=1) if mode == "monthly" else last.replace(month=1, day=1) if mode == "yearly" else last
    first = date.fromisoformat(arguments["from_date"]) if arguments.get("from_date") else default_first
    if first > last or (last - first).days > 365:
        raise ValueError("Use an ordered period up to 366 days, or adjacent report periods")
    return {"start": datetime.combine(first, day_time.min, RIYADH),
            "end": datetime.combine(last + timedelta(days=1), day_time.min, RIYADH),
            "from_date": first.isoformat(), "to_date": last.isoformat(), "timezone": "Asia/Riyadh", "now": now}


def previous_period(period):
    end = period["start"]
    start = end - (period["end"] - period["start"])
    return {**period, "start": start, "end": end, "from_date": start.date().isoformat(),
            "to_date": (end - timedelta(days=1)).date().isoformat()}


def public_period(period):
    return {"from": period["start"].isoformat(), "to_exclusive": period["end"].isoformat(), "timezone": "Asia/Riyadh"}


def facts_in_period(facts, period):
    # load_facts supplies the exact validated, timezone-aware creation instant.
    return [fact for fact in facts if fact.get("order_created_at") and
            period["start"] <= datetime.fromisoformat(fact["order_created_at"]) < period["end"]]


def product_rows(facts, args, products):
    normalized = dict(args)
    aliases = {str(product[key]) for product in products for key in ("salla_product_id", "mezan_product_id", "id") if product.get(key)}
    selected_skus = {str(product.get("sku")) for product in products if product.get("sku")}
    variant_ids = {str(variant["id"]) for product in products for variant in product.get("variants") or []
                   if variant.get("id") and variant.get("sku") == args.get("sku")}
    def included(row):
        if products and row["product_id"] not in aliases:
            return False
        if args.get("sku") and args["sku"] not in selected_skus:
            return row["sku"] == args["sku"] or row["variant_id"] in variant_ids
        return True
    # Keep every line for allocation, then project only the requested product;
    # dropping the public alias filter must never expose its basket siblings.
    filtered = [{**fact, "products": [row for row in fact["products"] if included(row)]} for fact in facts]
    if products:
        normalized.pop("product_id", None)
        normalized.pop("sku", None)
    rows = product_summary(filtered, normalized)
    present = {row["product_id"] for row in rows}
    for product in products:
        identity = str(product.get("salla_product_id") or product.get("mezan_product_id") or product.get("id") or "")
        aliases = {str(product[key]) for key in ("salla_product_id", "mezan_product_id", "id") if product.get(key)}
        if not present & aliases:
            # Apply the existing financial date policy to this single leaf.
            stamp = project_record(None, {
                "source_updated_at": product.get("last_synced_at") or product.get("source_updated_at")},
                {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0})
            rows.append({"product_id": identity, "sku": product.get("sku"), "variant_id": args.get("variant_id"),
                "confirmed_orders": 0, "profit_before_ads_sar": None, "profit_after_ads_sar": None,
                "product_cost_sar": None, "complete": False, "missing_data": ["no_confirmed_order_cost_evidence_in_period"],
                "catalogue_price_sar": product.get("sale_price") or product.get("price"),
                "catalogue_price_is_actual_order_price": False,
                "source_updated_at": stamp.get("source_updated_at")})
    return rows


def _financial_and_team_sections(period, previous, arguments):
    """Presentation metadata only; canonical financial/team readers own all numbers."""
    detail = {"period": "custom", "from_date": period["from_date"], "to_date": period["to_date"],
              "compare_previous": bool(arguments.get("compare_previous"))}
    if previous is not None:
        detail.update(comparison_from_date=previous["from_date"], comparison_to_date=previous["to_date"])
    page = {**detail, "limit": arguments.get("limit", 10), "offset": arguments.get("offset", 0)}

    def not_requested(tool, values):
        return {"requested": False, "status": "not_requested", "complete": False,
                "detail_tool": tool, "detail_arguments": dict(values)}

    selected = {**not_requested("mezan_ads_decision_dashboard", page), "items": None, "total_entities": None}
    campaigns = {**not_requested("mezan_campaign_profitability", page), "read_only": True,
        "currency": "SAR", "timezone": "Asia/Riyadh", "level": "campaign",
        "period": {"from": period["from_date"], "to": period["to_date"]},
        "items": None, "total_entities": None, "next_offset": None, "page_complete": False,
        "attribution_coverage": None, "unknown_is_zero": False}
    inventory = {**not_requested("mezan_inventory_availability", page), "items": None,
        "snapshot_complete": False, "snapshot_generation": None, "availability_proven": False,
        "unknown_is_zero": False}
    budget = {**not_requested("mezan_ads_budget_monitor", {}), "total_spend_sar": None,
        "remaining_sar": None, "daily_cap_sar": None, "platforms": None, "alerts": None,
        "budgets": None, "unknown_is_zero": False}
    unavailable_lists = ("most_profitable_products", "loss_making_products", "scale_eligible_campaigns",
                         "budget_wasting_campaigns", "missing_cost_products", "profitability_opportunities")
    coverage = {name: not_requested("mezan_ads_decision_dashboard", page) for name in unavailable_lists}
    coverage.update(selected_period_decision=selected, campaigns=not_requested("mezan_campaign_profitability", page),
        inventory=not_requested("mezan_inventory_availability", page), budget=not_requested("mezan_ads_budget_monitor", {}))
    return {"view": "financial_and_team", "complete": False, "authority_granted_by_this_view": False,
        "source_consistency": "native_mongo_read_only_snapshot;campaign_inventory_details:not_requested",
        "executive_source_consistency": "financial_and_saved_context:caller_owner_bound_snapshot;campaign_inventory_details:not_requested;no_live_provider_reads",
        "selected_period_decision": selected, "campaigns": campaigns, "inventory": inventory, "budget": budget,
        **dict.fromkeys(unavailable_lists), "section_availability": coverage,
        "scale_gate": "complete_actual_profit_attribution_stock_current_hourly_spend_and_current_commitment_catalogue;proposal_still_requires_native_authority",
        "scale_readiness": {"requested": False, "status": "not_requested", "eligible_to_scale": None,
                            "authority_granted_by_this_view": False},
        "detail_arguments": {"sales_and_profit": detail, "advertising": page, "inventory": dict(page)}}


async def invoke(raw_db, name, principal, arguments):
    if name not in NAMES:
        raise ValueError("Unknown decision tool")
    arguments = dict(arguments)
    if name in {"mezan_ads_decision_dashboard", "mezan_ai_executive_dashboard"}:
        arguments.setdefault("compare_previous", True)
    deadline = time.monotonic() + 15
    owner = await finance_read.authorize(raw_db, principal, deadline=deadline)
    release = finance_read.release_identity()
    period = period_for(arguments)
    executive = name == "mezan_ai_executive_dashboard"
    previous = (period_for({"period": "custom", "from_date": arguments["comparison_from_date"],
        "to_date": arguments["comparison_to_date"]}) if arguments.get("comparison_from_date") and arguments.get("comparison_to_date")
        else previous_period(period)) if arguments.get("compare_previous") else None
    from .ads_decision_marketing import budget_monitor, campaign_profitability
    from .ads_decision_reports import business_profitability, inventory_availability, dashboard
    async with asyncio.timeout(15):
        async with await raw_db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern("snapshot")):
                db = DecisionDatabase(raw_db, owner, session=session, deadline=deadline, release=release)
                result = {"read_only": True, "currency": "SAR", "period": public_period(period), "release": release,
                    "source_consistency": "native_mongo_read_only_snapshot;inventory_separate_generation_fence",
                    "unknown_is_zero": False, "generated_at": datetime.now(timezone.utc).isoformat()}
                if name == "mezan_ads_budget_monitor":
                    result.update(await budget_monitor(db, owner, period, scopes=principal.scopes))
                else:
                    product_tool = name in {"mezan_product_profitability", "mezan_inventory_availability"}
                    selected = await catalogue(db, owner, arguments) if product_tool else []
                    limit = arguments.get("limit", 10)
                    more, products = len(selected) > limit, selected[:limit]
                    if executive:
                        from .ai_executive import build as executive_summary, required_periods
                        windows = [*required_periods(period["now"]).values(), period, *([previous] if previous else [])]
                        union = {**period, "_source_windows": windows}
                        all_facts, issues = await load_facts(db, owner, union)
                        facts = facts_in_period(all_facts, period)
                    else:
                        facts, issues = await load_facts(db, owner, period, arguments, products=products if product_tool else None)
                    if name == "mezan_order_profitability":
                        if not facts:
                            fail("order_not_found", 404)
                        result.update({key: value for key, value in facts[0].items() if key != "order_key"})
                        result.pop("period", None)
                    elif name == "mezan_product_profitability":
                        rows = product_rows(facts, arguments, products)
                        result.update(items=rows, next_offset=arguments.get("offset", 0) + limit if more else None,
                            source_scope="selected_catalogue_products;all_matching_orders_in_period",
                            complete=bool(rows) and all(row["complete"] for row in rows) and not issues)
                    elif name == "mezan_business_profitability":
                        result.update(await business_profitability(db, owner, period, facts, principal.scopes))
                    elif name == "mezan_campaign_profitability":
                        result.update(await campaign_profitability(db, owner, period, facts, arguments=arguments, scopes=principal.scopes))
                    elif name == "mezan_inventory_availability":
                        result.update(await inventory_availability(raw_db, db, owner, principal, arguments, period, products, facts))
                        result["next_offset"] = arguments.get("offset", 0) + limit if more else None
                    else:
                        if executive and arguments.get("view") == "financial_and_team":
                            result.update(await executive_summary(db, owner, principal, facts=all_facts, source_gaps=issues,
                                clock=period["now"], release=release, selected_dashboard=None))
                            result.update(_financial_and_team_sections(period, previous, arguments))
                        else:
                            selected_dashboard = await dashboard(raw_db, db, owner, principal, arguments, period, facts)
                            result.update(selected_dashboard)
                            if executive:
                                result.update(await executive_summary(db, owner, principal, facts=all_facts, source_gaps=issues,
                                    clock=period["now"], release=release, selected_dashboard=selected_dashboard))
                    if arguments.get("compare_previous"):
                        if executive:
                            old, old_issues = facts_in_period(all_facts, previous), issues
                        else:
                            old, old_issues = await load_facts(db, owner, previous, arguments, products=products if product_tool else None)
                        result["comparison"] = {"period": public_period(previous), "confirmed_orders": sum(f["confirmed"] for f in old),
                            "confirmed_sales_sar": total([f for f in old if f["confirmed"]], "revenue_sar"),
                            "products": product_summary(old, arguments)[:limit] if product_tool or name == "mezan_ads_decision_dashboard" else [],
                            "missing_data": old_issues}
                        if name == "mezan_business_profitability":
                            result["comparison"]["business"] = await business_profitability(db, owner, previous, old, principal.scopes)
                        if name in {"mezan_ads_decision_dashboard", "mezan_ai_executive_dashboard"}:
                            previous_products = {(row["product_id"], row["variant_id"]): row for row in product_summary(old, {})}
                            rising = []
                            for row in product_summary(facts, {}):
                                prior = previous_products.get((row["product_id"], row["variant_id"]), {})
                                if row.get("quantity") is not None and prior.get("quantity") is not None and row["quantity"] > prior["quantity"]:
                                    rising.append({"product_id": row["product_id"], "sku": row["sku"], "variant_id": row["variant_id"],
                                        "current_confirmed_units": row["quantity"], "previous_confirmed_units": prior["quantity"]})
                            result["rising_products"] = sorted(rising, key=lambda row: row["previous_confirmed_units"] - row["current_confirmed_units"])[:5]
                    if executive and arguments.get("view") == "financial_and_team" and arguments.get("compare_previous"):
                        # Product detail is not requested; retain actual order/quantity comparisons above.
                        result["comparison"]["products"] = None
                    if issues:
                        result["source_gaps"] = issues
                        result["complete"] = False
                result["sources"] = list(db.evidence.values())
                result["read_budget"] = {"bytes": db.bytes, "rows": db.rows, "maximum_bytes": 16 * 1024 * 1024}
        await finance_read.authorize(raw_db, principal, deadline=deadline)
        if finance_read.release_identity() != release:
            fail("release_changed", 409)
        if len(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False).encode()) > 512 * 1024:
            fail("response_capacity")
        return result
