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

RIYADH = ZoneInfo("Asia/Riyadh")
NAMES = frozenset({"mezan_product_profitability", "mezan_business_profitability", "mezan_campaign_profitability",
    "mezan_inventory_availability", "mezan_ads_budget_monitor", "mezan_ads_decision_dashboard"})
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "minLength": 10, "maxLength": 10}
IDENTIFIER = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}


def descriptors(factory):
    if not finance_read.enabled():
        return []
    period = {"from_date": DATE, "to_date": DATE,
        "period": {"type": "string", "enum": ["daily", "weekly", "monthly", "custom"], "default": "daily"},
        "compare_previous": {"type": "boolean", "default": False}}
    page = {"limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10},
            "offset": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 0}}
    products = {"product_id": IDENTIFIER, "sku": IDENTIFIER, "variant_id": IDENTIFIER}
    specs = [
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
    ]
    result = []
    for name, title, description, properties in specs:
        tool = factory(name, title, description, properties)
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
    last = date.fromisoformat(arguments["to_date"]) if arguments.get("to_date") else today
    default_first = last - timedelta(days=6) if mode == "weekly" else last.replace(day=1) if mode == "monthly" else last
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


def product_rows(facts, args, products):
    normalized = dict(args)
    if args.get("product_id") and len(products) == 1:
        normalized.pop("product_id", None)
    rows = product_summary(facts, normalized)
    present = {row["product_id"] for row in rows}
    for product in products:
        identity = str(product.get("salla_product_id") or product.get("mezan_product_id") or product.get("id") or "")
        aliases = {str(product[key]) for key in ("salla_product_id", "mezan_product_id", "id") if product.get(key)}
        if not present & aliases:
            rows.append({"product_id": identity, "sku": product.get("sku"), "variant_id": args.get("variant_id"),
                "confirmed_orders": 0, "profit_before_ads_sar": None, "profit_after_ads_sar": None,
                "product_cost_sar": None, "complete": False, "missing_data": ["no_confirmed_order_cost_evidence_in_period"],
                "catalogue_price_sar": product.get("sale_price") or product.get("price"),
                "catalogue_price_is_actual_order_price": False,
                "source_updated_at": product.get("last_synced_at") or product.get("source_updated_at")})
    return rows


async def invoke(raw_db, name, principal, arguments):
    if name not in NAMES:
        raise ValueError("Unknown decision tool")
    deadline = time.monotonic() + 15
    owner = await finance_read.authorize(raw_db, principal, deadline=deadline)
    release = finance_read.release_identity()
    period = period_for(arguments)
    from .ads_decision_marketing import budget_monitor, campaign_profitability
    from .ads_decision_reports import business_profitability, inventory_availability, dashboard
    async with asyncio.timeout(15):
        async with await raw_db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern("snapshot")):
                db = DecisionDatabase(raw_db, owner, session=session, deadline=deadline)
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
                    facts, issues = await load_facts(db, owner, period, arguments, products=products if product_tool else None)
                    if name == "mezan_product_profitability":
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
                        result.update(await dashboard(raw_db, db, owner, principal, arguments, period, facts))
                    if arguments.get("compare_previous"):
                        previous = previous_period(period)
                        old, old_issues = await load_facts(db, owner, previous, arguments, products=products if product_tool else None)
                        result["comparison"] = {"period": public_period(previous), "confirmed_orders": sum(f["confirmed"] for f in old),
                            "confirmed_sales_sar": total([f for f in old if f["confirmed"]], "revenue_sar"),
                            "products": product_summary(old, arguments)[:limit] if product_tool or name == "mezan_ads_decision_dashboard" else [],
                            "missing_data": old_issues}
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
